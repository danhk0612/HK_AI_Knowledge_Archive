# AI Knowledge Archive
한 Telegram 그룹의 지식을 보관하는 자체 호스팅 프로젝트다. 현재 배포는 합성 시험용이다. 서비스 접속 시 설치 상태를 확인할 수 있다.

## 설치
Docker Engine과 Compose v2 이상이 필요하다. 이 저장소를 checkout한 후 .env.example을 .env로 복사하고 POSTGRES_PASSWORD와 SESSION_KEY에 각각 독립적인 무작위 값을 설정한다. Linux에서는 생성 전에 umask 077을 적용한다. 각 값은 openssl rand -hex 32로 만들 수 있다.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
curl -f http://127.0.0.1:18473/health
```

웹 포트와 바인딩은 WEB_PORT와 WEB_BIND로 지정한다. DB는 Compose 내부에서만 접근한다. 프로젝트명을 유지해야 재시작·업데이트에서 같은 database, files 볼륨을 사용한다. 업데이트 전 서비스 쓰기를 멈추고 DB 논리 덤프와 파일 볼륨을 함께 백업한다. 새 커밋에서 위 설치 명령을 반복한다. 웹이 시작할 때 미적용 마이그레이션을 트랜잭션으로 실행한다. 스키마가 호환되지 않는 롤백은 별도 프로젝트에 이전 코드와 백업을 함께 복원하고 철회·삭제 목록을 확인한 뒤 전환한다.

운영 데이터 사용 전 제한은 ARCHITECTURE.md, 검증 상태는 CURRENT_STATE.md와 TASKS.md에서 확인한다.

## 구성과 연결

기본 컨테이너는 web, db, maintenance, backup이다. maintenance가 만료 정리와 미참조 파일 정리를 수행한다. analysis 프로필은 선택 사항이다. 웹에서 날짜별 정리, 검색, 주제 편집, 원본 다운로드, 개인·공유 대화방과 관리자 화면을 제공한다. 로그인 전에는 설치 상태만 표시한다.

웹 로그인과 보호된 웹 요청은 TELEGRAM_BOT_TOKEN으로 연결된 그룹의 현재 가입 상태를 조회한다. 다른 회원의 상태 조회를 보장하려면 그룹에서 봇을 관리자로 지정한다. 탈퇴·추방은 403, 조회 불가는 503을 반환한다. OIDC 코드는 OIDC_CLIENT_ID, OIDC_CLIENT_SECRET, OIDC_REDIRECT_URI를 모두 설정해야 켜진다. 운영 전에 BotFather에 HTTPS callback URL을 등록하고 실제 발언자 ID 대응, 삭제 신호, 동의 정책을 시험해야 한다. 테스트용 로그인 우회 계정은 배포하지 않는다.

OpenRouter도 기본 비활성이다. 운영 승인 후에만 관리 화면에서 역할별 모델·허용 Provider·월간 한도·호출 예약액을 설정하고 키와 ENABLE_OPENROUTER를 설정한다. 분석 워커는 docker compose --profile analysis up -d --build로 실행한다. DAILY_HOUR 기본값은 02시, TZ 미설정 시 UTC다. 미확정 호출 결과는 예약 상태를 유지한다. 모델이나 Provider로 자동 재시도하지 않는다. 웹에 붙여넣은 대화는 원본 색인으로 보내지 않는다.

### OpenAI 공식 API 직접 연결
승인된 시험을 시작할 때 서버의 .env에 OPENAI_API_KEY와 ENABLE_OPENAI=1을 설정하고 사용하는 web 및 analysis 컨테이너를 재생성한다. 관리자 화면에서 역할마다 ‘OpenAI 공식 API’와 해당 역할을 지원하는 OpenAI 모델 ID를 선택한다. 기본 연결은 OpenRouter다. 직접 연결의 채팅 요청은 store=false로 보내며 데이터 보관 조건은 OpenAI 프로젝트 설정과 약관을 확인한다.

직접 연결에서는 응답에 실제 청구액이 없어 성공한 호출도 설정한 호출 예약액 전체를 월간 예산에서 예약 상태로 유지한다. 예약액은 청구액 추정치로 정산하지 않는다. 입력·출력 한도를 고려해 예약액을 설정한다. 임베딩 연결을 바꾸면 새 임베딩과 기존 색인이 분리되므로 기존 자료의 의미 검색에는 재색인이 필요하다.

## 백업과 격리 복원

운영자가 오프라인에 보관하는 RSA 비밀 키에 대응하는 PEM 형식 X.509 공개 인증서만 설치 폴더의 `private/backup-public/recipient.pem`에 배치한다. 인증서가 없으면 예약 작업과 수동 요청은 대기한다. DB 덤프와 첨부는 OpenSSL CMS(AES-256-GCM, RSA-OAEP)로 암호화하면서 백업 볼륨에 기록한다.

매일 BACKUP_HOUR(기본 03시) 이후 첫 확인에서 백업한다. 기본 저장소는 전용 backups 볼륨이다. BACKUP_VOLUME에 암호화된 절대 경로를 설정할 수 있다. 관리자 화면 또는 다음 명령으로 별도의 백업을 만들 수 있다.

```sh
docker compose exec -T backup sh /ops/backup.sh
```

복구 시 신뢰하는 CMS 백업을 오프라인 환경으로 복사한다. OpenSSL 3과 sha256sum이 있는 장치에서 `sh ops/decrypt-backup.sh /offline/cms-BACKUP /offline/keys/private.pem /protected/restore-input`을 실행한다. 출력 경로는 보호된 볼륨의 새 디렉터리여야 한다. 인증 실패 시 부분 복호화 파일은 정리한다. 복호화한 디렉터리만 격리 복원 환경에 전달하고 비밀 키는 오프라인에 둔다. 기존 평문 백업은 원래 무결성 목록을 사용한다. 복원에는 신뢰하는 운영자 백업을 사용한다. 아래 명령은 신규 프로젝트 이름과 빈 DB·파일 볼륨을 전제로 한다. BACKUP_VOLUME에는 선택한 백업 디렉터리의 상위 절대 경로를 지정한다. 기존 서비스가 실행 중인 프로젝트에서는 복원하지 않는다.

```sh
export BACKUP_VOLUME=/absolute/path/to/backups
docker compose -p archive-restore up -d --wait db
docker compose -p archive-restore run --rm --no-deps --entrypoint sh backup /ops/restore.sh BACKUP_DIRECTORY_NAME
```

첨부를 풀거나 DB를 복원하는 중 실패하면 원인을 해결한 뒤 같은 프로젝트와 백업으로 마지막 명령을 다시 실행한다. 복원 중에는 웹 서비스를 시작하지 않는다. 다른 백업을 복원하려면 새 격리 프로젝트를 사용한다.

복원 DB는 웹 기동을 차단한다. 원본 삭제, 동의 철회, 변경된 참여 권한을 최신 자료와 대조할 절차는 운영 전 확정해야 한다. `BACKUP_RETENTION_DAYS` 기본값은 90일(허용 1~36500일)이며 백업 서비스를 재생성하면 변경값을 적용한다. 새 백업 게시 후 만료된 CMS 백업만 정리한다. 기존 평문 백업의 폐기는 운영자 확인 후 별도로 진행한다.

## 테스트

운영과 다른 빈 디렉터리·프로젝트명·포트를 사용한다. README의 설치 절차 후 아래 명령으로 실제 PostgreSQL과 합성 입력을 사용한 테스트를 실행한다.

```sh
docker compose exec -T web python -m unittest discover -s tests -v
```

### Linux 호스트 네트워크와 HTTPS 도메인
브리지의 외부 DNS 조회가 제한된 설치에서는 `.env`에 `COMPOSE_FILE=compose.yaml:compose.host.yaml`을 추가한 뒤 기존 Compose 프로젝트명으로 웹을 재생성한다. 예를 들어 `docker compose up -d --no-deps --wait web`을 실행한다. 웹 서버는 호스트의 `127.0.0.1:${WEB_PORT:-18473}`에서 수신한다. 선택형 analysis 워커에도 같은 네트워크를 적용한다. PostgreSQL은 전용 소켓으로 연결한다.

DSM 역방향 프록시의 원본은 HTTPS 도메인과 443번 포트, 대상은 HTTP와 127.0.0.1 및 웹 포트로 설정한다. 해당 도메인의 DNS 레코드와 인증서가 필요하다. 기본 브리지로 되돌리려면 COMPOSE_FILE 설정을 제거하고 웹 및 가동 중인 analysis 워커를 재생성한다.

## 전용 그룹 수집 동의

운영자는 목적과 보존 기간, 열람 범위를 참여자에게 안내한다. 연결된 전용 그룹에서 본인이 새 텍스트 메시지로 `/consent`를 보내면, 수신기는 해당 회원의 이후 일반 텍스트를 NAS에 저장한다. 동의 명령은 자료 검색에서 제외한다. 과거 글과 다른 사람의 글은 이 동의에 포함되지 않는다. 수집 동의는 외부 AI 전송 동의를 포함하지 않는다. 웹의 **수집 동의 철회**에서 기존 자료를 삭제하고 이후 수집을 차단할 수 있다. 이전 동의 명령의 재전송으로 철회가 해제되지 않는다.

사진·문서 등 첨부와 그 캡션은 같은 그룹에서 본인이 새 메시지로 `/consent_files`를 보낸 이후의 파일만 보관한다. 텍스트 동의와 첨부 동의는 독립적이다. 명령은 검색 자료로 저장하지 않는다. 웹에서 수집 동의를 철회하면 두 동의가 모두 철회된다.

### Telegram 수신기 설치 (Linux/amd64)

봇을 승인된 비공개 그룹의 관리자로 지정한다. 설치 폴더의 `.env`에 봇 토큰(`TELEGRAM_BOT_TOKEN`), Telegram 애플리케이션의 `TELEGRAM_API_ID`와 `TELEGRAM_API_HASH`, 수신할 그룹의 숫자 ID(`TELEGRAM_CHAT_ID`)를 저장한다. 웹의 Telegram 로그인 자격 증명은 별도로 설정한다. 기본 설치에서는 수신기가 꺼져 있다.

```sh
docker compose --profile telegram up -d --build
docker compose logs --tail 20 telegram
```

로그에 `Telegram receiver ready`가 나오면 해당 그룹에서 동의 명령을 사용할 수 있다. Synology 호스트 네트워크 설치에서는 위 명령에 `-f compose.yaml -f compose.host.yaml`을 동일하게 적용한다. 수신기는 그룹 하나만 사용하며 기존 DB에 등록된 그룹과 설정이 다르면 시작을 중단한다.

재설치나 이전 시 수신 상태 볼륨과 별도 키 볼륨을 한 쌍으로 보존한다. 기존 세션을 넘길 때는 이전 수신기를 정지한 뒤 `TELEGRAM_STATE_VOLUME`, `TELEGRAM_KEY_VOLUME`에 기존 Docker 볼륨명을 지정하고 `TELEGRAM_VOLUMES_EXTERNAL=true`를 설정한다. 컨테이너의 UID 10001이 읽고 쓸 수 있어야 한다. 기본 백업은 아카이브 DB와 첨부를 포함하며 수신 세션과 키는 별도 보관 대상이다.
