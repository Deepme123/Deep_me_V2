"""Discord 슬래시 명령을 서버(guild)에 등록한다. 명령 정의를 바꿨을 때 한 번 실행한다.

필요한 환경변수: DISCORD_APPLICATION_ID, DISCORD_ALLOWED_GUILD_IDS(쉼표로 여러 개), 그리고 인증 하나 —
DISCORD_BOT_TOKEN(Bot 토큰) 또는 DISCORD_CLIENT_SECRET(OAuth2 Client Secret, client_credentials로 명령 갱신 권한만 받음).
guild 명령은 바로 반영된다(전역 명령은 반영에 시간이 걸려 쓰지 않는다).

    python scripts/register_discord_commands.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.backend.services.discord_metrics import COMMANDS  # noqa: E402


def _auth_header(app_id: str) -> dict[str, str]:
    bot_token = os.getenv("DISCORD_BOT_TOKEN", "").strip()
    if bot_token:
        return {"Authorization": f"Bot {bot_token}"}
    secret = os.environ["DISCORD_CLIENT_SECRET"].strip()
    res = httpx.post(
        "https://discord.com/api/v10/oauth2/token",
        data={"grant_type": "client_credentials", "scope": "applications.commands.update"},
        auth=(app_id, secret),
        timeout=15,
    )
    res.raise_for_status()
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def main() -> int:
    app_id = os.environ["DISCORD_APPLICATION_ID"].strip()
    auth = _auth_header(app_id)
    guilds = [g.strip() for g in os.environ["DISCORD_ALLOWED_GUILD_IDS"].split(",") if g.strip()]
    for guild in guilds:
        res = httpx.put(
            f"https://discord.com/api/v10/applications/{app_id}/guilds/{guild}/commands",
            headers=auth,
            json=COMMANDS,
            timeout=15,
        )
        if res.status_code >= 300:
            print(f"guild {guild}: 실패 {res.status_code} {res.text[:200]}", file=sys.stderr)
            return 1
        print(f"guild {guild}: {', '.join(c['name'] for c in res.json())} 등록")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
