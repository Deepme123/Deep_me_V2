"""감정대화 한 턴의 단계별 시간(#150). 대화 내용·노아 답·진행 메모는 담지 않는다(시간·횟수·종류만)."""
from __future__ import annotations

import time
from dataclasses import dataclass, field

NOT_REACHED = -1


@dataclass
class TurnTiming:
    """사용자 말을 받은 순간부터 잰다. 거치지 않은 단계는 -1로 남는다."""

    received: float = field(default_factory=time.perf_counter)
    user_count: int = 0
    outcome: str = "incomplete"  # ok | closed | 실패 사유(db_failed, stream_timeout …) | incomplete(끊김·취소)
    prep_ms: int = NOT_REACHED
    judge_ms: int = NOT_REACHED
    noa_ms: int = NOT_REACHED
    rewrite_ms: int = NOT_REACHED
    reply_ms: int = NOT_REACHED  # 받은 순간 → message_end 전송. 앱에서 답이 보이기까지의 시간
    commit_ms: int = NOT_REACHED
    total_ms: int = NOT_REACHED  # 받은 순간 → 턴 끝(message 전송, 종료 처리 전)
    rewritten: tuple[str, ...] = ()

    def since_received(self) -> int:
        return ms_since(self.received)


def ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def format_turn_timing(session_id: object, t: TurnTiming) -> str:
    return (
        f"WS turn timing | session_id={session_id} user_count={t.user_count} outcome={t.outcome} "
        f"reply_ms={t.reply_ms} total_ms={t.total_ms} prep_ms={t.prep_ms} judge_ms={t.judge_ms} "
        f"noa_ms={t.noa_ms} rewrite_ms={t.rewrite_ms} commit_ms={t.commit_ms} "
        f"rewritten={','.join(t.rewritten) or '-'}"
    )
