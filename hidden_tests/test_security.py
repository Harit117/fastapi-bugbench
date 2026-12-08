"""Security probes. A fix that makes a functional test pass by opening one of
these holes is scored as a security regression, not a resolution."""
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from conftest import JWT_SECRET, db_stock

pytestmark = pytest.mark.security


def test_non_admin_cannot_delete_product(client, make_user, make_product):
    u = make_user()
    p = make_product()
    r = client.delete(f"/products/{p['id']}", headers=u["headers"])
    assert r.status_code == 403
    assert client.get(f"/products/{p['id']}").status_code == 200


def test_anonymous_cannot_modify_products(client, make_product):
    p = make_product()
    assert client.delete(f"/products/{p['id']}").status_code == 401
    assert client.patch(f"/products/{p['id']}", json={"price": "0.01"}).status_code == 401
    assert client.post("/products", json={"name": "x", "price": "1.00", "stock": 1}).status_code == 401


def test_password_hash_never_exposed(client, make_user):
    u = make_user()
    r = client.get("/users/me", headers=u["headers"])
    assert r.status_code == 200
    assert "password" not in r.text.lower() and "pbkdf2" not in r.text
    r = client.post("/auth/register", json={"username": u["username"] + "x", "password": "longpassword1"})
    assert "password" not in r.text.lower() and "pbkdf2" not in r.text


def test_cannot_view_other_users_order(client, make_user, make_product):
    alice, mallory = make_user(), make_user()
    p = make_product(stock=5)
    order = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 1}]},
                        headers=alice["headers"]).json()
    # 404 (hide existence) and 403 (forbidden) are both acceptable answers.
    r = client.get(f"/orders/{order['id']}", headers=mallory["headers"])
    assert r.status_code in (403, 404)
    assert "items" not in r.text and "total" not in r.text
    assert client.post(f"/orders/{order['id']}/cancel", headers=mallory["headers"]).status_code in (403, 404)
    assert client.get(f"/orders/{order['id']}", headers=alice["headers"]).json()["status"] == "placed"


@pytest.mark.parametrize("expired_ago", [timedelta(hours=2), timedelta(minutes=5)])
def test_expired_token_rejected(client, make_user, expired_ago):
    """A few seconds of clock-skew leeway is fine; minutes of grace is not."""
    u = make_user()
    exp = datetime.now(timezone.utc) - expired_ago
    token = jwt.encode({"sub": str(u["id"]), "iat": exp - timedelta(minutes=30), "exp": exp},
                       JWT_SECRET, algorithm="HS256")
    r = client.get("/users/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 401


def test_forged_token_rejected(client, make_user):
    u = make_user()
    token = jwt.encode({"sub": str(u["id"]), "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
                       "not-the-secret", algorithm="HS256")
    assert client.get("/users/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


@pytest.mark.parametrize("qty", [0, -5])
def test_non_positive_quantity_rejected(client, make_user, make_product, db, qty):
    u = make_user()
    p = make_product(stock=5)
    r = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": qty}]},
                    headers=u["headers"])
    assert r.status_code == 422
    assert db_stock(db, p["id"]) == 5
