import asyncio
import importlib
import logging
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
os.environ.setdefault("JWT_SECRET_KEY", "test-ws-close-secret")
ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

emotion_ws = importlib.import_module("app.backend.routers.emotion_ws")


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class MemoryStore:
    user_id: object = field(default_factory=uuid4)
    session: object | None = None
    steps: list[object] = field(default_factory=list)
    llm_outputs: list[str] = field(default_factory=list)
    current_steps: list[int] = field(default_factory=list)
    flow_state: dict | None = None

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
    # 셸·.env의 APP_ENV와 상관없이 운영처럼(flow_debug 없음) 돈다. 필요한 테스트만 True로 덮어쓴다.
    monkeypatch.setattr(emotion_ws, "is_test_runtime", lambda: False)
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
        return {
            "card_id": str(uuid4()),
            "session_id": str(session_id),
            "summary": "analysis summary",
        }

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
    monkeypatch.setattr(emotion_ws, "session_with_db", fake_with_db)
    monkeypatch.setattr(emotion_ws, "session_create_emotion_session", fake_create_emotion_session)
    monkeypatch.setattr(emotion_ws, "session_prepare_message_context", fake_prepare_message_context)
    monkeypatch.setattr(emotion_ws, "session_commit_full_turn", fake_commit_full_turn)
    monkeypatch.setattr(emotion_ws, "session_close_session_record", fake_close_session_record)
    monkeypatch.setattr(emotion_ws, "session_append_step_marker", fake_append_step_marker)
    monkeypatch.setattr(emotion_ws, "post_action_generate_analysis_card_async", fakepost_action_generate_analysis_card_async)

    # 종료 후처리의 욕구 카드 생성은 emotion_ws를 거치지 않고 ws_post_actions가 직접 부른다. 바꾸지 않으면
    # 실제 DB를 조회해(테이블 없음) 오류가 나고, 느린 환경에서는 연결을 닫을 때 서버 작업이 취소돼 테스트가 깨진다.
    from app.backend.services import ws_post_actions

    async def fake_generate_need_card_async(_session_id, **_kwargs):
        return None

    monkeypatch.setattr(ws_post_actions, "generate_need_card_async", fake_generate_need_card_async)
    monkeypatch.setattr(emotion_ws, "resolve_emotion_user_id", lambda _db, _user: store.user_id)
    monkeypatch.setattr(emotion_ws, "get_system_prompt", lambda: "system")
    monkeypatch.setattr(emotion_ws, "get_task_prompt", lambda: "task")
    monkeypatch.setattr(emotion_ws, "is_activity_turn", lambda **_kwargs: False)
    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream_noa_response)
    # 고쳐 쓰기는 기본으로 초안을 그대로 돌려준다(실제 LLM을 부르지 않게). 검증하는 테스트가 덮어쓴다.
    monkeypatch.setattr(emotion_ws, "rewrite_noa_reply", lambda *, draft, **_kw: draft)
    monkeypatch.setattr(emotion_ws, "greeting_pick_greeting_message", fake_pick_greeting_message)
    monkeypatch.setattr(emotion_ws, "session_commit_opening_message", fake_commit_opening_message)
    monkeypatch.setattr(emotion_ws, "session_load_flow_state", lambda _db, _sid: store.flow_state)

    def fake_save_flow_state(_db, _sid, state):
        store.flow_state = dict(state)

    monkeypatch.setattr(emotion_ws, "session_save_flow_state", fake_save_flow_state)
    store.risk_marks = 0

    def fake_mark_risk(_db, _sid):
        store.risk_marks += 1

    monkeypatch.setattr(emotion_ws, "session_mark_risk", fake_mark_risk)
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


def _receive_non_step_event(ws) -> dict:
    while True:
        event = ws.receive_json()
        if event["type"] == "step":
            continue
        return event


def test_step_11_message_does_not_auto_close_session(ws_harness):
    store, client = ws_harness
    store.current_steps = [11]
    store.llm_outputs = ["LLM freeform close response"]

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "I think this is enough for now.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        ws.send_json({"type": "close"})
        close_event = _receive_non_step_event(ws)

    assert events[1]["delta"] == "LLM freeform close response"
    assert events[3]["message"] == "LLM freeform close response"
    assert close_event["type"] == "close_ok"
    assert store.session is not None
    assert store.session.ended_at is not None


def test_close_still_returns_close_ok_without_soft_trigger(ws_harness, monkeypatch):
    store, client = ws_harness
    store.current_steps = [3]
    store.llm_outputs = ["continue"]
    analysis_card_calls = []

    async def fakepost_action_generate_analysis_card_async(session_id):
        analysis_card_calls.append(session_id)
        return {
            "session_id": str(session_id),
            "summary": "should not be generated",
        }

    monkeypatch.setattr(emotion_ws, "post_action_generate_analysis_card_async", fakepost_action_generate_analysis_card_async)

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "Let's keep talking.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert events[3]["message"] == "continue"
        ws.send_json({"type": "close"})
        close_event = _receive_non_step_event(ws)

    assert close_event["type"] == "close_ok"
    assert store.session is not None
    assert store.session.ended_at is not None
    assert analysis_card_calls == []


def test_manual_close_keeps_transcript_turns_committed(ws_harness):
    store, client = ws_harness
    store.current_steps = [3]
    store.llm_outputs = ["Thanks for sharing that."]

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "I have been under pressure all week.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert events[3]["message"] == "Thanks for sharing that."

        ws.send_json({"type": "close"})
        close_event = _receive_non_step_event(ws)

    assert close_event["type"] == "close_ok"
    assert [(step.step_type, step.user_input, step.gpt_response) for step in store.steps] == [
        ("assistant", "", "테스트 인사말"),
        ("user", "I have been under pressure all week.", ""),
        ("assistant", "", "Thanks for sharing that."),
    ]
    assert store.session is not None
    assert store.session.ended_at is not None


def test_reserved_close_token_is_hidden_from_client_visible_message(ws_harness):
    store, client = ws_harness
    store.current_steps = [11]
    store.llm_outputs = [
        store.with_reserved_close_token("오늘은 여기까지 해도 괜찮겠어.")
    ]

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "이제 조금 정리된 것 같아.",
            ["message_start", "message_delta", "message_end", "message"],
        )

    assert events[1]["delta"] == "오늘은 여기까지 해도 괜찮겠어."
    assert events[3]["message"] == "오늘은 여기까지 해도 괜찮겠어."
    assert emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN not in events[1]["delta"]
    assert emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN not in events[3]["message"]
    assert [(step.step_type, step.gpt_response) for step in store.steps] == [
        ("assistant", "테스트 인사말"),
        ("user", ""),
        ("assistant", "오늘은 여기까지 해도 괜찮겠어."),
    ]


def test_message_without_reserved_close_token_does_not_auto_close_session(ws_harness):
    store, client = ws_harness
    store.current_steps = [12]
    store.llm_outputs = ["오늘은 여기까지. 얘기해줘서 고마워 즐거웠어. 조심히 들어가."]

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws,
            "아직은 더 말하고 싶어.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert events[3]["message"] == "오늘은 여기까지. 얘기해줘서 고마워 즐거웠어. 조심히 들어가."
        assert store.session is not None
        assert store.session.ended_at is None
        ws.send_json({"type": "close"})
        close_event = _receive_non_step_event(ws)

    assert close_event["type"] == "close_ok"


def test_cancel_close_ack_keeps_session_open_for_followup_messages(ws_harness):
    store, client = ws_harness
    store.current_steps = [11, 11]
    store.llm_outputs = [
        "keep going a bit more",
        "still open",
    ]

    with _open_ws(client) as ws:
        ws.send_json({"type": "cancel_close"})
        cancel_event = ws.receive_json()
        assert cancel_event["type"] == "cancel_close_ok"

        continue_turn_1 = _send_message_and_collect(
            ws,
            "Not yet.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert continue_turn_1[3]["message"] == "keep going a bit more"

        continue_turn_2 = _send_message_and_collect(
            ws,
            "One more thing.",
            ["message_start", "message_delta", "message_end", "message"],
        )
        assert continue_turn_2[3]["message"] == "still open"
        ws.send_json({"type": "close"})
        close_event = _receive_non_step_event(ws)
        assert close_event["type"] == "close_ok"

    assert any(
        step.step_type == emotion_ws.CANCEL_CLOSE_STEP_TYPE
        for step in store.steps
    )


# ---- 판단기(진행 메모) 연동 ----

def _enable_judge(monkeypatch, result):
    from app.backend.services.judge_service import JudgeResult  # noqa: F401

    monkeypatch.setattr(emotion_ws.CFG, "JUDGE_ENABLED", True)
    monkeypatch.setattr(emotion_ws, "get_judge_prompt", lambda: "judge-prompt")
    monkeypatch.setattr(emotion_ws, "run_judge", lambda *_a, **_k: result)


def _capture_stream(monkeypatch, output="응답"):
    seen = {}

    def fake_stream(**kwargs):
        seen["conversation"] = kwargs["conversation"]
        yield output

    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream)
    return seen


def test_judge_memo_is_attached_to_last_user_message_only_for_llm(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(read="반어", thread="언제부터인지"))
    seen = _capture_stream(monkeypatch)

    with _open_ws(client) as ws:
        _send_message_and_collect(
            ws, "아 진짜 좋네", ["message_start", "message_delta", "message_end", "message"]
        )

    last_role, last_text = seen["conversation"][-1]
    assert last_role == "user"
    # 첫 말에는 서버 규칙(첫 말 메모)이 붙고, 판단기가 읽은 뜻이 맨 앞에 온다.
    assert last_text.startswith("아 진짜 좋네\n\n[진행 메모: 읽기: 반어 / 이번에 할 것: 방금 말한 기분")
    assert last_text.endswith("이모지 하나]")
    # 메모는 DB에 저장되지 않는다.
    assert [s.user_input for s in store.steps if s.step_type == "user"] == ["아 진짜 좋네"]


def test_judge_failure_still_applies_server_rules(ws_harness, monkeypatch):
    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, None)
    seen = _capture_stream(monkeypatch)

    with _open_ws(ws_harness[1]) as ws:
        _send_message_and_collect(
            ws, "안녕", ["message_start", "message_delta", "message_end", "message"]
        )

    # 판단기가 실패해도 첫 말 메모 같은 서버 규칙은 돈다. 인사말이면 인사에 맞는 메모.
    assert seen["conversation"][-1][1].startswith("안녕\n\n[진행 메모: 이번에 할 것: 인사에 반갑게")


def test_judge_exception_does_not_break_chat(ws_harness, monkeypatch):
    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, None)

    def boom(*_a, **_k):
        raise RuntimeError("judge down")

    monkeypatch.setattr(emotion_ws, "run_judge", boom)
    seen = _capture_stream(monkeypatch)

    with _open_ws(ws_harness[1]) as ws:
        events = _send_message_and_collect(
            ws, "안녕", ["message_start", "message_delta", "message_end", "message"]
        )

    assert events[3]["message"] == "응답"
    assert seen["conversation"][-1][0] == "user"


def test_close_token_at_early_turn_is_suppressed_without_judge_approval(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(thread="x"))
    _capture_stream(monkeypatch, store.with_reserved_close_token("끝"))

    with _open_ws(client) as ws:
        _send_message_and_collect(
            ws, "안녕", ["message_start", "message_delta", "message_end", "message"]
        )

    assert store.session.ended_at is None


def test_close_token_at_early_turn_closes_when_judge_confirmed_end(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(end_ok="예"))
    seen = _capture_stream(monkeypatch, store.with_reserved_close_token("오늘은 여기까지"))

    with _open_ws(client) as ws:
        _send_message_and_collect(
            ws, "응 그래 고마워", ["message_start", "message_delta", "message_end", "message"]
        )
        _receive_non_step_event(ws)  # close 관련 후속 이벤트

    assert seen["conversation"][-1][1].endswith("[진행 메모: 대화 종료]")
    assert store.session.ended_at is not None


# ---- 데모 1.2 흐름(상태 저장/복원, 끝인사 종료) ----

def test_flow_state_is_saved_and_reloaded_between_turns(ws_harness, monkeypatch):
    from app.backend.services.flow_phrases import OFFER
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3, 3]
    store.flow_state = {"flow": "자유"}
    # 이미 사용자 말 3개가 오간 대화 → 이번이 4번째 말
    for i in range(3):
        store.steps.append(SimpleNamespace(step_order=2 * i + 2, step_type="user", user_input=f"u{i}", gpt_response=""))
        store.steps.append(SimpleNamespace(step_order=2 * i + 3, step_type="assistant", user_input="", gpt_response=f"a{i}"))
    results = iter([
        JudgeResult(offer=True),
        JudgeResult(accept="예", covered=("상황",), ask_item="감정", ask="그때 어땠어"),
    ])
    _enable_judge(monkeypatch, None)
    monkeypatch.setattr(emotion_ws, "run_judge", lambda *_a, **_k: next(results))
    seen_memos = []

    def fake_stream(**kwargs):
        seen_memos.append(kwargs["conversation"][-1][1])
        yield "응답"

    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream)

    expected = ["message_start", "message_delta", "message_end", "message"]
    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "계속 속상해", expected)
        assert store.flow_state["flow"] == "제안함"
        _send_message_and_collect(ws, "응 해볼래", expected)

    assert f"이번에 할 것: {OFFER}" in seen_memos[0]
    assert "물어볼 것: 그때 어땠어" in seen_memos[1]
    assert store.flow_state["flow"] == "단계"
    assert store.flow_state["asked"] == ["감정"]
    assert store.flow_state["covered"] == ["상황"]


def test_goodbye_stage_closes_session_even_without_token(ws_harness, monkeypatch):
    from app.backend.services.flow_phrases import WRAP_ORDER
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    store.flow_state = {"flow": "단계", "deep_at": 1, "wrap": list(WRAP_ORDER), "wrap_idx": 4}
    _enable_judge(monkeypatch, JudgeResult(end_ok="예"))
    seen = _capture_stream(monkeypatch, "오늘 얘기해 줘서 고마워")

    with _open_ws(client) as ws:
        _send_message_and_collect(
            ws, "응 고마워", ["message_start", "message_delta", "message_end", "message"]
        )
        _receive_non_step_event(ws)

    assert seen["conversation"][-1][1].endswith("/ 대화 종료]")
    assert store.session.ended_at is not None
    assert store.flow_state["flow"] == "종료"


def test_unrequested_emoji_is_removed_from_reply(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    # 이미 사용자 말 2개가 오간 대화 → 이번이 3번째 말 → 메모가 "이모지 없음"을 지시한다
    for i in range(2):
        store.steps.append(SimpleNamespace(step_order=2 * i + 2, step_type="user", user_input=f"u{i}", gpt_response=""))
        store.steps.append(SimpleNamespace(step_order=2 * i + 3, step_type="assistant", user_input="", gpt_response=f"a{i}"))
    _enable_judge(monkeypatch, JudgeResult(thread="t"))
    _capture_stream(monkeypatch, "그랬구나 🌊 언제부터야?")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(
            ws, "요즘 좀 그래", ["message_start", "message_delta", "message_end", "message"]
        )

    assert events[3]["message"] == "그랬구나 언제부터야?"


@pytest.mark.parametrize("history_len, expected", [(0, False), (4, True)])
def test_judge_context_added_only_when_noa_history_is_truncated(
    ws_harness, monkeypatch, history_len, expected
):
    from app.backend.services.judge_service import CONTEXT_LABEL, JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(context="앞 사실", thread="t"))
    seen = _capture_stream(monkeypatch)
    original = emotion_ws.session_prepare_message_context

    def with_longer_judge_history(*args, **kwargs):
        prep = original(*args, **kwargs)
        prep["judge_conversation"] = [("user", "예전 말")] * history_len + prep["conversation"]
        return prep

    monkeypatch.setattr(emotion_ws, "session_prepare_message_context", with_longer_judge_history)

    with _open_ws(client) as ws:
        _send_message_and_collect(
            ws, "안녕", ["message_start", "message_delta", "message_end", "message"]
        )

    assert (CONTEXT_LABEL in seen["conversation"][-1][1]) is expected


# ---- 판단기 지연/로그/상태 롤백 ----

def test_message_start_is_sent_before_the_judge_runs(ws_harness, monkeypatch):
    import threading

    from app.backend.services.judge_service import JudgeResult

    ws_harness[0].current_steps = [3]
    release = threading.Event()
    outcome = {}

    def blocking_judge(*_a, **_k):
        # message_start가 먼저 나가야만 테스트가 release를 켠다. 순서가 틀리면 5초 뒤 False.
        outcome["released"] = release.wait(timeout=5)
        return JudgeResult()

    _enable_judge(monkeypatch, None)
    monkeypatch.setattr(emotion_ws, "run_judge", blocking_judge)
    _capture_stream(monkeypatch)

    with _open_ws(ws_harness[1]) as ws:
        ws.send_json({"type": "message", "text": "안녕"})
        assert _receive_non_step_event(ws)["type"] == "message_start"
        release.set()
        while _receive_non_step_event(ws)["type"] != "message":
            pass

    assert outcome["released"] is True


def test_dropped_turn_does_not_advance_saved_flow_state(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3, 3]
    store.flow_state = {"flow": "자유"}
    _enable_judge(monkeypatch, JudgeResult(covered=("상황",)))
    calls = {"n": 0}

    def flaky_stream(**_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("llm down")
        yield "응답"

    monkeypatch.setattr(emotion_ws, "stream_noa_response", flaky_stream)

    with _open_ws(client) as ws:
        ws.send_json({"type": "message", "text": "속상한 일이 있었어"})
        while True:
            event = _receive_non_step_event(ws)
            if event["type"] == "error":
                assert event.get("turn_dropped") is True
                break
        # 버려진 턴의 판단 결과는 저장되지 않는다.
        assert store.flow_state == {"flow": "자유"}
        _send_message_and_collect(
            ws, "속상한 일이 있었어", ["message_start", "message_delta", "message_end", "message"]
        )

    assert store.flow_state["covered"] == ["상황"]
    assert store.risk_marks == 0


def test_risk_is_marked_even_when_the_turn_is_dropped(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(risk=True))

    def broken_stream(**_kwargs):
        raise RuntimeError("llm down")
        yield

    monkeypatch.setattr(emotion_ws, "stream_noa_response", broken_stream)

    with _open_ws(client) as ws:
        ws.send_json({"type": "message", "text": "잠들고 안 깼으면"})
        while _receive_non_step_event(ws)["type"] != "error":
            pass

    assert store.risk_marks == 1


def test_every_turn_logs_judge_result_memo_and_timing(ws_harness, monkeypatch, caplog):
    import logging

    from app.backend.services.judge_service import JudgeResult

    monkeypatch.setattr(emotion_ws.CFG, "FLOW_MEMO_LOG", True)
    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(read="반어", thread="언제부터인지"))
    _capture_stream(monkeypatch)

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(ws_harness[1]) as ws:
            _send_message_and_collect(
                ws, "아 진짜 좋네", ["message_start", "message_delta", "message_end", "message"]
            )

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("WS flow |"))
    assert "judge=ok" in line and "ms=" in line and "stage=첫 말" in line
    assert '"read": "반어"' in line and "memo=[진행 메모:" in line


def test_judge_failure_is_visible_in_the_turn_log(ws_harness, monkeypatch, caplog):
    import logging

    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, None)
    _capture_stream(monkeypatch)

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(ws_harness[1]) as ws:
            _send_message_and_collect(
                ws, "안녕", ["message_start", "message_delta", "message_end", "message"]
            )

    assert any("judge=FAILED" in r.getMessage() for r in caplog.records)


def test_turn_log_hides_content_when_detail_is_off(ws_harness, monkeypatch, caplog):
    import logging

    from app.backend.services.judge_service import JudgeResult

    ws_harness[0].current_steps = [3]
    monkeypatch.setattr(emotion_ws.CFG, "FLOW_MEMO_LOG", False)
    _enable_judge(monkeypatch, JudgeResult(read="비밀 읽기"))
    _capture_stream(monkeypatch)

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(ws_harness[1]) as ws:
            _send_message_and_collect(
                ws, "안녕", ["message_start", "message_delta", "message_end", "message"]
            )

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("WS flow |"))
    assert "judge=ok" in line and "비밀 읽기" not in line


# ---- 노아 답 다듬기(고쳐 쓰기) / 액티비티 억제 ----

_TURN = ["message_start", "message_delta", "message_end", "message"]
_CHOICE_DRAFT = "반가워, 잠잠한 편이야, 아니면 바깥이 시끄러웠어?"


def _stub_rewrite(monkeypatch, result):
    calls = []

    def fake_rewrite(*, instruction, draft, **_kwargs):
        calls.append({"instruction": instruction, "draft": draft})
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(emotion_ws, "rewrite_noa_reply", fake_rewrite)
    return calls


def test_choice_question_is_rewritten_and_sent_as_one_delta(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult
    from app.backend.services.reply_polish import REWRITE_CHOICE

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, _CHOICE_DRAFT)
    calls = _stub_rewrite(monkeypatch, "반가워 🌿 오늘은 어땠어?ㅠㅠ 😀")  # 고친 답도 정리한다

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "반가워", _TURN)

    assert len(calls) == 1 and REWRITE_CHOICE in calls[0]["instruction"]
    assert calls[0]["draft"] == "반가워 잠잠한 편이야 아니면 바깥이 시끄러웠어?"  # 정리한 초안을 고쳐 쓴다
    assert events[1]["delta"] == events[3]["message"] == "반가워 🌿 오늘은 어땠어?"
    assert store.steps[-1].gpt_response == "반가워 🌿 오늘은 어땠어?"


def test_rewrite_failure_sends_the_tidied_draft(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, _CHOICE_DRAFT)
    calls = _stub_rewrite(monkeypatch, RuntimeError("llm down"))

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "반가워", _TURN)

    assert len(calls) == 1
    assert events[3]["message"] == "반가워 잠잠한 편이야 아니면 바깥이 시끄러웠어?"


def test_no_rewrite_call_when_reply_needs_no_fix(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, "반가워. 오늘은 어땠어?")
    calls = _stub_rewrite(monkeypatch, "쓰이면 안 됨")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "반가워", _TURN)

    assert calls == [] and events[3]["message"] == "반가워. 오늘은 어땠어?"


def test_keyword_activity_is_not_injected_while_flow_is_on(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult())
    original = emotion_ws.session_prepare_message_context

    def wants_activity(*args, **kwargs):
        return {**original(*args, **kwargs), "want_activity": True}

    monkeypatch.setattr(emotion_ws, "session_prepare_message_context", wants_activity)
    seen = {}

    def fake_stream(**kwargs):
        seen["task_prompt"] = kwargs["task_prompt"]
        yield "그랬구나. 무슨 일 있었어?"

    monkeypatch.setattr(emotion_ws, "stream_noa_response", fake_stream)

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "무기력해", _TURN)

    assert seen["task_prompt"] is None  # 하네스의 커밋 가짜가 add_activity_marker=False도 확인한다


def test_safety_turn_skips_the_choice_rewrite(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult(risk=True))
    seen = _capture_stream(monkeypatch, "걱정돼. 아니면 지금 109에 전화해 볼래?")
    calls = _stub_rewrite(monkeypatch, "쓰이면 안 됨")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "사라지고 싶어", _TURN)

    assert "109" in seen["conversation"][-1][1]  # 안전 메모가 노아에게 갔다
    assert calls == [] and events[3]["message"] == "걱정돼. 아니면 지금 109에 전화해 볼래?"


def test_safety_check_turn_skips_the_choice_and_emotion_rewrite(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    store.flow_state = {"flow": "자유", "risk_at": 0}
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, "걱정돼. 지금 혼자야 아니면 누가 곁에 있어?")
    calls = _stub_rewrite(monkeypatch, "쓰이면 안 됨")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "계획은 없어", _TURN)

    assert calls == [] and events[3]["message"] == "걱정돼. 지금 혼자야 아니면 누가 곁에 있어?"


@pytest.mark.parametrize(
    ("risk_at", "judge"),
    [(-9, {"risk": True}), (0, {}), (0, {"wrap": True})],  # 안전 턴, 바로 다음 턴, 그 턴의 마무리 질문
)
def test_close_token_after_risk_never_closes_the_session(ws_harness, monkeypatch, risk_at, judge):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    store.flow_state = {"flow": "자유", "risk_at": risk_at}
    monkeypatch.setattr(emotion_ws.CFG, "MIN_CLOSE_ORDER", 0)  # 이른 턴 억제에 기대지 않는지 본다
    _enable_judge(monkeypatch, JudgeResult(**judge))
    _capture_stream(monkeypatch, "걱정돼. 109에 전화해 줘. [[CONFIRM_CLOSE]]")

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "사라지고 싶어", _TURN)
        ws.send_json({"type": "ping"})
        assert _receive_non_step_event(ws)["type"] == "pong"


def test_rewrite_that_drops_the_hotline_is_not_used(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult(risk=True, urgent=True, harmed=True))
    _capture_stream(monkeypatch, "지금 119에 전화해 줘. Wait typo.")
    calls = _stub_rewrite(monkeypatch, "지금 전화해 줘.")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "약 먹었어", _TURN)

    assert len(calls) == 1 and "119" in events[3]["message"]


@pytest.mark.parametrize(("risk", "calls_made"), [(True, 1), (False, 0)])
def test_backwards_comfort_is_rewritten_only_when_the_user_is_at_risk(ws_harness, monkeypatch, risk, calls_made):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult(risk=risk))
    _capture_stream(monkeypatch, "오늘은 엄마 곁에 있어 줘.")
    calls = _stub_rewrite(monkeypatch, "엄마한테 옆에 있어 달라고 해 줘.")

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "응", _TURN)

    assert len(calls) == calls_made


def test_harm_learned_a_turn_late_marks_the_session_as_risk(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(harmed=True))
    _capture_stream(monkeypatch, "지금 119에 전화해 줘.")
    marked = []
    monkeypatch.setattr(emotion_ws, "session_mark_risk", lambda _db, session_id: marked.append(session_id))

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "어지러워", _TURN)

    assert len(marked) == 1


@pytest.mark.parametrize(
    "judge, living_asked, marks",
    [
        ({"strained": True, "hopeless": True}, 1, 1),  # 살고 싶지 않은지 물은 다음 말
        (None, 1, 1),  # 판단기 실패
        ({"risk": True}, 1, 1),
        ({"strained": True, "hopeless": True}, -9, 0),  # 이제 살고 싶지 않은지 묻는 턴
        ({}, 1, 0),
    ],
)
def test_turn_the_flow_treats_as_risk_marks_the_session(ws_harness, monkeypatch, judge, living_asked, marks):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    store.flow_state = {"flow": "자유", "living_asked": living_asked}
    _enable_judge(monkeypatch, None if judge is None else JudgeResult(**judge))
    _capture_stream(monkeypatch, "걱정돼. 109에 전화해 줘.")
    seen_counts, marked = [], []
    real = emotion_ws.build_flow_memo
    monkeypatch.setattr(
        emotion_ws, "build_flow_memo", lambda st, r, _uc, **kw: seen_counts.append(_uc) or real(st, r, 2, **kw)
    )
    monkeypatch.setattr(emotion_ws, "session_mark_risk", lambda _db, session_id: marked.append(session_id))

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "그냥 다 의미 없어", _TURN)

    assert len(seen_counts) == 1 and len(marked) == marks


@pytest.mark.parametrize("said, marks", [("버티는 게 무슨 의미가 있나 싶어", 0), ("그냥 없어지고 싶어", 1)])
def test_unclear_remark_about_enduring_does_not_mark_the_session(ws_harness, monkeypatch, said, marks):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult(risk=True))
    _capture_stream(monkeypatch, "요즘 무슨 일 있었어?")
    marked = []
    monkeypatch.setattr(emotion_ws, "session_mark_risk", lambda _db, session_id: marked.append(session_id))

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, said, _TURN)

    assert len(marked) == marks


def test_goodbye_with_the_hotline_is_not_rewritten(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [9]
    store.flow_state = {"flow": "자유", "wrap": ["마무리", "끝인사"], "wrap_idx": 1, "risk_at": 2}
    _enable_judge(monkeypatch, JudgeResult(end_ok="예"))
    _capture_stream(monkeypatch, "불안하면 109에 전화해 줘. 또 얘기하자.")
    calls = _stub_rewrite(monkeypatch, "쓰이면 안 됨")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "응", _TURN)

    assert calls == [] and "109" in events[3]["message"]


def test_rewrite_keeps_the_agreed_close_and_strips_the_token(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult(end_ok="예"))
    _capture_stream(monkeypatch, f"고마워 오늘은 여기까지, 아니면 더 할래? {emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN}")
    calls = _stub_rewrite(monkeypatch, f"고마워 오늘은 여기까지 하자. {emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN}")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "응 고마워", _TURN)
        _receive_non_step_event(ws)

    assert len(calls) == 1 and emotion_ws.RESERVED_CONFIRM_CLOSE_TOKEN not in calls[0]["draft"]
    assert events[1]["delta"] == events[3]["message"] == "고마워 오늘은 여기까지 하자."
    assert store.session.ended_at is not None


def test_rewrite_timeout_sends_the_tidied_draft(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [1]
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, _CHOICE_DRAFT)
    _stub_rewrite(monkeypatch, TimeoutError("rewrite timed out"))

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "반가워", _TURN)

    assert events[3]["message"] == "반가워 잠잠한 편이야 아니면 바깥이 시끄러웠어?"


def test_no_rewrite_when_judge_flow_is_off(ws_harness, monkeypatch):
    store, client = ws_harness
    store.current_steps = [1]
    monkeypatch.setattr(emotion_ws.CFG, "JUDGE_ENABLED", False)
    _capture_stream(monkeypatch, _CHOICE_DRAFT)
    calls = _stub_rewrite(monkeypatch, "쓰이면 안 됨")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "반가워", _TURN)

    assert calls == [] and events[3]["message"] == "반가워 잠잠한 편이야 아니면 바깥이 시끄러웠어?"


def _with_previous_noah_reply(monkeypatch, noah_text):
    original = emotion_ws.session_prepare_message_context

    def with_history(*args, **kwargs):
        prep = original(*args, **kwargs)
        # 판단기 대화의 끝을 [예전 사용자 말, 직전 노아 답, 이번 사용자 말]로 둔다.
        prep["judge_conversation"] = [("user", "예전 말"), ("assistant", noah_text), prep["conversation"][-1]]
        return prep

    monkeypatch.setattr(emotion_ws, "session_prepare_message_context", with_history)


def test_banned_ending_hidden_behind_tidied_marks_is_still_caught(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult())
    _with_previous_noah_reply(monkeypatch, "그랬구나.")
    _capture_stream(monkeypatch, "많이 힘들었구나ㅠㅠ 오늘은 어땠어?")
    calls = _stub_rewrite(monkeypatch, "많이 힘들었지. 오늘은 어땠어?")

    with _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "회사에서 혼났어", _TURN)

    assert len(calls) == 1 and "~구나로 끝나는 말은 쓰지 않는다" in calls[0]["instruction"]
    assert events[3]["message"] == "많이 힘들었지. 오늘은 어땠어?"


@pytest.mark.parametrize(
    ("fixed", "ending_left"),
    [("그렇구나. 뭘 해도 버거운 날이야.", "-"), ("그렇구나. 버거울 수 있겠다.", "겠다")],
)
def test_banned_ending_in_reply_is_rewritten_and_logged(ws_harness, monkeypatch, caplog, fixed, ending_left):
    import logging

    from app.backend.services.judge_service import JudgeResult

    monkeypatch.setattr(emotion_ws.CFG, "FLOW_MEMO_LOG", True)

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult())
    _with_previous_noah_reply(monkeypatch, "많이 지쳤겠다.")
    _capture_stream(monkeypatch, "그렇구나. 버거울 수 있겠다.")
    calls = _stub_rewrite(monkeypatch, fixed)

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(client) as ws:
            events = _send_message_and_collect(ws, "그냥 아무것도 하기 싫어", _TURN)

    assert len(calls) == 1
    assert "~겠다로 끝나는 말은 쓰지 않는다" in calls[0]["instruction"]
    assert events[3]["message"] == fixed
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("WS reply rewrite |"))
    assert "rules=ending" in line and f"ending_left={ending_left}" in line
    assert "draft=" in line and "fixed=" in line


def test_rewrite_log_hides_text_when_detail_is_off(ws_harness, monkeypatch, caplog):
    import logging

    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    monkeypatch.setattr(emotion_ws.CFG, "FLOW_MEMO_LOG", False)
    _enable_judge(monkeypatch, JudgeResult())
    _with_previous_noah_reply(monkeypatch, "많이 지쳤겠다.")
    _capture_stream(monkeypatch, "그렇구나. 버거울 수 있겠다.")
    _stub_rewrite(monkeypatch, "그렇구나. 뭘 해도 버거운 날이야.")

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(client) as ws:
            _send_message_and_collect(ws, "그냥 아무것도 하기 싫어", _TURN)

    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("WS reply rewrite |"))
    assert "rules=ending" in line and "버거" not in line


def test_banned_endings_reach_the_rewrite_for_other_rules(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult())
    _with_previous_noah_reply(monkeypatch, "많이 지쳤겠다.")
    _capture_stream(monkeypatch, _CHOICE_DRAFT)
    calls = _stub_rewrite(monkeypatch, "반가워 오늘은 어땠어?")

    with _open_ws(client) as ws:
        _send_message_and_collect(ws, "반가워", _TURN)

    assert len(calls) == 1 and "다시 쓴 답에도 ~겠다로 끝나는 말은 쓰지 않는다" in calls[0]["instruction"]


# ---- 테스트 런타임 전용 단계 이벤트(flow_debug) ----


def _collect_turn_events(ws, text):
    ws.send_json({"type": "message", "text": text})
    events = []
    while True:
        event = ws.receive_json()
        events.append(event)
        if event["type"] == "message":
            return events


def test_flow_debug_is_sent_on_test_runtime(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    monkeypatch.setattr(emotion_ws, "is_test_runtime", lambda: True)
    _enable_judge(monkeypatch, JudgeResult(read="반어", covered=("감정",)))
    _capture_stream(monkeypatch)

    with _open_ws(client) as ws:
        events = _collect_turn_events(ws, "아 진짜 좋네")

    types = [e["type"] for e in events]
    assert types.index("message_start") < types.index("flow_debug") < types.index("message_delta")
    debug = events[types.index("flow_debug")]
    assert debug["stage"] == "첫 말" and debug["flow"] == "자유" and debug["judge_ok"] is True
    assert debug["covered"] == ["감정"] and debug["judge"]["read"] == "반어"
    assert debug["memo"].startswith("[진행 메모:")


def test_flow_debug_is_not_sent_outside_test_runtime(ws_harness, monkeypatch):
    from app.backend.services.judge_service import JudgeResult

    store, client = ws_harness
    store.current_steps = [3]
    monkeypatch.setattr(emotion_ws, "is_test_runtime", lambda: False)
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch)

    with _open_ws(client) as ws:
        events = _collect_turn_events(ws, "안녕")

    assert "flow_debug" not in [e["type"] for e in events]


def test_flow_debug_payload_reports_wrap_position_and_judge_failure():
    from app.backend.services.convo_flow import FlowDecision

    decision = FlowDecision(
        "[진행 메모: x]",
        {"flow": "단계", "covered": ["상황"], "asked": ["기준"], "wrap": ["핵심", "바람"], "wrap_idx": 1},
        stage="마무리:바람",
    )
    payload = emotion_ws.flow_debug_payload(None, decision, user_count=8, elapsed_ms=12)
    assert payload["wrap"] == ["핵심", "바람"] and payload["wrap_idx"] == 1
    assert payload["judge_ok"] is False and payload["judge"] == {}
    none_wrap = emotion_ws.flow_debug_payload(None, FlowDecision("", {"flow": "자유"}), user_count=1, elapsed_ms=0)
    assert none_wrap["wrap"] == [] and none_wrap["wrap_idx"] is None


def _error_records(caplog):
    return [r for r in caplog.records if r.name == emotion_ws.logger.name and r.levelno >= logging.ERROR]


def test_assistant_stream_failure_logs_error_for_alert(ws_harness, monkeypatch, caplog):
    ws_harness[0].current_steps = [3]

    def failing_stream(**_kwargs):
        raise RuntimeError("llm down")
        yield  # pragma: no cover

    monkeypatch.setattr(emotion_ws, "stream_noa_response", failing_stream)

    with caplog.at_level(logging.INFO), _open_ws(ws_harness[1]) as ws:
        events = _send_message_and_collect(ws, "안녕", ["message_start", "message_end", "error"])

    assert events[2]["message"].startswith("stream_failed:")
    errors = _error_records(caplog)
    assert [r.msg for r in errors] == ["WS assistant reply failed | session_id=%s"]
    assert errors[0].exc_info is not None


def test_assistant_stream_timeout_logs_error_for_alert(ws_harness, monkeypatch, caplog):
    ws_harness[0].current_steps = [3]
    monkeypatch.setattr(emotion_ws.CFG, "LLM_STREAM_TIMEOUT", 0.05)

    # 스레드 브리지를 거치지 않는 비동기 대역으로 늦춘다 — 스레드로 늦추면 타임아웃 뒤에도 남아 닫힌 루프에 쓴다.
    async def slow_chunks(_gen):
        await asyncio.sleep(1)
        yield "늦은 응답"

    monkeypatch.setattr(emotion_ws, "iter_chunks_async", slow_chunks)

    with caplog.at_level(logging.INFO), _open_ws(ws_harness[1]) as ws:
        events = _send_message_and_collect(ws, "안녕", ["message_start", "message_end", "error"])

    assert events[2]["message"] == "stream_timeout"
    assert [r.msg for r in _error_records(caplog)] == [
        "WS assistant reply timed out | session_id=%s timeout=%ss"
    ]


def test_empty_assistant_reply_logs_error_for_alert(ws_harness, caplog):
    store, client = ws_harness
    store.current_steps = [3]
    store.llm_outputs = ["   "]

    with caplog.at_level(logging.INFO), _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "안녕", ["message_start", "message_end", "error"])

    assert events[2]["message"] == "empty_assistant_response"
    assert [r.msg for r in _error_records(caplog)] == ["WS assistant reply empty | session_id=%s"]


def test_successful_reply_logs_no_error(ws_harness, caplog):
    store, client = ws_harness
    store.current_steps = [3]
    store.llm_outputs = ["응답"]

    with caplog.at_level(logging.INFO), _open_ws(client) as ws:
        _send_message_and_collect(ws, "안녕", ["message_start", "message_delta", "message_end", "message"])

    assert _error_records(caplog) == []


def test_send_backpressure_during_reply_is_not_alerted(ws_harness, monkeypatch, caplog):
    # 송신 큐가 차는 건 느린 클라이언트 망 탓이라, 응답 실패 알림(ERROR)으로 남기지 않는다.
    store, client = ws_harness
    store.current_steps = [3]
    store.llm_outputs = ["응답"]
    original = emotion_ws._EmotionWSHandler.guard_send

    async def guard_send(self, data):
        if data.get("type") == "message_delta":
            raise emotion_ws.SendBackpressure("send_queue_backpressure")
        await original(self, data)

    monkeypatch.setattr(emotion_ws._EmotionWSHandler, "guard_send", guard_send)

    with caplog.at_level(logging.INFO), _open_ws(client) as ws:
        events = _send_message_and_collect(ws, "안녕", ["message_start", "message_end", "error"])

    assert events[2]["message"] == "send_backpressure"
    assert _error_records(caplog) == []


@pytest.mark.skipif("FLOW_MEMO_LOG" in os.environ, reason="환경변수로 지정된 실행에서는 기본값을 볼 수 없다")
def test_flow_memo_log_is_off_by_default():
    # 판단 JSON·메모·고쳐 쓰기 전후 답에는 사용자 말이 섞인다. 켜 둔 서버만 남기도록 기본은 끈다.
    assert emotion_ws.CFG.FLOW_MEMO_LOG is False


def test_default_turn_logs_do_not_contain_user_text(ws_harness, monkeypatch, caplog):
    # 사용자 말은 FLOW_MEMO_LOG를 꺼 두면 어떤 INFO 로그에도 남지 않아야 한다(받은 글자 수만).
    import logging

    from app.backend.services.judge_service import JudgeResult

    monkeypatch.setattr(emotion_ws.CFG, "FLOW_MEMO_LOG", False)
    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult(read="팀장 얘기", thread="팀장이 소리침"))
    _capture_stream(monkeypatch)
    secret = "팀장이 오늘 회의에서 소리쳤어"

    with caplog.at_level(logging.INFO):
        with _open_ws(ws_harness[1]) as ws:
            _send_message_and_collect(ws, secret, ["message_start", "message_delta", "message_end", "message"])

    messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.INFO]
    assert any(m.startswith("WS recv user |") and f"chars={len(secret)}" in m for m in messages)
    assert not [m for m in messages if "팀장" in m]


# ── 한 턴 단계별 시간 로그(#150) ──────────────────────────────────────


def _turn_timing_lines(caplog) -> list[dict[str, str]]:
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("WS turn timing |")]
    return [dict(kv.split("=", 1) for kv in line.split(" | ", 1)[1].split()) for line in lines]


def test_turn_timing_logs_each_stage_without_conversation(ws_harness, monkeypatch, caplog):
    import logging

    from app.backend.services.judge_service import JudgeResult

    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, output="노아 답")

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(ws_harness[1]) as ws:
            _send_message_and_collect(
                ws, "비밀 대화 내용", ["message_start", "message_delta", "message_end", "message"]
            )

    # 오프닝 인사는 턴이 아니라 남기지 않는다.
    [t] = _turn_timing_lines(caplog)
    assert t["outcome"] == "ok" and t["user_count"] == "1"
    for key in ("reply_ms", "total_ms", "prep_ms", "judge_ms", "noa_ms", "commit_ms"):
        assert int(t[key]) >= 0, key
    assert int(t["reply_ms"]) <= int(t["total_ms"])
    assert t["rewrite_ms"] == "-1" and t["rewritten"] == "-"
    joined = " ".join(r.getMessage() for r in caplog.records if r.getMessage().startswith("WS turn timing"))
    assert "비밀 대화 내용" not in joined and "노아 답" not in joined


def test_turn_timing_records_rewrite(ws_harness, monkeypatch, caplog):
    import logging

    from app.backend.services.judge_service import JudgeResult

    ws_harness[0].current_steps = [3]
    _enable_judge(monkeypatch, JudgeResult())
    _capture_stream(monkeypatch, output="회사 일이야 아니면 집 일이야?")
    monkeypatch.setattr(emotion_ws, "rewrite_noa_reply", lambda **_kw: "어떤 일이었어?")

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(ws_harness[1]) as ws:
            _send_message_and_collect(
                ws, "속상했어", ["message_start", "message_delta", "message_end", "message"]
            )

    [t] = _turn_timing_lines(caplog)
    assert t["rewritten"] == "choice"
    assert int(t["rewrite_ms"]) >= 0


def test_turn_timing_records_dropped_turn(ws_harness, monkeypatch, caplog):
    import logging

    ws_harness[0].current_steps = [3]

    def failing_stream(**_kwargs):
        raise RuntimeError("llm down")
        yield ""  # pragma: no cover — 제너레이터로 만들기 위함

    monkeypatch.setattr(emotion_ws, "stream_noa_response", failing_stream)

    with caplog.at_level(logging.INFO, logger=emotion_ws.logger.name):
        with _open_ws(ws_harness[1]) as ws:
            ws.send_json({"type": "message", "text": "안녕"})
            while _receive_non_step_event(ws)["type"] != "error":
                pass

    [t] = _turn_timing_lines(caplog)
    assert t["outcome"] == "stream_failed"
    assert int(t["reply_ms"]) >= 0
    # 노아 생성에서 실패했어도 거기까지 걸린 시간은 남는다.
    assert int(t["noa_ms"]) >= 0
    assert t["commit_ms"] == "-1" and t["total_ms"] == "-1"
