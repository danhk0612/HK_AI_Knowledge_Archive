#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -e .env ]; then
    tmp=$(mktemp ./.env.XXXXXX)
    trap 'rm -f "$tmp"' EXIT
    password=$(openssl rand -hex 32)
    session_key=$(openssl rand -hex 32)
    settings_key=$(openssl rand -hex 32)
    sed -e "s/^POSTGRES_PASSWORD=$/POSTGRES_PASSWORD=$password/" \
        -e "s/^SESSION_KEY=$/SESSION_KEY=$session_key/" \
        -e "s/^ARCHIVE_SETTINGS_KEY=$/ARCHIVE_SETTINGS_KEY=$settings_key/" .env.example > "$tmp"
    ln "$tmp" .env
    rm -f "$tmp"
    trap - EXIT
fi
# Preserve the original project name and Compose overrides on an existing NAS.
if [ -z "${COMPOSE_PROJECT_NAME:-}" ]; then
    containers=$(docker ps -aq --filter "label=com.docker.compose.project.working_dir=$(pwd -P)" \
        --filter "label=com.docker.compose.service=web")
    if [ -n "$containers" ]; then
        set -- $containers
        if [ "$#" -ne 1 ]; then
            echo "이 경로에 여러 웹 컨테이너가 있습니다. 기존 COMPOSE_PROJECT_NAME과 COMPOSE_FILE을 지정하세요." >&2
            exit 1
        fi
        COMPOSE_PROJECT_NAME=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$1")
        COMPOSE_FILE=${COMPOSE_FILE:-$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' "$1" | tr ',' ':')}
        export COMPOSE_PROJECT_NAME COMPOSE_FILE
    fi
fi
# Release bundles carry their exact image tag, including when extracted over a Git checkout.
if [ -f IMAGE_TAG ]; then
    ARCHIVE_IMAGE_TAG=$(cat IMAGE_TAG)
    export ARCHIVE_IMAGE_TAG
elif [ -z "${ARCHIVE_IMAGE_TAG:-}" ] && command -v git >/dev/null && [ -e .git ]; then
    release_tag=$(git describe --tags --exact-match --match 'v[0-9]*' HEAD 2>/dev/null || true)
    if [ -n "$release_tag" ]; then export ARCHIVE_IMAGE_TAG="$release_tag"; fi
fi
docker compose config --quiet
docker compose --profile telegram --profile analysis pull
# Older installations may already have a complete .env without a settings key.
if [ -z "${ARCHIVE_SETTINGS_KEY:-}" ] && ! grep -Eq '^[[:space:]]*(export[[:space:]]+)?ARCHIVE_SETTINGS_KEY[[:space:]]*=[[:space:]]*[^[:space:]]' .env; then
    docker compose up -d --wait db
    saved=$(docker compose exec -T db psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d archive <<'SQL'
SELECT 'SELECT 1 FROM installation i WHERE to_jsonb(i)->>''telegram_credentials'' IS NOT NULL
        OR to_jsonb(i)->>''oidc_credentials'' IS NOT NULL LIMIT 1'
WHERE to_regclass('installation') IS NOT NULL
\gexec
SELECT 'SELECT 1 FROM ai_gateway WHERE secret IS NOT NULL LIMIT 1'
WHERE to_regclass('ai_gateway') IS NOT NULL
\gexec
SQL
)
    if [ -n "$saved" ]; then
        echo "암호화된 설정이 있습니다. 기존 ARCHIVE_SETTINGS_KEY를 복원한 후 설치를 계속하세요." >&2
        exit 1
    fi
    tmp=$(mktemp ./.env.XXXXXX)
    trap 'rm -f "$tmp"' EXIT
    sed '/^[[:space:]]*\(export[[:space:]][[:space:]]*\)\{0,1\}ARCHIVE_SETTINGS_KEY[[:space:]]*=[[:space:]]*$/d' .env > "$tmp"
    key=$(openssl rand -hex 32)
    printf '\nARCHIVE_SETTINGS_KEY=%s\n' "$key" >> "$tmp"
    mv "$tmp" .env
    trap - EXIT
fi
docker compose --profile telegram --profile analysis up -d --no-build --wait
docker compose exec -T web python -m archive.setup
port=$(docker compose port web 8000 2>/dev/null || true)
if [ -n "$port" ]; then
    printf '웹 주소 http://%s\n' "$port"
else
    docker inspect -f '{{range .Config.Healthcheck.Test}}{{println .}}{{end}}' "$(docker compose ps -q web)" |
        sed -n 's,.*http://127.0.0.1:\([0-9]*\)/health.*,웹 주소 http://127.0.0.1:\1,p'
fi
