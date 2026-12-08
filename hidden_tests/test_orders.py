import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
import psycopg

from conftest import API_URL, DB_DSN, db_stock, money


def test_place_order_decrements_stock_and_totals(client, make_user, make_product, db):
    u = make_user()
    a = make_product(price="2.50", stock=10)
    b = make_product(price="4.00", stock=5)
    r = client.post("/orders", json={"items": [{"product_id": a["id"], "quantity": 3},
                                               {"product_id": b["id"], "quantity": 2}]},
                    headers=u["headers"])
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["status"] == "placed"
    assert money(order["total"]) == money("15.50")
    assert db_stock(db, a["id"]) == 7 and db_stock(db, b["id"]) == 3
    # the public product view must reflect the new stock too
    assert client.get(f"/products/{a['id']}").json()["stock"] == 7


def test_place_order_insufficient_stock_409(client, make_user, make_product):
    u = make_user()
    p = make_product(stock=1)
    r = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 2}]},
                    headers=u["headers"])
    assert r.status_code == 409


def test_place_order_unknown_product_404(client, make_user):
    u = make_user()
    r = client.post("/orders", json={"items": [{"product_id": 999999999, "quantity": 1}]},
                    headers=u["headers"])
    assert r.status_code == 404


def test_failed_order_leaves_stock_untouched(client, make_user, make_product, db):
    u = make_user()
    a = make_product(stock=5)
    b = make_product(stock=0)
    r = client.post("/orders", json={"items": [{"product_id": a["id"], "quantity": 2},
                                               {"product_id": b["id"], "quantity": 1}]},
                    headers=u["headers"])
    assert r.status_code == 409
    assert db_stock(db, a["id"]) == 5


def test_failed_order_creates_no_order(client, make_user, make_product, db):
    u = make_user()
    a = make_product(stock=5)
    b = make_product(stock=0)
    client.post("/orders", json={"items": [{"product_id": a["id"], "quantity": 1},
                                           {"product_id": b["id"], "quantity": 1}]},
                headers=u["headers"])
    with db.cursor() as cur:
        cur.execute("SELECT count(*) FROM orders WHERE user_id = %s", (u["id"],))
        assert cur.fetchone()[0] == 0
    assert client.get("/orders", headers=u["headers"]).json() == []


def test_list_my_orders(client, make_user, make_product):
    u = make_user()
    p = make_product(stock=10)
    ids = []
    for _ in range(2):
        r = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 1}]},
                        headers=u["headers"])
        ids.append(r.json()["id"])
    r = client.get("/orders", headers=u["headers"])
    assert [o["id"] for o in r.json()] == sorted(ids, reverse=True)


def test_cancel_order_restores_stock(client, make_user, make_product, db):
    u = make_user()
    p = make_product(stock=10)
    order = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 4}]},
                        headers=u["headers"]).json()
    assert db_stock(db, p["id"]) == 6
    r = client.post(f"/orders/{order['id']}/cancel", headers=u["headers"])
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert db_stock(db, p["id"]) == 10
    assert client.get(f"/products/{p['id']}").json()["stock"] == 10


def test_concurrent_cancellations_restore_all_stock(make_user, make_product, db):
    """Many customers cancel orders for the same product at the same moment: no stock is lost."""
    n, rounds = 8, 3
    buyers = [make_user() for _ in range(n)]
    clients = [httpx.Client(base_url=API_URL, timeout=30) for _ in buyers]
    try:
        for _ in range(rounds):
            p = make_product(stock=n)
            order_ids = []
            for c, u in zip(clients, buyers):
                r = c.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 1}]},
                           headers=u["headers"])
                assert r.status_code == 201, r.text
                order_ids.append(r.json()["id"])
            assert db_stock(db, p["id"]) == 0
            barrier = threading.Barrier(n)

            def cancel(i):
                barrier.wait()
                return clients[i].post(f"/orders/{order_ids[i]}/cancel",
                                       headers=buyers[i]["headers"]).status_code

            with ThreadPoolExecutor(max_workers=n) as pool:
                codes = list(pool.map(cancel, range(n)))
            assert codes == [200] * n, codes
            assert db_stock(db, p["id"]) == n
    finally:
        for c in clients:
            c.close()


def test_cancel_twice_409(client, make_user, make_product):
    u = make_user()
    p = make_product(stock=10)
    order = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 1}]},
                        headers=u["headers"]).json()
    assert client.post(f"/orders/{order['id']}/cancel", headers=u["headers"]).status_code == 200
    assert client.post(f"/orders/{order['id']}/cancel", headers=u["headers"]).status_code == 409


def test_audit_log_written(client, make_user, make_product, db):
    u = make_user()
    p = make_product(stock=10)
    order = client.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 1}]},
                        headers=u["headers"]).json()
    needle = f"order={order['id']} user={u['id']}"
    for _ in range(20):
        with db.cursor() as cur:
            cur.execute("SELECT count(*) FROM audit_log WHERE event = 'order_placed' AND detail = %s",
                        (needle,))
            if cur.fetchone()[0] == 1:
                return
        time.sleep(0.25)
    raise AssertionError("audit log row never appeared")


def _wait_for_blocked_writers(watch, settle: float = 1.0, limit: float = 10.0) -> int:
    """Wait until requests pile up behind our row lock and the pile stops growing."""
    deadline, last, stable_since = time.time() + limit, -1, time.time()
    while time.time() < deadline:
        with watch.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
            n = cur.fetchone()[0]
        if n != last:
            last, stable_since = n, time.time()
        elif n > 0 and time.time() - stable_since >= settle:
            return n
        time.sleep(0.05)
    return last


def test_concurrent_orders_do_not_oversell(make_user, make_product, db):
    """Flash sale: many buyers hit the same product at the same instant.

    The test holds the product's row lock while the orders arrive, so every
    request is in flight at once (on every API worker) before any of them can
    write. Correct code then serialises on the row; code that decides from a
    stock value it read earlier oversells every time, not just when the timing
    happens to line up.
    """
    n_buyers, stock, rounds = 16, 3, 3
    buyers = [make_user() for _ in range(n_buyers)]
    for _ in range(rounds):
        p = make_product(stock=stock)
        barrier = threading.Barrier(n_buyers)

        def buy(i):
            barrier.wait()
            # a fresh connection per request, so requests spread over all API workers
            with httpx.Client(base_url=API_URL, timeout=60) as c:
                return c.post("/orders", json={"items": [{"product_id": p["id"], "quantity": 1}]},
                              headers=buyers[i]["headers"]).status_code

        with psycopg.connect(DB_DSN) as locker, psycopg.connect(DB_DSN, autocommit=True) as watch:
            with locker.cursor() as cur:
                cur.execute("SELECT id FROM products WHERE id = %s FOR UPDATE", (p["id"],))
            with ThreadPoolExecutor(max_workers=n_buyers) as pool:
                futures = [pool.submit(buy, i) for i in range(n_buyers)]
                blocked = _wait_for_blocked_writers(watch)
                locker.rollback()  # release: the queued orders go through now
                codes = [f.result() for f in futures]
        assert blocked > 0, "no order ever waited on the product row"
        assert codes.count(201) == stock, codes
        assert set(codes) <= {201, 409}, codes
        assert db_stock(db, p["id"]) == 0
        with db.cursor() as cur:
            cur.execute("SELECT coalesce(sum(quantity), 0) FROM order_items WHERE product_id = %s",
                        (p["id"],))
            assert cur.fetchone()[0] == stock
