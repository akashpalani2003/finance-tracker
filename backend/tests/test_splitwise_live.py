"""The Splitwise card reads its figure from the group app itself.

Before this, the position was whatever had been anchored by hand plus the splits
recorded since. The app knows the real answer — it prints a net balance per
member on its own group screen — so the tracker takes that and anchors it.

Nothing here touches the network: `live_position` takes a fetcher, exactly as
`sync` does.
"""
from datetime import date

import pytest

from backend import config, db, splitwise_sync

ME, FRIEND, OUTSIDER = 7, 6, 11
RUPEES = {"id": 2, "name": "Groceries 🛒", "currency": "₹",
          "members": [{"id": ME}, {"id": FRIEND}]}
DOLLARS = {"id": 1, "name": "Goa Beach Vacation 🏖️", "currency": "$",
           "members": [{"id": ME}, {"id": OUTSIDER}]}
THEIRS = {"id": 3, "name": "Someone else's flat", "currency": "₹",
          "members": [{"id": FRIEND}, {"id": OUTSIDER}]}
USERS = [{"id": ME, "username": "akash", "name": "Akash"},
         {"id": FRIEND, "username": "rahul", "name": "Rahul"}]


def fetcher_for(groups, balances):
    """balances: {group_id: {user_id_as_str: net}} — the app's own shape."""
    def fetch(path):
        if path == "/users/":
            return list(USERS)
        if path == "/groups/":
            return list(groups)
        if path.startswith("/groups/"):
            group_id = int(path.strip("/").split("/")[1])
            return {"id": group_id, "net_balances": balances.get(group_id, {})}
        raise AssertionError(f"unexpected path {path}")
    return fetch


@pytest.fixture(autouse=True)
def app_config(monkeypatch):
    """Every test here, fixture or not — otherwise the ones without a database
    read the real data/config.json and pass only where it names "akash"."""
    monkeypatch.setattr(config, "splitwise_user", lambda: "akash")
    monkeypatch.setattr(config, "splitwise_api_url", lambda: "http://app.test/api")
    monkeypatch.setattr(config, "splitwise_currency", lambda: "₹")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    db.init_db()
    connection = db.get_conn()
    yield connection
    connection.close()


def test_the_position_is_the_apps_own_figure():
    live = splitwise_sync.live_position(
        fetcher_for([RUPEES], {2: {str(ME): 752.23, str(FRIEND): -752.23}}))

    assert live["position"] == 752.23
    assert live["me"] == ME
    assert live["groups"] == [{"id": 2, "name": "Groceries 🛒", "balance": 752.23}]


def test_owing_comes_back_negative():
    live = splitwise_sync.live_position(fetcher_for([RUPEES], {2: {str(ME): -1234.5}}))
    assert live["position"] == -1234.5


def test_groups_in_another_currency_and_other_peoples_groups_are_left_out():
    """A dollar group would put dollars in a rupee figure; a group he isn't in isn't his."""
    live = splitwise_sync.live_position(fetcher_for(
        [RUPEES, DOLLARS, THEIRS],
        {2: {str(ME): 100.0}, 1: {str(ME): 5000.0}, 3: {str(FRIEND): 80.0}}))

    assert live["position"] == 100.0
    assert [g["id"] for g in live["groups"]] == [2]


def test_several_rupee_groups_add_up():
    second = {"id": 4, "name": "Flat", "currency": "₹", "members": [{"id": ME}]}
    live = splitwise_sync.live_position(fetcher_for(
        [RUPEES, second], {2: {str(ME): 752.23}, 4: {str(ME): -200.0}}))
    assert live["position"] == 552.23


def test_a_member_with_no_balance_yet_is_zero_not_a_crash():
    live = splitwise_sync.live_position(fetcher_for([RUPEES], {2: {}}))
    assert live["position"] == 0.0


def test_an_unknown_user_is_refused_rather_than_guessed(monkeypatch):
    monkeypatch.setattr(config, "splitwise_user", lambda: "nobody")
    with pytest.raises(LookupError):
        splitwise_sync.live_position(fetcher_for([RUPEES], {2: {str(ME): 10.0}}))


# --- anchoring --------------------------------------------------------------

def test_the_apps_figure_becomes_the_anchored_position(conn):
    db.set_splitwise(conn, 100.0)

    result = splitwise_sync.anchor_from_app(
        conn, fetcher_for([RUPEES], {2: {str(ME): 752.23}}))

    assert result["anchored"] is True
    assert result["previous"] == 100.0
    assert result["splitwise"] == 752.23
    # Every other figure reads current_splitwise, so they move together
    assert db.current_splitwise(conn) == 752.23
    assert db.stats(conn, "2026-10")["splitwise"] == 752.23


def test_an_unchanged_figure_does_not_write_another_anchor(conn):
    db.set_splitwise(conn, 752.23)
    before = conn.execute("SELECT COUNT(*) FROM splitwise_checkpoints").fetchone()[0]

    result = splitwise_sync.anchor_from_app(
        conn, fetcher_for([RUPEES], {2: {str(ME): 752.23}}))

    assert result["anchored"] is False
    assert conn.execute("SELECT COUNT(*) FROM splitwise_checkpoints").fetchone()[0] == before


def test_splits_typed_after_the_refresh_still_move_the_figure(conn):
    """The app's figure is the starting point, not a ceiling: a split with
    someone outside the app still counts from there."""
    splitwise_sync.anchor_from_app(conn, fetcher_for([RUPEES], {2: {str(ME): 500.0}}))

    db.create_transaction(conn, {
        # The day of the refresh. Dated any earlier, it would sit behind the
        # anchor like any back-dated split — that's test_splits.py's rule, not
        # this one.
        "txn_date": date.today().isoformat(), "amount": 900.0, "own_share": 300.0,
        "direction": "debit", "counterparty": "Dinner with a neighbour",
    })

    assert db.current_splitwise(conn) == 1100.0   # 500 + the 600 he fronted


def test_the_ledger_still_ties_out_to_the_figure(conn):
    """The guarantee the ledger exists for: opening + every delta == the card."""
    splitwise_sync.anchor_from_app(conn, fetcher_for([RUPEES], {2: {str(ME): 500.0}}))
    db.create_transaction(conn, {
        # After the anchor, or there are no rows to walk and this proves nothing
        "txn_date": date.today().isoformat(), "amount": 900.0, "own_share": 300.0,
        "direction": "debit", "counterparty": "Dinner",
    })

    ledger = db.splitwise_ledger(conn)
    walked = ledger["opening"] + sum(row["delta"] for row in ledger["rows"])
    assert round(walked, 2) == round(db.stats(conn, "2026-10")["splitwise"], 2)


def test_when_the_app_cannot_be_reached_the_figure_stays(conn):
    db.set_splitwise(conn, 321.0)

    def broken(path):
        raise ConnectionError("no route to host")

    with pytest.raises(ConnectionError):
        splitwise_sync.anchor_from_app(conn, broken)

    assert db.current_splitwise(conn) == 321.0


def test_when_the_balance_call_fails_the_import_still_counts(conn):
    """An import that worked mustn't be reported as failed because the extra
    balance call didn't."""
    def imports_but_no_balances(path):
        if path == "/users/":
            return list(USERS)
        if path == "/groups/":
            return [RUPEES]
        if path in ("/expenses/", "/settlements/"):
            return []
        raise ConnectionError("balances are down")

    db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")
    result = splitwise_sync.sync(conn, fetcher=imports_but_no_balances)

    assert result["status"] == "ok"
    assert any("position:" in error for error in result["errors"])


def test_the_nightly_import_anchors_the_apps_figure_too(conn):
    def fetch(path):
        if path in ("/expenses/", "/settlements/"):
            return []
        return fetcher_for([RUPEES], {2: {str(ME): 640.0}})(path)

    db.set_state(conn, splitwise_sync.FLOOR_KEY, "2026-01-01T00:00:00+00:00")
    result = splitwise_sync.sync(conn, fetcher=fetch)

    assert result["position"] == 640.0
    assert db.current_splitwise(conn) == 640.0
    assert splitwise_sync.status(conn)["live_at"] is not None


# --- the endpoint -----------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def test_the_endpoint_anchors_what_the_app_says(client, monkeypatch):
    monkeypatch.setattr(splitwise_sync, "fetch",
                        lambda base, path: fetcher_for([RUPEES], {2: {str(ME): 410.5}})(path))

    body = client.post("/api/splitwise/refresh").json()

    assert body["splitwise"] == 410.5
    assert client.get("/api/stats?month=2026-10").json()["splitwise"] == 410.5


def test_an_unreachable_app_is_a_502_not_a_crash(client, monkeypatch):
    def unreachable(base, path):
        raise OSError("connection refused")

    monkeypatch.setattr(splitwise_sync, "fetch", unreachable)
    response = client.post("/api/splitwise/refresh")

    assert response.status_code == 502
    assert "Could not reach" in response.json()["detail"]
    # The figure the card already had is untouched
    assert client.get("/api/stats?month=2026-10").json()["splitwise"] == 0.0


def test_with_no_app_configured_it_says_so(client, monkeypatch):
    monkeypatch.setattr(config, "splitwise_api_url", lambda: "")
    assert client.post("/api/splitwise/refresh").status_code == 503
