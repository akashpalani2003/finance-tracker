"""Money lent, or paid on someone's behalf, is still yours.

A Lending or Reimbursed debit leaves the account, so the balance drops by it,
but it isn't spending. It must be out of every spending figure, by the same
single rule that keeps investments out, and add up instead as "To get back". A
credit in the same category is the repayment.

The traps are the usual one here (two code paths for one number drifting apart:
pie vs Expenses, chart vs card) plus the start date. Rows before
`receivable_since` stay ordinary spending, so every row is exactly one of
"spent" or "owed", never both and never neither.
"""
import sqlite3

import pytest

from backend import config, db

DEC = "2026-12"
NOV = "2026-11"


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    settings = {"receivable_since": "2026-12-01"}
    monkeypatch.setattr(config, "load_user_config", lambda: settings)
    return settings


def add(conn, amount, category, direction="debit", txn_date="2026-12-10",
        counterparty="Sam", **extra):
    row = db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": counterparty, "category": category, **extra,
    })
    return row["id"]


def seed(conn):
    """Anchor the bank, then a month with ordinary spending and a loan."""
    db.set_balance(conn, 50000.0, as_of_date="2026-12-01")
    add(conn, 400.0, "Food & Dining", counterparty="SWIGGY")
    add(conn, 2000.0, "Lending", counterparty="Sam")
    add(conn, 1500.0, "Reimbursed", counterparty="CLINIC")


def test_a_loan_is_not_spending(conn):
    seed(conn)
    s = db.stats(conn, DEC)

    assert s["summary"]["expense"] == 400.0
    assert [c["category"] for c in s["categories"]] == ["Food & Dining"]
    # The pie must still sum to the Expenses card
    assert sum(c["total"] for c in s["categories"]) == s["summary"]["expense"]
    assert [t["counterparty"] for t in s["top"]] == ["SWIGGY"]
    assert sum(d["spent"] for d in s["daily"]) == 400.0
    assert s["month_comparison"][-1]["this_month"] == 400.0
    assert set(s["category_trends"]["categories"]) == {"Food & Dining"}
    assert s["monthly"][-1]["expense"] == 400.0


def test_it_is_lent_and_to_get_back_and_still_leaves_the_balance(conn):
    seed(conn)
    s = db.stats(conn, DEC)

    assert s["summary"]["lent"] == 3500.0
    assert s["monthly"][-1]["lent"] == 3500.0
    assert s["to_get_back"] == 3500.0
    assert s["balance"] == 50000.0 - 400.0 - 3500.0
    # The month's cards still explain where the money went
    assert s["summary"]["net"] == 0 - 400.0 - 0 - 3500.0


def test_a_repayment_lowers_what_you_are_owed_and_is_not_income(conn):
    seed(conn)
    add(conn, 1200.0, "Lending", direction="credit", txn_date="2026-12-20")
    s = db.stats(conn, DEC)

    assert s["summary"]["income"] == 0
    assert s["summary"]["lent"] == 3500.0 - 1200.0
    assert s["to_get_back"] == 2300.0
    assert s["balance"] == 50000.0 - 400.0 - 3500.0 + 1200.0


def test_a_repayment_in_a_later_month_counts_against_that_month(conn):
    seed(conn)
    add(conn, 2000.0, "Lending", direction="credit", txn_date="2027-01-05")

    assert db.stats(conn, "2027-01")["summary"]["lent"] == -2000.0
    assert db.stats(conn, "2027-01")["to_get_back"] == 1500.0


def test_rows_before_the_start_date_stay_ordinary_spending(conn):
    add(conn, 550.0, "Reimbursed", txn_date="2026-11-04", counterparty="UBER")
    seed(conn)

    november = db.stats(conn, NOV)
    assert november["summary"]["expense"] == 550.0
    assert november["summary"]["lent"] == 0
    assert db.stats(conn, DEC)["to_get_back"] == 3500.0


def test_without_a_start_date_every_row_counts(conn, configured):
    del configured["receivable_since"]
    add(conn, 550.0, "Reimbursed", txn_date="2026-11-04")
    s = db.stats(conn, NOV)
    assert s["summary"]["expense"] == 0
    assert s["to_get_back"] == 550.0


def test_net_balance_includes_what_you_are_owed(conn):
    seed(conn)
    db.set_splitwise(conn, 300.0, as_of_date="2026-12-01")
    s = db.stats(conn, DEC)
    assert s["net_balance"] == pytest.approx(s["balance"] + s["splitwise"] + s["to_get_back"])


def test_the_net_worth_chart_agrees_with_the_card(conn):
    """Sampled on the 1st and 8th (nothing in the future is sampled)."""
    db.set_balance(conn, 50000.0, as_of_date="2026-12-01")
    add(conn, 2000.0, "Lending", txn_date="2026-12-03")
    s = db.stats(conn, DEC)
    points = {p["date"]: p for p in s["net_worth_series"]}

    assert points["2026-12-08"]["receivables"] == s["to_get_back"] == 2000.0
    point = points["2026-12-08"]
    assert point["net_worth"] == pytest.approx(
        point["bank"] + point["splitwise"] + point["investments"] + point["receivables"])
    # Before the loan, there's nothing owed, and net worth didn't move with it
    assert points["2026-12-01"]["receivables"] == 0
    assert points["2026-12-01"]["net_worth"] == point["net_worth"]


def test_held_rows_count_nowhere(conn):
    seed(conn)
    held = add(conn, 999.0, "Lending")
    conn.execute("UPDATE transactions SET needs_review = 1 WHERE id = ?", (held,))
    s = db.stats(conn, DEC)
    assert s["to_get_back"] == 3500.0
    assert s["summary"]["lent"] == 3500.0
    assert len(s["receivables"]["rows"]) == 2


def test_the_ledger_lists_what_counts_newest_first(conn):
    add(conn, 550.0, "Reimbursed", txn_date="2026-11-04")
    seed(conn)
    add(conn, 500.0, "Lending", direction="credit", txn_date="2026-12-20", note="paid back")
    ledger = db.stats(conn, DEC)["receivables"]

    assert [(r["txn_date"], r["direction"], r["amount"]) for r in ledger["rows"]] == [
        ("2026-12-20", "credit", 500.0),
        ("2026-12-10", "debit", 1500.0),
        ("2026-12-10", "debit", 2000.0),
    ]
    assert ledger["total"] == 3000.0
    assert ledger["since"] == "2026-12-01"


def test_with_no_receivable_categories_nothing_changes(conn, configured):
    configured["receivable_categories"] = []
    seed(conn)
    s = db.stats(conn, DEC)
    assert s["summary"]["expense"] == 3900.0
    assert s["summary"]["lent"] == 0
    assert s["to_get_back"] == 0
    assert s["receivables"]["rows"] == []


def test_investments_are_unaffected(conn):
    seed(conn)
    add(conn, 5000.0, "Mutual Funds", instrument="Index fund")
    s = db.stats(conn, DEC)
    assert s["summary"]["investment"] == 5000.0
    assert s["total_invested"] == 5000.0
    assert s["summary"]["expense"] == 400.0
