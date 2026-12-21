import json
import os
from datetime import timedelta
from uuid import uuid4

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-discord-interactions")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-discord-interactions-refresh")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from nacl.signing import SigningKey
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.analyze.models  # noqa: F401 — create_all에 analysiscard·satisfactionrating 등록
from app.analyze.models import AnalysisCard, SatisfactionRating
from app.backend.models.deletion_feedback import DeletionFeedback
from app.backend.models.user import User
from app.backend.routers import discord_interactions as di
from app.backend.services import discord_metrics as dm
from app.core.clock import utcnow
from app.core.models.emotion import EmotionSession, EmotionStep
from app.desire.models.need_card import UserNeedSelection

SECRET_TEXT = "팀장이소리친비밀"
GUILD = "111"

_key = SigningKey.generate()
_PUBLIC_HEX = _key.verify_key.encode().hex()


def _signed(payload: dict) -> tuple[bytes, dict]:
    body = json.dumps(payload).encode()
    ts = "1700000000"
    sig = _key.sign(ts.encode() + body).signature.hex()
    return body, {"X-Signature-Ed25519": sig, "X-Signature-Timestamp": ts, "Content-Type": "application/json"}


@pytest.fixture
def engine():
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(eng)
    return eng


def _seed(engine):
    now = utcnow()
    old = now - timedelta(days=30)
    with Session(engine) as db:
        u1 = User(name="a", email="a@example.com", created_at=now - timedelta(days=1))
        u2 = User(name="b", email="b@example.com", created_at=old, deletion_requested_at=now - timedelta(days=2))
        db.add_all([u1, u2])
        db.commit()
        s1 = EmotionSession(user_id=u1.user_id, started_at=now - timedelta(days=1), ended_at=now)
        s2 = EmotionSession(user_id=u1.user_id, started_at=now - timedelta(days=2))
        s_old = EmotionSession(user_id=u2.user_id, started_at=old, ended_at=old)  # 기간 밖: 말을 했고 종료됨
        # 대화 화면을 열고 인사만 받은 세션(사용자 말 없음)
        s_greet = EmotionSession(user_id=u1.user_id, started_at=now - timedelta(days=3))
        # 말 없이 종료된 세션(클라이언트 close)은 종료 세션에 넣지 않는다
        s_closed_silent = EmotionSession(user_id=u1.user_id, started_at=now - timedelta(days=3), ended_at=now)
        db.add_all([s1, s2, s_old, s_greet, s_closed_silent])
        db.commit()
        steps = [
            EmotionStep(session_id=s1.session_id, step_order=1, step_type="assistant", user_input="", gpt_response="안녕"),
            EmotionStep(session_id=s1.session_id, step_order=2, step_type="user", user_input=SECRET_TEXT, gpt_response=""),
            EmotionStep(session_id=s1.session_id, step_order=3, step_type="user", user_input=SECRET_TEXT, gpt_response=""),
            EmotionStep(session_id=s2.session_id, step_order=1, step_type="user", user_input=SECRET_TEXT, gpt_response=""),
            EmotionStep(session_id=s_old.session_id, step_order=1, step_type="user", user_input="old", gpt_response=""),
            EmotionStep(session_id=s_greet.session_id, step_order=1, step_type="assistant", user_input="", gpt_response="안녕"),
        ]
        db.add_all(steps)
        db.add(AnalysisCard(session_id=s1.session_id, created_at=now, tags=[SECRET_TEXT]))
        db.add(UserNeedSelection(user_id=u1.user_id, selected_codes=["Safe"], session_id=s1.session_id, created_at=now))
        db.add(UserNeedSelection(user_id=u1.user_id, selected_codes=["Safe"], session_id=s2.session_id, created_at=now))
        db.add(UserNeedSelection(user_id=u1.user_id, selected_codes=["Fun"], session_id=None, created_at=old))
        db.add(SatisfactionRating(session_id=s1.session_id, rating=4, updated_at=now))
        db.add(SatisfactionRating(session_id=s2.session_id, rating=2, updated_at=now))
        # 탈퇴 신청: u2(유저 행 남음)와, 유예 뒤 유저 행이 이미 지워진 신청 1건, 창 밖 신청 1건
        db.add(DeletionFeedback(user_id=u2.user_id, reason_codes=[1], created_at=now - timedelta(days=2)))
        db.add(DeletionFeedback(user_id=uuid4(), reason_codes=[2], created_at=now - timedelta(days=6)))
        db.add(DeletionFeedback(user_id=uuid4(), reason_codes=[3], created_at=old))
        db.commit()


def test_summary_counts_only_inside_window(engine):
    _seed(engine)
    with Session(engine) as db:
        s = dm.summary(db, dm.window(7))
    assert (s.signups, s.sessions_started, s.sessions_talked, s.active_users, s.sessions_ended) == (1, 4, 2, 1, 1)
    # 탈퇴 신청은 유저 행이 지워진 신청(6일 전)도 센다
    assert (s.cards, s.desire_selections, s.ratings, s.deletion_requests) == (1, 2, 2, 2)
    assert s.avg_user_turns == pytest.approx(1.5)  # s1 2턴, s2 1턴
    assert s.avg_rating == pytest.approx(3.0)


def test_distributions(engine):
    _seed(engine)
    with Session(engine) as db:
        w = dm.window(7)
        assert dm.desire_distribution(db, w) == {"Safe": 2}
        assert dm.rating_distribution(db, w) == {4: 1, 2: 1}


@pytest.mark.parametrize(("days", "expected"), [(None, 7), (0, 1), (-5, 1), (30, 30), (999, 90)])
def test_clamp_days(days, expected):
    assert dm.clamp_days(days) == expected


@pytest.fixture
def client(engine, monkeypatch):
    _seed(engine)
    monkeypatch.setenv("DISCORD_APP_PUBLIC_KEY", _PUBLIC_HEX)
    monkeypatch.setenv("DISCORD_ALLOWED_GUILD_IDS", GUILD)
    monkeypatch.setattr(di, "get_engine", lambda: engine)
    app = FastAPI()
    app.include_router(di.router)
    return TestClient(app)


def test_route_is_404_without_public_key(monkeypatch):
    monkeypatch.delenv("DISCORD_APP_PUBLIC_KEY", raising=False)
    app = FastAPI()
    app.include_router(di.router)
    body, headers = _signed({"type": 1})
    assert TestClient(app).post("/discord/interactions", content=body, headers=headers).status_code == 404


def test_ping_needs_valid_signature(client):
    body, headers = _signed({"type": 1})
    ok = client.post("/discord/interactions", content=body, headers=headers)
    assert ok.status_code == 200 and ok.json() == {"type": 1}

    tampered = dict(headers, **{"X-Signature-Ed25519": "00" * 64})
    assert client.post("/discord/interactions", content=body, headers=tampered).status_code == 401
    assert client.post("/discord/interactions", content=body + b" ", headers=headers).status_code == 401


def test_command_from_other_guild_is_refused(client):
    body, headers = _signed({"type": 2, "guild_id": "999", "data": {"name": "metrics"}})
    res = client.post("/discord/interactions", content=body, headers=headers).json()
    assert res["data"]["flags"] == 1 << 6
    assert "쓸 수 없는" in res["data"]["content"]


@pytest.mark.parametrize("name", [c["name"] for c in dm.COMMANDS])
def test_every_registered_command_answers_without_user_text(client, name):
    # 등록하는 명령마다 라우터가 답하고, 응답에 대화 원문·카드 내용이 들어가지 않는다.
    body, headers = _signed(
        {"type": 2, "guild_id": GUILD, "data": {"name": name, "options": [{"name": "days", "value": 7}]}}
    )
    res = client.post("/discord/interactions", content=body, headers=headers).json()
    assert res["type"] == 4
    content = res["data"]["content"]
    assert "최근 7일" in content
    assert SECRET_TEXT not in content
    assert res["data"]["allowed_mentions"] == {"parse": []}


def test_unknown_command_is_refused(client):
    body, headers = _signed({"type": 2, "guild_id": GUILD, "data": {"name": "drop_table"}})
    res = client.post("/discord/interactions", content=body, headers=headers).json()
    assert res["data"]["flags"] == 1 << 6
    assert "알 수 없는" in res["data"]["content"]


def test_metrics_message_shows_counts(client):
    body, headers = _signed({"type": 2, "guild_id": GUILD, "data": {"name": "metrics"}})
    content = client.post("/discord/interactions", content=body, headers=headers).json()["data"]["content"]
    assert "열린 대화 세션     4" in content
    # 비율: 말을 한 세션은 열린 세션 대비, 종료는 말을 한 세션 대비(인사만 받은 세션 제외)
    assert "말을 한 세션       2 (열린 세션의 50%)" in content
    assert "대화 종료 세션     1 (말을 한 세션의 50%)" in content
    assert "만족도 응답        2 (평균 3.00)" in content
