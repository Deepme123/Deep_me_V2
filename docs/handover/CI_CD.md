# CI/CD 및 배포 프로세스

---

## 1. CI 파이프라인 (`.github/workflows/ci.yml`)

`main`·`develop`으로의 **Pull Request**에서 돌고(`on: pull_request: branches: [main, develop]`),
Oracle 배포의 공용 워크플로(`deploy-oracle.yml`, 테스트 `deploy-test.yml`·운영 `deploy-prod.yml`이 부름)가 배포 전에 같은 워크플로를 불러 돌립니다(`workflow_call`).
`develop`에 머지되면 바로 테스트 서버로 배포되므로 `develop` 대상 PR에서도 검사합니다. `develop`은 ruleset
`protect-develop`으로 PR을 거쳐야 하고 `test`·`migrations`가 통과해야 머지되며, 삭제와 강제 push가 막혀 있습니다.
Oracle 배포는 CI를 통과한 커밋만 배포합니다. Render 운영 배포(웹훅, `main`)는 CI 결과를 기다리지 않습니다(`main`은 PR에서 CI를 거쳐 머지).

| Job | 내용 |
|-----|------|
| `lint` | `ruff check .`(ruff 0.17.6 고정, 규칙은 `pyproject.toml`) |
| `test` | `pip install -r requirements.txt` → `pytest tests/ -v` |
| `migrations` | Postgres 16 서비스 컨테이너 기동(이미지는 Docker Hub 대신 AWS 공개 저장소 `public.ecr.aws/docker/library/postgres:16`, #171) → `alembic upgrade head` → `alembic check`(모델 ↔ 마이그레이션 드리프트 검사) |
| `health-cron` | `node --test workers/health-cron/test/index.test.mjs`(운영 서버 외부 감시 Worker) |

`lint`는 오류 규칙(E4·E7·E9·F)과 FastAPI 권장 패턴(`FAST`: 의존성은 `Annotated`로), async 안의 블로킹 호출(`ASYNC`),
`datetime.utcnow()` 금지(`DTZ003`, 대신 `app.core.clock.utcnow()`)를 검사합니다. 로컬에서는 `uvx ruff@0.17.6 check .`로 같은 검사를 돌립니다.
async 경로 안의 동기 DB 호출은 ruff가 잡지 못하므로 리뷰로 확인합니다.

`test`·`migrations` job은 `JWT_SECRET_KEY`/`JWT_REFRESH_SECRET`을 CI 전용 더미 값으로 주입합니다
(서버 시작 시 필수 검증 때문). `migrations` job은 실제 Postgres에 마이그레이션을
끝까지 적용해보고, `alembic revision --autogenerate`가 추가로 뭔가를
생성하려 하지 않는지(즉 SQLModel 정의와 마이그레이션 히스토리가 일치하는지)
`alembic check`로 확인합니다 — 마이그레이션 파일을 깜빡 잊고 커밋 안 했을 때
여기서 잡힙니다.

> CI 자체는 배포를 트리거하지 않습니다. Render 배포는 아래 §2의 GitHub 웹훅(`/webhook/github`)이,
> Oracle 배포는 `deploy-test.yml`(테스트)·`deploy-prod.yml`(운영)이 담당하며, CI를 통과해야 배포합니다.
> Render 운영 배포(웹훅)는 CI를 기다리지 않습니다.

---

## 2. 배포 트리거 (`app/backend/routers/deploy_webhook.py`)

GitHub Actions가 아니라, 이 저장소 자신이 노출하는 `POST /webhook/github`
엔드포인트가 GitHub → 백엔드로 직접 웹훅을 받아 처리합니다. GitHub 저장소
Settings → Webhooks에 이 URL이 등록되어 있어야 동작합니다.

### push 이벤트 (`main` 브랜치 — Render 운영)

`BRANCH_ENV_MAP`(`app/backend/routers/deploy_webhook.py`)이 `main` → 운영(`deep-me-v2`)만 매핑합니다.
`develop`(테스트 서버)은 Oracle 워크플로(`deploy-test.yml`)가 배포하므로 이 웹훅은 건너뜁니다(#155). 그 외 브랜치도 무시됩니다.
이 웹훅은 운영 Render 서버에서 돌기 때문에, #155가 운영(`main`)에 반영되기 전까지는 이전 코드가 `develop` push에도 Render 테스트 서비스를 배포합니다.
문서(`docs/` 아래, 루트의 `*.md`)만 바꾼 push도 배포하지 않습니다(`is_docs_only_push`, 자세한 조건은 `DEPLOYMENT.md`).

```
GitHub main push
    │
    ▼
POST /webhook/github  (X-GitHub-Event: push)
    │  서명 검증 (GITHUB_WEBHOOK_SECRET, HMAC-SHA256)
    │  branch가 BRANCH_ENV_MAP에 없으면 무시
    │  문서만 바꾼 push면 무시(is_docs_only_push)
    ▼
Render Deploy Hook 호출 (RENDER_DEPLOY_HOOK_URL_PROD)
    │
    ├─ RENDER_API_KEY_PROD + RENDER_SERVICE_ID_PROD 설정된 경우
    │     → 최대 10분간 10초 간격으로 배포 상태 폴링
    │     → live/build_failed/update_failed/canceled/deactivated 감지
    │     → 결과를 Discord로 알림 (성공/실패 + 배포 URL)
    │
    └─ 미설정인 경우
          → 트리거만 하고 "트리거 완료" 알림만 전송 (실제 성공 여부는 Render 대시보드에서 확인해야 함)
```

### pull_request 이벤트 (`main`으로 merge)

```
PR이 main으로 merged
    │
    ▼
POST /webhook/github  (X-GitHub-Event: pull_request, action=closed, merged=true, base=main)
    │  서명 검증
    ▼
PR의 전체 커밋 목록을 GitHub API로 조회 (commits_url — GitHub API 호스트인지 검증, SSRF 방지)
    │
    ▼
커밋 목록을 텍스트 파일로 만들어 Discord 채널에 첨부 전송
```

이 두 흐름은 완전히 분리되어 있습니다 — push 이벤트는 실제 배포를 트리거하고,
pull_request 이벤트는 배포와 무관하게 "무엇이 merge됐는지" 기록만 남깁니다.

### 관련 환경변수

| 변수 | 용도 |
|------|------|
| `GITHUB_WEBHOOK_SECRET` | 웹훅 서명 검증. 서명이 맞지 않거나 이 값이 없으면 응답 전에 401로 거부한다(#168). 웹훅을 받는 서버(Render 운영)에만 둔다 |
| `RENDER_DEPLOY_HOOK_URL_PROD` | Render Deploy Hook URL. 미설정 시 배포가 트리거되지 않고 실패 알림만 감 |
| `RENDER_API_KEY_PROD`, `RENDER_SERVICE_ID_PROD` | 배포 상태 폴링용 (선택 — 없으면 트리거 성공만 확인) |
| `DISCORD_WEBHOOK_URL_PROD` | 배포/PR 알림을 받을 채널. `DISCORD_ERROR_WEBHOOK_URL`(에러 로그용)과는 별개. 테스트 서버 배포 알림은 Actions Secret `DISCORD_WEBHOOK_URL_TEST`(아래) |

### Oracle 테스트 서버 (`.github/workflows/deploy-test.yml`)

테스트 서버를 Oracle Cloud VM(`https://api-test.deepme.site`)으로 옮기면서, `develop` 배포는 GitHub Actions가 맡습니다.
`develop` push(문서만 바꾼 push 제외 — `docs/` 아래와 모든 폴더의 `.md`, 운영 `deploy-prod.yml`도 같음, #173)와 수동 실행 때 배포할 커밋(push는 그 커밋, 수동 실행은 그 시점의 `develop`)으로 먼저 `ci.yml`(테스트·마이그레이션 검사)을 돌리고,
통과하면 SSH로 VM에 들어가 그 커밋을 인자로 `deploy/oracle-test/deploy.sh`를 실행합니다. VM은 그 커밋이 `develop`에 있는지 확인하고
정확히 그 커밋을 배포하므로, CI가 도는 사이 `develop`이 앞서 나가도 검사 안 된 커밋은 나가지 않습니다. CI가 실패하면 배포하지 않고 Discord에 실패로 알립니다:
지정한 커밋으로 코드 갱신 → `pip install` → `alembic upgrade head` → `systemctl restart deepme-test` → `/health/db` 확인.

- 배포 키(레포 Secret `ORACLE_TEST_SSH_KEY`)는 VM 사용자 `deploy`로만 접속하고, 강제 명령으로 배포 스크립트 하나만 실행할 수 있습니다.
- 결과는 Secret `DISCORD_WEBHOOK_URL_TEST`가 있으면 Discord로 알립니다.
- Actions 로그는 공개되므로 서버 로그와 마이그레이션 출력을 싣지 않습니다. 실패 원인은 VM에서 `journalctl -u deepme-test-migrate`(마이그레이션)·`journalctl -u deepme-test`(앱)로 봅니다.

### Oracle 운영 서버 (`.github/workflows/deploy-prod.yml`)

운영을 옮길 Oracle Cloud VM(`https://api.deepme.site`)에 `main` push(문서만 바꾼 push 제외)와 수동 실행 때 배포합니다. 테스트와 같은 공용 워크플로(`deploy-oracle.yml`)로
그 커밋의 `ci.yml`을 먼저 돌리고, 통과하면 VM의 배포 스크립트(`deploy/oracle-test/deploy.sh`, VM의 `/etc/deepme/deploy.conf`로 운영 값 사용)가 정확히 그 커밋을 배포합니다.
전환 전에는 Render 운영과 함께 돌고 앱은 아직 이 주소를 쓰지 않습니다. 배포 키는 Secret `ORACLE_PROD_SSH_KEY`, 알림은 `DISCORD_WEBHOOK_URL_ORACLE_PROD`가 있을 때만 보냅니다
(Render 운영 배포 알림과 같은 운영 채널, 라벨 `[운영·Oracle]`. 전환 전에는 `main` push마다 두 알림이 함께 감). 운영 알림에는 "변경 내역"을 붙입니다: 같은 워크플로가 마지막으로 성공한 배포의 커밋부터
이번 커밋까지의 커밋 제목(머지 커밋 제외, 제목 150자·전체 900자, 넘치면 "외 N건"). 성공한 배포가 없으면 배포 커밋의 첫 부모 이후입니다(`deploy/oracle-test/changes.jq`, #165).
이 조회 때문에 공용 워크플로와 부르는 쪽(`deploy-test.yml`·`deploy-prod.yml`) 모두 `actions: read` 권한을 줍니다. 테스트 알림은 커밋 한 줄 그대로입니다. 구성은 `deploy/oracle-prod/README.md`.

---

## 3. 배포 절차

운영은 Render(`deep-me-v2`, `main` push로 배포, 문서만 바꾼 push는 제외)이고, 같은 `main` push로 Oracle 운영 VM(`deploy-prod.yml`, CI 통과 뒤)에도 배포합니다(전환 전 병행). 테스트는 Oracle VM(`develop` push, CI 통과 뒤)입니다.
`render.yaml`에 남아 있는 테스트 서비스(`deep-me-v2-test`)는 #155가 운영(`main`)에 반영되면 웹훅이 더 이상 배포하지 않습니다(서비스 종료는 별도 결정).
`develop`이 스테이징 환경 역할을 겸합니다.

실제 흐름 (CLAUDE.md 브랜치 전략과 결합):

1. `feat/*` / `fix/*` 브랜치에서 작업 → `develop`에 push/merge
   - `deploy-test.yml`이 CI를 통과한 커밋을 Oracle 테스트 서버(`api-test.deepme.site`)로 배포
2. 테스트 서버에서 통합 확인 (`develop`은 ruleset으로 PR·CI 통과가 필요하고, Oracle 배포도 CI 통과 뒤에만 진행)
3. `develop` → `main` PR 생성 → **`ci.yml`이 실행**되어 테스트 + 마이그레이션
   드리프트 검사를 통과해야 함 → 리뷰 필수(CLAUDE.md)
4. PR을 `main`에 merge
   - GitHub push 웹훅이 `/webhook/github`을 호출 → 프로덕션 서비스(`deep-me-v2`)로 Render Deploy Hook 트리거
   - Render가 `preDeployCommand: alembic upgrade head` 실행 후 새 인스턴스 기동
   - `healthCheckPath: /health/db`가 통과해야 트래픽 전환
   - Discord로 배포 성공/실패 알림
   - 동시에 PR 커밋 목록이 Discord에 별도로 기록됨

---

## 4. 롤백 방법

**자동화된 롤백 메커니즘은 없습니다.** 아래는 실제 가능한 수동 절차입니다.

### 4.1 애플리케이션 코드 롤백

옵션 A — **Render 대시보드에서 이전 배포로 수동 롤백** (가장 빠름, DB
마이그레이션이 얽혀있지 않을 때만 안전):
- Render 서비스 → Deploys 탭 → 이전 성공 배포 선택 → Rollback

옵션 B — **`main`에 revert 커밋을 push** (기록이 남고, 웹훅이 다시 정상
배포 파이프라인을 태움):
```bash
git revert <문제_커밋_SHA>
git push origin main   # 팀 정책상 보통 PR을 거쳐야 함 — 긴급 hotfix는 예외 적용 여부를 팀과 확인
```
`main` 직접 push/force-push는 CLAUDE.md 정책상 금지이므로, 급한 경우에도
PR 리뷰를 생략하지 않는 것이 원칙입니다.

### 4.2 DB 마이그레이션 롤백

```bash
alembic downgrade -1        # 마지막 마이그레이션 한 단계만 되돌림
alembic downgrade <revision>  # 특정 리비전까지
```

> ⚠️ 애플리케이션 코드 롤백과 DB 마이그레이션 롤백은 **순서를 맞춰야
> 합니다.** 코드를 먼저 되돌리고 DB가 새 스키마인 채로 남으면(또는 반대의
> 경우) 컬럼 누락/타입 불일치로 500 에러가 날 수 있습니다. 가능하면
> 마이그레이션이 하위 호환되게(컬럼 추가는 NULL 허용, 컬럼 삭제는 별도
> 배포로 분리) 설계해서 애초에 동시 롤백이 필요 없게 하는 것이 안전합니다.

### 4.3 LLM 프로바이더 롤백

프로바이더/모델 문제로 인한 장애는 배포 롤백 없이 환경변수만 바꿔도
해결되는 경우가 많습니다 — [DEPLOYMENT.md](./DEPLOYMENT.md) §5 참고.
`.env.example`에 `LLM_PROVIDER=openai`가 "Emergency rollback target"으로
명시되어 있습니다.

> `RUN.md`는 프로바이더 전환/롤백 절차가 `docs/env-provider-migration.md`에
> 있다고 안내하지만, 실제로 이 저장소에 그 파일은 없습니다(끊긴 링크).
> 프로바이더 전환은 위 DEPLOYMENT.md §5가 현재 유효한 문서입니다.
