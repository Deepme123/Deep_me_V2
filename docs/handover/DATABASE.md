# 데이터베이스

---

## 1. 개요

- **DBMS**: PostgreSQL
- **ORM**: SQLModel (SQLAlchemy 2.x + Pydantic 통합)
- **마이그레이션**: Alembic
- **JSONB 컬럼**: PostgreSQL에서만 JSONB 사용, 다른 DB는 JSON으로 폴백

---

## 2. 테이블 목록

| 테이블 | 설명 |
|--------|------|
| `user` | 서비스 사용자 |
| `emotionsession` | 감정 대화 세션 |
| `emotionstep` | 대화 transcript (개별 발화 단위) |
| `analysiscard` | 세션 종료 후 생성되는 분석카드 (구 `emotioncard`, 마이그레이션 0008에서 rename) |
| `satisfactionrating` | 세션별 만족도 평가 (세션당 1건) |
| `task` | 예전 과제 추천이 저장한 실천 과제(기능 삭제로 새로 저장하지 않음) |
| `refreshtoken` | JWT 리프레시 토큰 (rotation + 재사용 감지) |
| `need_card_result` | 욕구 분석 실행 단위 (session_id 연결) |
| `need_card_score` | 욕구 분석 8개 점수 행 (result_id 연결) |
| `user_need_selection` | 사용자가 최종 선택한 욕구 코드 (session_id 연결 가능) |
| `greetingmessagestat` | 세션 오픈 인사 문구별 선택 횟수 카운터 |
| `promptrevision` | 테스트 서버 프롬프트 연구용 수정 이력 (append-only, 테스트 런타임에서만 읽힘) |
| `deletionfeedback` | 탈퇴 사유(사용자 삭제 뒤에도 남음, FK 없음) |

---

## 3. 테이블 상세

### 3.1 `user`

```sql
user_id    UUID        PK  DEFAULT gen_random_uuid()
name       VARCHAR
email      VARCHAR     UNIQUE INDEX
created_at TIMESTAMP   DEFAULT now()
deletion_requested_at TIMESTAMP NULL  -- 탈퇴 예약 시각(마이그레이션 0016). 유예(ACCOUNT_DELETION_GRACE_MINUTES)가 지나면 스케줄러가 삭제
tokens_valid_after TIMESTAMP NULL  -- 이 시각 전에 발급된 토큰은 무효(마이그레이션 0025). NULL이면 막지 않음
```

### 3.2 `emotionsession`

```sql
session_id        UUID     PK
user_id           UUID     FK → user.user_id
started_at        TIMESTAMP
ended_at          TIMESTAMP   NULL  -- NULL이면 진행 중
emotion_label     VARCHAR     NULL  -- 분석 결과 감정 레이블
topic             VARCHAR     NULL
trigger_summary   VARCHAR     NULL
insight_summary   VARCHAR     NULL
flow_state        JSONB       NULL  -- 대화 흐름 상태(판단기 단계·마무리 위치 등). 매 턴 저장·재접속 시 복원(마이그레이션 0022)
```

### 3.3 `emotionstep`

대화의 개별 발화를 저장합니다. 분석카드 생성의 입력 소스입니다.

```sql
step_id     UUID     PK
session_id  UUID     FK → emotionsession.session_id  ON DELETE CASCADE
step_order  INTEGER               -- 발화 순서 (0부터 시작)
step_type   VARCHAR               -- "user" | "assistant" | "activity_suggest" | "cancel_close" 등
user_input  VARCHAR               -- 사용자 발화 원문
gpt_response VARCHAR             -- AI 응답 원문
created_at  TIMESTAMP
insight_tag VARCHAR  NULL

UNIQUE(session_id, step_order)   -- 순서 중복 방지
```

### 3.4 `analysiscard`

LLM이 생성한 심리 분석 결과를 저장합니다. `session_id`에 유니크 제약이 있어
세션당 카드 1건만 존재합니다(마이그레이션 0009).

```sql
card_id            UUID     PK
session_id         UUID     FK → emotionsession.session_id  UNIQUE
created_at         TIMESTAMP

-- LLM 생성 필드 (전부 NULL 가능)
summary            VARCHAR
core_emotions      JSONB    -- 배열: [{"primary": "불안", "sub": ["초조"], "quote": "...", "reasoning": ["..."]}]
situation          VARCHAR  -- 레거시 필드 (situation_steps로 대체됨)
situation_steps    JSONB    -- 배열: [{"title": "...", "description": "...", "interpretations": ["..."]}], 최대 2개
emotion            VARCHAR
thoughts           JSONB    -- 감정별 생각 그룹 구조 (마이그레이션 0010에서 String→JSONB)
physical_reactions JSONB    -- 배열: [{"title": "...", "description": "...", "primary": "불안"}], 최대 4개
behaviors          VARCHAR
behavior_patterns  JSONB    -- 배열: [{"title": "...", "items": ["..."], "primary": "불안"}]
coping_actions     JSONB    -- 배열: ["...", ...]
tags               JSONB    -- 배열: ["직장스트레스", "관계"]
insight            VARCHAR

-- 위험 평가
risk_flag          BOOLEAN  DEFAULT false
risk_level         VARCHAR  NULL   -- "MEDIUM" | "HIGH" ("LOW"는 #203 이전 카드에만 있음. 흔한 감정 표현에 붙던 값)

exportable         BOOLEAN  DEFAULT true
```

### 3.5 `satisfactionrating`

```sql
rating_id   UUID     PK
session_id  UUID     FK → emotionsession.session_id  UNIQUE
rating      INTEGER
created_at  TIMESTAMP
updated_at  TIMESTAMP
```

### 3.6 `task`

```sql
task_id       UUID     PK
user_id       UUID     FK → user.user_id
title         VARCHAR
description   VARCHAR  NULL
is_completed  BOOLEAN  DEFAULT false
created_at    TIMESTAMP
completed_at  TIMESTAMP NULL
```

### 3.7 `refreshtoken`

```sql
jti          VARCHAR  PK           -- JWT ID (고유 식별자)
user_id      UUID     FK → user.user_id
token_hash   VARCHAR               -- SHA-256 해시
created_at   TIMESTAMP
expires_at   TIMESTAMP
revoked_at   TIMESTAMP  NULL       -- NULL이면 유효
replaced_by  VARCHAR    NULL       -- rotation chain 추적
ip           VARCHAR    NULL
user_agent   VARCHAR    NULL
```

### 3.8 `need_card_result`

욕구 분석 1회 실행 단위입니다. `emotionsession`과 1:1 또는 1:N 관계입니다.

```sql
result_id   UUID      PK
session_id  UUID      FK → emotionsession.session_id  ON DELETE CASCADE
created_at  TIMESTAMP
```

### 3.9 `need_card_score`

욕구 분석 결과의 8개 욕구 점수를 행 단위로 저장합니다.

```sql
score_id            UUID     PK
result_id           UUID     FK → need_card_result.result_id  ON DELETE CASCADE
code                VARCHAR  -- NeedCode: Choice | Safe | Together | Fun | Meaning | True | Peace | Grow
score                INTEGER  -- 0~100
rank                 INTEGER  -- 1(최우선) ~ 8(최하위)
rationale            VARCHAR  DEFAULT ''  -- 점수 근거. 새로 만들지 않아 예전 행에만 값이 있음 (마이그레이션 0012)
reflection_message   VARCHAR  DEFAULT ''  -- 선택 시 보여줄 개인화 서술 (마이그레이션 0013)
```

### 3.10 `user_need_selection`

사용자가 최종적으로 선택한 욕구 코드를 저장합니다.

```sql
selection_id     UUID      PK
user_id          UUID      FK → user.user_id  ON DELETE CASCADE
selected_codes   JSONB     -- 배열 (현재 API는 항상 1개 코드만 저장)
session_id       UUID      FK → emotionsession.session_id  ON DELETE SET NULL, NULL 가능 (마이그레이션 0014)
created_at       TIMESTAMP
```

### 3.11 `greetingmessagestat`

`app/backend/resources/greeting_messages.txt`의 인사 문구별 선택 횟수 카운터입니다.
문구 본문은 저장하지 않고 파일 순서(0-based)를 키로 씁니다.

```sql
message_index   INTEGER  PK   -- greeting_messages.txt의 줄 순서
selected_count  INTEGER  DEFAULT 0
```

### 3.12 `promptrevision`

`/prompts` API(테스트 런타임 전용)로 저장한 시스템/액티비티 프롬프트 이력입니다.
수정·삭제 없이 행을 추가만 하며, `prompt_type`별 가장 최근 행이 현재 적용 중인
프롬프트입니다. `content`가 NULL인 행은 파일 기본값(`resources/*.txt`)으로의
초기화를 뜻합니다. 운영 서버는 DB를 공유하더라도 이 테이블을 읽지 않습니다
(`app/backend/core/prompt_loader.py`의 `get_db_override`).

```sql
revision_id  SERIAL       PK
prompt_type  VARCHAR(16)  INDEX  -- 'system' | 'task'
content      TEXT         NULL   -- NULL = 파일 기본값으로 초기화
created_at   TIMESTAMP
```

### 3.13 `deletionfeedback`

탈퇴 예약(`DELETE /me`) 때 받은 사유 코드입니다(`app/backend/services/account_deletion.py`). `user_id`는 참고용으로만
두고 FK를 걸지 않아, 유예 뒤 `user` 행이 삭제돼도 남습니다(Discord 지표 명령이 탈퇴 수를 셀 때 씀). 사유 번호와 문구의
대응은 앱(`AccountDeleteReason`)에만 있습니다(마이그레이션 0019).

```sql
feedback_id   UUID       PK
user_id       UUID       INDEX   -- FK 아님
reason_codes  JSON              -- 배열: [1~5], 1개 이상
created_at    TIMESTAMP  INDEX
```

---

## 4. 마이그레이션

### 4.1 파일 구조

```
alembic/
├── alembic.ini              # Alembic 설정
├── env.py                   # DB URL 주입, target_metadata 등록
└── versions/
    ├── 0001_base_schema.py                         # user, emotionsession, emotionstep, task, refreshtoken
    ├── 0002_add_emotioncard.py                     # emotioncard 테이블 추가
    ├── 0003_physical_reactions_to_jsonb.py         # physical_reactions 컬럼 JSONB 변환
    ├── 0004_add_needcard_tables.py                 # need_card_result, need_card_score 테이블 추가
    ├── 0005_behavior_patterns.py                   # behavior_patterns, situation_steps JSONB 추가
    │                                                # core_emotions quote/reasoning 필드 추가
    ├── 0006_situation_steps.py                     # situation_steps JSONB 컬럼 추가 (emotioncard)
    ├── 0007_user_need_selection.py                 # user_need_selection 테이블 추가
    ├── 0008_rename_emotioncard_to_analysiscard.py  # emotioncard → analysiscard 테이블명 변경
    ├── 0009_unique_analysiscard_session.py         # analysiscard.session_id UNIQUE 제약 추가
    ├── 0010_thoughts_to_jsonb.py                   # analysiscard.thoughts String → JSONB
    ├── 0011_satisfaction_rating.py                 # satisfactionrating 테이블 추가
    ├── 0012_need_card_score_rationale.py           # need_card_score.rationale 컬럼 추가
    ├── 0013_need_card_score_reflection_message.py  # need_card_score.reflection_message 컬럼 추가
    ├── 0014_user_need_selection_session_id.py      # user_need_selection.session_id 컬럼 추가
    ├── 0016_account_deletion.py                    # user.deletion_requested_at, satisfactionrating FK SET NULL
    ├── 0017_deletion_reason.py                     # user.deletion_reason 컬럼 추가
    ├── 0018_deletion_reason_multi.py               # deletion_reason → deletion_reasons(JSON 배열)
    ├── 0019_deletion_feedback.py                   # deletionfeedback 테이블 추가, user.deletion_reasons 제거
    ├── 0020_add_greeting_message_stat.py           # greetingmessagestat 테이블 추가 (원래 0015, 운영 체인에 맞춰 끝으로 이동)
    ├── 0021_add_prompt_revision.py                 # promptrevision 테이블 추가 (테스트 서버 프롬프트 연구용)
    ├── 0022_emotionsession_flow_state.py           # emotionsession.flow_state 칼럼 추가 (대화 흐름 상태)
    ├── 0023_drop_usertask.py                       # usertask 삭제 (마이그레이션 밖에서 생긴 빈 테이블, IF EXISTS)
    ├── 0024_align_prod_schema.py                   # stamp로 시작한 운영 DB를 0001과 맞춤(고아 세션 삭제, 외래 키·CASCADE·유니크 제약, 인덱스). 이미 맞는 DB는 바꾸지 않고 SQLite는 건너뜀(#195)
    └── 0025_user_tokens_valid_after.py             # user.tokens_valid_after 칼럼 추가 (로그인 토큰 끊기, #223)
```

### 4.2 마이그레이션 명령어

**신규 DB (처음 세팅):**
```bash
alembic upgrade head
```

**이미 운영 중인 DB에 적용 (중요!):**
```bash
# 1. 현재 상태 확인
alembic current

# 2. 현재 상태를 기준 마이그레이션으로 인식하도록 스탬프
alembic stamp 0001_base_schema  # 예: 0001 버전까지 적용된 경우

# 3. 이후 버전으로 업그레이드
alembic upgrade head
```

> ⚠️ 이미 테이블이 존재하는 DB에서 `alembic upgrade head`를 바로 실행하면
> "table already exists" 오류가 발생합니다. 반드시 `stamp` 먼저 실행하세요.
>
> stamp는 버전만 기록하고 스키마를 맞추지 않는다. 그 DB에 `alembic check`를 돌려 모델과의 차이를 확인한다
> (CI의 `alembic check`는 빈 DB에 처음부터 적용해 비교하므로 이 차이를 보지 못한다). 운영 DB가 이렇게 0001과 달라 0024로 맞춘다(#195).

**새 마이그레이션 파일 생성:**
```bash
alembic revision --autogenerate -m "설명"
```

**롤백:**
```bash
alembic downgrade -1
```

### 4.3 `alembic/env.py` 주요 동작

- `DATABASE_URL` 환경변수가 없으면 `POSTGRES_*` 환경변수로 조합
- Render/Neon 호스트 감지 시 자동으로 `?sslmode=require` 추가
- `postgresql://` 스킴을 `postgresql+psycopg2://`로 자동 변환

---

## 5. DB 연결 설정

파일: `app/db/session.py`

```python
# 동기 세션 사용 (FastAPI Depends)
def get_session():
    with Session(get_engine()) as s:
        yield s

# WebSocket 등 Depends 불가 컨텍스트에서 사용
@contextmanager
def session_scope():
    s = Session(get_engine())
    try:
        yield s
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()
```

환경변수 우선순위:
1. `DATABASE_URL` (전체 URL)
2. `POSTGRES_HOST` + `POSTGRES_USER` + `POSTGRES_PASSWORD` + `POSTGRES_DB` 조합

`ANALYZE_REQUIRED_TABLES = ("user", "emotionsession", "emotionstep", "analysiscard")`가
시작 시(`validate_required_tables`) 및 `GET /health/db`에서 존재 여부 확인에
쓰입니다.

---

## 6. 관계 다이어그램

```
user
 │
 ├──< emotionsession (user_id)
 │        │
 │        ├──< emotionstep (session_id, CASCADE DELETE)
 │        │
 │        ├──< analysiscard (session_id, UNIQUE)
 │        │
 │        ├──< satisfactionrating (session_id, UNIQUE)
 │        │
 │        ├──< need_card_result (session_id, CASCADE DELETE)
 │        │        │
 │        │        └──< need_card_score (result_id, CASCADE DELETE)
 │        │
 │        └──< user_need_selection (session_id, SET NULL)
 │
 ├──< task (user_id)
 │
 ├──< refreshtoken (user_id)
 │
 └──< user_need_selection (user_id, CASCADE DELETE)

greetingmessagestat  -- 독립 테이블, FK 없음 (greeting_messages.txt 인덱스 기준)
promptrevision       -- 독립 테이블, FK 없음 (테스트 런타임 프롬프트 이력)
deletionfeedback     -- 독립 테이블, FK 없음 (user_id는 참고용, 사용자 삭제 뒤에도 남음)
```
