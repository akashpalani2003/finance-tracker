"""Marking investments to market: what a category is worth vs what went into it.

The trap this file exists to guard: a valuation is an *observation*, not a
transaction. Recording one must move no balance, no Expenses and no Splitwise
position — and a category nobody has valued must report None, never 0, because
"not looked up" and "worth nothing" are different claims about real money.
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


def buy(client, amount, category="Mutual Funds", txn_date="2026-07-01", **extra):
    body = {"amount": amount, "direction": "debit", "txn_date": txn_date,
            "counterparty": "GROWW", "category": category}
    body.update(extra)
    return client.post("/api/transactions", json=body).json()


def value(client, category, amount, **extra):
    body = {"category": category, "value": amount}
    body.update(extra)
    return client.post("/api/investments/value", json=body)


def by_type(client, category, month="2026-07"):
    stats = client.get(f"/api/stats?month={month}").json()
    return next(r for r in stats["investments"]["by_type"] if r["type"] == category)


# --- the basic claim ------------------------------------------------------

def test_a_category_with_no_valuation_reports_none_not_zero(client):
    buy(client, 10000)
    row = by_type(client, "Mutual Funds")
    assert row["invested"] == 10000
    assert row["value"] is None
    assert row["gain"] is None


def test_a_valuation_shows_the_gain_against_what_went_in(client):
    buy(client, 10000)
    value(client, "Mutual Funds", 11500)
    row = by_type(client, "Mutual Funds")
    assert row["invested"] == 10000
    assert row["value"] == 11500
    assert row["gain"] == 1500


def test_a_loss_is_reported_as_a_negative_gain(client):
    buy(client, 10000)
    value(client, "Mutual Funds", 8800)
    assert by_type(client, "Mutual Funds")["gain"] == -1200


def test_the_newest_valuation_wins(client):
    buy(client, 10000)
    value(client, "Mutual Funds", 11000)
    value(client, "Mutual Funds", 12000)
    assert by_type(client, "Mutual Funds")["value"] == 12000


def test_each_category_is_valued_separately(client):
    buy(client, 10000, category="Mutual Funds")
    buy(client, 40000, category="PF")
    value(client, "Mutual Funds", 11000)
    assert by_type(client, "Mutual Funds")["value"] == 11000
    assert by_type(client, "PF")["value"] is None


# --- rolling forward ------------------------------------------------------

def test_a_later_contribution_raises_the_value_and_leaves_the_gain_alone(client):
    """A ₹5,000 SIP makes the corpus ₹5,000 bigger; it doesn't make it perform.
    Only a new valuation can move the gain, because only the market can."""
    buy(client, 10000)
    value(client, "Mutual Funds", 11500, as_of_date="2026-07-01")
    buy(client, 5000, txn_date="2026-07-20")
    row = by_type(client, "Mutual Funds")
    assert row["invested"] == 15000
    assert row["value"] == 16500
    assert row["gain"] == 1500


def test_a_back_dated_contribution_does_not_move_the_value(client):
    """The figure you copied off the statement already included it."""
    buy(client, 10000)
    value(client, "Mutual Funds", 11500, as_of_date="2026-07-15")
    buy(client, 5000, txn_date="2026-07-10")
    assert by_type(client, "Mutual Funds")["value"] == 11500


def test_a_redemption_lowers_the_value(client):
    buy(client, 10000)
    value(client, "Mutual Funds", 11500, as_of_date="2026-07-01")
    client.post("/api/transactions", json={
        "amount": 4000, "direction": "credit", "txn_date": "2026-07-20",
        "counterparty": "GROWW", "category": "Mutual Funds"})
    assert by_type(client, "Mutual Funds")["value"] == 7500


# --- a valuation is not a transaction -------------------------------------

def test_valuing_moves_no_balance_and_no_spending_figure(client):
    client.post("/api/balance", json={"balance": 100000, "as_of_date": "2026-07-01"})
    buy(client, 10000)
    before = client.get("/api/stats?month=2026-07").json()
    value(client, "Mutual Funds", 11500)
    after = client.get("/api/stats?month=2026-07").json()
    assert after["balance"] == before["balance"]
    assert after["summary"] == before["summary"]
    assert after["splitwise"] == before["splitwise"]
    assert after["total_invested"] == before["total_invested"]


def test_valuing_creates_no_transaction(client):
    buy(client, 10000)
    value(client, "Mutual Funds", 11500)
    assert len(client.get("/api/transactions?month=2026-07").json()) == 1


# --- the portfolio roll-up ------------------------------------------------

def test_the_portfolio_total_only_counts_types_that_were_valued(client):
    """Adding unvalued cost to the value side would read as a loss of exactly
    that amount — an unlooked-up PF must not look like it lost everything."""
    buy(client, 10000, category="Mutual Funds")
    buy(client, 40000, category="PF")
    value(client, "Mutual Funds", 11500)
    inv = client.get("/api/stats?month=2026-07").json()["investments"]
    assert inv["invested_total"] == 50000
    assert inv["portfolio_value"] == 11500
    assert inv["portfolio_gain"] == 1500
    assert inv["partially_valued"] is True


def test_a_fully_valued_portfolio_is_not_flagged_partial(client):
    buy(client, 10000, category="Mutual Funds")
    buy(client, 40000, category="PF")
    value(client, "Mutual Funds", 11500)
    value(client, "PF", 41000)
    inv = client.get("/api/stats?month=2026-07").json()["investments"]
    assert inv["portfolio_value"] == 52500
    assert inv["portfolio_gain"] == 2500
    assert inv["partially_valued"] is False


def test_nothing_valued_means_no_portfolio_figure(client):
    buy(client, 10000)
    inv = client.get("/api/stats?month=2026-07").json()["investments"]
    assert inv["portfolio_value"] is None
    assert inv["portfolio_gain"] is None


# --- validation -----------------------------------------------------------

def test_a_non_investment_category_is_refused(client):
    """Valuing 'Groceries' would report a gain on money that was simply spent."""
    assert value(client, "Groceries", 500).status_code == 400


def test_a_negative_value_is_refused(client):
    assert value(client, "Mutual Funds", -100).status_code == 400


def test_a_zero_value_is_allowed(client):
    """A fully redeemed holding really is worth nothing."""
    buy(client, 10000)
    assert value(client, "Mutual Funds", 0).status_code == 200
    assert by_type(client, "Mutual Funds")["gain"] == -10000


def test_an_at_source_pf_can_be_valued(client):
    """PF is the case this feature most exists for, and it never touches the bank."""
    buy(client, 21600, category="PF")
    value(client, "PF", 23000)
    row = by_type(client, "PF")
    assert row["invested"] == 21600
    assert row["gain"] == 1400


# --- holdings-level valuation ---------------------------------------------

def hold(client, instrument, amount, category="Mutual Funds", txn_date="2026-07-01"):
    return client.post("/api/transactions", json={
        "amount": amount, "direction": "debit", "txn_date": txn_date,
        "counterparty": "GROWW", "category": category, "instrument": instrument}).json()


def holdings(client, month="2026-07"):
    stats = client.get(f"/api/stats?month={month}").json()
    return {h["instrument"]: h for h in stats["investments"]["holdings"]}


def test_a_single_fund_can_be_valued_on_its_own(client):
    hold(client, "Parag Parikh Flexi Cap", 10000)
    hold(client, "Quant Small Cap", 5000)
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap")
    rows = holdings(client)
    assert rows["Parag Parikh Flexi Cap"]["gain"] == 2000
    assert rows["Quant Small Cap"]["value"] is None
    assert rows["Quant Small Cap"]["gain"] is None


def test_an_unvalued_fund_falls_back_to_cost_in_the_category_total(client):
    """Rule 2: never claim a holding is worth nothing because nobody looked."""
    hold(client, "Parag Parikh Flexi Cap", 10000)
    hold(client, "Quant Small Cap", 5000)
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap")
    row = by_type(client, "Mutual Funds")
    assert row["value"] == 17000          # 12000 valued + 5000 at cost
    assert row["gain"] == 2000


def test_a_category_valuation_overrides_its_holdings(client):
    """Rule 1: the figure off the statement covers the whole type."""
    hold(client, "Parag Parikh Flexi Cap", 10000)
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap")
    value(client, "Mutual Funds", 40000)
    assert by_type(client, "Mutual Funds")["value"] == 40000


def test_money_in_the_category_with_no_fund_named_counts_at_cost(client):
    hold(client, "Parag Parikh Flexi Cap", 10000)
    buy(client, 3000)                     # no instrument
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap")
    assert by_type(client, "Mutual Funds")["value"] == 15000


def test_valuing_no_holding_leaves_the_category_unvalued(client):
    hold(client, "Parag Parikh Flexi Cap", 10000)
    assert by_type(client, "Mutual Funds")["value"] is None


def test_a_holding_valuation_rolls_forward_with_later_buys(client):
    hold(client, "Parag Parikh Flexi Cap", 10000)
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap",
          as_of_date="2026-07-01")
    hold(client, "Parag Parikh Flexi Cap", 5000, txn_date="2026-07-20")
    rows = holdings(client)
    assert rows["Parag Parikh Flexi Cap"]["value"] == 17000
    assert rows["Parag Parikh Flexi Cap"]["gain"] == 2000


def test_one_funds_valuation_does_not_leak_into_another(client):
    hold(client, "Parag Parikh Flexi Cap", 10000)
    hold(client, "Quant Small Cap", 10000)
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap")
    assert holdings(client)["Quant Small Cap"]["value"] is None


def test_a_holding_valuation_does_not_answer_for_the_category_level(client):
    """latest_valuation(category) must mean the category's own row, not any row
    inside it — an = comparison against NULL would quietly return nothing."""
    hold(client, "Parag Parikh Flexi Cap", 10000)
    value(client, "Mutual Funds", 12000, instrument="Parag Parikh Flexi Cap")
    row = by_type(client, "Mutual Funds")
    assert row["valued_at"] is None       # rolled up, so no single as-of date
    assert row["value"] == 12000


# --- net worth over time --------------------------------------------------

def series(client, month="2026-07"):
    """Keyed by sample date — there are four points a month now, so indexing by
    month would silently keep only the last one."""
    return {r["date"]: r
            for r in client.get(f"/api/stats?month={month}").json()["net_worth_series"]}


def test_there_is_no_net_worth_line_until_the_bank_balance_is_anchored(client):
    """A net worth missing its largest component is worse than no chart."""
    buy(client, 10000)
    assert series(client) == {}


def test_net_worth_adds_bank_splitwise_and_investments(client):
    client.post("/api/balance", json={"balance": 100000, "as_of_date": "2026-07-01"})
    buy(client, 10000, txn_date="2026-07-05")
    client.post("/api/transactions", json={
        "amount": 3000, "direction": "debit", "txn_date": "2026-07-06",
        "counterparty": "DINNER", "own_share": 1000})
    value(client, "Mutual Funds", 11500, as_of_date="2026-07-10")
    row = series(client)["2026-07-16"]
    # 100000 anchored, less 10000 invested and 3000 fronted for dinner
    assert row["bank"] == 87000
    assert row["splitwise"] == 2000
    assert row["investments"] == 11500
    assert row["net_worth"] == 100500


def test_investments_fall_back_to_cost_before_they_were_ever_valued(client):
    client.post("/api/balance", json={"balance": 100000, "as_of_date": "2026-07-01"})
    buy(client, 10000, txn_date="2026-07-05")
    assert series(client)["2026-07-24"]["investments"] == 10000


def test_a_valuation_does_not_rewrite_earlier_months(client):
    """A figure recorded in August says nothing about what July was worth."""
    client.post("/api/balance", json={"balance": 100000, "as_of_date": "2026-07-01"})
    buy(client, 10000, txn_date="2026-07-05")
    client.post("/api/transactions", json={
        "amount": 1, "direction": "debit", "txn_date": "2026-08-02",
        "counterparty": "X", "category": "Other"})
    value(client, "Mutual Funds", 18000, as_of_date="2026-08-15")
    rows = series(client, month="2026-08")
    assert rows["2026-07-24"]["investments"] == 10000   # cost, not hindsight
    assert rows["2026-08-08"]["investments"] == 10000   # still before the valuation
    assert rows["2026-08-16"]["investments"] == 18000


def test_the_net_worth_line_agrees_with_the_insights_table(client):
    """Two code paths computed the same figure and disagreed: the chart counted a
    holdings-valued category at cost while the table showed its value. Same
    precedence for both, or the dashboard contradicts itself."""
    client.post("/api/balance", json={"balance": 100000, "as_of_date": "2026-07-01"})
    hold(client, "Parag Parikh Flexi Cap", 25000, txn_date="2026-07-02")
    hold(client, "Quant Small Cap", 15000, txn_date="2026-07-03")
    value(client, "Mutual Funds", 28400, instrument="Parag Parikh Flexi Cap",
          as_of_date="2026-07-10")
    table = by_type(client, "Mutual Funds")["value"]
    chart = series(client)["2026-07-16"]["investments"]
    assert table == 43400          # 28400 valued + 15000 at cost
    assert chart == table
