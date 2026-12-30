# 시스템 아키텍처

---

## 1. 전체 구조

Deep_me V2는 **단일 FastAPI 앱** 안에 세 논리적 서비스 패키지(backend/analyze/desire)를
라우터 단위로 얹은 구조입니다. `app/analyze`, `app/desire`는 별도로 마운트된 서브앱이
아니라, `app.main`에서 `include_router(..., prefix="/analyze")` /
`include_router(..., prefix="/desire")`로 라우터만 등록됩니다. 하나의 Uvicorn
프로세스가 하나의 PostgreSQL DB를 바라보며 모든 요청을 처리합니다.

```
┌─────────────────────────────────────────────────────┐
│                   Uvicorn (Port 8000)               │
│                                                     │
│  app/main.py  ← FastAPI 앱 본체 + 라우터 include     │
│  ├── app.backend.main:app  가 실제 FastAPI() 인스턴스 │
│  │     (인증/감정대화, prefix 없음)                    │
│  ├── /analyze  app.analyze.routers.*  (분석카드/만족도) │
│  └── /desire   app.desire.routers.need_card  (욕구분석) │
└─────────────────────────────────────────────────────┘
         │                         │
    REST + WebSocket           PostgreSQL
```

`app/main.py` 전체:

```python
from app.backend.main import app as app

from app.analyze.routers import cards as cards_router
from app.analyze.routers import satisfaction as satisfaction_router
from app.desire.routers.need_card import router as need_card_router

app.include_router(cards_router.router, prefix="/analyze")
app.include_router(satisfaction_router.router, prefix="/analyze")
app.include_router(need_card_router, prefix="/desire")
```

과거에 있던 `app/backend/demo_ui/`(서버 렌더링 QA 데모)와 `app/analyze/main.py` /
`app/analyze/db.py`(서브앱 흉내를 내던 파일)는 제거되었습니다.

---

## 2. 서비스별 역할

### 2.1 Backend Service (`app/backend/`)

핵심 서비스. 인증, 사용자, 감정 대화를 담당합니다.

```
app/backend/
├── main.py                  # FastAPI 앱 생성, CORS, 레이트리미터, 라우터 등록
├── core/
│   ├── tokens.py            # JWT 생성/검증, 리프레시 토큰 해시/쿠키
│   ├── prompt_loader.py      # 시스템/액티비티 프롬프트 로드 (resources/*.txt)
│   ├── greeting_loader.py    # 인사 문구 목록 로드 (resources/greeting_messages.txt)
│   ├── logging_config.py     # 로깅 설정, Discord 에러 웹훅 전송
│   ├── deletion_scheduler.py # 회원 탈퇴 유예 삭제 백그라운드 스케줄러(APScheduler)
│   └── rate_limit.py         # slowapi 레이트 리미터
├── models/
│   ├── user.py                # User SQLModel
│   ├── greeting_message.py    # GreetingMessageStat (인사 문구 선택 횟수 카운터)
│   ├── task.py                 # Task SQLModel (추천 기능 삭제로 새로 저장하지 않음. 기존 행만 남음)
│   └── refresh_token.py       # RefreshToken SQLModel
├── schemas/
│   └── emotion.py             # 감정 대화 REST/WS 요청·응답 Pydantic 스키마
├── routers/
│   ├── auth.py                 # /auth/* (Google OAuth, 토큰 갱신/취소)
│   ├── discord_interactions.py # /discord/interactions (Discord 지표 명령)
│   ├── emotion.py              # /emotion/sessions (기록 목록)
│   ├── emotion_ws.py           # /ws/emotion (WebSocket 핸들러)
│   ├── health_llm.py           # /health/* (llm 관련)
│   ├── prompts.py              # /prompts/* (테스트 런타임 전용 프롬프트 연구 API)
│   └── user.py                  # /me (DELETE 탈퇴 예약, GET /me/bearer)
├── services/
│   ├── llm_service.py          # LLM 추상화 레이어, stream_noa_response
│   ├── ws_protocol.py          # WebSocket 메시지 파싱/토큰 추출, MSG_* 상수
│   ├── ws_session_service.py   # 세션 생명주기 관리 (생성/스텝 커밋/종료)
│   ├── ws_streaming.py         # 스트리밍 전송 버퍼(백프레셔), OutboundWSChannel
│   ├── stream_bridge.py        # LLM 청크 스트림을 async iterator로 브릿지
│   ├── ws_post_actions.py      # 세션 종료 후 비동기 작업 실행 (분석카드/욕구카드)
│   ├── ws_utils.py             # transcript 변환, 로그 마스킹, 안전 유틸리티
│   ├── greeting_service.py     # 오프닝 인사 문구 선택 (power-of-two-choices)
│   ├── close_policy.py         # [[CONFIRM_CLOSE]] 토큰 감지 및 종료 정책
│   ├── convo_policy.py         # 액티비티 턴 판정·중복 제안 방지
│   ├── account_deletion.py     # 회원 탈퇴 유예 삭제 로직 (delete_account/sweep_due_account_deletions)
│   └── web_test_user.py        # 토큰 없을 때 웹 테스트용 익명/폴백 유저 처리
└── resources/
    ├── system_prompt.txt        # 감정 대화 시스템 프롬프트(노아). 사용자 메시지 끝 [진행 메모]를 따른다
    ├── claude_style.txt         # Claude가 노아 답을 쓸 때만 시스템 프롬프트 뒤에 붙는 말투 지시
    ├── judge_prompt.txt         # 판단기 프롬프트. 대화 전체를 보고 JSON을 내며, 서버가 [진행 메모]로 변환
    ├── task_prompt.txt          # 태스크(액티비티) 제안 프롬프트
    └── greeting_messages.txt    # 세션 오픈 시 서버가 먼저 보내는 인사 문구 목록
```

### 2.2 Analyze Service (`app/analyze/`)

감정 대화 세션의 transcript를 분석해 **분석카드(AnalysisCard)** 를 생성하고,
세션 만족도(SatisfactionRating)를 저장합니다.

```
app/analyze/
├── config.py             # 모델명/온도 등 설정 (app.core.llm_settings 사용)
├── schemas.py             # 카드/만족도 관련 Pydantic 스키마
├── models.py               # AnalysisCard, SatisfactionRating SQLModel
├── routers/
│   ├── cards.py            # GET /api/sessions/{id}/cards 라우터
│   └── satisfaction.py     # /api/sessions/{id}/satisfaction 라우터
└── services/
    ├── card_store.py        # 세션 대화 → 카드 생성·저장 (WS 세션 종료 후처리가 호출)
    ├── llm_card.py          # LLM을 통한 카드 생성 (JSON mode)
    ├── card_content.py      # 카드 본문이 "의미 있는 내용"인지 판정 (빈 카드 필터링)
    ├── prompt_loader.py     # 카드 생성용 프롬프트 로드
    └── risk.py               # 위험 표시: 판단기의 위험 판단 + 사용자가 직접 한 말 (MEDIUM/HIGH)
```

`app/analyze`는 자체 FastAPI 앱이나 DB 세션 팩토리를 갖지 않습니다 — DB는
`app/db/session.py`를 공유하고, 라우터는 `app/main.py`에서 prefix만 붙여 등록됩니다.

### 2.3 Desire Service (`app/desire/`)

대화 내용에서 **8가지 심리경제학적 욕구**를 분석하고, 사용자가 최종적으로 선택한
욕구(UserNeedSelection)를 저장합니다.

```
app/desire/
├── core/
│   ├── config.py               # 모델명 등 설정
│   ├── needs_definitions.py    # 8가지 욕구 코드·메타데이터(라벨/설명/해양생물) 정의
│   └── prompt_loader.py        # 욕구 분석 프롬프트 로드
├── models/
│   └── need_card.py            # NeedCardResult, NeedCardScore, UserNeedSelection SQLModel
├── schemas/
│   └── need_card.py             # 욕구 카드 요청/응답 Pydantic 스키마
├── crud/
│   └── need_card.py             # DB 조회/저장 함수 (히스토리, 마지막 선택 등)
├── routers/
│   └── need_card.py             # /need-cards/* 라우터
└── services/
    ├── need_analyzer.py         # LLM 욕구 분석 (0~100점 채점, 순위 도출)
    ├── llm_client.py             # desire 전용 LLM 클라이언트
    └── reflection_writer.py     # 개인화된 서술(reflection_message) 생성
```

### 2.4 Core (`app/core/`)

세 서비스(backend/analyze/desire)가 공유하는 계층입니다. LLM 추상화·설정 외에,
인증 의존성과 감정 세션 도메인 모델도 이곳에 있습니다 — analyze/desire는
`app.backend` 내부를 직접 import하지 않고 `app.core`만 참조합니다.

```
app/core/
├── auth.py                # get_current_user(탈퇴 예약·삭제 계정 401)/get_token_user(토큰만, DELETE /me)/get_current_user_optional (FastAPI Depends)
├── jwt.py                  # 액세스 토큰 검증(decode_access_token)
├── llm_settings.py       # LLM_MODEL/TEMPERATURE/MAX_TOKENS/TIMEOUT 공용 로더 (레거시 이름 폴백 포함)
├── models/
│   └── emotion.py          # EmotionSession, EmotionStep — backend/analyze/desire 공유 도메인 모델
└── llm/
    ├── factory.py         # LLM_PROVIDER 값에 따라 프로바이더 생성
    ├── base.py             # BaseLLMProvider 추상 클래스
    ├── types.py            # 공용 타입 정의
    ├── providers.py        # 프로바이더 레지스트리
    ├── openai_provider.py     # OpenAI 구현체
    └── anthropic_provider.py  # Anthropic 구현체
```

backend→analyze(`account_deletion.py`), backend→desire(`ws_post_actions.py`),
desire→analyze(`reflection_writer.py`)의 역방향 참조는 여전히 존재하지만, 이는
회원 탈퇴 시 연관 데이터 정리나 세션 종료 후 후처리 트리거처럼 상위 오케스트레이션
성격의 호출이라 함수 내부 지연(lazy) import로 처리되어 있고 모듈 최상위 순환
의존은 없습니다.

### 2.5 DB (`app/db/`)

```
app/db/
├── session.py    # 엔진/세션 팩토리, DATABASE_URL 정규화, get_session/session_scope
└── health.py     # check_db_tables, health_db_response (/health/db에서 사용)
```

`CORE_REQUIRED_TABLES = (user, emotionsession, emotionstep)`,
`ANALYZE_REQUIRED_TABLES = CORE_REQUIRED_TABLES + (analysiscard,)` 로 정의되어
있으며, 시작 시 및 `/health/db`에서 이 테이블들의 존재 여부를 확인합니다.

세션은 동기(SQLAlchemy `Session`)입니다. 라우트는 일반 `def`로 두면 FastAPI가 스레드풀에서 실행합니다. `async def` 라우트에서
DB를 쓰면 `run_in_threadpool`(WS는 `ws_session_service.with_db`)로 넘깁니다. 이벤트 루프에서 바로 부르면 그 DB 왕복 동안 같은
프로세스의 감정대화 스트리밍이 함께 멈춥니다(#126). ruff의 `ASYNC` 규칙은 세션 호출을 잡지 못해 리뷰로 확인합니다.

---

## 3. 감정 대화 WebSocket 흐름

과거에는 클라이언트가 `MSG_OPEN`을 보내야 세션이 열렸지만, 현재는 **연결 직후
서버가 인증 토큰만으로 자동으로 세션을 열고, 사용자 입력 없이 먼저 인사 메시지를
보냅니다** (`app/backend/routers/emotion_ws.py`의 `_bootstrap_open_if_possible`).

```
Client                              Server
  │── WS connect (token) ─────────>│ 토큰 검증(쿼리/헤더/쿠키), 세션 자동 생성
  │<─ open_ok (session_id) ─────── │
  │                                 │ (1~2초 랜덤 딜레이 후)
  │<─ message_start ─────────────── │ 서버가 먼저 인사 문구 전송
  │<─ message (greeting text) ──── │ (greeting_service: power-of-two-choices 선택)
  │<─ message_end ──────────────── │
  │                                 │
  │── message (text) ─────────────>│ EmotionStep(user) 저장
  │<─ message_start ──────────────  │
  │<─ message_delta ──────────────  │ 노아 답 전체(다 받아 다듬은 뒤 한 번에)
  │<─ message ───────────────────── │ 전체 응답 텍스트
  │<─ message_end ────────────────  │ EmotionStep(assistant) 저장
  │                                 │
  │  (반복. 길이는 흐름 규칙이 마무리로 이끎) │
  │                                 │
  │── close 또는 [[CONFIRM_CLOSE]] 감지 ─→│ 세션 ended_at 기록
  │<─ close_ok ────────────────────  │ ↓ 비동기 실행
  │                                 │ · 분석카드 생성 (analyze)
  │                                 │ · 욕구카드 생성 (desire, 응답 알림 없음)
  │<─ analysis_card_ready(card) ── │ 또는 analysis_card_failed
  │                                 │
  │── ping ───────────────────────>│ 하트비트
  │<─ pong ────────────────────────  │
```

재연결 때 앱이 쿼리 `session_id`로 기존 세션을 보내면, 본인의 사용자 턴 1개 이상인 세션에 다시 붙어 `open_ok`만 보내고
인사는 생략합니다. 이전 연결이 그 사이 세션을 닫았으면 `close_ok`와 분석 카드를 다시 보냅니다(자세한 규칙은 `API.md`의 "재연결").

**핵심 변경점 (과거 문서 대비)**

1. `MSG_OPEN`은 이제 클라이언트가 보낼 필요가 없습니다 — 재전송해도 이미 열린
   `open_ok`를 다시 돌려줄 뿐입니다.
2. 스트리밍 메시지 타입은 `stream_chunk`/`stream_end`가 아니라
   `message_start` → `message_delta`(부분) → `message`(전체 텍스트) →
   `message_end` 입니다.
3. `close_confirm_needed` / `MSG_CONFIRM_CLOSE` 2단계 확인 흐름은 현재 라우터
   코드에서 사용되지 않습니다. `MSG_CLOSE`(또는 `[[CONFIRM_CLOSE]]` 자동 감지)가
   오면 바로 `finalize_close`가 실행되어 세션이 종료됩니다.
4. 세션 종료 시 **분석카드뿐 아니라 욕구카드(need card)도 자동 생성**됩니다
   (`ws_post_actions.generate_need_card_async`). 욕구카드 생성은 실패해도 소켓
   메시지를 별도로 보내지 않고 로그만 남깁니다.
5. 판단기 흐름을 끈 경우(`JUDGE_ENABLED=false`)에만, 대화 중 "액티비티 턴"
   (`convo_policy.is_activity_turn`, "무기력"·"힘들" 같은 키워드)으로 판단되면 액티비티 제안 프롬프트를
   노아에게 합칩니다. 흐름이 켜져 있으면(기본) 데모 1.2에 없는 개입이라 하지 않습니다.
6. `[[CONFIRM_CLOSE]]` 마커는 `user_order`가 `MIN_CLOSE_ORDER`(기본 16) 미만인
   이른 턴에서 감지되면 LLM 오발생으로 간주해 무시됩니다(판단기가 마무리 동의를
   확인한 턴은 예외).
7. **판단기 + 대화 흐름**: 매 사용자 메시지마다 노아 응답 전에 `judge_service.run_judge`가
   대화 전체(최대 `JUDGE_MAX_MESSAGES`)를 보고 JSON을 만듭니다. 입력은 `[카드 항목]`
   (나옴/물어봤지만 답 없음/아직)과 `[남은 항목]`, `[대화]`입니다. 판단기는 "무엇이 보이는지"만
   말하고, 언제 무엇을 시킬지는 서버의 `convo_flow.decide_flow`(데모 HTML 1.2의 `sendUser()` 규칙)가
   정해 `[진행 메모: ...]`로 마지막 사용자 메시지 끝에 붙입니다(DB 미저장). 상태
   (자유→제안함→정리→마무리, 사용 횟수 등)는 `EmotionSession.flow_state`에 저장하며, 응답을 보내고
   커밋한 뒤에만 저장하므로 버려진 턴은 상태에 남지 않습니다.
   - 정리 제안: 사용자 4번째 말부터 판단기 `offer`일 때 1번. 사용자가 싫다고(`accept=아니오`) 하지 않으면
     정리를 시작합니다(하던 얘기를 이어 가도 수락으로 봄, 데모·가이드와 같음). 판단기가 실패해 답을 모를 때만
     자유 대화로 돌아가고, 싫다고 하면 다시 제안하지 않습니다.
   - 짚기: 대화 중 1번, 사용자 5번째 말부터, 정리 시작 직후 턴 제외. 자유 대화에서는 판단기가
     정리 제안 신호(`offer`)를 한 번 이상 낸 뒤에만.
   - 깊이("더 들어가 볼 것"): 대화당 2번, 직전과 2턴 이상 간격, 3번째 말부터.
     "이어갈 거리"는 별도 기본 메모(횟수 제한 없음). 판단기가 노아 대사처럼 쓴 칸(`?`, `!`, 감탄사)은 버립니다.
   - 정리 중 우선순위: 짚기 → 물어볼 것(`ask`) → 더 들어가 볼 것 → 이어갈 거리.
     남은 항목에는 `신체반응`도 포함(판단기가 고를 때만 묻고, 마무리 판정엔 안 씀).
     필수 항목(상황·감정·생각·기준·대처행동)을 다 묻거나 정리 시작 뒤 `FLOW_DEEP_MAX_TURNS`(9)턴을 넘기면
     마무리로 갑니다. 판단기 `wrap`은 위험한 말이 없는 자유 대화에서만 쓰고,
     위험한 말이 나온 대화에서는 사용자가 그만하자고 직접 말했는지(`stop`)만 봅니다.
   - 자유 대화: 첫 말 메모, 짧고 흐린 답이면 문 열기, 사용자 말 `FLOW_MAX_TURNS`(14)번째부터
     짧은 답이면 마무리 질문, +8번째에는 노아가 먼저 끝냄. 마무리를 한 번 거절하면 다음엔
     묻지 않고 먼저 끝냄(거절 뒤 3턴은 마무리를 꺼내지 않음).
   - 정리 마무리 차례: 핵심(판단기 `insight` 포함) → 바람(판단기 `ask` 포함, 이미 나왔으면 생략) →
     해주고픈말 → 마무리 → 끝인사. 3턴 안에 짚었으면 핵심도 생략.
   - 끝인사/먼저끝내기 턴은 `MIN_CLOSE_ORDER`를 무시하고, 노아가 `[[CONFIRM_CLOSE]]`를 빠뜨려도
     서버가 세션을 종료합니다.
   - 판단기 실패·타임아웃은 빈 판단으로 진행합니다(첫 말 메모, 길이 상한 등 서버 규칙은 동작).
     단 마무리 직전에 판단기가 실패하면 동의 여부를 모르므로 끝내지 않고 보류합니다.
     `risk`는 흐름을 멈추는 안전 메모(109 안내, 이모지 없음)만 붙입니다. 한 번이라도 나오면 턴 성공과 상관없이 `flow_state.risk`에 바로 남아 분석 카드의 위험 표시(`risk_flag`)에 쓰입니다. 나온 항목(`covered`)·바람·정리 제안 신호(`signals`)를 쌓고 단계는 그대로 두며
     (정리 제안에 답할 차례였거나 마무리 중이었다면 거두고 자유 대화로 돌아감), 이 턴에는 고르기 질문·감정 말 고쳐 쓰기를 하지 않습니다
     ("~해서가 아니라" 고쳐 말하기만 고쳐 씀, 데모와 같음).
     판단기는 `risk`를 방금 한 말만 보고 정합니다. 스스로를 해칠 생각이나 계획, 준비가 있는지, 약이나 위험한 물건이 가까이 있는지 물은 말에 위험한 답(`risk`)을 하면 그 턴에는 급한 위험처럼 돕습니다(`SAFETY_URGENT`). `urgent` 상태로 남기지는 않습니다. 위험한 말이 이어져도 바로 앞 답에서 109를 알렸으면 번호를 되풀이하지 않고 안전을 묻습니다(급한 위험이거나 판단기가 실패하면 그대로 안내).
     새 위험 신호가 없으면 계획·곁에 있는 사람·알릴 사람을 하나씩 묻고, 다 물은 뒤에는
     듣기와 안전 확인(지금도 그 생각이 드는지 묻기, 도움받을 방법 하나 권하기)을 번갈아 합니다. 더 버티기 힘들다고 하면(`strained`) 바로 확인합니다.
     사용자가 안전하다고 하면(`safety_ok`) 그 얘기를 따라가고(`AFTER_SAFETY`) 그다음부터 평소 흐름으로 돌아갑니다.
     위험한 말이 없던 대화라도 `strained`인 말부터 `STRAINED_HOLD_TURNS`(3)턴은 노아가 먼저 마무리를 묻거나 끝내지 않습니다(사용자가 그만하자고 하면 마무리를 막 거절한 때가 아닌 한 바로 마무리).
     마무리하려던 턴이었으면 그 말이 어떤 상태라는 뜻인지 묻습니다. 버티는 의미가 없다는 말(`hopeless`)이면 마무리하던 때가 아니어도, 그만하자고 했어도 먼저 살고 싶지 않다는 생각까지 드는지 묻습니다. 다만 "버티는 게 무슨 의미가 있나"라는 말만 처음 하면(일 얘기인지 사는 얘기인지 알 수 없음), 판단기가 위험으로 봐도 먼저 무슨 일이 있었는지 묻고 다음 말부터 그대로 판단합니다(`asks_what_happened`, 앞에서 위험한 말이 있었으면 해당 없음). 그 뒤 위험한 말이 없으면 판단기가 "버티는 게…"나 죽음·자해 얘기를 다시 물으라고 적은 것은 노아에게 넘기지 않습니다. `hopeless`로 물은 바로 다음 턴에 또 그런 말을 하거나, 위험한 말 뒤 안전하다고 하지 않은 채 끝내려 하면서 그런 말을 하면 위험한 말로 봅니다. 그 질문 바로 다음 턴에 판단기가 실패하면 109를 안내합니다. 마무리할지 물은 뒤 버티기 힘들다고 했다가 다시 그만하자고 하면 되묻지 않고 인사하고 끝냅니다(위험한 말이나 `hopeless`로 물은 적이 있거나, 그만하자면서 또 버티기 힘들다고 하면 다시 묻습니다). 사용자가 그만하려 하면 단계와 상관없이 마무리를 묻고, 끝인사에서 109를 한 번 더 안내한 뒤 닫습니다.
     이런 대화는 노아가 먼저 끝내지 않고(길이 상한도 위험한 말 뒤 3턴은 미루고 그다음엔 묻기만 함), 흐름이 종료를 지시한 턴이 아니면 `[[CONFIRM_CLOSE]]`가 와도 닫지 않습니다.
     판단기가 실패하면 사용자가 직접 한 말(`risk.py`)로 대신 판단하고, 안전 안내 바로 다음 턴이면 한 번 더 안내합니다.
   - 노아가 받는 이력(`WS_HISTORY_TURNS`)이 잘린 대화에서는 판단기의 `context`를
     `기억할 앞 이야기(다시 말하지 않기): ...`로 메모 맨 앞에 넣습니다(종료 턴 제외).
   - `message_start`는 판단기 호출 전에 보냅니다(판단이 길어도 클라이언트가 입력 중 표시 가능).
   - 매 턴 `WS flow` 로그에 판단 성공 여부/소요 시간/단계/종료 여부가 남습니다. `FLOW_MEMO_LOG=true`로 켜면(기본 false)
     판단 JSON과 진행 메모 내용(사용자 말이 섞임)도 함께 남습니다. 사용자 메시지 원문은 이 값과 상관없이 남기지 않습니다(글자 수만).
   - 서버 문구(`flow_phrases.py`)는 데모 HTML의 문구를 옮긴 것입니다. 다만 '해주고픈말'은 지금도 이어지는 고민에도 맞게
     "그때의 너"로 못 박지 않고 사용자가 얘기한 때에 맞는 호칭 하나로만 부르며 노아가 해줄 말을 먼저 꺼내지 않게 했고, '마무리'는 해준 말을 평가하지 않고 받게, '끝인사'는 "가볍게" 같은 말 없이
     하게 고쳤습니다. `이어갈 거리` 메모에는 "예시나 답을 먼저 내밀지 않기"(`THREAD_NO_GUESS`)를, `물어볼 것` 메모에는
     방금 한 말에 먼저 반응하고 항목 이름("몸")을 쓰지 않으며 방금 답한 건 다시 묻지 않게 하는 `ASK_HINT`를 붙입니다.
   - 노아 답 다듬기(`reply_polish.py`, 데모 ⑤): 노아 답을 끝까지 받은 뒤(유출 방지 검사도 답 전체에 한 번),
     판단기 흐름이 켜져 있으면 "~해서가 아니라" 고쳐 말하기,
     "A야 아니면 B야?" 고르기 질문, 사용자가 쓰지 않은 감정 말, 진행 메모가 "이번엔 ~ 쓰지 않기"로 막은 어미가 있으면
     노아와 같은 모델로 한 번 고쳐 씁니다(`REPLY_REWRITE_TIMEOUT`, 실패하면 초안 사용). 어미 검사는 메모를 만드는
     `convo_flow.endings_in`을 같이 쓰고, 고쳐 쓰는 이유가 무엇이든 막은 어미를 고쳐 쓰기 지시에 함께 넣습니다.
     `WS reply rewrite` 로그에는 규칙 종류(`rules=`), 고친 뒤에도 남은 금지 어미(`ending_left=`)가 남고,
     `FLOW_MEMO_LOG`가 켜져 있으면 초안과 고친 답도 남습니다. 흐름이 꺼져 있어도 아래 규칙 정리는 합니다. 이어 ㅠ, 사용자가 안 웃었는데 붙은 ㅋㅋ, 쉼표(띄어쓰기로),
     목록 밖 이모지와 메모가 허용한 개수를 넘는 이모지, 줄바꿈을 정리하고 `message_delta` 하나로 보냅니다.
     앱은 delta를 화면에 바로 그리지 않고 `message_end`에서 모아 보여 주므로 화면 동작은 같고,
     고쳐 쓰는 턴만 그 호출 시간만큼 늦어집니다.

**자동 종료 조건**: 모델 응답 텍스트 마지막에 `[[CONFIRM_CLOSE]]` 문자열이
포함되면 서버가 이를 제거하고 세션을 자동으로 종료·분석합니다
(`close_policy.StreamingConfirmCloseFilter`가 청크 경계를 넘는 마커도 감지).

---

## 4. 인증 흐름

```
Client                              Server                         Google
  │── POST /auth/google ──────────────>│                               │
  │   {id_token: "..."}                │── GET tokeninfo?id_token ────>│
  │                                    │<─ {aud, iss, email, name} ───  │
  │                                    │ aud/iss 검증, User 없으면 auto-create │
  │                                    │ AccessToken 발급 (JWT_SECRET_KEY) │
  │                                    │ RefreshToken 발급 (JWT_REFRESH_SECRET, DB 저장) │
  │<── {access_token, ...} ─────────── │
  │    Set-Cookie: __Host-deepme_rtok  │
  │                                    │
  │  (ACCESS_TOKEN_EXPIRE_MINUTES 후 만료, 기본 120분) │
  │── POST /auth/refresh ─────────────>│ RefreshToken 검증
  │   Cookie: __Host-deepme_rtok       │ 토큰 rotation (새 토큰 발급)
  │<── {access_token} ─────────────── │ 이전 토큰 revoked_at 기록
```

Access Token 만료(`ACCESS_TOKEN_EXPIRE_MINUTES`)는 `app/backend/core/tokens.py`가
기본값 120분으로 읽습니다. `POST /auth/google`, `/auth/google/access`
두 경로 모두 동일하게 `_get_or_create_user` →
`issue_tokens_for_user`를 거칩니다.

**재사용 감지**: 이미 revoked된 RefreshToken으로 요청 시 해당 유저의 **모든
RefreshToken 일괄 삭제** (탈취 대응) — `app/backend/core/tokens.py` 참조.

**로그인 끊기**: 운영자가 한 사용자의 토큰을 모두 무효로 할 수 있습니다(`scripts/revoke_user_tokens.py`).
`user.tokens_valid_after`보다 먼저 발급된(`iat`) 토큰은 REST·WebSocket·`/auth/refresh`에서 거절합니다
(`app/core/auth.py`의 `is_token_revoked`). 실행 방법은 `deploy/oracle-prod/README.md`에 있습니다.

---

## 5. LLM 프로바이더 추상화

```python
# app/core/llm/factory.py
def get_llm_provider() -> BaseLLMProvider:
    if settings.LLM_PROVIDER == "anthropic":
        return AnthropicProvider(...)
    return OpenAIProvider(...)  # 기본값

# 사용 예시 (llm_service.py)
provider = get_llm_provider()
async for chunk in provider.stream_chat(messages, ...):
    yield chunk
```

환경변수 `LLM_PROVIDER=anthropic`으로 전환 가능. 코드 변경 불필요.

모델명(`LLM_MODEL`)이 환경변수로 설정되지 않은 경우, 모든 LLM 호출이
`app/core/llm_settings.get_llm_settings()`를 통해 코드 기본값 `DEFAULT_LLM_MODEL`(현재 `gpt-6-luna`)로 폴백합니다.
기능별 설정(출력 상한·타임아웃)은 `app/core/llm/providers.py`의 `_CHAT`/`_CARD`/`_DESIRE`에 있고,
`effective_llm_models()`가 기능별 실제 모델을 계산해 서버 시작 로그에 남깁니다.
`desire` 서비스의 `NEED_CARD_MODEL`(레거시 이름)은 `LLM_MODEL`이 없을 때만 쓰입니다.

---

## 6. 데이터 흐름 요약

```
[WebSocket 연결]
    │
    ▼
서버가 세션 자동 생성 → 오프닝 인사 메시지 자동 전송 (GreetingMessageStat 카운터 갱신)
(재연결로 쿼리 session_id가 오면 기존 세션에 다시 붙고 인사 생략)
    │
    ▼
[사용자 입력] → EmotionStep(user) DB 저장
    │
    ▼
LLM 호출 (스트리밍) → EmotionStep(assistant) DB 저장
    │
    ▼
세션 종료 (close 메시지 또는 [[CONFIRM_CLOSE]] 자동 감지)
    │
    ├──> EmotionSession.ended_at 기록
    │
    ├──> [비동기] analyze 서비스 호출
    │         → EmotionStep 읽기 → LLM JSON mode 카드 생성
    │         → risk.py 위험 레벨 판정 → AnalysisCard DB 저장
    │         → WS analysis_card_ready / analysis_card_failed 전송
    │
    └──> [비동기] desire 서비스 호출 (알림 없음)
              → NeedCardResult/NeedCardScore DB 저장
```
