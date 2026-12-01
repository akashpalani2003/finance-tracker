"""Valuing mutual funds from their public daily prices.

The prices come from a free community API, so nothing here touches the network:
the fetcher is faked. What these pin down is the logic that turns purchases plus
prices into a value, and the two ways it could quietly mislead — guessing the
wrong fund, and counting a purchase twice.
"""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from backend import db, nav_sync

FUND = "Alpha Index Fund Direct Growth"
OTHER = "Beta Liquid Fund Direct Growth"


# --- schedule ---------------------------------------------------------------

SUNDAY = 6


def test_the_slot_is_the_latest_sunday_morning_that_has_passed():
    # Wednesday 4 Nov 2026 -> Sunday 1 Nov 10:00
    assert nav_sync.weekly_slot(datetime(2026, 11, 4, 9, 0), SUNDAY, "10:00") == datetime(2026, 11, 1, 10, 0)


def test_on_the_day_before_the_hour_it_is_still_last_weeks_slot():
    assert nav_sync.weekly_slot(datetime(2026, 11, 1, 9, 59), SUNDAY, "10:00") == datetime(2026, 10, 25, 10, 0)
    assert nav_sync.weekly_slot(datetime(2026, 11, 1, 10, 0), SUNDAY, "10:00") == datetime(2026, 11, 1, 10, 0)


def test_a_run_is_owed_until_the_latest_slot_has_been_served():
    now = datetime(2026, 11, 4, 12, 0)
    assert nav_sync.is_due(now, None, None, SUNDAY, "10:00")
    assert nav_sync.is_due(now, "2026-10-25T10:05:00", None, SUNDAY, "10:00")      # last week's
    assert not nav_sync.is_due(now, "2026-11-01T10:05:00", None, SUNDAY, "10:00")  # this week's


def test_a_failed_run_is_not_retried_every_tick():
    now = datetime(2026, 11, 4, 12, 0)
    assert not nav_sync.is_due(now, None, "2026-11-04T11:30:00", SUNDAY, "10:00")
    assert nav_sync.is_due(now, None, "2026-11-04T10:30:00", SUNDAY, "10:00")


# --- matching a name to a scheme -------------------------------------------

def cand(code, name):
    return {"schemeCode": code, "schemeName": name}


def test_the_direct_growth_scheme_is_picked_over_the_dividend_one():
    found = nav_sync.pick_scheme(FUND, [
        cand(1, "Alpha Index Fund - Direct Plan - IDCW"),
        cand(2, "Alpha Index Fund - Direct Plan - Growth"),
        cand(3, "Alpha Index Fund - Regular Plan - Growth"),
    ])
    assert found == 2


def test_a_longer_name_that_contains_this_one_is_a_different_fund():
    found = nav_sync.pick_scheme("Beta Liquid Fund Direct Growth", [
        cand(1, "Beta Gilt Plus - Liquid Plan - Growth - Direct Plan"),
        cand(2, "Beta Liquid Fund - Direct Plan - GROWTH"),
    ])
    assert found == 2


def test_two_equally_good_schemes_are_left_unresolved_rather_than_guessed():
    assert nav_sync.pick_scheme(FUND, [
        cand(1, "Alpha Index Fund - Direct Plan - Growth"),
        cand(2, "Alpha Index Fund - Direct - Growth"),
    ]) is None


def test_nothing_matching_is_none():
    assert nav_sync.pick_scheme(FUND, [cand(1, "Gamma Equity Fund - Direct Plan - Growth")]) is None


# --- funds published without a plan in the name ------------------------------

BARE = "Alpha Midcap Fund"
TYPED = "Alpha Midcap Fund Direct Growth"
LONGER = cand(9, "Alpha Large and Midcap Fund - Direct Plan - Growth")


def latest(code, nav, reinvest=None, day="30-10-2026"):
    return {"meta": {"scheme_code": code, "scheme_name": BARE, "isin_growth": f"INF{code}",
                     "isin_div_reinvestment": reinvest},
            "data": [{"date": day, "nav": str(nav)}]}


def unlabelled_fetcher(quotes, extra=(), calls=None):
    """A search that, like the real one, finds nothing labelled Direct under this
    exact name: only longer-named funds, and the identically named variants."""
    def fetch(path):
        if calls is not None:
            calls.append(path)
        if path.startswith("/mf/search"):
            if "direct" in path:
                return list(extra)
            return list(extra) + [cand(code, BARE) for code in quotes]
        return quotes[int(path.split("/")[2])]
    return fetch


FOUR = {1: latest(1, 106.9), 2: latest(2, 48.3, reinvest="INF2R"),
        3: latest(3, 123.7), 4: latest(4, 50.4, reinvest="INF4R")}


def test_the_dearer_growth_plan_is_the_direct_one():
    assert nav_sync.resolve_scheme(TYPED, unlabelled_fetcher(FOUR)) == 3


def test_a_longer_named_fund_is_not_taken_for_an_unlabelled_one():
    # alone in the Direct search, "Large and Midcap" used to be accepted
    assert nav_sync.resolve_scheme(TYPED, unlabelled_fetcher(FOUR, extra=[LONGER])) == 3


def test_a_lone_longer_name_still_resolves_when_the_short_one_is_not_published():
    assert nav_sync.resolve_scheme(TYPED, unlabelled_fetcher({}, extra=[LONGER])) == 9


def test_a_labelled_exact_name_needs_no_second_search():
    calls = []
    fetch = unlabelled_fetcher(FOUR, extra=[cand(7, "Alpha Midcap Fund - Direct Plan - Growth")],
                               calls=calls)
    assert nav_sync.resolve_scheme(TYPED, fetch) == 7
    assert len(calls) == 1


@pytest.mark.parametrize("quotes", [
    {1: latest(1, 106.9)},                                            # one plan only
    {1: latest(1, 106.9), 3: latest(3, 123.7), 5: latest(5, 130.0)},  # three: which pair?
    {1: latest(1, 106.9), 3: latest(3, 106.9)},                       # nothing to tell apart
    {1: latest(1, 10.5), 3: latest(3, 1005.0)},                       # not a Direct/Regular pair
    {1: latest(1, 106.9), 3: latest(3, 123.7, day="14-03-2017")},     # one of them is closed
    {1: latest(1, 106.9), 3: {"meta": {}, "data": []}},               # one can't be read
])
def test_anything_but_a_clear_pair_is_left_unresolved(quotes):
    assert nav_sync.resolve_scheme(TYPED, unlabelled_fetcher(quotes, extra=[LONGER])) is None


def test_a_labelled_plan_is_never_part_of_the_price_comparison():
    assert nav_sync.unlabelled_schemes(TYPED, [
        cand(1, BARE),
        cand(2, "Alpha Midcap Fund - Regular Plan - Growth"),
        cand(3, "Alpha Midcap Fund - IDCW"),
        cand(4, "Alpha Large and Midcap Fund"),
    ]) == [1]


# --- units ------------------------------------------------------------------

HISTORY = nav_sync.parse_history([
    {"date": "30-10-2026", "nav": "12.5"},    # Friday: the newest price
    {"date": "29-10-2026", "nav": "12.0"},
    {"date": "28-10-2026", "nav": "10.0"},
    {"date": "bad", "nav": "x"},
])


def test_history_is_sorted_oldest_first_and_junk_dropped():
    assert HISTORY == [("2026-10-28", 10.0), ("2026-10-29", 12.0), ("2026-10-30", 12.5)]


def test_a_purchase_gets_its_own_days_price():
    assert nav_sync.estimate_units([("2026-10-28", 1000.0)], HISTORY) == pytest.approx(100.0)


def test_a_weekend_purchase_gets_the_next_published_price():
    history = HISTORY + [("2026-11-02", 20.0)]
    assert nav_sync.estimate_units([("2026-10-31", 1000.0)], history) == pytest.approx(50.0)


def test_a_purchase_after_the_newest_price_is_left_out_not_guessed():
    assert nav_sync.estimate_units([("2026-11-01", 1000.0)], HISTORY) == 0.0


def test_a_redemption_takes_units_away():
    movements = [("2026-10-28", 1000.0), ("2026-10-29", -600.0)]
    assert nav_sync.estimate_units(movements, HISTORY) == pytest.approx(100.0 - 50.0)


def test_exact_units_cover_everything_up_to_their_date():
    movements = [("2026-10-28", 1000.0), ("2026-10-30", 250.0)]
    units = nav_sync.estimate_units(movements, HISTORY, override=90.0, override_as_of="2026-10-29")
    assert units == pytest.approx(90.0 + 250.0 / 12.5)      # the 28th is inside the override


# --- end to end against a database -----------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def buy(client, amount, day, instrument=FUND, direction="debit"):
    return client.post("/api/transactions", json={
        "amount": amount, "direction": direction, "txn_date": day, "counterparty": "BROKER",
        "category": "Mutual Funds", "instrument": instrument}).json()


def fake_fetcher(calls=None):
    schemes = {"alpha": [cand(11, "Alpha Index Fund - Direct Plan - Growth"),
                         cand(12, "Alpha Index Fund - Direct Plan - IDCW")]}

    def fetch(path):
        if calls is not None:
            calls.append(path)
        if path.startswith("/mf/search"):
            return schemes["alpha"] if "alpha" in path else []
        if path == "/mf/11":
            return {"data": [{"date": "30-10-2026", "nav": "12.5"},
                             {"date": "28-10-2026", "nav": "10.0"}]}
        raise AssertionError(f"unexpected request {path}")
    return fetch


def value_row(client, instrument=FUND):
    stats = client.get("/api/stats?month=2026-10").json()
    return next(h for h in stats["investments"]["holdings"] if h["instrument"] == instrument)


def test_a_fund_is_priced_from_its_purchases(client):
    buy(client, 1000, "2026-10-28")
    conn = db.get_conn()
    result = nav_sync.sync(conn, fake_fetcher())
    conn.close()
    assert result["status"] == "ok"
    row = value_row(client)
    assert row["value"] == pytest.approx(1250.0)       # 100 units at 12.5
    assert row["units"] == pytest.approx(100.0)
    assert row["valued_at"] == "2026-10-30"
    assert row["gain"] == pytest.approx(250.0)


def test_running_twice_does_not_stack_valuations(client):
    buy(client, 1000, "2026-10-28")
    for _ in range(2):
        conn = db.get_conn()
        nav_sync.sync(conn, fake_fetcher())
        conn.close()
    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM investment_valuations").fetchone()[0]
    conn.close()
    assert count == 1


def test_a_buy_after_the_newest_price_is_counted_once_at_cost(client):
    buy(client, 1000, "2026-10-28")
    buy(client, 500, "2026-11-01")               # a Sunday: no price published yet
    conn = db.get_conn()
    nav_sync.sync(conn, fake_fetcher())
    conn.close()
    row = value_row(client)
    assert row["value"] == pytest.approx(1250.0 + 500.0)     # 100 units priced, 500 at cost
    assert row["invested"] == 1500


def test_a_second_scan_resolves_the_scheme_only_once(client):
    buy(client, 1000, "2026-10-28")
    calls = []
    for _ in range(2):
        conn = db.get_conn()
        nav_sync.sync(conn, fake_fetcher(calls))
        conn.close()
    assert sum(p.startswith("/mf/search") for p in calls) == 1


def test_a_fund_with_no_clear_scheme_is_reported_and_left_unvalued(client):
    buy(client, 1000, "2026-10-28", instrument=OTHER)
    conn = db.get_conn()
    result = nav_sync.sync(conn, fake_fetcher())
    conn.close()
    assert result["unresolved"] == [OTHER]
    assert value_row(client, OTHER)["value"] is None
    assert client.get("/api/stats?month=2026-10").json()["investments"]["prices"]["unresolved"] == [OTHER]


def test_exact_units_replace_the_estimate(client):
    buy(client, 1000, "2026-10-28")
    conn = db.get_conn()
    nav_sync.save_scheme(conn, FUND, units=80.0, units_as_of="2026-10-29")
    nav_sync.sync(conn, fake_fetcher())
    conn.close()
    row = value_row(client)
    assert row["units"] == pytest.approx(80.0)
    assert row["units_exact"] is True
    assert row["value"] == pytest.approx(80.0 * 12.5)


def test_a_price_api_that_is_down_keeps_the_old_figure_and_says_why(client):
    buy(client, 1000, "2026-10-28")
    conn = db.get_conn()
    nav_sync.sync(conn, fake_fetcher())

    def down(path):
        raise ConnectionError("no route")

    result = nav_sync.sync(conn, down)
    conn.close()
    assert result["status"] == "error"
    row = value_row(client)
    assert row["value"] == pytest.approx(1250.0)
    assert "no route" in client.get("/api/stats?month=2026-10").json()["investments"]["prices"]["last_error"]


def test_the_scheme_endpoint_rejects_a_fund_that_does_not_exist(client):
    response = client.post("/api/investments/scheme", json={"instrument": "Nope", "units": 5})
    assert response.status_code == 404
