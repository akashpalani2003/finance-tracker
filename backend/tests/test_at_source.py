"""PF deducted at source: money that never passed through an account.

Salary is recorded as the in-hand figure that actually lands in the bank, while
the employer's PF contribution goes straight into the PF. The rule this file
holds: an at-source contribution grows the investment corpus but stays out of
every monthly card, because subtracting it from in-hand pay would understate
what was actually kept.

Direction is the subtle part — a PF *withdrawal* really does land in the bank.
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
        counterparty="TEST", instrument=None):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": counterparty, "category": category, "instrument": instrument,
    })


# --- routing -----------------------------------------------------------------

def test_a_pf_contribution_is_external(conn):
    assert add(conn, 21600.0, category="PF")["account"] == "external"


def test_a_pf_withdrawal_lands_in_the_bank(conn):
    """Money coming *out* of PF really does arrive in the account."""
    assert add(conn, 21600.0, direction="credit", category="PF")["account"] == "bank"


@pytest.mark.parametrize("category", ["Mutual Funds", "Stocks", "Groceries", None])
def test_other_categories_are_unaffected(conn, category):
    assert add(conn, 5000.0, category=category)["account"] == "bank"


def test_retagging_to_pf_makes_it_external(conn):
    row = add(conn, 21600.0, category="Investments")
    assert row["account"] == "bank"

    assert db.update_transaction(conn, row["id"], {"category": "PF"})["account"] == "external"
    assert db.update_transaction(conn, row["id"], {"category": "Stocks"})["account"] == "bank"


def test_flipping_direction_on_a_pf_row_re_routes_it(conn):
    """A contribution corrected into a withdrawal has to rejoin the bank."""
    row = add(conn, 21600.0, category="PF")
    assert row["account"] == "external"

    flipped = db.update_transaction(conn, row["id"], {"direction": "credit"})
    assert flipped["account"] == "bank"


def test_a_merchant_rule_routes_each_direction_separately(conn):
    """One rule, two pots: EPFO contributions are at source, payouts are not."""
    paid_in = add(conn, 21600.0, category=None, counterparty="EPFO")
    paid_out = add(conn, 5000.0, direction="credit", category=None, counterparty="EPFO")
    db.upsert_rule(conn, "EPFO", "PF")
    db.apply_rules(conn)

    assert db.update_transaction(conn, paid_in["id"], {})["account"] == "external"
    assert db.update_transaction(conn, paid_out["id"], {})["account"] == "bank"


# --- the bank balance never sees it -----------------------------------------

def test_a_pf_contribution_does_not_move_the_bank_balance(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 21600.0, category="PF", txn_date="2026-08-10")

    assert db.current_balance(conn) == 50000.0


def test_a_pf_withdrawal_does_move_the_bank_balance(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 21600.0, direction="credit", category="PF", txn_date="2026-08-10")

    assert db.current_balance(conn) == 71600.0


# --- out of the monthly cards ------------------------------------------------

def test_it_is_absent_from_every_monthly_figure(conn):
    """The whole point: in-hand salary minus what was spent, undistorted."""
    add(conn, 98750.0, direction="credit", category="Salary")
    add(conn, 1000.0, category="Groceries")
    add(conn, 21600.0, category="PF")

    summary = db.stats(conn, "2026-08")["summary"]

    assert summary["income"] == 98750.0        # in-hand, not grossed up
    assert summary["expense"] == 1000.0
    assert summary["investment"] == 0.0         # nothing left an account
    assert summary["net"] == 98750.0 - 1000.0  # what was actually kept


def test_the_cards_still_add_up(conn):
    add(conn, 98750.0, direction="credit", category="Salary")
    add(conn, 1000.0, category="Groceries")
    add(conn, 21600.0, category="PF")
    add(conn, 5000.0, category="Mutual Funds")

    s = db.stats(conn, "2026-08")["summary"]

    assert s["net"] == s["income"] - s["expense"] - s["investment"]


def test_it_stays_out_of_the_pie_and_the_charts(conn):
    add(conn, 1000.0, category="Groceries")
    add(conn, 21600.0, category="PF")

    stats = db.stats(conn, "2026-08")

    assert sum(c["total"] for c in stats["categories"]) == stats["summary"]["expense"]
    assert sum(d["spent"] for d in stats["daily"]) == 1000.0
    assert sum(t["total"] for t in stats["top"]) == 1000.0
    assert stats["monthly"][-1]["investment"] == 0.0


# --- but it does grow the corpus ---------------------------------------------

def test_it_counts_toward_total_invested(conn):
    add(conn, 21600.0, category="PF")
    add(conn, 5000.0, category="Mutual Funds")

    assert db.stats(conn, "2026-08")["total_invested"] == 26600.0


def test_it_appears_in_the_breakdown(conn):
    add(conn, 21600.0, category="PF", instrument="EPF")
    add(conn, 5000.0, category="Mutual Funds", instrument="Parag Parikh Flexi Cap")

    breakdown = db.investment_breakdown(conn)

    assert {r["type"]: r["total"] for r in breakdown["by_type"]} == {
        "PF": 21600.0, "Mutual Funds": 5000.0}
    assert {h["instrument"]: h["total"] for h in breakdown["holdings"]}["EPF"] == 21600.0


def test_a_withdrawal_reduces_the_corpus(conn):
    add(conn, 21600.0, category="PF", txn_date="2026-08-01")
    add(conn, 6600.0, direction="credit", category="PF", txn_date="2026-08-20")

    assert db.stats(conn, "2026-08")["total_invested"] == 15000.0


def test_contributions_accumulate_across_months(conn):
    for month in ("2026-06", "2026-07", "2026-08"):
        add(conn, 21600.0, category="PF", txn_date=f"{month}-01")

    assert db.stats(conn, "2026-08")["total_invested"] == 64800.0
    assert db.stats(conn, "2026-08")["summary"]["investment"] == 0.0


# --- API ---------------------------------------------------------------------

def test_api_exposes_the_category_list(client):
    assert client.get("/api/stats").json()["at_source_categories"] == ["PF"]


def test_api_pf_entry_leaves_the_balance_alone_but_grows_the_corpus(client):
    client.post("/api/balance", json={"balance": 50000.0})
    client.post("/api/transactions", json={
        "amount": 21600.0, "direction": "debit", "category": "PF", "counterparty": "EPFO",
    })

    stats = client.get("/api/stats").json()

    assert stats["balance"] == 50000.0
    assert stats["summary"]["investment"] == 0.0
    assert stats["total_invested"] == 21600.0


def test_api_a_recurring_pf_template_produces_an_external_row(client):
    """The template carries only a category, which is enough to route it."""
    client.post("/api/recurring", json={
        "label": "PF", "amount": 21600.0, "direction": "debit", "category": "PF",
        "counterparty": "EPFO", "day_of_month": 1,
    })
    template = client.get("/api/recurring").json()[0]

    created = client.post("/api/transactions", json={
        "amount": template["amount"], "direction": template["direction"],
        "category": template["category"], "counterparty": template["counterparty"],
    }).json()

    assert created["account"] == "external"
