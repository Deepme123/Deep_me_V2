"""재연결 시 기존 세션 이어 붙이기(#110).

앱은 백그라운드 복귀·연결 끊김 뒤 다시 연결할 때 쿼리 `session_id`로 기존 세션을 보낸다. 이 사용자의 끝나지 않은
세션이면 새 세션·첫 인사 없이 그 세션에 다시 붙어야 한다.
"""

import importlib
import os
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select
from app.core.clock import utcnow

os.environ.setdefault("JWT_SECRET_KEY", "test-ws-resume-secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-ws-resume-refresh")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

emotion_ws = importlib.import_module("app.backend.routers.emotion_ws")
ws_session_service = importlib.import_module("app.backend.services.ws_session_service")
greeting_loader = importlib.import_module("app.backend.core.greeting_loader")
user_model = importlib.import_module("app.backend.models.user")
GreetingMessageStat = importlib.import_module("app.backend.models.greeting_message").GreetingMessageStat
emotion_models = importlib.import_module("app.core.models.emotion")
EmotionSession = emotion_models.EmotionSession
EmotionStep = emotion_models.EmotionStep
# 분석 카드 테이블도 만들어지게 모델을 등록한다.
importlib.import_module("app.analyze.models")


def _add_user(db: Session) -> UUID:
    user = user_model.User(name="tester", email=f"{uuid4()}@example.com")
    db.add(user)
    db.commit()
    db.refresh(user)
    return user.user_id


def _add_session(db: Session, user_id: UUID, *, user_turns: int, ended: bool = False) -> UUID:
    session = EmotionSession(user_id=user_id, started_at=utcnow())
    if ended:
        session.ended_at = utcnow()
    db.add(session)
    db.commit()
    db.refresh(session)
    order = 1
    db.add(EmotionStep(session_id=session.session_id, step_order=order, step_type="assistant",
                       user_input="", gpt_response="인사"))
    for _ in range(user_turns):
        order += 1
        db.add(EmotionStep(session_id=session.session_id, step_order=order, step_type="user",
                           user_input="말", gpt_response=""))
        order += 1
        db.add(EmotionStep(session_id=session.session_id, step_order=order, step_type="assistant",
                           user_input="", gpt_response="답"))
    db.commit()
    return session.session_id


@pytest.fixture
def ws_app(monkeypatch, tmp_path):
    # 파일 SQLite에 스레드마다 별도 연결(기본 풀)을 쓴다. 메모리 SQLite + StaticPool은 모든 스레드가 연결 하나를 같이 써서,
    # 두 WS 연결이 동시에 DB를 쓰는 테스트에서 트랜잭션이 섞여 방금 쓴 행이 안 보이는 일이 CI에서 났다(#163). 운영 Postgres처럼 연결을 나눈다.
    engine = create_engine(f"sqlite:///{tmp_path / 'ws.db'}", connect_args={"check_same_thread": False, "timeout": 30})
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        user_id = _add_user(db)
        other_id = _add_user(db)
        for index in range(len(greeting_loader.get_greeting_messages())):
            db.add(GreetingMessageStat(message_index=index, selected_count=0))
        db.commit()

    @contextmanager
    def fake_session_scope():
        with Session(engine) as db:
            yield db

    monkeypatch.setattr(emotion_ws, "session_scope", fake_session_scope)
    monkeypatch.setattr(ws_session_service, "session_scope", fake_session_scope)
    monkeypatch.setattr(
        emotion_ws, "protocol_decode_user_id_from_token", lambda token: user_id if token == "test-token" else None
    )
    monkeypatch.setattr(emotion_ws, "get_system_prompt", lambda: "system")
    # 인사가 있다면 open_ok 바로 뒤, pong보다 먼저 온다.
    monkeypatch.setattr(emotion_ws.CFG, "GREETING_DELAY_MIN_SEC", 0.0)
    monkeypatch.setattr(emotion_ws.CFG, "GREETING_DELAY_MAX_SEC", 0.0)

    app = FastAPI()
    app.include_router(emotion_ws.router)
    yield TestClient(app), engine, user_id, other_id
    engine.dispose()


def _connect_and_read(client: TestClient, query: str = "") -> tuple[dict, dict]:
    """open_ok와 그다음 메시지. ping을 보내 인사가 없으면 pong이 바로 온다."""
    with client.websocket_connect(f"/ws/emotion{query}", headers={"authorization": "Bearer test-token"}) as ws:
        open_event = ws.receive_json()
        ws.send_json({"type": "ping"})
        following = ws.receive_json()
    return open_event, following


def _session_count(engine) -> int:
    with Session(engine) as db:
        return len(db.exec(select(EmotionSession)).all())


def test_reconnect_with_open_session_resumes_without_greeting(ws_app):
    client, engine, user_id, _ = ws_app
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=3)
    before = _session_count(engine)

    open_event, following = _connect_and_read(client, f"?session_id={session_id}")

    assert open_event == {"type": "open_ok", "session_id": str(session_id), "turns": 3}
    assert following["type"] == "pong"
    assert _session_count(engine) == before


@pytest.mark.parametrize("case", ["other_user", "unknown", "not_uuid", "no_user_turn"])
def test_reconnect_that_cannot_resume_opens_new_session_with_greeting(ws_app, case):
    client, engine, user_id, other_id = ws_app
    with Session(engine) as db:
        if case == "other_user":
            requested = str(_add_session(db, other_id, user_turns=1))
        elif case == "no_user_turn":
            # 첫 인사가 오기 전에 끊긴 세션: 이으면 인사 없는 빈 대화가 된다.
            requested = str(_add_session(db, user_id, user_turns=0))
        elif case == "unknown":
            requested = str(uuid4())
        else:
            requested = "not-a-uuid"
    before = _session_count(engine)

    open_event, following = _connect_and_read(client, f"?session_id={requested}")

    assert open_event["type"] == "open_ok"
    assert open_event["session_id"] != requested
    assert following["type"] == "message_start"
    assert _session_count(engine) == before + 1


def test_first_connection_without_session_id_opens_new_session_with_greeting(ws_app):
    client, engine, _, _ = ws_app

    open_event, following = _connect_and_read(client)

    assert open_event["type"] == "open_ok"
    assert following["type"] == "message_start"
    assert _session_count(engine) == 1


def _steps(engine, session_id: UUID) -> list:
    with Session(engine) as db:
        return list(
            db.exec(select(EmotionStep).where(EmotionStep.session_id == session_id).order_by(EmotionStep.step_order))
        )


def test_message_after_resume_continues_history_in_same_session(ws_app, monkeypatch):
    client, engine, user_id, _ = ws_app
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=2)
    seen: list = []

    def fake_stream(**kwargs):
        seen.append(kwargs["conversation"])
        yield "이어서 듣고 있어."

    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream)
    monkeypatch.setattr(emotion_ws.CFG, "JUDGE_ENABLED", False)
    monkeypatch.setattr(emotion_ws, "is_test_runtime", lambda: False)
    before = _session_count(engine)

    with client.websocket_connect(
        f"/ws/emotion?session_id={session_id}", headers={"authorization": "Bearer test-token"}
    ) as ws:
        assert ws.receive_json()["type"] == "open_ok"
        ws.send_json({"type": "message", "text": "다시 왔어"})
        while ws.receive_json()["type"] != "message":
            pass

    # 노아가 이전 대화를 받는다.
    assert ("user", "말") in seen[0]
    assert seen[0][-1] == ("user", "다시 왔어")
    # 같은 세션에 이어서 저장된다(인사 1 + 2턴 = 5 다음).
    orders = [(step.step_order, step.step_type) for step in _steps(engine, session_id)]
    assert orders[-2:] == [(6, "user"), (7, "assistant")]
    assert _session_count(engine) == before


def _signal_after_ended_check(monkeypatch) -> threading.Event:
    """재연결 서버는 open_ok를 보낸 뒤 세션이 닫혔는지 DB에서 확인한다. 그 확인이 끝나(세션 정리까지) 신호를 준다.
    그 확인보다 먼저 테스트가 세션을 닫으면 확인이 바로 종료를 다시 보내, 다른 경로(끊긴 사이 닫힌 세션에 재연결)를 시험하게 된다."""
    checked = threading.Event()
    original_with_db = emotion_ws.session_with_db
    ended_check = emotion_ws.session_is_session_ended

    async def wrapped(fn, *args, **kwargs):
        try:
            return await original_with_db(fn, *args, **kwargs)
        finally:
            if fn is ended_check:
                checked.set()

    monkeypatch.setattr(emotion_ws, "session_with_db", wrapped)
    return checked


def test_turn_on_session_closed_by_previous_connection_replays_close(ws_app, monkeypatch, wait_until):
    client, engine, user_id, _ = ws_app
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=2)

    async def fake_card(sid):
        return {"card_id": "card-1", "session_id": str(sid)}

    monkeypatch.setattr(emotion_ws, "post_action_load_latest_analysis_card_async", fake_card)

    def must_not_stream(**_kwargs):
        raise AssertionError("끝난 세션에서 노아 답을 만들면 안 된다")

    monkeypatch.setattr(emotion_ws, "stream_noa_response", must_not_stream)
    ended_checked = _signal_after_ended_check(monkeypatch)

    with client.websocket_connect(
        f"/ws/emotion?session_id={session_id}", headers={"authorization": "Bearer test-token"}
    ) as ws:
        assert ws.receive_json()["type"] == "open_ok"
        wait_until(ended_checked.is_set, message="재연결 직후 세션 종료 확인이 끝나지 않음")
        # 이어 붙은 뒤, 이전 연결의 끝인사 턴이 세션을 닫았다.
        with Session(engine) as db:
            session = db.get(EmotionSession, session_id)
            session.ended_at = utcnow()
            db.add(session)
            db.commit()
        ws.send_json({"type": "message", "text": "다시 왔어"})
        close_ok = ws.receive_json()
        card = ws.receive_json()

    assert close_ok["type"] == "close_ok"
    assert card["type"] == "analysis_card_ready"
    assert card["card"]["card_id"] == "card-1"
    assert len(_steps(engine, session_id)) == 5


def test_turn_lock_is_shared_per_session():
    a, b = uuid4(), uuid4()
    lock_a = emotion_ws._session_turn_lock(a)
    assert emotion_ws._session_turn_lock(a) is lock_a
    assert emotion_ws._session_turn_lock(b) is not lock_a


def test_overlapping_turns_on_same_session_are_serialized(ws_app, monkeypatch):
    """이전 연결이 답을 만드는 동안 새 연결(같은 세션)이 말해도, 턴이 차례로 돌아 step_order가 겹치지 않는다."""
    import threading
    import time as _time

    client, engine, user_id, _ = ws_app
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=2)
    release_first = threading.Event()
    first_entered = threading.Event()
    calls: list = []

    def fake_stream(**kwargs):
        calls.append(kwargs["conversation"][-1][1])
        if len(calls) == 1:
            first_entered.set()
            release_first.wait(5)
        yield "응."

    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream)
    monkeypatch.setattr(emotion_ws.CFG, "JUDGE_ENABLED", False)
    monkeypatch.setattr(emotion_ws, "is_test_runtime", lambda: False)
    url = f"/ws/emotion?session_id={session_id}"
    headers = {"authorization": "Bearer test-token"}

    # 운영처럼 두 연결이 이벤트 루프 하나를 쓰게 한다(with 없이 쓰면 연결마다 루프가 따로 열린다).
    with client, client.websocket_connect(url, headers=headers) as old, client.websocket_connect(
        url, headers=headers
    ) as new:
        assert old.receive_json()["type"] == "open_ok"
        assert new.receive_json()["type"] == "open_ok"
        old.send_json({"type": "message", "text": "첫 말"})
        assert first_entered.wait(5)
        new.send_json({"type": "message", "text": "둘째 말"})
        _time.sleep(0.3)
        # 첫 턴이 끝나기 전에는 둘째 턴이 노아를 부르지 않는다.
        assert calls == ["첫 말"]
        release_first.set()
        while old.receive_json()["type"] != "message":
            pass
        while new.receive_json()["type"] != "message":
            pass

    assert calls == ["첫 말", "둘째 말"]
    steps = [(s.step_order, s.step_type, s.user_input) for s in _steps(engine, session_id)]
    assert steps[-4:] == [(6, "user", "첫 말"), (7, "assistant", ""), (8, "user", "둘째 말"), (9, "assistant", "")]


def test_reconnect_to_session_closed_while_away_replays_close_instead_of_greeting(ws_app, monkeypatch):
    """끊긴 사이 이전 연결의 끝인사 턴이 세션을 닫았으면, 새 세션·인사 대신 같은 세션으로 종료와 카드를 다시 보낸다."""
    client, engine, user_id, _ = ws_app
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=2, ended=True)

    async def fake_card(sid):
        return {"card_id": "card-1", "session_id": str(sid)}

    monkeypatch.setattr(emotion_ws, "post_action_load_latest_analysis_card_async", fake_card)
    before = _session_count(engine)

    with client.websocket_connect(
        f"/ws/emotion?session_id={session_id}", headers={"authorization": "Bearer test-token"}
    ) as ws:
        open_event = ws.receive_json()
        close_ok = ws.receive_json()
        card = ws.receive_json()

    assert open_event == {"type": "open_ok", "session_id": str(session_id), "turns": 2}
    assert close_ok["type"] == "close_ok"
    assert card["type"] == "analysis_card_ready"
    assert _session_count(engine) == before


def test_load_latest_analysis_card_returns_latest_meaningful_card(ws_app, monkeypatch):
    import asyncio
    from datetime import timedelta

    _, engine, user_id, _ = ws_app
    analyze_models = importlib.import_module("app.analyze.models")
    ws_post_actions = importlib.import_module("app.backend.services.ws_post_actions")

    @contextmanager
    def fake_session_scope():
        with Session(engine) as db:
            yield db

    monkeypatch.setattr(ws_post_actions, "session_scope", fake_session_scope)
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=1)
        empty_session = _add_session(db, user_id, user_turns=1)
        now = utcnow()
        db.add(analyze_models.AnalysisCard(session_id=session_id, summary="요약", created_at=now))
        db.add(analyze_models.AnalysisCard(session_id=empty_session, created_at=now + timedelta(seconds=1)))
        db.commit()

    card = asyncio.run(ws_post_actions.load_latest_analysis_card_async(session_id))
    none = asyncio.run(ws_post_actions.load_latest_analysis_card_async(empty_session))

    assert card["session_id"] == str(session_id)
    assert card["summary"] == "요약"
    assert none is None


def test_reconnect_during_previous_final_turn_waits_and_replays_real_close(ws_app, monkeypatch):
    """이전 연결의 끝인사 턴이 도는 중에 다시 붙으면, 그 턴(종료·카드 생성)이 끝난 뒤 종료와 카드를 받는다."""
    import threading

    client, engine, user_id, _ = ws_app
    with Session(engine) as db:
        session_id = _add_session(db, user_id, user_turns=2)
    release_final = threading.Event()
    final_entered = threading.Event()

    def fake_stream(**_kwargs):
        final_entered.set()
        release_final.wait(5)
        yield "고마워, 오늘 이야기 여기까지 하자. [[CONFIRM_CLOSE]]"

    async def fake_generate_card(sid):
        return {"card_id": "card-1", "session_id": str(sid)}

    async def fake_load_card(sid):
        return {"card_id": "card-1", "session_id": str(sid)}

    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream)
    monkeypatch.setattr(emotion_ws.CFG, "JUDGE_ENABLED", False)
    monkeypatch.setattr(emotion_ws.CFG, "MIN_CLOSE_ORDER", 0)
    monkeypatch.setattr(emotion_ws, "is_test_runtime", lambda: False)
    monkeypatch.setattr(emotion_ws, "post_action_generate_analysis_card_async", fake_generate_card)
    monkeypatch.setattr(emotion_ws, "post_action_load_latest_analysis_card_async", fake_load_card)
    monkeypatch.setattr(
        importlib.import_module("app.backend.services.ws_post_actions"),
        "generate_need_card_async",
        lambda _sid, **_kwargs: _noop(),
    )
    url = f"/ws/emotion?session_id={session_id}"
    headers = {"authorization": "Bearer test-token"}

    with client, client.websocket_connect(url, headers=headers) as old:
        assert old.receive_json()["type"] == "open_ok"
        old.send_json({"type": "message", "text": "이제 그만할래"})
        assert final_entered.wait(5)
        with client.websocket_connect(url, headers=headers) as new:
            assert new.receive_json()["type"] == "open_ok"
            release_final.set()
            close_ok = new.receive_json()
            card = new.receive_json()

    assert close_ok["type"] == "close_ok"
    assert card["type"] == "analysis_card_ready"
    with Session(engine) as db:
        assert db.get(EmotionSession, session_id).ended_at is not None


async def _noop():
    return None
