import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.password_reset import PasswordResetToken
from app.models.user import User

RESET_TOKEN_MINUTES = 60
_COOLDOWN = timedelta(minutes=2)
_WINDOW = timedelta(hours=4)
_WINDOW_LIMIT = 5


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class PasswordResetService:
    def __init__(self, db: Session):
        self.db = db

    @staticmethod
    def _hash(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    def may_send(self, user: User) -> bool:
        """At most one email every two minutes and five in any four hours (persisted, so restarts don't reset it)."""
        now = datetime.now(timezone.utc)
        latest = self.db.scalar(select(func.max(PasswordResetToken.created_at)).where(PasswordResetToken.user_id == user.id))
        if latest is not None and _aware(latest) > now - _COOLDOWN:
            return False
        recent = self.db.scalar(select(func.count(PasswordResetToken.id)).where(
            PasswordResetToken.user_id == user.id, PasswordResetToken.created_at >= now - _WINDOW)) or 0
        return recent < _WINDOW_LIMIT

    def create(self, user: User) -> str:
        now = datetime.now(timezone.utc)
        # Only the newest link works.
        self.db.query(PasswordResetToken).filter(
            PasswordResetToken.user_id == user.id, PasswordResetToken.used_at.is_(None),
        ).update({PasswordResetToken.used_at: now}, synchronize_session=False)
        raw = secrets.token_urlsafe(32)
        self.db.add(PasswordResetToken(user_id=user.id, token_hash=self._hash(raw),
                                       expires_at=now + timedelta(minutes=RESET_TOKEN_MINUTES), created_at=now))
        self.db.flush()
        return raw

    def consume(self, raw: str) -> User | None:
        token = self.db.scalar(select(PasswordResetToken).where(
            PasswordResetToken.token_hash == self._hash(raw), PasswordResetToken.used_at.is_(None)).with_for_update())
        if token is None or _aware(token.expires_at) <= datetime.now(timezone.utc):
            return None
        user = self.db.get(User, token.user_id)
        if user is None or user.status != "active":
            return None
        token.used_at = datetime.now(timezone.utc)
        return user
