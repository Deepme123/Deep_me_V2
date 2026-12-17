from __future__ import annotations

import asyncio
import hashlib
import hmac

import httpx
import pytest

from app.backend.services import deploy_notify_utils as notify_utils
from app.backend.services import deploy_pr_history as pr_history
from app.backend.services import deploy_security as security


def _sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class TestSignatureRequiredAndValid:
    def test_missing_signature_header_is_rejected_when_secret_configured(self, monkeypatch):
        monkeypatch.setattr(security, "GITHUB_WEBHOOK_SECRET", "my-secret")
        assert security._signature_required_and_valid(b"{}", "") is False

    def test_wrong_signature_is_rejected(self, monkeypatch):
        monkeypatch.setattr(security, "GITHUB_WEBHOOK_SECRET", "my-secret")
        assert security._signature_required_and_valid(b"{}", "sha256=deadbeef") is False

    def test_correct_signature_is_accepted(self, monkeypatch):
        monkeypatch.setattr(security, "GITHUB_WEBHOOK_SECRET", "my-secret")
        body = b'{"ref": "refs/heads/main"}'
        assert security._signature_required_and_valid(body, _sign(body, "my-secret")) is True

    # 시크릿이 없는 서버는 서명이 있어도 거부한다(#168).
    @pytest.mark.parametrize("signature", ["", "sha256=deadbeef", _sign(b"{}", "")])
    def test_no_secret_configured_rejects(self, monkeypatch, signature):
        monkeypatch.setattr(security, "GITHUB_WEBHOOK_SECRET", "")
        assert security._signature_required_and_valid(b"{}", signature) is False


class TestWebhookRouteRejectsBeforeScheduling:
    """서명이 틀리면 응답 전에 401을 주고 파이프라인을 띄우지 않는다(#168)."""

    def _client(self, monkeypatch, secret):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.backend.routers import deploy_webhook

        monkeypatch.setattr(security, "GITHUB_WEBHOOK_SECRET", secret)
        started = []

        async def _fake(*args, **kwargs):
            started.append(args)

        monkeypatch.setattr(deploy_webhook, "_run_pipeline", _fake)
        monkeypatch.setattr(deploy_webhook, "_run_pr_pipeline", _fake)
        app = FastAPI()
        app.include_router(deploy_webhook.router)
        return TestClient(app), started

    @pytest.mark.parametrize("event", ["push", "pull_request"])
    @pytest.mark.parametrize("secret", ["", "my-secret"])
    def test_unsigned_request_gets_401(self, monkeypatch, event, secret):
        client, started = self._client(monkeypatch, secret)
        resp = client.post("/webhook/github", content=b"{}", headers={"X-GitHub-Event": event})
        assert resp.status_code == 401
        assert started == []

    def test_signed_push_is_accepted(self, monkeypatch):
        client, started = self._client(monkeypatch, "my-secret")
        body = b'{"ref": "refs/heads/main"}'
        resp = client.post(
            "/webhook/github", content=body,
            headers={"X-GitHub-Event": "push", "X-Hub-Signature-256": _sign(body, "my-secret")},
        )
        assert resp.status_code == 200
        assert len(started) == 1


class TestIsGithubApiUrl:
    @pytest.mark.parametrize(
        "url",
        [
            "https://api.github.com/repos/org/repo/pulls/1/commits",
            "https://api.github.com/repositories/123/commits?page=2",
        ],
    )
    def test_accepts_github_api_host(self, url):
        assert security._is_github_api_url(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://attacker.example/internal",
            "http://api.github.com/repos/org/repo/pulls/1/commits",
            "https://api.github.com.attacker.example/x",
            "",
        ],
    )
    def test_rejects_non_github_api_host(self, url):
        assert security._is_github_api_url(url) is False


class TestSafeJson:
    """Render가 2xx 응답인데도 body가 JSON이 아닌 경우(공백/평문 등)를 대비한
    _safe_json이 예외 없이 {}를 반환하는지 확인 — 배포 트리거 자체는 성공했는데
    파싱 실패로 실패 처리되던 버그의 회귀 테스트."""

    def test_returns_empty_dict_for_empty_content(self):
        resp = httpx.Response(status_code=200, content=b"")
        assert notify_utils._safe_json(resp) == {}

    def test_parses_valid_json(self):
        resp = httpx.Response(status_code=200, content=b'{"deploy": {"id": "dep-123"}}')
        assert notify_utils._safe_json(resp) == {"deploy": {"id": "dep-123"}}

    def test_returns_empty_dict_instead_of_raising_for_non_json_content(self):
        resp = httpx.Response(status_code=200, content=b"\n")
        assert notify_utils._safe_json(resp) == {}


class TestFetchPrCommitsRejectsForeignHost:
    def test_raises_before_any_network_call(self, monkeypatch):
        def _boom(*args, **kwargs):
            raise AssertionError("httpx should not be called for a disallowed host")

        monkeypatch.setattr(pr_history.httpx, "AsyncClient", _boom)

        with pytest.raises(ValueError):
            asyncio.run(pr_history._fetch_pr_commits("https://attacker.example/steal"))


def _app_log_text(caplog) -> str:
    # httpx 자체의 요청 로그는 setup_logging이 WARNING으로 올려 막는다(test_logging_config에서 고정).
    return "\n".join(caplog.handler.format(r) for r in caplog.records if r.name.startswith("app."))


class TestHttpFailureLogsHideSecretUrls:
    """웹훅 URL(토큰)·배포 훅 URL(키)은 로그(stdout)에도 남기지 않는다. 상태 코드는 남긴다."""

    SECRET_URL = "https://discord.com/api/webhooks/123/SECRET_WEBHOOK_TOKEN"

    @staticmethod
    def _patch_client(monkeypatch, module, status: int):
        real_client = httpx.AsyncClient

        def _client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(lambda request: httpx.Response(status))
            return real_client(*args, **kwargs)

        monkeypatch.setattr(module.httpx, "AsyncClient", _client)

    @pytest.mark.parametrize("sender", ["_send_discord", "_send_discord_file"])
    def test_discord_404_logs_status_without_url(self, monkeypatch, caplog, sender):
        from app.backend.services import deploy_discord

        self._patch_client(monkeypatch, deploy_discord, 404)
        args = ({"embeds": []}, self.SECRET_URL) if sender == "_send_discord" else ({"embeds": []}, "a.txt", "x", self.SECRET_URL)

        with caplog.at_level("INFO"):
            asyncio.run(getattr(deploy_discord, sender)(*args))

        assert "SECRET_WEBHOOK_TOKEN" not in _app_log_text(caplog)
        assert any(r.levelname == "ERROR" and r.args == (404,) for r in caplog.records)

    def test_render_deploy_hook_failure_logs_status_without_key(self, monkeypatch, caplog):
        from app.backend.routers import deploy_webhook

        self._patch_client(monkeypatch, deploy_webhook, 500)
        sent = []

        async def _fake_send(payload, url):
            sent.append(payload)

        monkeypatch.setattr(deploy_webhook, "_send_discord", _fake_send)
        monkeypatch.setitem(
            deploy_webhook.ENV_CONFIGS["prod"], "deploy_hook", "https://api.render.com/deploy/srv-x?key=SECRET_HOOK_KEY"
        )

        monkeypatch.setattr(deploy_webhook, "_signature_required_and_valid", lambda *_a: True)
        payload = {"ref": "refs/heads/main", "head_commit": {"id": "abcdef1234", "message": "msg", "author": {"name": "me"}}}

        with caplog.at_level("INFO"):
            asyncio.run(deploy_webhook._run_pipeline(payload, "sig", b"{}"))

        assert "SECRET_HOOK_KEY" not in _app_log_text(caplog)
        assert any(r.levelname == "ERROR" and r.args == (500,) for r in caplog.records)
        assert sent  # 배포 실패 알림 자체는 그대로 나간다


class TestDocsOnlyPushSkipsDeploy:
    """문서만 바뀐 push는 Render 배포를 시작하지 않는다(재배포가 무료 인스턴스를 재시작해 연결을 끊음)."""

    @pytest.mark.parametrize(
        "commits, expected",
        [
            ([{"added": ["docs/a.md"], "modified": ["README.md"], "removed": []}], True),
            ([{"modified": ["docs/handover/API.md"]}, {"removed": ["RUN.md"]}], True),
            ([{"modified": ["docs/API.md", "app/main.py"]}], False),
            ([{"modified": ["docs/API.md"]}, {"added": ["requirements.txt"]}], False),
            ([{"added": [], "modified": [], "removed": []}], False),  # 파일 정보 없음 → 배포
            ([], False),
            (None, False),
            ([{"modified": ["docs/a.md"]}] * 2047, True),
            ([{"modified": ["docs/a.md"]}] * 2048, False),  # 상한이면 잘렸을 수 있음 → 배포
            ([{"modified": ["app/backend/resources/prompt.md"]}], False),  # 루트 밖 .md는 리소스일 수 있음
        ],
    )
    def test_is_docs_only_push(self, commits, expected):
        from app.backend.routers.deploy_webhook import is_docs_only_push

        assert is_docs_only_push(commits) is expected

    @pytest.mark.parametrize("flag", ["forced", "created"])
    def test_force_push_or_new_branch_deploys(self, flag):
        # force push로 버린 코드 커밋은 commits에 없으므로 문서 커밋만 보여도 배포한다.
        from app.backend.routers.deploy_webhook import is_docs_only_push

        assert is_docs_only_push([{"modified": ["README.md"]}], **{flag: True}) is False

    @staticmethod
    def _run(monkeypatch, commits, branch="main", sent=None, **extra):
        from app.backend.routers import deploy_webhook

        triggered = []
        sent: list = [] if sent is None else sent

        def _client(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(lambda request: triggered.append(request) or httpx.Response(200))
            return real_client(*args, **kwargs)

        real_client = httpx.AsyncClient
        monkeypatch.setattr(deploy_webhook.httpx, "AsyncClient", _client)

        async def _fake_send(payload, url):
            sent.append(url)

        monkeypatch.setattr(deploy_webhook, "_send_discord", _fake_send)
        monkeypatch.setattr(deploy_webhook, "_signature_required_and_valid", lambda *_a: True)
        monkeypatch.setitem(deploy_webhook.ENV_CONFIGS["prod"], "deploy_hook", "https://api.render.com/deploy/srv-x?key=k")
        payload = {
            "ref": f"refs/heads/{branch}",
            "head_commit": {"id": "abcdef1234", "message": "msg", "author": {"name": "me"}},
            "commits": commits,
            **extra,
        }
        asyncio.run(deploy_webhook._run_pipeline(payload, "sig", b"{}"))
        return triggered

    def test_docs_only_push_does_not_trigger_render(self, monkeypatch):
        assert self._run(monkeypatch, [{"modified": ["docs/handover/API.md"]}]) == []

    def test_code_push_triggers_render(self, monkeypatch):
        assert len(self._run(monkeypatch, [{"modified": ["app/main.py"]}])) == 1

    def test_docs_only_force_push_triggers_render(self, monkeypatch):
        assert len(self._run(monkeypatch, [{"modified": ["README.md"]}], forced=True)) == 1

    # 테스트 서버는 Oracle 워크플로가 배포한다. develop push는 Render를 부르지 않는다(#155).
    def test_develop_push_does_not_trigger_render(self, monkeypatch, caplog):
        import logging

        sent: list = []
        with caplog.at_level(logging.INFO):
            triggered = self._run(monkeypatch, [{"modified": ["app/main.py"]}], branch="develop", sent=sent)
        assert triggered == [] and sent == []
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    # 대조: 같은 방식으로 main push는 Render를 부르고 Discord로 알린다(위 단언이 알림을 잡아낼 수 있음을 보인다).
    def test_main_push_triggers_render_and_notifies(self, monkeypatch):
        sent: list = []
        assert len(self._run(monkeypatch, [{"modified": ["app/main.py"]}], sent=sent)) == 1
        assert len(sent) >= 1
