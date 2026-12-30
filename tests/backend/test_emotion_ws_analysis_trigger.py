import importlib
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_ws.db")
os.environ.setdefault("JWT_SECRET_KEY", "test-ws-analysis-secret")
ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

emotion_ws = importlib.import_module("app.backend.routers.emotion_ws")
ws_post_actions = importlib.import_module("app.backend.services.ws_post_actions")


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class MemoryStore:
    user_id: object = field(default_factory=uuid4)
    session: object | None = None
    steps: list[object] = field(default_factory=list)
    llm_outputs: list[str] = field(default_factory=list)
    current_steps: list[int] = field(default_factory=list)
    generated_card_session_ids: list[object] = field(default_factory=list)

    def next_llm_output(self) -> str:
        if not self.llm_outputs:
            raise AssertionError("No stubbed LLM output left")
        return self.llm_outputs.pop(0)

    def next_current_step(self) -> int:
        if not self.current_steps:
            raise AssertionError("No stubbed current_step left")
        return self.current_steps.pop(0)

    def with_reserved_close_token(self, text: str) -> str:
        return f"{text.rstrip()} {emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN}".strip()


class FakeDB:
    def __init__(self, store: MemoryStore) -> None:
        self.store = store

    def get(self, model, pk):
        model_name = getattr(model, "__name__", "")
        if model_name == "User":
            return SimpleNamespace(user_id=pk, deletion_requested_at=None, tokens_valid_after=None)
        if model_name == "EmotionSession":
            session = self.store.session
            if session and session.session_id == pk:
                return session
        return None


def _conversation_from_steps(steps: list[object]) -> list[tuple[str, str]]:
    convo: list[tuple[str, str]] = []
    for step in steps:
        if step.step_type == "user" and step.user_input:
            convo.append(("user", step.user_input))
        elif step.step_type == "assistant" and step.gpt_response:
            convo.append(("assistant", step.gpt_response))
    return convo


@pytest.fixture
def ws_harness(monkeypatch):
    store = MemoryStore()
    fake_db = FakeDB(store)

    @contextmanager
    def fake_session_scope():
        yield fake_db

    async def fake_with_db(fn, *args, **kwargs):
        return fn(fake_db, *args, **kwargs)

    def fake_create_emotion_session(_db, uid_val):
        store.session = SimpleNamespace(
            session_id=uuid4(),
            user_id=uid_val,
            started_at=_utcnow(),
            ended_at=None,
            emotion_label=None,
            topic=None,
            trigger_summary=None,
            insight_summary=None,
        )
        return store.session

    def fake_prepare_message_context(_db, session_id, user_text, **kwargs):
        assert store.session is not None
        assert store.session.session_id == session_id

        steps = list(store.steps)
        last_order = steps[-1].step_order if steps else 0
        return {
            "steps": steps,
            "want_activity": False,
            "user_order": last_order + 1,
            "assistant_order": last_order + 2,
            "conversation": _conversation_from_steps(steps) + [("user", user_text)],
            "current_step": store.next_current_step(),
            "step_context": "",
            "end_session_context": "",
            "soft_timeout_hint": "",
        }

    def fake_commit_full_turn(
        _db,
        session_id,
        user_text,
        assistant_text,
        user_order,
        assistant_order,
        *,
        add_activity_marker,
    ):
        assert store.session is not None
        assert store.session.session_id == session_id
        assert add_activity_marker is False
        store.steps.append(
            SimpleNamespace(
                session_id=session_id,
                step_order=user_order,
                step_type="user",
                user_input=user_text,
                gpt_response="",
                created_at=_utcnow(),
                insight_tag=None,
            )
        )
        store.steps.append(
            SimpleNamespace(
                session_id=session_id,
                step_order=assistant_order,
                step_type="assistant",
                user_input="",
                gpt_response=assistant_text,
                created_at=_utcnow(),
                insight_tag=None,
            )
        )

    def fake_close_session_record(_db, session_id, payload):
        assert store.session is not None
        assert store.session.session_id == session_id
        store.session.ended_at = _utcnow()
        store.session.emotion_label = payload.emotion_label
        store.session.topic = payload.topic
        store.session.trigger_summary = payload.trigger_summary
        store.session.insight_summary = payload.insight_summary

    def fake_append_step_marker(_db, session_id, step_type):
        assert store.session is not None
        assert store.session.session_id == session_id
        last_order = store.steps[-1].step_order if store.steps else 0
        store.steps.append(
            SimpleNamespace(
                session_id=session_id,
                step_order=last_order + 1,
                step_type=step_type,
                user_input="",
                gpt_response="",
                created_at=_utcnow(),
                insight_tag=None,
            )
        )

    def fake_stream_noa_response(**_kwargs):
        yield store.next_llm_output()

    async def fakepost_action_generate_analysis_card_async(session_id):
        store.generated_card_session_ids.append(session_id)
        return {
            "card_id": str(uuid4()),
            "session_id": str(session_id),
            "summary": "analysis summary",
        }

    async def fake_generate_need_card_async(_session_id, **_kwargs):
        # 실제 구현은 session_scope()로 진짜 DB에 접근하는 백그라운드 스레드 작업이라,
        # 목킹하지 않으면 매 테스트마다 스키마 없는 실DB에 쿼리를 날리다 실패하고
        # (테스트 웹소켓 종료 타이밍과 겹쳐) 간헐적으로 CancelledError를 유발했다.
        return None

    def fake_pick_greeting_message(_db):
        return 0, "테스트 인사말"

    def fake_commit_opening_message(_db, session_id, assistant_text):
        assert store.session is not None
        assert store.session.session_id == session_id
        store.steps.append(
            SimpleNamespace(
                session_id=session_id,
                step_order=1,
                step_type="assistant",
                user_input="",
                gpt_response=assistant_text,
                created_at=_utcnow(),
                insight_tag=None,
            )
        )

    monkeypatch.setattr(emotion_ws, "session_scope", fake_session_scope)
    monkeypatch.setattr(ws_post_actions, "generate_need_card_async", fake_generate_need_card_async)
    monkeypatch.setattr(emotion_ws, "session_with_db", fake_with_db)
    monkeypatch.setattr(emotion_ws, "session_create_emotion_session", fake_create_emotion_session)
    monkeypatch.setattr(emotion_ws, "session_prepare_message_context", fake_prepare_message_context)
    monkeypatch.setattr(emotion_ws, "session_commit_full_turn", fake_commit_full_turn)
    monkeypatch.setattr(emotion_ws, "session_close_session_record", fake_close_session_record)
    monkeypatch.setattr(emotion_ws, "session_append_step_marker", fake_append_step_marker)
    monkeypatch.setattr(emotion_ws, "post_action_generate_analysis_card_async", fakepost_action_generate_analysis_card_async)
    monkeypatch.setattr(emotion_ws, "resolve_emotion_user_id", lambda _db, _user: store.user_id)
    monkeypatch.setattr(emotion_ws, "get_system_prompt", lambda: "system")
    monkeypatch.setattr(emotion_ws, "get_task_prompt", lambda: "task")
    monkeypatch.setattr(emotion_ws, "is_activity_turn", lambda **_kwargs: False)
    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream_noa_response)
    monkeypatch.setattr(emotion_ws.CFG, "MIN_CLOSE_ORDER", 0)
    monkeypatch.setattr(emotion_ws, "greeting_pick_greeting_message", fake_pick_greeting_message)
    monkeypatch.setattr(emotion_ws, "session_commit_opening_message", fake_commit_opening_message)
    monkeypatch.setattr(emotion_ws.CFG, "GREETING_DELAY_MIN_SEC", 0.0)
    monkeypatch.setattr(emotion_ws.CFG, "GREETING_DELAY_MAX_SEC", 0.0)

    app = FastAPI()
    app.include_router(emotion_ws.router)
    client = TestClient(app)
    return store, client


@contextmanager
def _open_ws(client: TestClient):
    with client.websocket_connect("/ws/emotion") as ws:
        open_event = ws.receive_json()
        assert open_event["type"] == "open_ok"
        greeting_events = [ws.receive_json() for _ in range(3)]
        assert [e["type"] for e in greeting_events] == ["message_start", "message", "message_end"]
        assert greeting_events[1]["message"] == "테스트 인사말"
        yield ws


def _send_message_and_collect(ws, text: str, expected_types: list[str]) -> list[dict]:
    ws.send_json({"type": "message", "text": text})
    events = []
    while len(events) < len(expected_types):
        event = ws.receive_json()
        if event["type"] == "step":
            continue
        events.append(event)
    assert [event["type"] for event in events] == expected_types
    return events


def test_confirm_close_triggers_analysis_card_ready_after_message_turn(ws_harness):
    store, client = ws_harness
    store.current_steps = [11]
    store.llm_outputs = ["ignored"]

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "Please wrap this up.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert events[3]["message"] == "ignored"
        ws.send_json({"type": "confirm_close"})
        close_event = ws.receive_json()
        card_event = ws.receive_json()

    assert close_event["type"] == "close_ok"
    assert card_event["type"] == "analysis_card_ready"
    assert store.session is not None
    assert store.session.ended_at is not None
    assert store.generated_card_session_ids == [store.session.session_id]
    assert card_event["session_id"] == str(store.session.session_id)
    assert card_event["card"]["session_id"] == str(store.session.session_id)


def test_reserved_close_token_auto_triggers_close_and_analysis_card_ready(ws_harness):
    store, client = ws_harness
    store.current_steps = [11]
    store.llm_outputs = [store.with_reserved_close_token("이제 여기서 마무리해도 괜찮겠어.")]

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "오늘은 여기까지 하고 싶어.",
            [
                "message_start",
                "message_delta",
                "message_end",
                "message",
                "close_ok",
                "analysis_card_ready",
            ],
        )

    assert events[1]["delta"] == "이제 여기서 마무리해도 괜찮겠어."
    assert events[3]["message"] == "이제 여기서 마무리해도 괜찮겠어."
    assert events[4]["type"] == "close_ok"
    assert events[5]["type"] == "analysis_card_ready"
    assert store.session is not None
    assert store.session.ended_at is not None
    assert store.generated_card_session_ids == [store.session.session_id]
    assert events[5]["session_id"] == str(store.session.session_id)


def test_analysis_card_generation_sees_transcript_committed_before_ready_event(
    ws_harness,
    monkeypatch,
):
    store, client = ws_harness
    store.current_steps = [11]
    store.llm_outputs = ["ignored"]

    async def fakepost_action_generate_analysis_card_async(session_id):
        store.generated_card_session_ids.append(session_id)
        assert [(step.step_type, step.user_input, step.gpt_response) for step in store.steps] == [
            ("assistant", "", "테스트 인사말"),
            ("user", "Please wrap this up.", ""),
            ("assistant", "", "ignored"),
        ]
        return {
            "card_id": str(uuid4()),
            "session_id": str(session_id),
            "summary": "analysis summary",
        }

    monkeypatch.setattr(
        emotion_ws,
        "post_action_generate_analysis_card_async",
        fakepost_action_generate_analysis_card_async,
    )

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "Please wrap this up.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert events[3]["message"] == "ignored"
        ws.send_json({"type": "confirm_close"})
        close_event = ws.receive_json()
        card_event = ws.receive_json()

    assert close_event["type"] == "close_ok"
    assert card_event["type"] == "analysis_card_ready"
    assert store.session is not None
    assert store.generated_card_session_ids == [store.session.session_id]


def _collect_until_close_ok(ws) -> list[dict]:
    events: list[dict] = []
    while True:
        event = ws.receive_json()
        if event["type"] == "step":
            continue
        events.append(event)
        if event["type"] == "close_ok":
            return events


def test_reserved_token_split_across_chunks_never_leaks_in_delta(ws_harness, monkeypatch):
    store, client = ws_harness
    store.current_steps = [12]

    chunks = [
        "오늘은 여기까지 ",
        "해도 괜찮겠어. ",
        "[[CONF",
        "IRM_CLO",
        "SE]]",
    ]

    def chunked_stream(**_kwargs):
        for chunk in chunks:
            yield chunk

    monkeypatch.setattr(emotion_ws, "stream_noa_response", chunked_stream)

    with _open_ws(client) as ws:
        ws.send_json({"type": "message", "text": "이제 정리됐어."})
        events = _collect_until_close_ok(ws)
        card_event = ws.receive_json()

    deltas = [event["delta"] for event in events if event["type"] == "message_delta"]
    messages = [event["message"] for event in events if event["type"] == "message"]

    full_visible = "".join(deltas) + "".join(messages)
    assert emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN not in full_visible
    for piece in ("[[CONFIRM", "CONFIRM_CLOSE", "CLOSE]]", "[[CONF"):
        assert piece not in full_visible
    assert "오늘은 여기까지 해도 괜찮겠어." in "".join(deltas)
    assert messages[0] == "오늘은 여기까지 해도 괜찮겠어."

    assert events[-1]["type"] == "close_ok"
    assert card_event["type"] == "analysis_card_ready"
    assert store.session is not None
    assert store.session.ended_at is not None
    assert store.generated_card_session_ids == [store.session.session_id]


def test_reserved_token_in_single_chunk_never_leaks_first_bracket(ws_harness, monkeypatch):
    store, client = ws_harness
    store.current_steps = [12]

    full_response = f"마무리 멘트. {emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN}"

    def single_chunk_stream(**_kwargs):
        yield full_response

    monkeypatch.setattr(emotion_ws, "stream_noa_response", single_chunk_stream)

    with _open_ws(client) as ws:
        ws.send_json({"type": "message", "text": "이제 정리됐어."})
        events = _collect_until_close_ok(ws)
        card_event = ws.receive_json()

    deltas = [event["delta"] for event in events if event["type"] == "message_delta"]
    messages = [event["message"] for event in events if event["type"] == "message"]
    full_visible = "".join(deltas) + "".join(messages)

    assert emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN not in full_visible
    assert "[[" not in full_visible
    assert "CLOSE]]" not in full_visible
    assert messages[0] == "마무리 멘트."
    assert card_event["type"] == "analysis_card_ready"


def test_reserved_token_split_one_char_per_chunk_never_leaks(ws_harness, monkeypatch):
    store, client = ws_harness
    store.current_steps = [12]

    prefix = "오늘은 여기까지 "
    pieces = [prefix] + list(emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN)

    def char_stream(**_kwargs):
        for piece in pieces:
            yield piece

    monkeypatch.setattr(emotion_ws, "stream_noa_response", char_stream)

    with _open_ws(client) as ws:
        ws.send_json({"type": "message", "text": "이제 정리됐어."})
        events = _collect_until_close_ok(ws)
        ws.receive_json()  # analysis_card_ready

    deltas = [event["delta"] for event in events if event["type"] == "message_delta"]
    messages = [event["message"] for event in events if event["type"] == "message"]
    full_visible = "".join(deltas) + "".join(messages)

    assert emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN not in full_visible
    for piece in ("[[", "CONFIRM_CLOSE", "CLOSE]]"):
        assert piece not in full_visible
    assert messages[0] == prefix.rstrip()


def test_confirm_close_reports_analysis_card_failure_without_rolling_back_close(
    ws_harness,
    monkeypatch,
):
    store, client = ws_harness
    store.current_steps = [11]
    store.llm_outputs = ["ignored"]

    async def fake_generate_analysis_card_failure(session_id):
        store.generated_card_session_ids.append(session_id)
        raise RuntimeError("card generation failed")

    monkeypatch.setattr(
        emotion_ws,
        "post_action_generate_analysis_card_async",
        fake_generate_analysis_card_failure,
    )

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "We can stop here.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert events[3]["message"] == "ignored"
        ws.send_json({"type": "confirm_close"})
        close_event = ws.receive_json()
        failure_event = ws.receive_json()

    assert close_event["type"] == "close_ok"
    assert failure_event == {
        "type": "analysis_card_failed",
        "session_id": str(store.session.session_id),
        "message": "analysis_card_generation_failed",
    }
    assert store.session is not None
    assert store.session.ended_at is not None
    assert store.generated_card_session_ids == [store.session.session_id]
