"""세션 대화로 분석 카드를 만들어 저장하는 서비스(card_store). 세션 종료 뒤 WS 후처리가 부른다.

예전에는 카드 생성 REST 경로(cards/auto-from-session)로 검증했는데, 그 경로를 지우면서 서비스 함수를 직접 부른다(#176).
"""

import os
import warnings

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://user:pass@localhost/testdb")
os.environ.setdefault("JWT_SECRET_KEY", "test-cards-secret")

import pytest
from fastapi import HTTPException
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.analyze import models as m
from app.analyze import schemas as sc
from app.analyze.services import card_store
from app.backend.models.user import User
from app.backend.services.convo_flow import default_flow_state
from app.backend.services.ws_session_service import mark_session_risk, save_flow_state
from app.core.models.emotion import EmotionSession, EmotionStep


@pytest.fixture
def db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        yield session


def _session_with_steps(db, steps):
    user = User(name="tester", email="tester@example.com")
    db.add(user)
    db.commit()
    sess = EmotionSession(user_id=user.user_id)
    db.add(sess)
    db.commit()
    for order, (step_type, user_input, gpt_response) in enumerate(steps, start=1):
        db.add(
            EmotionStep(
                session_id=sess.session_id,
                step_order=order,
                step_type=step_type,
                user_input=user_input,
                gpt_response=gpt_response,
            )
        )
    db.commit()
    return sess.session_id


def _generate(db, session_id):
    turns = card_store.load_session_conversation_turns(db, session_id)
    return card_store.analyze_and_store_card(db=db, session_id=session_id, turns=turns)


DIALOGUE = [
    ("user", "요즘 계속 불안해요", ""),
    ("assistant", "", "어떤 순간에 가장 크게 느껴지나요?"),
]


def test_creates_card_and_fills_session_summary(db, monkeypatch):
    session_id = _session_with_steps(db, DIALOGUE)
    captured = {}

    def fake_analyze(*, turns, title_hint):
        captured["turns"] = turns
        return sc.CardCreate(
            summary="불안 패턴 요약",
            situation="회의 전",
            core_emotions=[sc.EmotionEntry(primary="불안", sub=["초조"])],
            thoughts=[sc.ThoughtEntry(primary="불안", quote="계속 불안해요", thoughts=["같은 걱정을 반복함"])],
        )

    monkeypatch.setattr(card_store, "analyze_dialogue_to_card", fake_analyze)

    card = _generate(db, session_id)

    assert card.session_id == session_id
    assert card.summary == "불안 패턴 요약"
    assert [(t.role, t.text) for t in captured["turns"]] == [
        ("user", "요즘 계속 불안해요"),
        ("assistant", "어떤 순간에 가장 크게 느껴지나요?"),
    ]
    assert len(db.exec(select(m.AnalysisCard)).all()) == 1
    sess = db.get(EmotionSession, session_id)
    assert (sess.emotion_label, sess.topic, sess.trigger_summary) == ("불안", "불안 패턴 요약", "회의 전")


@pytest.mark.parametrize(
    "said, flow_state, expected",
    [
        ("요즘 계속 불안해", None, (False, None)),
        ("요즘 계속 불안해", {"risk": False}, (False, None)),
        ("잠들고 안 깼으면", {"risk": True}, (True, "MEDIUM")),
        ("사라지고 싶어", None, (True, "MEDIUM")),
    ],
)
def test_risk_comes_from_judge_and_user_words_not_card_text(db, monkeypatch, said, flow_state, expected):
    session_id = _session_with_steps(db, [("user", said, ""), ("assistant", "", "자살예방상담전화 109가 있어")])
    sess = db.get(EmotionSession, session_id)
    sess.flow_state = flow_state
    db.add(sess)
    db.commit()
    monkeypatch.setattr(
        card_store, "analyze_dialogue_to_card", lambda **_kwargs: sc.CardCreate(summary="우울하고 힘들어 포기했어")
    )

    card = _generate(db, session_id)

    assert (card.risk_flag, card.risk_level) == expected


def test_risk_mark_survives_later_flow_state_saves(db, monkeypatch):
    session_id = _session_with_steps(db, DIALOGUE)
    save_flow_state(db, session_id, {"flow": "자유", "care_over": 1})
    mark_session_risk(db, session_id)
    assert db.get(EmotionSession, session_id).flow_state == {"flow": "자유", "risk": True, "care_over": 0}
    save_flow_state(db, session_id, default_flow_state())  # 상태를 못 읽어 기본값으로 저장하는 턴
    monkeypatch.setattr(card_store, "analyze_dialogue_to_card", lambda **_kwargs: sc.CardCreate(summary="요약"))

    card = _generate(db, session_id)

    assert (card.risk_flag, card.risk_level) == (True, "MEDIUM")
    assert db.get(EmotionSession, session_id).flow_state == {**default_flow_state(), "risk": True}


def test_empty_or_non_dialogue_session_raises_400_without_llm(db, monkeypatch):
    session_id = _session_with_steps(db, [("activity", "", "")])

    def fail_if_called(**_kwargs):
        raise AssertionError("빈 대화에는 LLM을 부르지 않아야 한다")

    monkeypatch.setattr(card_store, "analyze_dialogue_to_card", fail_if_called)

    with pytest.raises(HTTPException) as exc:
        _generate(db, session_id)

    assert (exc.value.status_code, exc.value.detail) == (400, "conversation history is empty")
    assert db.exec(select(m.AnalysisCard)).all() == []


def test_empty_generated_card_raises_502_and_stores_nothing(db, monkeypatch):
    session_id = _session_with_steps(db, DIALOGUE)
    monkeypatch.setattr(card_store, "analyze_dialogue_to_card", lambda **_kwargs: sc.CardCreate())

    with pytest.raises(HTTPException) as exc:
        _generate(db, session_id)

    assert (exc.value.status_code, exc.value.detail) == (502, "card generation failed")
    assert db.exec(select(m.AnalysisCard)).all() == []


def test_second_card_for_same_session_raises_409(db, monkeypatch):
    session_id = _session_with_steps(db, DIALOGUE)
    monkeypatch.setattr(
        card_store, "analyze_dialogue_to_card", lambda **_kwargs: sc.CardCreate(summary="요약")
    )

    _generate(db, session_id)
    with pytest.raises(HTTPException) as exc:
        _generate(db, session_id)

    assert (exc.value.status_code, exc.value.detail) == (409, "card already exists for this session")
    assert len(db.exec(select(m.AnalysisCard)).all()) == 1


def test_transcript_keeps_dialogue_turns_and_drops_marker_steps(db):
    session_id = _session_with_steps(
        db,
        [
            ("user", "The team meeting made me anxious.", ""),
            ("assistant", "", "What thought showed up right away?"),
            ("activity_suggest", "activity marker should never appear", "activity response should never appear"),
            ("cancel_close", "cancel_close marker should never appear", "cancel_close response should never appear"),
            ("user", "My chest got tight.", ""),
            ("assistant", "", "You noticed body tension."),
        ],
    )

    turns = card_store.load_session_conversation_turns(db, session_id)

    assert [(t.role, t.speaker, t.text) for t in turns] == [
        ("user", "USER", "The team meeting made me anxious."),
        ("assistant", "NOA", "What thought showed up right away?"),
        ("user", "USER", "My chest got tight."),
        ("assistant", "NOA", "You noticed body tension."),
    ]


def test_full_card_dumps_without_serializer_warning(db):
    """직렬화 경고에는 카드 내용이 함께 찍혀 서버 로그에 남는다(#209)."""
    session_id = _session_with_steps(db, DIALOGUE)
    payload = sc.CardCreate(
        summary="요약",
        core_emotions=[sc.EmotionEntry(primary="불안", sub=["초조"])],
        situation="회의 전",
        situation_steps=[sc.SituationStep(title="회의", description="발표를 앞둠")],
        physical_reactions=[sc.PhysicalReactionItem(title="두근거림", description="가슴이 뜀", primary="불안")],
        behavior_patterns=[sc.BehaviorPattern(title="미루기", items=["준비를 미룸"], primary="불안")],
        coping_actions=["산책"],
        tags=["회의"],
        insight="통찰",
        thoughts=[sc.ThoughtEntry(primary="불안", thoughts=["실수할 것 같음"])],
    )
    assert all(value for value in payload.model_dump().values())
    card_store.store_card(db=db, session_id=session_id, payload=payload, turns=[])
    db.expire_all()
    card = db.exec(select(m.AnalysisCard)).one()

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert card_store.card_has_meaningful_content(card)
    assert card.physical_reactions == [{"title": "두근거림", "description": "가슴이 뜀", "primary": "불안"}]
