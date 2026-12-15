"""Discord 슬래시 명령(Interactions Endpoint). 기획·디자인이 Discord에서 서비스 지표를 조회한다.

Discord가 명령마다 이 주소로 요청을 보낸다. 앱 공개키로 서명을 확인하고, 허용한 서버(guild)에서 온 명령만
처리한다. `DISCORD_APP_PUBLIC_KEY`가 없으면 라우트 전체가 404다. 응답에는 집계 숫자만 싣는다
(`discord_metrics`, 텍스트 칼럼을 읽지 않음).
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from nacl.exceptions import BadSignatureError
from nacl.signing import VerifyKey
from sqlmodel import Session

from app.backend.core.runtime_env import runtime_env_label
from app.backend.services import discord_metrics as dm
from app.db.session import get_engine

logger = logging.getLogger(__name__)

router = APIRouter(tags=["discord"])

# Discord Interaction 타입·응답 타입
_PING = 1
_APPLICATION_COMMAND = 2
_PONG = 1
_CHANNEL_MESSAGE = 4
_EPHEMERAL = 1 << 6


def _public_key() -> str:
    return os.getenv("DISCORD_APP_PUBLIC_KEY", "").strip()


def _allowed_guilds() -> set[str]:
    return {g.strip() for g in os.getenv("DISCORD_ALLOWED_GUILD_IDS", "").split(",") if g.strip()}


def verify_signature(public_key_hex: str, signature_hex: str, timestamp: str, body: bytes) -> bool:
    """Discord 요청 서명(Ed25519, timestamp + 본문) 확인."""
    try:
        VerifyKey(bytes.fromhex(public_key_hex)).verify(
            timestamp.encode() + body, bytes.fromhex(signature_hex)
        )
        return True
    except (BadSignatureError, ValueError):
        return False


def _option(data: dict[str, Any], name: str) -> Any:
    for opt in data.get("options") or []:
        if opt.get("name") == name:
            return opt.get("value")
    return None


def _message(content: str, *, ephemeral: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {"content": content, "allowed_mentions": {"parse": []}}
    if ephemeral:
        data["flags"] = _EPHEMERAL
    return {"type": _CHANNEL_MESSAGE, "data": data}


def run_command(name: str, days: int | None) -> str:
    """명령 이름 → 응답 본문. DB 세션을 열어 집계만 한다(동기 — 스레드풀에서 부른다)."""
    w = dm.window(days)
    env = runtime_env_label()
    with Session(get_engine()) as db:
        if name == "metrics":
            return dm.format_summary(dm.summary(db, w), env)
        if name == "desires":
            return dm.format_distribution("욕구 선택 분포", dm.desire_distribution(db, w), env, w.days)
        if name == "satisfaction":
            return dm.format_distribution(
                "만족도 분포", dm.rating_distribution(db, w), env, w.days, order=[5, 4, 3, 2, 1]
            )
    raise ValueError(f"unknown command: {name}")


_COMMAND_NAMES = {c["name"] for c in dm.COMMANDS}


@router.post("/discord/interactions")
async def discord_interactions(request: Request):
    public_key = _public_key()
    if not public_key:
        raise HTTPException(status_code=404)
    body = await request.body()
    signature = request.headers.get("X-Signature-Ed25519", "")
    timestamp = request.headers.get("X-Signature-Timestamp", "")
    if not signature or not timestamp or not verify_signature(public_key, signature, timestamp, body):
        raise HTTPException(status_code=401, detail="invalid request signature")

    payload = json.loads(body)
    kind = payload.get("type")
    if kind == _PING:
        return JSONResponse({"type": _PONG})
    if kind != _APPLICATION_COMMAND:
        raise HTTPException(status_code=400, detail="unsupported interaction type")

    guild_id = str(payload.get("guild_id") or "")
    if guild_id not in _allowed_guilds():
        return JSONResponse(_message("이 서버에서는 쓸 수 없는 명령입니다.", ephemeral=True))

    data = payload.get("data") or {}
    name = data.get("name", "")
    if name not in _COMMAND_NAMES:
        return JSONResponse(_message("알 수 없는 명령입니다.", ephemeral=True))
    try:
        content = await run_in_threadpool(run_command, name, _option(data, "days"))
    except Exception:
        logger.exception("discord command failed | name=%s", name)
        return JSONResponse(_message("지표를 불러오지 못했습니다. 잠시 후 다시 시도해 주세요.", ephemeral=True))
    logger.info("discord command | name=%s guild=%s", name, guild_id)
    return JSONResponse(_message(content))
