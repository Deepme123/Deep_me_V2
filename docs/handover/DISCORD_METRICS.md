# Discord 지표 명령

기획·디자인이 Discord에서 서비스 지표를 조회하는 슬래시 명령이다. 서버의 `POST /discord/interactions`가 Discord의
요청을 받아 답한다(HTTP Interactions 방식 — 상시 연결 없음).

| 명령 | 내용 |
|---|---|
| `/metrics days:7` | 신규 가입, 열린 대화 세션, 말을 한 세션(열린 세션 대비 비율), 대화 종료 세션(말을 한 세션 대비 비율), 말을 한 사용자, 분석 카드, 세션당 사용자 턴, 욕구 선택, 만족도 응답·평균, 탈퇴 신청 |
| `/desires days:7` | 욕구 선택 분포 |
| `/satisfaction days:7` | 만족도 별점 분포 |

대화 화면을 열면 서버가 세션을 열고 인사하므로 "열린 대화 세션"에는 말 없이 닫은 세션도 들어간다. 그래서 들어와서 말을 했는지
(말을 한 세션)와 말을 한 뒤 끝까지 갔는지(대화 종료 세션)를 나눠 본다. 세션당 사용자 턴도 말을 한 세션만의 평균이다.
말하기 전에 연결이 끊겨 다시 붙어도 서버가 새 세션을 열어(이어 붙이기는 한 번 이상 말한 세션만) 1건으로 세므로, 열린 대화 세션은
화면을 연 횟수와 다르다. 정확한 진입 수는 운영 앱의 GA4 이벤트 `screen_conversation`으로 본다(테스트 서버를 부르는 빌드는 GA4로 보내지 않음).

`days`는 1~90(기본 7), 지금부터 거꾸로 센다(UTC 기준 시각). 응답 맨 앞에 실행 환경(테스트 서버·운영 서버)이 붙는다.

## 데이터 원칙
집계는 `app/backend/services/discord_metrics.py` 한 곳에서만 하고, 사용자 대화·LLM 출력·분석 카드 본문 같은 **텍스트 칼럼을
읽지 않는다**. 숫자·분포만 Discord로 나간다. 명령을 늘릴 때도 이 모듈 안에서 텍스트 칼럼 없이 집계한다.

탈퇴가 처리된 계정(유예 기간 뒤 삭제)은 계정과 그 대화 기록이 지워져, 지난 기간의 숫자를 나중에 조회하면 줄어든다.
만족도와 탈퇴 신청은 삭제 뒤에도 남는 기록이라 줄지 않는다(`delete_account`, `app/backend/services/account_deletion.py`).

## 보안
- 요청마다 앱 공개키로 서명(Ed25519)을 확인한다. 실패하면 401
- `DISCORD_ALLOWED_GUILD_IDS`에 없는 서버의 명령은 처리하지 않는다(본인에게만 보이는 거절 메시지)
- `DISCORD_APP_PUBLIC_KEY`가 없으면 라우트가 404 — 켜지 않은 서버에는 노출되지 않는다
- Discord 채널 접근 권한으로 볼 사람을 정한다

## 설정 (서버마다)
1. [Discord 개발자 포털](https://discord.com/developers/applications)에서 Application을 만든다(테스트·운영을 나눌지 정한다)
2. **General Information**: Application ID, Public Key 확인
3. 명령 등록용 인증 하나: **OAuth2 → Client Secret**(Reset Secret) 또는 **Bot → Reset Token**. 등록에만 쓰고 서버 env에는 넣지 않는다
4. **OAuth2 → URL Generator**: 연동 유형 `Guild Install`, scope `applications.commands`만 체크해(`bot`은 체크하지 않음) 나온 주소로 앱을 Discord 서버에 추가
5. 서버 env: `DISCORD_APP_PUBLIC_KEY`, `DISCORD_ALLOWED_GUILD_IDS`(Discord 서버 ID — 개발자 모드에서 서버 이름 우클릭 → ID 복사) → 재시작
6. 포털 **General Information → Interactions Endpoint URL**: `https://<서버 주소>/discord/interactions` 저장(저장할 때 Discord가 PING으로 서명 확인을 시험한다 — 서버에 공개키가 먼저 있어야 저장된다)
7. 명령 등록: `DISCORD_APPLICATION_ID=… DISCORD_CLIENT_SECRET=…(또는 DISCORD_BOT_TOKEN=…) DISCORD_ALLOWED_GUILD_IDS=… python scripts/register_discord_commands.py`

Discord는 3초 안에 답을 요구한다. 지금 명령은 집계 쿼리 몇 개라 바로 답하지만, 서버가 잠들어 있으면 첫 명령이 실패할 수 있다.
