"""The Splitwise category: settling up in one dropdown pick.

Tagging a transaction Splitwise means the money moved through the bank but none
of it was yours — a friend paying you back, or you paying them. It cancels a debt
instead of being income or spending, which is exactly `own_share = 0`; this saves
having to type the zero.

The trap guarded here is the re-tag: a row moved off Splitwise must stop counting
as ₹0, or a mis-click permanently hides a real expense.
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


def add(conn, amount, direction="debit", category=None, own_share=None,
        txn_date="2026-08-15", counterparty="TEST"):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": counterparty, "category": category, "own_share": own_share,
    })


# --- the two directions ------------------------------------------------------

def test_being_paid_back_raises_the_bank_and_clears_the_debt(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_splitwise(conn, 2000.0, as_of_date="2026-08-01")

    add(conn, 2000.0, direction="credit", category="Splitwise", txn_date="2026-08-10")

    assert db.current_balance(conn) == 52000.0        # the money really arrived
    assert db.current_splitwise(conn) == 0.0          # and you're owed nothing now
    assert db.stats(conn, "2026-08")["summary"]["income"] == 0.0   # not earnings


def test_paying_someone_back_lowers_the_bank_and_what_you_owe(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_splitwise(conn, -2000.0, as_of_date="2026-08-01")

    add(conn, 2000.0, category="Splitwise", txn_date="2026-08-10")

    assert db.current_balance(conn) == 48000.0
    assert db.current_splitwise(conn) == 0.0
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 0.0  # not spending


def test_the_share_is_stored_as_zero(conn):
    assert add(conn, 2000.0, direction="credit", category="Splitwise")["own_share"] == 0.0


def test_an_explicit_share_still_wins(conn):
    """For a payment that only partly settles up."""
    row = add(conn, 2000.0, direction="credit", category="Splitwise", own_share=500.0)

    assert row["own_share"] == 500.0
    assert db.stats(conn, "2026-08")["summary"]["income"] == 500.0


# --- re-tagging --------------------------------------------------------------

def test_retagging_to_splitwise_zeroes_the_share(conn):
    row = add(conn, 2000.0, category="Groceries")
    assert row["own_share"] is None

    assert db.update_transaction(conn, row["id"], {"category": "Splitwise"})["own_share"] == 0.0


def test_retagging_away_from_splitwise_restores_real_spending(conn):
    """A mis-click must not permanently hide an expense at ₹0."""
    row = add(conn, 2000.0, category="Splitwise")
    assert row["own_share"] == 0.0

    fixed = db.update_transaction(conn, row["id"], {"category": "Groceries"})

    assert fixed["own_share"] is None
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 2000.0


def test_editing_a_note_leaves_the_share_alone(conn):
    row = add(conn, 2000.0, category="Splitwise")

    assert db.update_transaction(conn, row["id"], {"note": "dinner"})["own_share"] == 0.0


# --- it isn't spending -------------------------------------------------------

def test_no_zero_slice_in_the_category_pie(conn):
    add(conn, 900.0, category="Groceries")
    add(conn, 2000.0, category="Splitwise")

    stats = db.stats(conn, "2026-08")

    assert [c["category"] for c in stats["categories"]] == ["Groceries"]
    assert sum(c["total"] for c in stats["categories"]) == stats["summary"]["expense"]


def test_it_stays_out_of_the_daily_and_merchant_charts(conn):
    add(conn, 900.0, category="Groceries", counterparty="BLINKIT")
    add(conn, 2000.0, category="Splitwise", counterparty="MAYA")

    stats = db.stats(conn, "2026-08")

    assert sum(d["spent"] for d in stats["daily"]) == 900.0
    assert [t["counterparty"] for t in stats["top"]] == ["BLINKIT"]


# --- the whole loop ----------------------------------------------------------

def test_a_split_dinner_then_a_settlement_nets_to_zero(conn):
    """The case this exists for: front a bill, get paid back, end up square."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")

    add(conn, 3000.0, own_share=1000.0, category="Food & Dining", txn_date="2026-08-10")
    assert db.current_splitwise(conn) == 2000.0

    add(conn, 2000.0, direction="credit", category="Splitwise", txn_date="2026-08-12")

    assert db.current_splitwise(conn) == 0.0
    assert db.current_balance(conn) == 49000.0        # only your own ₹1,000 is gone
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 1000.0


# --- API ---------------------------------------------------------------------

def test_api_exposes_the_category_list(client):
    assert client.get("/api/stats").json()["settlement_categories"] == ["Splitwise"]


def test_api_settles_from_the_category_alone(client):
    """No share in the request — picking the category is the whole interaction."""
    client.post("/api/balance", json={"balance": 50000.0})
    client.post("/api/splitwise", json={"amount": 2000.0})

    created = client.post("/api/transactions", json={
        "amount": 2000.0, "direction": "credit", "category": "Splitwise",
        "counterparty": "MAYA",
    }).json()

    assert created["own_share"] == 0.0

    stats = client.get("/api/stats").json()
    assert stats["balance"] == 52000.0
    assert stats["splitwise"] == 0.0
    assert stats["summary"]["income"] == 0.0


def test_api_splitwise_is_offered_as_a_category(client):
    assert "Splitwise" in client.get("/api/categories").json()
