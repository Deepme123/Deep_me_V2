"""욕구 선택에 저장하는 세션은 본인의 세션뿐이다. FK 오류까지 보려고 실제 DB(SQLite, FK 켬)로 확인한다."""

import os
from uuid import uuid4

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

from sqlalchemy import event  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402
from sqlmodel import Session, SQLModel, create_engine, select  # noqa: E402

from app.backend.models.user import User  # noqa: E402
from app.core.models.emotion import EmotionSession  # noqa: E402
from app.desire.crud.need_card import save_user_need_selection  # noqa: E402
from app.desire.models.need_card import UserNeedSelection  # noqa: E402


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def _enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _user_with_session(db):
    user = User(name="t", email=f"{uuid4()}@example.com")
    db.add(user)
    db.commit()
    chat = EmotionSession(user_id=user.user_id)
    db.add(chat)
    db.commit()
    return user.user_id, chat.session_id


def _saved(db):
    row = db.exec(select(UserNeedSelection)).one()
    return row.user_id, row.selected_codes, row.session_id


def test_saves_own_session(db):
    me, mine = _user_with_session(db)
    save_user_need_selection(db, me, ["Safe"], session_id=mine)
    assert _saved(db) == (me, ["Safe"], mine)


@pytest.mark.parametrize("kind", ["others", "missing", "omitted"])
def test_keeps_selection_without_session_otherwise(db, kind):
    me, _ = _user_with_session(db)
    _, others = _user_with_session(db)
    session_id = {"others": others, "missing": uuid4(), "omitted": None}[kind]
    save_user_need_selection(db, me, ["Safe"], session_id=session_id)
    assert _saved(db) == (me, ["Safe"], None)
