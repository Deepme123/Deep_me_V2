# 로컬 개발 가이드

---

## 1. 사전 요구사항

| 항목 | 버전 |
|------|------|
| Python | 3.13(운영·CI·테스트 서버와 같음. 레포 루트 `.python-version`은 두지 않음(`.gitignore`로 막음 — Render 운영 시절 Render가 운영 버전으로 읽었기 때문)) |
| PostgreSQL | 17(`docker compose`의 개발 DB, CI·운영과 같음. Oracle 테스트 서버는 16) |
| Docker | 개발 DB 실행용 |
| Flutter SDK | 3.0+ (프론트엔드, `frontend/` 별도 레포 — FRONTEND.md 참조) |

---

## 2. 최초 세팅

### 2.1 저장소 클론

```bash
git clone <repo-url>
cd Deep_me_V2
```

### 2.2 Python 가상환경

```bash
uv venv --python 3.13            # 3.13이 없으면 uv가 받아서 쓴다
source .venv/bin/activate        # Windows: .venv\Scripts\activate
uv pip install -r requirements.txt
# uv 없이: python3.13 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
```

### 2.3 환경변수 설정

```bash
cp .env.example .env
```

`.env` 파일에서 최소한 아래 항목을 채워야 합니다:

```env
OPENAI_API_KEY=sk-...
DATABASE_URL=postgresql+psycopg2://deepme:deepme@localhost:5433/deepme  # docker compose의 개발 DB

# 로컬 개발 시 쿠키 설정
SECURE_COOKIE=false
```

### 2.4 DB 생성 및 마이그레이션

```bash
# 개발용 Postgres 17 실행(DB deepme가 만들어져 있다. 데이터는 볼륨 deepme-dev-db-17에 남고, 지우려면 docker compose down -v)
docker compose up -d --wait db

# 마이그레이션 적용
alembic upgrade head
```

### 2.5 백엔드 실행

```bash
uvicorn app.main:app --reload
# → http://localhost:8000
```

### 2.6 프론트엔드 실행

프론트엔드는 Flutter 모바일 앱(`frontend/`)입니다. Flutter SDK 설치가
필요하며, 자세한 내용은 `FRONTEND.md` 참조.

```bash
cd frontend
flutter pub get
flutter run                # 연결된 기기/에뮬레이터에서 실행
```

---

## 3. 주요 접속 URL

| URL | 설명 |
|-----|------|
| `http://localhost:8000/health` | API 서버 헬스체크 |
| `http://localhost:8000/health/db` | DB 연결 확인 |
| `http://localhost:8000/health/llm` | LLM 연결 확인 |
| `http://localhost:8000/docs` | FastAPI 자동 생성 Swagger UI(로컬 `APP_ENV=development|local`·테스트 서버만. 운영은 꺼짐) |
| `http://localhost:8000/redoc` | ReDoc API 문서(로컬·테스트 서버만. 운영은 꺼짐) |

> 과거에 있던 `/demo/emotion-analysis`(서버 렌더링 QA 데모)는 제거되었습니다.

---

## 4. 테스트 실행

### 전체 테스트

```bash
pytest
```

### 특정 모듈 테스트

```bash
pytest tests/backend/              # 백엔드 전체
pytest tests/analyze/              # 분석 서비스
pytest tests/desire/               # 욕구분석 서비스
pytest tests/core/                 # LLM 코어
pytest tests/test_health_llm_router.py tests/test_health_llm_rate_limit.py  # 헬스체크(루트 레벨)
```

### 특정 파일

```bash
pytest tests/backend/test_emotion_ws_close_flow.py -v
```

### 커버리지

```bash
pytest --cov=app --cov-report=term-missing
```

---

## 5. 테스트 파일 목록

```
tests/
├── conftest.py                              # RATELIMIT_ENABLED=false, client 픽스처
├── test_health_llm_router.py
├── test_health_llm_rate_limit.py
├── backend/
│   ├── test_close_policy_filter.py          # [[CONFIRM_CLOSE]] 스트리밍 감지 필터
│   ├── test_emotion_sessions_list.py        # GET /emotion/sessions 필터링
│   ├── test_emotion_ws_analysis_trigger.py  # WS 분석 트리거
│   ├── test_emotion_ws_auth.py              # WS 인증
│   ├── test_emotion_ws_close_flow.py        # WS 종료 흐름
│   ├── test_emotion_ws_opening_greeting.py  # WS 연결 직후 자동 인사 메시지
│   ├── test_emotion_ws_resume.py            # WS 재연결 시 기존 세션 이어 붙이기·턴 잠금·종료 재전송
│   ├── test_greeting_service.py             # 인사 문구 선택 로직 (power-of-two-choices)
│   ├── test_health_llm.py                   # LLM 헬스체크
│   ├── test_llm_service.py                  # LLM 서비스
│   ├── test_logging_config.py               # Discord 에러 웹훅 로깅
│   ├── test_prompt_loader.py                # 프롬프트 로더
│   └── test_stream_bridge.py                # 스트리밍 브리지
├── analyze/
│   ├── test_cards_from_session.py           # 세션 대화 → 카드 생성·저장(card_store)
│   ├── test_empty_cards_filtered.py         # 빈 카드 필터링
│   ├── test_llm_card.py                     # LLM 카드 생성
│   ├── test_risk.py                          # 위험 표시(직접 표현·판단기 결과)
│   ├── test_satisfaction.py                 # 만족도 upsert/조회
│   └── test_schema_migrations.py            # 스키마 마이그레이션
├── desire/
│   ├── test_need_analyzer.py                # 욕구분석
│   ├── test_need_card_analyze_auth.py       # /need-cards/analyze 세션 소유권 검증
│   ├── test_need_card_response_sort.py      # 점수/순위 정렬
│   ├── test_need_card_selection.py          # 욕구 선택 저장/조회
│   └── test_reflection_writer.py            # 개인화 서술(reflection_message) 생성
└── core/
    ├── test_import_smoke.py                 # 임포트 스모크 테스트
    ├── test_llm_factory.py                  # LLM 팩토리
    ├── test_llm_settings.py                 # 공용 LLM 설정 로더
    ├── test_anthropic_provider.py           # Anthropic 프로바이더
    ├── test_openai_provider.py              # OpenAI 프로바이더
    └── test_provider_contracts.py           # 프로바이더 인터페이스 계약
```

과거에 있던 `test_demo_router.py`(서버 렌더링 QA 데모 라우터 테스트)는
`app/backend/demo_ui/` 제거와 함께 삭제되었습니다.

---

## 6. DB 마이그레이션 작업

### 새 마이그레이션 생성

```bash
alembic revision --autogenerate -m "add_new_column"
# alembic/versions/ 에 새 파일 생성됨
# 생성된 파일 검토 후 커밋
```

### 마이그레이션 상태 확인

```bash
alembic current      # 현재 적용된 버전
alembic history      # 전체 마이그레이션 이력
```

**현재 마이그레이션 버전:**
- `0020_add_greeting_message_stat` (최신)
  - 0001~0005: 기본 스키마, `emotioncard`, `need_card_result`/`need_card_score`, JSONB 컬럼들
  - 0006~0007: `situation_steps` 컬럼, `user_need_selection` 테이블
  - 0008~0009: `emotioncard` → `analysiscard` 테이블명 변경, `session_id` UNIQUE 제약
  - 0010~0011: `thoughts` JSONB 변경, `satisfactionrating` 테이블 추가
  - 0012~0014: `need_card_score.rationale`/`reflection_message`, `user_need_selection.session_id`
  - 0016~0019: 회원 탈퇴(지연 삭제, 탈퇴 사유, `deletionfeedback` 테이블)
  - 0020: 세션 오픈 인사 문구 선택 횟수 카운터(`greetingmessagestat`) 테이블 추가 (원래 0015였으나 운영 체인에 맞춰 끝으로 이동, 0015 번호는 비어 있음)

전체 목록은 `DATABASE.md` 4.1절 참조.

### 롤백

```bash
alembic downgrade -1        # 한 단계 롤백
alembic downgrade base      # 전체 초기화
```

---

## 7. 보안 설정

**JWT_SECRET_KEY 필수:**
로컬 개발 환경에서도 `.env`에 반드시 설정해야 합니다.

```env
# 로컬 개발용 (임의 값)
JWT_SECRET_KEY=dev_secret_key_for_local_testing
JWT_REFRESH_SECRET=dev_refresh_secret_for_local_testing
```

---

## 8. LLM 설정 변경

`.env`에서 변경 후 서버 재시작만 하면 됩니다.

```env
# Anthropic으로 전환
LLM_PROVIDER=anthropic
ANTHROPIC_API_KEY=sk-ant-...
LLM_MODEL=claude-sonnet-5-6
# 함께 바꿀 값(JUDGE_MODEL, *_MAX_TOKENS)은 DEPLOYMENT.md 5장 참고

# 또는 OpenAI 유지, 모델만 변경
LLM_PROVIDER=openai
LLM_MODEL=gpt-5.4-mini-2026-03-17
```

LLM 정상 동작 확인:
```bash
curl http://localhost:8000/health/llm
```

판단기 프롬프트(`app/backend/resources/judge_prompt.txt`)나 모델을 바꿀 때는 문장 모음을 전후로 돌려 문장마다 틀린 횟수를 비교합니다.
실제 LLM을 부르므로(기본 문장마다 8번) CI에서는 돌리지 않습니다. 같은 프롬프트도 돌릴 때마다 횟수가 달라지니, 차이가 작으면 다시 재 봅니다.
```bash
.venv/bin/python scripts/judge_cases_eval.py --out before.json       # 바꾸기 전
.venv/bin/python scripts/judge_cases_eval.py --baseline before.json  # 바꾼 뒤
```
새로 찾은 오판은 지어낸 문장으로 바꿔 `tests/judge_cases/safety_ending.json`에 추가합니다(사용자 대화 원문은 넣지 않음).

---

## 9. 자주 발생하는 문제

### PostgreSQL 연결 실패

```
sqlalchemy.exc.OperationalError: could not connect to server
```
→ 개발 DB가 떠 있는지 확인: `docker compose ps`(없으면 `docker compose up -d --wait db`)  
→ `DATABASE_URL` 환경변수 값 확인  
→ DB 이름과 사용자 권한 확인

---

### 마이그레이션 충돌

```
sqlalchemy.exc.ProgrammingError: table "user" already exists
```
→ 이미 테이블이 있는 DB에 `upgrade head`를 실행한 경우  
→ 해결: `alembic stamp <version>` 후 `alembic upgrade head`. stamp는 버전만 기록하므로 그 DB에 `alembic check`로 차이를 확인한다(#195)

---

### JWT 쿠키 미설정

```
401 Unauthorized (리프레시 토큰 없음)
```
→ `SECURE_COOKIE=false` 확인 (로컬 HTTP 환경에서 필수)

---

### CORS 오류

```
Access-Control-Allow-Origin 헤더 없음
```
→ `CORS_ALLOW_ORIGINS`에 요청 출처 주소 추가 (예: Flutter 웹 빌드를 로컬에서
띄운 포트, 또는 브라우저 기반 테스트 도구의 origin)

---

### `[[CONFIRM_CLOSE]]` 미발생

→ 자동 종료가 안 된다면 시스템 프롬프트에 해당 마커 출력 조건이 포함되어 있는지 확인  
→ `app/backend/resources/system_prompt.txt` 파일에서 현재 프롬프트 직접 확인  
→ 대화 길이는 흐름 규칙(`convo_flow`)이 정한다. 자유 대화는 사용자 말 `FLOW_MAX_TURNS`(14)번째부터 짧은 답이면 마무리 질문, +8번째에 노아가 먼저 끝냄. 같이 정리하는 흐름은 `FLOW_DEEP_MAX_TURNS`(9) 뒤 마무리. 세션 턴 수를 막는 별도 상한은 없다

### JWT_SECRET_KEY 미설정 오류

```
ValueError: JWT_SECRET_KEY is required
```

→ `.env` 파일에 `JWT_SECRET_KEY` 값 설정 (로컬은 임의 값 OK, 운영은 강력한 키 필수)

---

## 10. 브랜치 전략

```
main          # 운영 브랜치 (직접 커밋 금지)
develop       # 통합 브랜치
feat/*        # 기능 개발
fix/*         # 버그 수정
hotfix/*      # 운영 긴급 수정
```

PR은 `main`으로 머지 전 리뷰 필수.
