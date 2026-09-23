"""Reconciliation between provisional SMS alerts and authoritative statement rows.

The failure this guards against: importing a weekly statement that re-reports a
week of already-logged SMS transactions must not double the month's totals.
"""
import sqlite3

import pytest

from backend import db
from backend.ingest.reconcile import reconcile


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


def add(conn, source, txn_date, amount, direction="debit", counterparty=None, **extra):
    txn = {
        "txn_date": txn_date,
        "amount": amount,
        "direction": direction,
        "counterparty": counterparty,
        "raw_text": f"{source} {txn_date} {amount} {direction} {counterparty} {extra}",
        "source": source,
        "dedupe_hash": f"{source}-{txn_date}-{amount}-{direction}-{counterparty}-{len(extra)}-{id(extra)}",
    }
    txn.update(extra)
    db.insert_transaction(conn, txn)
    return conn.execute("SELECT MAX(id) AS id FROM transactions").fetchone()["id"]


def active(conn):
    return db.list_transactions(conn)


def test_sms_then_statement_merges_into_one_row(conn):
    add(conn, "sms", "2026-07-01", 250.0, counterparty="ZOMATO")
    add(conn, "statement", "2026-07-01", 250.0, counterparty="ZOMATO LTD")

    result = reconcile(conn)

    assert result["merged"] == 1
    rows = active(conn)
    assert len(rows) == 1
    assert rows[0]["source"] == "statement"
    assert rows[0]["counterparty"] == "ZOMATO LTD"


def test_statement_arriving_before_sms_still_merges(conn):
    add(conn, "statement", "2026-07-01", 250.0, counterparty="ZOMATO LTD")
    add(conn, "sms", "2026-07-01", 250.0, counterparty="ZOMATO")

    assert reconcile(conn)["merged"] == 1
    assert len(active(conn)) == 1


def test_user_annotations_survive_the_merge(conn):
    sms_id = add(conn, "sms", "2026-07-01", 250.0, counterparty="ZOMATO")
    db.update_transaction(conn, sms_id, {"category": "Food & Dining", "note": "team lunch"})
    add(conn, "statement", "2026-07-01", 250.0, counterparty="ZOMATO LTD")

    result = reconcile(conn)

    assert result["annotations_moved"] == 1
    survivor = active(conn)[0]
    assert survivor["category"] == "Food & Dining"
    assert survivor["note"] == "team lunch"


def test_statement_annotation_is_not_overwritten(conn):
    sms_id = add(conn, "sms", "2026-07-01", 250.0)
    db.update_transaction(conn, sms_id, {"category": "Other"})
    stmt_id = add(conn, "statement", "2026-07-01", 250.0)
    db.update_transaction(conn, stmt_id, {"category": "Groceries"})

    reconcile(conn)

    assert active(conn)[0]["category"] == "Groceries"


def test_counterparty_falls_back_to_sms_when_statement_lacks_one(conn):
    add(conn, "sms", "2026-07-01", 250.0, counterparty="merchant@okaxis")
    add(conn, "statement", "2026-07-01", 250.0, counterparty=None)

    reconcile(conn)

    assert active(conn)[0]["counterparty"] == "merchant@okaxis"


@pytest.mark.parametrize("stmt_date,should_merge", [
    ("2026-07-03", True),    # +2 days, at the window edge
    ("2026-06-29", True),    # -2 days
    ("2026-07-04", False),   # +3 days, outside
])
def test_match_window_boundaries(conn, stmt_date, should_merge):
    add(conn, "sms", "2026-07-01", 250.0)
    add(conn, "statement", stmt_date, 250.0)

    reconcile(conn)

    assert len(active(conn)) == (1 if should_merge else 2)


def test_direction_mismatch_never_merges(conn):
    add(conn, "sms", "2026-07-01", 250.0, direction="debit")
    add(conn, "statement", "2026-07-01", 250.0, direction="credit")

    assert reconcile(conn)["merged"] == 0
    assert len(active(conn)) == 2


def test_two_identical_same_day_transactions_pair_off_one_to_one(conn):
    # Two ₹50 coffees on the same day: both SMS rows and both statement rows
    # are real, so the result must be two transactions, not one or four.
    add(conn, "sms", "2026-07-01", 50.0, counterparty="CAFE")
    add(conn, "sms", "2026-07-01", 50.0, counterparty="CAFE")
    add(conn, "statement", "2026-07-01", 50.0, counterparty="CAFE COFFEE DAY")
    add(conn, "statement", "2026-07-01", 50.0, counterparty="CAFE COFFEE DAY")

    assert reconcile(conn)["merged"] == 2
    rows = active(conn)
    assert len(rows) == 2
    assert all(r["source"] == "statement" for r in rows)


def test_unmatched_sms_survives_when_statement_has_fewer_rows(conn):
    add(conn, "sms", "2026-07-01", 50.0)
    add(conn, "sms", "2026-07-01", 50.0)
    add(conn, "statement", "2026-07-01", 50.0)

    assert reconcile(conn)["merged"] == 1
    assert len(active(conn)) == 2  # one merged, one still SMS-only


def test_statement_only_transaction_is_kept(conn):
    # The whole point of statements: catching what SMS never reported.
    add(conn, "statement", "2026-07-01", 999.0, counterparty="MISSED BY SMS")

    reconcile(conn)

    assert [r["counterparty"] for r in active(conn)] == ["MISSED BY SMS"]


def test_annotation_lands_on_the_closest_dated_statement_row(conn):
    # An earlier statement row must not grab an alert that belongs to a same-day
    # one, or the user's note ends up attached to the wrong transaction.
    add(conn, "statement", "2026-07-01", 250.0, counterparty="EARLIER")
    add(conn, "statement", "2026-07-02", 250.0, counterparty="SAME DAY")
    sms_id = add(conn, "sms", "2026-07-02", 250.0)
    db.update_transaction(conn, sms_id, {"note": "belongs to the 2nd"})

    reconcile(conn)

    annotated = [r for r in active(conn) if r["note"]]
    assert len(annotated) == 1
    assert annotated[0]["counterparty"] == "SAME DAY"


def test_reconcile_is_idempotent(conn):
    add(conn, "sms", "2026-07-01", 250.0)
    add(conn, "statement", "2026-07-01", 250.0)

    first = reconcile(conn)
    second = reconcile(conn)

    assert first["merged"] == 1
    assert second["merged"] == 0
    assert len(active(conn)) == 1


def test_overlapping_weekly_statements_do_not_double_count(conn):
    add(conn, "sms", "2026-07-01", 250.0)
    add(conn, "statement", "2026-07-01", 250.0, ref="UPI551912345678")
    reconcile(conn)
    # Next week's export re-reports the same transaction; the ref guard in
    # insert_transaction rejects it before reconciliation is even needed.
    add(conn, "statement", "2026-07-01", 250.0, ref="UPI551912345678")

    reconcile(conn)

    assert len(active(conn)) == 1


def test_stats_exclude_superseded_rows(conn):
    add(conn, "sms", "2026-07-01", 250.0, direction="debit")
    add(conn, "statement", "2026-07-01", 250.0, direction="debit")
    add(conn, "statement", "2026-07-02", 1000.0, direction="credit")

    reconcile(conn)
    stats = db.stats(conn, "2026-07")

    assert stats["summary"]["expense"] == 250.0
    assert stats["summary"]["income"] == 1000.0
    assert stats["summary"]["net"] == 750.0
    assert sum(c["total"] for c in stats["categories"]) == 250.0


def test_rows_missing_date_or_amount_are_left_alone(conn):
    add(conn, "sms", None, None, direction=None, needs_review=True)
    add(conn, "statement", "2026-07-01", 250.0)

    assert reconcile(conn)["merged"] == 0


def test_coverage_reports_verified_through_and_gaps(conn):
    db.record_statement_period(conn, "2026-07-01", "2026-07-07", "week 1")
    db.record_statement_period(conn, "2026-07-08", "2026-07-14", "week 2")  # adjacent
    db.record_statement_period(conn, "2026-07-20", "2026-07-25", "week 4")  # gap before

    cov = db.coverage(conn)

    assert cov["verified_through"] == "2026-07-25"
    assert cov["periods"] == [
        {"start_date": "2026-07-01", "end_date": "2026-07-14"},
        {"start_date": "2026-07-20", "end_date": "2026-07-25"},
    ]
    assert cov["gaps"] == [{"start_date": "2026-07-15", "end_date": "2026-07-19"}]


def test_unconfirmed_lists_only_unmatched_alerts_inside_covered_dates(conn):
    db.record_statement_period(conn, "2026-07-01", "2026-07-07", "week 1")
    add(conn, "sms", "2026-07-02", 250.0, counterparty="MATCHED")
    add(conn, "statement", "2026-07-02", 250.0, counterparty="MATCHED")
    add(conn, "sms", "2026-07-03", 77.0, counterparty="NO STATEMENT ROW")
    add(conn, "sms", "2026-07-30", 88.0, counterparty="OUTSIDE COVERAGE")
    reconcile(conn)

    unconfirmed = db.list_unconfirmed(conn)

    assert [r["counterparty"] for r in unconfirmed] == ["NO STATEMENT ROW"]
    assert db.coverage(conn)["unconfirmed_count"] == 1
