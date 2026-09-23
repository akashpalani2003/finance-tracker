"""Net-worth sampling, and the anchor in force at each sampled date.

The trap this file exists to guard: both chart series used to resolve the anchor
once and apply it to every point, so any date at or before the newest anchor
reported that anchor's figure. With one point a month it barely showed; at four
it is a flat line and then a step. Re-anchoring writes history — every figure the
user has entered says what the balance really was that day — so a point has to
read through the anchor that was in force when it happened.
"""
import sqlite3
from datetime import date

import pytest

from backend import db


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


def add(conn, amount, direction="debit", category=None, txn_date="2026-07-10",
        own_share=None):
    return db.create_transaction(conn, {
        "txn_date": txn_date, "amount": amount, "direction": direction,
        "counterparty": "TEST", "category": category, "own_share": own_share,
    })


def net_worth(conn, month="2026-07"):
    return {r["date"]: r for r in db.stats(conn, month)["net_worth_series"]}


# --- the sample dates -----------------------------------------------------

def test_a_past_month_gets_four_points_on_fixed_days():
    assert db._sample_dates(["2026-07"]) == [
        "2026-07-01", "2026-07-08", "2026-07-16", "2026-07-24"]


def test_the_first_of_the_month_is_always_a_point():
    for month in ["2026-01", "2026-02", "2026-07", "2026-08"]:
        assert db._sample_dates([month])[0] == f"{month}-01"


def test_february_keeps_all_four_points():
    """The reason the days stop at 24 — a 28-day month must not lose one."""
    assert len(db._sample_dates(["2026-02"])) == 4


def test_no_gap_ever_exceeds_eight_days(conn):
    """Even spacing is the point: an irregular gap on a line chart reads as a
    change of slope that never happened. 1/8/15/22 would leave ten days across
    each month boundary."""
    dates = [date.fromisoformat(d) for d in db._sample_dates(["2026-07", "2026-08", "2026-09"])]
    gaps = [(b - a).days for a, b in zip(dates, dates[1:])]
    assert max(gaps) <= 8


def test_nothing_is_sampled_in_the_future():
    today = date.today().isoformat()
    dates = db._sample_dates([today[:7]])
    assert dates, "the current month should still yield its elapsed points"
    assert all(d <= today for d in dates)


# --- the anchor in force --------------------------------------------------

def test_a_date_before_the_newest_anchor_uses_the_anchor_from_then(conn):
    """The regression this file is named for. Before the fix every date here
    reported 60000, the newest figure, including the day 100000 was recorded."""
    db.set_balance(conn, 100000.0, as_of_date="2026-07-01")
    add(conn, 40000.0, txn_date="2026-07-10")
    db.set_balance(conn, 60000.0, as_of_date="2026-07-20")

    assert db.balance_at(conn, "2026-07-01") == 100000.0
    assert db.balance_at(conn, "2026-07-16") == 60000.0
    assert db.balance_at(conn, "2026-07-24") == 60000.0


def test_the_series_carries_that_history(conn):
    db.set_balance(conn, 100000.0, as_of_date="2026-07-01")
    add(conn, 40000.0, txn_date="2026-07-10")
    db.set_balance(conn, 60000.0, as_of_date="2026-07-20")

    points = net_worth(conn)
    assert points["2026-07-01"]["bank"] == 100000.0
    assert points["2026-07-24"]["bank"] == 60000.0


def test_two_anchors_on_one_day_resolve_by_which_came_second(conn):
    """Re-anchoring twice in a day is ordinary — correcting a typo. The later
    insert wins, which is what after_txn_id already encodes."""
    db.set_balance(conn, 90000.0, as_of_date="2026-07-06")
    db.set_balance(conn, 80000.0, as_of_date="2026-07-06")
    assert db.balance_at(conn, "2026-07-08") == 80000.0


def test_a_date_before_every_anchor_unwinds_back_to_the_first(conn):
    """You had more before you spent it — the figure is recoverable by undoing
    the activity in between, which is better than reporting the anchor flat."""
    add(conn, 5000.0, txn_date="2026-07-05")
    db.set_balance(conn, 95000.0, as_of_date="2026-07-10")
    assert db.balance_at(conn, "2026-07-01") == 100000.0


def test_the_balance_is_unknowable_with_no_anchor_at_all(conn):
    add(conn, 5000.0, txn_date="2026-07-05")
    assert db.balance_at(conn, "2026-07-08") is None
    assert db.stats(conn, "2026-07")["net_worth_series"] == []


def test_the_current_balance_still_uses_the_newest_anchor(conn):
    """Only the chart series look backwards. Today's figure follows from the most
    recent thing the user said, not from an older anchor."""
    db.set_balance(conn, 100000.0, as_of_date="2026-07-01")
    db.set_balance(conn, 60000.0, as_of_date="2026-07-20")
    assert db.current_balance(conn) == 60000.0


# --- the Splitwise position gets the same treatment -----------------------

def test_the_splitwise_position_uses_the_anchor_from_then(conn):
    db.set_balance(conn, 100000.0, as_of_date="2026-07-01")
    db.set_splitwise(conn, 2400.0, as_of_date="2026-07-01")
    add(conn, 3000.0, txn_date="2026-07-10", own_share=1000.0)
    db.set_splitwise(conn, 500.0, as_of_date="2026-07-20")

    assert db.splitwise_position_at(conn, "2026-07-01") == 2400.0
    assert db.splitwise_position_at(conn, "2026-07-16") == 4400.0
    assert db.splitwise_position_at(conn, "2026-07-24") == 500.0
    assert db.current_splitwise(conn) == 500.0


def test_an_unanchored_splitwise_position_still_accumulates(conn):
    """Same as current_splitwise: useful from the first split dinner rather than
    only after a visit to the app."""
    add(conn, 3000.0, txn_date="2026-07-10", own_share=1000.0)
    assert db.splitwise_position_at(conn, "2026-07-16") == 2000.0
    assert db.splitwise_position_at(conn, "2026-07-01") == 0.0


def test_a_splitwise_anchor_ordered_by_date_not_insert_order(conn):
    """The old lookup ordered by id alone, so a correction entered late carrying
    an earlier date would outrank a genuinely newer anchor."""
    db.set_splitwise(conn, 500.0, as_of_date="2026-07-20")
    db.set_splitwise(conn, 2400.0, as_of_date="2026-07-01")   # entered later, dated earlier
    assert db.current_splitwise(conn) == 500.0


# --- the whole figure -----------------------------------------------------

def test_net_worth_is_bank_plus_splitwise_plus_investments_at_each_point(conn):
    db.set_balance(conn, 100000.0, as_of_date="2026-07-01")
    db.set_splitwise(conn, 2400.0, as_of_date="2026-07-01")
    add(conn, 10000.0, category="Mutual Funds", txn_date="2026-07-05")

    point = net_worth(conn)["2026-07-08"]
    assert point["bank"] == 90000.0
    assert point["splitwise"] == 2400.0
    assert point["investments"] == 10000.0
    assert point["net_worth"] == 102400.0
