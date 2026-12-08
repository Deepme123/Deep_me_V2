# Oracle 테스트 서버 배포

`develop` push(문서만 바꾼 push 제외) 때 `.github/workflows/deploy-test.yml`이 VM에 SSH로 들어가 `deploy.sh`를 실행한다.
수동 실행(Actions → Deploy test (Oracle) → Run workflow)은 이 워크플로가 기본 브랜치(`main`)에 들어간 뒤부터 버튼이 보인다.
어느 브랜치에서 실행하든 배포하는 것은 `origin/develop`이고, 알림의 커밋은 VM이 실제로 배포한 커밋이다.

| 항목 | 값 |
|---|---|
| 주소 | `https://api-test.deepme.site` (Caddy → `127.0.0.1:8000`) |
| VM | Oracle Cloud 도쿄, `VM.Standard.E2.1.Micro`(1GB, 스왑 2GB), Ubuntu 24.04 |
| 앱 | `/opt/deepme/app`(`develop`), venv `/opt/deepme/venv`(Python 3.11), 사용자 `deepme` |
| 실행 | systemd `deepme-test`(uvicorn), 환경변수 `/etc/deepme/test.env`(`root:deepme` 640, `DEPLOY_ENV=test`·`APP_ENV=production` 포함) |
| DB | 같은 VM의 Postgres 16, DB·롤 `deepme_test`(운영 DB와 분리) |

## 배포 키

- CI의 키는 VM 사용자 `deploy`로만 접속하고, `authorized_keys`의 강제 명령 때문에 `deploy.sh` 외에는 아무것도 실행할 수 없다.
- 레포 Secrets: `ORACLE_TEST_SSH_KEY`(그 키의 개인 키). 선택: `DISCORD_WEBHOOK_URL_TEST`(배포 결과 알림).
- VM 호스트 키는 `known_hosts`에 고정했다. VM을 다시 만들면 `ssh-keyscan -t ed25519 api-test.deepme.site`로 갱신한다.

## VM 설정(한 번)

```bash
# 배포 스크립트 설치(이 파일을 바꿀 때마다 다시 설치)
sudo install -m 755 -o root -g root deploy.sh /usr/local/sbin/deepme-test-deploy

# 배포 전용 사용자와 sudo 권한(이 스크립트 하나만, 인자 없이)
sudo useradd --create-home --shell /bin/sh deploy
echo 'deploy ALL=(root) NOPASSWD: /usr/local/sbin/deepme-test-deploy ""' | sudo tee /etc/sudoers.d/deepme-test-deploy
sudo chmod 440 /etc/sudoers.d/deepme-test-deploy && sudo visudo -c

# 배포 키: 강제 명령 + 포워딩 등 금지. root 소유라 deploy 사용자가 강제 명령을 고칠 수 없다
sudo install -d -m 755 -o root -g root /home/deploy/.ssh
echo 'restrict,command="sudo /usr/local/sbin/deepme-test-deploy" ssh-ed25519 AAAA... deepme-test-deploy' \
  | sudo tee /home/deploy/.ssh/authorized_keys
sudo chown root:root /home/deploy/.ssh/authorized_keys && sudo chmod 644 /home/deploy/.ssh/authorized_keys
```

## 실패했을 때

Actions 로그는 공개되므로 서버 로그와 마이그레이션 출력을 싣지 않는다. VM에서 본다:
`journalctl -u deepme-test-migrate`(마이그레이션), `journalctl -u deepme-test -n 100`(앱).
잡이 시간 초과·취소로 SSH가 끊기면 원격 스크립트가 중간에 멈출 수 있으니, 그때는 VM에서 상태를 확인하고 다시 실행한다.
마이그레이션이 실패하면 재시작 전에 멈추므로 이전 프로세스가 계속 떠 있다.
