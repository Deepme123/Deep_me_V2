"""Discord 지표 명령용 집계. 기획·디자인이 Discord에서 서비스 지표를 볼 수 있게 한다.

사용자 대화·LLM 출력·분석 카드 본문 같은 텍스트 칼럼은 읽지 않는다. 개수·평균·분포만 돌려준다
(사용자 대화를 외부로 보내지 않는다는 원칙). 새 지표를 넣을 때도 텍스트 칼럼을 select하지 않는다.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func
from sqlmodel import Session, select

from app.analyze.models import AnalysisCard, SatisfactionRating
from app.backend.models.deletion_feedback import DeletionFeedback
from app.backend.models.user import User
from app.core.clock import utcnow
from app.core.models.emotion import EmotionSession, EmotionStep
from app.desire.models.need_card import UserNeedSelection

DEFAULT_DAYS = 7
MAX_DAYS = 90


def clamp_days(days: int | None) -> int:
    if days is None:
        return DEFAULT_DAYS
    return max(1, min(MAX_DAYS, int(days)))


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    days: int


def window(days: int | None, now: datetime | None = None) -> Window:
    d = clamp_days(days)
    end = now or utcnow()
    return Window(start=end - timedelta(days=d), end=end, days=d)


@dataclass(frozen=True)
class Summary:
    days: int
    signups: int
    sessions_started: int
    sessions_talked: int
    active_users: int
    sessions_ended: int
    cards: int
    avg_user_turns: float | None
    desire_selections: int
    ratings: int
    avg_rating: float | None
    deletion_requests: int


def _count(db: Session, stmt) -> int:
    return int(db.exec(stmt).one() or 0)


def summary(db: Session, w: Window) -> Summary:
    in_range = lambda col: (col >= w.start, col < w.end)  # noqa: E731

    signups = _count(db, select(func.count()).select_from(User).where(*in_range(User.created_at)))
    started = _count(
        db, select(func.count()).select_from(EmotionSession).where(*in_range(EmotionSession.started_at))
    )
    # 대화 화면을 열면 서버가 세션을 열고 인사하므로, 말 없이 닫은 세션은 대화로 보지 않는다.
    # 사용자가 한 번 이상 말한 세션(사용자 턴 수는 step_type만 센다. 본문 칼럼은 읽지 않는다)을
    # 말을 한 세션·종료 비율·세션당 턴이 함께 쓴다.
    turns_per_session = (
        select(EmotionStep.session_id, func.count().label("turns"))
        .join(EmotionSession, EmotionSession.session_id == EmotionStep.session_id)
        .where(EmotionStep.step_type == "user", *in_range(EmotionSession.started_at))
        .group_by(EmotionStep.session_id)
        .subquery()
    )
    talked = _count(db, select(func.count()).select_from(turns_per_session))
    ended = _count(
        db,
        select(func.count())
        .select_from(EmotionSession)
        .where(
            EmotionSession.session_id.in_(select(turns_per_session.c.session_id)),
            EmotionSession.ended_at.is_not(None),
        ),
    )
    avg_turns = db.exec(select(func.avg(turns_per_session.c.turns))).one()
    active_users = _count(
        db,
        select(func.count(func.distinct(EmotionSession.user_id)))
        .join(EmotionStep, EmotionStep.session_id == EmotionSession.session_id)
        .where(EmotionStep.step_type == "user", *in_range(EmotionSession.started_at)),
    )
    cards = _count(db, select(func.count()).select_from(AnalysisCard).where(*in_range(AnalysisCard.created_at)))
    selections = _count(
        db, select(func.count()).select_from(UserNeedSelection).where(*in_range(UserNeedSelection.created_at))
    )
    ratings_count = _count(
        db, select(func.count()).select_from(SatisfactionRating).where(*in_range(SatisfactionRating.updated_at))
    )
    avg_rating = db.exec(
        select(func.avg(SatisfactionRating.rating)).where(*in_range(SatisfactionRating.updated_at))
    ).one()
    # user 행은 유예 기간 뒤 삭제되므로, 삭제 후에도 남는 탈퇴 사유 행으로 센다(신청 1건당 1행).
    deletions = _count(
        db,
        select(func.count(func.distinct(DeletionFeedback.user_id))).where(*in_range(DeletionFeedback.created_at)),
    )
    return Summary(
        days=w.days,
        signups=signups,
        sessions_started=started,
        sessions_talked=talked,
        active_users=active_users,
        sessions_ended=ended,
        cards=cards,
        avg_user_turns=float(avg_turns) if avg_turns is not None else None,
        desire_selections=selections,
        ratings=ratings_count,
        avg_rating=float(avg_rating) if avg_rating is not None else None,
        deletion_requests=deletions,
    )


def desire_distribution(db: Session, w: Window) -> Counter[str]:
    rows = db.exec(
        select(UserNeedSelection.selected_codes).where(
            UserNeedSelection.created_at >= w.start, UserNeedSelection.created_at < w.end
        )
    ).all()
    return Counter(str(codes[0]) for codes in rows if codes)


def rating_distribution(db: Session, w: Window) -> Counter[int]:
    rows = db.exec(
        select(SatisfactionRating.rating, func.count())
        .where(SatisfactionRating.updated_at >= w.start, SatisfactionRating.updated_at < w.end)
        .group_by(SatisfactionRating.rating)
    ).all()
    return Counter({int(r): int(n) for r, n in rows})


# Discord에 등록하는 슬래시 명령. 이름은 라우터의 분기(`run_command`)와 같아야 한다.
_DAYS_OPTION = {
    "type": 4,  # INTEGER
    "name": "days",
    "description": f"최근 며칠(기본 {DEFAULT_DAYS}, 최대 {MAX_DAYS})",
    "required": False,
    "min_value": 1,
    "max_value": MAX_DAYS,
}
COMMANDS = [
    {"name": "metrics", "description": "서비스 지표 요약(가입·대화·완료율·만족도)", "options": [_DAYS_OPTION]},
    {"name": "desires", "description": "욕구 선택 분포", "options": [_DAYS_OPTION]},
    {"name": "satisfaction", "description": "만족도 별점 분포", "options": [_DAYS_OPTION]},
]


def _pct(part: int, whole: int) -> str:
    return f"{part / whole * 100:.0f}%" if whole else "-"


def _num(value: float | None, digits: int = 1) -> str:
    return f"{value:.{digits}f}" if value is not None else "-"


def format_summary(s: Summary, env_label: str) -> str:
    return "\n".join(
        [
            f"**[{env_label}] 최근 {s.days}일 지표**",
            "```",
            f"신규 가입          {s.signups}",
            f"열린 대화 세션     {s.sessions_started}",
            f"말을 한 세션       {s.sessions_talked} (열린 세션의 {_pct(s.sessions_talked, s.sessions_started)})",
            f"대화 종료 세션     {s.sessions_ended} (말을 한 세션의 {_pct(s.sessions_ended, s.sessions_talked)})",
            f"말을 한 사용자     {s.active_users}",
            f"분석 카드 생성     {s.cards}",
            f"세션당 사용자 턴   {_num(s.avg_user_turns)}",
            f"욕구 선택          {s.desire_selections}",
            f"만족도 응답        {s.ratings} (평균 {_num(s.avg_rating, 2)})",
            f"탈퇴 신청          {s.deletion_requests}",
            "```",
        ]
    )


def format_distribution(title: str, counts: Counter, env_label: str, days: int, order=None) -> str:
    total = sum(counts.values())
    keys = order if order is not None else [k for k, _ in counts.most_common()]
    lines = [f"**[{env_label}] 최근 {days}일 {title}** (총 {total})", "```"]
    if not total:
        lines.append("데이터 없음")
    for key in keys:
        n = counts.get(key, 0)
        bar = "█" * round(n / total * 20) if total else ""
        lines.append(f"{str(key):<10} {n:>4} {_pct(n, total):>4} {bar}")
    lines.append("```")
    return "\n".join(lines)
