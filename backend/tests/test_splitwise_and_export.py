"""Net Splitwise position, the combined net balance, and CSV export.

Two traps guarded here: a Splitwise figure leaking into spending totals (it's a
position, not a transaction), and CSV corruption from free-text notes.
"""
import csv
import io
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


def add(conn, amount, direction="debit", category=None, note=None, txn_date="2026-08-15"):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": "TEST", "category": category, "note": note,
    })


# --- splitwise figure -------------------------------------------------------

def test_unset_splitwise_is_zero(conn):
    assert db.current_splitwise(conn) == 0.0
    assert db.stats(conn, "2026-08")["splitwise"] == 0.0


def test_set_and_read_splitwise(conn):
    db.set_splitwise(conn, 2400.0)

    assert db.current_splitwise(conn) == 2400.0


def test_latest_splitwise_wins(conn):
    db.set_splitwise(conn, 2400.0)
    db.set_splitwise(conn, -800.0)

    assert db.current_splitwise(conn) == -800.0


# --- net balance ------------------------------------------------------------

def test_net_balance_adds_money_owed_to_you(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_splitwise(conn, 2400.0)

    assert db.stats(conn, "2026-08")["net_balance"] == 52400.0


def test_net_balance_subtracts_money_you_owe(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_splitwise(conn, -800.0)

    assert db.stats(conn, "2026-08")["net_balance"] == 49200.0


def test_net_balance_equals_bank_when_settled(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_splitwise(conn, 0.0)

    stats = db.stats(conn, "2026-08")
    assert stats["net_balance"] == stats["balance"] == 50000.0


def test_net_balance_is_none_until_bank_balance_anchored(conn):
    db.set_splitwise(conn, 2400.0)

    stats = db.stats(conn, "2026-08")
    assert stats["balance"] is None
    # Showing 2400 here would read as a bank balance and mislead.
    assert stats["net_balance"] is None


def test_net_balance_excludes_investments(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    db.set_splitwise(conn, 1000.0)
    add(conn, 5000.0, category="Investments", txn_date="2026-08-05")

    stats = db.stats(conn, "2026-08")
    # Investing moved 5000 out of the account; it isn't spendable, so it's not
    # added back into the net position.
    assert stats["balance"] == 45000.0
    assert stats["net_balance"] == 46000.0
    assert stats["total_invested"] == 5000.0


def test_splitwise_does_not_leak_into_spending_figures(conn):
    add(conn, 1000.0, category="Groceries")
    db.set_splitwise(conn, 2400.0)

    stats = db.stats(conn, "2026-08")
    summary = stats["summary"]

    assert summary["expense"] == 1000.0
    assert summary["income"] == 0
    assert summary["net"] == -1000.0                 # a position, not a transaction
    assert sum(c["total"] for c in stats["categories"]) == 1000.0


def test_api_splitwise_round_trip(client):
    client.post("/api/balance", json={"balance": 10000.0})
    response = client.post("/api/splitwise", json={"amount": 1500.0})

    assert response.json()["splitwise"] == 1500.0
    assert response.json()["net_balance"] == 11500.0
    assert client.get("/api/stats?month=2026-08").json()["net_balance"] == 11500.0


# --- CSV export -------------------------------------------------------------

def test_export_round_trips_a_note_with_commas_quotes_and_newlines(client):
    nasty = 'dinner, "split" with Sam\nand Maya'
    client.post("/api/transactions", json={
        "amount": 250.0, "direction": "debit", "txn_date": "2026-08-15",
        "counterparty": "ZOMATO", "category": "Food & Dining", "note": nasty,
    })

    body = client.get("/api/export.csv").text
    rows = list(csv.DictReader(io.StringIO(body)))

    assert len(rows) == 1
    assert rows[0]["note"] == nasty            # survived the round trip intact
    assert rows[0]["counterparty"] == "ZOMATO"
    assert rows[0]["amount"] == "250.0"


def test_export_row_count_matches_transactions(client):
    for i in range(5):
        client.post("/api/transactions", json={
            "amount": 100.0 + i, "direction": "debit", "txn_date": "2026-08-1%d" % i,
            "counterparty": f"SHOP {i}",
        })

    rows = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))

    assert len(rows) == 5


def test_export_headers_and_filename(client):
    response = client.get("/api/export.csv")

    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    assert ".csv" in response.headers["content-disposition"]
    assert list(csv.reader(io.StringIO(response.text)))[0] == [
        "txn_date", "amount", "own_share", "direction", "counterparty",
        "category", "instrument", "quantity", "price", "account", "note", "source",
        "created_at",
    ]


def test_export_can_be_narrowed_to_one_month(client):
    client.post("/api/transactions", json={"amount": 100.0, "direction": "debit",
                                           "txn_date": "2026-07-10", "counterparty": "JULY"})
    client.post("/api/transactions", json={"amount": 200.0, "direction": "debit",
                                           "txn_date": "2026-08-10", "counterparty": "AUGUST"})

    rows = list(csv.DictReader(io.StringIO(client.get("/api/export.csv?month=2026-08").text)))

    assert [r["counterparty"] for r in rows] == ["AUGUST"]
