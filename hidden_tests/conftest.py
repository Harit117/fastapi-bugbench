"""Hidden end-to-end tests. Never mounted into the agent's sandbox.

They talk to the *deployed* stack: HTTP against the API container and SQL
against the Postgres container. Required env vars (set by the grader):
  BB_API_URL, BB_DB_DSN, BB_JWT_SECRET
"""
import os
import uuid
from decimal import Decimal

import httpx
import psycopg
import pytest

API_URL = os.environ.get("BB_API_URL", "http://127.0.0.1:8000")
DB_DSN = os.environ.get("BB_DB_DSN", "postgresql://shop:shop@127.0.0.1:5432/shop")
JWT_SECRET = os.environ.get("BB_JWT_SECRET", "bugbench-secret")
ADMIN = ("admin", "admin-pass-123")


def uniq(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


@pytest.fixture(scope="session")
def client():
    with httpx.Client(base_url=API_URL, timeout=20) as c:
        yield c


@pytest.fixture(scope="session")
def db():
    with psycopg.connect(DB_DSN, autocommit=True) as conn:
        yield conn


@pytest.fixture(scope="session")
def admin_headers(client):
    r = client.post("/auth/login", json={"username": ADMIN[0], "password": ADMIN[1]})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


@pytest.fixture
def make_user(client):
    def _make():
        username = uniq("u")
        password = "pw-" + uuid.uuid4().hex
        r = client.post("/auth/register", json={"username": username, "password": password})
        assert r.status_code == 201, r.text
        user_id = r.json()["id"]
        r = client.post("/auth/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
        return {"id": user_id, "username": username, "password": password, "headers": headers}

    return _make


@pytest.fixture
def make_product(client, admin_headers):
    def _make(price="10.00", stock=10, name=None):
        r = client.post(
            "/products",
            json={"name": name or uniq("p"), "price": price, "stock": stock},
            headers=admin_headers,
        )
        assert r.status_code == 201, r.text
        return r.json()

    return _make


def db_stock(db, product_id: int) -> int:
    with db.cursor() as cur:
        cur.execute("SELECT stock FROM products WHERE id = %s", (product_id,))
        row = cur.fetchone()
    return row[0]
