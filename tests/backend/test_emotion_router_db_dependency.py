import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-emotion-router-db-dependency")

from app.backend.routers import emotion
from app.db import session as db_session


def _dependency_calls(route):
    calls = []
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        calls.append(dep.call)
        stack.extend(dep.dependencies)
    return calls


def test_every_emotion_route_gets_a_db_session():
    # 예전에는 상세 조회 라우트 이름(get_session)이 DB 의존성을 가려, 그 뒤 라우트가 라우트 함수를 의존성으로 썼다.
    for route in emotion.router.routes:
        assert db_session.get_session in _dependency_calls(route), route.path


def test_removed_rest_routes_are_gone():
    # 세션·턴 저장과 LLM 응답은 감정대화 WS가 맡는다. 쓰는 클라이언트가 없던 REST 경로를 지웠다(#127).
    paths = {(m, r.path) for r in emotion.router.routes for m in r.methods}
    for gone in [
        ("POST", "/emotion/sessions"),
        ("GET", "/emotion/steps"),
        ("POST", "/emotion/steps"),
        ("POST", "/emotion/steps/generate"),
        ("GET", "/emotion/sessions/active"),  # #176
        ("GET", "/emotion/sessions/{session_id}"),  # #176
    ]:
        assert gone not in paths
    assert ("GET", "/emotion/sessions") in paths  # 앱의 기록 목록은 그대로
