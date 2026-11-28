"""Importing splits from the group Splitwise app.

Two traps this file exists to guard.

The first is double-counting. The user already types the splits he *paid* for,
so an import that backfilled history, or that created a second row beside a
hand-typed one, would inflate his spending. The floor and the duplicate guard
are what stop that, and both are pinned below.

The second is the one every split feature here shares: `own_share` feeds both
the spending aggregates and the Splitwise position, by two different code paths.
So the ledger tie-out and the pie-equals-Expenses invariant are re-checked with
imported rows in the table, not just hand-entered ones.

Nothing here touches the network: `sync` takes a fetcher, and the mapping
functions are pure.
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend import config, db, splitwise_sync

ME = 3
FRIEND = 10
OTHER = 5
GROUP = 2


@pytest.fixture
def client(tmp_path, monkeypatch):
    """API client backed by a scratch database file."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    """Point the config at the app without reading data/config.json."""
    monkeypatch.setattr(config, "load_user_config", lambda: {
        "splitwise_api_url": "http://example.invalid/api",
        "splitwise_user": "alex",
    })


def user(uid, name):
    return {"id": uid, "username": name.lower(), "name": name,
            "email": f"{name.lower()}@example.com", "phone_number": "9999999999"}


USERS = [user(OTHER, "Jordan"), user(ME, "Alex"), user(FRIEND, "Sam")]
GROUPS = [{"id": GROUP, "name": "Groceries", "currency": "₹", "members": USERS}]


def expense(eid, paid=0.0, share=0.0, *, amount=None, date="2026-09-06",
            created_at="2026-09-06T05:00:00Z", group_id=GROUP, category="FOOD",
            description=None, platform="Blinkit", items=1):
    """One expense in the app's own shape: payers[] and shares[], amounts as strings.

    The order number tracks the id: insert_transaction dedupes on ref + amount +
    direction as well as on the hash, so two fixtures sharing one order number
    would silently collapse into a single row.
    """
    description = description or f"Blinkit Order #112233{eid:04d}"
    payers = []
    if paid:
        payers.append({"user": user(ME, "Alex"), "user_id": ME, "amount_paid": f"{paid:.2f}"})
    else:
        payers.append({"user": user(FRIEND, "Sam"), "user_id": FRIEND,
                       "amount_paid": f"{amount if amount is not None else 100:.2f}"})
    shares = []
    if share:
        shares.append({"user": user(ME, "Alex"), "user_id": ME,
                       "amount_owed": f"{share:.2f}", "percentage": 50.0})
    # `items` is either a count of placeholder items nobody is assigned to, or a
    # list of (name, price, member ids) in the shape the app really sends.
    if isinstance(items, int):
        item_list = [{"name": f"item {i}", "price": 10.0} for i in range(items)]
    else:
        item_list = [{"name": name, "price": price, "split_type": "SPECIFIC",
                      "assigned_member_ids": members, "assigned_names": []}
                     for name, price, members in items]
    notes = json.dumps({"platform": platform, "items": item_list})
    return {
        "id": eid, "group_id": group_id, "description": description,
        "amount": f"{amount if amount is not None else max(paid, share):.2f}",
        "category": category, "split_type": "CUSTOM", "notes": notes,
        "date": date, "created_at": created_at,
        "created_by_id": ME if paid else FRIEND, "payers": payers, "shares": shares,
    }


def settlement(sid, payer, payee, amount, *, date="2026-09-06",
               created_at="2026-09-06T05:00:00Z", group_id=GROUP):
    names = {ME: "Alex", FRIEND: "Sam", OTHER: "Jordan"}
    return {"id": sid, "group_id": group_id,
            "payer": user(payer, names[payer]), "payer_id": payer,
            "payee": user(payee, names[payee]), "payee_id": payee,
            "amount": f"{amount:.2f}", "date": date, "created_at": created_at, "notes": ""}


def fetcher_for(expenses=(), settlements=(), users=USERS, groups=GROUPS):
    def fetch(path):
        return {"/users/": list(users), "/groups/": list(groups),
                "/expenses/": list(expenses), "/settlements/": list(settlements)}[path]
    return fetch


def run(conn, expenses=(), settlements=(), **kwargs):
    """Sync with the floor already open, which is the steady state."""
    db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")
    return splitwise_sync.sync(conn, fetcher=fetcher_for(expenses, settlements), **kwargs)


def rows(conn):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM transactions ORDER BY id").fetchall()]


# --- the mapping ------------------------------------------------------------

def test_he_fronted_the_bill():
    """Paid 451 of which 297.41 was his: 297.41 spent, 153.59 owed to him."""
    mapped = splitwise_sync.map_expense(expense(1, paid=451.0, share=297.41), ME)

    assert mapped["amount"] == 451.0
    assert mapped["own_share"] == 297.41
    assert mapped["direction"] == "debit"
    assert mapped["key"] == "splitwise:1"


def test_a_friend_paid_his_share():
    """Nothing left his account, but he owes 127.28 — the row he never types.

    A zero amount with a share is legal by design; _validate_split allows it for
    exactly this case.
    """
    mapped = splitwise_sync.map_expense(expense(2, paid=0.0, share=127.28, amount=711.0), ME)

    assert mapped["amount"] == 0.0
    assert mapped["own_share"] == 127.28


def test_a_share_equal_to_the_amount_is_not_stored_as_a_split():
    """It's an ordinary expense. Storing the equal figure would make it a
    zero-delta row, which the Splitwise tab lists under "no effect" as a slip."""
    mapped = splitwise_sync.map_expense(expense(3, paid=250.0, share=250.0), ME)

    assert mapped["amount"] == 250.0
    assert mapped["own_share"] is None


def test_an_expense_he_has_no_part_in_is_not_a_transaction():
    assert splitwise_sync.map_expense(expense(4, paid=0.0, share=0.0, amount=492.0), ME) is None


def test_the_merchant_and_ref_come_off_the_order():
    mapped = splitwise_sync.map_expense(
        expense(5, paid=100.0, share=50.0, platform="Swiggy Instamart",
                description="Swiggy Instamart Order #100200300400500", items=7), ME)

    assert mapped["counterparty"] == "SWIGGY INSTAMART"
    assert mapped["ref"] == "100200300400500"


def test_who_paid_is_not_in_the_note():
    """Dropped on request. The note is for what you bought."""
    mapped = splitwise_sync.map_expense(
        expense(6, paid=0.0, share=40.0, amount=200.0, items=[("Bread", 80.0, [ME, FRIEND])]), ME)

    assert "Sam" not in mapped["note"]
    assert "paid" not in mapped["note"]


def test_the_merchant_survives_an_expense_with_no_platform():
    """Descriptions carry the order number, which must not become the merchant —
    every order would be a new merchant and sticky categories would never fire."""
    raw = expense(7, paid=100.0, share=50.0, description="Dinner at The Bistro #4411")
    raw["notes"] = ""

    assert splitwise_sync.map_expense(raw, ME)["counterparty"] == "DINNER AT THE BISTRO"


# --- what gets written ------------------------------------------------------

def test_a_split_becomes_a_transaction(conn):
    result = run(conn, [expense(1, paid=451.0, share=297.41)])

    assert result["created"] == 1
    (row,) = rows(conn)
    assert (row["amount"], row["own_share"]) == (451.0, 297.41)
    assert row["source"] == "splitwise"
    assert row["dedupe_hash"] == "splitwise:1"
    assert row["needs_review"] == 0
    assert row["txn_date"] == "2026-09-06"


def test_the_same_expense_twice_is_one_row(conn):
    """The poll refetches everything every cycle; that has to be free."""
    payload = [expense(1, paid=451.0, share=297.41)]
    run(conn, payload)
    second = run(conn, payload)

    assert len(rows(conn)) == 1
    assert second["created"] == 0
    assert second["unchanged"] == 1


def test_a_known_merchant_categorizes_itself(conn):
    """The same sticky rule that applies to typing and to bank SMS."""
    db.upsert_rule(conn, "BLINKIT", "Groceries")
    run(conn, [expense(1, paid=216.0, share=36.0)])

    assert rows(conn)[0]["category"] == "Groceries"


def test_the_apps_category_is_the_fallback(conn):
    """No merchant rule, so FOOD maps across — into a category that already exists."""
    run(conn, [expense(1, paid=216.0, share=36.0)])

    assert rows(conn)[0]["category"] == "Food & Dining"
    assert "Food & Dining" in config.DEFAULT_CATEGORIES


def test_a_merchant_rule_beats_the_apps_category(conn):
    db.upsert_rule(conn, "BLINKIT", "Groceries")
    run(conn, [expense(1, paid=216.0, share=36.0, category="SHOPPING")])

    assert rows(conn)[0]["category"] == "Groceries"


def test_one_order_arriving_as_two_expenses_is_still_one_row(conn):
    """A second layer of dedupe that predates this feature: insert_transaction
    also refuses a row whose ref, amount and direction already exist. Storing the
    order number as `ref` puts an app-side duplicate under that guard too."""
    run(conn, [expense(1, paid=216.0, share=36.0,
                       description="Blinkit Order #1122337398")])
    result = run(conn, [expense(1, paid=216.0, share=36.0,
                                description="Blinkit Order #1122337398"),
                        expense(2, paid=216.0, share=36.0,
                                description="Blinkit Order #1122337398")])

    assert len(rows(conn)) == 1
    assert rows(conn)[0]["ref"] == "1122337398"
    assert result["skipped"] == 1


# --- the floor --------------------------------------------------------------

def test_the_first_sync_creates_nothing(conn):
    """The app's history overlaps rows he already typed and sits behind a
    Splitwise anchor that already counts it. Backfilling would double-count."""
    result = splitwise_sync.sync(
        conn, fetcher=fetcher_for([expense(1, paid=451.0, share=297.41)]))

    assert result["created"] == 0
    assert result["skipped"] == 1
    assert rows(conn) == []
    assert db.get_state(conn, splitwise_sync.FLOOR_KEY)


def test_an_expense_added_after_the_floor_is_imported(conn):
    splitwise_sync.sync(conn, fetcher=fetcher_for([]))
    floor = db.get_state(conn, splitwise_sync.FLOOR_KEY)
    fresh = expense(1, paid=451.0, share=297.41, created_at="2099-01-01T00:00:00Z")

    result = splitwise_sync.sync(conn, fetcher=fetcher_for([fresh]))

    assert result["created"] == 1
    assert floor == db.get_state(conn, splitwise_sync.FLOOR_KEY)


def test_splitwise_since_backfills(conn, monkeypatch):
    """The one-line escape hatch: a date admits history the floor excludes."""
    monkeypatch.setattr(config, "load_user_config", lambda: {
        "splitwise_api_url": "http://example.invalid/api",
        "splitwise_user": "alex",
        "splitwise_since": "2026-09-01",
    })
    old = expense(1, paid=451.0, share=297.41, date="2026-09-06",
                  created_at="2026-09-06T05:00:00Z")

    result = splitwise_sync.sync(conn, fetcher=fetcher_for([old]))

    assert result["created"] == 1


def test_a_dry_run_writes_nothing(conn):
    result = splitwise_sync.sync(
        conn, fetcher=fetcher_for([expense(1, paid=451.0, share=297.41)]), dry_run=True)

    assert rows(conn) == []
    assert db.get_state(conn, splitwise_sync.FLOOR_KEY) is None
    assert result["skipped"] == 1


# --- the duplicate guard ----------------------------------------------------

def typed(conn, amount, share=None, date="2026-09-06", direction="debit"):
    return db.create_transaction(conn, {
        "txn_date": date, "amount": amount, "direction": direction,
        "counterparty": "BLINKIT", "category": "Groceries", "own_share": share,
    })


def test_a_row_he_already_typed_sends_the_import_to_review(conn):
    mine = typed(conn, 451.0, 296.0)

    result = run(conn, [expense(1, paid=451.0, share=297.41)])

    imported = rows(conn)[-1]
    assert result["flagged"] == 1
    assert imported["needs_review"] == 1
    assert f"possible duplicate of #{mine['id']}" in imported["note"]


def test_a_flagged_import_moves_nothing(conn):
    """What makes leaving the import switched on safe: until it's confirmed the
    row is outside every balance, card and chart."""
    typed(conn, 451.0, 296.0)
    before = db.current_splitwise(conn)

    run(conn, [expense(1, paid=451.0, share=297.41)])

    assert db.current_splitwise(conn) == before
    assert db.splitwise_ledger(conn)["unconfirmed"]


def test_an_sms_row_counts_as_a_duplicate_too(conn):
    """Wider than sms_ingest's own guard, which only looks at source='manual'."""
    db.insert_transaction(conn, {
        "txn_date": "2026-09-06", "amount": 451.0, "direction": "debit",
        "counterparty": "BLINKIT", "raw_text": "sms", "source": "sms",
        "dedupe_hash": "sms:abc",
    })

    assert run(conn, [expense(1, paid=451.0, share=297.41)])["flagged"] == 1


def test_a_zero_amount_import_is_matched_on_the_share_not_the_amount(conn):
    """Nothing left the account, so the amount identifies nothing. Matching on it
    alone would flag every friend-paid import against an unrelated zero row."""
    typed(conn, 0.0, 500.0)

    assert run(conn, [expense(1, paid=0.0, share=127.28, amount=711.0)])["flagged"] == 0

    typed(conn, 0.0, 127.28)
    assert run(conn, [expense(2, paid=0.0, share=127.28, amount=711.0)])["flagged"] == 1


def test_a_row_outside_the_window_is_not_a_duplicate(conn):
    typed(conn, 451.0, 296.0, date="2026-08-20")

    assert run(conn, [expense(1, paid=451.0, share=297.41)])["flagged"] == 0


# --- edits and deletions in the app -----------------------------------------

def test_a_changed_share_updates_the_row(conn):
    """A friend reassigning an item really does change what he owes."""
    run(conn, [expense(1, paid=451.0, share=297.41)])

    result = run(conn, [expense(1, paid=451.0, share=180.0)])

    assert result["updated"] == 1
    assert rows(conn)[0]["own_share"] == 180.0


def test_an_update_keeps_his_note_and_category(conn):
    """Money follows the app; annotation is his and the app knows nothing of it."""
    run(conn, [expense(1, paid=451.0, share=297.41)])
    txn_id = rows(conn)[0]["id"]
    db.update_transaction(conn, txn_id, {"note": "Sam's birthday", "category": "Groceries"})

    run(conn, [expense(1, paid=451.0, share=180.0)])

    row = rows(conn)[0]
    assert (row["note"], row["category"]) == ("Sam's birthday", "Groceries")
    assert row["own_share"] == 180.0


def test_a_row_he_corrected_himself_is_left_alone(conn):
    run(conn, [expense(1, paid=451.0, share=297.41)])
    txn_id = rows(conn)[0]["id"]
    db.update_transaction(conn, txn_id, {"own_share": 300.0})

    result = run(conn, [expense(1, paid=451.0, share=180.0)])

    assert result["diverged"] == 1
    assert result["updated"] == 0
    assert rows(conn)[0]["own_share"] == 300.0


def test_an_expense_removed_in_the_app_is_flagged_not_deleted(conn):
    run(conn, [expense(1, paid=451.0, share=297.41), expense(2, paid=100.0, share=50.0)])

    result = run(conn, [expense(2, paid=100.0, share=50.0)])

    assert result["removed"] == 1
    gone = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:1"][0]
    assert gone["needs_review"] == 1
    assert "removed in the Splitwise app" in gone["note"]


def test_an_accepted_removal_is_not_flagged_again(conn):
    """✓ keeps the row, and the expense is still gone — asking again every sync
    is the loop this pins."""
    run(conn, [expense(1, paid=451.0, share=297.41), expense(2, paid=100.0, share=50.0)])
    only_two = [expense(2, paid=100.0, share=50.0)]
    run(conn, only_two)
    gone = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:1"][0]
    db.update_transaction(conn, gone["id"], {"needs_review": False})

    for _ in range(2):
        result = run(conn, only_two)
        assert result["removed"] == 0

    kept = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:1"][0]
    assert kept["needs_review"] == 0
    assert kept["note"].startswith("removed in the Splitwise app")


def test_an_expense_that_comes_back_loses_the_removed_label(conn):
    both = [expense(1, paid=451.0, share=297.41), expense(2, paid=100.0, share=50.0)]
    run(conn, both)
    run(conn, [expense(2, paid=100.0, share=50.0)])
    gone = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:1"][0]
    db.update_transaction(conn, gone["id"], {"needs_review": False})

    run(conn, both)
    back = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:1"][0]
    assert "removed in the Splitwise app" not in (back["note"] or "")
    assert back["needs_review"] == 0

    # Removed a second time, it is a new event and is asked about again.
    result = run(conn, [expense(2, paid=100.0, share=50.0)])
    assert result["removed"] == 1


def test_an_empty_fetch_flags_nothing(conn):
    """A server answering with [] is the failure we fear, not a mass deletion."""
    run(conn, [expense(1, paid=451.0, share=297.41)])

    result = run(conn, [])

    assert result["removed"] == 0
    assert rows(conn)[0]["needs_review"] == 0


# --- settlements ------------------------------------------------------------

def test_repaying_a_friend_settles_up(conn):
    """Money leaves the bank, what he owes drops, nothing lands in Expenses."""
    run(conn, settlements=[settlement(1, ME, FRIEND, 2000.0)])

    row = rows(conn)[0]
    assert (row["direction"], row["amount"], row["own_share"]) == ("debit", 2000.0, 0.0)
    assert row["category"] == config.settlement_categories()[0]
    assert db.current_splitwise(conn) == 2000.0


def test_being_repaid_settles_up_the_other_way(conn):
    run(conn, settlements=[settlement(1, FRIEND, ME, 2000.0)])

    row = rows(conn)[0]
    assert (row["direction"], row["amount"], row["own_share"]) == ("credit", 2000.0, 0.0)
    assert db.current_splitwise(conn) == -2000.0


def test_a_settlement_between_two_other_people_is_not_his(conn):
    assert run(conn, settlements=[settlement(1, FRIEND, OTHER, 500.0)])["created"] == 0
    assert rows(conn) == []


# --- what is skipped --------------------------------------------------------

def test_a_group_in_another_currency_is_skipped(conn):
    """No rate here, and importing it would put dollars in a rupee ledger."""
    groups = [dict(GROUPS[0], id=9, currency="$")]
    db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")

    result = splitwise_sync.sync(conn, fetcher=fetcher_for(
        [expense(1, paid=451.0, share=297.41, group_id=9)], groups=groups))

    assert result["created"] == 0
    assert rows(conn) == []


def test_a_group_he_is_not_in_is_skipped(conn):
    groups = [{"id": 9, "name": "Goa", "currency": "₹",
               "members": [user(FRIEND, "Sam")]}]
    db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")

    result = splitwise_sync.sync(conn, fetcher=fetcher_for(
        [expense(1, paid=451.0, share=297.41, group_id=9)], groups=groups))

    assert result["created"] == 0


def test_an_unknown_user_is_an_error_not_an_import(conn):
    """A wrong user id would import somebody else's shares as his."""
    result = splitwise_sync.sync(conn, fetcher=fetcher_for(
        [expense(1, paid=451.0, share=297.41)], users=[user(FRIEND, "Sam")]))

    assert result["status"] == "error"
    assert rows(conn) == []


def test_a_failing_fetch_never_raises(conn):
    """This runs on a timer inside the web process. It must cost a logged line."""
    def boom(_path):
        raise OSError("connection refused")

    result = splitwise_sync.sync(conn, fetcher=boom)

    assert result["status"] == "error"
    assert db.get_state(conn, splitwise_sync.LAST_ERROR_KEY)


def test_the_user_can_be_named_by_id_or_name():
    assert splitwise_sync.resolve_user(USERS, 3) == ME
    assert splitwise_sync.resolve_user(USERS, "3") == ME
    assert splitwise_sync.resolve_user(USERS, "ALEX") == ME
    assert splitwise_sync.resolve_user(USERS, "Alex") == ME
    assert splitwise_sync.resolve_user(USERS, "nobody") is None


# --- the invariants the rest of the app depends on --------------------------

def test_the_ledger_still_ties_out_to_the_card(conn):
    """The guarantee the ledger exists for: it walks rows in Python while
    current_splitwise sums SPLIT_DELTA in SQL. Two paths, one number."""
    run(conn, [expense(1, paid=451.0, share=297.41),
               expense(2, paid=0.0, share=127.28, amount=711.0),
               expense(3, paid=250.0, share=250.0)],
        [settlement(4, ME, FRIEND, 300.0)])

    led = db.splitwise_ledger(conn)
    walked = led["opening"] + sum(r["delta"] for r in led["rows"])

    assert round(walked, 2) == led["position"] == round(db.current_splitwise(conn), 2)


def test_the_category_pie_still_sums_to_expenses(conn):
    """Eight queries build the monthly figures and EFFECTIVE_AMOUNT has to appear
    in all of them. A zero-amount import is the row most likely to break it."""
    run(conn, [expense(1, paid=451.0, share=297.41),
               expense(2, paid=0.0, share=127.28, amount=711.0)])

    stats = db.stats(conn, "2026-09")
    pie = sum(slice_["total"] for slice_ in stats["categories"])

    assert round(pie, 2) == round(stats["summary"]["expense"], 2) == 424.69


def test_an_import_moves_the_balance_by_the_full_amount(conn):
    """A split changes who owes whom, not what left the account."""
    db.set_balance(conn, 10000.0, as_of_date="2026-09-01")
    run(conn, [expense(1, paid=451.0, share=297.41)])

    assert db.current_balance(conn) == 9549.0


def test_a_more_specific_merchant_rule_wins(conn):
    """Imports are the first merchants whose names extend an existing pattern.

    "SWIGGY INSTAMART" matches the "SWIGGY" rule by substring, so without
    longest-first ordering it would keep whatever SWIGGY was last tagged, and
    re-tagging one row — the only way categories are ever taught here — would
    appear to do nothing.
    """
    db.upsert_rule(conn, "SWIGGY", "Gift/Generosity")
    db.upsert_rule(conn, "SWIGGY INSTAMART", "Groceries")

    run(conn, [expense(1, paid=451.0, share=297.41, platform="Swiggy Instamart",
                       description="Swiggy Instamart Order #100200300400500")])

    assert rows(conn)[0]["category"] == "Groceries"


# --- the daily schedule -----------------------------------------------------
#
# The Mac is usually asleep at the appointed hour and the dashboard is started by
# hand, so the question can't be "is it 9pm now?" — it has to be "has the latest
# 9pm been served?". These pin that distinction, because getting it wrong means
# the import silently skips whole days.

from datetime import datetime  # noqa: E402  (kept with the tests it belongs to)

AT = "21:00"


def test_the_slot_is_todays_once_the_time_has_passed():
    assert splitwise_sync.scheduled_moment(datetime(2026, 9, 14, 22, 30), AT) \
        == datetime(2026, 9, 14, 21, 0)


def test_the_slot_is_yesterdays_before_the_time():
    assert splitwise_sync.scheduled_moment(datetime(2026, 9, 14, 10, 0), AT) \
        == datetime(2026, 9, 13, 21, 0)


def test_a_first_ever_run_is_due():
    assert splitwise_sync.is_due(datetime(2026, 9, 14, 10, 0), None, AT)


def test_last_nights_run_satisfies_this_morning():
    assert not splitwise_sync.is_due(
        datetime(2026, 9, 14, 10, 0), "2026-09-13T21:00:04", AT)


def test_last_nights_run_does_not_satisfy_tonight():
    assert splitwise_sync.is_due(
        datetime(2026, 9, 14, 21, 30), "2026-09-13T21:00:04", AT)


def test_a_slot_slept_through_runs_when_the_dashboard_next_opens():
    """The whole reason is_due exists: 9pm passed with the Mac asleep, and the
    import has to happen on the next start rather than waiting another day."""
    assert splitwise_sync.is_due(
        datetime(2026, 9, 16, 9, 0), "2026-09-14T21:00:04", AT)


def test_pressing_sync_now_does_not_cancel_tonights_run():
    """A manual sync at lunchtime updates the same stamp, so it must not be
    mistaken for the scheduled run that hasn't happened yet."""
    assert splitwise_sync.is_due(
        datetime(2026, 9, 14, 21, 5), "2026-09-14T13:00:00", AT)


def test_an_unreadable_stamp_runs_rather_than_never_running():
    assert splitwise_sync.is_due(datetime(2026, 9, 14, 10, 0), "not a date", AT)


# --- holding every import for review ----------------------------------------

@pytest.fixture
def review_all(monkeypatch):
    monkeypatch.setattr(config, "load_user_config", lambda: {
        "splitwise_api_url": "http://example.invalid/api",
        "splitwise_user": "alex",
        "splitwise_review_all": True,
    })


def test_every_import_waits_for_a_tick(conn, review_all):
    run(conn, [expense(1, paid=451.0, share=297.41),
               expense(2, paid=0.0, share=127.28, amount=711.0)],
        [settlement(3, ME, FRIEND, 300.0)])

    assert [r["needs_review"] for r in rows(conn)] == [1, 1, 1]


def test_a_held_import_moves_nothing(conn, review_all):
    """The point of holding them: needs_review already excludes a row from every
    figure, so the import is observable without being consequential."""
    db.set_balance(conn, 10000.0, as_of_date="2026-09-01")

    run(conn, [expense(1, paid=451.0, share=297.41)])

    assert db.current_balance(conn) == 10000.0
    assert db.current_splitwise(conn) == 0
    assert db.stats(conn, "2026-09")["summary"]["expense"] == 0


def test_confirming_a_row_makes_it_count(conn, review_all):
    run(conn, [expense(1, paid=451.0, share=297.41)])
    db.update_transaction(conn, rows(conn)[0]["id"], {"needs_review": False})

    assert round(db.current_splitwise(conn), 2) == 153.59


def test_a_confirmed_row_is_never_re_flagged(conn, review_all):
    """Load-bearing: _update only rewrites MONEY_FIELDS and _create only runs for
    a row that doesn't exist. If a later sync could undo a ✓, the review strip
    would refill every night and the feature would be unusable."""
    run(conn, [expense(1, paid=451.0, share=297.41)])
    txn_id = rows(conn)[0]["id"]
    db.update_transaction(conn, txn_id, {"needs_review": False})

    run(conn, [expense(1, paid=451.0, share=297.41)])

    assert rows(conn)[0]["needs_review"] == 0


def test_an_update_from_the_app_leaves_a_confirmed_row_confirmed(conn, review_all):
    """A changed share is still just money — it must not quietly re-hold a row
    the user already accepted."""
    run(conn, [expense(1, paid=451.0, share=297.41)])
    db.update_transaction(conn, rows(conn)[0]["id"], {"needs_review": False})

    result = run(conn, [expense(1, paid=451.0, share=180.0)])

    assert result["updated"] == 1
    assert (rows(conn)[0]["own_share"], rows(conn)[0]["needs_review"]) == (180.0, 0)


def test_removal_is_only_noticed_for_rows_already_accepted(conn, review_all):
    """_flag_removed skips needs_review rows, so while everything is held it
    applies to what's been confirmed. An interaction, not an intention — pinned
    so it can't change by accident."""
    run(conn, [expense(1, paid=451.0, share=297.41), expense(2, paid=100.0, share=50.0)])
    by_key = {r["dedupe_hash"]: r for r in rows(conn)}
    accepted = by_key["splitwise:1"]
    db.update_transaction(conn, accepted["id"], {"needs_review": False})

    # Expense 1 disappears from the app; expense 2 is still there but still held.
    result = run(conn, [expense(2, paid=100.0, share=50.0)])

    assert result["removed"] == 1
    after = {r["dedupe_hash"]: r for r in rows(conn)}
    assert after["splitwise:1"]["needs_review"] == 1
    assert "removed in the Splitwise app" in after["splitwise:1"]["note"]
    # The held row was never eligible for the removal pass, so nothing about it
    # changed — and its note still says what it is rather than what happened.
    assert after["splitwise:2"]["note"] == by_key["splitwise:2"]["note"]


def test_the_default_is_still_to_count_immediately(conn):
    """review_all is a setting for a testing phase, not the designed behaviour."""
    assert config.splitwise_review_all() is False

    run(conn, [expense(1, paid=451.0, share=297.41)])

    assert rows(conn)[0]["needs_review"] == 0


# --- accepting a whole review strip at once ---------------------------------

def held(client, count):
    """`count` rows waiting for review, as an import would leave them."""
    conn = db.get_conn()
    try:
        for i in range(count):
            db.insert_transaction(conn, {
                "txn_date": "2026-09-13", "amount": 100.0 + i, "direction": "debit",
                "counterparty": "BLINKIT", "raw_text": "{}", "source": "splitwise",
                "dedupe_hash": f"splitwise:{i}", "needs_review": True,
            })
        return [r["id"] for r in conn.execute(
            "SELECT id FROM transactions ORDER BY id").fetchall()]
    finally:
        conn.close()


def test_accept_all_confirms_exactly_the_ids_it_is_given(client):
    """Ids rather than "everything in review": the list is month-scoped, and
    accepting rows the user was never shown isn't what the button says."""
    ids = held(client, 3)

    body = client.post("/api/transactions/confirm", json={"ids": ids[:2]}).json()

    assert body == {"confirmed": 2}
    flags = {t["id"]: t["needs_review"]
             for t in client.get("/api/transactions?month=2026-09").json()}
    assert flags[ids[0]] == 0 and flags[ids[1]] == 0
    assert flags[ids[2]] == 1


def test_accepting_twice_is_harmless(client):
    """The page that produced the list may be seconds stale, so an id that's
    already confirmed has to be a no-op rather than an error."""
    ids = held(client, 1)
    client.post("/api/transactions/confirm", json={"ids": ids})

    assert client.post("/api/transactions/confirm", json={"ids": ids}).json() \
        == {"confirmed": 0}


def test_accepting_an_unknown_or_empty_list_does_nothing(client):
    held(client, 1)

    assert client.post("/api/transactions/confirm", json={"ids": []}).json()["confirmed"] == 0
    assert client.post("/api/transactions/confirm", json={"ids": [9999]}).json()["confirmed"] == 0


def test_accept_all_refuses_an_unreasonable_list(client):
    assert client.post("/api/transactions/confirm",
                       json={"ids": list(range(501))}).status_code == 400


def test_the_confirm_route_is_not_shadowed_by_the_id_route(client):
    """/transactions/confirm is registered after /transactions/{txn_id}. Both
    still have to work — this is the test that fails if the order ever matters."""
    ids = held(client, 1)

    assert client.post("/api/transactions/confirm", json={"ids": ids}).status_code == 200
    assert client.patch(f"/api/transactions/{ids[0]}", json={"note": "x"}).status_code == 200


# --- deleting an import has to stick ----------------------------------------
#
# Found in use, not by design review: an import refetches the whole expense list
# every run and recreates any expense with no row. So a row deleted with ✕ came
# straight back on the next sync — including the suspected duplicates, whose
# documented remedy *is* ✕. These pin that a deletion is remembered.

def test_a_deleted_import_is_not_recreated(conn):
    payload = [expense(48, paid=250.0, share=50.0)]
    run(conn, payload)
    db.delete_transaction(conn, rows(conn)[0]["id"])

    result = run(conn, payload)

    assert rows(conn) == []
    assert result["created"] == 0
    assert result["dismissed"] == 1


def test_a_dismissal_outlives_a_change_in_the_app(conn):
    """Dismissed by expense id, not by content: a friend editing the share of
    something you already rejected mustn't resurrect it."""
    run(conn, [expense(48, paid=250.0, share=50.0)])
    db.delete_transaction(conn, rows(conn)[0]["id"])

    run(conn, [expense(48, paid=250.0, share=125.0)])

    assert rows(conn) == []


def test_a_dismissal_outlives_a_backfill_date(conn, monkeypatch):
    """splitwise_since makes old expenses eligible again. It must not make
    rejected ones eligible again."""
    run(conn, [expense(48, paid=250.0, share=50.0)])
    db.delete_transaction(conn, rows(conn)[0]["id"])
    monkeypatch.setattr(config, "load_user_config", lambda: {
        "splitwise_api_url": "http://example.invalid/api",
        "splitwise_user": "alex",
        "splitwise_since": "2026-01-01",
    })

    run(conn, [expense(48, paid=250.0, share=50.0)])

    assert rows(conn) == []


def test_only_other_expenses_are_affected(conn):
    run(conn, [expense(48, paid=250.0, share=50.0), expense(49, paid=0.0, share=120.31, amount=576.0)])
    gone = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:48"][0]
    db.delete_transaction(conn, gone["id"])

    run(conn, [expense(48, paid=250.0, share=50.0), expense(49, paid=0.0, share=120.31, amount=576.0),
               expense(50, paid=0.0, share=40.0, amount=200.0)])

    assert sorted(r["dedupe_hash"] for r in rows(conn)) == ["splitwise:49", "splitwise:50"]


def test_deleting_a_typed_row_records_nothing(conn):
    """The dismissal list is for importers that refetch. A manual row has no
    importer to come back from."""
    mine = typed(conn, 250.0, 50.0)
    db.delete_transaction(conn, mine["id"])

    assert conn.execute("SELECT count(*) FROM import_dismissals").fetchone()[0] == 0


def test_the_delete_button_is_what_records_it(client):
    """End to end through the route ✕ actually calls, rather than db directly."""
    conn = db.get_conn()
    try:
        db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")
        splitwise_sync.sync(conn, fetcher=fetcher_for([expense(48, paid=250.0, share=50.0)]))
        txn_id = conn.execute(
            "SELECT id FROM transactions WHERE dedupe_hash = 'splitwise:48'").fetchone()["id"]
    finally:
        conn.close()

    assert client.delete(f"/api/transactions/{txn_id}").status_code == 204

    conn = db.get_conn()
    try:
        again = splitwise_sync.sync(conn, fetcher=fetcher_for([expense(48, paid=250.0, share=50.0)]))
        assert again["dismissed"] == 1
        assert conn.execute("SELECT count(*) FROM transactions").fetchone()[0] == 0
    finally:
        conn.close()


# --- the note: what the expense was for --------------------------------------
#
# Order of precedence, as asked: a description somebody typed; otherwise your
# three most expensive products by *your part* of the price. The #49 fixture is
# the real order — it's the one where ranking by full price would put the curd
# (₹224 split five ways) above a ₹55 yogurt that was entirely yours.

OTHERS = [5, 8, FRIEND, 11]
ORDER_49 = [
    ("Fast&Up Nightout Instant Hangover Relief Solution & Drink", 125.0, [5]),
    ("Milky Mist Set Curd", 224.0, [5, ME, 8, FRIEND, 11]),
    ("Amul Probiotic Buttermilk", 13.0, [FRIEND]),
    ("Smoodh Lassi Pet", 18.0, [ME]),
    ("Epigamia Greek Yogurt - Blueberry", 55.0, [ME]),
    ("Amul Buttermilk", 39.0, [FRIEND, 5]),
    ("Yakult Probiotic Drink", 90.0, [FRIEND]),
]


def note_for(**kwargs):
    base = dict(paid=0.0, share=120.31, amount=576.0, platform="Swiggy Instamart",
                description="Swiggy Instamart Order #100200300400500", items=ORDER_49)
    base.update(kwargs)
    return splitwise_sync.map_expense(expense(49, **base), ME)["note"]


def test_your_top_three_are_ranked_by_your_part_of_the_price():
    assert note_for() == ("Epigamia Greek Yogurt - Blueberry ₹55 · "
                          "Milky Mist Set Curd ₹44.80 · Smoodh Lassi Pet ₹18")


def test_products_you_are_not_on_never_appear():
    note = note_for()

    assert "Yakult" not in note and "Fast&Up" not in note and "Buttermilk" not in note


def test_a_typed_description_wins_over_the_products():
    assert note_for(description="Weekend groceries for the flat") == "Weekend groceries for the flat"


def test_an_order_whose_description_was_edited_into_words_uses_the_words():
    assert note_for(description="Swiggy Instamart Order #100200300400500 — curd for the week") \
        == "Swiggy Instamart Order #100200300400500 — curd for the week"


def test_a_typed_description_that_happens_to_mention_an_order_is_still_typed():
    """Anchored on the platform: with no itemised notes there's no platform, so
    "Pizza order #2" can't be mistaken for a generated description."""
    raw = expense(7, paid=300.0, share=100.0, description="Pizza order #2")
    raw["notes"] = ""

    assert splitwise_sync.map_expense(raw, ME)["note"] == "Pizza order #2"


def test_more_than_three_says_how_many_were_left_out():
    items = [(f"Thing {i}", 60.0 - i * 10, [ME]) for i in range(5)]

    assert note_for(items=items) == "Thing 0 ₹60 · Thing 1 ₹50 · Thing 2 ₹40 · +2 more"


def test_fewer_than_three_lists_what_there_is():
    assert note_for(items=[("Bread", 45.0, [ME])]) == "Bread ₹45"


def test_a_free_item_is_not_expensive():
    assert note_for(items=[("Free sample", 0.0, [ME]), ("Bread", 45.0, [ME])]) == "Bread ₹45"


def test_ties_keep_the_apps_order():
    assert note_for(items=[("Apples", 30.0, [ME]), ("Bananas", 30.0, [ME])]) \
        == "Apples ₹30 · Bananas ₹30"


def test_no_products_of_yours_falls_back_to_the_platform():
    assert note_for(items=[("Not mine", 99.0, OTHERS)]) == "Swiggy Instamart"


def test_a_comma_inside_a_name_survives_the_separator():
    """Joined with " · " precisely because names like this contain commas."""
    assert note_for(items=[("Aashirvaad Black Pepper, Pure Kali Mirch, 200g", 336.0,
                            [ME, 5, 8, 10, 11, 6])]) \
        == "Aashirvaad Black Pepper, Pure Kali Mirch ₹56"


@pytest.mark.parametrize("name, short", [
    # bracketed details go, but not the text after them
    ("Doritos Nachos (Cheese Flavour) Tortilla Corn Chips", "Doritos Nachos Tortilla Corn Chips"),
    ("Licious Chicken Curry Cut (Small Pieces) - Skinless", "Licious Chicken Curry Cut - Skinless"),
    ("Veet Ready-to-use Wax Strips (Sensitive Skin) (20 strips + 4 post finish wipes) "
     "Upto 28 days of Smoothness", "Veet Ready-to-use Wax Strips Upto 28 days of Smoothness"),
    ("Onion (Pyaaz)", "Onion"),
    # pack sizes in the forms the app actually sends
    ("Aashirvaad Black Pepper, Pure Kali Mirch, 200g", "Aashirvaad Black Pepper, Pure Kali Mirch"),
    ("iD Idli & Dosa Batter - 1 kg", "iD Idli & Dosa Batter"),
    ("French Beans - 250 g", "French Beans"),
    ("Meatizon Chicken Curry Cut 400g", "Meatizon Chicken Curry Cut"),
    ("Potato Pack of 2", "Potato"),
    ("Coca-Cola Soft Drink 6 x 200 ml", "Coca-Cola Soft Drink"),
    # a variant isn't a size
    ("Epigamia Greek Yogurt - Blueberry", "Epigamia Greek Yogurt - Blueberry"),
    ("Surf Excel Matic Top Load Liquid Detergent Pouch", "Surf Excel Matic Top Load Liquid Detergent Pouch"),
    # never trimmed down to nothing
    ("(500g)", "(500g)"),
    ("1 kg", "1 kg"),
])
def test_long_names_are_shortened(name, short):
    assert splitwise_sync._short_name(name) == short


@pytest.mark.parametrize("value, label", [
    (55.0, "₹55"), (44.8, "₹44.80"), (14.6666, "₹14.67"), (71.5, "₹71.50"), (0.004, "₹0"),
])
def test_money_in_a_note_reads_like_a_bill(value, label):
    assert splitwise_sync._money_label(value) == label


# --- a note the import wrote follows the app; one you wrote doesn't ----------

def test_reassigning_an_item_rewrites_an_untouched_note(conn):
    """Otherwise the share updates while the note keeps naming a product you're
    no longer on."""
    before = [("Milky Mist Set Curd", 224.0, [ME, 5]), ("Bread", 45.0, [ME])]
    after = [("Milky Mist Set Curd", 224.0, [5]), ("Bread", 45.0, [ME])]
    run(conn, [expense(49, share=157.0, amount=269.0, items=before)])

    result = run(conn, [expense(49, share=45.0, amount=269.0, items=after)])

    assert result["updated"] == 1
    assert rows(conn)[0]["note"] == "Bread ₹45"
    assert rows(conn)[0]["own_share"] == 45.0


def test_a_note_changes_even_when_the_money_does_not(conn):
    """Same share, different products — the note still has to follow."""
    run(conn, [expense(49, share=45.0, amount=90.0, items=[("Bread", 45.0, [ME])])])

    result = run(conn, [expense(49, share=45.0, amount=90.0, items=[("Butter", 45.0, [ME])])])

    assert result["updated"] == 1
    assert rows(conn)[0]["note"] == "Butter ₹45"


def test_a_note_you_wrote_survives_the_app_changing(conn):
    run(conn, [expense(49, share=157.0, amount=269.0,
                       items=[("Milky Mist Set Curd", 224.0, [ME, 5]), ("Bread", 45.0, [ME])])])
    db.update_transaction(conn, rows(conn)[0]["id"], {"note": "curd for the week"})

    run(conn, [expense(49, share=45.0, amount=269.0,
                       items=[("Milky Mist Set Curd", 224.0, [5]), ("Bread", 45.0, [ME])])])

    assert rows(conn)[0]["note"] == "curd for the week"
    assert rows(conn)[0]["own_share"] == 45.0          # the money still followed


def test_a_row_whose_money_you_corrected_keeps_its_note_too(conn):
    """The existing rule: correcting the money by hand detaches the whole row."""
    run(conn, [expense(49, share=45.0, amount=90.0, items=[("Bread", 45.0, [ME])])])
    db.update_transaction(conn, rows(conn)[0]["id"], {"own_share": 50.0})

    result = run(conn, [expense(49, share=45.0, amount=90.0, items=[("Butter", 45.0, [ME])])])

    assert result["diverged"] == 1
    assert rows(conn)[0]["note"] == "Bread ₹45"


def test_a_status_label_survives_a_note_refresh(conn):
    """A held duplicate keeps saying so when its products change."""
    typed(conn, 250.0, 50.0)
    run(conn, [expense(48, paid=250.0, share=50.0, items=[("Coca-Cola Soft Drink", 88.0, [ME, 5])])])
    assert rows(conn)[-1]["note"].startswith("possible duplicate of #")

    run(conn, [expense(48, paid=250.0, share=50.0, items=[("Mountain Dew", 76.0, [ME, 5])])])

    note = rows(conn)[-1]["note"]
    assert note.startswith("possible duplicate of #")
    assert note.endswith(" · Mountain Dew ₹38")


# --- accepting a suspected duplicate answers the question ---------------------

COKE = [("Coca-Cola Soft Drink", 88.0, [ME, 5])]


def flagged_duplicate(conn):
    """He typed the order; the import brings it in again and flags it."""
    typed(conn, 250.0, 50.0)
    run(conn, [expense(48, paid=250.0, share=50.0, items=COKE)])
    row = rows(conn)[-1]
    assert row["note"] == f"possible duplicate of #{rows(conn)[0]['id']} · Coca-Cola Soft Drink ₹44"
    return row


def test_ticking_a_flagged_import_leaves_only_the_products(conn):
    row = flagged_duplicate(conn)

    db.update_transaction(conn, row["id"], {"needs_review": False})

    assert rows(conn)[-1]["note"] == "Coca-Cola Soft Drink ₹44"


def test_accept_all_clears_the_label_too(conn):
    row = flagged_duplicate(conn)

    assert db.confirm_transactions(conn, [row["id"]]) == 1

    assert rows(conn)[-1]["note"] == "Coca-Cola Soft Drink ₹44"
    assert rows(conn)[-1]["needs_review"] == 0


def test_accept_all_over_the_api_clears_the_label(client):
    conn = db.get_conn()
    try:
        row = flagged_duplicate(conn)
    finally:
        conn.close()

    assert client.post("/api/transactions/confirm", json={"ids": [row["id"]]}).json() == {"confirmed": 1}

    stored = {t["id"]: t for t in client.get("/api/transactions?month=2026-09").json()}
    assert stored[row["id"]]["note"] == "Coca-Cola Soft Drink ₹44"


def test_saving_a_correction_from_review_clears_the_label_from_what_is_saved(conn):
    """✎ on a held row sends the note field as the form showed it, label and all."""
    row = flagged_duplicate(conn)

    db.update_transaction(conn, row["id"], {"note": row["note"], "category": "Groceries",
                                            "needs_review": False})

    assert rows(conn)[-1]["note"] == "Coca-Cola Soft Drink ₹44"


def test_an_accepted_duplicate_still_follows_the_app(conn):
    """Removing the label must not make the note look hand-edited, or a friend
    reassigning an item would stop updating it."""
    row = flagged_duplicate(conn)
    db.update_transaction(conn, row["id"], {"needs_review": False})

    run(conn, [expense(48, paid=250.0, share=50.0, items=[("Mountain Dew", 76.0, [ME, 5])])])

    assert rows(conn)[-1]["note"] == "Mountain Dew ₹38"


def test_a_label_alone_leaves_no_note(conn):
    txn = typed(conn, 96.0)
    db.update_transaction(conn, txn["id"], {"note": "possible duplicate of #3", "needs_review": True})

    db.update_transaction(conn, txn["id"], {"needs_review": False})

    assert rows(conn)[0]["note"] is None


def test_removed_in_the_app_is_still_said_after_accepting(conn):
    """That one stays true of the row once he keeps it."""
    run(conn, [expense(1, paid=451.0, share=297.41), expense(2, paid=100.0, share=50.0)])
    run(conn, [expense(2, paid=100.0, share=50.0)])
    gone = [r for r in rows(conn) if r["dedupe_hash"] == "splitwise:1"][0]

    db.update_transaction(conn, gone["id"], {"needs_review": False})

    assert rows(conn)[0]["note"].startswith("removed in the Splitwise app")


def test_editing_an_accepted_note_never_strips_anything(conn):
    """Only answering the review question removes the label — a note he writes
    later, whatever it says, is his."""
    txn = typed(conn, 96.0)
    db.update_transaction(conn, txn["id"], {"note": "possible duplicate of #3 · checked, both real",
                                            "needs_review": False})

    assert rows(conn)[0]["note"] == "possible duplicate of #3 · checked, both real"
