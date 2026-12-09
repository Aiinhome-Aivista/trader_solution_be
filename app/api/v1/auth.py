from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.database import get_db
from app.core.ratelimit import rate_limit
from app.schemas.auth import LoginIn, RegisterIn, TokenOut, UserOut
from app.services.auth_service import AuthError, AuthService, EmailTaken, Session_

router = APIRouter(prefix="/auth", tags=["auth"])

COOKIE = "refresh_token"
COOKIE_PATH = "/api/v1/auth"


def _respond(response: Response, s: Session_) -> TokenOut:
    cfg = get_settings()
    response.set_cookie(
        COOKIE, s.refresh_token,
        max_age=cfg.refresh_token_days * 86400,
        httponly=True, secure=cfg.is_production, samesite="lax", path=COOKIE_PATH,
    )
    return TokenOut(access_token=s.access_token, expires_in=s.expires_in, user=UserOut.model_validate(s.user))


def _client(request: Request) -> tuple[str | None, str | None]:
    return (request.client.host if request.client else None), request.headers.get("user-agent")


@router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED,
             dependencies=[Depends(rate_limit("register", 10, 3600))])
def register(body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip, ua = _client(request)
    try:
        s = AuthService(db).register(body.email, body.name, body.password, ip, ua)
    except EmailTaken:
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists") from None
    return _respond(response, s)


@router.post("/login", response_model=TokenOut, dependencies=[Depends(rate_limit("login", 10, 60))])
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    ip, ua = _client(request)
    try:
        s = AuthService(db).login(body.email, body.password, ip, ua)
    except AuthError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e)) from None
    return _respond(response, s)


@router.post("/refresh", response_model=TokenOut, dependencies=[Depends(rate_limit("refresh", 60, 60))])
def refresh(
    request: Request, response: Response,
    refresh_token: str | None = Cookie(default=None), db: Session = Depends(get_db),
):
    if not refresh_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No session")
    ip, ua = _client(request)
    try:
        s = AuthService(db).refresh(refresh_token, ip, ua)
    except AuthError as e:
        response.delete_cookie(COOKIE, path=COOKIE_PATH)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(e)) from None
    return _respond(response, s)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(response: Response, refresh_token: str | None = Cookie(default=None), db: Session = Depends(get_db)):
    AuthService(db).logout(refresh_token)
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response
