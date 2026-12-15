# API 레퍼런스

모든 엔드포인트 기준 URL: `http://localhost:8000` (로컬)

---

## 1. 인증 (`/auth`)

### `GET /auth/login/google`

Google OAuth 로그인 페이지로 리디렉트합니다. 웹 브라우저 기반 로그인 흐름.

---

### `GET /auth/callback`

Google OAuth 콜백 처리. `code`를 받아 AT/RT를 발급합니다.

**Response:**
```json
{
  "access_token": "JWT_액세스_토큰",
  "token_type": "bearer",
  "expires_in": 43200,
  "user": { "user_id": "uuid", "name": "홍길동", "email": "user@gmail.com" }
}
```

---

### `POST /auth/google`

Google ID 토큰으로 로그인합니다. 모바일/SPA 권장 방식. `aud`/`iss` 검증 후,
사용자 없으면 자동 생성.

**Request:**
```json
{ "id_token": "Google_ID_토큰" }
```

**Response:** `GET /auth/callback`과 동일한 형태.

리프레시 토큰은 `Set-Cookie: __Host-deepme_rtok` 헤더로 전달됩니다.

---

### `POST /auth/google/access`

Google Access 토큰으로 로그인합니다 (userinfo 엔드포인트 조회, scope에
`openid email profile` 필요).

**Request:**
```json
{ "access_token": "Google_액세스_토큰", "cookie_session": false }
```

`cookie_session`(선택, 기본 false): 웹이 HttpOnly 쿠키 세션을 원할 때 true. 서버 스위치
`AUTH_SET_COOKIE_ON_POST`가 켜져 있으면 서버 토큰을 `access_token` 쿠키(HttpOnly·Secure·SameSite=Lax,
수명은 토큰 만료와 같음)로만 주고 응답 본문의 `access_token`은 빈 문자열이다. 스위치가 꺼져 있으면 무시하고
지금처럼 본문으로 준다. 모바일·감정대화 테스트 페이지는 보내지 않는다(#144).

쿠키로 인증한 요청은 상태를 바꾸는 메서드(POST·PUT·PATCH·DELETE)와 WebSocket 연결에서 `Origin`이
허용 출처(`CORS_ALLOW_ORIGINS`)여야 한다(아니면 403. WebSocket은 수락 전에 4403으로 닫아, 브라우저에는 HTTP 403 핸드셰이크 거절(close 1006)로 보인다). 헤더·쿼리 토큰은 보지 않는다.

---

### `POST /auth/refresh`

액세스 토큰을 갱신합니다. RT rotation 방식 — 매 갱신마다 새 RT 발급, 이전 RT 폐기.
이미 revoked된 RT가 재사용되면 해당 유저의 모든 RT가 무효화됩니다.

**Request:** 쿠키 `__Host-deepme_rtok` 필요 (body 없음)

**Response:**
```json
{ "access_token": "새_JWT", "token_type": "bearer", "expires_in": 7200, "user_id": "uuid" }
```

`expires_in`(초)은 액세스 토큰 만료(`ACCESS_TOKEN_EXPIRE_MINUTES`, 기본 120분)×60이다.

---

### `POST /auth/logout`

현재 사용자의 모든 RT 무효화 + 쿠키(`access_token`, RT) 제거. 토큰이 없거나 만료돼도 쿠키는 지운다(RT 무효화는
인증된 경우만). 상태를 바꾸므로 GET이 아니다 — GET이면 다른 사이트 링크·브라우저 미리 불러오기로도 실행된다(#144).

**Response:** `{ "ok": true }`

---

## 2. 감정 대화 REST (`/emotion`)

세션 생성·대화 턴 저장·AI 응답은 WebSocket(`/ws/emotion`, 아래 3장)이 맡습니다. 예전 REST 경로 `POST /emotion/sessions`, `GET·POST /emotion/steps`, `POST /emotion/steps/generate`는 쓰는 클라이언트가 없고 2026-06부터 동작하지 않아 삭제했습니다(#127).

모든 엔드포인트는 `Authorization: Bearer {token}` 인증이 필요합니다. 단,
환경변수 `EMOTION_NO_AUTH_WEB_TEST=true`로 설정된 경우에만 토큰 없이도
결정론적인 웹 테스트용 익명 유저(`WEB_TEST_USER_EMAIL`)로 폴백합니다
(`web_test_user.resolve_emotion_user_id`) — 기본값은 `false`이므로 토큰이
없으면 `401`입니다.
이 폴백은 `APP_ENV`가 `development`/`local`일 때만 동작합니다. Render 테스트
서비스에서도 동작하지 않습니다(감정대화 웹테스트 페이지는 Google 로그인으로 토큰을 받습니다).
웹소켓(`/ws/emotion`)도 같은 함수를 사용합니다.

### `GET /emotion/sessions/active`

현재 진행 중(`ended_at IS NULL`)인 세션 중 가장 최근 것을 대화 내역과 함께
반환합니다. 없으면 `404`.

**Response:**
```json
{ "session": { "session_id": "uuid", "...": "..." }, "steps": [ { "...": "..." } ] }
```

---

### `GET /emotion/sessions`

사용자의 세션 목록을 조회합니다. 사용자 발화가 하나도 없는 빈 세션, 그리고
진행 중이면서 분석카드도 없는 세션은 목록에서 제외됩니다.

**Query:** `?limit=20&offset=0`

**Response:** EmotionSession 배열 (started_at 내림차순)

---

### `GET /emotion/sessions/{session_id}`

세션 한 건을 조회합니다. 다른 유저 소유면 `404`.

---

## 3. 감정 대화 WebSocket (`/ws/emotion`)

WebSocket 연결 주소: `ws://localhost:8000/ws/emotion`

### 인증 방법 (3가지 중 하나 선택)

```
1. 쿼리 파라미터: ws://localhost:8000/ws/emotion?access_token=액세스_토큰 (또는 token, auth_token)
2. Authorization 헤더: Bearer 토큰
3. 쿠키: access_token
```

인증 토큰이 없으면 연결이 `4401`로 거부됩니다(`auth_required`). 토큰은 있지만
무효하면 `4401`(`invalid_token`), 토큰의 유저가 DB에 없으면 `4401`
(`user_not_found`)로 닫힙니다.

### 연결 직후 자동 동작 (클라이언트 액션 불필요)

서버는 WebSocket 연결이 수락되면 **클라이언트의 `open` 메시지를 기다리지
않고** 곧바로:
1. 새 `EmotionSession`을 생성하고 `open_ok`를 보냅니다.
2. 1~2초(`GREETING_DELAY_MIN_SEC`~`GREETING_DELAY_MAX_SEC`) 랜덤 지연 후,
   서버가 먼저 인사 메시지를 `message_start` → `message` → `message_end`
   순서로 전송합니다. 인사 문구는 `greeting_service.pick_greeting_message`가
   두 후보를 무작위로 뽑아 선택 횟수가 적은 쪽을 고르는 방식(power-of-two-choices)으로
   선택하며, `GreetingMessageStat` 테이블에 선택 횟수를 누적합니다.

#### 재연결: 쿼리 `session_id`로 기존 세션 이어 붙이기

앱은 백그라운드 복귀·연결 끊김 뒤 다시 연결할 때 쿼리 `session_id`에 기존 세션을 보냅니다
(`/ws/emotion?user_id=…&session_id=<uuid>`). 그 세션이 **인증된 사용자 본인의 것이고 사용자 턴이 1개 이상**이면
(`ws_session_service.find_resumable_session`) 서버는 새 세션을 만들지 않고:
1. 같은 `session_id`로 `open_ok`를 보내고(`turns` = 사용자 턴 수), **인사는 보내지 않습니다**.
   대화 이력·흐름 상태·종료 확인 상태는 DB에서 읽으므로 맥락이 이어집니다.
2. 세션 턴 잠금(프로세스 안 `asyncio.Lock`, 세션별)을 잡은 뒤 세션이 끝났는지 봅니다. 이전 연결의 끝인사 턴이
   그 사이 세션을 닫았으면 `close_ok`와 저장된 분석 카드(`analysis_card_ready`, 없으면 `analysis_card_failed`)를
   이 연결로 다시 보내고 연결을 닫습니다. 이어 붙인 뒤 사용자 메시지를 처리할 때도 잠금을 잡은 뒤 같은 확인을 하고,
   끝났으면 같은 두 메시지를 다시 보냅니다(이 경로는 연결을 닫지 않음).

남의 세션, 없는 ID, UUID가 아닌 값, 사용자 턴이 0인 세션(첫 인사 전에 끊김)은 무시하고, 앞의 "연결 직후 자동 동작"처럼
새 세션을 열고 인사를 보냅니다.
한 세션의 턴은 한 번에 하나만 돕니다(이전 연결이 아직 처리 중인 턴과 새 연결의 턴이 겹쳐 `step_order`가 충돌하지 않게).
잠금은 서버가 프로세스 하나로 돈다는 전제에 기댑니다. `render.yaml` startCommand에는 `--workers`가 없지만, Render 대시보드의
Start Command나 `WEB_CONCURRENCY`로 워커를 늘리면 재연결이 다른 프로세스로 가 잠금이 듣지 않으므로 그때는 DB 기반 잠금으로 바꿔야 합니다.

---

### 클라이언트 → 서버 메시지

#### `open` — (선택, 이미 자동으로 열려 있으므로 보통 불필요)

이미 세션이 열려 있으면 서버는 기존 `session_id`로 `open_ok`를 다시 보낼
뿐입니다.

```json
{ "type": "open" }
```

#### `message` — 사용자 발화

```json
{ "type": "message", "text": "오늘 정말 힘들었어요" }
```

#### `close` — 세션 종료

```json
{ "type": "close" }
```
→ 확인 절차 없이 바로 세션을 종료하고 `close_ok`를 반환, 분석카드/욕구카드
생성은 트리거하지 않습니다 (분석 트리거는 아래 `[[CONFIRM_CLOSE]]` 자동 감지
경로에서만 일어남 — 명시적 `close`는 세션 정리 종료로만 사용됨).

#### `confirm_close`

레거시 호환용으로 파싱은 되지만, 현재 라우터 로직에서 별도 분기 없이
`close`와 동일하게 취급됩니다.

#### `cancel_close`

```json
{ "type": "cancel_close" }
```
종료 쿨다운 상태로 진입 마커를 남기고 `cancel_close_ok` 확인 메시지를 보냅니다.

#### `task_recommend` — 태스크 추천 수동 요청

```json
{ "type": "task_recommend", "max_items": 5 }
```
판단기 흐름을 끈 서버(`JUDGE_ENABLED=false`)에서는 대화 중 액티비티 턴이 감지되면 서버가 이미 자동으로
태스크 추천을 실행하므로, 이 메시지는 재요청/수동 트리거용입니다. 흐름이 켜져 있으면(기본) 자동 추천은 없습니다.

#### `ping` — 하트비트

```json
{ "type": "ping" }
```

> 순수 텍스트 프레임(`"ping"`, `"open"`, `"close"`, `"confirm_close"`,
> `"cancel_close"`)도 JSON 없이 그대로 보내면 위와 동일하게 해석됩니다.
> JSON이 아니면서 위 키워드도 아닌 순수 텍스트는 `{"type": "message", "text": "..."}`로
> 처리됩니다.

---

### 서버 → 클라이언트 메시지

#### `open_ok`

```json
{ "type": "open_ok", "session_id": "uuid", "turns": 0 }
```

#### 스트리밍 응답 (오프닝 인사와 사용자 메시지 응답 모두 동일한 포맷)

```json
{ "type": "message_start" }
{ "type": "message_delta", "delta": "안녕하세요 오늘은 어땠어요..." }
{ "type": "message", "message": "안녕하세요 오늘은 어땠어요..." }
{ "type": "message_end" }
```

> 사용자 메시지에 대한 응답에서는 `message_start`가 판단기 호출 **전에** 먼저 옵니다.
> 판단기가 느리면(최대 `JUDGE_TIMEOUT_SEC`) `message_start`와 첫 `message_delta` 사이가 길어질 수 있으니
> 클라이언트는 `message_start` 시점에 입력 중 표시를 띄우는 것을 권장합니다.

사용자 메시지에 대한 응답은 서버가 노아 답을 끝까지 받아 다듬은 뒤(고쳐 쓰기, 쉼표·이모지 정리)
`message_delta` 하나로 보냅니다. 그래서 고쳐 쓰는 턴은 `message_start` 뒤 첫 delta까지 그 호출 시간만큼
더 걸립니다. `[[CONFIRM_CLOSE]]` 마커는 제거된 뒤 전송되며, 클라이언트에는 노출되지 않습니다.

#### `close_ok`

```json
{ "type": "close_ok" }
```

#### `analysis_card_ready`

`[[CONFIRM_CLOSE]]` 자동 감지로 세션이 종료됐을 때만 전송됩니다.

```json
{
  "type": "analysis_card_ready",
  "session_id": "uuid",
  "card": {
    "card_id": "uuid",
    "summary": "...",
    "core_emotions": [ { "emotion": "불안", "quote": "...", "reasoning": "..." } ],
    "situation_steps": [ "..." ],
    "risk_flag": false,
    "risk_level": "LOW"
  }
}
```

#### `analysis_card_failed`

```json
{ "type": "analysis_card_failed", "session_id": "uuid", "message": "analysis_card_generation_failed" }
```

욕구카드(need card)는 분석카드 생성 이후 같은 흐름에서 함께 생성되지만,
성공/실패 여부를 알리는 별도의 WS 메시지는 없습니다 (실패 시 서버 로그만
남음). 필요하면 `GET /desire/need-cards/history`로 결과를 확인해야 합니다.

#### `task_recommend_ok`

판단기 흐름을 끈 서버에서 액티비티 턴 직후 자동으로, 또는 `task_recommend` 요청에 대한 응답으로
전송됩니다.

```json
{ "type": "task_recommend_ok", "items": [ { "title": "...", "description": "..." } ] }
```

#### `flow_debug` (테스트 런타임 전용)

테스트 서버·로컬(`runtime_env.is_test_runtime`)에서만, 판단기 흐름이 켜져 있을 때 사용자 메시지마다
`message_start` 뒤·노아 답 앞에 한 번 보냅니다(판단 프롬프트가 비었거나 흐름 계산이 실패한 턴은 보내지 않음). 값이 없는 칸(`wrap_idx` 등)은 빠집니다. 이번 턴의 단계(`stage`, 로그의 `WS flow | stage=`와 같은 값)와
흐름 상태, 판단 결과, 진행 메모입니다. 운영 서버는 보내지 않고, 앱은 모르는 타입이라 무시합니다.

```json
{ "type": "flow_debug", "user_count": 8, "stage": "마무리:바람", "flow": "단계", "note": "",
  "covered": ["상황", "감정"], "asked": ["기준"], "wrap": ["핵심", "바람", "해주고픈말", "마무리", "끝인사"],
  "wrap_idx": 1, "judge_ok": true, "judge_ms": 4200, "judge": { "covered": ["감정"] },
  "memo": "[진행 메모: ...]" }
```

#### `cancel_close_ok`, `pong`, `error`, `limit`

```json
{ "type": "pong" }
{ "type": "error", "message": "recv_failed" }
{ "type": "limit", "message": "max turns reached" }
```

`error` 메시지 중 `turn_dropped: true`가 포함된 경우는 해당 턴의 LLM 응답이
실패해 저장되지 않았다는 뜻입니다 (`stream_timeout`, `empty_assistant_response` 등).

---

## 4. 분석카드 (`/analyze/api`)

모든 엔드포인트는 `Authorization: Bearer {token}` 필요. 다른 유저 리소스 접근 시 403.

### `POST /analyze/api/sessions`

분석 전용 세션을 생성합니다.

---

### `POST /analyze/api/sessions/{session_id}/cards/auto-from-session`

저장된 EmotionStep transcript로 분석카드를 자동 생성합니다.
**세션 종료 시 서버가 내부적으로 호출하는 핵심 함수와 동일 경로입니다**
(WebSocket `[[CONFIRM_CLOSE]]` 감지 후 자동 호출됨).

**Query:** `?regenerate=true` — 기존 카드가 있으면 삭제 후 재생성

**Request:** body 없음 (또는 `{"title_hint": "선택적 힌트"}`)

**Response:**
```json
{
  "card_id": "uuid",
  "session_id": "uuid",
  "summary": "오늘 직장에서 받은 압박감으로 인해...",
  "core_emotions": [{"emotion": "불안", "quote": "...", "reasoning": "..."}],
  "situation": "상사로부터 갑작스러운 질책을 받음",
  "situation_steps": [...],
  "physical_reactions": [...],
  "behavior_patterns": [...],
  "coping_actions": [...],
  "tags": ["직장스트레스", "자존감"],
  "insight": "...",
  "risk_flag": false,
  "risk_level": "LOW",
  "exportable": true,
  "created_at": "2026-01-01T00:00:00"
}
```

내용이 비어있는 카드가 생성되면(LLM 실패 등) `502`를 반환합니다.

---

### `POST /analyze/api/sessions/{session_id}/cards/auto`

conversation_log를 직접 보내서 카드를 생성합니다 (DB transcript 불필요).

**Query:** `?regenerate=true`

**Request:**
```json
{
  "conversation_log": [
    {"role": "user", "speaker": "USER", "text": "..."},
    {"role": "assistant", "speaker": "NOA", "text": "..."}
  ],
  "title_hint": "선택적 힌트"
}
```

---

### `POST /analyze/api/sessions/{session_id}/cards`

카드를 수동으로 생성합니다 (내부/테스트용). 내용이 비어있으면 `400`.

---

### `GET /analyze/api/sessions/{session_id}/cards`

세션의 분석카드 목록을 조회합니다 (created_at 내림차순). 내용이 비어있는
카드는 필터링되어 응답에 포함되지 않습니다.

---

### `GET /analyze/api/cards/{card_id}`

분석카드 한 건을 조회합니다. 내용이 비어있으면 `404`.

---

### `GET /analyze/api/summaries`

로그인 사용자의 전체 요약(카드) 목록을 조회합니다.

**Query:** `?limit=20&offset=0`

---

### `GET /analyze/api/sessions/{session_id}/summaries`

특정 세션의 요약 목록을 조회합니다.

**Query:** `?limit=20&offset=0`

---

### `PUT /analyze/api/sessions/{session_id}/satisfaction`

세션 만족도(1건)를 생성 또는 갱신합니다(upsert).

**Request:**
```json
{ "rating": 5 }
```

**Response:**
```json
{ "rating_id": "uuid", "session_id": "uuid", "rating": 5, "created_at": "...", "updated_at": "..." }
```

---

### `GET /analyze/api/sessions/{session_id}/satisfaction`

세션 만족도를 조회합니다. 없으면 `404`.

---

## 5. 욕구 분석 (`/desire/need-cards`)

모든 엔드포인트(목록 제외)는 `Authorization: Bearer {token}` 필요.

### `GET /desire/need-cards/list`

8가지 욕구 전체 목록과 메타데이터를 반환합니다 (인증 불필요).

**Response:**
```json
{
  "needs": [
    {
      "code": "Meaning",
      "label_ko": "의미",
      "label_en": "Meaning",
      "description": "행동과 노력이 가치 있고 의미 있다고 느끼고 싶음.",
      "icon": "meaning"
    }
  ]
}
```

---

### `POST /desire/need-cards/analyze`

대화 내용에서 8가지 욕구를 분석하고 DB에 저장합니다. `session_id`가 로그인
유저 소유가 아니면 `404`(개인화 힌트가 세션 소유자의 과거 선택 이력을 섞어
넣기 때문에 소유권 확인이 필수).

**Request:**
```json
{ "session_id": "uuid", "conversation_text": "오늘 회사에서 인정받지 못한 것 같아서..." }
```

**Response:**
```json
{
  "needs": [
    {
      "code": "Meaning",
      "label_ko": "의미",
      "label_en": "Meaning",
      "score": 85,
      "rank": 1,
      "rationale": "...",
      "reflection_message": "...",
      "creature_name_ko": "거북이",
      "creature_emoji": "🐢",
      "creature_description": "오래 사는 존재 — 인내, 지속성, 깊은 방향감"
    }
  ],
  "top4": [...]
}
```

`score`: 0~100. `rank`: 1=가장 높은 욕구, 8=가장 낮은 욕구. `rationale`은
해당 점수의 근거, `reflection_message`는 이 욕구를 선택했을 때 보여줄
개인화된 서술문입니다.

**8가지 욕구 코드 및 해양생물 매핑:**

| 코드 | 한국어 | 해양생물 | 이모지 |
|------|--------|---------|--------|
| `Together` | 소속감 | 물고기 무리 | 🐠 |
| `Safe` | 안전 | 불가사리 | ⭐ |
| `Choice` | 자율 | 해마 | 🌊 |
| `Meaning` | 의미 | 거북이 | 🐢 |
| `Peace` | 평온 | 수달 | 🦦 |
| `Grow` | 성장 | 해파리 | 🪼 |
| `True` | 진정성 | 조개 | 🐚 |
| `Fun` | 재미 | 문어 | 🐙 |

---

### `GET /desire/need-cards/history`

로그인 유저의 욕구 분석 히스토리 목록을 반환합니다 (각 항목의 top4만 포함).

**Query:** `?limit=20&offset=0`

**Response:**
```json
{
  "items": [
    { "result_id": "uuid", "session_id": "uuid", "created_at": "2026-01-01T00:00:00", "top4": [...] }
  ],
  "total": 12
}
```

---

### `GET /desire/need-cards/last-selection`

로그인 유저가 마지막으로 선택한 욕구 하나를 반환합니다. 선택 이력이 없으면
`404`.

**Response:** `POST /desire/need-cards/selection`과 동일 형태.

---

### `POST /desire/need-cards/selection`

사용자가 선택한 욕구 **1개**를 `UserNeedSelection`으로 저장하고, 해당 욕구의
UI 렌더링 메타데이터 + 개인화 서술(reflection_message)을 반환합니다.
과거 버전과 달리 리스트가 아닌 단일 코드를 받으며, 이제 DB에 저장됩니다.

**Request:**
```json
{ "selected_need": "Meaning", "session_id": "uuid" }
```

`session_id`는 선택 근거가 된 분석 결과를 정확히 찾기 위한 값으로, 생략하면
유저의 가장 최근 분석 결과로 폴백합니다.

**Response:**
```json
{
  "code": "Meaning",
  "label_ko": "의미",
  "label_en": "Meaning",
  "description": "행동과 노력이 가치 있고 의미 있다고 느끼고 싶음.",
  "icon": "meaning",
  "creature_name_ko": "거북이",
  "creature_emoji": "🐢",
  "creature_description": "오래 사는 존재 — 인내, 지속성, 깊은 방향감",
  "reflection_message": "..."
}
```

---

## 6. 태스크 (`/tasks`)

모든 엔드포인트는 `Authorization: Bearer {token}` 필요.

### `GET /tasks`

사용자의 태스크 목록을 반환합니다.

---

### `POST /tasks`

태스크를 생성합니다.

**Request:**
```json
{
  "title": "오늘 저녁 10분 산책하기",
  "description": "감정 환기를 위한 가벼운 산책"
}
```

---

### `GET /tasks/{task_id}`

태스크 한 건을 조회합니다.

---

### `PATCH /tasks/{task_id}`

태스크 제목/설명을 수정합니다.

**Request:**
```json
{ "title": "수정된 제목", "description": "수정된 설명" }
```

---

### `PATCH /tasks/{task_id}/complete`

태스크를 완료 처리합니다. `is_completed = true`, `completed_at` 기록.

---

### `DELETE /tasks/{task_id}`

태스크를 삭제합니다.

**Response:** `{ "ok": true }`

---

### `POST /tasks/gpt`

LLM이 일반 프롬프트 기반으로 태스크를 추천·생성합니다.

---

### `POST /tasks/gpt/by-session`

특정 세션의 대화 내용을 기반으로 LLM이 태스크를 추천·생성합니다.

**Request:**
```json
{
  "session_id": "uuid",
  "n": 3,
  "recent_steps_limit": 20,
  "max_history_chars": 3000
}
```

**Response:** 생성된 Task 배열

---

## 7. 헬스체크 (`/health`)

| 엔드포인트 | 설명 |
|------------|------|
| `GET /health` | 기본 상태 확인 (`app/backend/main.py`) |
| `GET /health/db` | DB 연결 + 필수 테이블 존재 확인 |
| `GET /health/llm` | LLM 응답 확인 (blocking, 5/min 레이트리밋) |
| `GET /health/llm/stream` | LLM 스트리밍 확인 (5/min 레이트리밋) |

---

## 8. GitHub 배포 웹훅 (`/webhook/github`)

### `POST /webhook/github`

GitHub push/PR merge 이벤트를 받아 Render 배포를 트리거하고 Discord로 결과를
알립니다. `main` push → 운영(PROD) 배포, `develop` push → 테스트(TEST) 배포(둘 다 문서만 바꾼 push는 배포하지 않음, `DEPLOYMENT.md` 참조),
`main`으로 merge된 PR → 운영 채널로 커밋 기록 파일 전송. `GITHUB_WEBHOOK_SECRET`이
설정된 경우 `X-Hub-Signature-256` HMAC 서명 검증을 통과해야 처리됩니다. 자세한
환경변수는 `DEPLOYMENT.md` 참조.

---

## 9. 프롬프트 연구 API (`/prompts`, 테스트 런타임 전용)

감정대화 시스템 프롬프트(`system`)와 태스크 추천 프롬프트(`task`)를 조회·수정합니다
(`app/backend/routers/prompts.py`). **인증이 없으므로** 테스트 런타임
(Render 테스트 서비스 `Deep_me_test_server`/`srv-d9j0musm0tmc73a7ntv0` 또는
`APP_ENV=development/local`, `app/backend/core/runtime_env.py`)에서만
동작하고, 그 외(운영 서버 포함)에서는 모든 경로가 `404`입니다. 저장한 프롬프트는
`promptrevision` 테이블에 이력으로 쌓이고 저장 즉시 다음 대화부터 적용되며,
재배포 후에도 유지됩니다. 운영 서버는 저장값을 읽지 않고 항상 파일 프롬프트를 씁니다.

| 엔드포인트 | 설명 |
|------------|------|
| `GET /prompts/{system\|task\|judge}` | 현재 적용 중인 프롬프트 |
| `PUT /prompts/{system\|task\|judge}` | 프롬프트 저장 (body `{ "content": "..." }`, 앞뒤 공백 제거, 최대 50KB, 20/min) |
| `DELETE /prompts/{system\|task\|judge}` | 파일 기본값(`resources/*.txt`)으로 초기화 (이력에 남음, 20/min) |
| `GET /prompts/{system\|task\|judge}/history?limit=50` | 저장 이력 최신순 (`limit` 1~200) |

**Response (GET/PUT/DELETE):**
```json
{
  "type": "system",
  "content": "...",
  "sha256": "hex",
  "updated_at": "2026-10-18T00:00:00+00:00",
  "source": "db"
}
```
`source`는 `db`(저장된 프롬프트) 또는 `file`(파일 기본값)입니다.

**Response (history):** `[{ "revision_id": 3, "content": "..." | null, "sha256": "hex" | null, "created_at": "...", "is_reset": false }]`

**에러:** `400 content_empty`, `400 content_too_large`, `422`(알 수 없는 프롬프트 타입)

---

## 10. 공통 에러 응답

```json
{ "detail": "에러 메시지" }
```

| 코드 | 의미 |
|------|------|
| `400` | 잘못된 요청 파라미터 |
| `401` | 인증 필요 또는 토큰 만료 |
| `403` | 권한 없음 (다른 사용자 리소스 접근) |
| `404` | 리소스 없음 |
| `409` | 이미 존재하는 리소스 (예: 세션당 카드 1건 제약 충돌) |
| `422` | Pydantic 유효성 검사 실패 |
| `500` | 서버 내부 오류 |
| `502` | LLM 응답 생성 실패 |
