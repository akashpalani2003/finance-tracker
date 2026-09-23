"""Match SMS/email alerts against authoritative statement rows.

The same transaction reaches us twice: as a same-day SMS alert (fast but
best-effort — Canara doesn't SMS every transaction) and later as a row in a
weekly export or monthly e-statement (slow but complete and authoritative).
Their raw text differs and statement rows often carry no parseable reference
number, so neither of `insert_transaction`'s dedupe guards catches the pair.
Without this pass, importing a week's statement would double-count that week.

When a pair is matched the statement row survives — it carries the bank's own
posting date and running balance — and the alert row is marked `superseded_by`
rather than deleted, so the original SMS text stays available for debugging.

Anything the user typed on the alert row (category, note) is copied onto the
survivor. The user annotates alert rows during the week; a statement import must
never silently discard that work.

The pass is idempotent and re-scans everything on each run, so alerts and
statements can arrive in any order.
"""
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

ALERT_SOURCES = ("sms", "email")
# An SMS at 23:58 posts to the statement the next day; some transactions
# (card, NEFT) settle a day later still.
MATCH_WINDOW_DAYS = 2


def _amount_key(amount: Optional[float]) -> Optional[int]:
    """Compare money in paise to sidestep float equality."""
    return None if amount is None else int(round(amount * 100))


def _date_or_none(value: Optional[str]) -> Optional[date]:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _pick_counterparty(statement_row: Dict[str, Any], alert_row: Dict[str, Any]) -> Optional[str]:
    """Statement descriptions win, but fall back to the alert's — SMS text often
    carries a VPA or merchant name where the statement column is blank."""
    return statement_row.get("counterparty") or alert_row.get("counterparty")


def reconcile(conn) -> Dict[str, int]:
    """Returns {'merged': n, 'annotations_moved': n}."""
    statement_rows = [
        dict(r)
        for r in conn.execute(
            """SELECT * FROM transactions
               WHERE source = 'statement' AND superseded_by IS NULL
                 AND txn_date IS NOT NULL AND amount IS NOT NULL AND direction IS NOT NULL
               ORDER BY txn_date, id"""
        ).fetchall()
    ]
    alert_rows = [
        dict(r)
        for r in conn.execute(
            f"""SELECT * FROM transactions
                WHERE source IN ({','.join('?' * len(ALERT_SOURCES))})
                  AND superseded_by IS NULL
                  AND txn_date IS NOT NULL AND amount IS NOT NULL AND direction IS NOT NULL
                ORDER BY txn_date, id""",
            ALERT_SOURCES,
        ).fetchall()
    ]
    if not statement_rows or not alert_rows:
        return {"merged": 0, "annotations_moved": 0}

    # Bucket alerts by (direction, amount) so each statement row only scans
    # plausible partners.
    buckets: Dict[tuple, List[Dict[str, Any]]] = {}
    for row in alert_rows:
        buckets.setdefault((row["direction"], _amount_key(row["amount"])), []).append(row)

    # Score every plausible pairing, then assign closest-first across the whole
    # set. Doing this globally (rather than per statement row in date order)
    # keeps a same-day pair from being broken up by an earlier row grabbing its
    # partner, which decides which row inherits the user's annotations.
    by_id = {row["id"]: row for row in statement_rows + alert_rows}
    pairings = []
    for statement_row in statement_rows:
        statement_date = _date_or_none(statement_row["txn_date"])
        if statement_date is None:
            continue
        candidates = buckets.get((statement_row["direction"], _amount_key(statement_row["amount"])), [])
        for candidate in candidates:
            if candidate["id"] == statement_row["id"]:
                continue
            candidate_date = _date_or_none(candidate["txn_date"])
            if candidate_date is None:
                continue
            distance = abs((statement_date - candidate_date).days)
            if distance <= MATCH_WINDOW_DAYS:
                pairings.append((distance, statement_row["id"], candidate["id"]))
    pairings.sort()

    matched_statements: set = set()
    claimed: set = set()
    merged = annotations_moved = 0

    for _, statement_id, alert_id in pairings:
        if statement_id in matched_statements or alert_id in claimed:
            continue
        statement_row, best = by_id[statement_id], by_id[alert_id]
        matched_statements.add(statement_id)
        claimed.add(alert_id)
        updates: Dict[str, Any] = {}
        if not statement_row.get("category") and best.get("category"):
            updates["category"] = best["category"]
        if not statement_row.get("note") and best.get("note"):
            updates["note"] = best["note"]
        counterparty = _pick_counterparty(statement_row, best)
        if counterparty != statement_row.get("counterparty"):
            updates["counterparty"] = counterparty
        if updates:
            if "category" in updates or "note" in updates:
                annotations_moved += 1
            conn.execute(
                f"UPDATE transactions SET {', '.join(f'{k} = ?' for k in updates)} WHERE id = ?",
                list(updates.values()) + [statement_row["id"]],
            )
            statement_row.update(updates)
        conn.execute(
            "UPDATE transactions SET superseded_by = ? WHERE id = ?",
            (statement_row["id"], best["id"]),
        )
        merged += 1

    conn.commit()
    return {"merged": merged, "annotations_moved": annotations_moved}


def period_from_rows(rows: List[Dict[str, Any]]) -> Optional[tuple]:
    """(min, max) transaction date across parsed statement rows, or None."""
    dates = sorted(d for d in (r.get("txn_date") for r in rows) if d)
    return (dates[0], dates[-1]) if dates else None
