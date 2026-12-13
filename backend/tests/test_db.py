import sqlite3

import pytest

from backend import db
from backend.ingest.parser import dedupe_hash


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.init_db(c)
    yield c
    c.close()


def make_txn(raw="An amount of INR 250.00 has been DEBITED ...", **overrides):
    txn = {
        "txn_date": "2026-07-01",
        "amount": 250.0,
        "direction": "debit",
        "counterparty": "ZOMATO LTD",
        "raw_text": raw,
        "dedupe_hash": dedupe_hash(raw),
        "source": "sms",
    }
    txn.update(overrides)
    return txn


def test_exact_duplicate_rejected(conn):
    assert db.insert_transaction(conn, make_txn()) is True
    assert db.insert_transaction(conn, make_txn()) is False
    assert len(db.list_transactions(conn)) == 1


def test_cross_source_duplicate_rejected_by_ref(conn):
    sms = make_txn("SMS wording ref 551912345678", ref="551912345678")
    email = make_txn("Totally different email wording ref 551912345678",
                     ref="551912345678", source="email")
    assert db.insert_transaction(conn, sms) is True
    assert db.insert_transaction(conn, email) is False


def test_same_ref_different_amount_not_deduped(conn):
    a = make_txn("first txn ref ABC123456", ref="ABC123456", amount=100.0)
    b = make_txn("second txn ref ABC123456", ref="ABC123456", amount=200.0)
    assert db.insert_transaction(conn, a) is True
    assert db.insert_transaction(conn, b) is True


def test_merchant_rule_auto_categorizes(conn):
    db.insert_transaction(conn, make_txn("zomato txn 1"))
    db.upsert_rule(conn, "ZOMATO", "Food & Dining")
    assert db.apply_rules(conn) == 1
    # A new uncategorized transaction from the same merchant picks up the rule too.
    db.insert_transaction(conn, make_txn("zomato txn 2", counterparty="UPI ZOMATO PAYMENT"))
    assert db.apply_rules(conn) == 1
    rows = db.list_transactions(conn)
    assert all(r["category"] == "Food & Dining" for r in rows)


def test_rules_do_not_overwrite_manual_category(conn):
    db.insert_transaction(conn, make_txn("zomato txn 3", category="Groceries"))
    db.upsert_rule(conn, "ZOMATO", "Food & Dining")
    db.apply_rules(conn)
    assert db.list_transactions(conn)[0]["category"] == "Groceries"


def test_update_transaction_and_review_flow(conn):
    db.insert_transaction(conn, make_txn("mystery txn", direction=None, amount=None,
                                         counterparty=None, txn_date=None, needs_review=True))
    row = db.list_transactions(conn, needs_review=True)[0]
    updated = db.update_transaction(conn, row["id"], {
        "txn_date": "2026-07-02", "amount": 42.0, "direction": "debit",
        "counterparty": "SOMEONE", "needs_review": 0,
    })
    assert updated["needs_review"] == 0
    assert db.list_transactions(conn, needs_review=True) == []
    assert db.list_transactions(conn, month="2026-07")[0]["amount"] == 42.0


def test_stats_shape(conn):
    db.insert_transaction(conn, make_txn("salary", direction="credit", amount=50000.0,
                                         counterparty="ACME CORP", category="Salary"))
    db.insert_transaction(conn, make_txn("food", amount=250.0, category="Food & Dining"))
    s = db.stats(conn, "2026-07")
    assert s["summary"] == {"income": 50000.0, "expense": 250.0,
                            "investment": 0, "lent": 0, "net": 49750.0}
    assert s["categories"][0]["category"] == "Food & Dining"
    assert s["monthly"][0]["month"] == "2026-07"
    assert s["months"] == ["2026-07"]
