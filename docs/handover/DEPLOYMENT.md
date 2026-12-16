# 배포 및 환경 설정

---

## 1. 배포 환경

현재 운영은 **Render**, 테스트는 **Oracle Cloud VM**(`https://api-test.deepme.site`)입니다.
테스트 서버 구성·배포·VM 설정은 `deploy/oracle-test/README.md`를 봅니다(운영 DB와 분리된 자체 Postgres).

| 항목 | 값 |
|------|-----|
| 플랫폼 | Render (Web Service) |
| DB | Render PostgreSQL (또는 Neon) |
| 실행 명령 | `uvicorn app.main:app` |
| 사전 배포 명령 | `alembic upgrade head` |
| 기존 운영 도메인 | `https://deep-me-v1.onrender.com` |

---

## 2. 전체 환경변수 목록

### 2.1 LLM 설정

```env
LLM_PROVIDER=openai              # openai | anthropic
LLM_MODEL=gpt-6-luna             # 미설정 시 코드 기본값 DEFAULT_LLM_MODEL(gpt-6-luna)로 폴백. 배포 서버는 지정
LLM_TEMPERATURE=0.7
LLM_MAX_TOKENS=800
LLM_TIMEOUT_SEC=60
LLM_BACKUP_MODELS=gpt-6-luna,gpt-5.4-mini-2026-03-17   # 미설정 시 코드 기본값 DEFAULT_LLM_BACKUP_MODELS. 메인 모델을 첫째로 둔다(메인이 gpt-5.4-mini면 gpt-5.4-mini-2026-03-17,gpt-6-luna). env에 gpt-4o 계열이 남아 있으면 교체해야 한다(2027-01-14 종료, #159)

OPENAI_API_KEY=sk-...
OPENAI_BASE_URL=                 # 커스텀 엔드포인트 (선택)
OPENAI_ORG_ID=                   # 선택
OPENAI_PROJECT=                  # 선택

ANTHROPIC_API_KEY=               # Anthropic 전환 시 필수
NEED_CARD_MODEL=                 # 욕구분석 모델의 옛 이름. LLM_MODEL이 없을 때만 쓰인다(LLM_MODEL이 우선)
```

`app/core/llm_settings.get_llm_settings()`가 모든 LLM 호출(감정대화·분석 카드·욕구 분석·태스크)의
공용 로더입니다. 모델은 `LLM_MODEL` → (욕구 분석만) `NEED_CARD_MODEL` → 코드 기본값 `DEFAULT_LLM_MODEL`
(`app/core/llm_settings.py`, 현재 `gpt-6-luna`) 순으로 정합니다. 판단기는 `JUDGE_MODEL`이 없으면 감정대화 모델을 씁니다.
기본값을 바꿀 때는 `DEFAULT_LLM_MODEL` 한 곳만 고칩니다.
서버가 시작할 때 기능별 실제 모델을 한 줄로 남기므로(`LLM models | provider=… chat=… card=… desire=… task=… judge=…`),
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
JWT_SECRET_KEY=                               # ⚠️ 필수! 미설정 시 서버 시작 실패 (보안 C-2)
JWT_REFRESH_SECRET=                           # ⚠️ 필수! 강력한 랜덤 키 설정
JWT_ALGORITHM=HS256
ACCESS_TOKEN_EXPIRE_MINUTES=120               # Access Token TTL (app/backend/core/tokens.py 기본값)
REFRESH_TOKEN_EXPIRE_DAYS=21
REFRESH_COOKIE_NAME=__Host-deepme_rtok
SECURE_COOKIE=true                            # 리프레시 토큰 쿠키. HTTPS에서 true, HTTP 로컬에서 false

# Google OAuth. 앱·웹이 쓰는 POST /auth/google/access는 둘 다 쓰지 않는다.
# CLIENT_ID: ID 토큰 로그인(POST /auth/google)의 aud 확인과 웹 리디렉트 흐름 — 없으면 두 경로가 503
# CLIENT_SECRET: 웹 리디렉트 흐름의 코드 교환(GET /auth/callback)에만 쓰임 — 없으면 리디렉트 흐름 두 경로(/auth/login/google, /auth/callback)가 503
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=http://localhost:8000/auth/callback   # GET /auth/callback 리디렉트 대상

# 웹 HttpOnly 쿠키 세션 스위치(기본 비활성, #144). 켜면 로그인·갱신 응답에 access_token 쿠키
# (HttpOnly·Secure·SameSite=Lax, 수명은 토큰 만료와 같음)를 내리고, /auth/google/access에 cookie_session:true를
# 보낸 웹 로그인은 응답 본문에 토큰을 싣지 않는다. 쿠키가 붙으려면 웹과 서버가 같은 사이트여야 한다
# (web-test.deepme.site ↔ api-test.deepme.site). 테스트 서버만 켜고 운영은 서버 이전(api.deepme.site) 뒤에 켠다.
# secure 플래그는 위 SECURE_COOKIE를 그대로 쓴다.
AUTH_SET_COOKIE_ON_POST=false
```

### 2.4 WebSocket / 세션

```env
WS_IDLE_TIMEOUT=600               # 유휴 타임아웃 (초)
WS_SEND_BUFFER=50                 # 전송 버퍼 크기
WS_HEARTBEAT_SEC=30                # 하트비트 주기 (초)
LLM_STREAM_TIMEOUT=120             # LLM 스트리밍 타임아웃 (초)
RECOMMEND_TIMEOUT=15               # 태스크 추천 타임아웃 (초)
ANALYSIS_CARD_TIMEOUT=75           # 분석카드/욕구카드 생성 타임아웃 (초). LLM_TIMEOUT_SEC(기본 60)보다
                                    # 여유 있게 잡아야 함 — 그보다 작으면 정상 응답도 타임아웃 처리됨
WS_HISTORY_TURNS=8                 # LLM 컨텍스트 윈도우 (대화 턴 수, 5~10 사이로 clamp됨)
WS_MAX_USER_TEXT_LEN=8192          # 최대 입력 크기 (bytes)
MIN_CLOSE_ORDER=16                 # [[CONFIRM_CLOSE]] 마커를 유효하게 인정하는 최소 user_order
JUDGE_ENABLED=true                 # 판단기(진행 메모) 사용 여부
JUDGE_MODEL=                       # 판단기 전용 모델(비우면 LLM_MODEL). 가벼운 모델 권장
JUDGE_TIMEOUT_SEC=20               # 판단기 호출 타임아웃(초). 초과 시 판단 없이(서버 규칙만) 진행
JUDGE_MAX_TOKENS=3000              # 판단기 출력 토큰 상한(추론 모델은 추론 토큰도 포함이라 넉넉히)
JUDGE_REASONING_EFFORT=            # 판단기 호출에만 쓰는 reasoning effort(비우면 LLM_REASONING_EFFORT). 데모는 low
FLOW_MEMO_LOG=false                # 기본 false. true면 턴별 로그에 판단 JSON/진행 메모/고쳐 쓰기 전후 답(사용자 말 포함)을 남김. 검증할 때만 켬
FLOW_MAX_TURNS=14                  # 자유 대화 마무리 상한(사용자 말 수). +8번째에 노아가 먼저 끝냄
FLOW_OFFER_MIN_USER_COUNT=4        # 정리 제안을 시작하는 최소 사용자 말 수
FLOW_DEEP_MAX_TURNS=9              # 정리(같이 정리하기) 최대 턴 수. 정리 시작 뒤 이 턴 수를 넘기면 마무리
JUDGE_MAX_MESSAGES=80              # 판단기가 보는 최근 발화 수 상한
REPLY_REWRITE_TIMEOUT=20           # 노아 답 고쳐 쓰기(고르기 질문 등) 호출 타임아웃(초). 넘기면 고치지 않은 답을 보냄
GREETING_DELAY_MIN_SEC=1.0         # 연결 직후 서버가 인사 메시지를 보내기 전 최소 대기(초)
GREETING_DELAY_MAX_SEC=2.0         # 위 최대 대기(초)
ACTIVITY_STEP_TYPE=activity_suggest   # 액티비티 제안 마커 스텝의 step_type 값
CANCEL_CLOSE_STEP_TYPE=              # cancel_close 마커 스텝의 step_type 값 (close_policy.py 기본값 사용)
EMOTION_NO_AUTH_WEB_TEST=false     # true면 토큰 없이도 웹 테스트용 익명 유저로 처리 허용 (APP_ENV가 development/local일 때만 실제로 동작함. Render 테스트 서비스도 예외 없음. 아래 APP_ENV 참조)
APP_ENV=production                 # development/local일 때만 EMOTION_NO_AUTH_WEB_TEST 우회가 활성화됨. 배포 환경에서는 절대 development/local로 두지 말 것
DEPLOY_ENV=                        # Render 밖 서버의 배포 환경(test|prod). 값이 있으면 Render 서비스 ID/이름 판별보다 우선(runtime_env.py). Oracle 테스트 VM은 test
WEB_TEST_USER_EMAIL=webtest@local  # 위 옵션 켰을 때 사용할 익명 유저 이메일
WEB_TEST_USER_NAME=Web Test User
LEAK_GUARD_NGRAM=20                # 시스템 프롬프트 유출 방지 필터의 n-gram 크기
LEAK_GUARD_MIN_MATCH=3
LEAK_GUARD_MODE=mask               # mask | drop. 노아 답 전체에 한 번 적용하므로 drop이면 걸린 답 전체가 빠져 그 턴이 버려짐
RATELIMIT_ENABLED=true             # false면 전체 레이트리밋 비활성 (tests/conftest.py가 테스트 시 false로 설정)
```

### 2.5 CORS

```env
CORS_ALLOW_ORIGINS=https://deep-me-v1.onrender.com,http://localhost:3000,http://localhost:5173,https://bentleypark.github.io
```
`https://bentleypark.github.io`는 감정대화 웹테스트 페이지(GitHub Pages)입니다. 이 값을 환경변수로 직접 지정하면 코드 기본값은 무시되므로 이 출처도 함께 넣어야 합니다.

운영 도메인이 변경되면 이 값을 업데이트해야 합니다.

### 2.6 에러 알림

```env
DISCORD_ERROR_WEBHOOK_URL=   # 설정 시 ERROR 이상 로그를 해당 Discord 채널로 전송
```

미설정 시 알림 없이 stdout 로깅만 동작(기존과 동일). 같은 로거+메시지는
30초 내 중복 전송하지 않음(`app/backend/core/logging_config.py`).

### 2.7 배포 웹훅 (운영/테스트 분리)

`app/backend/routers/deploy_webhook.py`가 GitHub push 웹훅(`POST /webhook/github`)을
받아 `main` 브랜치는 운영(PROD), `develop` 브랜치는 테스트(TEST) Render 서비스로
각각 배포를 트리거하고 Discord로 결과를 알린다. GitHub는 브랜치 필터 없이 모든
push 이벤트를 보내므로 웹훅 자체는 하나만 등록하면 되고, 브랜치별 라우팅은
코드(`BRANCH_ENV_MAP`)에서 처리한다.
push의 모든 커밋이 문서(`docs/` 아래, 저장소 루트의 `*.md`)만 바꿨으면 배포하지 않는다(`is_docs_only_push`, 알림도 없음).
재배포가 무료 인스턴스를 재시작해 진행 중인 감정대화 연결을 끊기 때문이다. force push·브랜치 생성(이전 배포와의 차이가
커밋 목록에 다 담기지 않음), 파일 정보가 없는 push, 커밋이 2048개(웹훅 commits 상한) 이상인 push는 배포한다.
그래서 직전 배포가 실패했거나 직전 push의 웹훅이 전달되지 않았을 때(재시작 중인 서버가 받지 못함 등) 문서 커밋을 push해도
다시 배포되지 않는다 — Render 대시보드에서 재배포하거나 GitHub 웹훅 설정의 Recent Deliveries에서 놓친 전달을 Redeliver한다.
Render 대시보드의 자체 Auto-Deploy가 켜져 있으면 이 판단과 상관없이 Render가 배포하므로, 이 웹훅만 배포 경로여야 한다.

```env
GITHUB_WEBHOOK_SECRET=              # /webhook/github 서명(HMAC) 검증용, 운영/테스트 공용

RENDER_DEPLOY_HOOK_URL_PROD=        # 운영(deep-me-v2) Deploy Hook URL
RENDER_API_KEY_PROD=                # 운영 배포 상태 폴링용 API 키
RENDER_SERVICE_ID_PROD=             # 운영 서비스 ID
DISCORD_WEBHOOK_URL_PROD=           # 운영 배포 알림 채널

RENDER_DEPLOY_HOOK_URL_TEST=        # 테스트(deep-me-v2-test) Deploy Hook URL
RENDER_API_KEY_TEST=                # 테스트 배포 상태 폴링용 API 키
RENDER_SERVICE_ID_TEST=             # 테스트 서비스 ID
DISCORD_WEBHOOK_URL_TEST=           # 테스트 배포 알림 채널
```

`RENDER_API_KEY_*`/`RENDER_SERVICE_ID_*` 미설정 시 배포는 트리거만 하고
Render 대시보드에서 상태를 직접 확인하라는 알림으로 대체된다.

`develop` push 시 Discord 알림 제목에 `[테스트]` 라벨이 붙는지로 운영/테스트
분리가 정상 동작하는지 확인할 수 있다.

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
- [ ] Render Pre-deploy Command: `alembic upgrade head` 설정 확인
- [ ] 기존 DB의 경우 `alembic stamp` 상태 확인 후 적용

---

## 4. 로컬 환경 vs 운영 환경 차이

| 항목 | 로컬 | 운영 |
|------|------|------|
| `SECURE_COOKIE` | false | true |
| `DATABASE_URL` | localhost PostgreSQL(`docker compose`, 5433) | Render/Neon |
| `CORS_ALLOW_ORIGINS` | localhost 포함 | 운영 도메인만 |
| `JWT_SECRET_KEY` | 개발용 (약한 키) | 강력한 랜덤 키 |
| HTTPS | 없음 | 필수 |

---

## 5. LLM 프로바이더 전환

### OpenAI → Anthropic 전환

```env
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
LLM_MODEL=claude-3-5-sonnet-20241022   # Anthropic 모델명
```

### 모델만 변경

```env
LLM_PROVIDER=openai
LLM_MODEL=gpt-5.4-mini-2026-03-17     # 예: gpt-6-luna → gpt-5.4-mini
```

재배포 없이 환경변수만 변경하면 즉시 적용됩니다.

---

## 6. Render 배포 설정

저장소 루트의 `render.yaml`에 정의되어 있음. 기존에 대시보드로 수동 생성된 서비스는
render.yaml을 추가해도 자동으로 반영되지 않으므로, Render 대시보드 → 서비스 →
Settings에서 Pre-Deploy Command가 `alembic upgrade head`로 설정되어 있는지
직접 확인해야 함(Blueprint로 재연결하면 render.yaml이 그대로 적용됨).

```yaml
services:
  - type: web
    name: deep-me-v2
    runtime: python
    buildCommand: pip install -r requirements.txt
    startCommand: uvicorn app.main:app --host 0.0.0.0 --port $PORT
    preDeployCommand: alembic upgrade head
    healthCheckPath: /health/db

  - type: web
    name: deep-me-v2-test
    runtime: python
    buildCommand: pip install -r requirements.txt
    startCommand: uvicorn app.main:app --host 0.0.0.0 --port $PORT
    preDeployCommand: alembic upgrade head
    healthCheckPath: /health/db
```

---

## 7. 헬스체크 URL

Render 서비스 헬스체크에 등록:

```
GET /health
```

DB 연결까지 확인하려면:
```
GET /health/db
```
