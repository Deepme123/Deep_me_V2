"""사용자의 로그인 토큰 끊기(#223). 실제 토큰과 인증 의존성으로 요청을 보낸다."""

import importlib
import os

os.environ.setdefault("JWT_SECRET_KEY", "test_secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test_refresh")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from starlette.websockets import WebSocketDisconnect

for _module in (
    "app.backend.models.deletion_feedback",
    "app.core.models.emotion",
    "app.backend.models.task",
    "app.analyze.models",
    "app.desire.models.need_card",
):
    importlib.import_module(_module)

from app.backend.core import tokens  # noqa: E402
from app.backend.models.refresh_token import RefreshToken  # noqa: E402
from app.backend.models.user import User  # noqa: E402
from app.backend.routers import auth as auth_router  # noqa: E402
from app.backend.routers import emotion as emotion_router  # noqa: E402
from app.backend.routers import emotion_ws  # noqa: E402
from app.backend.routers import user as user_router  # noqa: E402
from app.backend.services import token_revocation, ws_session_service  # noqa: E402
from app.core.auth import is_token_revoked  # noqa: E402
from app.db import session as db_session  # noqa: E402
from scripts import revoke_user_tokens as command  # noqa: E402

NOW = datetime(2026, 12, 30, 12, 0, 0, 500_000)  # 초 중간
# 토큰 수명(기본 120분) 안이어야 만료가 아니라 끊김으로 막힌 것을 본다.
BEFORE = timedelta(minutes=-1)


@pytest.fixture
def engine(tmp_path):
    # 메모리 DB는 연결 하나를 모든 스레드가 같이 써서, WebSocket 두 개를 열면 서로의 저장을 롤백하는 일이 있다.
    eng = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    SQLModel.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def client(engine, monkeypatch):
    @contextmanager
    def scope():
        with Session(engine) as db:
            yield db

    monkeypatch.setattr(emotion_ws, "session_scope", scope)
    monkeypatch.setattr(ws_session_service, "session_scope", scope)
    monkeypatch.setattr(emotion_ws.CFG, "GREETING_DELAY_MIN_SEC", 0.0)
    monkeypatch.setattr(emotion_ws.CFG, "GREETING_DELAY_MAX_SEC", 0.0)
    app = FastAPI()
    for router in (auth_router.auth_router, user_router.user_router, emotion_router.router, emotion_ws.router):
        app.include_router(router)

    def _db():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[db_session.get_session] = _db
    # 리프레시 쿠키는 Secure라 https로 불러야 다시 실린다.
    return TestClient(app, base_url="https://testserver")


def _add_user(engine) -> UUID:
    with Session(engine) as db:
        user = User(name="u", email=f"{uuid4()}@example.com")
        db.add(user)
        db.commit()
        return user.user_id


def _access_token(monkeypatch, user_id: UUID, *, issued: timedelta = timedelta()) -> str:
    with monkeypatch.context() as m:
        moment = datetime.now(timezone.utc) + issued
        m.setattr(tokens, "_utcnow", lambda: moment)
        return tokens.create_access_token(user_id)


def _add_refresh_token(engine, user_id: UUID) -> str:
    jti = tokens.new_refresh_jti()
    raw, exp = tokens.create_refresh_token(user_id, jti)
    with Session(engine) as db:
        db.add(
            RefreshToken(
                jti=jti, user_id=user_id, token_hash=tokens.sha256_hex(raw), expires_at=exp.replace(tzinfo=None)
            )
        )
        db.commit()
    return raw


def _live_refresh_tokens(engine, user_id: UUID) -> int:
    with Session(engine) as db:
        rows = db.exec(select(RefreshToken).where(RefreshToken.user_id == user_id)).all()
        return sum(row.revoked_at is None for row in rows)


def _revoke(engine, user_id: UUID) -> int:
    with Session(engine) as db:
        return token_revocation.revoke_all_tokens(db, db.get(User, user_id))


def _read_opening(ws) -> None:
    """연결 직후 오는 open_ok와 첫 인사를 모두 받는다. 인사 전송 중에 나가면 서버 작업이 취소돼 테스트가 흔들린다."""
    assert [ws.receive_json()["type"] for _ in range(4)] == ["open_ok", "message_start", "message", "message_end"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def _epoch(moment: datetime) -> int:
    return int(moment.replace(tzinfo=timezone.utc).timestamp())


@pytest.mark.parametrize(
    ("issued_at", "revoked"),
    [
        (_epoch(NOW - timedelta(days=30)), True),
        (_epoch(NOW), True),  # 같은 초에 발급된 토큰(iat는 초로 내림)
        (_epoch(NOW + timedelta(seconds=1)), False),  # 끊은 뒤 새 로그인
        (None, True),  # 발급 시각을 알 수 없는 토큰
    ],
)
def test_is_token_revoked_boundary(issued_at, revoked):
    user = User(name="u", email="u@example.com", tokens_valid_after=NOW)
    assert is_token_revoked(user, issued_at) is revoked


@pytest.mark.parametrize("issued_at", [0, None])
def test_nothing_is_revoked_without_cutoff(issued_at):
    assert is_token_revoked(User(name="u", email="u@example.com"), issued_at) is False
    assert is_token_revoked(None, issued_at) is False


REQUESTS = [
    ("GET", "/me/bearer", None),
    ("GET", "/emotion/sessions", None),
    ("DELETE", "/me", {"reason_codes": [1]}),  # 계정 상태는 보지 않는 경로지만 끊긴 토큰은 막는다
]


@pytest.mark.parametrize(("method", "path", "body"), REQUESTS)
def test_revoked_token_is_rejected_and_new_login_works(client, engine, monkeypatch, method, path, body):
    monkeypatch.setattr("app.backend.services.account_deletion.notify_deletion_requested", lambda *a: None)
    user_id = _add_user(engine)
    old = _access_token(monkeypatch, user_id, issued=BEFORE)
    assert client.get("/me/bearer", headers=_auth(old)).status_code == 200
    _revoke(engine, user_id)

    assert client.request(method, path, headers=_auth(old), json=body).status_code == 401
    with Session(engine) as db:
        assert db.get(User, user_id).deletion_requested_at is None

    new = _access_token(monkeypatch, user_id, issued=timedelta(seconds=2))
    assert client.request(method, path, headers=_auth(new), json=body).status_code == 200


def test_other_users_are_not_affected(client, engine, monkeypatch):
    target, other = _add_user(engine), _add_user(engine)
    _add_refresh_token(engine, target)
    _add_refresh_token(engine, target)
    _add_refresh_token(engine, other)
    token = _access_token(monkeypatch, other, issued=BEFORE)

    assert _revoke(engine, target) == 2

    assert client.get("/me/bearer", headers=_auth(token)).status_code == 200
    assert (_live_refresh_tokens(engine, target), _live_refresh_tokens(engine, other)) == (0, 1)


# 끊긴 토큰으로 로그아웃을 불러도 새로 로그인한 기기의 토큰은 남는다. 쿠키는 그대로 지운다.
def test_logout_with_revoked_token_keeps_new_login(client, engine, monkeypatch):
    user_id = _add_user(engine)
    old = _access_token(monkeypatch, user_id, issued=BEFORE)
    _revoke(engine, user_id)
    _add_refresh_token(engine, user_id)

    resp = client.post("/auth/logout", headers=_auth(old))

    assert resp.status_code == 200
    assert any(h.startswith("access_token=") and "Max-Age=0" in h for h in resp.headers.get_list("set-cookie"))
    assert _live_refresh_tokens(engine, user_id) == 1


@pytest.mark.parametrize("revoked", [False, True])
def test_refresh_token_issued_before_cutoff_cannot_be_used(client, engine, revoked):
    # 끊는 순간과 로그인이 겹쳐 폐기 목록에서 빠진 경우: 행은 살아 있고 기준 시각만 뒤에 있다.
    user_id = _add_user(engine)
    raw = _add_refresh_token(engine, user_id)
    if revoked:
        with Session(engine) as db:
            user = db.get(User, user_id)
            user.tokens_valid_after = token_revocation.utcnow()
            db.add(user)
            db.commit()
    client.cookies.set(tokens.REFRESH_COOKIE_NAME, raw)

    assert client.post("/auth/refresh").status_code == (401 if revoked else 200)


# 끊긴 옛 토큰으로 갱신을 시도해도 새로 로그인한 기기는 유지된다. 끊지 않은 사용자의 재사용은 전처럼 모두 폐기한다.
@pytest.mark.parametrize(("cut_off", "live_after"), [(True, 1), (False, 0)])
def test_reusing_old_refresh_token(client, engine, cut_off, live_after):
    user_id = _add_user(engine)
    old = _add_refresh_token(engine, user_id)
    if cut_off:
        _revoke(engine, user_id)
    else:
        with Session(engine) as db:
            token_revocation.revoke_refresh_tokens(db, user_id)
            db.commit()
    _add_refresh_token(engine, user_id)
    client.cookies.set(tokens.REFRESH_COOKIE_NAME, old)

    assert client.post("/auth/refresh").status_code == 401
    assert _live_refresh_tokens(engine, user_id) == live_after


def test_websocket_closes_revoked_token_with_4401(client, engine, monkeypatch):
    user_id = _add_user(engine)
    old = _access_token(monkeypatch, user_id, issued=BEFORE)
    new = _access_token(monkeypatch, user_id, issued=timedelta(seconds=2))
    _revoke(engine, user_id)

    # accept 뒤에 닫아야 앱이 4401을 받아 로그인 화면으로 간다.
    with client.websocket_connect("/ws/emotion", headers=_auth(old)) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert (exc.value.code, exc.value.reason) == (4401, "token_revoked")

    with client.websocket_connect("/ws/emotion", headers=_auth(new)) as ws:
        _read_opening(ws)


# 이미 열린 대화도 다음 메시지에서 닫힌다. 끊지 않은 사용자의 대화는 이어진다.
@pytest.mark.parametrize("message", [{"type": "message", "text": "안녕"}, {"type": "confirm_close"}, {"type": "open"}])
def test_open_websocket_is_closed_on_next_message(client, engine, monkeypatch, message):
    user_id, other_id = _add_user(engine), _add_user(engine)
    token = _access_token(monkeypatch, user_id, issued=BEFORE)
    other = _access_token(monkeypatch, other_id, issued=BEFORE)
    handled = []

    async def _record(_self, msg):
        handled.append(msg)
        return True

    monkeypatch.setattr(emotion_ws._EmotionWSHandler, "handle_message", _record)

    with (
        client.websocket_connect("/ws/emotion", headers=_auth(token)) as ws,
        client.websocket_connect("/ws/emotion", headers=_auth(other)) as other_ws,
    ):
        for each in (ws, other_ws):
            _read_opening(each)
            each.send_json({"type": "open"})
            assert each.receive_json()["type"] == "open_ok"
        _revoke(engine, user_id)

        ws.send_json(message)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert (exc.value.code, exc.value.reason) == (4401, "token_revoked")

        other_ws.send_json({"type": "open"})
        assert other_ws.receive_json()["type"] == "open_ok"
    assert handled == []  # 닫기만 하고 말을 처리하면 안 된다


def test_open_websocket_is_closed_after_deletion_request(client, engine, monkeypatch):
    user_id = _add_user(engine)
    token = _access_token(monkeypatch, user_id, issued=BEFORE)

    with client.websocket_connect("/ws/emotion", headers=_auth(token)) as ws:
        _read_opening(ws)
        with Session(engine) as db:
            user = db.get(User, user_id)
            user.deletion_requested_at = token_revocation.utcnow()
            db.add(user)
            db.commit()
        ws.send_json({"type": "open"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert (exc.value.code, exc.value.reason) == (4401, "user_not_found")


def test_open_websocket_survives_failed_account_check(client, engine, monkeypatch):
    user_id = _add_user(engine)
    token = _access_token(monkeypatch, user_id, issued=BEFORE)

    with client.websocket_connect("/ws/emotion", headers=_auth(token)) as ws:
        _read_opening(ws)

        def _fail(*_args):
            raise RuntimeError("db down")

        monkeypatch.setattr(emotion_ws, "is_token_revoked", _fail)
        ws.send_json({"type": "open"})
        assert ws.receive_json()["type"] == "open_ok"


def test_command_shows_target_first_and_revokes_only_with_apply(engine, capsys):
    user_id = _add_user(engine)
    _add_refresh_token(engine, user_id)

    with Session(engine) as db:
        assert command.run(db, user_id, apply=False) == 0
    assert _live_refresh_tokens(engine, user_id) == 1
    with Session(engine) as db:
        user = db.get(User, user_id)
        assert user.tokens_valid_after is None
        assert user.email not in capsys.readouterr().out  # 이메일은 가려서 보여 준다

        assert command.run(db, user_id, apply=True) == 0
    assert _live_refresh_tokens(engine, user_id) == 0

    with Session(engine) as db:
        assert command.run(db, uuid4(), apply=True) == 1
