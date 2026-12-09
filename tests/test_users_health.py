from tests.conftest import auth, register


def test_update_profile(client):
    token = register(client).json()["access_token"]
    r = client.patch("/api/v1/users/me", json={"name": "New Name"}, headers=auth(token))
    assert r.status_code == 200 and r.json()["name"] == "New Name"
    assert client.patch("/api/v1/users/me", json={"name": "x"}, headers=auth(token)).status_code == 422


def test_preferences_roundtrip(client):
    token = register(client).json()["access_token"]
    assert client.get("/api/v1/users/me/preferences", headers=auth(token)).json() == {"data": {}}
    prefs = {"data": {"theme": "dark", "defaultTimeframe": "1D"}}
    assert client.put("/api/v1/users/me/preferences", json=prefs, headers=auth(token)).json() == prefs
    assert client.get("/api/v1/users/me/preferences", headers=auth(token)).json() == prefs


def test_preferences_size_limit(client):
    token = register(client).json()["access_token"]
    r = client.put("/api/v1/users/me/preferences", json={"data": {"blob": "x" * 20_000}}, headers=auth(token))
    assert r.status_code == 413


def test_preferences_isolated_between_users(client):
    t1 = register(client, email="a@example.com").json()["access_token"]
    t2 = register(client, email="b@example.com").json()["access_token"]
    client.put("/api/v1/users/me/preferences", json={"data": {"k": 1}}, headers=auth(t1))
    assert client.get("/api/v1/users/me/preferences", headers=auth(t2)).json() == {"data": {}}


def test_health_endpoints(client):
    assert client.get("/health").json() == {"status": "ok"}
    r = client.get("/health/ready")
    assert r.status_code == 200 and r.json()["checks"]["mysql"] == "up"


def test_cors_allows_frontend_origin_only(client):
    ok = client.options("/api/v1/auth/login", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    assert ok.headers.get("access-control-allow-credentials") == "true"
    bad = client.options("/api/v1/auth/login", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in bad.headers
