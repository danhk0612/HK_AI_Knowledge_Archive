# 구조와 운영 전제
소규모 배포를 위해 Python 웹 프로세스와 PostgreSQL 17/pgvector를 사용한다. 첨부는 전용 Linux 볼륨을 사용한다. 수집과 AI 작업은 별도로 실행하고 작업 상태는 PostgreSQL에 둔다. 로컬 개발에는 실제 그룹이나 유료 Provider 연결이 필요하지 않다.

## 원본 수명주기
연결과 메시지 ID로 식별하고 수집 어댑터는 소스의 순서를 검증한 버전을 전달한다. 삭제 표식은 늦게 도착한 메시지의 부활을 막는다. 수정 시 의존 분석을 무효화한다. 복원 시점 이후 철회와 삭제를 재적용하기 전에는 서비스를 열 수 없다.

## Telegram 연결 후보
일반 Bot API는 수정 이벤트를 제공하지만 일반 그룹 삭제 이벤트가 없다. Business 삭제는 대상이 다르다. 미수신 업데이트는 최대 24시간, 기본 getFile은 20MB 제한이다. Local Bot API는 다운로드 제한을 해소하지만 삭제 이벤트 문제는 남는다. TDLib의 updateDeleteMessages는 후보이며 봇 계정과 API 자격으로 방 종류별 영구 삭제와 재시작 복구를 실측해야 한다. 사용자 계정 세션은 별도 승인 사항이다. [Bot API](https://core.telegram.org/bots/api#update) · [TDLib](https://core.telegram.org/tdlib/docs/classtd_1_1td__api_1_1update_delete_messages.html)

## 개인정보와 인증
대상 방·작성자·자료별 동의, 신규 참여자 안내, 보호/전달 자료 제외, 철회 처리, 암호화 볼륨과 분리된 키 및 백업 보호가 운영 선행 조건이다. AI 사용 예외 적용 여부를 운영자가 확인한다. OIDC는 등록된 HTTPS URL, state, PKCE, nonce, 서명·issuer·audience·만료 검증 후 서명된 id를 실제 작성자와 대조한다. [콘텐츠 약관](https://telegram.org/tos/content-licensing) · [봇 약관](https://telegram.org/tos/bot-developers) · [로그인](https://core.telegram.org/bots/telegram-login)

## AI와 권한
지식 검색과 방 기록의 권한 쿼리를 분리한다. 파생 자료는 근거 원본에 종속시키고 수동 Topic 선택을 보존한다. 외부 호출 전 역할별·전체 한도를 같은 트랜잭션에서 예약하고 응답 비용으로 정산한다. 결과가 불분명하면 중복 호출하지 않는다. 모델·차원 변경 시 벡터를 분리한다. 운영 예산·허용 Provider가 없으면 외부 전송은 닫는다.
