"""Recording how many shares or fund units an investment bought, and at what price.

The money figure stays the cash that moved: quantity and price are extra facts
about the row, so nothing that reads `amount` may change. What these pin down is
that they round-trip, that a partly-recorded holding never reports a made-up
quantity, and that a recorded quantity beats the NAV estimate for fund units.
"""
import pytest
from fastapi.testclient import TestClient

from backend import db, nav_sync


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def trade(client, amount, day="2026-10-05", direction="debit", category="Stocks",
          instrument="ACME LTD", **extra):
    body = {"amount": amount, "direction": direction, "txn_date": day,
            "counterparty": "BROKER", "category": category, "instrument": instrument}
    body.update(extra)
    return client.post("/api/transactions", json=body)


def holding(client, instrument="ACME LTD"):
    stats = client.get("/api/stats?month=2026-10").json()
    return next(h for h in stats["investments"]["holdings"] if h["instrument"] == instrument)


def test_quantity_and_price_are_stored_and_the_amount_is_untouched(client):
    created = trade(client, 10120.0, quantity=7, price=1445.0).json()
    assert created["quantity"] == 7
    assert created["price"] == 1445.0
    assert created["amount"] == 10120.0        # 10115 for the shares + 5 of charges


def test_they_can_be_edited_and_cleared(client):
    txn = trade(client, 1000.0, quantity=2, price=500.0).json()
    edited = client.patch(f"/api/transactions/{txn['id']}",
                          json={"quantity": 4, "price": 250.0}).json()
    assert (edited["quantity"], edited["price"]) == (4, 250.0)
    cleared = client.patch(f"/api/transactions/{txn['id']}",
                           json={"quantity": None, "price": None}).json()
    assert cleared["quantity"] is None and cleared["price"] is None


def test_a_zero_or_negative_quantity_is_rejected(client):
    assert trade(client, 100.0, quantity=0).status_code == 400
    assert trade(client, 100.0, quantity=-3).status_code == 400
    assert trade(client, 100.0, quantity=1, price=-1).status_code == 400


def test_they_only_apply_to_an_investment_category(client):
    assert trade(client, 100.0, category="Groceries", quantity=2, price=50.0).status_code == 400
    txn = trade(client, 100.0).json()
    response = client.patch(f"/api/transactions/{txn['id']}",
                            json={"category": "Groceries", "quantity": 2})
    assert response.status_code == 400


def test_a_holding_reports_shares_held_and_average_price(client):
    trade(client, 1000.0, "2026-10-01", quantity=10, price=100.0)
    trade(client, 1200.0, "2026-10-02", quantity=10, price=120.0)
    row = holding(client)
    assert row["quantity"] == 20
    assert row["avg_price"] == pytest.approx(110.0)


def test_a_sale_reduces_the_shares_held(client):
    trade(client, 2000.0, "2026-10-01", quantity=20, price=100.0)
    trade(client, 750.0, "2026-10-04", direction="credit", quantity=5, price=150.0)
    row = holding(client)
    assert row["quantity"] == 15
    assert row["avg_price"] == pytest.approx(100.0)      # what was paid, not the sale


def test_a_holding_with_no_quantities_reports_none_not_zero(client):
    trade(client, 1000.0)
    row = holding(client)
    assert row["quantity"] is None
    assert row["avg_price"] is None


def test_a_partly_recorded_holding_reports_none_rather_than_understating(client):
    trade(client, 1000.0, "2026-10-01")                          # quantity never typed
    trade(client, 1200.0, "2026-10-02", quantity=10, price=120.0)
    assert holding(client)["quantity"] is None


def test_the_stats_say_which_categories_take_quantities(client):
    assert client.get("/api/stats?month=2026-10").json()["unit_categories"] == [
        "Stocks", "Mutual Funds"]


def test_a_recorded_quantity_beats_the_nav_estimate():
    history = [("2026-10-28", 10.0), ("2026-10-30", 12.5)]
    estimated = nav_sync.estimate_units([("2026-10-28", 1000.0)], history)
    recorded = nav_sync.estimate_units([("2026-10-28", 1000.0, 99.9)], history)
    assert estimated == pytest.approx(100.0)
    assert recorded == pytest.approx(99.9)


def test_a_recorded_quantity_after_the_newest_price_is_not_counted_twice():
    history = [("2026-10-28", 10.0), ("2026-10-30", 12.5)]
    assert nav_sync.estimate_units([("2026-11-02", 500.0, 40.0)], history) == 0.0
