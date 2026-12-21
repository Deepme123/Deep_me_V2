import importlib
import os
import sys
import types
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select
from app.core.clock import utcnow

os.environ.setdefault("JWT_SECRET_KEY", "test_secret")
os.environ.setdefault("JWT_REFRESH_SECRET", "test_refresh")
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

user_router_module = importlib.import_module("app.backend.routers.user")
auth_router_module = importlib.import_module("app.backend.routers.auth")
user_model = importlib.import_module("app.backend.models.user")
deletion_feedback_model = importlib.import_module("app.backend.models.deletion_feedback")
emotion_models = importlib.import_module("app.core.models.emotion")
task_model = importlib.import_module("app.backend.models.task")
refresh_token_model = importlib.import_module("app.backend.models.refresh_token")
analyze_models = importlib.import_module("app.analyze.models")
need_card_models = importlib.import_module("app.desire.models.need_card")
db_session_module = importlib.import_module("app.db.session")
account_deletion = importlib.import_module("app.backend.services.account_deletion")
deletion_notify = importlib.import_module("app.backend.services.deletion_notify")


class _NotifyRecorder:
    def __init__(self):
        self.requested = []
        self.completed = []


@pytest.fixture(autouse=True)
def notifications(monkeypatch):
    """Discord 알림 호출을 기록만 하고 실제 전송은 막는다 — 개발자 셸에
    DISCORD_DELETION_WEBHOOK_URL이 설정돼 있어도 테스트가 진짜 알림을 보내면 안 된다."""
    recorder = _NotifyRecorder()
    monkeypatch.setattr(
        account_deletion, "notify_deletion_requested", lambda *args: recorder.requested.append(args)
    )
    monkeypatch.setattr(
        account_deletion, "notify_deletion_completed", lambda *args: recorder.completed.append(args)
    )
    return recorder


@pytest.fixture
def engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # SQLite는 FK 제약을 기본으로 강제하지 않아서, 켜두지 않으면 운영
    # PostgreSQL에서만 터지는 FK/CASCADE 문제를 테스트가 놓친다.
    @event.listens_for(engine, "connect")
    def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    SQLModel.metadata.create_all(engine)
    return engine


def _make_user_with_data(db: Session):
    user = user_model.User(name="탈퇴테스트", email=f"{uuid4()}@example.com")
    db.add(user)
    db.commit()
    db.refresh(user)

    session = emotion_models.EmotionSession(user_id=user.user_id)
    db.add(session)
    db.commit()
    db.refresh(session)

    step = emotion_models.EmotionStep(
        session_id=session.session_id,
        step_order=1,
        step_type="normal",
        user_input="비오네",
        gpt_response="그랬구나",
    )
    card = analyze_models.AnalysisCard(session_id=session.session_id, summary="요약")
    rating = analyze_models.SatisfactionRating(session_id=session.session_id, rating=5)
    task = task_model.Task(user_id=user.user_id, title="할 일")
    token = refresh_token_model.RefreshToken(
        jti=str(uuid4()),
        user_id=user.user_id,
        token_hash="hash",
        expires_at=utcnow() + timedelta(days=1),
    )
    db.add(step)
    db.add(card)
    db.add(rating)
    db.add(task)
    db.add(token)
    db.commit()

    need_card_result = need_card_models.NeedCardResult(session_id=session.session_id)
    db.add(need_card_result)
    db.commit()
    db.refresh(need_card_result)

    need_card_score = need_card_models.NeedCardScore(
        result_id=need_card_result.result_id,
        code="안정",
        score=80,
        rank=1,
    )
    user_need_selection = need_card_models.UserNeedSelection(
        user_id=user.user_id,
        selected_codes=["안정"],
        session_id=session.session_id,
    )
    db.add(need_card_score)
    db.add(user_need_selection)
    db.commit()

    return user, session, rating, step, need_card_result, need_card_score, user_need_selection


class TestDeleteAccount:
    def test_removes_user_data_but_preserves_satisfaction_rating(self, engine):
        with Session(engine) as db:
            user, session, rating, step, need_card_result, need_card_score, user_need_selection = (
                _make_user_with_data(db)
            )
            user_id = user.user_id
            rating_id = rating.rating_id
            step_id = step.step_id
            result_id = need_card_result.result_id
            score_id = need_card_score.score_id
            selection_id = user_need_selection.selection_id

            account_deletion.delete_account(db, user)

        with Session(engine) as db:
            assert db.get(user_model.User, user_id) is None
            assert db.get(emotion_models.EmotionSession, session.session_id) is None
            assert db.get(emotion_models.EmotionStep, step_id) is None
            assert db.exec(
                select(analyze_models.AnalysisCard).where(
                    analyze_models.AnalysisCard.session_id == session.session_id
                )
            ).first() is None
            assert db.exec(
                select(task_model.Task).where(task_model.Task.user_id == user_id)
            ).first() is None
            assert db.exec(
                select(refresh_token_model.RefreshToken).where(
                    refresh_token_model.RefreshToken.user_id == user_id
                )
            ).first() is None
            assert db.get(need_card_models.NeedCardResult, result_id) is None
            assert db.get(need_card_models.NeedCardScore, score_id) is None
            assert db.get(need_card_models.UserNeedSelection, selection_id) is None

            preserved = db.get(analyze_models.SatisfactionRating, rating_id)
            assert preserved is not None
            assert preserved.rating == 5
            assert preserved.session_id is None


class TestDeleteAccountWithoutDbCascade:
    """운영에서 실제로 관찰된 스키마 드리프트를 재현하는 회귀 테스트.

    모델/마이그레이션 소스는 emotionstep.session_id에 ON DELETE CASCADE를
    선언하고 있지만, 실제 운영 DB에는 이 CASCADE가 적용돼 있지 않아
    delete_account()가 FK 위반으로 계속 실패했다. delete_account()는 이제
    DB cascade에 기대지 않고 EmotionStep을 명시적으로 지우므로, cascade가
    없는 DB에서도 정상 동작해야 한다.
    """

    @pytest.fixture
    def engine_without_emotionstep_cascade(self, engine):
        with engine.connect() as conn:
            original_sql = conn.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='emotionstep'"
            ).scalar_one()
            drifted_sql = original_sql.replace(" ON DELETE CASCADE", "")
            assert drifted_sql != original_sql, "테스트가 실제로 cascade를 제거하지 못함"

            conn.exec_driver_sql("DROP TABLE emotionstep")
            conn.exec_driver_sql(drifted_sql)
            conn.commit()

        return engine

    def test_deletes_successfully_even_when_emotionstep_fk_lacks_cascade(
        self, engine_without_emotionstep_cascade
    ):
        engine = engine_without_emotionstep_cascade

        with Session(engine) as db:
            user, session, _rating, step, *_rest = _make_user_with_data(db)
            user_id, session_id, step_id = user.user_id, session.session_id, step.step_id

            account_deletion.delete_account(db, user)

        with Session(engine) as db:
            assert db.get(user_model.User, user_id) is None
            assert db.get(emotion_models.EmotionSession, session_id) is None
            assert db.get(emotion_models.EmotionStep, step_id) is None


class TestGracePeriodDefault:
    def test_default_grace_period_is_five_days(self):
        assert account_deletion.ACCOUNT_DELETION_GRACE_MINUTES == 60 * 24 * 5


class TestSweepDueAccountDeletions:
    def test_only_deletes_users_past_grace_period(self, engine, monkeypatch):
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)

        with Session(engine) as db:
            due_user = user_model.User(name="유예지남", email=f"{uuid4()}@example.com")
            due_user.deletion_requested_at = utcnow() - timedelta(minutes=61)
            not_due_user = user_model.User(name="유예남음", email=f"{uuid4()}@example.com")
            not_due_user.deletion_requested_at = utcnow() - timedelta(minutes=1)
            untouched_user = user_model.User(name="탈퇴안함", email=f"{uuid4()}@example.com")
            db.add(due_user)
            db.add(not_due_user)
            db.add(untouched_user)
            db.commit()
            due_id, not_due_id, untouched_id = (
                due_user.user_id,
                not_due_user.user_id,
                untouched_user.user_id,
            )

        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)

        assert deleted_count == 1
        with Session(engine) as db:
            assert db.get(user_model.User, due_id) is None
            assert db.get(user_model.User, not_due_id) is not None
            assert db.get(user_model.User, untouched_id) is not None

    def test_deletes_user_with_emotion_steps(self, engine, monkeypatch):
        """대화 스텝이 있는 유저도 sweep이 정상 삭제하는지 확인하는 회귀 테스트.

        EmotionSession.steps에 passive_deletes가 없던 시절 ORM이 DB의
        ON DELETE CASCADE 대신 emotionstep.session_id를 NULL로 UPDATE하려
        들어서, 운영에서 sweep이 NotNullViolation으로 5분마다 실패했다.
        """
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)

        with Session(engine) as db:
            user, session, _rating, step, *_rest = _make_user_with_data(db)
            user.deletion_requested_at = utcnow() - timedelta(minutes=61)
            db.add(user)
            db.commit()
            user_id, session_id, step_id = user.user_id, session.session_id, step.step_id

        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)

        assert deleted_count == 1
        with Session(engine) as db:
            assert db.get(user_model.User, user_id) is None
            assert db.get(emotion_models.EmotionSession, session_id) is None
            assert db.get(emotion_models.EmotionStep, step_id) is None

    def test_isolates_single_user_failure_so_others_still_get_deleted(self, engine, monkeypatch):
        """유저 한 명의 삭제 중 예외가 나도, 같은 사이클의 다른 대상자는 정상 삭제돼야 한다.

        격리가 없으면 for 루프가 예외 지점에서 끊겨 뒤에 대기 중인 다른
        정상 유저까지 처리되지 못하고, 문제 유저는 다음 사이클(5분 후)에도
        같은 자리에서 계속 실패해 전체 삭제 파이프라인이 무기한 막힐 수 있다.
        """
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)

        with Session(engine) as db:
            broken_user = user_model.User(name="문제유저", email=f"{uuid4()}@example.com")
            ok_user = user_model.User(name="정상유저", email=f"{uuid4()}@example.com")
            broken_user.deletion_requested_at = utcnow() - timedelta(minutes=61)
            ok_user.deletion_requested_at = utcnow() - timedelta(minutes=61)
            db.add(broken_user)
            db.add(ok_user)
            db.commit()
            broken_id, ok_id = broken_user.user_id, ok_user.user_id

        real_delete_account = account_deletion.delete_account

        def _flaky_delete_account(db, user):
            if user.user_id == broken_id:
                raise RuntimeError("의도적 실패(테스트)")
            return real_delete_account(db, user)

        monkeypatch.setattr(account_deletion, "delete_account", _flaky_delete_account)

        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)

        assert deleted_count == 1
        with Session(engine) as db:
            assert db.get(user_model.User, broken_id) is not None
            assert db.get(user_model.User, ok_id) is None


def _build_client(engine, user_id):
    app = FastAPI()
    app.include_router(user_router_module.user_router)

    def _get_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[user_router_module.get_current_user] = lambda: str(user_id)
    app.dependency_overrides[user_router_module.get_token_user] = lambda: str(user_id)
    app.dependency_overrides[db_session_module.get_session] = _get_db
    return TestClient(app)


class TestDeleteMeEndpoint:
    def test_schedules_deletion_and_revokes_refresh_tokens(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="탈퇴예약", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            token = refresh_token_model.RefreshToken(
                jti=str(uuid4()),
                user_id=user.user_id,
                token_hash="hash",
                expires_at=utcnow() + timedelta(days=1),
            )
            db.add(token)
            db.commit()
            user_id = user.user_id
            jti = token.jti

        client = _build_client(engine, user_id)

        response = client.request("DELETE", "/me", json={"reason_codes": [1]})

        assert response.status_code == 200
        assert "scheduled_deletion_at" in response.json()

        with Session(engine) as db:
            reloaded = db.get(user_model.User, user_id)
            assert reloaded.deletion_requested_at is not None
            token = db.get(refresh_token_model.RefreshToken, jti)
            assert token.revoked_at is not None

    def test_is_idempotent_and_keeps_original_timestamp(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="중복탈퇴", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        first = client.request("DELETE", "/me", json={"reason_codes": [1]})
        first_scheduled_at = first.json()["scheduled_deletion_at"]

        second = client.request("DELETE", "/me", json={"reason_codes": [1]})
        second_scheduled_at = second.json()["scheduled_deletion_at"]

        assert first.status_code == 200
        assert second.status_code == 200
        assert first_scheduled_at == second_scheduled_at

    def test_returns_404_for_missing_user(self, engine):
        client = _build_client(engine, uuid4())

        response = client.request("DELETE", "/me", json={"reason_codes": [1]})

        assert response.status_code == 404

    def test_invalidates_email_so_relogin_creates_new_user(self, engine):
        original_email = f"{uuid4()}@example.com"
        with Session(engine) as db:
            user = user_model.User(name="이메일반납", email=original_email)
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)
        client.request("DELETE", "/me", json={"reason_codes": [1]})

        with Session(engine) as db:
            reloaded = db.get(user_model.User, user_id)
            assert reloaded.email != original_email
            assert reloaded.email == f"deleted+{user_id}@deepme.invalid"

            # 원래 email이 반납됐으니 같은 email로 새 User를 만들 수 있어야 한다
            # (unique 제약에 안 걸림 = auth.py의 _get_or_create_user가 재로그인 시
            # 새 계정을 생성할 수 있다는 뜻).
            new_user = user_model.User(name="재가입", email=original_email)
            db.add(new_user)
            db.commit()

    def test_relogin_with_same_google_email_creates_new_user_via_auth_flow(self, engine):
        """탈퇴 예약 후 같은 구글 계정(email)으로 재로그인하면
        auth.py의 _get_or_create_user가 새 User를 만드는지 확인하는 회귀 테스트."""
        original_email = f"{uuid4()}@example.com"
        with Session(engine) as db:
            user = user_model.User(name="탈퇴후재로그인", email=original_email)
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)
        client.request("DELETE", "/me", json={"reason_codes": [1]})

        with Session(engine) as db:
            new_user = auth_router_module._get_or_create_user(
                db, email=original_email, name="새로가입"
            )
            assert new_user.user_id != user_id
            old_user = db.get(user_model.User, user_id)
            assert old_user.deletion_requested_at is not None

    def test_repeat_call_does_not_change_email_again(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="이메일유지", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)
        client.request("DELETE", "/me", json={"reason_codes": [1]})

        with Session(engine) as db:
            email_after_first_call = db.get(user_model.User, user_id).email

        client.request("DELETE", "/me", json={"reason_codes": [1]})

        with Session(engine) as db:
            assert db.get(user_model.User, user_id).email == email_after_first_call

    def test_missing_reason_codes_is_rejected(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="사유누락", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        response = client.request("DELETE", "/me", json={})

        assert response.status_code == 422
        with Session(engine) as db:
            reloaded = db.get(user_model.User, user_id)
            assert reloaded.deletion_requested_at is None

    def test_stores_reason_codes(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="사유테스트", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        response = client.request("DELETE", "/me", json={"reason_codes": [3, 1]})

        assert response.status_code == 200
        with Session(engine) as db:
            feedback = db.exec(
                select(deletion_feedback_model.DeletionFeedback).where(
                    deletion_feedback_model.DeletionFeedback.user_id == user_id
                )
            ).one()
            assert feedback.reason_codes == [1, 3]

    def test_reason_feedback_survives_user_deletion(self, engine, monkeypatch):
        """deletionfeedback은 user row가 sweep으로 지워져도 남아 있어야 한다."""
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)

        with Session(engine) as db:
            user = user_model.User(name="사유보존", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)
        client.request("DELETE", "/me", json={"reason_codes": [4]})

        with Session(engine) as db:
            user = db.get(user_model.User, user_id)
            user.deletion_requested_at = utcnow() - timedelta(minutes=61)
            db.add(user)
            db.commit()

        with Session(engine) as db:
            account_deletion.sweep_due_account_deletions(db)

        with Session(engine) as db:
            assert db.get(user_model.User, user_id) is None
            feedback = db.exec(
                select(deletion_feedback_model.DeletionFeedback).where(
                    deletion_feedback_model.DeletionFeedback.user_id == user_id
                )
            ).one()
            assert feedback.reason_codes == [4]

    def test_reason_code_out_of_range_is_rejected(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="범위밖사유", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        response = client.request("DELETE", "/me", json={"reason_codes": [6]})

        assert response.status_code == 422
        with Session(engine) as db:
            reloaded = db.get(user_model.User, user_id)
            assert reloaded.deletion_requested_at is None

    def test_repeat_call_does_not_overwrite_existing_reason(self, engine):
        with Session(engine) as db:
            user = user_model.User(name="사유유지", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        client.request("DELETE", "/me", json={"reason_codes": [2]})
        client.request("DELETE", "/me", json={"reason_codes": [5]})

        with Session(engine) as db:
            feedbacks = db.exec(
                select(deletion_feedback_model.DeletionFeedback).where(
                    deletion_feedback_model.DeletionFeedback.user_id == user_id
                )
            ).all()
            assert [f.reason_codes for f in feedbacks] == [[2]]


def _make_due_user(db: Session, name: str, minutes_ago: int = 61):
    user = user_model.User(name=name, email=f"{uuid4()}@example.com")
    user.deletion_requested_at = utcnow() - timedelta(minutes=minutes_ago)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


class _BoomClient:
    """Discord 전송이 항상 실패하는 httpx.Client 대역."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def post(self, *args, **kwargs):
        raise RuntimeError("discord down")


class _SyncThread:
    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self._target = target
        self._args = args
        self._kwargs = kwargs or {}

    def start(self) -> None:
        self._target(*self._args, **self._kwargs)


def _use_failing_discord(monkeypatch) -> None:
    """autouse 기록용 대역을 실제 알림 함수로 되돌리고, 전송만 실패시킨다."""
    monkeypatch.setenv("DISCORD_DELETION_WEBHOOK_URL", "http://example.invalid/webhook")
    monkeypatch.setattr(deletion_notify.httpx, "Client", _BoomClient)
    monkeypatch.setattr(
        deletion_notify, "threading", types.SimpleNamespace(Thread=_SyncThread)
    )
    monkeypatch.setattr(
        account_deletion, "notify_deletion_requested", deletion_notify.notify_deletion_requested
    )
    monkeypatch.setattr(
        account_deletion, "notify_deletion_completed", deletion_notify.notify_deletion_completed
    )


class TestDeletionRequestedNotification:
    def test_notifies_once_with_user_id_reasons_and_scheduled_time(self, engine, notifications):
        with Session(engine) as db:
            user = user_model.User(name="예약알림", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        response = client.request("DELETE", "/me", json={"reason_codes": [3, 1]})

        assert response.status_code == 200
        assert len(notifications.requested) == 1
        notified_user_id, reason_codes, scheduled_at = notifications.requested[0]
        assert notified_user_id == user_id
        assert reason_codes == [1, 3]
        assert scheduled_at.isoformat() == response.json()["scheduled_deletion_at"]

    def test_repeat_call_does_not_notify_again(self, engine, notifications):
        with Session(engine) as db:
            user = user_model.User(name="중복알림", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        client.request("DELETE", "/me", json={"reason_codes": [1]})
        client.request("DELETE", "/me", json={"reason_codes": [1]})

        assert len(notifications.requested) == 1

    def test_no_notification_when_request_is_rejected(self, engine, notifications):
        with Session(engine) as db:
            user = user_model.User(name="거부알림", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        assert client.request("DELETE", "/me", json={"reason_codes": [6]}).status_code == 422
        assert client.request("DELETE", "/me", json={}).status_code == 422
        assert _build_client(engine, uuid4()).request(
            "DELETE", "/me", json={"reason_codes": [1]}
        ).status_code == 404

        assert notifications.requested == []

    def test_deletion_is_scheduled_even_if_discord_fails(self, engine, monkeypatch):
        _use_failing_discord(monkeypatch)
        with Session(engine) as db:
            user = user_model.User(name="전송실패", email=f"{uuid4()}@example.com")
            db.add(user)
            db.commit()
            db.refresh(user)
            user_id = user.user_id

        client = _build_client(engine, user_id)

        response = client.request("DELETE", "/me", json={"reason_codes": [1]})

        assert response.status_code == 200
        with Session(engine) as db:
            assert db.get(user_model.User, user_id).deletion_requested_at is not None


class TestDeletionCompletedNotification:
    def test_notifies_for_each_deleted_user(self, engine, monkeypatch, notifications):
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)
        with Session(engine) as db:
            first = _make_due_user(db, "삭제알림1", minutes_ago=61)
            second = _make_due_user(db, "삭제알림2", minutes_ago=90)
            expected = {
                first.user_id: first.deletion_requested_at,
                second.user_id: second.deletion_requested_at,
            }

        before = utcnow()
        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)
        after = utcnow()

        assert deleted_count == 2
        assert len(notifications.completed) == 2
        for user_id, requested_at, deleted_at in notifications.completed:
            assert requested_at == expected[user_id]
            assert before <= deleted_at <= after

    def test_no_notification_when_nothing_is_due(self, engine, monkeypatch, notifications):
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)
        with Session(engine) as db:
            _make_due_user(db, "유예남음", minutes_ago=1)

        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)

        assert deleted_count == 0
        assert notifications.completed == []

    def test_no_notification_for_user_whose_deletion_failed(
        self, engine, monkeypatch, notifications
    ):
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)
        with Session(engine) as db:
            broken_id = _make_due_user(db, "삭제실패").user_id
            ok_id = _make_due_user(db, "삭제성공").user_id

        real_delete_account = account_deletion.delete_account

        def _flaky_delete_account(db, user):
            if user.user_id == broken_id:
                raise RuntimeError("의도적 실패(테스트)")
            return real_delete_account(db, user)

        monkeypatch.setattr(account_deletion, "delete_account", _flaky_delete_account)

        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)

        assert deleted_count == 1
        assert [args[0] for args in notifications.completed] == [ok_id]

    def test_user_is_deleted_even_if_discord_fails(self, engine, monkeypatch):
        _use_failing_discord(monkeypatch)
        monkeypatch.setattr(account_deletion, "ACCOUNT_DELETION_GRACE_MINUTES", 60)
        with Session(engine) as db:
            user_id = _make_due_user(db, "전송실패삭제").user_id

        with Session(engine) as db:
            deleted_count = account_deletion.sweep_due_account_deletions(db)

        assert deleted_count == 1
        with Session(engine) as db:
            assert db.get(user_model.User, user_id) is None
