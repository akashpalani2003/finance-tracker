"""Per-transaction Splitwise: your real share versus the money that moved.

Two numbers come out of one entry and they must not be confused. The bank sees
the full amount; your spending is only your share of it; the difference is what
somebody owes somebody. The four cases in `test_the_four_cases` are the whole
model — everything else here guards an edge around them.
"""
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend import db


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def add(conn, amount, direction="debit", own_share=None, category=None,
        txn_date="2026-08-15", counterparty="TEST"):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": counterparty, "category": category, "own_share": own_share,
    })


# --- the model ---------------------------------------------------------------

@pytest.mark.parametrize("case,amount,direction,own_share,spent,earned,splitwise", [
    ("dinner they fronted",  3000.0, "debit",  1000.0, 1000.0,    0.0,  2000.0),
    ("friend covered them",     0.0, "debit",   500.0,  500.0,    0.0,  -500.0),
    ("friend repays them",   2000.0, "credit",    0.0,    0.0,    0.0, -2000.0),
    ("they repay a friend",  2000.0, "debit",     0.0,    0.0,    0.0,  2000.0),
])
def test_the_four_cases(conn, case, amount, direction, own_share, spent, earned, splitwise):
    """One expression has to produce the right sign for all of these."""
    add(conn, amount, direction=direction, own_share=own_share, category="Food & Dining")

    summary = db.stats(conn, "2026-08")["summary"]

    assert summary["expense"] == spent, case
    assert summary["income"] == earned, case
    assert db.current_splitwise(conn) == splitwise, case


def test_split_reduces_spending_but_not_the_balance(conn):
    """The bank lost the whole ₹3,000; only ₹1,000 of it was ever yours."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 3000.0, own_share=1000.0, category="Food & Dining")

    assert db.current_balance(conn) == 47000.0
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 1000.0


def test_unsplit_rows_are_unaffected(conn):
    add(conn, 800.0, category="Groceries")

    assert db.stats(conn, "2026-08")["summary"]["expense"] == 800.0
    assert db.current_splitwise(conn) == 0.0


def test_zero_amount_row_moves_splitwise_but_not_the_balance(conn):
    """A friend paid your share outright: you owe them, but nothing left the bank."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 0.0, own_share=500.0, category="Food & Dining")

    assert db.current_balance(conn) == 50000.0
    assert db.current_splitwise(conn) == -500.0
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 500.0


def test_settlement_is_not_income(conn):
    """Being repaid isn't earning — it's a receivable turning back into cash."""
    add(conn, 2000.0, direction="credit", own_share=0.0, category="Transfers")

    summary = db.stats(conn, "2026-08")["summary"]

    assert summary["income"] == 0.0
    assert db.current_splitwise(conn) == -2000.0


def test_splits_net_off_across_a_month(conn):
    add(conn, 3000.0, own_share=1000.0, category="Food & Dining")   # +2000 owed
    add(conn, 2000.0, direction="credit", own_share=0.0)            # -2000 repaid

    assert db.current_splitwise(conn) == 0.0


# --- every spending figure has to agree -------------------------------------

def test_category_pie_still_reconciles_with_the_expenses_card(conn):
    """The assertion most likely to catch a query that missed the substitution."""
    add(conn, 3000.0, own_share=1000.0, category="Food & Dining")
    add(conn, 900.0, category="Groceries")
    add(conn, 0.0, own_share=250.0, category="Transport")

    stats = db.stats(conn, "2026-08")

    assert sum(c["total"] for c in stats["categories"]) == stats["summary"]["expense"]
    assert stats["summary"]["expense"] == 1000.0 + 900.0 + 250.0


def test_daily_top_and_trends_all_use_the_share(conn):
    add(conn, 3000.0, own_share=1000.0, category="Food & Dining", counterparty="BISTRO")

    stats = db.stats(conn, "2026-08")

    assert sum(d["spent"] for d in stats["daily"]) == 1000.0
    assert stats["top"][0]["total"] == 1000.0
    assert stats["monthly"][-1]["expense"] == 1000.0
    assert sum(v for row in stats["category_trends"]["data"]
               for k, v in row.items() if k != "month") == 1000.0
    assert max(d["this_month"] for d in stats["month_comparison"]) == 1000.0


# --- anchoring, exactly like the bank balance -------------------------------

def test_anchor_then_adjust(conn):
    db.set_splitwise(conn, 5000.0, as_of_date="2026-08-01")
    add(conn, 3000.0, own_share=1000.0, txn_date="2026-08-10")

    assert db.current_splitwise(conn) == 7000.0


def test_backdated_split_does_not_move_the_anchored_figure(conn):
    """The figure copied from the app already reflected it."""
    db.set_splitwise(conn, 5000.0, as_of_date="2026-08-20")
    add(conn, 3000.0, own_share=1000.0, txn_date="2026-08-12")

    assert db.current_splitwise(conn) == 5000.0


def test_re_anchoring_discards_drift(conn):
    db.set_splitwise(conn, 5000.0, as_of_date="2026-08-01")
    add(conn, 3000.0, own_share=1000.0, txn_date="2026-08-10")
    db.set_splitwise(conn, 6500.0, as_of_date="2026-08-20")   # the app's real figure

    assert db.current_splitwise(conn) == 6500.0


def test_splits_accumulate_before_any_anchor(conn):
    """Useful from the first split dinner, not only after a trip to the app."""
    add(conn, 3000.0, own_share=1000.0)

    assert db.current_splitwise(conn) == 2000.0


def test_net_balance_includes_split_receivables(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 3000.0, own_share=1000.0, txn_date="2026-08-10")

    stats = db.stats(conn, "2026-08")

    assert stats["balance"] == 47000.0
    assert stats["splitwise"] == 2000.0
    assert stats["net_balance"] == 49000.0


# --- API --------------------------------------------------------------------

def test_api_round_trips_a_split(client):
    created = client.post("/api/transactions", json={
        "amount": 3000.0, "direction": "debit", "txn_date": "2026-08-15",
        "counterparty": "BISTRO", "category": "Food & Dining", "own_share": 1000.0,
    }).json()

    assert created["own_share"] == 1000.0

    stats = client.get("/api/stats?month=2026-08").json()
    assert stats["summary"]["expense"] == 1000.0
    assert stats["splitwise"] == 2000.0


def test_api_accepts_a_zero_amount_when_a_share_is_given(client):
    response = client.post("/api/transactions", json={
        "amount": 0.0, "direction": "debit", "txn_date": "2026-08-15",
        "counterparty": "FRIEND", "category": "Food & Dining", "own_share": 500.0,
    })

    assert response.status_code == 201
    assert client.get("/api/stats?month=2026-08").json()["splitwise"] == -500.0


def test_api_rejects_a_zero_amount_with_no_share(client):
    response = client.post("/api/transactions", json={
        "amount": 0.0, "direction": "debit", "txn_date": "2026-08-15",
    })

    assert response.status_code == 400
    assert "needs a share" in response.json()["detail"]


def test_api_rejects_a_negative_share(client):
    response = client.post("/api/transactions", json={
        "amount": 500.0, "direction": "debit", "own_share": -1.0,
    })

    assert response.status_code == 400
    assert "cannot be negative" in response.json()["detail"]


def test_api_can_clear_a_split(client):
    created = client.post("/api/transactions", json={
        "amount": 3000.0, "direction": "debit", "txn_date": "2026-08-15",
        "category": "Food & Dining", "own_share": 1000.0,
    }).json()

    client.patch(f"/api/transactions/{created['id']}", json={"own_share": None})

    stats = client.get("/api/stats?month=2026-08").json()
    assert stats["summary"]["expense"] == 3000.0
    assert stats["splitwise"] == 0.0


def test_export_carries_the_share(client):
    client.post("/api/transactions", json={
        "amount": 3000.0, "direction": "debit", "txn_date": "2026-08-15",
        "category": "Food & Dining", "own_share": 1000.0,
    })

    body = client.get("/api/export.csv").text

    assert "3000.0,1000.0,debit" in body
