"""Correcting a transaction that's already been recorded.

Manual entry means typos, and until now the only fix for a wrong amount or date
was to delete the row and type it again. Everything here goes through the same
PATCH the dashboard's edit form uses.

The figures have to follow the correction: an amount that changes by ₹150 has to
move the balance by ₹150, and re-dating a row across the balance anchor has to
obey the same back-dating rule a new entry would.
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
        counterparty="TEST", own_share=None, note=None, instrument=None):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": counterparty, "category": category, "own_share": own_share,
        "note": note, "instrument": instrument,
    })


# --- the plain fields --------------------------------------------------------

def test_editing_the_amount_moves_the_balance_by_the_difference(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    row = add(conn, 500.0, category="Groceries", txn_date="2026-08-10")
    assert db.current_balance(conn) == 49500.0

    db.update_transaction(conn, row["id"], {"amount": 650.0})

    assert db.current_balance(conn) == 49350.0
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 650.0


def test_editing_the_merchant_and_note(conn):
    row = add(conn, 500.0, counterparty="BLINKT", note="grocries")

    fixed = db.update_transaction(conn, row["id"], {
        "counterparty": "BLINKIT", "note": "groceries"})

    assert fixed["counterparty"] == "BLINKIT"
    assert fixed["note"] == "groceries"


def test_flipping_direction_reverses_the_effect_on_the_balance(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    row = add(conn, 2000.0, txn_date="2026-08-10")          # logged as Spent
    assert db.current_balance(conn) == 48000.0

    db.update_transaction(conn, row["id"], {"direction": "credit"})

    assert db.current_balance(conn) == 52000.0
    summary = db.stats(conn, "2026-08")["summary"]
    assert summary["expense"] == 0.0 and summary["income"] == 2000.0


def test_redating_a_row_before_the_anchor_stops_it_counting(conn):
    """The bank's anchored figure already included anything that early."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-20")
    row = add(conn, 700.0, txn_date="2026-08-25")
    assert db.current_balance(conn) == 49300.0

    db.update_transaction(conn, row["id"], {"txn_date": "2026-08-12"})

    assert db.current_balance(conn) == 50000.0


def test_editing_moves_a_row_between_months(conn):
    row = add(conn, 900.0, category="Groceries", txn_date="2026-08-31")
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 900.0

    db.update_transaction(conn, row["id"], {"txn_date": "2026-09-01"})

    assert db.stats(conn, "2026-08")["summary"]["expense"] == 0.0
    assert db.stats(conn, "2026-09")["summary"]["expense"] == 900.0


# --- it's a correction, not a new row ----------------------------------------

def test_an_edit_updates_in_place(conn):
    row = add(conn, 500.0, category="Groceries")

    db.update_transaction(conn, row["id"], {"amount": 650.0, "counterparty": "OTHER"})

    rows = db.list_transactions(conn)
    assert len(rows) == 1
    assert rows[0]["id"] == row["id"]


# --- clearing things ---------------------------------------------------------

def test_clearing_the_note_and_instrument(conn):
    row = add(conn, 5000.0, category="Stocks", instrument="INFY", note="first buy")

    cleared = db.update_transaction(conn, row["id"], {"note": None, "instrument": None})

    assert cleared["note"] is None
    assert cleared["instrument"] is None


def test_clearing_a_split_restores_the_full_amount_as_spending(conn):
    row = add(conn, 3000.0, category="Food & Dining", own_share=1000.0)
    assert db.current_splitwise(conn) == 2000.0

    db.update_transaction(conn, row["id"], {"own_share": None})

    assert db.current_splitwise(conn) == 0.0
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 3000.0


def test_editing_a_share_moves_spending_and_splitwise_together(conn):
    row = add(conn, 3000.0, category="Food & Dining", own_share=1000.0)

    db.update_transaction(conn, row["id"], {"own_share": 1500.0})

    assert db.stats(conn, "2026-08")["summary"]["expense"] == 1500.0
    assert db.current_splitwise(conn) == 1500.0


# --- API ---------------------------------------------------------------------

def test_api_edits_every_field_at_once(client):
    created = client.post("/api/transactions", json={
        "amount": 500.0, "direction": "debit", "txn_date": "2026-08-10",
        "counterparty": "BLINKT", "category": "Groceries", "note": "typo",
    }).json()

    edited = client.patch(f"/api/transactions/{created['id']}", json={
        "amount": 650.0, "direction": "debit", "txn_date": "2026-08-11",
        "counterparty": "BLINKIT", "category": "Food & Dining",
        "note": "fixed", "own_share": None, "instrument": None,
    }).json()

    assert edited["id"] == created["id"]
    assert edited["amount"] == 650.0
    assert edited["counterparty"] == "BLINKIT"
    assert edited["category"] == "Food & Dining"
    assert edited["txn_date"] == "2026-08-11"
    assert edited["note"] == "fixed"
    assert len(client.get("/api/transactions").json()) == 1


def test_api_rejects_a_bad_edit(client):
    created = client.post("/api/transactions", json={
        "amount": 500.0, "direction": "debit", "counterparty": "X"}).json()

    assert client.patch(f"/api/transactions/{created['id']}",
                        json={"amount": -5}).status_code == 400
    assert client.patch(f"/api/transactions/{created['id']}",
                        json={"txn_date": "11-08-2026"}).status_code == 400
    assert client.patch(f"/api/transactions/{created['id']}",
                        json={"direction": "sideways"}).status_code == 400


def test_api_edit_of_a_missing_row_is_404(client):
    assert client.patch("/api/transactions/9999", json={"amount": 1.0}).status_code == 404


# --- correcting the merchant of a row that's being reviewed -------------------

def test_renaming_the_merchant_lets_a_known_rule_tag_it(client):
    """Bank messages name the payment provider or the shop's owner rather than the
    shop. Correcting that before ✓ should tag the row the way typing that shop's
    name would have."""
    conn = db.get_conn()
    try:
        db.upsert_rule(conn, "THE BISTRO", "Food & Dining")
        row = db.insert_transaction(conn, {
            "txn_date": "2026-09-07", "amount": 100.0, "direction": "debit",
            "counterparty": "ANAND KUMAR", "raw_text": "…", "source": "sms",
            "dedupe_hash": "sms:rename-me", "needs_review": True})
        assert row
        txn_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    finally:
        conn.close()

    updated = client.patch(f"/api/transactions/{txn_id}",
                           json={"counterparty": "THE BISTRO"}).json()

    assert updated["counterparty"] == "THE BISTRO"
    assert updated["category"] == "Food & Dining"


def test_renaming_the_merchant_never_overwrites_a_category_you_chose(client):
    conn = db.get_conn()
    try:
        db.upsert_rule(conn, "THE BISTRO", "Food & Dining")
        db.insert_transaction(conn, {
            "txn_date": "2026-09-07", "amount": 100.0, "direction": "debit",
            "counterparty": "ANAND KUMAR", "category": "Gift/Generosity",
            "raw_text": "…", "source": "sms", "dedupe_hash": "sms:keep-mine"})
        txn_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    finally:
        conn.close()

    updated = client.patch(f"/api/transactions/{txn_id}",
                           json={"counterparty": "THE BISTRO"}).json()

    assert updated["category"] == "Gift/Generosity"


def test_clearing_the_merchant_is_allowed(client):
    """The field is empty on a message that named no payee at all."""
    conn = db.get_conn()
    try:
        db.insert_transaction(conn, {
            "txn_date": "2026-09-07", "amount": 100.0, "direction": "debit",
            "counterparty": "TYPO", "raw_text": "…", "source": "sms",
            "dedupe_hash": "sms:clear-me", "needs_review": True})
        txn_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    finally:
        conn.close()

    assert client.patch(f"/api/transactions/{txn_id}",
                        json={"counterparty": None}).json()["counterparty"] is None
