"""한 사용자의 로그인을 모든 기기에서 끊는다(토큰 유출·휴대폰 분실). 그 사용자는 다시 로그인하면 된다.

기본은 대상만 보여 주고, --apply를 붙여야 실행한다. 실행 방법은 deploy/oracle-prod/README.md "로그인 끊기".

    python scripts/revoke_user_tokens.py <user_id> [--apply]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from uuid import UUID

from sqlmodel import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.backend.models.user import User  # noqa: E402
from app.backend.services.token_revocation import revoke_all_tokens  # noqa: E402
from app.db.session import session_scope  # noqa: E402


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:2]}***@{domain}"


def run(db: Session, user_id: UUID, *, apply: bool) -> int:
    user = db.get(User, user_id)
    if user is None:
        print(f"사용자가 없습니다: {user_id}", file=sys.stderr)
        return 1
    print(f"대상: {user.user_id} | {mask_email(user.email)} | 가입 {user.created_at:%Y-%m-%d} (UTC)")
    if user.tokens_valid_after:
        print(f"이전에 끊은 기준 시각: {user.tokens_valid_after} (UTC)")
    if not apply:
        print("아직 끊지 않았습니다. 실행하려면 --apply를 붙이세요.")
        return 0
    revoked = revoke_all_tokens(db, user)
    print(f"끊었습니다. 기준 시각 {user.tokens_valid_after} (UTC), 폐기한 리프레시 토큰 {revoked}개")
    print("이미 열려 있는 감정대화는 그 사용자가 다음 말을 보낼 때 닫힙니다.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="한 사용자의 로그인을 모든 기기에서 끊는다")
    parser.add_argument("user_id", type=UUID)
    parser.add_argument("--apply", action="store_true", help="실제로 끊는다(없으면 대상만 표시)")
    args = parser.parse_args()
    with session_scope() as db:
        return run(db, args.user_id, apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
