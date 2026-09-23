"""The rows that explain the Splitwise position, and the total they must add to.

The trap this file exists to guard: the ledger's running total and the Splitwise
card are computed by different code — `splitwise_ledger` walks rows, while
`current_splitwise` sums SPLIT_DELTA in SQL. If they ever disagree the feature is
worse than useless, because it would send you hunting for drift that isn't there.
Every test here checks them against each other rather than against a literal.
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


def add(client, **body):
    full = {"amount": 3000, "direction": "debit", "txn_date": "2026-07-10",
            "counterparty": "DINNER"}
    full.update(body)
    return client.post("/api/transactions", json=full).json()


def ledger(client):
    return client.get("/api/splitwise/ledger").json()


def position(client, month="2026-07"):
    return client.get(f"/api/stats?month={month}").json()["splitwise"]


def assert_ties_out(client, month="2026-07"):
    """The whole point of the feature: opening + every delta == the card."""
    led = ledger(client)
    walked = led["opening"] + sum(r["delta"] for r in led["rows"])
    assert round(walked, 2) == led["position"] == round(position(client, month), 2)
    if led["rows"]:
        # Newest first, so the top row carries the current position.
        assert led["rows"][0]["running"] == led["position"]
    return led


# --- the core guarantee ---------------------------------------------------

def test_an_empty_ledger_ties_out(client):
    led = assert_ties_out(client)
    assert led["rows"] == []
    assert led["anchor"] is None


def test_a_fronted_dinner_appears_as_money_owed_to_you(client):
    add(client, own_share=1000)
    led = assert_ties_out(client)
    assert len(led["rows"]) == 1
    assert led["rows"][0]["delta"] == 2000
    assert led["rows"][0]["running"] == 2000


def test_a_friend_covering_you_appears_as_money_you_owe(client):
    add(client, amount=0, own_share=500)
    led = assert_ties_out(client)
    assert led["rows"][0]["delta"] == -500


def test_the_list_is_newest_first_but_the_total_accumulates_from_the_anchor(client):
    """Order matches every other list in the app; `running` still means "the
    position after this row", so it reads downwards back towards the anchor."""
    add(client, own_share=1000, txn_date="2026-07-10")            # +2000
    add(client, amount=0, own_share=500, txn_date="2026-07-12")   # -500
    led = assert_ties_out(client)
    assert [r["txn_date"] for r in led["rows"]] == ["2026-07-12", "2026-07-10"]
    assert [r["delta"] for r in led["rows"]] == [-500, 2000]
    assert [r["running"] for r in led["rows"]] == [1500, 2000]


def test_it_ties_out_across_a_month_boundary(client):
    """The reason this isn't month-scoped: a July debt is still owed in August."""
    add(client, own_share=1000, txn_date="2026-07-10")
    add(client, amount=0, own_share=500, txn_date="2026-08-03")
    led = assert_ties_out(client, month="2026-08")
    assert len(led["rows"]) == 2
    assert led["position"] == 1500


def test_a_settlement_closes_the_position_out(client):
    add(client, own_share=1000)
    client.post("/api/transactions", json={
        "amount": 2000, "direction": "credit", "txn_date": "2026-07-20",
        "counterparty": "FRIEND", "category": "Splitwise"})
    led = assert_ties_out(client)
    assert led["position"] == 0
    assert led["rows"][0]["delta"] == -2000


# --- the cases that would silently break the total ------------------------

def test_a_settlement_tagged_something_else_still_appears(client):
    """A settlement is exactly own_share = 0 — the category is only a shortcut.
    Filtering this list on the Splitwise category would miss real settlements."""
    add(client, own_share=1000)
    client.post("/api/transactions", json={
        "amount": 2000, "direction": "credit", "txn_date": "2026-07-20",
        "counterparty": "FRIEND", "category": "Transfers", "own_share": 0})
    led = assert_ties_out(client)
    assert len(led["rows"]) == 2
    assert led["position"] == 0


def test_a_share_equal_to_the_amount_is_listed_but_moves_nothing(client):
    """own_share == amount is reachable by hand and passes validation. It has to
    contribute zero, and it's worth seeing precisely because it's usually a slip."""
    add(client, amount=800, own_share=800)
    led = assert_ties_out(client)
    assert len(led["rows"]) == 1
    assert led["rows"][0]["delta"] == 0
    assert led["position"] == 0


def test_an_unsplit_row_is_left_out_entirely(client):
    add(client)                      # no own_share at all
    led = assert_ties_out(client)
    assert led["rows"] == []


def test_a_yulife_funded_split_counts(client):
    """A debt is in rupees whichever pot paid it — the friend repays by UPI."""
    add(client, amount=1000, own_share=500, category="YuLife")
    led = assert_ties_out(client)
    assert led["rows"][0]["account"] == "yulife"
    assert led["position"] == 500


def test_an_unconfirmed_row_is_held_back_and_flagged(client):
    """It renders as an ordinary split in the list but moves nothing — the most
    likely reason a position refuses to reconcile."""
    created = add(client, own_share=1000)
    client.patch(f"/api/transactions/{created['id']}", json={"needs_review": True})
    led = assert_ties_out(client)
    assert led["rows"] == []
    assert len(led["unconfirmed"]) == 1
    assert led["unconfirmed"][0]["delta"] == 2000
    assert led["position"] == 0


def test_confirming_it_moves_it_into_the_ledger(client):
    created = add(client, own_share=1000)
    client.patch(f"/api/transactions/{created['id']}", json={"needs_review": True})
    client.patch(f"/api/transactions/{created['id']}", json={"needs_review": False})
    led = assert_ties_out(client)
    assert led["unconfirmed"] == []
    assert led["position"] == 2000


# --- anchoring ------------------------------------------------------------

def test_anchoring_resets_the_opening_and_clears_the_rows(client):
    add(client, own_share=1000)
    client.post("/api/splitwise", json={"amount": 2400})
    led = assert_ties_out(client)
    assert led["opening"] == 2400
    assert led["rows"] == []            # already inside the figure just entered
    assert led["position"] == 2400
    assert led["anchor"]["amount"] == 2400


def test_splits_after_an_anchor_build_on_it(client):
    client.post("/api/splitwise", json={"amount": 2400})
    add(client, amount=0, own_share=400, txn_date="2026-12-31")
    led = assert_ties_out(client, month="2026-12")
    assert led["opening"] == 2400
    assert led["position"] == 2000


def test_a_back_dated_split_stays_out(client):
    """The figure copied from the app already included it."""
    client.post("/api/splitwise", json={"amount": 2400})
    add(client, own_share=1000, txn_date="2026-07-10")
    led = assert_ties_out(client)
    assert led["rows"] == []
    assert led["position"] == 2400


def test_deleting_a_row_keeps_the_total_tied(client):
    add(client, own_share=1000)
    second = add(client, amount=0, own_share=500, txn_date="2026-07-12")
    client.delete(f"/api/transactions/{second['id']}")
    led = assert_ties_out(client)
    assert len(led["rows"]) == 1
    assert led["position"] == 2000


def test_editing_a_share_keeps_the_total_tied(client):
    created = add(client, own_share=1000)
    client.patch(f"/api/transactions/{created['id']}", json={"own_share": 1500})
    led = assert_ties_out(client)
    assert led["rows"][0]["delta"] == 1500


# --- "still matches": re-anchoring without changing the figure ---------------
#
# Cross-verifying against the Splitwise app usually ends with the tracker already
# right, and there was no way to record that except retyping the same number.
# This button moves the window to today and leaves the figure alone.

from datetime import date  # noqa: E402  (kept with the tests it belongs to)


def confirm(client, acknowledge_held=False):
    return client.post("/api/splitwise/confirm",
                       json={"acknowledge_held": acknowledge_held})


def test_confirming_does_not_move_the_figure(client):
    """The property the whole button rests on."""
    add(client, amount=3000, own_share=1000)
    before = position(client)

    body = confirm(client).json()

    assert round(body["splitwise"], 2) == round(before, 2) == round(position(client), 2)


def test_confirming_starts_the_ledger_again_from_today(client):
    add(client, amount=3000, own_share=1000)
    add(client, amount=0, own_share=400, direction="debit")
    assert len(ledger(client)["rows"]) == 2

    confirm(client)

    led = ledger(client)
    assert led["rows"] == []
    assert led["anchor"]["as_of_date"] == date.today().isoformat()
    assert round(led["opening"], 2) == round(led["position"], 2)


def test_confirming_leaves_the_transactions_alone(client):
    """It records that you checked; it isn't a correction."""
    add(client, amount=3000, own_share=1000)
    before = client.get("/api/transactions?month=2026-07").json()

    confirm(client)

    assert client.get("/api/transactions?month=2026-07").json() == before


def test_the_figure_comes_from_the_server_not_the_page(client):
    """A page open since before tonight's import is showing a stale figure. If
    that figure were the one anchored, the row that arrived in between would be
    swallowed by the new after_txn_id — silently changing the position."""
    add(client, amount=3000, own_share=1000)
    stale = position(client)
    add(client, amount=0, own_share=400, direction="debit")   # arrives meanwhile
    fresh = position(client)
    assert round(fresh, 2) != round(stale, 2)

    body = confirm(client).json()

    assert round(body["splitwise"], 2) == round(fresh, 2)
    assert round(ledger(client)["opening"], 2) == round(fresh, 2)


def test_it_ties_out_afterwards(client):
    add(client, amount=3000, own_share=1000)
    confirm(client)
    add(client, amount=0, own_share=400, direction="debit")

    assert_ties_out(client)


def test_confirming_with_nothing_anchored_yet_writes_the_first_anchor(client):
    add(client, amount=3000, own_share=1000)
    assert ledger(client)["anchor"] is None
    before = position(client)

    confirm(client)

    assert ledger(client)["anchor"] is not None
    assert round(position(client), 2) == round(before, 2)


# --- the warning about splits that haven't been confirmed -------------------

def hold(client, **body):
    """A split still awaiting its ✓, as an import leaves one."""
    txn = add(client, **body)
    client.patch(f"/api/transactions/{txn['id']}", json={"needs_review": True})
    return txn


def test_it_refuses_while_a_split_is_waiting_to_be_confirmed(client):
    hold(client, amount=0, own_share=400, direction="debit")

    response = confirm(client)

    assert response.status_code == 409
    assert "1 split is still waiting" in response.json()["detail"]
    assert ledger(client)["anchor"] is None          # nothing was written


def test_the_refusal_counts_what_the_tab_shows(client):
    hold(client, amount=0, own_share=400, direction="debit")
    hold(client, amount=0, own_share=250, direction="debit")

    detail = confirm(client).json()["detail"]

    assert f"{len(ledger(client)['unconfirmed'])} splits are still waiting" in detail


def test_acknowledging_lets_it_through(client):
    hold(client, amount=0, own_share=400, direction="debit")

    assert confirm(client, acknowledge_held=True).status_code == 200
    assert ledger(client)["anchor"] is not None


def test_a_split_confirmed_after_the_anchor_no_longer_moves_the_figure(client):
    """Why the question above exists. An anchor sets after_txn_id = MAX(id), and
    the position counts only rows past it — so a ✓ given afterwards moves
    nothing, permanently. Pinned so the warning can't be tidied away as noise."""
    held = hold(client, amount=0, own_share=400, direction="debit")
    confirm(client, acknowledge_held=True)
    anchored = position(client)

    client.patch(f"/api/transactions/{held['id']}", json={"needs_review": False})

    assert round(position(client), 2) == round(anchored, 2)


def test_a_split_already_behind_an_older_anchor_is_not_counted_again(client):
    """It's already stranded; this button doesn't make that worse, and shouldn't
    nag about it either."""
    hold(client, amount=0, own_share=400, direction="debit")
    confirm(client, acknowledge_held=True)

    assert confirm(client).status_code == 200
