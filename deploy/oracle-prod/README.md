# Oracle 운영 서버 배포 (#118)

`main` push(문서만 바꾼 push 제외) 때 `.github/workflows/deploy-prod.yml`이 공용 워크플로 `deploy-oracle.yml`로
그 커밋의 CI를 먼저 돌리고, 통과하면 VM의 배포 스크립트로 **정확히 그 커밋**을 배포한다. 테스트 서버와 같은 구조다(`deploy/oracle-test/README.md`).
2026-12-23 23시대(KST)에 Render에서 이 VM으로 운영을 옮겼다(되돌리지 않기로 2026-12-24 결정). 앱(빌드 26)·정식 웹(deepme.site)이 이 주소를 부른다.

| 항목 | 값 |
|---|---|
| 주소 | `https://api.deepme.site` (Caddy → `127.0.0.1:8000`, Let's Encrypt 자동 갱신) |
| VM | Oracle Cloud 도쿄, `VM.Standard.A1.Flex` 1 OCPU / 6GB(Arm), Ubuntu 24.04, 고정 IP |
| 앱 | `/opt/deepme/app`(`main`), venv `/opt/deepme/venv`(Python 3.13), 사용자 `deepme` |
| 실행 | systemd `deepme-prod`(uvicorn, 프로세스 1개 — 감정대화 턴 잠금이 프로세스 메모리 안에 있어 워커를 늘리지 않는다) |
| DB | 같은 VM의 Postgres 17(운영 덤프 형식이 17), DB `deepme`, VM 안에서만 접속 |

## 배포 설정

- VM별 값은 `/etc/deepme/deploy.conf`(root:root 644, 예시는 이 폴더의 `deploy.conf`). 공용 `deploy/oracle-test/deploy.sh`가 읽는다.
- 배포 스크립트 `/usr/local/sbin/deepme-prod-deploy`, 배포 사용자 `deploy`(강제 명령 키 + 그 스크립트만 sudo). 설치 방법은 테스트 서버 README와 같고 이름만 `prod`.
- 레포 Secrets: `ORACLE_PROD_SSH_KEY`. Discord 알림은 `DISCORD_WEBHOOK_URL_ORACLE_PROD`가 있을 때만 운영 채널로 보낸다(라벨 `[운영]`). 운영 알림에는 직전 성공 배포 이후 커밋 제목(머지 커밋 제외)을 "변경 내역"으로 붙인다(`deploy/oracle-test/changes.jq`, #165).
- VM 호스트 키는 `known_hosts`에 고정했다. VM을 다시 만들면 `ssh-keyscan -t ed25519 api.deepme.site`로 갱신한다.

## 웹서버(Caddy)와 앱 유닛

이 폴더의 `Caddyfile`·`deepme-prod.service`가 VM의 `/etc/caddy/Caddyfile`·`/etc/systemd/system/deepme-prod.service`다. 설치·반영은 테스트 서버 README의 같은 절을 따르고 앱 유닛 이름만 `deepme-prod`로 바꾼다. Caddy 업데이트 작업(`deepme-caddy-update.*`)은 `deploy/oracle-test/`의 파일을 이름 그대로 설치한다.
업데이트가 미뤄지거나 실패하면 Discord 오류 채널로 알리도록 하나를 더 설치한다(아래 "백업"의 `deepme-alert` 설치가 먼저다):

```bash
sudo install -d -m 755 /etc/systemd/system/deepme-caddy-update.service.d
sudo install -m 644 deepme-caddy-update-alert.conf /etc/systemd/system/deepme-caddy-update.service.d/alert.conf
sudo systemctl daemon-reload
```

`prod.env`의 `CORS_ALLOW_ORIGINS`는 정식 웹 `https://deepme.site`만 둔다(쿠키 인증의 출처 검사도 이 목록을 쓴다). 로컬 웹·웹 프리뷰·감정대화 테스트 페이지는 테스트 서버를 부른다.

## DB 계정

사용자 대화 원문이 평문으로 저장되므로 DB에 닿는 권한을 나눈다.

| 계정 | 권한 | 비밀번호 | 쓰는 곳 |
|---|---|---|---|
| `deepme_owner` | 테이블 소유자(스키마 변경) | `/etc/deepme/db_password`(root 600) | 배포 때 마이그레이션만(`/etc/deepme/migrate.env`, root 600) |
| `deepme_app` | 데이터 읽기·쓰기만(테이블 생성·변경 불가) | `/etc/deepme/db_app_password`(root:deepme 640) | 앱(`/etc/deepme/prod.env`) |
| `deepme_readonly` | 조회만(읽기 전용 트랜잭션, 쿼리 60초·유휴 트랜잭션 5분 제한) | `/etc/deepme/db_readonly_password`(root:deepme 640) | 사람 조회·지표 |

마이그레이션이 만드는 새 테이블에도 같은 권한이 붙는다(`ALTER DEFAULT PRIVILEGES FOR ROLE deepme_owner`). 앱은 실행 중에 테이블을 만들거나 바꾸지 않는다.
소유자 계정 이름을 OS 사용자(`deepme`)와 다르게 둔 이유: Postgres 기본 설정(`local all all peer`)은 OS 사용자와 같은 이름의 DB 계정에 비밀번호 없이 붙게 해 준다.

**막는 범위**: 앱의 DB 연결로는(SQL 주입 등) 테이블을 바꾸거나 지울 수 없고, 앱 OS 사용자는 소유자 비밀번호 파일을 읽거나 peer로 소유자에 붙을 수 없다.
**막지 못하는 것**: 마이그레이션이 앱과 같은 OS 사용자로 돌고 앱 코드·venv도 그 사용자 소유라, 앱 사용자로 코드를 실행할 수 있게 된 공격자는 다음 배포의 마이그레이션에서 소유자 권한을 얻을 수 있다. 마이그레이션이 도는 동안에는 같은 OS 사용자의 프로세스가 그 프로세스 환경변수(`/proc/<pid>/environ`)로 소유자 비밀번호를 읽을 수도 있다. 막으려면 마이그레이션 전용 OS 사용자와 읽기 전용 코드 배치가 필요하다(미적용).

## 백업

- `deepme-backup.timer`: 매일 05:30 KST(20:30 UTC)에 `pg_dump`를 age로 암호화해 `/var/backups/deepme`(root 700)에 두고 14일이 지난 것을 지운 뒤,
  같은 파일을 Object Storage 버킷 `deepme-prod-backup`(도쿄)에 올린다. 업로드가 실패하면 VM 안 사본은 남기고 서비스가 실패로 끝난다.
  ```bash
  sudo apt-get install -y age
  sudo python3.13 -m venv /opt/oci-cli && sudo /opt/oci-cli/bin/pip install oci-cli   # 업로드용 OCI CLI(앱 venv와 분리)
  sudo install -m 755 -o root -g root deepme-backup.sh /usr/local/sbin/deepme-backup
  sudo install -m 644 deepme-backup.service deepme-backup.timer /etc/systemd/system/
  sudo install -m 644 <관리자 PC의 age 공개 키 파일> /etc/deepme/backup-recipient.txt
  sudo systemctl daemon-reload && sudo systemctl enable --now deepme-backup.timer
  sudo systemctl start deepme-backup.service && journalctl -u deepme-backup -n 5   # 한 번 돌려 확인
  ```
- 실패하면 `OnFailure=deepme-alert@%n.service`가 Discord 오류 채널(`prod.env`의 `DISCORD_ERROR_WEBHOOK_URL`)에 유닛 이름·시각만 알린다(로그 내용은 싣지 않음). 원인은 `journalctl -u deepme-backup`.
  ```bash
  sudo apt-get install -y jq   # 알림 본문 작성
  sudo install -m 755 -o root -g root deepme-alert.sh /usr/local/sbin/deepme-alert
  sudo install -m 644 deepme-alert@.service /etc/systemd/system/ && sudo systemctl daemon-reload
  ```
- 암호화 공개 키는 `/etc/deepme/backup-recipient.txt`. **복호화 키는 VM에 없다** — 관리자 PC의 파일과, 관리자가 따로 보관하는 사본 하나(2026-12-16, 위치는 레포에 적지 않음). 키가 모두 사라지면 백업을 풀 수 없다. 백업에는 사용자 대화 원문이 들어 있다.
- 복원: 관리자 PC에서 버킷의 파일을 받아(`oci os object get --bucket-name deepme-prod-backup --name <파일> --file <파일>`) `age -d -i <키> 파일.dump.age > deepme.dump` → Postgres 17의 `pg_restore`.
- **버킷 권한**(콘솔에서 생성, 컴파트먼트는 루트 하나):
  - 동적 그룹 `deepme-prod-backup`: 이 VM의 인스턴스 OCID 한 개.
  - 정책 `deepme-prod-backup`: 그 동적 그룹이 이 버킷에 `OBJECT_CREATE`·`OBJECT_INSPECT`만, 버킷은 `read`. VM은 지우기·덮어쓰기·내려받기를 못 해서 VM이 털려도 바깥 백업은 지울 수 없다(인스턴스 주체로 실측, 거부는 404로 온다).
  - 버킷 수명주기 규칙 `delete-after-30d`(30일 뒤 삭제)와, 그 규칙을 서비스가 실행하게 하는 정책 `objectstorage-lifecycle`(`objectstorage-ap-tokyo-1`에 조회·삭제 권한).
- 보관: VM 안 14일, 버킷 30일. 버킷은 같은 리전(도쿄)이라 리전 전체 장애에는 대비하지 않는다.
- Render DB 백업 단계는 전환 뒤 지웠다(Render DB는 2026-12-23부터 읽기 전용이고 서버 담당이 종료할 예정). VM의 Render 접속 정보(`/etc/deepme/render-db.env`·`render-db.pgpass`)는 2026-12-24에 지웠다.
  백업·알림 스크립트는 VM에 손으로 설치하는 파일이라, 이 저장소에서 바꾸면 VM에 다시 설치해야 반영된다:
  ```bash
  sudo install -m 755 -o root -g root deepme-backup.sh /usr/local/sbin/deepme-backup
  sudo install -m 755 -o root -g root deepme-alert.sh /usr/local/sbin/deepme-alert
  ```
  다시 설치한 뒤에는 정리가 접두사와 관계없어져, 전에 받아 둔 `render-deepme-*.dump.age`도 VM 안에서 14일 뒤 지워진다(장기 보관본은 관리자 PC).

## 스키마 차이 검사

CI의 `alembic check`는 빈 DB에 마이그레이션을 처음부터 적용해 비교하므로, 운영 DB가 모델과 달라져도(stamp로 시작한 DB, 수동 수정, 중간에 실패한 배포) 보지 못한다(#195).
그래서 운영 DB를 직접 검사한다(#197).

- `deepme-schema-check.service`: 조회 계정(`deepme_readonly`)으로 배포된 코드 기준 `alembic check`. 다르거나 DB가 head가 아니면 실패로 끝나 `deepme-alert`가 오류 채널에 알린다. 차이 목록은 `journalctl -u deepme-schema-check`(스키마 이름만, 데이터 없음).
- `deepme-schema-check.timer`: 매일 06:00 KST(21:00 UTC, 백업 뒤).
- 배포 스크립트가 재시작·health 확인 뒤 이 서비스를 기다리지 않고 시작한다(유닛이 설치된 VM에서만). 배포 결과는 바꾸지 않는다 — 지금은 알림만 하고, 알림 없이 1~2주 지나면 배포를 막을지 정한다.
- 설치(#195의 0024가 운영에 적용돼 차이가 0건이 된 뒤. 그 전에 켜면 매일 알림이 온다):
  ```bash
  sudo install -m 755 -o root -g root deepme-schema-check.sh /usr/local/sbin/deepme-schema-check
  sudo install -m 644 deepme-schema-check.service deepme-schema-check.timer /etc/systemd/system/
  sudo systemctl daemon-reload && sudo systemctl enable --now deepme-schema-check.timer
  sudo systemctl start deepme-schema-check.service && systemctl status deepme-schema-check --no-pager   # 0건이면 성공으로 끝남
  ```
  배포 스크립트(`deploy/oracle-test/deploy.sh`)도 바뀌었으므로 VM의 `/usr/local/sbin/deepme-prod-deploy`·`deepme-test-deploy`를 다시 설치한다(`deploy/oracle-test/README.md`).

## 로그

- VM 안: journald 1GB·30일(`journalctl -u deepme-prod`).
- VM 밖: rsyslog가 앱(uvicorn) 로그를 `/var/log/deepme/app.log`에도 쓰고(`30-deepme-app.conf`, 7일 순환 `deepme-logrotate`), VM에 기본 설치된
  Oracle Cloud Agent의 `unified-monitoring-agent`가 그 파일을 OCI Logging 로그 그룹 `deepme-prod`의 커스텀 로그 `app`(30일 보관)으로 보낸다(#119).
  콘솔 Observability & Management → Logging → Search. 저장 월 10GB까지 무료이고 지금 양은 그 몇 %다.
  ```bash
  sudo install -d -m 750 -o syslog -g adm /var/log/deepme
  sudo install -m 644 30-deepme-app.conf /etc/rsyslog.d/30-deepme-app.conf && sudo systemctl restart rsyslog
  sudo install -m 644 deepme-logrotate /etc/logrotate.d/deepme
  ```
- 콘솔에서 만든 것: 동적 그룹 `deepme-prod-logging`(이 VM), 정책 `deepme-prod-logging`(`use log-content`), 로그 그룹 `deepme-prod`, 에이전트 설정 `deepme-prod`(경로 `/var/log/deepme/app.log` → 로그 `app`).
  에이전트 설정 경로는 `/`로 시작해야 한다(콘솔에서 `/` 없이 들어간 적이 있음). VM이 받은 설정은 `/etc/unified-monitoring-agent/conf.d/fluentd_config/fluentd.conf`.
- 보내는 것은 앱 로그뿐이다. 앱 로그에는 대화 원문을 남기지 않는다(`FLOW_MEMO_LOG` 기본 꺼짐, 웹 WS 토큰 쿼리 가림).

## 되돌리기

테스트 서버 README의 "실패했을 때"와 같고 이름만 다르다: `journalctl -u deepme-prod-migrate`(마이그레이션), `journalctl -u deepme-prod`(앱),
되돌릴 때 `sudo systemctl restart deepme-prod`. `alembic downgrade`가 필요하면 소유자 계정으로 돌린다
(`sudo systemd-run --wait --pipe --uid=deepme --gid=deepme --property=EnvironmentFile=/etc/deepme/migrate.env --working-directory=/opt/deepme/app /opt/deepme/venv/bin/alembic downgrade <리비전>`).

## 로그인 끊기

토큰 유출이나 휴대폰 분실을 알게 되면 그 사용자의 로그인을 모든 기기에서 끊는다(#223). 그 사용자는 다시 로그인하면 되고 데이터는 그대로다.
사용자 ID는 `deepme_readonly`로 `user` 테이블에서 찾는다. 먼저 `--apply` 없이 돌려 대상을 확인한다.

```bash
sudo systemd-run --wait --pipe --uid=deepme --gid=deepme --property=EnvironmentFile=/etc/deepme/prod.env \
  --working-directory=/opt/deepme/app /opt/deepme/venv/bin/python scripts/revoke_user_tokens.py <user_id> [--apply]
```

이 기능이 없는 이전 코드로 되돌린 동안에는 끊은 토큰이 다시 통과한다. 마이그레이션 0025까지 되돌렸다면 다시 배포한 뒤 다시 끊어야 한다.

이미 열려 있는 감정대화는 그 사용자가 다음 말을 보낼 때 닫힌다. 앱 재시작은 필요 없다.

## 그 밖에 VM에 설치한 것

- 회수 방지 타이머(`deepme-keepalive.timer`, 테스트 서버와 같은 파일), journald 1GB·30일
- iptables 80·443 허용(`netfilter-persistent save`)
- env: `DEPLOY_ENV=prod`. 오류 알림(`DISCORD_ERROR_WEBHOOK_URL`, 제목 라벨 `[운영 서버]`)은 2026-12-16에, 탈퇴 알림(`DISCORD_DELETION_WEBHOOK_URL`)은 2026-12-17에 넣었다.
- 장애 알림(`deepme-alert.sh`) 제목은 `🔴 [운영] <유닛> 실패`.

## 전환

전환 절차와 남은 일은 [CUTOVER.md](CUTOVER.md)(런북)에 모은다. 체크는 #118 이슈에서 한다.
