from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.database import get_db
from app.models import User
from app.schemas.auth import PreferencesIO, ProfileUpdate, UserOut
from app.services.user_service import PreferencesTooLarge, UserService

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user


@router.patch("/me", response_model=UserOut)
def update_me(body: ProfileUpdate, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return UserService(db).update_name(user, body.name)


@router.get("/me/preferences", response_model=PreferencesIO)
def get_preferences(user: User = Depends(current_user), db: Session = Depends(get_db)):
    return PreferencesIO(data=UserService(db).get_preferences(user))


@router.put("/me/preferences", response_model=PreferencesIO)
def put_preferences(body: PreferencesIO, user: User = Depends(current_user), db: Session = Depends(get_db)):
    try:
        return PreferencesIO(data=UserService(db).set_preferences(user, body.data))
    except PreferencesTooLarge:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Preferences are too large") from None
