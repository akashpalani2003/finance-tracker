"""Splitting a payment from the tracker into the group Splitwise app.

The trap this file guards is the round trip. The tracker posts an expense to the
app, and every night the import fetches every expense back. If the tracker row
weren't turned into that expense's import, the nightly sync would create a
second row for the same money. So the key test is the one that splits a payment
and then runs a sync: it must create nothing.

Nothing here touches the network: `create_split` takes a fetcher and a poster,
and FakeApp below answers the way the app's serializer does.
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
DOLLAR_GROUP = 4


def user(uid, name):
    return {"id": uid, "username": name.lower(), "name": name,
            "email": f"{name.lower()}@example.com", "phone_number": "9999999999"}


USERS = [user(OTHER, "Jordan"), user(ME, "Alex"), user(FRIEND, "Sam")]
GROUPS = [
    {"id": GROUP, "name": "Groceries", "currency": "₹", "members": USERS},
    {"id": DOLLAR_GROUP, "name": "Goa", "currency": "$", "members": USERS},
]


class FakeApp:
    """Accepts a POST /expenses/ and answers like the app: shares worked out,
    amounts as strings, an id, the payer and shares listed with nested users."""

    def __init__(self, reject=None):
        self.expenses = []
        self.posted = []
        self.reject = reject

    def fetch(self, path):
        return {"/users/": list(USERS), "/groups/": list(GROUPS),
                "/expenses/": list(self.expenses), "/settlements/": []}[path]

    def post(self, path, body):
        assert path == "/expenses/"
        self.posted.append(body)
        if self.reject:
            raise splitwise_sync.AppRejected(self.reject)
        amount = float(body["amount"])
        people = body["shares"]
        if body["split_type"] == "EQUAL":
            owed = {s["user_id"]: round(amount / len(people), 2) for s in people}
        elif body["split_type"] == "EXACT":
            owed = {s["user_id"]: s["amount_owed"] for s in people}
        else:
            units = sum(s["share_units"] for s in people)
            owed = {s["user_id"]: round(amount * s["share_units"] / units, 2) for s in people}
        names = {u["id"]: u for u in USERS}
        expense = {
            "id": 900 + len(self.expenses), "group_id": body["group_id"],
            "description": body["description"], "amount": body["amount"],
            "category": body["category"], "split_type": body["split_type"], "notes": "",
            "date": body["date"], "created_at": "2026-12-12T06:00:00Z",
            "payers": [{"user": names[p["user_id"]], "amount_paid": p["amount_paid"]}
                       for p in body["payers"]],
            "shares": [{"user": names[uid], "amount_owed": f"{value:.2f}"}
                       for uid, value in owed.items()],
        }
        self.expenses.append(expense)
        return expense


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(config, "load_user_config", lambda: {
        "splitwise_api_url": "http://example.invalid/api",
        "splitwise_user": "alex",
        "splitwise_review_all": True,
    })


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


def sms_row(conn, amount=600.0, *, direction="debit", note=None, needs_review=1,
            source="sms", own_share=None, category="Food & Dining", ref="612345678901"):
    db.insert_transaction(conn, {
        "txn_date": "2026-12-11", "amount": amount, "direction": direction,
        "counterparty": "SWIGGY", "ref": ref, "raw_text": "Acct XXX*** Dr. INR ...",
        "source": source, "dedupe_hash": f"{source}:{amount}:{direction}:{ref}",
        "category": category, "note": note, "needs_review": needs_review,
        "own_share": own_share,
    })
    return conn.execute("SELECT MAX(id) AS id FROM transactions").fetchone()["id"]


def row(conn, txn_id):
    return dict(conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone())


def split(conn, app, txn_id, **body):
    body.setdefault("group_id", GROUP)
    body.setdefault("people", [{"user_id": ME}, {"user_id": FRIEND}])
    return splitwise_sync.create_split(conn, txn_id, body, fetcher=app.fetch, poster=app.post)


def sync(conn, app):
    db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")
    return splitwise_sync.sync(conn, fetcher=app.fetch)


# --- what goes to the app ----------------------------------------------------

def test_an_equal_split_is_posted_as_paid_by_you(conn):
    app = FakeApp()
    split(conn, app, sms_row(conn), description="Dinner")

    body = app.posted[0]
    assert body["group_id"] == GROUP
    assert body["description"] == "Dinner"
    assert body["amount"] == "600.00"
    assert body["date"] == "2026-12-11"
    assert body["split_type"] == "EQUAL"
    assert body["payers"] == [{"user_id": ME, "amount_paid": "600.00"}]
    assert body["shares"] == [{"user_id": ME}, {"user_id": FRIEND}]
    # Who did it, so the app notifies the friend and not you
    assert body["actor_id"] == ME and body["created_by_id"] == ME
    # Tracker category mapped back to the app's
    assert body["category"] == "FOOD"


def test_description_defaults_to_the_merchant(conn):
    app = FakeApp()
    split(conn, app, sms_row(conn))
    assert app.posted[0]["description"] == "SWIGGY"


def test_exact_and_shares_send_their_figures(conn):
    app = FakeApp()
    split(conn, app, sms_row(conn, ref="1"), split_type="EXACT",
          people=[{"user_id": ME, "amount": 450}, {"user_id": FRIEND, "amount": 150}])
    split(conn, app, sms_row(conn, ref="2"), split_type="SHARES",
          people=[{"user_id": ME, "units": 1}, {"user_id": FRIEND, "units": 2}])

    assert app.posted[0]["shares"] == [{"user_id": ME, "amount_owed": 450.0},
                                       {"user_id": FRIEND, "amount_owed": 150.0}]
    assert app.posted[1]["shares"] == [{"user_id": ME, "share_units": 1.0},
                                       {"user_id": FRIEND, "share_units": 2.0}]


# --- what happens to the row --------------------------------------------------

def test_the_row_becomes_the_imported_expense(conn):
    app = FakeApp()
    txn_id = sms_row(conn)
    result = split(conn, app, txn_id, description="Dinner")

    stored = row(conn, txn_id)
    assert stored["source"] == "splitwise"
    assert stored["dedupe_hash"] == f"splitwise:{result['expense_id']}"
    assert json.loads(stored["raw_text"])["id"] == result["expense_id"]
    assert stored["amount"] == 600.0
    assert stored["own_share"] == 300.0
    assert stored["needs_review"] == 0          # splitting accepts it
    # Annotation stays: merchant, category, the bank ref
    assert stored["counterparty"] == "SWIGGY"
    assert stored["category"] == "Food & Dining"
    assert stored["ref"] == "612345678901"
    # No note of his, so the description becomes the note (and follows the app)
    assert stored["note"] == "Dinner"


def test_his_own_note_stays_and_a_duplicate_label_goes(conn):
    app = FakeApp()
    txn_id = sms_row(conn, note="possible duplicate of #7 · team lunch")
    split(conn, app, txn_id, description="Lunch")
    assert row(conn, txn_id)["note"] == "team lunch"


def test_the_shares_split_takes_its_figure_from_the_app(conn):
    """The app's rounding is the one that counts, not anything worked out here."""
    app = FakeApp()
    txn_id = sms_row(conn, amount=100.0)
    split(conn, app, txn_id, split_type="SHARES",
          people=[{"user_id": ME, "units": 1}, {"user_id": FRIEND, "units": 2}])
    assert row(conn, txn_id)["own_share"] == 33.33


def test_paying_entirely_for_someone_else_is_a_zero_share(conn):
    app = FakeApp()
    txn_id = sms_row(conn)
    split(conn, app, txn_id, people=[{"user_id": FRIEND}])
    assert row(conn, txn_id)["own_share"] == 0.0


# --- the round trip ------------------------------------------------------------

def test_a_sync_after_splitting_creates_nothing(conn):
    app = FakeApp()
    txn_id = sms_row(conn)
    split(conn, app, txn_id, description="Dinner")

    result = sync(conn, app)

    assert result["created"] == 0
    assert result["unchanged"] == 1
    assert result["diverged"] == 0
    assert conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_a_friends_later_edit_in_the_app_flows_in(conn):
    app = FakeApp()
    txn_id = sms_row(conn)
    split(conn, app, txn_id, description="Dinner")
    expense = app.expenses[0]
    expense["shares"] = [{"user": user(ME, "Alex"), "amount_owed": "200.00"},
                         {"user": user(FRIEND, "Sam"), "amount_owed": "200.00"},
                         {"user": user(OTHER, "Jordan"), "amount_owed": "200.00"}]
    expense["description"] = "Dinner for three"

    result = sync(conn, app)

    assert result["updated"] == 1
    stored = row(conn, txn_id)
    assert stored["own_share"] == 200.0
    assert stored["note"] == "Dinner for three"


def test_the_split_counts_toward_the_position(conn):
    app = FakeApp()
    split(conn, app, sms_row(conn))
    assert db.current_splitwise(conn) == pytest.approx(300.0)


# --- refusals -------------------------------------------------------------------

@pytest.mark.parametrize("kwargs, message", [
    ({"direction": "credit"}, "paid out"),
    ({"own_share": 100.0}, "already split"),
    ({"source": "splitwise"}, "already in the Splitwise app"),
])
def test_rows_that_cannot_be_split(conn, kwargs, message):
    app = FakeApp()
    txn_id = sms_row(conn, **kwargs)
    with pytest.raises(splitwise_sync.SplitRefused, match=message):
        split(conn, app, txn_id)
    assert app.posted == []


@pytest.mark.parametrize("body, message", [
    ({"people": [{"user_id": ME}]}, "other person"),
    ({"group_id": DOLLAR_GROUP}, "isn't one you can split in"),
    ({"people": [{"user_id": ME}, {"user_id": 77}]}, "isn't in that group"),
    ({"split_type": "EXACT", "people": [{"user_id": ME, "amount": 100},
                                        {"user_id": FRIEND, "amount": 100}]}, "add up to"),
    ({"split_type": "SHARES", "people": [{"user_id": ME, "units": 0},
                                         {"user_id": FRIEND, "units": 1}]}, "above zero"),
    ({"split_type": "ITEMS"}, "Unknown way"),
])
def test_splits_that_are_refused_before_reaching_the_app(conn, body, message):
    app = FakeApp()
    txn_id = sms_row(conn)
    before = row(conn, txn_id)
    with pytest.raises(splitwise_sync.SplitRefused, match=message):
        split(conn, app, txn_id, **body)
    assert app.posted == []
    assert row(conn, txn_id) == before


def test_an_app_refusal_leaves_the_row_as_it_was(conn):
    app = FakeApp(reject="Ensure this field has no more than 200 characters.")
    txn_id = sms_row(conn)
    before = row(conn, txn_id)
    with pytest.raises(splitwise_sync.AppRejected, match="200 characters"):
        split(conn, app, txn_id)
    assert row(conn, txn_id) == before


def test_groups_for_split_lists_only_rupee_groups_and_no_phone_numbers():
    app = FakeApp()
    options = splitwise_sync.groups_for_split(app.fetch)
    assert options["me"] == ME
    assert [g["id"] for g in options["groups"]] == [GROUP]
    assert options["groups"][0]["members"][0] == {"id": OTHER, "name": "Jordan"}


# --- the API ---------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    fake = FakeApp()
    monkeypatch.setattr(splitwise_sync, "fetch", lambda base, path: fake.fetch(path))
    monkeypatch.setattr(splitwise_sync, "post", lambda base, path, body: fake.post(path, body))
    return TestClient(app_module.app), fake


def test_the_api_splits_and_explains_refusals(client):
    http, fake = client
    connection = db.get_conn()
    txn_id = sms_row(connection)
    credit_id = sms_row(connection, direction="credit", ref="9")
    connection.close()

    groups = http.get("/api/splitwise/groups")
    assert groups.status_code == 200 and groups.json()["groups"][0]["name"] == "Groceries"

    done = http.post(f"/api/transactions/{txn_id}/split", json={
        "group_id": GROUP, "people": [{"user_id": ME}, {"user_id": FRIEND}]})
    assert done.status_code == 200
    assert done.json()["transaction"]["own_share"] == 300.0

    again = http.post(f"/api/transactions/{txn_id}/split", json={
        "group_id": GROUP, "people": [{"user_id": ME}, {"user_id": FRIEND}]})
    assert again.status_code == 400 and "already" in again.json()["detail"]

    credit = http.post(f"/api/transactions/{credit_id}/split", json={
        "group_id": GROUP, "people": [{"user_id": FRIEND}]})
    assert credit.status_code == 400

    missing = http.post("/api/transactions/999/split", json={
        "group_id": GROUP, "people": [{"user_id": FRIEND}]})
    assert missing.status_code == 404
    assert len(fake.posted) == 1
