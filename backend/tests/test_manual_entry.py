"""Manual transaction entry: creation, validation, deletion, suggestions, recurring.

The trap this file exists to guard: transactions are deduplicated by hash, which
is right for imported messages but wrong for hand-typed ones. Two identical
coffees on the same day are two real transactions and both must survive.
"""
import sqlite3
from datetime import date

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
    """API client backed by a scratch database file."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def entry(**overrides):
    body = {"amount": 250.0, "direction": "debit", "txn_date": "2026-08-09",
            "counterparty": "ZOMATO", "category": "Food & Dining"}
    body.update(overrides)
    return body


# --- creation ---------------------------------------------------------------

def test_create_stores_the_transaction(conn):
    created = db.create_transaction(conn, entry())

    assert created["amount"] == 250.0
    assert created["direction"] == "debit"
    assert created["counterparty"] == "ZOMATO"
    assert created["source"] == "manual"
    assert created["needs_review"] == 0
    assert len(db.list_transactions(conn)) == 1


def test_two_identical_same_day_entries_both_persist(conn):
    # The dedupe trap: same amount, merchant and date, typed twice on purpose.
    db.create_transaction(conn, entry(amount=50.0, counterparty="CAFE"))
    db.create_transaction(conn, entry(amount=50.0, counterparty="CAFE"))

    rows = db.list_transactions(conn)
    assert len(rows) == 2
    assert len({r["dedupe_hash"] for r in rows}) == 2
    assert db.stats(conn, "2026-08")["summary"]["expense"] == 100.0


def test_blank_optional_fields_become_null(conn):
    created = db.create_transaction(conn, entry(counterparty="  ", note="", category=""))

    assert created["counterparty"] is None
    assert created["note"] is None
    assert created["category"] is None


def test_raw_text_records_what_was_entered(conn):
    created = db.create_transaction(conn, entry())

    assert "manual entry" in created["raw_text"]
    assert "ZOMATO" in created["raw_text"]


# --- deletion ---------------------------------------------------------------

def test_delete_removes_the_row(conn):
    created = db.create_transaction(conn, entry())

    assert db.delete_transaction(conn, created["id"]) is True
    assert db.list_transactions(conn) == []


def test_delete_missing_row_reports_false(conn):
    assert db.delete_transaction(conn, 9999) is False


# --- suggestions ------------------------------------------------------------

def test_merchant_suggestions_rank_by_use_then_recency(conn, pinned):
    pinned([])   # ranking only — pinning is covered separately below
    for _ in range(3):
        db.create_transaction(conn, entry(counterparty="ZOMATO"))
    db.create_transaction(conn, entry(counterparty="UBER", txn_date="2026-08-08"))

    suggestions = db.merchant_suggestions(conn)

    assert [s["counterparty"] for s in suggestions] == ["ZOMATO", "UBER"]
    assert suggestions[0]["uses"] == 3


def test_merchant_suggestion_carries_last_category_and_amount(conn):
    db.create_transaction(conn, entry(counterparty="UBER", category="Transport",
                                      amount=120.0, txn_date="2026-08-01"))
    db.create_transaction(conn, entry(counterparty="UBER", category="Travel",
                                      amount=340.0, txn_date="2026-08-05"))

    (uber,) = [s for s in db.merchant_suggestions(conn) if s["counterparty"] == "UBER"]

    assert uber["category"] == "Travel"      # most recent wins
    assert uber["last_amount"] == 340.0
    assert uber["direction"] == "debit"


# --- recurring templates ----------------------------------------------------

def test_recurring_round_trip(conn):
    saved = db.upsert_recurring(conn, {"label": "Rent", "amount": 18000.0,
                                       "direction": "debit", "counterparty": "Landlord",
                                       "category": "Rent", "day_of_month": 2})

    assert saved["label"] == "Rent"
    assert db.list_recurring(conn)[0]["amount"] == 18000.0

    saved["amount"] = 19000.0
    db.upsert_recurring(conn, saved)
    assert db.list_recurring(conn)[0]["amount"] == 19000.0

    assert db.delete_recurring(conn, saved["id"]) is True
    assert db.list_recurring(conn) == []


def test_recurring_sorted_by_day_of_month(conn):
    db.upsert_recurring(conn, {"label": "Salary", "amount": 85000.0, "direction": "credit",
                               "day_of_month": 1})
    db.upsert_recurring(conn, {"label": "Netflix", "amount": 649.0, "direction": "debit",
                               "day_of_month": 15})
    db.upsert_recurring(conn, {"label": "Ad hoc", "amount": 100.0, "direction": "debit"})

    assert [t["label"] for t in db.list_recurring(conn)] == ["Salary", "Netflix", "Ad hoc"]


# --- API --------------------------------------------------------------------

def test_api_create_and_list(client):
    response = client.post("/api/transactions", json=entry())

    assert response.status_code == 201
    assert response.json()["counterparty"] == "ZOMATO"
    assert len(client.get("/api/transactions?month=2026-08").json()) == 1


def test_api_defaults_date_to_today(client):
    created = client.post("/api/transactions", json=entry(txn_date=None)).json()

    assert created["txn_date"] == date.today().isoformat()


@pytest.mark.parametrize("bad,expected", [
    # Zero is allowed now, but only alongside a share — a row where no money
    # moved and nobody owes anybody records nothing. See test_splits.py for the
    # valid ₹0 case, where a friend covered the whole bill.
    ({"amount": 0}, "needs a share"),
    ({"amount": -5}, "cannot be negative"),
    ({"own_share": -1}, "cannot be negative"),
    ({"direction": "sideways"}, "credit"),
    ({"txn_date": "09-08-2026"}, "YYYY-MM-DD"),
])
def test_api_rejects_bad_input(client, bad, expected):
    response = client.post("/api/transactions", json=entry(**bad))

    assert response.status_code == 400
    assert expected in response.json()["detail"]


def test_api_remembers_merchant_category(client):
    client.post("/api/transactions", json=entry(counterparty="SWIGGY", category="Food & Dining"))
    # Second entry for the same merchant, no category given.
    created = client.post(
        "/api/transactions", json=entry(counterparty="SWIGGY", category=None)
    ).json()

    assert created["category"] == "Food & Dining"


def test_api_delete(client):
    created = client.post("/api/transactions", json=entry()).json()

    assert client.delete(f"/api/transactions/{created['id']}").status_code == 204
    assert client.get("/api/transactions?month=2026-08").json() == []
    assert client.delete(f"/api/transactions/{created['id']}").status_code == 404


def test_api_recurring_endpoints(client):
    template = {"label": "Rent", "amount": 18000.0, "direction": "debit", "day_of_month": 2}
    saved = client.post("/api/recurring", json=template).json()

    assert client.get("/api/recurring").json()[0]["label"] == "Rent"
    assert client.post("/api/recurring", json={**template, "day_of_month": 45}).status_code == 400
    assert client.delete(f"/api/recurring/{saved['id']}").status_code == 204


def test_api_merchants_endpoint(client):
    client.post("/api/transactions", json=entry(counterparty="BLINKIT", category="Groceries"))

    suggestions = client.get("/api/merchants").json()
    blinkit = next(s for s in suggestions if s["counterparty"] == "BLINKIT")

    assert blinkit["category"] == "Groceries"
    # The endpoint also surfaces the configured pins, so a never-used merchant is
    # tappable from day one.
    assert [s["counterparty"] for s in suggestions][:5] == [
        "SWIGGY", "UBER INDIA", "SWIGGY INSTAMART", "BLINKIT", "BIGBASKET",
    ]


def test_sync_endpoint_is_gone(client):
    # 405 when a built frontend/dist is mounted at "/" (it answers every path but
    # only to GET), 404 when it isn't — as in CI, where the tests run before the
    # build. Either way, nothing handles the old sync route any more.
    assert client.post("/api/sync").status_code in (404, 405)


# --- replay safety for queued offline entries -------------------------------

def test_same_client_id_twice_creates_one_row(conn):
    """A phone replaying a queued entry must not duplicate it. The POST may have
    succeeded with the response lost as the Mac went to sleep."""
    first = db.create_transaction(conn, entry(client_id="abc-123"))
    second = db.create_transaction(conn, entry(client_id="abc-123"))

    assert first["id"] == second["id"]
    assert len(db.list_transactions(conn)) == 1


def test_different_client_ids_create_separate_rows(conn):
    db.create_transaction(conn, entry(client_id="one"))
    db.create_transaction(conn, entry(client_id="two"))

    assert len(db.list_transactions(conn)) == 2


def test_entries_without_client_id_still_unique(conn):
    # Laptop-typed entries carry no client_id and must not collide with each other.
    db.create_transaction(conn, entry())
    db.create_transaction(conn, entry())

    assert len(db.list_transactions(conn)) == 2


def test_api_replay_returns_the_original_transaction(client):
    body = entry(client_id="queued-on-phone-1")
    first = client.post("/api/transactions", json=body)
    second = client.post("/api/transactions", json=body)

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    assert len(client.get("/api/transactions?month=2026-08").json()) == 1


@pytest.mark.parametrize("bad_id", ["", "x" * 101])
def test_api_rejects_malformed_client_id(client, bad_id):
    response = client.post("/api/transactions", json=entry(client_id=bad_id))

    assert response.status_code == 400
    assert "client_id" in response.json()["detail"]


def test_replayed_entry_keeps_its_original_values(conn):
    """The stored row wins on replay — a retry must not overwrite what's saved."""
    db.create_transaction(conn, entry(client_id="fixed", amount=250.0, note="original"))
    replay = db.create_transaction(conn, entry(client_id="fixed", amount=999.0, note="changed"))

    assert replay["amount"] == 250.0
    assert replay["note"] == "original"


# --- pinned merchant ordering -----------------------------------------------

@pytest.fixture
def pinned(monkeypatch):
    """Pin a known list so tests don't depend on the shipped defaults."""
    def _pin(names):
        monkeypatch.setattr(db, "pinned_merchants", lambda: names)
    return _pin


def test_pinned_merchants_lead_in_configured_order(conn, pinned):
    # Deliberately give the *least* used merchant the top pin.
    for _ in range(5):
        db.create_transaction(conn, entry(counterparty="UBER INDIA", category="Transport"))
    db.create_transaction(conn, entry(counterparty="SWIGGY", category="Food & Dining"))
    db.create_transaction(conn, entry(counterparty="ZOMATO", category="Food & Dining"))
    pinned(["SWIGGY", "UBER INDIA"])

    order = [m["counterparty"] for m in db.merchant_suggestions(conn)]

    assert order[:2] == ["SWIGGY", "UBER INDIA"]   # pin beats frequency
    assert "ZOMATO" in order[2:]                   # unpinned still listed


def test_pinned_merchant_with_no_history_still_appears(conn, pinned):
    db.create_transaction(conn, entry(counterparty="SWIGGY"))
    pinned(["SWIGGY", "RAPIDO"])

    suggestions = db.merchant_suggestions(conn)
    rapido = next(m for m in suggestions if m["counterparty"] == "RAPIDO")

    assert rapido["uses"] == 0
    assert rapido["category"] is None      # nothing to prefill until first tagged
    assert rapido["direction"] is None


def test_pinned_merchant_keeps_its_remembered_category(conn, pinned):
    db.create_transaction(conn, entry(counterparty="BLINKIT", category="Groceries"))
    pinned(["BLINKIT"])

    blinkit = db.merchant_suggestions(conn)[0]

    assert blinkit["category"] == "Groceries"
    assert blinkit["uses"] == 1


def test_pinned_matching_is_case_insensitive(conn, pinned):
    db.create_transaction(conn, entry(counterparty="SWIGGY", category="Food & Dining"))
    pinned(["swiggy"])

    first = db.merchant_suggestions(conn)[0]

    # Matched the stored row rather than creating a second, empty entry.
    assert first["uses"] == 1
    assert first["category"] == "Food & Dining"
    assert sum(1 for m in db.merchant_suggestions(conn)
               if m["counterparty"].upper() == "SWIGGY") == 1


def test_unpinned_merchants_keep_frequency_order(conn, pinned):
    for _ in range(3):
        db.create_transaction(conn, entry(counterparty="ZOMATO"))
    db.create_transaction(conn, entry(counterparty="AMAZON PAY"))
    pinned(["SWIGGY"])

    order = [m["counterparty"] for m in db.merchant_suggestions(conn)]

    assert order[0] == "SWIGGY"
    assert order[1:] == ["ZOMATO", "AMAZON PAY"]


def test_no_pins_leaves_pure_frequency_order(conn, pinned):
    for _ in range(2):
        db.create_transaction(conn, entry(counterparty="ZOMATO"))
    db.create_transaction(conn, entry(counterparty="SWIGGY"))
    pinned([])

    assert [m["counterparty"] for m in db.merchant_suggestions(conn)] == ["ZOMATO", "SWIGGY"]
