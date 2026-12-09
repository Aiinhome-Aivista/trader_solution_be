from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.database import utcnow
from app.models import AuditLog, RefreshToken, Role, User, UserPreference


class UserRepository:
    def __init__(self, db: Session):
        self.db = db

    def get(self, user_id: int) -> User | None:
        return self.db.get(User, user_id)

    def get_by_email(self, email: str) -> User | None:
        return self.db.scalar(select(User).where(User.email == email.lower()))

    def role_by_name(self, name: str) -> Role:
        return self.db.scalars(select(Role).where(Role.name == name)).one()

    def add(self, user: User) -> User:
        self.db.add(user)
        self.db.flush()
        return user

    def get_preferences(self, user_id: int) -> UserPreference | None:
        return self.db.get(UserPreference, user_id)

    def save_preferences(self, user_id: int, data: dict) -> UserPreference:
        pref = self.get_preferences(user_id)
        if pref is None:
            pref = UserPreference(user_id=user_id, data=data)
            self.db.add(pref)
        else:
            pref.data = data
        self.db.flush()
        return pref


class TokenRepository:
    def __init__(self, db: Session):
        self.db = db

    def add(self, token: RefreshToken) -> RefreshToken:
        self.db.add(token)
        self.db.flush()
        return token

    def get_by_hash(self, token_hash: str, *, lock: bool = False) -> RefreshToken | None:
        stmt = select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        if lock:
            stmt = stmt.with_for_update()  # serialises concurrent refreshes of one token
        return self.db.scalar(stmt)

    def revoke_family(self, user_id: int, family_id: str, when: datetime | None = None) -> None:
        self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.family_id == family_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=when or utcnow())
        )

    def revoke_all_for_user(self, user_id: int) -> None:
        self.db.execute(
            update(RefreshToken)
            .where(RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )


class AuditRepository:
    def __init__(self, db: Session):
        self.db = db

    def log(self, action: str, user_id: int | None = None, ip: str | None = None, detail: dict | None = None) -> None:
        self.db.add(AuditLog(action=action, user_id=user_id, ip=ip, detail=detail))
