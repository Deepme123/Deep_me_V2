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


def test_every_emotion_route_gets_a_db_session_not_the_detail_route():
    # 상세 조회 라우트 함수 이름이 get_session이라, 같은 이름의 DB 의존성을 가리면 그 뒤 라우트가
    # DB 세션 대신 라우트 함수를 의존성으로 썼다(/emotion/steps·POST /emotion/sessions 등).
    for route in emotion.router.routes:
        calls = _dependency_calls(route)
        assert db_session.get_session in calls, route.path
        assert emotion.get_session not in calls, route.path


def test_removed_rest_routes_are_gone():
    # 세션·턴 저장과 LLM 응답은 감정대화 WS가 맡는다. 쓰는 클라이언트가 없던 REST 경로를 지웠다(#127).
    paths = {(m, r.path) for r in emotion.router.routes for m in r.methods}
    for gone in [
        ("POST", "/emotion/sessions"),
        ("GET", "/emotion/steps"),
        ("POST", "/emotion/steps"),
        ("POST", "/emotion/steps/generate"),
    ]:
        assert gone not in paths
    assert ("GET", "/emotion/sessions") in paths  # 앱의 기록 목록은 그대로


def test_session_detail_works_with_db_session():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.pool import StaticPool
    from sqlmodel import Session, SQLModel, create_engine

    import app.analyze.models  # noqa: F401 — create_all에 analysiscard 등록
    from app.backend.models.user import User
    from app.core.models.emotion import EmotionSession

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        user = User(name="tester", email="tester@example.com")
        db.add(user)
        db.commit()
        db.refresh(user)
        sess = EmotionSession(user_id=user.user_id)
        db.add(sess)
        db.commit()
        db.refresh(sess)
        user_id, session_id = user.user_id, sess.session_id

    def override_db():
        with Session(engine) as s:
            yield s

    app = FastAPI()
    app.include_router(emotion.router)
    app.dependency_overrides[db_session.get_session] = override_db
    app.dependency_overrides[emotion._emotion_user_id] = lambda: user_id

    response = TestClient(app).get(f"/emotion/sessions/{session_id}")
    assert response.status_code == 200, response.text
    assert response.json()["session_id"] == str(session_id)
