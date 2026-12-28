# 운영 전환 런북: Render → Oracle (#118)

운영 서버를 Render(`deep-me-v1.onrender.com`)에서 Oracle VM(`api.deepme.site`)으로 옮기는 절차를 한곳에 모은다.
항목마다 **확인 방법**을 붙였다. 체크는 #118 이슈에서 하고, 이 문서는 순서와 방법만 둔다.

출처: #118·#144·#130·#159 이슈, `deploy/oracle-prod/README.md`, `docs/handover/CI_CD.md`, 서버·앱 코드의 Render 의존(2026-12-17 grep),
Render 운영 env(2026-12-15 백업)와 Oracle 운영 `prod.env`의 키 비교, VM의 DB 권한 조회. 새로 알게 된 항목은 여기에 더한다.

## 지금 상태 (2026-12-22)

| 항목 | 상태 |
|---|---|
| Oracle 운영 VM | `api.deepme.site`, `main` push마다 CI 통과 뒤 자동 배포(`deploy-prod.yml`), 알림은 운영 채널 `[운영·Oracle]` |
| DB | 2026-12-19 04:28 UTC 시점 Render 복사본(Postgres 17, 최종 복원 리허설). 실제 운영 데이터는 아직 Render DB |
| 백업 | 매일 05:30 KST: Oracle DB와 Render DB(`render/`)를 따로 받아 VM 14일·버킷 30일 |
| 감시·로그 | 외부 생존 감시(Cloudflare Worker, #162), 백업 실패 알림, 앱 로그 OCI Logging(#119) |
| 앱·웹 | 스토어 앱·정식 웹은 Render를 부른다. 앱 `main`은 이미 `api.deepme.site`다(#107 머지 `d732a16`, 2026-12-21) — **전환 전까지 `fastlane web_release` 금지**. Play 빌드 26은 심사 제출, 관리형 게시라 통과해도 대기(`play/26`, 2026-12-21). 웹 프리뷰는 테스트 서버 |
| 앱의 알림·공지 수단 | 앱 안 공지·점검 안내·강제 업데이트 장치가 없다(`lib`에 공지·최소 버전 코드 없음) |

## 0. 먼저 정할 것

- [x] **구버전 앱은 대응하지 않는다**(2026-12-18 결정, 사용자가 적음). 스토어 앱은 Render 주소가 박혀 있어(`ApiConfig.prodHost`) 업데이트하지 않은 앱은
  2번 4단계에서 Render 쓰기를 막은 뒤로 오류가 난다. 강제 업데이트·Render 전달은 만들지 않는다
- [x] **사용자 고지는 하지 않는다**(2026-12-18 결정, 사용자가 적음): 점검·업데이트 안내와 개인정보처리방침 개정 고지 모두. 점검 공지 단계(2번 2·13단계)는 건너뛴다
- [x] **Render 쓰기 중단 방식: Render DB를 읽기 전용으로**(2026-12-21 결정). Render 대시보드에 접근할 수 없어 Suspend는 쓰지 않는다.
  VM이 쓰는 Render DB 계정(`deepme_db_user`)이 DB(`deepme_db`) 소유자이고 Render 앱도 같은 계정으로 붙으므로(2026-12-21 조회),
  VM에서 DB 기본값을 읽기 전용으로 바꾸고 앱 연결을 끊는다(2번 4단계). 되돌리기는 기본값을 지우면 된다(5번).
  최종 덤프 뒤 Render에 쓰인 데이터가 조용히 사라지는 대신, 정식 웹·새 앱으로 바뀔 때까지 Render 사용자는 저장할 때 오류를 본다
- [x] **전환 일시: 2026-12-24 00:00 KST**(2026-12-21 결정). 일정은 아래 "일정"
- [x] Render 종료 기준: 구버전 앱을 대응하지 않으므로 사용자 지표는 보지 않는다. 되돌리기 판단(5번)이 끝나면 정리(4번)한다
- [x] 웹 쿠키 세션(#144)은 전환 당일, 스모크 테스트 뒤 별도 단계로 켠다(2026-12-17 결정, 2번 11단계). 쿠키는 웹·서버가 같은 사이트일 때만 붙어 전환 전에는 켤 수 없다
- [x] Discord 지표 명령(`/discord/interactions`)은 Oracle 운영으로 옮긴다(2026-12-18 결정). 운영 `prod.env`에 `DISCORD_APP_PUBLIC_KEY`·`DISCORD_ALLOWED_GUILD_IDS`를 넣었다(2026-12-18)
- [x] Discord 포털 **General Information → Interactions Endpoint URL**을 `https://api.deepme.site/discord/interactions`로 저장(2026-12-18, 운영 로그에 Discord 서명 시험 요청 200·401 확인).
  이때부터 테스트 서버 명령은 끊겼고, 전환 전까지는 Oracle DB가 복사본(지금은 12-19 04:28 UTC 시점)이라 지표도 그 시점 숫자다
- [ ] Discord에서 지표 명령을 실행해 응답 맨 앞이 운영 서버로 나오는지 확인(`docs/handover/DISCORD_METRICS.md`)
- [x] 서버 웹 OAuth 흐름(`/auth/login/google`·`/auth/callback`): 쓰는 곳이 없어 지웠다(#176). 운영 `prod.env`의 `GOOGLE_CLIENT_SECRET`·`GOOGLE_REDIRECT_URI`는 읽는 코드가 없다
- [x] 개인정보 처리 위치: 12-27 시행본 처리방침에 Oracle(도쿄)을 적었다(아래 "법"). 실제 사용자 데이터는 2026-12-15부터 Oracle 도쿄(운영 VM 복사본·백업)에도 있다

## 일정

| 언제 | 할 일 |
|---|---|
| 2026-12-21 (완료) | 앱 #107 머지(#108 base를 `main`으로 바꾸고 rebase), Play 빌드 26 심사 제출(관리형 게시 켜짐 확인) |
| 2026-12-23 | Play 심사 통과·"게시 대기" 확인. 스모크 테스트용 웹 빌드 준비(2번 8단계). Render DB의 탈퇴 대기 예약 수와 유예 끝나는 시각(`deletion_requested_at + 5일`) 확인(2번 10단계 Render 알림이 언제부터 올지) |
| 2026-12-24 00:00 | 2번 1~12단계 |
| 2026-12-24~25 | 3번 직후 확인 |

## 1. 전환 전 준비

### 법
- [x] 개인정보처리방침 개정: 2026-12-27 시행본에 Oracle Corporation Singapore(도쿄 리전)·백업 보관 기간·로그인 쿠키를 적었고 Render는 적지 않았다. 별도 고지는 하지 않는다(0번).
  전환(12-24)이 시행일보다 앞서 12-24~26은 이전 방침(12-06~12-26)이 적용된다

### 앱 (Deepme123/DeepMe-frontend)
- [x] `lib/core/config/api_config.dart`의 `prodHost`를 `api.deepme.site`로(앱 PR Deepme123/DeepMe-frontend#107, 2026-12-21 머지 `d732a16`). **이 값은 주소만이 아니다** — GA4 수집 여부(`analytics_collection.dart`의 `serverHost == ApiConfig.prodHost`)와
  웹 Sentry 환경(`web_error_reporting.dart`, production/preview)도 이 값으로 정한다. 바꾸지 않고 `API_BASE_URL`만 넘기면 운영 GA4가 꺼지고 Sentry가 preview로 분류된다
- [x] fastlane `PROD_SERVER_HOST`(`android/fastlane/Fastfile`, 정식 웹·Play 배포 알림의 서버 칸) — 같은 PR(#107)
- [x] 문서의 Render 주소: 앱 `CLAUDE.md`·`README.md` — 같은 PR(#107). `docs/server-issues.md`는 과거 조사 기록이라 그대로 둔다
- [x] **앱 PR #107을 언제 main에 머지할지**: 2026-12-21에 머지했다(Play 빌드에 들어가야 해서). #108은 base를 `main`으로 바꾸고 #107 커밋을 뺀 채 rebase했다(`61af691`, 11단계까지 머지하지 않음).
  main 빌드는 Oracle을 부르므로 **2번 9단계까지 `fastlane web_release`를 하지 않는다**
- [ ] 콜드 스타트 대비 코드(`ServerWarmup`, 로그인 화면 안내)는 Oracle에서 필요 없지만 그대로 둬도 동작한다. 정리는 전환 뒤 별도로
- [x] **Play 릴리스가 전환 전에 공개되지 않게**: 관리형 게시가 켜진 것을 확인하고(2026-12-21) 빌드 26을 올렸다(`play/26`). `fastlane playstore`는 `release_status: "completed"`라 심사가 끝나면 바로 공개된다(Fastfile).
  전환 전에 공개되면 새 앱이 Oracle 복사본 DB에 쓰기 시작한다. Play Console **관리형 게시(Managed publishing)**를 켠 뒤 올린다.
  `draft:true`는 심사 제출을 미룰 뿐이라, 관리형 게시가 꺼져 있으면 제출한 뒤 승인 즉시 공개된다(draft로 올려도 제출 전에 관리형 게시를 켠다).
  확인: Play Console 게시 개요에서 "검토 완료, 게시 대기" 상태. 관리형 게시를 켜 두면 이후 릴리스·등록정보 변경도 수동 게시가 필요하므로 전환 뒤 끌지 정한다
- [ ] 정식 웹은 전환 당일 `fastlane web_release`(#107이 들어간 main 빌드, 2번 9단계)
- [ ] **쿠키 세션 준비(#144)**: 앱 PR Deepme123/DeepMe-frontend#108(main 위로 rebase `61af691`, 머지 대기)이 정식 웹 배포(`scripts/web/deploy_release.sh`)를 **항상** `--dart-define=WEB_COOKIE_AUTH=true`로 빌드하게 한다.
  배포마다 고르게 하면 쿠키 사용자가 있는데 토큰 빌드가 나갔을 때 전원이 401로 재로그인하기 때문이다. 그래서 #108 머지가 곧 정식 웹의 쿠키 전환이고, 2번 11단계에서 머지한다
- [x] **쿠키 수명(#144)**: Chrome이 쿠키 만료를 400일로 줄이므로 토큰 수명 전체를 400일로 맞춘다(2026-12-18 결정). Oracle `prod.env` `ACCESS_TOKEN_EXPIRE_MINUTES=576000`(Render는 720000=500일 그대로). 쿠키·`expires_in`·JWT 만료가 같은 값에서 나온다(`tokens.ACCESS_MIN`)

### 서버 코드·설정
- [ ] **GitHub 웹훅(`/webhook/github`)은 전환 뒤 제거한다**(2026-12-17 결정). 지금 GitHub 레포 웹훅은 Render 운영을 가리키고, Render 운영의 유일한 배포 경로다
  (`main` push → Render 배포 훅, `main` 대상 PR 머지 → 커밋 목록 알림, 둘 다 `DISCORD_WEBHOOK_URL_PROD`). 그래서 Render가 운영인 동안은 지우지 않는다.
  - 전환 전: 시크릿(`GITHUB_WEBHOOK_SECRET`)이 없는 서버는 요청을 거부하게 한다(#168). Oracle 운영·테스트는 시크릿이 없어 서명 검사를 건너뛰었다(코드·env로 확인).
    배포는 일어나지 않지만(Render 배포 훅 없음) 가짜 push마다 오류 채널에 알림이 갈 수 있었다. Render는 시크릿이 있어 그대로다
  - 전환 뒤: 별도 이슈로 지운다(4번, 범위는 그 이슈에서 정함). **잃는 것**: `main` 대상 PR 머지 알림(PR 번호·제목·머지한 사람, 커밋별 sha·작성자·날짜 전체 목록 첨부, 문서만 바꾼 PR 포함).
    남는 것: Oracle 운영 배포 알림의 "변경 내역"(#165) — 커밋 제목만, 900자 상한("외 N건"), 문서만 바꾼 머지는 배포가 없어 알림도 없다
- [ ] 런타임 라벨: `DEPLOY_ENV=prod`라 오류 알림 제목이 Render와 같은 `[운영 서버]`다(`runtime_env.py`의 `ENV_PROD`). 병행 기간에 구분이 필요하면 라벨을 나눈다.
  나누지 않으면 2번 10단계의 Render 오류 알림을 Oracle 오류로 오판할 수 있으니 그 판별 기준을 따른다
- [ ] Render 전용 env는 옮기지 않는다: `RENDER_*`, `GITHUB_WEBHOOK_SECRET`, `DISCORD_WEBHOOK_URL*`(웹훅 알림용), `EMOTION_NO_AUTH_WEB_TEST`, `ENV`
- [ ] `render.yaml`과 `runtime_env.py`의 Render 서비스 ID·이름은 Render 종료 뒤 정리(4번)

### 운영 VM
- [x] 무중단 배포(블루그린)는 전환 뒤로 미룬다(2026-12-18). 재시작은 약 1.8초(2026-12-18 운영 VM 실측: 중지 → `Application startup complete`)이고,
  앱·웹의 WebSocket 재연결은 500ms 간격 최대 3회라 배포 순간 대화 중인 사용자는 연결 오류를 볼 수 있다. 하게 되면 운영 VM만(테스트 서버는 재시작 방식 유지)
- [x] **최종 복원 리허설**(2026-12-19): 2번 1단계(배포 동결), 5단계(복원)와 그 확인, 7단계(기동), 12단계(동결 해제)를 돌렸다(4단계 Render 쓰기 중단은 하지 않음).
  결과: 동결 2초, 덤프+복원 10초(`rc=0`), 같은 시점 암호화 백업 14초, 기동 뒤 `/health/db` 200까지 2~3초. 서비스 중지는 아래 확인까지 포함해 47초였다
  (journal: 04:28:13 Stopped → 04:28:58 Started → 04:29:00 startup complete). 외부 감시는 3분 연속 실패라야 알리므로 이 정도면 다운 알림 조건에 못 미친다.
  확인: 테이블 14개·행 수 전부 일치, `alembic` 0023, 앱 계정 쓰기·시퀀스 정상(롤백), 조회 계정 쓰기 거부. 5단계 명령은 아래에 확정했다. 이 리허설로 Oracle DB는 12-19 04:28 UTC 시점 Render 데이터가 됐다.
  탈퇴 알림: 복원하면 Render의 탈퇴 예약이 들어와 Render가 운영인 동안 같은 탈퇴 완료 알림이 두 번 갈 수 있다. 다시 리허설할 때는 복원한 **Oracle DB**에서 기동 전에
  대기 예약(`SELECT count(*) FROM "user" WHERE deletion_requested_at IS NOT NULL`)을 세고(덤프 뒤에 Render에 들어온 예약까지 빠지지 않게 실제로 돌 데이터에서 센다),
  0이 아니면 Oracle `prod.env`에서 `DISCORD_DELETION_WEBHOOK_URL`을 뺀다(2번 6단계에서 다시 넣는다). 12-19 리허설은 0건이라 빼지 않았다
- [x] 웹 프리뷰를 테스트 서버로 되돌리기(`fastlane web_preview`, 2026-12-19 `0d48ec8`). 2번 8단계 스모크 테스트에는 Oracle 운영을 부르는 웹 빌드를 따로 만든다
- [x] `prod.env`의 `CORS_ALLOW_ORIGINS`에 정식 웹 `https://deepme.site`만 남기기(2026-12-28, #200)
- [ ] 복호화 키 사본이 관리자 PC 밖에도 있는지(README "백업")
- [x] DNS: `api.deepme.site`는 이미 운영 VM(`161.33.216.187`)을 가리키고 TTL은 600초다(2026-12-21 `dig`). 전환은 DNS를 바꾸지 않고, DNS로 되돌릴 다른 서버도 없어 낮추지 않는다

## 2. 전환 당일

예상 알림: 5~7단계(서비스 중지~기동)가 3분을 넘기면 외부 감시가 "서버 응답 없음"(3분 연속 실패)과 "복구"를 보낸다(12-19 리허설은 47초라 알림 조건에 못 미침).

1. [ ] **배포 동결**: `main` 머지를 멈추고 `gh workflow disable deploy-prod.yml`(Oracle 자동 배포가 복원 중에 서비스를 켜고 마이그레이션을 돌리지 않게). Render의 웹훅 배포도 이 시간대엔 일어나지 않게 한다
2. [ ] (점검 공지 없음 — 0번 결정)
3. [ ] **env 재확인**: Render 대시보드에 접근할 수 없어 값 비교 대신 동작으로 확인한다. 핵심은 JWT 서명 키(다르면 전원 로그아웃, 모바일은 refresh 없음).
   2026-12-21에 Oracle 운영 키로 만든 토큰을 Render가 받아들여(토큰만 보는 `DELETE /me`가 없는 사용자 404) 같은 키임을 확인했다. 전환 직전 같은 방법으로 한 번 더 본다.
   `GOOGLE_CLIENT_ID`·LLM 키·모델은 8단계 스모크 테스트(로그인·감정대화)로 확인한다. `ACCESS_TOKEN_EXPIRE_MINUTES`는 Oracle만 400일로 일부러 다르다(1번 쿠키 수명)
4. [ ] **Render 쓰기 중단(DB 읽기 전용, 0번)**. VM에서 Render DB 계정으로 실행한다.
   명령 블록은 렌더링된 문서에서 복사한다(원문 `.md`에서 복사하면 끝 줄 `SQL'` 앞 공백 때문에 heredoc이 닫히지 않는다. 5단계와 5번 되돌리기 블록도 같다).
   ```bash
   sudo bash -c 'set -a; . /etc/deepme/render-db.env; set +a; PGPASSFILE=/etc/deepme/render-db.pgpass psql -X -v ON_ERROR_STOP=1 <<SQL
   SELECT now();                                                      -- 아래 확인에 쓸 시각
   ALTER DATABASE deepme_db SET default_transaction_read_only = on;   -- 새 연결부터 읽기 전용
   SELECT pg_terminate_backend(pid) FROM pg_stat_activity            -- 기존 앱 연결을 끊어 새 연결로 다시 붙게 한다
    WHERE datname = current_database() AND usename = current_user AND pid <> pg_backend_pid();
   SQL'
   ```
   확인: 새 연결에서 `SHOW default_transaction_read_only` → `on`, 끊기가 먹었는지 `SELECT count(*) FROM pg_stat_activity WHERE usename = current_user AND backend_start < '<위 시각>'` → 0(자기 연결 제외),
   주요 테이블 행 수·최신 시각(`emotionstep.created_at` 등)이 몇 분 동안 그대로. 덤프(5단계)와 매일 백업은 읽기 전용에서도 된다(pg_dump는 읽기만 함).
   Render 앱은 살아 있어 저장 요청마다 오류가 나고, 탈퇴 스케줄러도 삭제하지 못한다(삭제 완료 알림은 커밋 뒤에 보내므로 탈퇴 알림이 두 번 가지 않는다)
5. [ ] **최종 복원(덤프를 VM에서 바로 복원).** VM에는 복호화 키가 없고 버킷에서 내려받을 권한도 없으므로, 암호화 백업을 거치지 않고 Render DB에서 바로 받아 넣는다.
   DB는 지우지 않는다 — 앱·조회 계정의 기본 권한(`ALTER DEFAULT PRIVILEGES FOR ROLE deepme_owner`)은 DB 단위라 `DROP DATABASE`와 함께 사라진다
   (조회 계정 제한 60초·5분·읽기 전용은 계정 단위 설정이라 남는다, 2026-12-19 `pg_db_role_setting` 확인).
   ```bash
   sudo systemctl stop deepme-prod
   # Render DB(/etc/deepme/render-db.env·render-db.pgpass, root만 읽음)에서 받아 로컬은 postgres(peer)로 접속해 소유자 역할로 넣는다.
   sudo bash -c 'set -a; . /etc/deepme/render-db.env; set +a; set -o pipefail
     PGPASSFILE=/etc/deepme/render-db.pgpass pg_dump -Fc --no-owner --no-privileges \
     | sudo -u postgres pg_restore --clean --if-exists --no-owner --no-privileges \
         --single-transaction --exit-on-error --role=deepme_owner -d deepme; echo "rc=$?"'
   # --single-transaction·--exit-on-error: 중간에 실패하면 지운 것까지 되돌려 반쯤 빈 DB가 남지 않는다.
   # --no-privileges: Render 쪽 역할의 GRANT를 가져오지 않는다. 권한은 소유자 역할로 만든 테이블에 기본 권한(앱·조회 계정)이 붙는다.
   # OS 사용자 deepme와 같은 이름의 DB 역할은 없어 peer로 붙을 수 없으므로 postgres로 접속해 --role로 바꾼다
   sudo /usr/local/sbin/deepme-backup render   # 같은 시점의 암호화 백업도 남긴다(버킷 render/)
   ```
   확인(전 테이블):
   - 양쪽 DB의 테이블 목록이 같다(`SELECT relname FROM pg_stat_user_tables WHERE schemaname='public' ORDER BY 1` — 운영 DB는 마이그레이션 파일과 다른 테이블이 있을 수 있다),
     그 목록 전체의 `count(*)`가 같다. 손으로 적은 목록으로 대신하지 않는다
   - `alembic current`가 코드 head와 같다(다르면 소유자 계정으로 `alembic upgrade head`)
   - 앱 계정(`deepme_app`)으로 쓰기가 되고(시퀀스 포함), 조회 계정(`deepme_readonly`)은 읽기만 되고 쓰기는 거부된다. 쓰기 시험은 `BEGIN … ROLLBACK` 안에서 해 시험 행을 남기지 않는다
6. [ ] 탈퇴 알림 웹훅(`DISCORD_DELETION_WEBHOOK_URL`)이 Oracle `prod.env`에 있게 한다(2026-12-17에 넣었고, 리허설·되돌리기에서 뺐으면 다시 넣는다) — 서비스를 켜기 **전에**(켜면 5분 주기 탈퇴 처리가 돈다).
   Render DB가 읽기 전용이라 Render 스케줄러는 삭제하지 못하므로, 탈퇴 처리와 알림은 Oracle에서만 일어난다
7. [ ] `sudo systemctl start deepme-prod` → `https://api.deepme.site/health/db` 200
8. [ ] **스모크 테스트**: 스토어 앱·정식 웹은 아직 Render를 부르므로 Oracle 운영을 부르는 클라이언트로 한다(웹 프리뷰를 `API_BASE_URL=api.deepme.site`로 빌드한 것. 앱은 운영 서버로 내부 테스트 빌드를 만드는 레인이 없다 — `firebase_test`는 테스트 서버 고정).
   빌드는 12-23에 해 두고 이 단계에서 프리뷰 사이트(`hosting:test`)에 올린다. 운영 `prod.env`의 CORS에 `https://web-test.deepme.site`가 있다(2026-12-21 확인, 2026-12-28 #200에서 뺌).
   이 빌드는 운영 주소라 GA4 수집이 켜지고 Sentry가 production으로 분류된다(스모크 테스트 몇 건이 운영 지표에 들어감). 끝나면 `fastlane web_preview`로 프리뷰를 테스트 서버로 되돌린다.
   로그인 → 감정대화 → 종료 → 분석카드 → 욕구 선택 → 만족도, 기록 목록. 서버 로그로 같은 흐름 확인.
   정식 웹 출처 CORS: `curl -i -X OPTIONS -H 'Origin: https://deepme.site' -H 'Access-Control-Request-Method: POST' https://api.deepme.site/auth/google/access` → `access-control-allow-origin: https://deepme.site`.
   GA4·Sentry 분류는 여기서 확인할 수 없다(3절 직후 확인에서)
9. [ ] 정식 웹 배포(#107이 main에 있는 상태로 `fastlane web_release`, #108은 아직 머지하지 않음), Play 릴리스 게시(관리형 게시에서 게시)
10. [ ] Render의 알림: Render env는 대시보드가 없어 지울 수 없다. 탈퇴 완료 알림은 4단계로 막혔지만, Render 오류 알림(`DISCORD_ERROR_WEBHOOK_URL`, `[운영 서버]`)은 두 가지로 올 수 있다.
    - 구버전 앱의 저장 실패마다
    - 유예가 끝난 탈퇴 예약이 Render DB에 있으면 5분마다 "account deletion sweep: failed to delete"(읽기 전용이라 삭제 실패. 12-23에 센 유예 끝나는 시각부터)
    Oracle 라벨도 `[운영 서버]`라 헷갈리므로, 같은 오류가 Oracle 로그(`journalctl -u deepme-prod`)에 없으면 Render 쪽으로 보고 무시한다. 많으면 서버 개발자에게 Render 서비스 중지나 env 제거를 요청한다
11. [ ] **쿠키 세션 켜기(#144)** — 서버 이전 문제와 섞이지 않게 8단계 스모크 테스트가 통과한 뒤 따로 한다.
    1. Oracle `prod.env`에 `AUTH_SET_COOKIE_ON_POST=true` → 재시작. 스위치를 켜면 모든 로그인 응답에 쿠키(`Set-Cookie`)가 붙지만, 본문에서 토큰을 빼는 건 `cookie_session: true`를 보낸 요청뿐이다.
       앱과 플래그 없는 웹은 본문 토큰을 쓰고 쿠키는 저장하지 않는다(서버 로그·curl에서 이들 응답에 쿠키가 보여도 정상)
    2. 앱 PR #108 머지(base는 #107 머지 전에 `main`으로 바꿔 둠) → `fastlane web_release`(이 배포부터 정식 웹이 쿠키 세션)
    3. 실브라우저로 `deepme.site`에서 로그인 → 감정대화(WebSocket 쿠키 인증) → 로그아웃(`POST /auth/logout`이 쿠키를 지움). 서버 로그로 확인.
       예전에 로그인해 토큰을 가진 웹 사용자는 계속 헤더로 인증되고, 새로 로그인할 때 쿠키로 바뀐다(앱이 요청마다 표식인지 토큰인지 본다)
    되돌리기: Firebase 콘솔 Hosting → deepme → Release history에서 9단계 배포로 Roll back(다시 빌드하지 않음). 이후 정식 배포도 토큰 방식이어야 하면 앱에서 #108을 revert한다(서버 스위치는 켜 둬도 된다). 쿠키로 로그인한 웹 사용자는 표식이 남아 첫 API 요청이 401이 되고 한 번 재로그인한다(데이터 손실 없음)
12. [ ] 배포 동결 해제: `gh workflow enable deploy-prod.yml`(동결 중 main에 push가 있었다면 자동으로 다시 돌지 않으므로 `workflow_dispatch`로 실행)
13. [ ] (점검 종료 공지 없음 — 0번 결정)

## 3. 직후 확인 (전환 뒤 24시간)

- [ ] 외부 감시·오류 알림이 조용한지, OCI Logging에 운영 로그가 쌓이는지
- [ ] 첫 자동 백업(05:30 KST) 성공
- [ ] 탈퇴 예약이 있으면 알림이 Oracle에서만 오는지(5분 주기 스케줄러)
- [ ] GA4에 운영 웹·앱 이벤트가 들어오는지(`scripts/ga4_report.rb`), Sentry 웹 오류가 production으로 분류되는지
- [ ] 감정대화 WebSocket 재연결(백그라운드 복귀)이 되는지

## 4. 정리 (되돌리기 판단이 끝난 뒤)

- [ ] Render DB 백업 단계 끄기: VM의 `/etc/deepme/render-db.env`·`render-db.pgpass` 삭제(되돌리기 판단이 끝난 뒤. 그다음 백업부터 Oracle만)
- [ ] 최종 덤프 보관: 버킷 수명주기(30일)와 VM 정리(14일)로 자동 삭제되므로, 오래 둘 것은 30일 안에 따로 옮긴다
- [ ] Render 운영 서비스·DB 종료, Render 테스트 서비스 종료
- [ ] 웹훅 제거: 별도 이슈로 진행한다. GitHub 레포 웹훅, 웹훅 라우터와 그것만 쓰는 코드·테스트·env·문서가 대상이고, 정확한 범위(남길 것 포함)는 그 이슈에서 정한다
- [ ] `render.yaml` 삭제, `runtime_env.py`의 Render 서비스 ID·이름 정리, 문서의 Render 설명 정리(`README.md`, `docs/handover/*`, 이 레포·앱 레포 `CLAUDE.md`)
- [ ] Render 운영 env의 `LLM_BACKUP_MODELS`(4o) 문제는 Render가 2027-01-14 전에 내려가면 해당 없음(#159)
- [ ] 개인정보처리방침에서 Render 기재 삭제
- [ ] 서버 저장소 비공개 전환 검토(#118 5절)

## 5. 되돌리기 (전환 당일 문제가 생기면)

- 정식 웹·앱 게시 전(2번 9단계 전): Render 쓰기를 다시 연다. 새 연결은 읽기 전용이라 같은 세션에서 먼저 읽기 전용을 끄고 기본값을 지운다(그냥 `RESET`하면 "read-only transaction"으로 거부됨).
  ```bash
  sudo bash -c 'set -a; . /etc/deepme/render-db.env; set +a; PGPASSFILE=/etc/deepme/render-db.pgpass psql -X -v ON_ERROR_STOP=1 <<SQL
  SET default_transaction_read_only = off;
  ALTER DATABASE deepme_db RESET default_transaction_read_only;
  SELECT pg_terminate_backend(pid) FROM pg_stat_activity            -- 읽기 전용으로 붙은 앱 연결을 끊어 쓰기 가능한 새 연결로 붙게 한다
   WHERE datname = current_database() AND usename = current_user AND pid <> pg_backend_pid();
  SQL'
  ```
  확인: 새 연결에서 `SHOW default_transaction_read_only` → `off`, Render에 새 행이 생긴다. 8단계 중이었으면 `fastlane web_preview`로 프리뷰를 테스트 서버로 되돌린다. Oracle `prod.env`에서 `DISCORD_DELETION_WEBHOOK_URL`을 빼고 재시작한다(Oracle 복사본에서도 탈퇴 처리가 돌아 Render와 알림이 두 번 간다).
  배포 동결 해제(`gh workflow enable deploy-prod.yml`). Oracle DB는 그대로 둬도 된다(다음 시도 때 다시 복원)
  #107이 main에 있으면 다음 시도까지 `fastlane web_release`를 하지 않고, 게시 대기 중인 Play 릴리스도 게시하지 않는다(다음 시도가 멀면 앱에서 #107을 revert)
- 게시 뒤: Oracle에 이미 새 데이터가 쌓였으므로 Render로 되돌리려면 그 데이터를 옮겨야 한다. 되돌리기 판단은 8단계 스모크 테스트에서 끝낸다
- Oracle 앱 문제는 이전 커밋으로 되돌려 배포(`deploy/oracle-prod/README.md` "되돌리기")
- 4번 정리 전까지 GitHub 웹훅 → Render 배포는 살아 있다. 그 사이 마이그레이션이 든 `main` push가 있으면 Render의 `preDeployCommand: alembic upgrade head`가 읽기 전용 DB에서 실패한다(기존 인스턴스는 그대로라 피해 없이 실패 알림만)
