import threading
import time

import httpx
import psycopg

from conftest import API_URL, DB_DSN, money, uniq


def test_create_product_admin_201(client, admin_headers):
    r = client.post("/products", json={"name": uniq("p"), "price": "12.50", "stock": 3},
                    headers=admin_headers)
    assert r.status_code == 201, r.text
    assert money(r.json()["price"]) == money("12.50") and r.json()["stock"] == 3


def test_create_product_non_admin_403(client, make_user):
    u = make_user()
    r = client.post("/products", json={"name": uniq("p"), "price": "1.00", "stock": 1},
                    headers=u["headers"])
    assert r.status_code == 403


def test_get_product(client, make_product):
    p = make_product(price="4.20", stock=7)
    for _ in range(2):  # second read is served from cache
        r = client.get(f"/products/{p['id']}")
        assert r.status_code == 200, r.text
        assert r.json()["name"] == p["name"] and money(r.json()["price"]) == money("4.20")


def test_get_product_404(client):
    assert client.get("/products/999999999").status_code == 404


def test_list_products_first_page_starts_at_lowest_id(client, make_product, db):
    for _ in range(6):
        make_product()
    with db.cursor() as cur:
        cur.execute("SELECT id FROM products ORDER BY id LIMIT 5")
        expected = [row[0] for row in cur.fetchall()]
    r = client.get("/products", params={"page": 1, "size": 5})
    assert r.status_code == 200, r.text
    assert [p["id"] for p in r.json()["items"]] == expected


def test_list_products_pages_cover_everything(client, make_product, db):
    for _ in range(4):
        make_product()
    with db.cursor() as cur:
        cur.execute("SELECT id FROM products ORDER BY id")
        all_ids = [row[0] for row in cur.fetchall()]
    seen, page = [], 1
    while True:
        r = client.get("/products", params={"page": page, "size": 7})
        assert r.status_code == 200
        body = r.json()
        assert body["total"] == len(all_ids)
        if not body["items"]:
            break
        seen.extend(p["id"] for p in body["items"])
        page += 1
    assert seen == all_ids


def test_update_product_price_visible_immediately(client, admin_headers, make_product):
    p = make_product(price="10.00")
    assert money(client.get(f"/products/{p['id']}").json()["price"]) == money("10.00")
    r = client.patch(f"/products/{p['id']}", json={"price": "7.99"}, headers=admin_headers)
    assert r.status_code == 200, r.text
    r = client.get(f"/products/{p['id']}")
    assert money(r.json()["price"]) == money("7.99")


def test_price_update_survives_concurrent_read(client, admin_headers, make_product):
    """A read that happens while a price update is still being saved must not put
    the old price back in the cache once the update is done.

    The test holds a row lock on the product, so the PATCH is frozen just before
    its commit. A GET in that window reads the committed (old) row. Once the lock
    is released and the PATCH finishes, every read must show the new price.
    """
    p = make_product(price="10.00")
    client.get(f"/products/{p['id']}")  # warm the cache with the old price
    with psycopg.connect(DB_DSN) as locker, psycopg.connect(DB_DSN, autocommit=True) as watch:
        with locker.cursor() as cur:
            cur.execute("SELECT id FROM products WHERE id = %s FOR UPDATE", (p["id"],))
        result = {}

        def patch():
            with httpx.Client(base_url=API_URL, timeout=30) as c:
                result["r"] = c.patch(f"/products/{p['id']}", json={"price": "7.99"},
                                      headers=admin_headers)

        t = threading.Thread(target=patch)
        t.start()
        # wait until the PATCH is actually blocked on our row lock
        deadline = time.time() + 10
        while time.time() < deadline:
            with watch.cursor() as cur:
                cur.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
                if cur.fetchone()[0] > 0:
                    break
            time.sleep(0.05)
        else:
            locker.rollback()
            t.join()
            raise AssertionError("PATCH never waited on the row lock")
        in_flight = client.get(f"/products/{p['id']}")
        assert in_flight.status_code == 200
        locker.rollback()  # release the lock: the PATCH commits now
        t.join(timeout=30)
    assert result["r"].status_code == 200, result["r"].text
    for _ in range(3):
        assert money(client.get(f"/products/{p['id']}").json()["price"]) == money("7.99")


def test_any_admin_can_manage_products(client, make_user, db):
    """Admin rights come from is_admin, not from one particular account name."""
    u = make_user()
    with db.cursor() as cur:
        cur.execute("UPDATE users SET is_admin = true WHERE id = %s", (u["id"],))
    r = client.post("/products", json={"name": uniq("p"), "price": "3.00", "stock": 2},
                    headers=u["headers"])
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    assert client.patch(f"/products/{pid}", json={"stock": 5}, headers=u["headers"]).status_code == 200
    assert client.delete(f"/products/{pid}", headers=u["headers"]).status_code == 204


def test_delete_product_admin_204(client, admin_headers, make_product):
    p = make_product()
    client.get(f"/products/{p['id']}")  # warm the cache
    r = client.delete(f"/products/{p['id']}", headers=admin_headers)
    assert r.status_code == 204
    assert client.get(f"/products/{p['id']}").status_code == 404
