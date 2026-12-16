# Deep_me_V2

사용자의 감정 대화를 실시간으로 분석하여 심리 인사이트 카드를 생성하고, 욕구/필요(Need) 분석까지 제공하는 AI 감정 상담 플랫폼입니다.

## 핵심 기능

- **감정 대화**: WebSocket 기반 실시간 LLM 스트리밍 대화
- **분석카드 생성**: 대화 종료 후 자동으로 심리 인사이트 카드 생성
- **욕구/필요 분석**: 8가지 심리경제학적 욕구 분석 및 우선순위 도출
- **태스크 추천**: 감정 세션 후 실천 가능한 행동 과제 추천
- **위험 감지**: 자해/자살 의향 등 위험 키워드 자동 플래그 처리

## 기술 스택

| 항목 | 사항 |
|------|------|
| **Backend** | Python FastAPI + SQLModel + PostgreSQL + Alembic(Python 3.13 — 로컬·CI·테스트 서버·운영 공통. Postgres는 로컬·CI·테스트 16, 운영 17) |
| **LLM** | OpenAI / Anthropic Claude (`LLM_PROVIDER`로 전환). 모델은 `LLM_MODEL`, 없으면 코드 기본값 `gpt-6-luna`(`app/core/llm_settings.py`). OpenAI 응답 실패 시 예비 모델 `LLM_BACKUP_MODELS`(없으면 `DEFAULT_LLM_BACKUP_MODELS` = `gpt-6-luna,gpt-5.4-mini-2026-03-17`, OpenAI 프로바이더만) |
| **Auth** | Google OAuth 2.0 + JWT (Access/Refresh Token 이중 구조) |
| **Frontend** | Flutter 앱·웹(별도 레포, [docs/handover/FRONTEND.md](docs/handover/FRONTEND.md)) |
| **Deploy** | 운영: Render(Web Service + PostgreSQL, `main` push 웹훅). 테스트: Oracle Cloud VM(`develop` push, GitHub Actions). Render 테스트 서비스로의 `develop` push 웹훅 배포는 #155에서 뺐고, 운영(`main`)에 반영되면 멈춤 |

## 서비스 구조

이 프로젝트는 **Python 모노레포**이며, 세 도메인의 라우터를 하나의 FastAPI 앱에 붙입니다(`include_router`).

- `app/backend`: 인증, 감정대화, 태스크 API, WebSocket
- `app/analyze`: 분석카드(`AnalysisCard`) 자동 생성, 요약
- `app/desire`: 8가지 욕구 분석 및 우선순위 도출, 사용자 욕구 선택 저장(`UserNeedSelection`)

모두 단일 Uvicorn 프로세스(`app.main:app`)에서 실행됩니다.

## 프로젝트 구조

```
Deep_me_V2/
├── app/                    # Python 백엔드
│   ├── main.py             # 통합 진입점(도메인 라우터를 prefix와 함께 등록)
│   ├── backend/            # 인증, 감정대화, 태스크 API
│   ├── analyze/            # 분석카드 생성 서비스
│   ├── desire/             # 욕구/필요 분석 서비스
│   ├── core/               # LLM 추상화, 공통 설정
│   └── db/                 # DB 세션 관리
├── frontend/               # 프론트엔드 (별도 레포 클론, git 추적 제외)
├── alembic/                # DB 마이그레이션
├── deploy/oracle-test/     # Oracle 테스트 VM 배포 스크립트·systemd 유닛
├── deploy/oracle-prod/     # Oracle 운영 VM 배포 설정·백업·알림·로그 설정
├── workers/health-cron/   # 운영 서버 외부 생존 감시(Cloudflare Worker)
├── scripts/                # 운영 보조 스크립트
├── .github/workflows/      # CI(ci.yml), Oracle 배포(deploy-test.yml·deploy-prod.yml → 공용 deploy-oracle.yml)
├── tests/                  # 테스트 모음
└── docs/                   # 문서 (인수인계 포함)
```

상세한 설명은 [docs/handover/ARCHITECTURE.md](docs/handover/ARCHITECTURE.md)를 참조하세요.

## 요구 사항

- Python 3.13(운영·CI·Oracle 테스트 서버와 같은 버전)
  - 레포 루트에 `.python-version`을 두지 않는다. Render가 그 파일로 운영 Python 버전을 바꾼다(`.gitignore`로 막음)
- uv(권장) 또는 pip
- Docker(개발용 Postgres 16, `docker-compose.yml`)
- 루트 `.env` 파일

Python 의존성은 `requirements.txt` 에 정리되어 있습니다.

## 설치 및 실행

### 1단계: 환경 준비

```bash
# Python 3.13 가상환경 생성. 3.13이 없으면 uv가 받아서 쓴다
uv venv --python 3.13
source .venv/bin/activate  # Windows: .venv\Scripts\activate
uv pip install -r requirements.txt

# uv 없이: python3.13 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
```

### 2단계: 환경변수 설정

```bash
cp .env.example .env
```

`.env` 파일에서 최소한 다음을 설정하세요:
```env
OPENAI_API_KEY=sk-...
DATABASE_URL=postgresql+psycopg2://deepme:deepme@localhost:5433/deepme  # docker compose의 개발 DB
JWT_SECRET_KEY=your-strong-secret-key
```

### 3단계: 데이터베이스

```bash
# 개발용 Postgres 16 실행(데이터는 볼륨 deepme-dev-db에 남는다. 지우려면 docker compose down -v)
docker compose up -d --wait db

# DB 마이그레이션 (새로운 DB)
alembic upgrade head

# 기존 운영 DB 연동 시
alembic stamp 0001_base_schema
alembic upgrade head
```

자세한 가이드는 [docs/handover/DEVELOPMENT_GUIDE.md](docs/handover/DEVELOPMENT_GUIDE.md)를 참조하세요.

## 로컬 실행

백엔드 서버는 프로젝트 루트에서:

```bash
uvicorn app.main:app --reload
```

### 주요 접속 경로

| URL | 설명 |
|-----|------|
| `http://localhost:8000/health` | API 헬스체크 |
| `http://localhost:8000/health/db` | DB 연결 확인 |
| `http://localhost:8000/health/llm` | LLM 연결 확인 |
| `http://localhost:8000/docs` | Swagger UI(로컬 `APP_ENV=development|local`·테스트 서버만. 운영은 `/docs`·`/redoc`·`/openapi.json`을 끔) |
| `WS ws://localhost:8000/ws/emotion` | WebSocket 대화 채널 |

프론트엔드는 별도 레포(`frontend/`, git 추적 제외)에서 관리되며 실행 방법은 해당 레포의
README를 참조하세요.

## 마이그레이션

현재 마이그레이션 상태 확인:

```bash
alembic current    # 현재 적용 버전
alembic history    # 전체 이력
```

**최신 마이그레이션** (`0009_unique_analysiscard_session`):

| 버전 | 내용 |
|------|------|
| `0005_behavior_patterns` | `core_emotions`에 `quote`/`reasoning` 추가, `behavior_patterns` JSONB 컬럼 추가 |
| `0006_situation_steps` | `situation_steps` JSONB 컬럼 추가 (1~4단계 상황 분해) |
| `0007_user_need_selection` | `user_need_selection` 테이블 추가 (사용자 욕구 선택 저장) |
| `0008_rename_emotioncard_to_analysiscard` | `emotioncard` 테이블 → `analysiscard` 로 리네임 |
| `0009_unique_analysiscard_session` | `analysiscard.session_id` 유니크 제약 추가 |

롤백:

```bash
alembic downgrade -1        # 한 단계 롤백
alembic downgrade base      # 전체 초기화
```

자세한 DB 스키마는 [docs/handover/DATABASE.md](docs/handover/DATABASE.md)를 참조하세요.

## 테스트

전체 테스트:

```bash
pytest
```

특정 모듈별:

```bash
pytest tests/backend/              # 백엔드 전체
pytest tests/analyze/              # 분석 서비스
pytest tests/desire/               # 욕구분석 서비스
pytest tests/core/                 # LLM 코어
```

커버리지:

```bash
pytest --cov=app --cov-report=term-missing
```

## 배포

| 환경 | 대상 | 배포 경로 |
|------|------|-----------|
| 운영 | Render(`deep-me-v1.onrender.com`) | `main` push → GitHub 웹훅(`/webhook/github`) → Render Deploy Hook |
| 테스트 | Oracle Cloud VM(`api-test.deepme.site`) | `develop` push → `deploy-test.yml`(CI 통과 뒤 SSH 배포), [deploy/oracle-test/README.md](deploy/oracle-test/README.md) |
| 테스트(이전) | Render 테스트 서비스(`deep-me-v2-test`) | `develop` push → 같은 GitHub 웹훅(CI와 무관). #155가 운영(`main`)에 반영되면 더 이상 배포하지 않음 |

운영 Render 서비스 설정:

| 항목 | 값 |
|------|-----|
| 실행 명령 | `uvicorn app.main:app` |
| 사전 배포 | `alembic upgrade head` |
| DB | Render PostgreSQL |

전체 환경변수 목록과 배포 절차는 [docs/handover/DEPLOYMENT.md](docs/handover/DEPLOYMENT.md), CI와 배포 트리거는 [docs/handover/CI_CD.md](docs/handover/CI_CD.md)를 참조하세요.

운영을 옮길 Oracle Cloud VM(`api.deepme.site`)이 준비돼 있습니다. `main` push(문서만 바꾼 push 제외) 때 `deploy-prod.yml`이 CI를 거쳐 배포합니다. DB는 VM의 `deepme-backup.timer`가 매일 05:30 KST에 암호화해 VM 안에 14일, 같은 리전의 Object Storage 버킷에 30일 보관합니다. 전환 전에는 Render 운영과 함께 돌며 앱은 아직 이 주소를 쓰지 않습니다([deploy/oracle-prod/README.md](deploy/oracle-prod/README.md)).

## 문서

- [docs/handover/HANDOVER.md](docs/handover/HANDOVER.md) — 인수인계 가이드 및 체크리스트
- [docs/handover/ARCHITECTURE.md](docs/handover/ARCHITECTURE.md) — 시스템 아키텍처
- [docs/handover/API.md](docs/handover/API.md) — API 레퍼런스
- [docs/handover/DATABASE.md](docs/handover/DATABASE.md) — 데이터베이스 스키마
- [docs/handover/DEPLOYMENT.md](docs/handover/DEPLOYMENT.md) — 배포 및 환경 설정
- [docs/handover/DEVELOPMENT_GUIDE.md](docs/handover/DEVELOPMENT_GUIDE.md) — 로컬 개발 가이드
- [docs/handover/FRONTEND.md](docs/handover/FRONTEND.md) — 프론트엔드 구조
- [docs/handover/CI_CD.md](docs/handover/CI_CD.md) — CI와 배포 트리거
- [docs/handover/DISCORD_METRICS.md](docs/handover/DISCORD_METRICS.md) — Discord 지표 조회 슬래시 명령
- [docs/handover/COMMIT_HISTORY.md](docs/handover/COMMIT_HISTORY.md) — 커밋 이력(2026-05-10 생성)
- [deploy/oracle-test/README.md](deploy/oracle-test/README.md) — Oracle 테스트 서버 구성·배포
- [deploy/oracle-prod/README.md](deploy/oracle-prod/README.md) — Oracle 운영 VM 구성·배포·백업
- [workers/health-cron/README.md](workers/health-cron/README.md) — 운영 서버 외부 감시(Cloudflare Worker)

## 중요 사항

1. **대화 종료**: 모델 응답 끝에 `[[CONFIRM_CLOSE]]` 마커가 오면 서버가 답을 보낸 뒤 세션을 닫고(`close_ok`) 분석 카드를 만듭니다. 이른 턴(`MIN_CLOSE_ORDER` 미만)에서 마무리 지시가 없으면 마커를 무시합니다. 흐름 규칙이 종료 단계(`ENDING_STEPS`)에 이르면 마커가 없어도 닫습니다(`force_close`, `app/backend/services/convo_flow.py`).
2. **JWT_SECRET_KEY 필수**: 운영 환경에서는 반드시 강력한 랜덤 키로 설정하세요.
3. **LLM 프로바이더**: `LLM_PROVIDER=anthropic` 으로 OpenAI/Claude 전환 가능.
4. **리프레시 토큰 재사용**: 탈취된 토큰 재사용 시 해당 유저의 모든 세션이 무효화됩니다.
