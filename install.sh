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
docker compose config --quiet
docker compose --profile telegram --profile analysis up -d --build --wait
docker compose exec -T web python -m archive.setup
docker compose port web 8000 || true
