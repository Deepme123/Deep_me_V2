# Oracle 테스트 서버 배포

`develop` push(문서만 바꾼 push 제외) 때 `.github/workflows/deploy-test.yml`이 공용 워크플로 `deploy-oracle.yml`로 그 커밋으로 CI(`ci.yml`, 테스트·마이그레이션 검사)를 먼저 돌리고,
통과하면 VM에 SSH로 들어가 `deploy.sh <커밋>`을 실행한다. VM은 그 커밋이 `develop`에 있는지 확인한 뒤 **정확히 그 커밋**을 배포한다
(그사이 develop이 앞서 나가도 검사 안 된 커밋은 나가지 않는다). CI가 실패하면 배포하지 않고 Discord에 실패로 알린다.
수동 실행(Actions → Deploy test (Oracle) → Run workflow)은 이 워크플로가 기본 브랜치(`main`)에 들어간 뒤부터 버튼이 보인다.
어느 브랜치에서 실행하든 그 시점의 `develop` 커밋을 검사하고 배포하며, 알림의 커밋은 VM이 실제로 배포한 커밋이다.

| 항목 | 값 |
|---|---|
| 주소 | `https://api-test.deepme.site` (Caddy → `127.0.0.1:8000`) |
| VM | Oracle Cloud 도쿄, `VM.Standard.E2.1.Micro`(1GB, 스왑 2GB), Ubuntu 24.04 |
| 앱 | `/opt/deepme/app`(`develop`), venv `/opt/deepme/venv`(Python 3.13, deadsnakes PPA의 `python3.13`·`python3.13-venv`. Ubuntu 24.04 기본은 3.12), 사용자 `deepme` |
| 실행 | systemd `deepme-test`(uvicorn), 환경변수 `/etc/deepme/test.env`(`root:deepme` 640, `DEPLOY_ENV=test`·`APP_ENV=production` 포함) |
| DB | 같은 VM의 Postgres 16, DB·롤 `deepme_test`(운영 DB와 분리), 조회 전용 롤 `deepme_readonly` |

## 공용 파일

운영 서버(`deploy/oracle-prod/README.md`)와 같이 쓴다. `deploy.sh`는 VM의 `/etc/deepme/deploy.conf`(root 소유·다른 사용자 쓰기 불가)가 있으면
그 값(브랜치·서비스·env 파일·마이그레이션 env 파일)을 쓰고, 없으면 이 테스트 서버 기본값을 쓴다. `ssh-deploy.sh`·`notify-discord.sh`는 워크플로가 부르는 배포·알림 단계다.

## 배포 키

- CI의 키는 VM 사용자 `deploy`로만 접속하고, `authorized_keys`의 강제 명령 때문에 `deploy.sh` 외에는 아무것도 실행할 수 없다. 보낸 명령 문자열은 인자 하나로만 넘어가고, 스크립트가 40자리 16진수가 아니면 거부한다.
- 레포 Secrets: `ORACLE_TEST_SSH_KEY`(그 키의 개인 키). 선택: `DISCORD_WEBHOOK_URL_TEST`(배포 결과 알림).
- VM 호스트 키는 `known_hosts`에 고정했다. VM을 다시 만들면 `ssh-keyscan -t ed25519 api-test.deepme.site`로 갱신한다.

## VM 설정(한 번)

```bash
# 배포 스크립트 설치(이 파일을 바꿀 때마다 다시 설치)
sudo install -m 755 -o root -g root deploy.sh /usr/local/sbin/deepme-test-deploy

# 배포 전용 사용자와 sudo 권한(이 스크립트 하나만. 인자는 스크립트가 커밋 해시 형식만 받음)
sudo useradd --create-home --shell /bin/sh deploy
echo 'deploy ALL=(root) NOPASSWD: /usr/local/sbin/deepme-test-deploy *' | sudo tee /etc/sudoers.d/deepme-test-deploy
sudo chmod 440 /etc/sudoers.d/deepme-test-deploy && sudo visudo -c

# 배포 키: 강제 명령 + 포워딩 등 금지. root 소유라 deploy 사용자가 강제 명령을 고칠 수 없다
sudo install -d -m 755 -o root -g root /home/deploy/.ssh
echo 'restrict,command="sudo /usr/local/sbin/deepme-test-deploy \"$SSH_ORIGINAL_COMMAND\"" ssh-ed25519 AAAA... deepme-test-deploy' \
  | sudo tee /home/deploy/.ssh/authorized_keys
sudo chown root:root /home/deploy/.ssh/authorized_keys && sudo chmod 644 /home/deploy/.ssh/authorized_keys

# 유휴 회수 방지: 매일 03:00 KST에 vCPU 하나를 120분 쓴다(가장 낮은 우선순위)
sudo install -m 644 deepme-keepalive.service deepme-keepalive.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now deepme-keepalive.timer

# 로그(journald) 보관 한도: 1GB, 30일
sudo install -d /etc/systemd/journald.conf.d
sudo install -m 644 journald-deepme.conf /etc/systemd/journald.conf.d/deepme.conf
sudo systemctl restart systemd-journald
```

Oracle은 Always Free 인스턴스가 7일 동안 CPU 95번째 백분위·네트워크 사용률이 모두 20% 미만이면 회수할 수 있다
([Always Free Resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm)).
테스트 서버의 평소 사용량은 이보다 낮아, 하루 120분(시간의 약 8.3%) CPU를 써서 95번째 백분위를 기준 위로 올린다. 90분(6.25%)일 때 콘솔 CpuUtilization(Mean)이 그 시간 동안 50~80%로 찍혀 기준을 넘었지만(2026-12-10), 상위 5%와의 차이가 하루 약 18분뿐이라 여유를 두었다.
효과는 콘솔 Instance → Metrics의 CPU 사용률로 확인한다. 부트 볼륨 백업(무료 5개)을 하나 남겨 두면 회수돼도 그 백업으로 다시 만들 수 있다.

## 웹서버(Caddy)와 앱 유닛

`Caddyfile`과 `deepme-test.service`(운영은 `deploy/oracle-prod/`의 `Caddyfile`·`deepme-prod.service`)는 VM에 손으로 설치한다. VM에서 직접 고치지 말고 저장소를 고친 뒤 다시 설치한다.
Caddy를 reload하거나 앱을 재시작하면 진행 중인 감정대화가 끊기므로, 먼저 앱에 붙은 연결이 0인지 본다.

```bash
ss -Htn state established '( sport = :8000 )' | wc -l   # 0이어야 한다

# Caddy 설치(새 VM만): https://caddyserver.com/docs/install#debian-ubuntu-raspbian 의 stable 저장소로 한다.
# Ubuntu 기본 저장소의 caddy는 쓰지 않는다(업데이트 작업이 /etc/apt/sources.list.d/caddy-stable.list를 읽는다).

# Caddyfile
caddy validate --config Caddyfile --adapter caddyfile
sudo install -m 644 -o root -g root Caddyfile /etc/caddy/Caddyfile && sudo systemctl reload caddy

# 앱 유닛
sudo install -m 644 -o root -g root deepme-test.service /etc/systemd/system/deepme-test.service
sudo systemctl daemon-reload && sudo systemctl enable deepme-test && sudo systemctl restart deepme-test
```

Caddy는 Ubuntu 자동 업데이트 대상이 아니다. `deepme-caddy-update.timer`가 매일 04:30 KST에 새 버전을 확인하고, 앱에 붙은 연결이 없을 때만 올린다(약 10분 간격으로 6번까지 확인하고, 계속 있으면 다음 날로 미룬다).
결과는 `journalctl -u deepme-caddy-update`. 테스트 서버는 실패해도 알림이 없다(운영은 Discord 오류 채널로 알림).

```bash
sudo install -m 755 -o root -g root deepme-caddy-update.sh /usr/local/sbin/deepme-caddy-update
sudo install -m 644 deepme-caddy-update.service deepme-caddy-update.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now deepme-caddy-update.timer
```

## VM 접속·DB 확인

사람마다 자기 SSH 키를 VM의 `ubuntu` 사용자에 등록해 쓴다. 키를 복사해 돌리지 않으므로, 한 사람·PC만 끊을 때 그 키 한 줄을 지우면 된다.
`ubuntu`는 sudo 권한이 있는 관리자 계정이다.

### 키 등록

1. 접속할 PC에서 키를 만들고 공개 키와 지문을 출력한다.
   ```bash
   # Mac
   ssh-keygen -t ed25519 -f ~/.ssh/deepme_oci -C "이름-pc"
   cat ~/.ssh/deepme_oci.pub && ssh-keygen -lf ~/.ssh/deepme_oci.pub
   # Windows(PowerShell)
   mkdir $HOME\.ssh -Force | Out-Null
   ssh-keygen -t ed25519 -f $HOME\.ssh\deepme_oci -C "이름-pc"
   type $HOME\.ssh\deepme_oci.pub; ssh-keygen -lf $HOME\.ssh\deepme_oci.pub
   ```
2. **공개 키 한 줄**(`ssh-ed25519 AAAA… 이름-pc`)을 이미 접속 가능한 사람에게 보낸다. 지문(`SHA256:…`)은 키가 바뀌지 않았는지 대조용으로 따로 알려 준다. 개인 키(`.pub` 없는 파일)는 그 PC 밖으로 보내지 않는다.
3. 등록하는 사람은 VM에서 `~/.ssh/authorized_keys`에 한 줄 추가하고, `ssh-keygen -lf ~/.ssh/authorized_keys`로 지문이 요청자가 알려 준 값과 같은지 확인한다.
4. 끊을 때는 같은 파일에서 그 줄을 지운다.

### SSH 접속

```bash
ssh -i ~/.ssh/deepme_oci ubuntu@api-test.deepme.site
```

### DB 보기 (DBeaver)

DB는 VM 안에서만 열려 있어(인터넷에 5432를 열지 않음) SSH 터널로 접속한다.

| 탭 | 항목 | 값 |
|---|---|---|
| Main | Host / Port | `127.0.0.1` / `5432` (VM 안에서 본 주소) |
| Main | Database / Username | `deepme_test` / `deepme_readonly`(조회 전용) |
| Main | Password | `ssh -i ~/.ssh/deepme_oci ubuntu@api-test.deepme.site 'sudo cat /etc/deepme/db_readonly_password'` 출력값 |
| SSH | Use SSH Tunnel | **체크** |
| SSH | Host / Port / User | `api-test.deepme.site` / `22` / `ubuntu` |
| SSH | Authentication / Private key | Public Key / 그 PC의 키 절대 경로(`/Users/<이름>/.ssh/deepme_oci`, Windows `C:\Users\<이름>\.ssh\deepme_oci`. `.pub` 아님) |

- `FATAL: role "deepme_readonly" does not exist`가 나면 SSH 터널이 꺼져 있어 자기 PC의 Postgres에 붙은 것이다.
- Mac 파일 선택 창은 `.ssh`(숨김 폴더)를 보여 주지 않는다. `Cmd + Shift + .`로 숨김 파일을 보이게 하거나 경로를 직접 입력한다.
- `deepme_readonly`는 조회만 된다(읽기 전용 트랜잭션 + SELECT 권한만. 마이그레이션(`deepme_test`)이 만드는 새 테이블도 자동으로 조회 가능).
  고쳐야 할 때는 VM에서 앱 계정(`deepme_test`, 비밀번호 `/etc/deepme/db_password`)으로 한다.
- 조회도 트랜잭션이 끝날 때까지 테이블 잠금을 잡는다. 트랜잭션을 연 채 두면 배포 마이그레이션과 앱이 함께 멈추므로 DBeaver는 자동 커밋(기본값)으로 쓴다.
  안전장치로 이 계정은 트랜잭션 안에서 쿼리 없이 5분이 지나면 세션이 끊기고, 쿼리 하나는 60초를 넘기면 중단된다.
- 테스터의 이메일과 대화 원문이 들어 있으니 화면 공유·캡처에 주의한다.

터미널로 바로 볼 때(Windows PowerShell은 줄바꿈 `\` 없이 한 줄로):

```bash
ssh -t -i ~/.ssh/deepme_oci ubuntu@api-test.deepme.site \
  'PGPASSWORD=$(sudo cat /etc/deepme/db_readonly_password) psql -h 127.0.0.1 -U deepme_readonly -d deepme_test'
# \dt 테이블 목록, SELECT count(*) FROM "user"; (user는 예약어라 따옴표), \q 종료
```

## 실패했을 때

Actions 로그는 공개되므로 서버 로그와 마이그레이션 출력을 싣지 않는다. VM에서 본다:
`journalctl -u deepme-test-migrate`(마이그레이션), `journalctl -u deepme-test -n 100`(앱).
잡이 시간 초과·취소로 SSH가 끊기면 원격 스크립트가 중간에 멈출 수 있으니, 그때는 VM에서 상태를 확인하고 다시 실행한다.
배포 스크립트는 지금 배포된 것보다 예전 커밋으로 가는 배포를 거부한다(옛 Actions 실행을 다시 돌려도 되돌아가지 않음).
되돌려야 하면 `ubuntu`로 접속해 `sudo -u deepme git -C /opt/deepme/app reset --hard <커밋>` → `sudo -u deepme /opt/deepme/venv/bin/pip install -r /opt/deepme/app/requirements.txt` → `sudo systemctl restart deepme-test`로 직접 한다
(그 커밋보다 새 마이그레이션이 이미 적용돼 있으면 `alembic downgrade`가 먼저 필요하다).
마이그레이션이 실패하면 재시작 전에 멈추므로 이전 프로세스가 계속 떠 있다.
