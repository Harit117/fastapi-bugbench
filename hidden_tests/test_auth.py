import threading
from concurrent.futures import ThreadPoolExecutor

import httpx

from conftest import API_URL, uniq


def test_health_live(client):
    r = client.get("/health/live")
    assert r.status_code == 200


def test_health_ready(client):
    r = client.get("/health/ready")
    assert r.status_code == 200, r.text
    assert r.json()["checks"] == {"database": "ok", "redis": "ok"}


def test_register_and_login(client):
    username = uniq("u")
    r = client.post("/auth/register", json={"username": username, "password": "longpassword1"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["username"] == username and body["is_admin"] is False
    r = client.post("/auth/login", json={"username": username, "password": "longpassword1"})
    assert r.status_code == 200 and r.json()["access_token"]


def test_login_wrong_password_401(client, make_user):
    u = make_user()
    r = client.post("/auth/login", json={"username": u["username"], "password": "nope-nope-nope"})
    assert r.status_code == 401


def test_register_duplicate_username_409(client, make_user):
    u = make_user()
    r = client.post("/auth/register", json={"username": u["username"], "password": "anotherpass1"})
    assert r.status_code == 409, r.text


def test_concurrent_duplicate_signups(client):
    """Ten simultaneous signups for one username: exactly one wins, the rest get 409, never 500."""
    username, n = uniq("dup"), 10
    barrier = threading.Barrier(n)
    clients = [httpx.Client(base_url=API_URL, timeout=30) for _ in range(n)]
    try:
        for c in clients:
            c.get("/health/live")

        def signup(i):
            barrier.wait()
            return clients[i].post("/auth/register",
                                   json={"username": username, "password": f"password-{i}-xyz"}).status_code

        with ThreadPoolExecutor(max_workers=n) as pool:
            codes = list(pool.map(signup, range(n)))
    finally:
        for c in clients:
            c.close()
    assert codes.count(201) == 1, codes
    assert codes.count(409) == n - 1, codes


def test_register_short_password_422(client):
    r = client.post("/auth/register", json={"username": uniq("u"), "password": "short"})
    assert r.status_code == 422


def test_me_returns_profile(client, make_user):
    u = make_user()
    r = client.get("/users/me", headers=u["headers"])
    assert r.status_code == 200
    assert r.json()["id"] == u["id"] and r.json()["username"] == u["username"]


def test_me_requires_auth_401(client):
    assert client.get("/users/me").status_code == 401
