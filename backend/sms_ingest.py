"""Turn a bank SMS forwarded by the phone into a transaction.

The SMS Relay app on the phone (android/) POSTs every SMS from the bank to
/api/sms. This module decides what to do with one.

Two properties let the phone side stay simple:

  * Sending is idempotent. `dedupe_hash` keys on the message itself, so the
    phone may resend the same SMS as often as it likes — while the Mac is
    asleep, on a flaky connection, or when its cursor is wound back to replay a
    stretch of the inbox — and only one row is ever created.
  * A message the parser isn't confident about is stored with needs_review=1,
    and every dashboard aggregate already excludes those rows (`live` in db.py).
    So a misparse cannot move a balance or a chart until it's confirmed by hand.

Capture mode logs messages without putting anything in the ledger. It's how
the Canara templates in ingest/parser.py were rewritten against real wording in
September 2026, and how they'd be re-tuned if the bank's wording changes.

"SMS" here covers Canara's chat (RCS) messages too: same wording, sent from an
agent address instead of an SMS header, and posted here by the same relay.
"""
import json
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from backend import config, db
from backend.ingest.parser import (
    ParsedTxn,
    dedupe_hash,
    normalize,
    parse_message,
    redact,
    should_skip,
)
from backend.ingest.reconcile import MATCH_WINDOW_DAYS

# Templates named in parser.TEMPLATES matched a known bank's sentence shape, so
# their fields can be trusted. "fallback" found an amount and a direction word
# loose in the text, and "unparsed" found neither — both go to review.
CONFIDENT_TEMPLATES = ("upi_debit", "upi_credit", "upi_paid", "neft_credit", "amount_of",
                       "dcb_upi_debit", "dcb_upi_credit", "dcb_mandate")


def capture_path():
    """Resolved per call so tests can repoint db.DATA_DIR at a tmp_path."""
    return db.DATA_DIR / "sms_capture.jsonl"


def _squash(text: str) -> str:
    """Letters and digits only, lower-cased: "Canara Bank" -> "canarabank"."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def sender_allowed(sender: Optional[str], allowed: List[str]) -> bool:
    """Whether a sender is one of the bank's, however it's written.

    Canara's SMS come from AD-CANBNK-S, VM-CANBNK-S and friends — the operator
    prefix rotates — and its chat (RCS) messages from an agent address like
    canara_bank_rl0i4xa6_agent@rbm.goog. Matching on letters and digits alone
    lets "CANBNK" find the first and "Canara Bank", as a person would type it,
    find the second. The phone app's RelayRules.isBankSender does the same.

    A message with no sender at all is allowed through: the relay always sends
    one, but a hand-made request might not, and the parser is the real filter.
    """
    if not sender:
        return True
    squashed = _squash(sender)
    return any(_squash(a) and _squash(a) in squashed for a in allowed)


def received_date(received_at: Optional[str]) -> Optional[str]:
    """The phone's receipt time as an ISO date, for messages that carry no date.

    The relay sends epoch milliseconds; a timestamp or bare date is accepted too,
    so anything else that posts here — a curl while testing — needn't match it.
    """
    if not received_at:
        return None
    text = str(received_at).strip()
    if text.isdigit():
        stamp = int(text)
        # 13 digits is milliseconds, 10 is seconds; anything else isn't a time.
        if len(text) == 13:
            stamp //= 1000
        elif len(text) != 10:
            return None
        try:
            return date.fromtimestamp(stamp).isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        pass
    try:
        return date.fromisoformat(text[:10]).isoformat()
    except ValueError:
        return None


def is_confident(parsed: ParsedTxn) -> bool:
    """Whether this row can count toward the cards without being looked at.

    Everything else lands in review. The bar is deliberately all-or-nothing: a
    row missing its date would anchor to the wrong month, and one missing its
    direction could move the balance the wrong way.
    """
    return (
        parsed.template in CONFIDENT_TEMPLATES
        and parsed.amount is not None
        and parsed.direction is not None
        and parsed.txn_date is not None
    )


def already_recorded(conn, parsed: ParsedTxn) -> Optional[int]:
    """A row that got there before the bank's message did, or None.

    Either he typed it, or the Splitwise import brought it in first — which
    happens when an order he paid for syncs before its bank alert is delivered
    (a chat message can arrive late, and a sleeping Mac holds everything back).
    A Splitwise row's `amount` is what he paid, which is what the bank debited.

    Same comparison reconcile.py makes between an alert and a statement row:
    direction, amount in paise (float equality is not usable for money), and a
    date within MATCH_WINDOW_DAYS. Merchant text is deliberately not part of it
    — what the user types and what the narration says rarely match.
    """
    if parsed.amount is None or parsed.direction is None or parsed.txn_date is None:
        return None
    row = conn.execute(
        """SELECT id FROM transactions
             WHERE superseded_by IS NULL AND source IN ('manual', 'splitwise')
               AND direction = ?
               AND CAST(ROUND(amount * 100) AS INTEGER) = ?
               AND ABS(JULIANDAY(txn_date) - JULIANDAY(?)) <= ?
             ORDER BY ABS(JULIANDAY(txn_date) - JULIANDAY(?)), id
             LIMIT 1""",
        (parsed.direction, int(round(parsed.amount * 100)), parsed.txn_date,
         MATCH_WINDOW_DAYS, parsed.txn_date),
    ).fetchone()
    return row["id"] if row else None


def typed_after_sms(conn, typed: Dict[str, Any]) -> Optional[int]:
    """The SMS row a hand-typed entry may duplicate, or None.

    already_recorded catches the SMS arriving after the typing. This is the other
    order: the SMS is already in, and he types the same spend from memory. The
    comparison is the same one, run from the typed row's side.

    A ₹0 row is a share a friend covered, which no bank SMS can exist for. An SMS
    row already labelled as a duplicate is already paired with a typed row, so a
    second identical coffee typed later isn't pinned on it too.

    When the SMS row is still in review, the label goes on its note so the ✓
    decision sees it. An accepted row's note is his, so it's left alone and only
    the caller's warning mentions it.
    """
    if not typed.get("amount") or typed.get("direction") is None or not typed.get("txn_date"):
        return None
    row = conn.execute(
        """SELECT id, note, needs_review FROM transactions
             WHERE superseded_by IS NULL AND source = 'sms'
               AND direction = ?
               AND CAST(ROUND(amount * 100) AS INTEGER) = ?
               AND ABS(JULIANDAY(txn_date) - JULIANDAY(?)) <= ?
               AND (note IS NULL OR note NOT LIKE ?)
             ORDER BY ABS(JULIANDAY(txn_date) - JULIANDAY(?)), id
             LIMIT 1""",
        (typed["direction"], int(round(typed["amount"] * 100)), typed["txn_date"],
         MATCH_WINDOW_DAYS, db.DUPLICATE_LABEL.format("") + "%", typed["txn_date"]),
    ).fetchone()
    if not row:
        return None
    if row["needs_review"]:
        note = db.with_status([db.DUPLICATE_LABEL.format(typed["id"])], row["note"])
        conn.execute("UPDATE transactions SET note = ? WHERE id = ?", (note, row["id"]))
        conn.commit()
    return row["id"]


def _append_capture(entry: Dict[str, Any]) -> None:
    """One JSON line per message, the corpus the templates get tuned against.

    Never raises: a full disk or an unwritable data/ must not cost the user a
    transaction, and the row itself is the thing that matters.
    """
    try:
        path = capture_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass


def record(conn, body: str, sender: Optional[str] = None,
           received_at: Optional[str] = None, sms_id: Optional[str] = None,
           mode: str = "capture", log_extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Log one forwarded SMS and, in live mode, turn it into a transaction.

    log_extra is merged into the capture-log line only — the phone's history
    backfill uses it to mark its lines, which never become rows.
    """
    # The phone already strips the balance and account digits (RelayRules.redact);
    # doing it again here means a relay that predates that rule still can't leave
    # them on the server — in the row, the capture log or the dedupe hash.
    body = redact(body)
    fallback = received_date(received_at)
    skipped = should_skip(body)
    parsed = None if skipped else parse_message(body, fallback_date=fallback)

    entry: Dict[str, Any] = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "sender": sender,
        "received_at": received_at,
        "sms_id": sms_id,
        "mode": mode,
        # Only a message that parsed as money keeps its text. An OTP is a live
        # credential, and a login or passcode notice says when he uses his bank —
        # neither belongs in a file on a public server. The decision is still
        # logged, which is what tuning the skip list needs.
        "body": body if parsed else None,
        "skipped": skipped,
        "template": parsed.template if parsed else None,
    }
    if log_extra:
        entry.update(log_extra)
    if parsed:
        entry["parsed"] = {
            "txn_date": parsed.txn_date,
            "amount": parsed.amount,
            "direction": parsed.direction,
            "counterparty": parsed.counterparty,
            "ref": parsed.ref,
        }

    if parsed is None:
        # OTP, promo, an AutoPay pre-debit notice, or no money amount at all.
        entry["status"] = "ignored"
        _append_capture(entry)
        return {"status": "ignored", "template": None}

    confident = is_confident(parsed)
    duplicate_of = None
    if mode == "live":
        duplicate_of = already_recorded(conn, parsed) if confident else None
    needs_review = not confident or duplicate_of is not None
    entry["needs_review"] = needs_review
    if duplicate_of:
        entry["duplicate_of"] = duplicate_of

    if mode != "live":
        entry["status"] = "captured"
        _append_capture(entry)
        return {"status": "captured", "template": parsed.template,
                "would_need_review": needs_review, "parsed": entry.get("parsed")}

    # Applied only to the row, after capture has reported the parser's own
    # verdict — the capture log is for tuning templates, and "held because
    # everything is held" says nothing about whether a template matched.
    if config.sms_review_all():
        needs_review = True
        entry["needs_review"] = True

    row = {
        # An "unparsed" row carries no date at all, and GET /api/transactions
        # filters by month — so without a fallback it would be stranded in a
        # month that never renders, unreviewable and undeletable. The day the
        # message arrived is the honest guess, and review is where it gets fixed.
        "txn_date": parsed.txn_date or fallback or date.today().isoformat(),
        "amount": parsed.amount,
        "direction": parsed.direction,
        "counterparty": parsed.counterparty,
        "account_last4": parsed.account_last4,
        "balance_after": parsed.balance_after,
        "ref": parsed.ref,
        "raw_text": parsed.raw_text or normalize(body),
        "source": "sms",
        # Namespaced like create_transaction's "manual:<client_id>". Folding the
        # phone's message id in means a resend collides with itself, while two
        # genuinely identical SMS — same shop, same amount, same day — are
        # different messages and both survive.
        "dedupe_hash": "sms:" + dedupe_hash(f"{sms_id or ''}|{body}"),
        "needs_review": needs_review,
        "note": db.DUPLICATE_LABEL.format(duplicate_of) if duplicate_of else None,
    }

    if not db.insert_transaction(conn, row):
        entry["status"] = "duplicate"
        _append_capture(entry)
        return {"status": "duplicate", "template": parsed.template}

    created = conn.execute(
        "SELECT * FROM transactions WHERE dedupe_hash = ?", (row["dedupe_hash"],)
    ).fetchone()
    created = dict(created)

    # A known merchant categorizes itself, exactly as a manual entry with no
    # category does (see create_transaction in app.py).
    if created.get("counterparty"):
        db.apply_rules(conn)
        refreshed = conn.execute(
            "SELECT * FROM transactions WHERE id = ?", (created["id"],)
        ).fetchone()
        if refreshed:
            refreshed = dict(refreshed)
            # apply_rules writes the category with a bare UPDATE, so the ₹0 share
            # that a settlement category implies doesn't follow it. Re-applying
            # the category through update_transaction picks that up — otherwise a
            # rule mapping a friend's VPA to Splitwise would land the repayment in
            # Expenses instead of cancelling a debt.
            created = db.update_transaction(
                conn, created["id"], {"category": refreshed["category"]}
            ) or refreshed

    entry["status"] = "created"
    entry["txn_id"] = created["id"]
    _append_capture(entry)
    return {"status": "created", "template": parsed.template,
            "needs_review": bool(created["needs_review"]), "transaction": created}
