"""Valuing stocks from their public share prices.

The price source is free and unofficial, so nothing here touches the network: the
fetcher is faked and every ticker and amount is made up. What these pin down is
the logic that turns holdings plus a price into a value, and the ways it could
quietly mislead: naming the wrong company, valuing on a partial share count, and
counting a recent buy twice.
"""
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from backend import db, stock_sync

ACME = "Acme Widgets"
BETA = "Beta Power Corpn."


def quote(symbol, short, long=None, kind="EQUITY"):
    return {"symbol": symbol, "shortname": short, "longname": long or short, "quoteType": kind}


# --- matching a name to a symbol -------------------------------------------

def test_the_nse_listing_is_picked_over_the_bse_one():
    assert stock_sync.pick_symbol(ACME, [
        quote("ACME.BO", "ACME WIDGETS LTD"),
        quote("ACME.NS", "ACME WIDGETS LIMITED"),
    ]) == "ACME.NS"


def test_a_longer_name_that_contains_this_one_is_a_different_company():
    assert stock_sync.pick_symbol("Gamma", [
        quote("GAMMAGRN.NS", "GAMMA GREEN ENERGY LIMITED"),
        quote("GAMMA.NS", "GAMMA LTD"),
    ]) == "GAMMA.NS"


def test_a_bracketed_alias_is_not_required_to_match():
    assert stock_sync.pick_symbol("Delta (Oldname)", [quote("DELTA.NS", "DELTA LIMITED")]) == "DELTA.NS"


def test_an_abbreviated_short_name_still_matches_through_its_prefix():
    assert stock_sync.pick_symbol("Nippon Gold ETF", [
        quote("NGOLD.NS", "NIP GOLD ETF", kind="ETF")]) == "NGOLD.NS"


def test_a_corpn_style_name_searches_without_the_noise_word():
    assert stock_sync.wanted_words(BETA) == ["beta", "power"]
    assert stock_sync.pick_symbol(BETA, [quote("BETAPWR.NS", "BETA POWER CORP. LTD.")]) == "BETAPWR.NS"


def test_a_short_name_is_not_taken_for_a_longer_company_that_contains_it():
    assert stock_sync.pick_symbol("Acme", [quote("ACMESOLAR.NS", "ACME SOLAR HOLDINGS LTD")]) is None
    # while a broker's shortened name still finds the fuller listing
    assert stock_sync.pick_symbol("Milky Mist Dairy", [
        quote("MILKYMIST.NS", "MILKY MIST DAIRY FOOD L", "Milky Mist Dairy Food Limited")]) == "MILKYMIST.NS"


def test_two_equally_good_listings_are_left_unresolved():
    assert stock_sync.pick_symbol(ACME, [
        quote("ACME1.NS", "ACME WIDGETS LTD"), quote("ACME2.NS", "ACME WIDGETS LIMITED")]) is None


def test_nothing_matching_and_non_equities_are_none():
    assert stock_sync.pick_symbol(ACME, [quote("OTHER.NS", "OTHER LTD")]) is None
    assert stock_sync.pick_symbol(ACME, [quote("ACME.NS", "ACME WIDGETS LTD", kind="FUTURE")]) is None


def test_a_name_that_is_the_symbol_is_that_listing():
    listings = [quote("ZORO.NS", "PARENT VENTURES L", "Parent Ventures Limited"),
                quote("ZOROGOLD.NS", "ZORO GOLD ETF", kind="ETF")]
    assert stock_sync.pick_symbol("Zoro", listings) == "ZORO.NS"
    assert stock_sync.pick_symbol("Zoro", [quote("ZORO.BO", "PARENT VENTURES L")]) is None


def test_abbreviated_and_cut_off_words_are_not_extra_words():
    assert stock_sync.pick_symbol("Omega Defence", [quote(
        "OMEGA.NS", "OMEGA DEF AND SPCE TECH L",
        "Omega Defence and Space Technologies Limited")]) == "OMEGA.NS"


def searching(answers, calls):
    def fetch(kind, arg):
        calls.append(arg)
        return answers.get(arg, [])
    return fetch


SIGMA_PORTS = quote("SIGMAPORTS.NS", "SIGMA PORT & SEZ LTD",
                    "Sigma Ports and Special Economic Zone Limited")


def test_a_cut_off_name_is_searched_again_with_fewer_words():
    calls = []
    found = stock_sync.resolve_symbol(
        "Sigma Ports &Special", searching({"sigma ports": [SIGMA_PORTS]}, calls))
    assert found == "SIGMAPORTS.NS"
    assert calls == ["sigma ports special"] * 2 + ["sigma ports"]


def test_an_empty_answer_is_asked_again():
    answers = iter([[], [quote("ACME.NS", "ACME WIDGETS LTD")]])
    assert stock_sync.resolve_symbol(ACME, lambda kind, arg: next(answers)) == "ACME.NS"


def test_a_plural_the_company_does_not_use_still_matches():
    calls = []
    answers = {"kappa": [
        quote("KAPPAENER.NS", "KAPPA ENERGIES LIMITED"),
        quote("KAPPARTL.NS", "KAPPA RENEWABLE TECH LTD", "Kappa Renewable Technologies Limited")]}
    assert stock_sync.resolve_symbol(
        "Kappa Renewables", searching(answers, calls)) == "KAPPARTL.NS"


def test_a_shorter_search_still_needs_every_word_of_the_name():
    calls = []
    answers = {"sigma": [quote("SIGMA.NS", "SIGMA LTD")]}
    assert stock_sync.resolve_symbol("Sigma Cables", searching(answers, calls)) is None


def test_a_tie_is_not_broken_by_asking_for_less():
    calls = []
    answers = {"acme widgets": [quote("ACME1.NS", "ACME WIDGETS LTD"),
                                quote("ACME2.NS", "ACME WIDGETS LIMITED")],
               "acme": [quote("ACME1.NS", "ACME WIDGETS LTD")]}
    assert stock_sync.resolve_symbol(ACME, searching(answers, calls)) is None
    assert calls == ["acme widgets"]


def test_a_typed_symbol_is_on_the_nse_unless_it_says_otherwise():
    assert stock_sync.full_symbol(" powergrid ") == "POWERGRID.NS"
    assert stock_sync.full_symbol("acme.bo") == "ACME.BO"
    assert stock_sync.full_symbol("  ") == ""


# --- price ------------------------------------------------------------------

def chart(price, when, currency="INR", offset=19800):
    return {"meta": {"currency": currency, "regularMarketPrice": price,
                     "regularMarketTime": int(when.timestamp()), "gmtoffset": offset}}


def test_the_price_date_is_read_in_the_exchange_time_zone():
    # 20:00 UTC on the 6th is 01:30 IST on the 7th
    when = datetime(2026, 11, 6, 20, 0, tzinfo=timezone.utc)
    assert stock_sync.latest_price(chart(100.5, when)) == ("2026-11-07", 100.5)


def test_a_price_in_another_currency_is_refused():
    with pytest.raises(ValueError):
        stock_sync.latest_price(chart(10.0, datetime(2026, 11, 6, tzinfo=timezone.utc), currency="USD"))


# --- against a database -----------------------------------------------------

PRICE_TIME = datetime(2026, 11, 6, 10, 0, tzinfo=timezone.utc)      # Friday 6 Nov, IST


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def trade(client, amount, day, quantity=None, direction="debit", instrument=ACME):
    body = {"amount": amount, "direction": direction, "txn_date": day, "counterparty": "BROKER",
            "category": "Stocks", "instrument": instrument}
    if quantity is not None:
        body.update(quantity=quantity, price=amount / quantity)
    return client.post("/api/transactions", json=body)


def fake(price=50.0, calls=None, symbol="ACME.NS", fail=False):
    def fetch(kind, arg):
        if calls is not None:
            calls.append((kind, arg))
        if fail:
            raise ConnectionError("no route")
        if kind == "search":
            return [quote(symbol, "ACME WIDGETS LTD")] if "acme" in arg else []
        return chart(price, PRICE_TIME)
    return fetch


def run(client, fetcher):
    conn = db.get_conn()
    try:
        return stock_sync.sync(conn, fetcher)
    finally:
        conn.close()


def holding(client, instrument=ACME):
    stats = client.get("/api/stats?month=2026-11").json()
    return next(h for h in stats["investments"]["holdings"] if h["instrument"] == instrument)


def test_a_stock_is_valued_at_shares_times_price(client):
    trade(client, 900, "2026-11-02", quantity=10)
    result = run(client, fake(price=50.0))
    assert result["status"] == "ok"
    row = holding(client)
    assert row["value"] == pytest.approx(500.0)
    assert row["valued_at"] == "2026-11-06"
    assert row["price"] == 50.0 and row["symbol"] == "ACME.NS"
    assert row["gain"] == pytest.approx(-400.0)


def test_a_sale_reduces_the_shares_valued(client):
    trade(client, 1000, "2026-11-02", quantity=20)
    trade(client, 300, "2026-11-04", quantity=6, direction="credit")
    run(client, fake(price=50.0))
    assert holding(client)["value"] == pytest.approx(14 * 50.0)


def test_a_buy_after_the_price_date_counts_once_at_cost(client):
    trade(client, 900, "2026-11-02", quantity=10)
    trade(client, 400, "2026-11-08", quantity=8)       # after Friday's price
    run(client, fake(price=50.0))
    assert holding(client)["value"] == pytest.approx(500.0 + 400.0)


def test_a_stock_with_an_entry_lacking_a_quantity_is_reported_not_valued(client):
    trade(client, 900, "2026-11-02", quantity=10)
    trade(client, 400, "2026-11-03")                    # quantity never typed
    result = run(client, fake())
    assert result["needs_quantity"] == [ACME]
    assert holding(client)["value"] is None


def test_running_twice_does_not_stack_rows(client):
    trade(client, 900, "2026-11-02", quantity=10)
    run(client, fake())
    run(client, fake())
    conn = db.get_conn()
    count = conn.execute("SELECT COUNT(*) FROM investment_valuations").fetchone()[0]
    conn.close()
    assert count == 1


def test_a_new_price_the_same_day_lands_beside_a_typed_figure_not_over_it(client):
    trade(client, 900, "2026-11-02", quantity=10)
    client.post("/api/investments/value", json={
        "category": "Stocks", "instrument": ACME, "value": 480.0, "as_of_date": "2026-11-06"})
    run(client, fake(price=50.0))
    conn = db.get_conn()
    values = [r["value"] for r in conn.execute(
        "SELECT value FROM investment_valuations ORDER BY id")]
    conn.close()
    assert values == [480.0, 500.0]                     # the typed figure is still there
    assert holding(client)["value"] == pytest.approx(500.0)


def test_the_symbol_is_looked_up_once(client):
    trade(client, 900, "2026-11-02", quantity=10)
    calls = []
    run(client, fake(calls=calls))
    run(client, fake(calls=calls))
    assert sum(kind == "search" for kind, _ in calls) == 1


def test_an_unplaceable_stock_is_reported_and_left_unvalued(client):
    trade(client, 900, "2026-11-02", quantity=10, instrument="Nothing Known Inc")
    result = run(client, fake())
    assert result["unresolved"] == ["Nothing Known Inc"]
    stats = client.get("/api/stats?month=2026-11").json()["investments"]["stock_prices"]
    assert stats["unresolved"] == ["Nothing Known Inc"]


def test_a_price_source_that_is_down_keeps_the_old_figure_and_says_why(client):
    trade(client, 900, "2026-11-02", quantity=10)
    run(client, fake(price=50.0))
    result = run(client, fake(fail=True))
    assert result["status"] == "error"
    assert holding(client)["value"] == pytest.approx(500.0)
    stats = client.get("/api/stats?month=2026-11").json()["investments"]["stock_prices"]
    assert "no route" in stats["last_error"]


def test_the_symbol_endpoint_rejects_a_symbol_with_no_price(client, monkeypatch):
    trade(client, 900, "2026-11-02", quantity=10)

    def no_price(kind, arg):
        raise ValueError("no price data")

    monkeypatch.setattr(stock_sync, "fetch", no_price)
    response = client.post("/api/investments/symbol", json={"instrument": ACME, "symbol": "NOPE.NS"})
    assert response.status_code == 400


def test_the_symbol_endpoint_rejects_an_unknown_stock(client):
    response = client.post("/api/investments/symbol", json={"instrument": "Nope", "symbol": "X.NS"})
    assert response.status_code == 404
