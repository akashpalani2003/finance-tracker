"""YuLife: a second pot of real rupees that the bank account never sees.

The rule this file exists to hold: YuLife money counts as income and as spending
like any other money, but it must never move the bank balance. Getting that
backwards either hides earnings or silently inflates what's in the account.

Routing is by category — tag something YuLife and it lives in the YuLife pot —
so the tests that matter most are the ones where a category *changes*.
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


def add(conn, amount, direction="debit", category=None, txn_date="2026-08-15",
        counterparty="TEST", own_share=None):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": counterparty, "category": category, "own_share": own_share,
    })


# --- routing -----------------------------------------------------------------

def test_yulife_category_routes_to_the_yulife_pot(conn):
    row = add(conn, 500.0, direction="credit", category="YuLife")

    assert row["account"] == "yulife"


def test_everything_else_stays_in_the_bank(conn):
    assert add(conn, 500.0, category="Groceries")["account"] == "bank"
    assert add(conn, 500.0, category=None)["account"] == "bank"


def test_retagging_moves_the_row_between_pots(conn):
    """The stored account has to follow, or the balance keeps counting money
    that was never in the account."""
    row = add(conn, 500.0, direction="credit", category="Salary")
    assert row["account"] == "bank"

    moved = db.update_transaction(conn, row["id"], {"category": "YuLife"})
    assert moved["account"] == "yulife"

    back = db.update_transaction(conn, row["id"], {"category": "Salary"})
    assert back["account"] == "bank"


def test_a_merchant_rule_also_re_routes(conn):
    """apply_rules writes the category directly, so it must set the pot too."""
    row = add(conn, 500.0, direction="credit", category=None, counterparty="YULIFE WALLET")
    db.upsert_rule(conn, "YULIFE WALLET", "YuLife")
    db.apply_rules(conn)

    stored = db.update_transaction(conn, row["id"], {})
    assert stored["category"] == "YuLife"
    assert stored["account"] == "yulife"


# --- the bank balance must not notice ---------------------------------------

def test_yulife_spending_does_not_move_the_bank_balance(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 800.0, category="YuLife", txn_date="2026-08-10")

    assert db.current_balance(conn) == 50000.0


def test_yulife_earnings_do_not_move_the_bank_balance(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 1200.0, direction="credit", category="YuLife", txn_date="2026-08-10")

    assert db.current_balance(conn) == 50000.0


def test_net_balance_excludes_yulife(conn):
    """Net balance is what's spendable from the bank; YuLife is its own pot."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_balance(conn, 0.0, as_of_date="2026-08-01", account="yulife")
    add(conn, 1200.0, direction="credit", category="YuLife", txn_date="2026-08-10")

    stats = db.stats(conn, "2026-08")

    assert stats["net_balance"] == 50000.0
    assert stats["yulife_balance"] == 1200.0


def test_the_balance_line_stays_the_banks(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 5000.0, direction="credit", category="YuLife", txn_date="2026-08-10")

    series = db.stats(conn, "2026-08")["balance_series"]

    assert all(point["balance"] == 50000.0 for point in series)


# --- but the spending figures do ---------------------------------------------

def test_yulife_counts_toward_income_and_expenses(conn):
    add(conn, 1200.0, direction="credit", category="YuLife")
    add(conn, 800.0, category="YuLife")
    add(conn, 500.0, category="Groceries")

    summary = db.stats(conn, "2026-08")["summary"]

    assert summary["income"] == 1200.0
    assert summary["expense"] == 800.0 + 500.0


def test_yulife_appears_in_the_category_pie(conn):
    add(conn, 800.0, category="YuLife")
    add(conn, 500.0, category="Groceries")

    stats = db.stats(conn, "2026-08")

    assert sum(c["total"] for c in stats["categories"]) == stats["summary"]["expense"]
    assert {c["category"] for c in stats["categories"]} == {"YuLife", "Groceries"}


# --- its own balance ---------------------------------------------------------

def test_yulife_balance_is_none_until_anchored(conn):
    add(conn, 500.0, direction="credit", category="YuLife")

    assert db.current_balance(conn, "yulife") is None


def test_yulife_balance_anchors_independently(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_balance(conn, 2000.0, as_of_date="2026-08-01", account="yulife")

    add(conn, 700.0, category="Groceries", txn_date="2026-08-10")
    add(conn, 300.0, category="YuLife", txn_date="2026-08-10")

    assert db.current_balance(conn) == 49300.0
    assert db.current_balance(conn, "yulife") == 1700.0


def test_yulife_earnings_raise_the_yulife_balance(conn):
    db.set_balance(conn, 2000.0, as_of_date="2026-08-01", account="yulife")
    add(conn, 1200.0, direction="credit", category="YuLife", txn_date="2026-08-10")

    assert db.current_balance(conn, "yulife") == 3200.0


# --- YuLife spends can be split ---------------------------------------------
#
# Spending YuLife credit on something shared still leaves a friend owing real
# rupees, which they repay by UPI. The debt is denominated in money whichever
# pot funded it, so Splitwise spans both.

def test_a_yulife_split_moves_the_splitwise_position(conn):
    add(conn, 800.0, category="YuLife", own_share=300.0)

    assert db.current_splitwise(conn) == 500.0


def test_a_yulife_split_leaves_the_bank_balance_alone(conn):
    """The credit came out of YuLife; the bank was never involved."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_balance(conn, 2000.0, as_of_date="2026-08-01", account="yulife")
    add(conn, 800.0, category="YuLife", own_share=300.0, txn_date="2026-08-10")

    assert db.current_balance(conn) == 50000.0
    # The whole ₹800 of credit was spent, not just his share of it.
    assert db.current_balance(conn, "yulife") == 1200.0


def test_a_yulife_split_counts_only_the_share_as_spending(conn):
    add(conn, 800.0, category="YuLife", own_share=300.0)
    add(conn, 500.0, category="Groceries")

    stats = db.stats(conn, "2026-08")

    assert stats["summary"]["expense"] == 300.0 + 500.0
    assert sum(c["total"] for c in stats["categories"]) == stats["summary"]["expense"]


def test_a_bank_repayment_settles_a_yulife_funded_debt(conn):
    """The friend pays back in real money — that's the only way they can."""
    add(conn, 800.0, category="YuLife", own_share=300.0, txn_date="2026-08-10")
    assert db.current_splitwise(conn) == 500.0

    add(conn, 500.0, direction="credit", own_share=0.0, category="Transfers",
        txn_date="2026-08-12")

    assert db.current_splitwise(conn) == 0.0


def test_splitting_yulife_credit_raises_the_net_balance(conn):
    """Surprising but right: credit that couldn't be spent from the account has
    become a claim on money that will land in it."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 800.0, category="YuLife", own_share=300.0, txn_date="2026-08-10")

    stats = db.stats(conn, "2026-08")

    assert stats["balance"] == 50000.0
    assert stats["net_balance"] == 50500.0


# --- API ---------------------------------------------------------------------

def test_api_anchors_each_pot_separately(client):
    client.post("/api/balance", json={"balance": 50000.0})
    response = client.post("/api/balance", json={"balance": 2000.0, "account": "yulife"})

    assert response.json()["balance"] == 2000.0

    stats = client.get("/api/stats").json()
    assert stats["balance"] == 50000.0
    assert stats["yulife_balance"] == 2000.0


def test_api_rejects_an_unknown_pot(client):
    response = client.post("/api/balance", json={"balance": 1.0, "account": "paytm"})

    assert response.status_code == 400
    assert "account must be" in response.json()["detail"]


def test_api_yulife_entry_leaves_the_bank_balance_alone(client):
    client.post("/api/balance", json={"balance": 50000.0})
    client.post("/api/transactions", json={
        "amount": 900.0, "direction": "credit", "category": "YuLife",
        "counterparty": "YULIFE",
    })

    stats = client.get("/api/stats").json()

    assert stats["balance"] == 50000.0
    assert stats["summary"]["income"] == 900.0
