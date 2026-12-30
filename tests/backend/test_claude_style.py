"""Claude가 노아 답을 쓸 때만 말투 지시가 붙는지 확인한다."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.backend.core import prompt_loader
from app.backend.core.prompt_loader import get_claude_style
from app.backend.services import llm_service
from app.core.llm import LLMMessage, LLMRequestOptions
from app.core.llm.anthropic_provider import AnthropicProvider
from app.core.llm.fallback_provider import FallbackAlerts, FallbackProvider, PrimaryCooldown

REPLY = SimpleNamespace(content=[SimpleNamespace(type="text", text="답")], stop_reason="end_turn")


class FakeStream:
    text_stream = ("답",)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get_final_message(self):
        return REPLY


class Primary:
    """기본 회사(OpenAI) 자리. 받은 메시지를 남기고 실패한다."""

    def __init__(self):
        self.seen = []

    def generate_text(self, *, messages, options=None):
        self.seen.append(messages)
        raise RuntimeError("down")

    stream_text = generate_text


@pytest.fixture
def sent(monkeypatch):
    calls = []
    messages = SimpleNamespace(
        create=lambda **kw: calls.append(kw) or REPLY, stream=lambda **kw: calls.append(kw) or FakeStream()
    )
    settings = SimpleNamespace(
        provider="anthropic", model="claude-sonnet-5-6", temperature=1.0, max_tokens=100, timeout_sec=5.0,
        openai_api_key="", anthropic_api_key="k",
    )
    claude = AnthropicProvider(settings=settings)
    monkeypatch.setattr(claude, "_get_request_client", lambda **kw: SimpleNamespace(messages=messages))
    primary = Primary()
    provider = FallbackProvider(
        primary=primary, fallback=claude, cooldown=PrimaryCooldown(), alerts=FallbackAlerts()
    )
    monkeypatch.setattr(llm_service, "get_backend_provider", lambda: provider)
    return SimpleNamespace(claude=calls, primary=primary.seen)


def _reply(kind):
    args = dict(system_prompt="노아 지시", task_prompt=None, conversation=[("user", "안녕")])
    if kind == "stream":
        return "".join(llm_service.stream_noa_response(**args))
    return llm_service.generate_noa_response(**args)


@pytest.mark.parametrize("kind", ["stream", "text"])
def test_style_is_added_after_the_noa_prompt_only_for_claude(sent, kind):
    assert _reply(kind) == "답"
    assert sent.claude[0]["system"] == f"노아 지시\n\n{get_claude_style()}"
    assert get_claude_style() and all(get_claude_style() not in m.content for m in sent.primary[0])


def test_rewrite_does_not_get_the_style(sent):
    llm_service.rewrite_noa_reply(instruction="고쳐 쓰기", draft="초안")
    assert sent.claude[0]["system"] == "고쳐 쓰기"


def test_health_check_and_missing_file_send_no_style(sent, monkeypatch, tmp_path):
    args = dict(system_prompt="점검", task_prompt=None, conversation=[("user", "ping")])
    llm_service.generate_noa_response(**args, styled=False)
    monkeypatch.setattr(prompt_loader, "CLAUDE_STYLE_PATH", tmp_path / "none.txt")
    llm_service.generate_noa_response(**args)
    assert [c["system"] for c in sent.claude] == ["점검", "점검"]


def test_requests_without_the_option_are_unchanged():
    messages = [LLMMessage(role="system", content="a"), LLMMessage(role="user", content="b")]
    assert LLMRequestOptions().claude_system is None
    settings = SimpleNamespace(anthropic_api_key="k", model="m", max_tokens=1, timeout_sec=1.0, temperature=1.0)
    assert AnthropicProvider(settings=settings)._build_message_params(messages=messages)["system"] == "a"
