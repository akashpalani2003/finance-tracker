"""Bank SMS forwarded by the phone: capture, the confidence gate, and dedupe.

The trap this file exists to guard: an SMS the parser misreads must never move a
balance on its own. Everything the parser isn't sure about carries
needs_review=1, and every dashboard aggregate excludes those rows — so the tests
here check the *figures*, not just the row, whenever confidence is in play.
"""
import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from backend import config, db, sms_ingest
from backend.ingest.parser import redact

TOKEN = "test-token"

# Real Canara wording (see test_parser.py), with made-up payees and numbers.
UPI_DEBIT = (
    "Dear Customer, Acct XXX123 Dr. INR 250.00 on 01/07/26 to ZOMATO LTD; "
    "UPI: 612345678901; Bal INR 12,345.67.Not you?SMS BLOCKUPI to 9901771222-CanaraBank"
)
SALARY_CREDIT = (
    "An amount of INR 50,000.00 has been credited to XXX123 on 01/07/2026 towards NEFT "
    "by Sender ACME CORP, IFSC ABCD0000001, Sender A/c XXXX1111, Example Bank, "
    "UTR ABCDH00050000001, Total Avail. Bal INR 62345.67- Canara Bank"
)
UNPARSEABLE = "INR 900.00 something entirely unrecognizable happened 01/07/2026"
OTP = "123456 is your OTP for Canara Bank net banking login. Do not share it with anyone."


@pytest.fixture
def conn():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    db.init_db(connection)
    yield connection
    connection.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    """API client on a scratch database, with ingest live and a known token."""
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "sms_ingest_mode", lambda: "live")
    monkeypatch.setattr(config, "sms_ingest_token", lambda: TOKEN)
    monkeypatch.setattr(config, "sms_senders", lambda: ["CANBNK"])
    # Pinned, because the real data/config.json holds everything for review
    # while the phone app is new, and these tests are about the parser's verdict.
    monkeypatch.setattr(config, "sms_review_all", lambda: False)
    from backend import app as app_module

    db.init_db()
    return TestClient(app_module.app)


def sms(client, body=UPI_DEBIT, token=TOKEN, **extra):
    payload = {"body": body, "sender": "AD-CANBNK", "sms_id": "sms-1"}
    payload.update(extra)
    headers = {"X-Finance-Token": token} if token is not None else {}
    return client.post("/api/sms", json=payload, headers=headers)


def capture_lines(tmp_path):
    path = tmp_path / "sms_capture.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def summary(client, month="2026-07"):
    """The monthly cards: income, expense, investment, net."""
    return client.get(f"/api/stats?month={month}").json()["summary"]


# --- authentication -------------------------------------------------------

def test_a_missing_token_is_refused(client):
    assert sms(client, token=None).status_code == 403
    assert client.get("/api/transactions").json() == []


def test_a_wrong_token_is_refused(client):
    assert sms(client, token="not-it").status_code == 403


def test_ingest_is_disabled_when_no_token_is_configured(client, monkeypatch):
    """Fail closed: an unconfigured endpoint must not be an open one."""
    monkeypatch.setattr(config, "sms_ingest_token", lambda: None)
    assert sms(client).status_code == 503


def test_ingest_can_be_turned_off(client, monkeypatch):
    monkeypatch.setattr(config, "sms_ingest_mode", lambda: "off")
    assert sms(client).status_code == 503


# --- capture mode ---------------------------------------------------------

def test_capture_mode_records_the_message_and_creates_nothing(client, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "sms_ingest_mode", lambda: "capture")
    body = sms(client).json()
    assert body["status"] == "captured"
    assert body["template"] == "upi_debit"
    assert body["parsed"]["amount"] == 250.0
    assert client.get("/api/transactions").json() == []

    (line,) = capture_lines(tmp_path)
    assert line["body"] == redact(UPI_DEBIT)
    assert line["parsed"]["counterparty"] == "ZOMATO LTD"


def test_live_mode_captures_too(client, tmp_path):
    """The log is the audit trail as well as the tuning corpus."""
    sms(client)
    (line,) = capture_lines(tmp_path)
    assert line["status"] == "created"
    assert line["txn_id"]


def test_a_skipped_message_is_logged_without_its_body(client, tmp_path):
    """An OTP code is a live credential; it must not sit in a file for months."""
    assert sms(client, body=OTP).json()["status"] == "ignored"
    (line,) = capture_lines(tmp_path)
    assert line["skipped"] is True
    assert line["body"] is None


# --- what the public server keeps -----------------------------------------

LOGIN_NOTICE = (
    "SECURITY ALERT: You have logged in to Net Banking on 01.07.26 09:15:22. If not you, "
    "to lock IB services, SMS LOCKIBU <USERID> to 7799735705. -Canara Bank"
)


def test_a_notice_that_is_not_money_is_logged_without_its_text(client, tmp_path):
    """A login or passcode notice says when he uses his bank. Only the decision
    is kept, never the text — even from a relay that sent it anyway."""
    assert sms(client, body=LOGIN_NOTICE).json()["status"] == "ignored"
    (line,) = capture_lines(tmp_path)
    assert line["body"] is None


def test_no_balance_or_account_digits_are_stored(client, tmp_path):
    """An older relay sends the full text; the server strips it on arrival."""
    for body in (UPI_DEBIT, SALARY_CREDIT):
        txn = sms(client, body=body).json()["transaction"]
        for kept in (txn["raw_text"], capture_lines(tmp_path)[-1]["body"]):
            assert "12,345.67" not in kept and "62345.67" not in kept
            assert "XXX123" not in kept and "XXXX1111" not in kept
        assert txn["balance_after"] is None
        assert txn["account_last4"] is None
        assert txn["amount"] in (250.0, 50000.0)


# --- the confidence gate --------------------------------------------------

def test_a_known_template_counts_immediately(client):
    body = sms(client).json()
    assert body["status"] == "created"
    assert body["needs_review"] is False
    assert body["transaction"]["source"] == "sms"
    assert body["transaction"]["counterparty"] == "ZOMATO LTD"
    assert summary(client)["expense"] == 250.0


def test_an_unparseable_message_lands_in_review_and_changes_no_figure(client):
    body = sms(client, body=UNPARSEABLE).json()
    assert body["status"] == "created"
    assert body["needs_review"] is True
    assert summary(client)["expense"] == 0
    assert summary(client)["income"] == 0


def test_confirming_a_review_row_makes_it_count(client):
    """The ✓ button: PATCH needs_review false and the row joins the cards."""
    txn = sms(client, body=UNPARSEABLE).json()["transaction"]
    client.patch(f"/api/transactions/{txn['id']}",
                 json={"amount": 900.0, "direction": "debit",
                       "txn_date": "2026-07-01", "needs_review": False})
    assert summary(client)["expense"] == 900.0


def test_an_otp_creates_nothing(client):
    assert sms(client, body=OTP).json()["status"] == "ignored"
    assert client.get("/api/transactions").json() == []


def test_a_message_from_another_sender_is_ignored(client):
    body = sms(client, sender="VM-HDFCBK").json()
    assert body == {"status": "ignored", "reason": "sender"}
    assert client.get("/api/transactions").json() == []


# --- deduplication --------------------------------------------------------

def test_the_same_message_twice_makes_one_row(client):
    """The phone is allowed to resend freely; that's what makes its queue safe."""
    assert sms(client).json()["status"] == "created"
    assert sms(client).json()["status"] == "duplicate"
    assert len(client.get("/api/transactions").json()) == 1


def test_two_identical_spends_both_survive(client):
    """Same shop, same amount, same day is two coffees, not one message twice —
    and two real payments always carry two different UPI references."""
    sms(client, sms_id="a")
    sms(client, body=UPI_DEBIT.replace("612345678901", "612345678902"), sms_id="b")
    assert len(client.get("/api/transactions").json()) == 2
    assert summary(client)["expense"] == 500.0


def test_one_payment_arriving_under_two_ids_is_still_one_row(client):
    """A restored SMS backup can hand the relay a message it already sent under a
    different id. The UPI reference is the same payment either way."""
    sms(client, sms_id="before-restore")
    assert sms(client, sms_id="after-restore").json()["status"] == "duplicate"
    assert len(client.get("/api/transactions").json()) == 1


def test_a_row_typed_by_hand_first_sends_the_sms_to_review(client):
    """Otherwise the evening's typing and the day's SMS silently double-count."""
    client.post("/api/transactions", json={
        "amount": 250.0, "direction": "debit", "txn_date": "2026-07-01",
        "counterparty": "Zomato", "category": "Food & Dining"})
    body = sms(client).json()
    assert body["needs_review"] is True
    assert "possible duplicate of #" in body["transaction"]["note"]
    assert summary(client)["expense"] == 250.0


def test_an_unrelated_manual_row_does_not_trigger_the_guard(client):
    client.post("/api/transactions", json={
        "amount": 80.0, "direction": "debit", "txn_date": "2026-07-01",
        "counterparty": "CHAI POINT"})
    assert sms(client).json()["needs_review"] is False
    assert summary(client)["expense"] == 330.0


# --- categorization -------------------------------------------------------

def test_a_known_merchant_categorizes_itself(client):
    """The sticky-category rule the user already taught, applied for free."""
    client.post("/api/transactions", json={
        "amount": 100.0, "direction": "debit", "txn_date": "2026-06-01",
        "counterparty": "ZOMATO LTD", "category": "Food & Dining", "remember": True})
    assert sms(client).json()["transaction"]["category"] == "Food & Dining"


def test_a_settlement_rule_still_zeroes_the_share(client):
    """apply_rules writes the category with a bare UPDATE, so the ₹0 share a
    settlement implies has to be re-derived — or a repayment reads as spending."""
    client.post("/api/transactions", json={
        "amount": 10.0, "direction": "debit", "txn_date": "2026-06-01",
        "counterparty": "ZOMATO LTD", "category": "Splitwise", "remember": True})
    txn = sms(client).json()["transaction"]
    assert txn["category"] == "Splitwise"
    assert txn["own_share"] == 0
    assert summary(client)["expense"] == 0


def test_a_credit_lands_as_income(client):
    body = sms(client, body=SALARY_CREDIT).json()
    assert body["transaction"]["direction"] == "credit"
    assert summary(client)["income"] == 50000.0


def test_every_parser_template_is_trusted():
    """A template added to the parser but not here would send every message it
    matches to review — the kind of drift nobody notices until the strip fills."""
    from backend.ingest.parser import TEMPLATES

    assert set(sms_ingest.CONFIDENT_TEMPLATES) == {name for name, _ in TEMPLATES}


# --- the phone's timestamp ------------------------------------------------

@pytest.mark.parametrize("received_at, expected", [
    ("1783319400000", "2026-07-06"),    # epoch millis, what the relay sends
    ("1783319400", "2026-07-06"),       # epoch seconds
    ("2026-07-06T14:02:00", "2026-07-06"),
    ("2026-07-06", "2026-07-06"),
    ("not a time", None),
    (None, None),
])
def test_the_phones_timestamp_is_read_in_several_shapes(received_at, expected):
    assert sms_ingest.received_date(received_at) == expected


def test_an_unreadable_message_still_gets_a_date(client):
    """GET /api/transactions filters by month, so a row with a NULL date belongs
    to no month and can never be seen, corrected or deleted."""
    txn = sms(client, body=UNPARSEABLE, received_at="2026-07-04T09:30:00").json()["transaction"]
    assert txn["txn_date"] == "2026-07-04"
    assert txn["id"] in [t["id"] for t in client.get("/api/transactions?month=2026-07").json()]


def test_a_message_with_no_date_falls_back_to_when_the_phone_got_it(client):
    body = sms(client, body="Rs.75.00 debited from a/c XXX1234 by UPI to shop@okaxis",
               received_at="2026-07-04T09:30:00").json()
    assert body["transaction"]["txn_date"] == "2026-07-04"


# --- the phone app's history backfill ---------------------------------------

def test_a_backfilled_message_is_only_captured_even_when_live(client, tmp_path):
    """The backfill sends months of history. In live mode, without this, every
    one of them would become a row — duplicating everything already typed."""
    body = sms(client, capture_only=True).json()
    assert body["status"] == "captured"
    assert client.get("/api/transactions").json() == []
    (line,) = capture_lines(tmp_path)
    assert line["capture_only"] is True
    assert line["sender_allowed"] is True


def test_a_backfilled_message_from_an_unknown_sender_is_still_logged(client, tmp_path):
    """So a Canara sender id nobody listed turns up in the corpus, not nowhere."""
    body = sms(client, sender="JM-CANARA", capture_only=True).json()
    assert body["status"] == "captured"
    (line,) = capture_lines(tmp_path)
    assert line["sender_allowed"] is False
    assert line["body"] == redact(UPI_DEBIT)
    assert client.get("/api/transactions").json() == []


def test_a_backfill_still_needs_the_token(client):
    assert sms(client, token="not-it", capture_only=True).status_code == 403


# --- holding everything for review ------------------------------------------

def test_review_all_holds_even_a_confident_parse(client, monkeypatch):
    monkeypatch.setattr(config, "sms_review_all", lambda: True)
    body = sms(client).json()
    assert body["status"] == "created"
    assert body["needs_review"] is True
    assert summary(client)["expense"] == 0


def test_review_all_does_not_change_what_capture_reports(client, monkeypatch):
    """The capture verdict is for tuning templates; 'everything is held' says
    nothing about whether this one matched."""
    monkeypatch.setattr(config, "sms_ingest_mode", lambda: "capture")
    monkeypatch.setattr(config, "sms_review_all", lambda: True)
    assert sms(client).json()["would_need_review"] is False


def test_a_held_row_counts_once_confirmed(client, monkeypatch):
    monkeypatch.setattr(config, "sms_review_all", lambda: True)
    txn = sms(client).json()["transaction"]
    client.post("/api/transactions/confirm", json={"ids": [txn["id"]]})
    assert summary(client)["expense"] == 250.0


# --- typing something the SMS already brought in ----------------------------

def type_zomato(client, amount=250.0, **extra):
    payload = {"amount": amount, "direction": "debit", "txn_date": "2026-07-02",
               "counterparty": "Zomato"}
    payload.update(extra)
    return client.post("/api/transactions", json=payload).json()


def test_typing_after_the_sms_warns_and_labels_the_held_row(client, monkeypatch):
    monkeypatch.setattr(config, "sms_review_all", lambda: True)
    sms_row = sms(client).json()["transaction"]
    typed = type_zomato(client)
    assert typed["possible_duplicate_of"] == sms_row["id"]
    stored = {t["id"]: t for t in client.get("/api/transactions?month=2026-07").json()}
    assert stored[sms_row["id"]]["note"] == f"possible duplicate of #{typed['id']}"


def test_typing_after_an_accepted_sms_warns_but_leaves_its_note_alone(client):
    sms_row = sms(client).json()["transaction"]
    client.patch(f"/api/transactions/{sms_row['id']}", json={"note": "lunch with Maya"})
    typed = type_zomato(client)
    assert typed["possible_duplicate_of"] == sms_row["id"]
    stored = {t["id"]: t for t in client.get("/api/transactions?month=2026-07").json()}
    assert stored[sms_row["id"]]["note"] == "lunch with Maya"


def test_replaying_a_queued_entry_does_not_label_twice(client, monkeypatch):
    """The phone's offline queue resends with the same client_id."""
    monkeypatch.setattr(config, "sms_review_all", lambda: True)
    sms_row = sms(client).json()["transaction"]
    type_zomato(client, client_id="phone-1")
    type_zomato(client, client_id="phone-1")
    stored = {t["id"]: t for t in client.get("/api/transactions?month=2026-07").json()}
    assert stored[sms_row["id"]]["note"].count("possible duplicate of #") == 1


def test_a_different_amount_is_not_a_duplicate(client):
    sms(client)
    assert type_zomato(client, amount=251.0)["possible_duplicate_of"] is None


def test_a_zero_rupee_share_is_never_a_duplicate(client):
    """A friend covered it: nothing left the account, so no SMS can match."""
    sms(client)
    assert type_zomato(client, amount=0.0, own_share=250.0)["possible_duplicate_of"] is None


def test_an_sms_already_paired_with_a_typed_row_is_not_pinned_again(client):
    """Typed first, SMS flagged against it, then a genuine second coffee."""
    first = type_zomato(client)
    assert first["possible_duplicate_of"] is None
    assert "possible duplicate of #" in sms(client).json()["transaction"]["note"]
    assert type_zomato(client)["possible_duplicate_of"] is None


# --- payment-app notifications ----------------------------------------------

GPAY = "com.google.android.apps.nbu.paisa.user"


def notify(client, token=TOKEN, **fields):
    payload = {"package": GPAY, "title": "Paid ₹120 to Chai Point",
               "text": "UPI Lite", "posted_at": "1783319400000", "key": "0|gpay|1"}
    payload.update(fields)
    headers = {"X-Finance-Token": token} if token is not None else {}
    return client.post("/api/notifications/capture", json=payload, headers=headers)


def notification_lines(tmp_path):
    path = tmp_path / "notification_capture.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_a_notification_is_logged_and_creates_nothing(client, tmp_path):
    assert notify(client).json() == {"status": "captured", "withheld": False}
    (line,) = notification_lines(tmp_path)
    assert line["package"] == GPAY
    assert line["title"] == "Paid ₹120 to Chai Point"
    assert client.get("/api/transactions").json() == []


def test_notification_capture_needs_the_token(client, tmp_path):
    assert notify(client, token=None).status_code == 403
    assert notify(client, token="not-it").status_code == 403
    assert notification_lines(tmp_path) == []


def test_notification_capture_fails_closed_without_a_token(client, monkeypatch):
    monkeypatch.setattr(config, "sms_ingest_token", lambda: None)
    assert notify(client).status_code == 503


def test_a_notification_carrying_an_otp_is_logged_without_its_text(client, tmp_path):
    body = notify(client, title="Google Pay",
                  big_text="482913 is your OTP to add a card. Do not share.").json()
    assert body["withheld"] is True
    (line,) = notification_lines(tmp_path)
    assert line["title"] is None and line["big_text"] is None
    assert line["package"] == GPAY


# --- accepting a flagged SMS row --------------------------------------------

def test_ticking_an_sms_flagged_against_a_typed_row_clears_its_note(client):
    client.post("/api/transactions", json={
        "amount": 250.0, "direction": "debit", "txn_date": "2026-07-01", "counterparty": "Zomato"})
    txn = sms(client).json()["transaction"]
    assert txn["note"].startswith("possible duplicate of #")

    client.patch(f"/api/transactions/{txn['id']}", json={"needs_review": False})

    stored = {t["id"]: t for t in client.get("/api/transactions?month=2026-07").json()}
    assert stored[txn["id"]]["note"] is None
    assert summary(client)["expense"] == 500.0


# --- Canara's chat (RCS) messages ---------------------------------------------

RCS_AGENT = "canara_bank_rl0i4xa6_agent@rbm.goog"


@pytest.mark.parametrize("sender, allowed, expected", [
    (RCS_AGENT, ["CANBNK", "Canara Bank"], True),     # how he typed it in settings
    (RCS_AGENT, ["canara_bank"], True),
    ("AD-CANBNK-S", ["CANBNK", "Canara Bank"], True),
    ("jd-canbnk-s", ["CANBNK"], True),
    ("VM-HDFCBK", ["CANBNK", "Canara Bank"], False),
    (RCS_AGENT, ["CANBNK"], False),                    # the chat agent needs its own entry
    ("VM-HDFCBK", ["", " - "], False),                 # a blank entry must not match everything
])
def test_senders_match_ignoring_case_spaces_and_punctuation(sender, allowed, expected):
    assert sms_ingest.sender_allowed(sender, allowed) is expected


def test_a_chat_message_from_canara_becomes_a_transaction(client, tmp_path, monkeypatch):
    """Same wording as the SMS, from an address no plain substring match finds."""
    monkeypatch.setattr(config, "sms_senders", lambda: ["CANBNK", "Canara Bank"])
    body = sms(client, sender=RCS_AGENT, channel="rcs").json()
    assert body["status"] == "created"
    assert body["transaction"]["counterparty"] == "ZOMATO LTD"
    (line,) = capture_lines(tmp_path)
    assert line["channel"] == "rcs"
    assert line["sender"] == RCS_AGENT


def test_a_plain_sms_logs_no_channel_unless_told(client, tmp_path):
    sms(client)
    (line,) = capture_lines(tmp_path)
    assert "channel" not in line


# --- a bank message after the Splitwise import --------------------------------

def test_a_bank_message_after_the_splitwise_import_goes_to_review(client):
    """He paid for a group order; Splitwise synced first, the alert came later."""
    conn = db.get_conn()
    try:
        db.insert_transaction(conn, {
            "txn_date": "2026-07-01", "amount": 250.0, "direction": "debit",
            "own_share": 50.0, "counterparty": "ZOMATO", "raw_text": "{}",
            "source": "splitwise", "dedupe_hash": "splitwise:77"})
        conn.commit()
        imported_id = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    finally:
        conn.close()

    body = sms(client).json()

    assert body["needs_review"] is True
    assert body["transaction"]["note"] == f"possible duplicate of #{imported_id}"
    assert summary(client)["expense"] == 50.0          # only his share, once


def test_a_friend_paid_splitwise_row_is_never_matched(client):
    """₹0 paid means nothing left his account, so no bank alert can be it."""
    conn = db.get_conn()
    try:
        db.insert_transaction(conn, {
            "txn_date": "2026-07-01", "amount": 0.0, "direction": "debit",
            "own_share": 250.0, "counterparty": "ZOMATO", "raw_text": "{}",
            "source": "splitwise", "dedupe_hash": "splitwise:78"})
        conn.commit()
    finally:
        conn.close()

    assert sms(client).json()["needs_review"] is False
