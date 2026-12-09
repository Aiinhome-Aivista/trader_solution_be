import jwt
from sqlalchemy import text

from app.core.config import get_settings
from tests.conftest import auth, register


def test_register_returns_token_and_sets_httponly_cookie(client):
    r = register(client)
    assert r.status_code == 201
    body = r.json()
    assert body["user"]["email"] == "trader@example.com"
    assert body["user"]["roles"] == ["user"]
    assert "password" not in str(body)
    cookie = r.headers["set-cookie"].lower()
    assert "refresh_token=" in cookie and "httponly" in cookie and "path=/api/v1/auth" in cookie


def test_register_normalises_email_and_rejects_duplicates(client):
    assert register(client, email="Trader@Example.com").status_code == 201
    assert register(client, email="trader@example.com").status_code == 409


def test_register_validates_input(client):
    assert register(client, password="short").status_code == 422
    assert register(client, email="not-an-email").status_code == 422


def test_password_is_stored_hashed_with_argon2(client, engine_session):
    register(client)
    h = engine_session.execute(text("SELECT password_hash FROM users")).scalar_one()
    assert h.startswith("$argon2")


def test_login_success_and_wrong_password(client):
    register(client)
    client.cookies.clear()
    ok = client.post("/api/v1/auth/login", json={"email": "trader@example.com", "password": "correct-horse-1"})
    assert ok.status_code == 200
    bad = client.post("/api/v1/auth/login", json={"email": "trader@example.com", "password": "wrong-password"})
    unknown = client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "wrong-password"})
    assert bad.status_code == unknown.status_code == 401
    assert bad.json() == unknown.json()  # no account enumeration


def test_login_rate_limited(client):
    for _ in range(10):
        client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "nope-nope"})
    assert client.post("/api/v1/auth/login", json={"email": "x@example.com", "password": "nope-nope"}).status_code == 429


def test_me_requires_valid_token(client):
    assert client.get("/api/v1/users/me").status_code == 401
    assert client.get("/api/v1/users/me", headers=auth("garbage")).status_code == 401
    token = register(client).json()["access_token"]
    me = client.get("/api/v1/users/me", headers=auth(token))
    assert me.status_code == 200 and me.json()["email"] == "trader@example.com"


def test_expired_and_wrong_type_tokens_rejected(client):
    uid = register(client).json()["user"]["id"]
    key = get_settings().secret_key
    expired = jwt.encode({"sub": str(uid), "type": "access", "exp": 1}, key, algorithm="HS256")
    wrong_type = jwt.encode({"sub": str(uid), "type": "refresh", "exp": 9999999999}, key, algorithm="HS256")
    forged = jwt.encode({"sub": str(uid), "type": "access", "exp": 9999999999}, "x" * 40, algorithm="HS256")
    for t in (expired, wrong_type, forged):
        assert client.get("/api/v1/users/me", headers=auth(t)).status_code == 401


def test_refresh_rotates_token(client):
    register(client)
    old = client.cookies.get("refresh_token")
    r = client.post("/api/v1/auth/refresh")
    assert r.status_code == 200
    new = client.cookies.get("refresh_token")
    assert new and new != old
    assert client.get("/api/v1/users/me", headers=auth(r.json()["access_token"])).status_code == 200


def test_refresh_reuse_revokes_whole_family(client):
    register(client)
    stolen = client.cookies.get("refresh_token")
    assert client.post("/api/v1/auth/refresh").status_code == 200  # legitimate rotation
    legit = client.cookies.get("refresh_token")

    client.cookies.clear()
    client.cookies.set("refresh_token", stolen, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").status_code == 401  # replay detected

    client.cookies.clear()
    client.cookies.set("refresh_token", legit, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").status_code == 401  # family is dead


def test_refresh_without_cookie(client):
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_logout_revokes_session(client):
    register(client)
    token = client.cookies.get("refresh_token")
    assert client.post("/api/v1/auth/logout").status_code == 204
    client.cookies.set("refresh_token", token, path="/api/v1/auth")
    assert client.post("/api/v1/auth/refresh").status_code == 401


def test_refresh_token_stored_only_as_hash(client, engine_session):
    register(client)
    raw = client.cookies.get("refresh_token")
    stored = engine_session.execute(text("SELECT token_hash FROM refresh_tokens")).scalar_one()
    assert stored != raw and len(stored) == 64


def test_audit_log_records_events(client, engine_session):
    register(client)
    client.post("/api/v1/auth/login", json={"email": "trader@example.com", "password": "bad-password"})
    actions = {r[0] for r in engine_session.execute(text("SELECT action FROM audit_logs"))}
    assert {"auth.register", "auth.login_failed"} <= actions


def test_deactivated_user_cannot_use_token_or_login(client, engine_session):
    token = register(client).json()["access_token"]
    engine_session.execute(text("UPDATE users SET is_active = 0"))
    engine_session.commit()
    assert client.get("/api/v1/users/me", headers=auth(token)).status_code == 401
    r = client.post("/api/v1/auth/login", json={"email": "trader@example.com", "password": "correct-horse-1"})
    assert r.status_code == 401
