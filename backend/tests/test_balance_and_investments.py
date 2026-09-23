"""Balance anchoring and the investment/expense split.

Two things here are easy to get wrong and expensive if wrong: a balance that
silently drifts, and investments being double-counted as spending.
"""
import sqlite3

import pytest

from backend import db


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


def add(conn, amount, direction="debit", category=None, txn_date="2026-08-15"):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": "TEST", "category": category,
    })


# --- investments are not spending -------------------------------------------

def test_investment_is_excluded_from_expenses(conn):
    add(conn, 1000.0, category="Groceries")
    add(conn, 5000.0, category="Investments")

    summary = db.stats(conn, "2026-08")["summary"]

    assert summary["expense"] == 1000.0        # the SIP is not spending
    assert summary["investment"] == 5000.0


def test_net_subtracts_both_expenses_and_investments(conn):
    add(conn, 50000.0, direction="credit", category="Salary")
    add(conn, 1000.0, category="Groceries")
    add(conn, 5000.0, category="Investments")

    summary = db.stats(conn, "2026-08")["summary"]

    assert summary["net"] == 50000.0 - 1000.0 - 5000.0


def test_investment_absent_from_category_pie_and_top_merchants(conn):
    add(conn, 1000.0, category="Groceries")
    add(conn, 5000.0, category="Investments")

    stats = db.stats(conn, "2026-08")

    assert [c["category"] for c in stats["categories"]] == ["Groceries"]
    # The pie must reconcile exactly with the Expenses card.
    assert sum(c["total"] for c in stats["categories"]) == stats["summary"]["expense"]
    assert sum(t["total"] for t in stats["top"]) == 1000.0


def test_investment_excluded_from_daily_and_monthly_series(conn):
    add(conn, 1000.0, category="Groceries")
    add(conn, 5000.0, category="Investments")

    stats = db.stats(conn, "2026-08")

    assert sum(d["spent"] for d in stats["daily"]) == 1000.0
    august = next(m for m in stats["monthly"] if m["month"] == "2026-08")
    assert august["expense"] == 1000.0
    assert august["investment"] == 5000.0


def test_total_invested_nets_off_redemptions(conn):
    add(conn, 5000.0, category="Investments")
    add(conn, 3000.0, category="Investments")
    add(conn, 2000.0, direction="credit", category="Investments")   # cashed out

    assert db.stats(conn, "2026-08")["total_invested"] == 6000.0


# --- balance anchoring ------------------------------------------------------

def test_balance_is_none_until_anchored(conn):
    add(conn, 500.0)

    assert db.current_balance(conn) is None
    assert db.stats(conn, "2026-08")["balance"] is None


def test_balance_moves_with_later_transactions(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 1000.0, txn_date="2026-08-05")
    add(conn, 20000.0, direction="credit", txn_date="2026-08-10")

    assert db.current_balance(conn) == 50000.0 - 1000.0 + 20000.0


def test_investments_reduce_the_balance(conn):
    # Not an expense, but the money really did leave the account.
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 5000.0, category="Investments", txn_date="2026-08-05")

    assert db.current_balance(conn) == 45000.0
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 0


def test_backdated_entry_does_not_change_the_balance(conn):
    """The bank's figure already included it, so subtracting again would be wrong."""
    db.set_balance(conn, 50000.0, as_of_date="2026-08-20")
    add(conn, 700.0, txn_date="2026-08-12")     # forgotten spend from last week

    assert db.current_balance(conn) == 50000.0


def test_same_day_entry_after_anchoring_does_count(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-20")
    add(conn, 700.0, txn_date="2026-08-20")     # spent later the same day

    assert db.current_balance(conn) == 49300.0


def test_same_day_entry_before_anchoring_does_not_count(conn):
    add(conn, 700.0, txn_date="2026-08-20")
    db.set_balance(conn, 50000.0, as_of_date="2026-08-20")   # figure already reflects it

    assert db.current_balance(conn) == 50000.0


def test_re_anchoring_discards_earlier_drift(conn):
    db.set_balance(conn, 50000.0, as_of_date="2026-08-01")
    add(conn, 1000.0, txn_date="2026-08-05")
    db.set_balance(conn, 42000.0, as_of_date="2026-08-10")   # the real figure

    assert db.current_balance(conn) == 42000.0


# --- chart series -----------------------------------------------------------

def test_balance_series_tracks_month_ends(conn):
    db.set_balance(conn, 10000.0, as_of_date="2026-07-01")
    add(conn, 1000.0, direction="credit", txn_date="2026-07-15")
    add(conn, 500.0, txn_date="2026-08-15")

    series = {s["month"]: s["balance"] for s in db.stats(conn, "2026-08")["balance_series"]}

    assert series["2026-07"] == 11000.0
    assert series["2026-08"] == 10500.0


def test_month_comparison_accumulates_both_months(conn):
    add(conn, 100.0, txn_date="2026-07-05")
    add(conn, 200.0, txn_date="2026-08-05")
    add(conn, 300.0, txn_date="2026-08-20")

    series = db.stats(conn, "2026-08")["month_comparison"]
    day_25 = next(d for d in series if d["day"] == 25)

    assert day_25["this_month"] == 500.0
    assert day_25["last_month"] == 100.0


def test_savings_rate_counts_investing_as_saved(conn):
    add(conn, 100000.0, direction="credit", category="Salary")
    add(conn, 25000.0, category="Groceries")
    add(conn, 25000.0, category="Investments")

    august = next(m for m in db.stats(conn, "2026-08")["monthly"] if m["month"] == "2026-08")

    assert august["savings_rate"] == 75.0      # investing is kept, not spent


def test_savings_rate_is_none_without_income(conn):
    add(conn, 500.0, category="Groceries")

    august = next(m for m in db.stats(conn, "2026-08")["monthly"] if m["month"] == "2026-08")

    assert august["savings_rate"] is None


def test_category_trends_exclude_investments(conn):
    add(conn, 1000.0, category="Groceries", txn_date="2026-07-10")
    add(conn, 5000.0, category="Investments", txn_date="2026-07-10")

    trends = db.stats(conn, "2026-08")["category_trends"]

    assert "Investments" not in trends["categories"]
    assert "Groceries" in trends["categories"]


# --- investment types and named holdings ------------------------------------

def add_investment(conn, amount, category, instrument=None, direction="debit",
                   txn_date="2026-08-15"):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": "BROKER", "category": category, "instrument": instrument,
    })


@pytest.mark.parametrize("category", ["PF", "Mutual Funds", "Stocks", "NPS", "Fixed Deposit"])
def test_every_investment_type_is_excluded_from_spending(conn, category):
    """The type is the category now, so each one has to be recognised."""
    add(conn, 1000.0, category="Groceries")
    add_investment(conn, 5000.0, category)

    stats = db.stats(conn, "2026-08")

    assert stats["summary"]["expense"] == 1000.0
    assert [c["category"] for c in stats["categories"]] == ["Groceries"]
    # Every type grows the corpus, whether or not the money passed through an
    # account on the way.
    assert stats["total_invested"] == 5000.0


# PF is deducted at source, so it's deliberately absent from the *monthly*
# Investments card even though it's in the corpus above — see test_at_source.py.
@pytest.mark.parametrize("category", ["Mutual Funds", "Stocks", "NPS", "Fixed Deposit"])
def test_investments_paid_from_an_account_show_in_the_monthly_card(conn, category):
    add_investment(conn, 5000.0, category)

    assert db.stats(conn, "2026-08")["summary"]["investment"] == 5000.0


def test_breakdown_groups_by_type(conn):
    add_investment(conn, 5000.0, "Mutual Funds")
    add_investment(conn, 3000.0, "Stocks")
    add_investment(conn, 2000.0, "Mutual Funds")

    by_type = {r["type"]: r["total"] for r in db.investment_breakdown(conn)["by_type"]}

    assert by_type == {"Mutual Funds": 7000.0, "Stocks": 3000.0}


def test_breakdown_names_the_holdings(conn):
    add_investment(conn, 5000.0, "Mutual Funds", "Parag Parikh Flexi Cap")
    add_investment(conn, 2000.0, "Mutual Funds", "Parag Parikh Flexi Cap")
    add_investment(conn, 3000.0, "Stocks", "INFY")

    holdings = {h["instrument"]: h for h in db.investment_breakdown(conn)["holdings"]}

    assert holdings["Parag Parikh Flexi Cap"]["total"] == 7000.0
    assert holdings["Parag Parikh Flexi Cap"]["count"] == 2
    assert holdings["Parag Parikh Flexi Cap"]["type"] == "Mutual Funds"
    assert holdings["INFY"]["total"] == 3000.0


def test_holdings_net_off_redemptions(conn):
    """Selling half a holding leaves half of it placed, matching total_invested."""
    add_investment(conn, 10000.0, "Stocks", "INFY")
    add_investment(conn, 4000.0, "Stocks", "INFY", direction="credit")

    holdings = db.investment_breakdown(conn)["holdings"]

    assert holdings[0]["total"] == 6000.0
    assert db.stats(conn, "2026-08")["total_invested"] == 6000.0


def test_fully_redeemed_holdings_drop_out(conn):
    add_investment(conn, 5000.0, "Stocks", "WIPRO")
    add_investment(conn, 5000.0, "Stocks", "WIPRO", direction="credit")

    breakdown = db.investment_breakdown(conn)

    assert breakdown["holdings"] == []
    assert breakdown["by_type"] == []


def test_uncategorized_holdings_are_simply_absent(conn):
    """An investment with no fund named still counts toward its type."""
    add_investment(conn, 5000.0, "Mutual Funds")

    breakdown = db.investment_breakdown(conn)

    assert breakdown["by_type"][0]["total"] == 5000.0
    assert breakdown["holdings"] == []


def test_instrument_suggestions_carry_their_type(conn):
    add_investment(conn, 5000.0, "Mutual Funds", "Parag Parikh Flexi Cap")
    add_investment(conn, 2000.0, "Mutual Funds", "Parag Parikh Flexi Cap")
    add_investment(conn, 3000.0, "Stocks", "INFY")

    suggestions = db.instrument_suggestions(conn)

    assert [s["instrument"] for s in suggestions] == ["Parag Parikh Flexi Cap", "INFY"]
    assert suggestions[0]["category"] == "Mutual Funds"
    assert suggestions[0]["uses"] == 2


def test_breakdown_reconciles_with_total_invested(conn):
    add_investment(conn, 5000.0, "Mutual Funds", "PPFCC")
    add_investment(conn, 3000.0, "Stocks", "INFY")
    add_investment(conn, 12000.0, "PF")

    breakdown = db.investment_breakdown(conn)

    assert sum(r["total"] for r in breakdown["by_type"]) == \
        db.stats(conn, "2026-08")["total_invested"]
