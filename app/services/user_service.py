from sqlalchemy.orm import Session

from app.models import User
from app.repositories.user_repo import UserRepository

MAX_PREFS_BYTES = 16_000


class PreferencesTooLarge(Exception):
    pass


class UserService:
    def __init__(self, db: Session):
        self.db = db
        self.users = UserRepository(db)

    def update_name(self, user: User, name: str) -> User:
        user.name = name.strip()
        self.db.commit()
        return user

    def get_preferences(self, user: User) -> dict:
        pref = self.users.get_preferences(user.id)
        return pref.data if pref else {}

    def set_preferences(self, user: User, data: dict) -> dict:
        import json

        if len(json.dumps(data)) > MAX_PREFS_BYTES:
            raise PreferencesTooLarge
        self.users.save_preferences(user.id, data)
        self.db.commit()
        return data
