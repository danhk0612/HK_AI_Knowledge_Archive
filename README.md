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
