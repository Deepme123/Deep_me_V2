"""쓰는 곳이 없어 지운 REST 경로가 다시 생기지 않게 한다(#176). 감정 세션 경로는 test_emotion_router_db_dependency."""

import importlib.util
import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-removed-unused-routes")
os.environ.setdefault("JWT_REFRESH_SECRET", "test-removed-unused-routes-refresh")

import pytest

from app.analyze.routers import cards
from app.backend.routers import auth, prompts, user
from app.desire.routers import need_card


def _paths(router):
    return {(m, r.path) for r in router.routes for m in r.methods}


@pytest.mark.parametrize(
    "module",
    [
        "app.backend.routers.task",  # /tasks/*
        "app.backend.schemas.task",
        "app.analyze.routers.summaries",  # /analyze/api/summaries 등
        "app.analyze.services.summaries",
        "app.backend.routers.deletion_feedback",  # /admin/deletion-feedback/*
    ],
)
def test_removed_modules_are_gone(module):
    assert importlib.util.find_spec(module) is None


@pytest.mark.parametrize(
    "router, gone, kept",
    [
        (auth.auth_router, [("GET", "/auth/login/google"), ("GET", "/auth/callback")], ("POST", "/auth/google/access")),
        (user.user_router, [("GET", "/me/cookie")], ("GET", "/me/bearer")),
        (prompts.router, [("GET", "/prompts/{prompt_type}/history")], ("GET", "/prompts/{prompt_type}")),
        (need_card.router, [("GET", "/need-cards/list")], ("GET", "/need-cards/last-selection")),
        (
            cards.router,
            [
                ("POST", "/api/sessions"),
                ("POST", "/api/sessions/{session_id}/cards"),
                ("POST", "/api/sessions/{session_id}/cards/auto"),
                ("POST", "/api/sessions/{session_id}/cards/auto-from-session"),
                ("GET", "/api/cards/{card_id}"),
            ],
            ("GET", "/api/sessions/{session_id}/cards"),
        ),
    ],
    ids=["web_oauth", "me_cookie", "prompt_history", "need_list", "card_creation"],
)
def test_removed_routes_are_gone(router, gone, kept):
    paths = _paths(router)
    for route in gone:
        assert route not in paths
    assert kept in paths
