"""Daily sync: pull the bank's daily statement email from Gmail, extract its
transactions, dedupe, store. Per-transaction alert emails (if ever activated)
are handled too, via the alert parser fallback.

Run from the project root:  python -m backend.run_sync
Scheduled daily by launchd (see launchd/ and README), and also triggered
from the dashboard's "Sync now" button.
"""
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from backend import db
from backend.config import (
    INITIAL_LOOKBACK_DAYS,
    gmail_query,
    sms_subject_marker,
    statement_pdf_password,
)
from backend.ingest import gmail_client, reconcile, statement_parser
from backend.ingest.parser import dedupe_hash, parse_message

LAST_SYNC_KEY = "last_internal_date_ms"
# Re-scan a little history each run; dedupe makes the overlap harmless.
OVERLAP_SECONDS = 6 * 3600


def _statement_txns_from_message(service, msg: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Extract statement transactions from a message's attachments or HTML body.
    Returns (transactions, extraction_errors)."""
    txns: List[Dict[str, Any]] = []
    errors: List[str] = []
    password = statement_pdf_password()

    for att in msg["attachments"]:
        name = att["filename"]
        if not any(name.lower().endswith(ext) for ext in statement_parser.STATEMENT_EXTENSIONS):
            continue
        try:
            data = gmail_client.download_attachment(service, msg["id"], att["attachment_id"])
            rows = statement_parser.from_attachment(name, data, password=password)
        except Exception as e:
            rows = []
            errors.append(f"'{name}': {type(e).__name__}: {e}")
            continue
        if rows:
            txns.extend(rows)
        else:
            errors.append(f"'{name}': no transaction table found")

    if not txns and msg.get("body_html") and "<table" in msg["body_html"].lower():
        try:
            txns = statement_parser.from_html(msg["body_html"])
        except Exception as e:
            errors.append(f"HTML body: {type(e).__name__}: {e}")
    return txns, errors


def sync(interactive: bool = True) -> Dict[str, Any]:
    """Pull new mail, parse, reconcile, store.

    `interactive=False` (used by the web app) refuses to open the one-time OAuth
    consent flow, which would otherwise block the request indefinitely.
    """
    conn = db.get_conn()
    db.init_db(conn)

    service = gmail_client.get_service(interactive=interactive)

    last_ms = db.get_state(conn, LAST_SYNC_KEY)
    if last_ms:
        after_epoch = int(last_ms) // 1000 - OVERLAP_SECONDS
    else:
        after_epoch = int((datetime.now() - timedelta(days=INITIAL_LOOKBACK_DAYS)).timestamp())

    messages = gmail_client.fetch_messages(service, gmail_query(), after_epoch)
    marker = sms_subject_marker()

    inserted = duplicates = skipped = review = 0
    max_internal = int(last_ms) if last_ms else 0
    # Identical rows can repeat within one batch when a statement has no balance
    # column; salt the hash with an occurrence counter so both survive, while
    # staying stable across overlapping statements on consecutive days.
    seen_raw: Dict[str, int] = {}

    def insert(txn: Dict[str, Any]) -> None:
        nonlocal inserted, duplicates, review
        occurrence = seen_raw.get(txn["raw_text"], 0)
        seen_raw[txn["raw_text"]] = occurrence + 1
        hash_input = txn["raw_text"] if occurrence == 0 else f"{txn['raw_text']}#{occurrence}"
        txn["dedupe_hash"] = dedupe_hash(hash_input)
        if db.insert_transaction(conn, txn):
            inserted += 1
            if txn.get("needs_review"):
                review += 1
        else:
            duplicates += 1

    for msg in messages:
        max_internal = max(max_internal, msg["internal_date_ms"])
        received_date = datetime.fromtimestamp(msg["internal_date_ms"] / 1000).date().isoformat()

        statement_txns, errors = _statement_txns_from_message(service, msg)
        for txn in statement_txns:
            txn["source"] = "statement"
            insert(txn)
        if statement_txns:
            period = reconcile.period_from_rows(statement_txns)
            if period:
                db.record_statement_period(conn, period[0], period[1], source_ref=msg["subject"])
        for err in errors:
            # Surface extraction failures in the dashboard's review strip.
            insert(
                {
                    "raw_text": f"Statement extraction failed — {err} (email: {msg['subject']})",
                    "source": "statement",
                    "needs_review": True,
                }
            )
        if statement_txns or errors:
            continue

        # No statement content — treat as a per-transaction alert email.
        parsed = parse_message(msg["body_text"], fallback_date=received_date)
        if parsed is None:
            skipped += 1
            continue
        insert(
            {
                "txn_date": parsed.txn_date,
                "amount": parsed.amount,
                "direction": parsed.direction,
                "counterparty": parsed.counterparty,
                "account_last4": parsed.account_last4,
                "balance_after": parsed.balance_after,
                "ref": parsed.ref,
                "raw_text": parsed.raw_text,
                "source": "sms" if marker and marker in msg["subject"] else "email",
                "needs_review": parsed.needs_review,
            }
        )

    # Fold alert rows into any statement row that now covers them, then
    # categorize whatever survived.
    reconciled = reconcile.reconcile(conn)
    auto_categorized = db.apply_rules(conn)
    coverage = db.coverage(conn)
    if max_internal:
        db.set_state(conn, LAST_SYNC_KEY, str(max_internal))
    db.set_state(conn, "last_sync_at", str(int(time.time())))
    conn.close()

    result = {
        "fetched": len(messages),
        "inserted": inserted,
        "duplicates": duplicates,
        "skipped_non_txn": skipped,
        "needs_review": review,
        "merged_with_statement": reconciled["merged"],
        "auto_categorized": auto_categorized,
        "verified_through": coverage["verified_through"],
        "unconfirmed": coverage["unconfirmed_count"],
    }
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] sync: {result}")
    return result


def _quiet_dependency_warnings() -> None:
    """Silence known-harmless startup noise from the Google libraries.

    They warn about Python 3.9 being end-of-life and about LibreSSL on macOS.
    Neither affects this project, and the wall of text buries the sync summary
    and any real error. Scoped to these specific categories so genuine warnings
    still surface.
    """
    import warnings

    warnings.filterwarnings("ignore", category=FutureWarning, module=r"google\..*")
    warnings.filterwarnings("ignore", message=r".*urllib3 v2 only supports OpenSSL.*")


if __name__ == "__main__":
    _quiet_dependency_warnings()
    sync()
