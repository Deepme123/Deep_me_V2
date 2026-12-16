"""GitHub 웹훅 서명 검증 및 SSRF 방지용 호스트 검증."""

import hashlib
import hmac
import os
from urllib.parse import urlparse

GITHUB_WEBHOOK_SECRET: str = os.getenv("GITHUB_WEBHOOK_SECRET", "")
GITHUB_API_HOST = "api.github.com"


def _verify_signature(payload_bytes: bytes, signature: str, secret: str) -> bool:
    expected = "sha256=" + hmac.new(
        secret.encode(), payload_bytes, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def _signature_required_and_valid(raw_body: bytes, signature: str) -> bool:
    """서명이 GITHUB_WEBHOOK_SECRET으로 맞을 때만 받는다.

    시크릿이 없는 서버(Render 밖 Oracle VM 등)는 모두 거부한다. 예전에는 검사를 건너뛰어
    누구나 가짜 push로 "배포 훅 미설정" 오류 알림을 띄울 수 있었다(#168).
    서명 헤더가 없어도 거부한다(헤더를 빼는 것만으로 우회되지 않게).
    """
    if not GITHUB_WEBHOOK_SECRET:
        return False
    if not signature:
        return False
    return _verify_signature(raw_body, signature, GITHUB_WEBHOOK_SECRET)


def _is_github_api_url(url: str) -> bool:
    """commits_url은 PR 웹훅 페이로드에서 그대로 들어오는 값이라,
    GitHub API 호스트가 아니면 거부해서 SSRF를 막음."""
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname == GITHUB_API_HOST
