# 배포 및 환경 설정

---

## 1. 배포 환경

운영과 테스트 모두 **Oracle Cloud VM**입니다. 운영(`https://api.deepme.site`, 도쿄 ap-tokyo-1)은 2026-12-23에 Render에서 옮겼고,
테스트는 `https://api-test.deepme.site`입니다(운영 DB와 분리된 자체 Postgres).
구성·배포·VM 설정은 `deploy/oracle-prod/README.md`, `deploy/oracle-test/README.md`를 봅니다.

| 항목 | 값 |
|------|-----|
| 플랫폼 | Oracle Cloud VM, systemd `deepme-prod`(테스트 `deepme-test`) |
| DB | 같은 VM의 Postgres 17 |
| 실행 명령 | `uvicorn app.main:app` |
| 마이그레이션 | 배포 스크립트가 소유자 계정으로 `alembic upgrade head` |
| 운영 도메인 | `https://api.deepme.site` |

---

## 2. 전체 환경변수 목록

### 2.1 LLM 설정

```env
# openai | anthropic
LLM_PROVIDER=openai
# 미설정 시 코드 기본값 DEFAULT_LLM_MODEL(gpt-6-luna)로 폴백. 배포 서버는 지정
LLM_MODEL=gpt-6-luna
LLM_TEMPERATURE=0.7
LLM_MAX_TOKENS=800
LLM_TIMEOUT_SEC=60
# 추론 강도(low·medium·high 등). 비우면 모델 기본값. OpenAI·Claude 모두 적용되고, 지원하지 않는 Claude Haiku 4.5에는 보내지 않는다
LLM_REASONING_EFFORT=
# 미설정 시 코드 기본값 DEFAULT_LLM_BACKUP_MODELS. 메인 모델을 첫째로 둔다(메인이 gpt-5.4-mini면 gpt-5.4-mini-2026-03-17,gpt-6-luna). env에 gpt-4o 계열이 남아 있으면 교체해야 한다(2027-01-14 종료, #159)
LLM_BACKUP_MODELS=gpt-6-luna,gpt-5.4-mini-2026-03-17

OPENAI_API_KEY=sk-...
# 커스텀 엔드포인트 (선택)
OPENAI_BASE_URL=
# 선택
OPENAI_ORG_ID=
# 선택
OPENAI_PROJECT=

# Anthropic 전환 시 필수
ANTHROPIC_API_KEY=
# 욕구분석 모델의 옛 이름. LLM_MODEL이 없을 때만 쓰인다(LLM_MODEL이 우선)
NEED_CARD_MODEL=
```

`app/core/llm_settings.get_llm_settings()`가 모든 LLM 호출(감정대화·분석 카드·욕구 분석)의
공용 로더입니다. 모델은 `LLM_MODEL` → (욕구 분석만) `NEED_CARD_MODEL` → 코드 기본값 `DEFAULT_LLM_MODEL`
(`app/core/llm_settings.py`, 현재 `gpt-6-luna`) 순으로 정합니다. 판단기는 `JUDGE_MODEL`이 없으면 감정대화 모델을 씁니다.
기본값을 바꿀 때는 `DEFAULT_LLM_MODEL` 한 곳만 고칩니다.
서버가 시작할 때 기능별 실제 모델을 한 줄로 남기므로(`LLM models | provider=… chat=… card=… desire=… judge=… fallback=… chat_fallback=…`),
`LLM_MODEL`을 빠뜨렸는지 로그로 확인할 수 있습니다.
감정대화가 끝난 뒤 카드 생성 시간도 남깁니다(#146): `analysis card timing | ms=… ok=…`, `need card timing | score_ms=… card_wait_ms=… reflection_ms=… save_ms=… fallback=…`(욕구 점수 LLM·분석카드 대기·한마디 LLM·저장),
`need card total timing | ms=…`(분석카드가 끝난 뒤 욕구 카드까지 더 걸린 시간 — 앱이 욕구 화면에서 기다리는 구간. `need card timing`은 REST 욕구 분석에서도 남음).
감정대화 종료 뒤 욕구 점수는 대화만 보고 매기므로 분석카드와 동시에 계산하고, 분석카드를 읽는 한마디만 분석카드가 끝난 뒤 만듭니다. 앱 로그인(`/auth/google/access`)은 토큰의 발급 클라이언트를
`Google access token audience | aud=… azp=… email_verified=…`로 남깁니다(조회는 최대 2초, 실패해도 로그인 계속). 모두 대화 내용·이메일·토큰은 싣지 않습니다.
감정대화 한 턴마다 `WS turn timing | user_count=… outcome=… reply_ms=… total_ms=… prep_ms=… judge_ms=… noa_ms=… rewrite_ms=… commit_ms=… rewritten=…`을 남깁니다(#150).
`reply_ms`는 말을 받은 순간부터 `message_end`(앱에 답이 보이는 시점)까지, `total_ms`는 저장 뒤 `message`까지(종료 처리 제외)입니다. 거치지 않은 단계는 -1, `outcome`은 ok·closed 또는 실패 사유(db_failed, stream_failed, stream_timeout, commit_failed 등), 끊겨 끝나지 못한 턴은 incomplete입니다. 오프닝 인사는 남기지 않습니다.

### 2.2 데이터베이스

```env
# 방법 1: 전체 URL
DATABASE_URL=postgresql+psycopg2://user:pass@host:5432/dbname

# 방법 2: 개별 항목 (DATABASE_URL 없을 때 조합)
POSTGRES_HOST=
POSTGRES_USER=
POSTGRES_PASSWORD=
POSTGRES_DB=
```

> Render/Neon 호스트는 자동으로 `?sslmode=require`가 추가됩니다.

### 2.3 JWT / 인증

```env
# ⚠️ 필수! 미설정 시 서버 시작 실패 (보안 C-2)
JWT_SECRET_KEY=
# ⚠️ 필수! 강력한 랜덤 키 설정
JWT_REFRESH_SECRET=
JWT_ALGORITHM=HS256
# Access Token TTL (app/backend/core/tokens.py 기본값)
ACCESS_TOKEN_EXPIRE_MINUTES=120
REFRESH_TOKEN_EXPIRE_DAYS=21
REFRESH_COOKIE_NAME=__Host-deepme_rtok
# 리프레시 토큰 쿠키. HTTPS에서 true, HTTP 로컬에서 false
SECURE_COOKIE=true

# Google OAuth. 앱·웹이 쓰는 POST /auth/google/access는 쓰지 않는다.
# CLIENT_ID: ID 토큰 로그인(POST /auth/google)의 aud 확인 — 없으면 이 경로가 503.
# 서버 웹 리디렉트 흐름(/auth/login/google·/auth/callback)과 GOOGLE_CLIENT_SECRET·GOOGLE_REDIRECT_URI는 #176에서 지웠다
GOOGLE_CLIENT_ID=

# 웹 HttpOnly 쿠키 세션 스위치(기본 비활성, #144). 켜면 로그인·갱신 응답에 access_token 쿠키
# (HttpOnly·Secure·SameSite=Lax, 수명은 토큰 만료와 같음)를 내리고, /auth/google/access에 cookie_session:true를
# 보낸 웹 로그인은 응답 본문에 토큰을 싣지 않는다. 쿠키가 붙으려면 웹과 서버가 같은 사이트여야 한다
# (web-test.deepme.site ↔ api-test.deepme.site). 테스트 서버만 켜고 운영은 서버 이전(api.deepme.site) 뒤에 켠다.
# secure 플래그는 위 SECURE_COOKIE를 그대로 쓴다.
AUTH_SET_COOKIE_ON_POST=false
```

### 2.4 WebSocket / 세션

```env
# 유휴 타임아웃 (초)
WS_IDLE_TIMEOUT=600
# 전송 버퍼 크기
WS_SEND_BUFFER=50
# 하트비트 주기 (초)
WS_HEARTBEAT_SEC=30
# LLM 스트리밍 타임아웃 (초)
LLM_STREAM_TIMEOUT=120
# 분석카드/욕구카드 생성 타임아웃 (초). LLM_TIMEOUT_SEC(기본 60)보다 여유 있게 잡아야 함 — 그보다 작으면 정상 응답도 타임아웃 처리됨
ANALYSIS_CARD_TIMEOUT=75
# LLM 컨텍스트 윈도우 (대화 턴 수, 5~10 사이로 clamp됨)
WS_HISTORY_TURNS=8
# 최대 입력 크기 (bytes)
WS_MAX_USER_TEXT_LEN=8192
# [[CONFIRM_CLOSE]] 마커를 유효하게 인정하는 최소 user_order
MIN_CLOSE_ORDER=16
# 판단기(진행 메모) 사용 여부
JUDGE_ENABLED=true
# 판단기 전용 모델(비우면 LLM_MODEL). 가벼운 모델 권장
JUDGE_MODEL=
# 판단기 호출 타임아웃(초). 초과 시 판단 없이(서버 규칙만) 진행
JUDGE_TIMEOUT_SEC=20
# 판단기 출력 토큰 상한(추론 모델은 추론 토큰도 포함이라 넉넉히)
JUDGE_MAX_TOKENS=3000
# 판단기 호출에만 쓰는 reasoning effort(비우면 LLM_REASONING_EFFORT). 데모는 low
JUDGE_REASONING_EFFORT=
# 기본 false. true면 턴별 로그에 판단 JSON/진행 메모/고쳐 쓰기 전후 답(사용자 말 포함)을 남김. 검증할 때만 켬
FLOW_MEMO_LOG=false
# 자유 대화 마무리 상한(사용자 말 수). +8번째에 노아가 먼저 끝냄
FLOW_MAX_TURNS=14
# 정리 제안을 시작하는 최소 사용자 말 수
FLOW_OFFER_MIN_USER_COUNT=4
# 정리(같이 정리하기) 최대 턴 수. 정리 시작 뒤 이 턴 수를 넘기면 마무리
FLOW_DEEP_MAX_TURNS=9
# 판단기가 보는 최근 발화 수 상한
JUDGE_MAX_MESSAGES=80
# 노아 답 고쳐 쓰기(고르기 질문 등) 호출 타임아웃(초). 넘기면 고치지 않은 답을 보냄
REPLY_REWRITE_TIMEOUT=20
# 연결 직후 서버가 인사 메시지를 보내기 전 최소 대기(초)
GREETING_DELAY_MIN_SEC=1.0
# 위 최대 대기(초)
GREETING_DELAY_MAX_SEC=2.0
# 액티비티 제안 마커 스텝의 step_type 값
ACTIVITY_STEP_TYPE=activity_suggest
# cancel_close 마커 스텝의 step_type 값 (close_policy.py 기본값 사용)
CANCEL_CLOSE_STEP_TYPE=
# true면 토큰 없이도 웹 테스트용 익명 유저로 처리 허용 (APP_ENV가 development/local일 때만 실제로 동작함. 테스트 서버도 예외 없음. 아래 APP_ENV 참조)
EMOTION_NO_AUTH_WEB_TEST=false
# development/local일 때만 EMOTION_NO_AUTH_WEB_TEST 우회가 활성화됨. 배포 환경에서는 절대 development/local로 두지 말 것
APP_ENV=production
# 배포 서버의 배포 환경(test|prod, runtime_env.py). 운영 VM은 prod, 테스트 VM은 test. 로컬은 비워 둔다
DEPLOY_ENV=
# 위 옵션 켰을 때 사용할 익명 유저 이메일
WEB_TEST_USER_EMAIL=webtest@local
WEB_TEST_USER_NAME=Web Test User
# 시스템 프롬프트 유출 방지 필터의 n-gram 크기
LEAK_GUARD_NGRAM=20
LEAK_GUARD_MIN_MATCH=3
# mask | drop. 노아 답 전체에 한 번 적용하므로 drop이면 걸린 답 전체가 빠져 그 턴이 버려짐
LEAK_GUARD_MODE=mask
# false면 전체 레이트리밋 비활성 (tests/conftest.py가 테스트 시 false로 설정)
RATELIMIT_ENABLED=true
```

### 2.5 CORS

```env
CORS_ALLOW_ORIGINS=http://localhost:3000,http://localhost:5173,https://bentleypark.github.io
```
위는 코드 기본값(`app/core/origins.py`)이고, 운영·테스트 서버는 이 env로 출처를 지정합니다. `https://bentleypark.github.io`는 감정대화 웹테스트 페이지(GitHub Pages)입니다. 이 값을 환경변수로 직접 지정하면 코드 기본값은 무시되므로 테스트 서버에는 이 출처도 함께 넣어야 합니다. 운영 서버에는 정식 웹 `https://deepme.site`만 둡니다(`deploy/oracle-prod/README.md`).

운영 도메인이 변경되면 이 값을 업데이트해야 합니다.

### 2.6 에러 알림

```env
# 설정 시 ERROR 이상 로그를 해당 Discord 채널로 전송
DISCORD_ERROR_WEBHOOK_URL=
```

미설정 시 알림 없이 stdout 로깅만 동작(기존과 동일). 같은 로거+메시지는
30초 내 중복 전송하지 않음(`app/backend/core/logging_config.py`).

### 2.7 배포

운영은 `main` push → `.github/workflows/deploy-prod.yml` → 공용 `deploy-oracle.yml`(그 커밋의 CI 통과 확인) → 강제 명령 SSH →
VM 배포 스크립트(코드 갱신·의존성·`alembic upgrade head`(소유자 계정)·재시작·health 확인)로 배포한다.
테스트는 `develop` push → `deploy-test.yml` → `api-test.deepme.site`로 같은 구조다. 문서만 바뀐 push(`docs/**`, `**.md`)는 배포하지 않는다.
배포 알림은 GitHub Actions 비밀값으로 보내며 서버 env가 아니다. 자세한 건 `docs/handover/CI_CD.md`, `deploy/oracle-prod/README.md`.

예전 GitHub 웹훅(`/webhook/github`)으로 Render에 배포하던 경로와 그 env(`GITHUB_WEBHOOK_SECRET`, `RENDER_*_PROD`, `DISCORD_WEBHOOK_URL_PROD`)는 지웠다.

---

## 3. 운영 배포 체크리스트

### 필수 보안 설정
- [ ] `JWT_SECRET_KEY` 필수 설정 (미설정 시 서버 시작 실패 / 보안 C-2)
- [ ] `JWT_REFRESH_SECRET` 필수 설정
- [ ] 프롬프트 수정 API는 운영 환경에서 비활성화됨 (보안 C-1)
- [ ] 테스트 계정/토큰 엔드포인트는 제거됨 (보안 C-3)
- [ ] analyze 라우터 모든 엔드포인트 인증 확인 (보안 C-4)

### 기본 운영 설정
- [ ] `SECURE_COOKIE=true` 확인 (HTTPS 필수)
- [ ] `DATABASE_URL` 운영 DB 연결 문자열 설정
- [ ] `OPENAI_API_KEY` (또는 `ANTHROPIC_API_KEY`) 유효한 키 설정
- [ ] `CORS_ALLOW_ORIGINS` 운영 도메인 포함 확인
- [ ] 기존 DB의 경우 `alembic stamp` 상태 확인 후 적용, 적용 뒤 그 DB에 `alembic check`(stamp는 스키마를 맞추지 않음, #195)

---

## 4. 로컬 환경 vs 운영 환경 차이

| 항목 | 로컬 | 운영 |
|------|------|------|
| `SECURE_COOKIE` | false | true |
| `DATABASE_URL` | localhost PostgreSQL(`docker compose`, 5433) | 같은 VM의 Postgres 17 |
| `CORS_ALLOW_ORIGINS` | localhost 포함 | 운영 도메인만 |
| `JWT_SECRET_KEY` | 개발용 (약한 키) | 강력한 랜덤 키 |
| HTTPS | 없음 | 필수 |

---

## 5. LLM 프로바이더 전환

### OpenAI → Anthropic 전환

```env
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
LLM_MODEL=claude-sonnet-5-6
# 비우거나 Claude 모델로. OpenAI 모델명이 남으면 판단기가 실패
JUDGE_MODEL=
# 없으면 LLM_MAX_TOKENS를 쓴다. 추론도 이 한도를 쓰므로 넉넉히
CARD_MAX_TOKENS=4000
NEED_CARD_MAX_TOKENS=3000
```

### 자동 폴백 (#212)

```env
# 없으면 꺼짐. LLM_PROVIDER와 다른 회사여야 하고, 그 회사의 API 키가 필요
LLM_FALLBACK_PROVIDER=anthropic
# 필수. 없으면 판단기·분석 카드·욕구 카드의 폴백이 꺼진다
LLM_FALLBACK_MODEL=
# 노아가 쓰는 답(답변·고쳐 쓰기)만 다른 모델로. 없으면 LLM_FALLBACK_MODEL
LLM_FALLBACK_CHAT_MODEL=
```

기본 회사가 실패한 요청을 다른 회사로 한 번 더 보냅니다. 감정대화·판단기·고쳐 쓰기·분석 카드·욕구 카드에 모두 적용됩니다.
Claude가 노아 답을 쓸 때는 말투 지시(`app/backend/resources/claude_style.txt`)를 시스템 지시 끝에 덧붙입니다. OpenAI로 보내는 요청과 판단기·고쳐 쓰기·카드에는 붙지 않습니다.
켜면 사용자 대화가 그 회사에도 전달되므로, 운영에서는 개인정보 처리방침을 먼저 확인합니다.
크레딧 소진·키 오류처럼 회사 전체가 막힌 실패나 연이은 시간 초과면 잠시(`COOLDOWN_SEC`, `app/core/llm/fallback_provider.py`) 기본 회사를 건너뜁니다.
폴백이 켜지면 기본 회사의 제한 시간은 설정값(`LLM_TIMEOUT_SEC` 등)보다 짧아지고(`PRIMARY_TIME_SHARE`), 남는 시간을 폴백이 씁니다.
답이 이미 나가기 시작한 뒤에 끊기면 넘기지 않고 실패로 처리합니다.
오류 채널(`DISCORD_ERROR_WEBHOOK_URL`)로 상태가 바뀔 때만 알립니다(`app/core/llm/fallback_alerts.py`): 🟠 대신 답하는 중, 🟢 회복, 🔴 둘 다 실패,
🟡 회사 전체 장애로 보지 않는 실패(요청 한도 초과, 권한 오류, 빈 답 등)로 일부 요청만 폴백. 🔴과 🟡은 `REPEAT_ALERT_SEC` 안에 다시 보내지 않고, 🟡은 그사이 폴백한 건수를 다음 알림에 싣습니다. 회복은 기본 회사 호출이 성공해야 알 수 있어 대화가 없으면 늦게 옵니다.
상태는 메모리에만 있어, 장애 중에 서버를 재시작하면 🟠이 다시 오고 재시작 사이에 회복되면 🟢은 오지 않습니다. Discord 전송에 실패한 알림도 다시 보내지 않습니다. 자세한 원인은 로그 `Primary LLM failed`에 있습니다.
폴백이 켜지면 기본 회사가 막혀도 `/health/llm`은 정상으로 나오므로, 기본 회사의 장애는 이 알림으로 봅니다. 시작 로그 `LLM models | … fallback=…`로 켜졌는지 확인합니다.

### 모델만 변경

```env
LLM_PROVIDER=openai
# 예: gpt-6-luna → gpt-5.4-mini
LLM_MODEL=gpt-5.4-mini-2026-03-17
```

코드 배포 없이 VM의 env 파일(운영 `/etc/deepme/prod.env`)만 고치고 서비스를 재시작하면(`sudo systemctl restart deepme-prod`) 적용됩니다. 앱은 시작할 때 env를 읽습니다.

---

## 6. 헬스체크 URL

배포 스크립트(`deploy/oracle-test/deploy.sh`)는 재시작 뒤 `/health/db`로 확인합니다.


```
GET /health
```

DB 연결까지 확인하려면:
```
GET /health/db
```
