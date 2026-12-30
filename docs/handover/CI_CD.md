# CI/CD 및 배포 프로세스

---

## 1. CI 파이프라인 (`.github/workflows/ci.yml`)

`main`·`develop`으로의 **Pull Request**에서 돌고(`on: pull_request: branches: [main, develop]`),
Oracle 배포의 공용 워크플로(`deploy-oracle.yml`, 테스트 `deploy-test.yml`·운영 `deploy-prod.yml`이 부름)가 배포 전에 같은 워크플로를 불러 돌립니다(`workflow_call`).
`develop`에 머지되면 바로 테스트 서버로 배포되므로 `develop` 대상 PR에서도 검사합니다. `develop`은 ruleset
`protect-develop`으로 PR을 거쳐야 하고 `test`·`migrations`가 통과해야 머지되며, 삭제와 강제 push가 막혀 있습니다.
운영·테스트 배포(Oracle VM)는 CI를 통과한 커밋만 배포합니다.

| Job | 내용 |
|-----|------|
| `lint` | `ruff check .`(ruff 0.17.6 고정, 규칙은 `pyproject.toml`) |
| `test` | `pip install -r requirements.txt` → `pytest tests/ -v` |
| `migrations` | Postgres 17 서비스 컨테이너 기동(이미지는 `mirror-postgres.yml`이 GHCR에 복사해 둔 `ghcr.io/deepme123/postgres:17`. 매주 갱신하며 예약 실행은 `main`에 있는 파일 기준, #218) → `alembic upgrade head` → `alembic check`(모델 ↔ 마이그레이션 드리프트 검사) |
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

> CI 자체는 배포를 트리거하지 않습니다. 배포는 `deploy-test.yml`(테스트)·`deploy-prod.yml`(운영)이 담당하며, CI를 통과해야 배포합니다.

---

## 2. 배포 트리거 (GitHub Actions)

운영·테스트 모두 Oracle Cloud VM이고 GitHub Actions가 배포합니다. 운영은 2026-12-23에 Render에서 옮겼습니다.
예전에는 서버가 노출하던 GitHub 웹훅(`POST /webhook/github`)이 `main` push를 받아 Render에 배포하고, `main` 대상 PR 머지 때 운영 채널에
커밋 목록을 알렸습니다. 이 라우터와 관련 env(`GITHUB_WEBHOOK_SECRET`, `RENDER_DEPLOY_HOOK_URL_PROD`, `RENDER_API_KEY_PROD`,
`RENDER_SERVICE_ID_PROD`, `DISCORD_WEBHOOK_URL_PROD`)는 지웠습니다. PR 머지 알림은 없고, 운영 배포 알림의 "변경 내역"(아래)이 대신 남습니다.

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

운영 Oracle Cloud VM(`https://api.deepme.site`)에 `main` push(문서만 바꾼 push 제외)와 수동 실행 때 배포합니다. 테스트와 같은 공용 워크플로(`deploy-oracle.yml`)로
그 커밋의 `ci.yml`을 먼저 돌리고, 통과하면 VM의 배포 스크립트(`deploy/oracle-test/deploy.sh`, VM의 `/etc/deepme/deploy.conf`로 운영 값 사용)가 정확히 그 커밋을 배포합니다.
배포 키는 Secret `ORACLE_PROD_SSH_KEY`, 알림은 `DISCORD_WEBHOOK_URL_ORACLE_PROD`가 있을 때만 운영 채널로 보냅니다(라벨 `[운영]`, 테스트는 `[테스트]`). 운영 알림에는 "변경 내역"을 붙입니다: 같은 워크플로가 마지막으로 성공한 배포의 커밋부터
이번 커밋까지의 커밋 제목(머지 커밋 제외, 제목 150자·전체 900자, 넘치면 "외 N건"). 성공한 배포가 없으면 배포 커밋의 첫 부모 이후입니다(`deploy/oracle-test/changes.jq`, #165).
이 조회 때문에 공용 워크플로와 부르는 쪽(`deploy-test.yml`·`deploy-prod.yml`) 모두 `actions: read` 권한을 줍니다. CI가 GHCR 이미지를 받는 `packages: read`도 세 파일에 모두 있어야 배포가 시작됩니다(#218). 테스트 알림은 커밋 한 줄 그대로입니다. 구성은 `deploy/oracle-prod/README.md`.

---

## 3. 배포 절차

운영은 Oracle 운영 VM(`main` push, CI 통과 뒤), 테스트는 Oracle 테스트 VM(`develop` push, CI 통과 뒤)입니다. 문서만 바꾼 push는 배포하지 않습니다.
`develop`이 스테이징 환경 역할을 겸합니다.

실제 흐름 (CLAUDE.md 브랜치 전략과 결합):

1. `feat/*` / `fix/*` 브랜치에서 작업 → `develop`에 push/merge
   - `deploy-test.yml`이 CI를 통과한 커밋을 Oracle 테스트 서버(`api-test.deepme.site`)로 배포
2. 테스트 서버에서 통합 확인 (`develop`은 ruleset으로 PR·CI 통과가 필요하고, Oracle 배포도 CI 통과 뒤에만 진행)
3. `develop` → `main` PR 생성 → **`ci.yml`이 실행**되어 테스트 + 마이그레이션
   드리프트 검사를 통과해야 함 → 리뷰 필수(CLAUDE.md)
4. PR을 `main`에 merge
   - `deploy-prod.yml`이 그 커밋의 CI를 돌리고, 통과하면 강제 명령 SSH로 VM 배포 스크립트 실행
   - 코드 갱신 → 의존성 설치 → `alembic upgrade head`(소유자 계정) → `systemctl restart deepme-prod` → `/health/db` 확인
   - Discord 운영 채널로 배포 성공/실패와 "변경 내역" 알림

---

## 4. 롤백 방법

**자동화된 롤백 메커니즘은 없습니다.** 아래는 실제 가능한 수동 절차입니다.

### 4.1 애플리케이션 코드 롤백

옵션 A — **VM에서 이전 커밋으로 직접 되돌리기** (가장 빠름, DB
마이그레이션이 얽혀있지 않을 때만 안전). 배포 스크립트는 예전 커밋으로 가는 배포를 거부하므로
옛 Actions 실행을 다시 돌려도 되돌아가지 않습니다. 절차는 `deploy/oracle-test/README.md` "실패했을 때"
(운영은 이름만 `deepme-prod`, `deploy/oracle-prod/README.md` "되돌리기").

옵션 B — **`main`에 revert 커밋을 push** (기록이 남고, `deploy-prod.yml`이 다시 정상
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
