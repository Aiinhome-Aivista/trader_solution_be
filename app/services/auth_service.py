import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import security
from app.core.config import get_settings
from app.core.database import utcnow
from app.models import RefreshToken, User
from app.repositories.user_repo import AuditRepository, TokenRepository, UserRepository


class AuthError(Exception):
    """Raised for any failed authentication. The message is safe to show to clients."""


class EmailTaken(Exception):
    pass


@dataclass
class Session_:
    user: User
    access_token: str
    expires_in: int
    refresh_token: str


class AuthService:
    def __init__(self, db: Session):
        self.db = db
        self.users = UserRepository(db)
        self.tokens = TokenRepository(db)
        self.audit = AuditRepository(db)

    # -- helpers ---------------------------------------------------------
    def _issue(self, user: User, family_id: str, ip: str | None, ua: str | None) -> Session_:
        raw, digest = security.new_refresh_token()
        self.tokens.add(
            RefreshToken(
                user_id=user.id,
                token_hash=digest,
                family_id=family_id,
                expires_at=utcnow() + timedelta(days=get_settings().refresh_token_days),
                ip=ip,
                user_agent=(ua or "")[:255] or None,
            )
        )
        access, ttl = security.create_access_token(user.id, user.role_names)
        return Session_(user=user, access_token=access, expires_in=ttl, refresh_token=raw)

    # -- use cases -------------------------------------------------------
    def register(self, email: str, name: str, password: str, ip: str | None, ua: str | None) -> Session_:
        email = email.lower()
        if self.users.get_by_email(email):
            raise EmailTaken
        user = User(email=email, name=name, password_hash=security.hash_password(password))
        user.roles = [self.users.role_by_name("user")]
        try:
            self.users.add(user)
        except IntegrityError:  # lost a race with a concurrent registration
            self.db.rollback()
            raise EmailTaken from None
        user.last_login_at = utcnow()
        self.audit.log("auth.register", user.id, ip)
        result = self._issue(user, str(uuid.uuid4()), ip, ua)
        self.db.commit()
        return result

    def login(self, email: str, password: str, ip: str | None, ua: str | None) -> Session_:
        user = self.users.get_by_email(email)
        # Always run one Argon2 verification so timing doesn't reveal whether the email exists.
        ok = security.verify_password(password, user.password_hash if user else security.DUMMY_HASH)
        if not user or not ok or not user.is_active:
            self.audit.log("auth.login_failed", user.id if user else None, ip, {"email": email.lower()[:255]})
            self.db.commit()
            raise AuthError("Invalid email or password")
        user.last_login_at = utcnow()
        self.audit.log("auth.login", user.id, ip)
        result = self._issue(user, str(uuid.uuid4()), ip, ua)
        self.db.commit()
        return result

    def refresh(self, raw_token: str, ip: str | None, ua: str | None) -> Session_:
        """Rotate: the presented token is revoked and replaced. Presenting an already-revoked
        token means it was stolen or replayed, so the whole family is revoked."""
        row = self.tokens.get_by_hash(security.hash_refresh_token(raw_token), lock=True)
        if row is None:
            raise AuthError("Invalid session")
        if row.revoked_at is not None:
            self.tokens.revoke_family(row.user_id, row.family_id)
            self.audit.log("auth.refresh_reuse_detected", row.user_id, ip, {"family": row.family_id})
            self.db.commit()
            raise AuthError("Invalid session")
        user = self.users.get(row.user_id)
        if row.expires_at <= utcnow() or user is None or not user.is_active:
            raise AuthError("Session expired")
        row.revoked_at = utcnow()
        result = self._issue(user, row.family_id, ip, ua)
        self.db.commit()
        return result

    def logout(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        row = self.tokens.get_by_hash(security.hash_refresh_token(raw_token))
        if row and row.revoked_at is None:
            self.tokens.revoke_family(row.user_id, row.family_id)
            self.audit.log("auth.logout", row.user_id)
            self.db.commit()
