"""Pull splits from the group Splitwise app and turn them into transactions.

The app (a self-hosted Splitwise clone the user shares with friends) already
knows exactly who paid a bill and exactly whose share is whose. `own_share` on a
transaction is the single stored field every split figure in this tracker
derives from, so those numbers map straight across with no new model:

    he paid 451, his share 297.41  ->  amount=451, own_share=297.41
    a friend paid, his share 127.28 -> amount=0,   own_share=127.28

The second one is a real row: nothing left the account but he owes someone, and
`_validate_split` in app.py allows a zero amount precisely for that case. Those
are also the rows he never types by hand, which is most of the point of this.

**This pulls, it cannot be pushed to.** The dashboard binds to loopback and
reaches the phone only over Tailscale; `tailscale funnel` is ruled out by design
and the Mac is usually asleep, so the app's server has no way to reach it. A
fetch from here is the only direction that works, once a day at a fixed time —
and because the Mac is often asleep at that time, `is_due` below is written so a
missed run happens as soon as the dashboard is open again.

Two properties let that poll be as crude as the phone's SMS drain macro:

  * `dedupe_hash` is "splitwise:<expense id>", so re-fetching the entire expense
    list costs nothing and misses nothing. There's no cursor to lose and no
    partial state to recover, which is what lets the schedule below be a plain
    "is a run due?" check rather than a queue.
  * Keying on the id rather than a content hash also makes a row *updatable*. A
    friend reassigning an item genuinely changes what the user owes, and a row
    frozen at its first value would drift his position from the app silently.

What it will not do is overwrite his own corrections. Money follows the app;
annotation stays his. See `_untouched`.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from backend import config, db
from backend.ingest.reconcile import MATCH_WINDOW_DAYS

# Where the first-run floor and the last result live. sync_state is a key/value
# table that already exists; nothing here needs a schema change.
FLOOR_KEY = "splitwise_floor"
LAST_SYNC_KEY = "splitwise_last_sync"
LAST_ERROR_KEY = "splitwise_last_error"
LAST_RESULT_KEY = "splitwise_last_result"
LIVE_AT_KEY = "splitwise_live_at"

EXPENSE_PREFIX = "splitwise:"
SETTLEMENT_PREFIX = "splitwise-settle:"

# What an update is allowed to rewrite. Deliberately only the money: a category
# he re-tagged and a note he wrote are his, and the app knows nothing about them.
MONEY_FIELDS = ("txn_date", "amount", "direction", "own_share")

# Connect / read timeouts. The app is on a small cloud box; a slow reply must not
# hold the poll loop open, and this runs unattended.
TIMEOUT = (5, 20)

_ORDER_REF = re.compile(r"#\s*([A-Za-z0-9-]+)\s*$")


# --- fetching ---------------------------------------------------------------

def fetch(base: str, path: str) -> Any:
    """One GET against the app's API, decoded. Imported lazily so the test suite
    and `import backend.app` never need requests present."""
    import requests

    response = requests.get(base + path, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


class AppRejected(ValueError):
    """The app answered, and said no: its message is meant for the user."""


def _flatten_errors(payload: Any) -> str:
    """DRF's error shapes ({"field": ["msg"]}, ["msg"], "msg") as one sentence."""
    if isinstance(payload, dict):
        return "; ".join(_flatten_errors(v) for v in payload.values())
    if isinstance(payload, list):
        return "; ".join(_flatten_errors(v) for v in payload)
    return str(payload)


def post(base: str, path: str, body: Dict[str, Any]) -> Any:
    """One POST against the app's API. A 4xx is the app refusing the input, so
    its message travels to the user as AppRejected; anything else raises."""
    import requests

    response = requests.post(base + path, json=body, timeout=TIMEOUT)
    if 400 <= response.status_code < 500:
        try:
            detail = _flatten_errors(response.json())
        except ValueError:
            detail = response.text[:200]
        raise AppRejected(detail or f"The Splitwise app refused it ({response.status_code})")
    response.raise_for_status()
    return response.json()


def resolve_user(users: Sequence[Dict[str, Any]], who: Any) -> Optional[int]:
    """Which user in the app is "you".

    Accepts the numeric id or a username / display name, because the id is an
    internal detail nobody wants to put in a config file by hand.
    """
    if who is None or who == "":
        return None
    text = str(who).strip()
    if text.isdigit():
        wanted = int(text)
        return wanted if any(u.get("id") == wanted for u in users) else None
    for user in users:
        if text.lower() in (str(user.get("username", "")).lower(),
                            str(user.get("name", "")).lower()):
            return user.get("id")
    return None


def eligible_group_ids(groups: Sequence[Dict[str, Any]], me: int,
                       currency: str) -> set:
    """Groups the user is in, kept in the currency this tracker reports in.

    A group held in another currency is skipped outright rather than converted:
    there's no rate here, and importing it would put dollars in a rupee ledger.
    """
    keep = set()
    for group in groups:
        members = group.get("members") or []
        if not any(m.get("id") == me for m in members):
            continue
        if currency and str(group.get("currency") or "").strip() != currency:
            continue
        keep.add(group.get("id"))
    return keep


# --- mapping (pure: no DB, no network — this is where the tests live) --------

def _side_total(entries: Sequence[Dict[str, Any]], me: int, field: str) -> float:
    """Sum one person's part of payers[] or shares[].

    Summed rather than taken first because the app allows several payer rows on
    one expense, and a share can in principle be listed more than once.
    """
    total = 0.0
    for entry in entries or []:
        user_id = entry.get("user_id")
        if user_id is None:
            user_id = (entry.get("user") or {}).get("id")
        if user_id == me:
            try:
                total += float(entry.get(field) or 0)
            except (TypeError, ValueError):
                continue
    return round(total, 2)


def _notes_json(expense: Dict[str, Any]) -> Dict[str, Any]:
    """The app stores its itemised breakdown as JSON inside a free-text field."""
    raw = expense.get("notes")
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _merchant(expense: Dict[str, Any], notes: Dict[str, Any]) -> Optional[str]:
    """Who the money went to, in the form the rest of the app stores merchants.

    Upper-cased so it lands on the same merchant as a typed entry — BLINKIT is
    already a pinned chip and already carries a category.
    """
    platform = (notes.get("platform") or "").strip()
    if platform:
        return platform.upper()
    description = (expense.get("description") or "").strip()
    if description:
        # "Blinkit Order #1122337398" -> "BLINKIT ORDER". The order number is
        # kept separately as `ref`; leaving it on the merchant would make every
        # order a new merchant and break autocomplete and sticky categories.
        return _ORDER_REF.sub("", description).replace(" Order", "").strip().upper() or None
    return None


def _ref(expense: Dict[str, Any]) -> Optional[str]:
    match = _ORDER_REF.search((expense.get("description") or "").strip())
    return match.group(1) if match else None


# Pack sizes worth dropping from a product name: "- 1 kg", ", 200g", "Pack of 2",
# "6 x 200 ml". Anchored to the end of the name, so a size mid-name is left alone.
_UNIT = (r"(?:g|gm|gms|grams?|kg|kgs|mg|ml|l|ltr|litres?|liters?|pcs?|pieces?|packs?|"
         r"units?|sachets?|strips?|tablets?|capsules?|rolls?|sheets?|pouch(?:es)?|"
         r"bottles?|cans?)")
_PACK_SIZE = re.compile(
    r"[\s,\-–|]*(?:pack\s+of\s+\d+|(?:\d+\s*[x×]\s*)?\d+(?:\.\d+)?\s*" + _UNIT
    + r"(?:\s*[x×]\s*\d+)?)\s*$",
    re.I,
)
_BRACKETED = re.compile(r"\s*\([^()]*\)")


def _short_name(name: Optional[str]) -> str:
    """A product name without its pack size and bracketed details.

    Removes only the bracketed segments, never the text after them: cutting at
    the first "(" turned "Doritos Nachos (Cheese Flavour) Tortilla Corn Chips"
    into "Doritos Nachos". A variant like "Greek Yogurt - Blueberry" isn't a size
    and survives. If trimming would leave almost nothing, the original stands.
    """
    original = (name or "").strip()
    shortened = original
    while _BRACKETED.search(shortened):          # "(A) (B)" and "(A (B))" alike
        shortened = _BRACKETED.sub("", shortened)
    for _ in range(2):                           # a size can follow a size
        trimmed = _PACK_SIZE.sub("", shortened).strip()
        if len(trimmed) >= 3:
            shortened = trimmed
    shortened = re.sub(r"\s{2,}", " ", shortened)
    shortened = re.sub(r"[\s,\-–|/]+$", "", shortened).strip()
    return shortened if len(shortened) >= 3 else original


def _money_label(value: float) -> str:
    """₹55 when whole, ₹44.80 otherwise — a note, so no more precision than a bill."""
    rounded = round(value, 2)
    if abs(rounded - round(rounded)) < 0.005:
        return f"₹{int(round(rounded))}"
    return f"₹{rounded:.2f}"


def _is_generated_description(description: str, notes: Dict[str, Any]) -> bool:
    """Whether the description is the app's own "<Platform> Order #<ref>".

    Anchored on the order's platform rather than on the word "order" alone, so a
    hand-typed "Pizza order #2" — which has no itemised notes — isn't mistaken for
    a generated one and thrown away. A friend editing an order's description into
    words makes it stop matching, and it's used as written.
    """
    platform = (notes.get("platform") or "").strip()
    if not platform:
        return False
    pattern = r"^\s*" + re.escape(platform) + r"\s+order\s*#\s*[A-Za-z0-9-]+\s*$"
    return re.match(pattern, description, re.I) is not None


def _my_items(notes: Dict[str, Any], me: int) -> List[tuple]:
    """(name, your part) for each product you're on, most expensive to you first.

    Your part is price ÷ the people it's assigned to. Summed and scaled for the
    delivery fee that reproduces the app's share to the paisa, so it is exact —
    but it isn't scaled here: the fee isn't a product. Ties keep the app's order.
    A free item isn't "expensive", and one with no name can't be listed.
    """
    items = notes.get("items")
    if not isinstance(items, list):
        return []
    mine = []
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        members = item.get("assigned_member_ids") or []
        name = (item.get("name") or "").strip()
        try:
            price = float(item.get("price") or 0)
        except (TypeError, ValueError):
            continue
        if me not in members or price <= 0 or not name:
            continue
        mine.append((name, price / len(members), index))
    mine.sort(key=lambda entry: (-entry[1], entry[2]))
    return [(name, part) for name, part, _ in mine]


def _note(expense: Dict[str, Any], notes: Dict[str, Any], me: int) -> Optional[str]:
    """What the expense was for, in the order the user asked for it:

    1. a description somebody typed into the app, as written;
    2. otherwise your three most expensive products by your part of the price,
       e.g. "Epigamia Greek Yogurt - Blueberry ₹55 · Milky Mist Set Curd ₹44.80 ·
       Smoodh Lassi Pet ₹18", with "+N more" when you're on more than three;
    3. otherwise the platform's name.

    Joined with " · " because product names contain commas. Who paid is left out.
    """
    description = (expense.get("description") or "").strip()
    if description and not _is_generated_description(description, notes):
        return description
    mine = _my_items(notes, me)
    if mine:
        parts = [f"{_short_name(name)} {_money_label(part)}" for name, part in mine[:3]]
        if len(mine) > 3:
            parts.append(f"+{len(mine) - 3} more")
        return " · ".join(parts)
    return (notes.get("platform") or "").strip() or None


def map_expense(expense: Dict[str, Any], me: int) -> Optional[Dict[str, Any]]:
    """One expense as a transaction, or None if it isn't the user's at all."""
    paid = _side_total(expense.get("payers"), me, "amount_paid")
    share = _side_total(expense.get("shares"), me, "amount_owed")
    if paid == 0 and share == 0:
        return None

    notes = _notes_json(expense)
    return {
        "key": f"{EXPENSE_PREFIX}{expense.get('id')}",
        "txn_date": expense.get("date"),
        "amount": paid,
        "direction": "debit",
        # Equal share means the whole thing was his, which is an ordinary expense.
        # Storing the equal figure instead would make it a zero-delta row, and the
        # Splitwise tab lists those under "no effect" as a probable slip.
        "own_share": None if share == paid else share,
        "counterparty": _merchant(expense, notes),
        "ref": _ref(expense),
        "note": _note(expense, notes, me),
        # Only a fallback: a merchant rule he has already taught wins over this.
        "category_hint": config.splitwise_category_map().get(expense.get("category")),
        "group_id": expense.get("group_id"),
        "created_at": expense.get("created_at"),
    }


def map_settlement(settlement: Dict[str, Any], me: int) -> Optional[Dict[str, Any]]:
    """A repayment as a transaction tagged with the settlement category.

    `own_share = 0` is set explicitly rather than left to the category, because
    insert_transaction doesn't apply `_settles` — only create_transaction does.
    SPLIT_DELTA then gives +amount when he repays and -amount when he's repaid,
    which is what moves the position toward zero in both directions.
    """
    payer_id = settlement.get("payer_id") or (settlement.get("payer") or {}).get("id")
    payee_id = settlement.get("payee_id") or (settlement.get("payee") or {}).get("id")
    if me not in (payer_id, payee_id):
        return None
    try:
        amount = round(float(settlement.get("amount") or 0), 2)
    except (TypeError, ValueError):
        return None
    if amount <= 0:
        return None

    outgoing = payer_id == me
    other = (settlement.get("payee") if outgoing else settlement.get("payer")) or {}
    name = (other.get("name") or "").strip() or None
    return {
        "key": f"{SETTLEMENT_PREFIX}{settlement.get('id')}",
        "txn_date": settlement.get("date"),
        "amount": amount,
        "direction": "debit" if outgoing else "credit",
        "own_share": 0.0,
        "counterparty": name,
        "ref": None,
        "note": (f"settled up with {name}" if name else "settled up"),
        "category_hint": (config.settlement_categories() or [None])[0],
        "group_id": settlement.get("group_id"),
        "created_at": settlement.get("created_at"),
    }


def _remap(raw_text: Optional[str], me: int) -> Optional[Dict[str, Any]]:
    """Re-run the mapping over the payload stored on a row, to recover what this
    module last wrote there."""
    if not raw_text:
        return None
    try:
        payload = json.loads(raw_text)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if "payer_id" in payload or "payee_id" in payload:
        return map_settlement(payload, me)
    return map_expense(payload, me)


# --- eligibility ------------------------------------------------------------

# --- the position the app itself reports -------------------------------------

def live_position(fetcher: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """What you're owed (or owe) according to the group app, right now.

    The app already works out every member's net balance — it's the figure its
    own group screen prints — so this reads that rather than re-deriving it from
    the expense list. Two derivations of one number drift apart; one of them
    being ours and the other being the app's is exactly the drift this is meant
    to end.

    Positive = owed to you, matching the tracker's own sign convention.
    """
    base = config.splitwise_api_url()
    if fetcher is None:
        if not base:
            raise LookupError("No Splitwise app is configured")
        fetcher = lambda path: fetch(base, path)      # noqa: E731

    me = resolve_user(fetcher("/users/"), config.splitwise_user())
    if me is None:
        raise LookupError(f"No user matching {config.splitwise_user()!r} in the app")

    groups = fetcher("/groups/")
    wanted = eligible_group_ids(groups, me, config.splitwise_currency())

    total = 0.0
    per_group = []
    for group in groups:
        if group.get("id") not in wanted:
            continue
        balances = (fetcher(f"/groups/{group['id']}/") or {}).get("net_balances") or {}
        # The app's JSON keys are strings; its Python ones aren't
        raw = balances.get(str(me), balances.get(me, 0.0)) or 0.0
        balance = round(float(raw), 2)
        total += balance
        per_group.append({"id": group.get("id"), "name": group.get("name"), "balance": balance})

    return {"me": me, "position": round(total, 2), "groups": per_group}


def anchor_from_app(conn, fetcher: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Take the app's figure and make it the tracker's anchored position.

    Anchoring rather than only displaying it keeps one definition of "the
    Splitwise position": the ledger, the net balance and the net-worth chart all
    read `current_splitwise`, and a figure shown on the card alone would
    disagree with every one of them.

    Splits still awaiting a ✓ end up behind the new anchor, which here is right
    rather than a loss — they're in the app's figure already, and this is the
    app's figure.
    """
    live = live_position(fetcher)
    before = db.current_splitwise(conn)
    moved = abs(live["position"] - before) > 0.005
    if moved:
        db.set_splitwise(conn, live["position"])
    db.set_state(conn, LIVE_AT_KEY, datetime.now().isoformat(timespec="seconds"))
    return dict(live, previous=round(before, 2), anchored=moved,
                splitwise=db.current_splitwise(conn))


def scheduled_moment(now: datetime, at: str) -> datetime:
    """The most recent moment the daily import was supposed to run.

    Today's slot once `now` has passed it, otherwise yesterday's. Everything
    about the schedule reduces to this one question, which keeps the poll loop
    free of any state beyond the last successful sync.
    """
    hour, minute = (int(part) for part in at.split(":", 1))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return slot if slot <= now else slot - timedelta(days=1)


def is_due(now: datetime, last_sync: Optional[str], at: str) -> bool:
    """Whether a run is owed: never synced, or not since the last scheduled slot.

    This is what makes a missed slot recoverable. The Mac is usually asleep at
    the appointed hour and the dashboard is started by hand, so asking "has the
    latest slot been served?" rather than "is it that time now?" means opening
    the dashboard the next morning runs the import instead of skipping the day.

    `last_sync` is the naive local ISO string set by `sync`, so both sides of the
    comparison are naive local time.
    """
    if not last_sync:
        return True
    try:
        served = datetime.fromisoformat(last_sync)
    except (TypeError, ValueError):
        # An unreadable stamp means we can't prove a run happened; running again
        # is free, so prefer that over never syncing until someone edits the DB.
        return True
    return served < scheduled_moment(now, at)


def next_moment(now: datetime, at: str) -> datetime:
    """When the next scheduled run falls, for the line the Splitwise tab shows."""
    return scheduled_moment(now, at) + timedelta(days=1)


def ensure_floor(conn, dry_run: bool = False) -> str:
    """The moment this was switched on. Nothing created before it is imported.

    Written on the very first run so the first sync creates nothing at all: the
    app's existing history overlaps with rows the user already typed, and it sits
    behind a Splitwise anchor that already accounts for it. Backfilling would
    double-count it.
    """
    floor = db.get_state(conn, FLOOR_KEY)
    if floor:
        return floor
    floor = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if not dry_run:
        db.set_state(conn, FLOOR_KEY, floor)
    return floor


def _moment(text: Optional[str]):
    """One ISO-8601 timestamp as an aware datetime, or None.

    Deliberately not a string comparison: the floor is written here with a
    "+00:00" offset while Django sends "Z", and those two sort against each other
    by punctuation rather than by time.
    """
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def is_eligible(created_at: Optional[str], txn_date: Optional[str],
                floor: str, since: Optional[str]) -> bool:
    """Created since we were switched on, or dated at/after an explicit backfill
    date. `since` is the one-line escape hatch for importing history."""
    if since and txn_date and str(txn_date) >= str(since):
        return True
    created, started = _moment(created_at), _moment(floor)
    if created is None or started is None:
        return False
    return created > started


# --- writing ----------------------------------------------------------------

def duplicate_of(conn, row: Dict[str, Any]) -> Optional[int]:
    """A row already recorded by hand or from SMS for this same spend, or None.

    Same comparison sms_ingest makes — direction, amount in paise (float equality
    is not usable for money), date within MATCH_WINDOW_DAYS — widened past
    source='manual' so an SMS-imported row counts too.

    For a zero-amount row the share is added to the test. Nothing left the
    account, so the amount identifies nothing: without the share every
    friend-paid import would match every other zero-amount split he has typed.
    """
    if row.get("amount") is None or not row.get("direction") or not row.get("txn_date"):
        return None
    paise = int(round(row["amount"] * 100))
    clauses = ["superseded_by IS NULL", "source <> 'splitwise'", "direction = ?",
               "CAST(ROUND(amount * 100) AS INTEGER) = ?",
               "ABS(JULIANDAY(txn_date) - JULIANDAY(?)) <= ?"]
    params: List[Any] = [row["direction"], paise, row["txn_date"], MATCH_WINDOW_DAYS]
    if paise == 0:
        share = row.get("own_share")
        if share is None:
            return None
        clauses.append("CAST(ROUND(COALESCE(own_share, 0) * 100) AS INTEGER) = ?")
        params.append(int(round(share * 100)))
    found = conn.execute(
        f"""SELECT id FROM transactions WHERE {' AND '.join(clauses)}
            ORDER BY ABS(JULIANDAY(txn_date) - JULIANDAY(?)), id LIMIT 1""",
        params + [row["txn_date"]],
    ).fetchone()
    return found["id"] if found else None


def _money(row: Dict[str, Any]) -> tuple:
    """The comparable money half of a mapped row or a stored transaction."""
    def paise(value):
        return None if value is None else int(round(float(value) * 100))
    return (row.get("txn_date"), paise(row.get("amount")),
            row.get("direction"), paise(row.get("own_share")))


def _untouched(stored: Dict[str, Any], previous: Optional[Dict[str, Any]]) -> bool:
    """Whether the row still says what this module last wrote.

    If it doesn't, the user corrected it by hand and an update would throw that
    away — so the app stops being authoritative for that one row.
    """
    return previous is not None and _money(stored) == _money(previous)


def _apply_category(conn, txn_id: int, hint: Optional[str]) -> None:
    """Let a merchant rule categorize the row, exactly as a typed entry with no
    category is categorized, and fall back to the app's own category.

    apply_rules writes the category with a bare UPDATE, so a settlement
    category's implied own_share = 0 doesn't follow it — re-applying through
    update_transaction is what picks that up.
    """
    db.apply_rules(conn)
    row = conn.execute("SELECT category FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    category = row["category"] if row else None
    if not category:
        category = hint
    if category:
        db.update_transaction(conn, txn_id, {"category": category})


def _create(conn, mapped: Dict[str, Any], payload: Dict[str, Any],
            result: Dict[str, Any]) -> None:
    duplicate = duplicate_of(conn, mapped)
    note = mapped.get("note")
    if duplicate:
        note = db.with_status([db.DUPLICATE_LABEL.format(duplicate)], note)
    # Everything waits for a ✓ while review-all is on, not only the suspected
    # duplicates. needs_review already excludes a row from every figure, so this
    # makes the import visible without letting it move anything.
    needs_review = bool(duplicate) or config.splitwise_review_all()
    row = {
        "txn_date": mapped["txn_date"],
        "amount": mapped["amount"],
        "direction": mapped["direction"],
        "counterparty": mapped.get("counterparty"),
        "ref": mapped.get("ref"),
        "raw_text": json.dumps(payload, ensure_ascii=False),
        "source": "splitwise",
        "dedupe_hash": mapped["key"],
        "note": note,
        "own_share": mapped.get("own_share"),
        # Excluded from every balance and every chart until confirmed, which is
        # what makes importing safe to leave on.
        "needs_review": needs_review,
    }
    if not db.insert_transaction(conn, row):
        result["skipped"] += 1
        return
    created = conn.execute(
        "SELECT id FROM transactions WHERE dedupe_hash = ?", (mapped["key"],)
    ).fetchone()
    if created:
        _apply_category(conn, created["id"], mapped.get("category_hint"))
    result["created"] += 1
    if duplicate:
        result["flagged"] += 1


def _update(conn, stored: Dict[str, Any], mapped: Dict[str, Any],
            payload: Dict[str, Any], me: int, result: Dict[str, Any]) -> None:
    previous = _remap(stored.get("raw_text"), me)
    if not _untouched(stored, previous):
        result["diverged"] += 1
        return

    fields: Dict[str, Any] = {}
    if _money(stored) != _money(mapped):
        fields.update({k: mapped.get(k) for k in MONEY_FIELDS})

    # A note follows the app only while it's still the one the import wrote —
    # otherwise reassigning an item would update the share but leave the note
    # naming a product you're no longer on. The comparison regenerates what the
    # import wrote from the payload it wrote it from; any edit of yours makes them
    # differ, and from then on the note is yours. Status labels ride along.
    labels, written = db.split_status(stored.get("note"))
    if written == (previous.get("note") or "") and written != (mapped.get("note") or ""):
        fields["note"] = db.with_status(labels, mapped.get("note"))

    if not fields:
        result["unchanged"] += 1
        return
    db.update_transaction(conn, stored["id"], fields)
    # raw_text is the audit trail and isn't an updatable field, so restamp it
    # directly — the next sync compares against it to decide "untouched".
    conn.execute("UPDATE transactions SET raw_text = ? WHERE id = ?",
                 (json.dumps(payload, ensure_ascii=False), stored["id"]))
    conn.commit()
    result["updated"] += 1


def _flag_removed(conn, seen: set, me: int, result: Dict[str, Any]) -> None:
    """Mark rows whose expense no longer exists in the app.

    Flagged, not deleted: dropping a row the user may have reconciled against is
    not a decision to make on his behalf, and needs_review already keeps it out
    of every figure. Rows he has edited himself are left entirely alone.
    """
    rows = conn.execute(
        """SELECT * FROM transactions
             WHERE source = 'splitwise' AND superseded_by IS NULL AND needs_review = 0"""
    ).fetchall()
    for stored in rows:
        stored = dict(stored)
        if stored["dedupe_hash"] in seen:
            continue
        # The label is also the record that he has already been asked: accepting
        # a flagged row keeps it, so without this check an accepted row would be
        # flagged again on every sync, for as long as the expense stays gone.
        if db.has_removed_label(stored.get("note")):
            continue
        if not _untouched(stored, _remap(stored.get("raw_text"), me)):
            result["diverged"] += 1
            continue
        note = stored.get("note")
        db.update_transaction(conn, stored["id"], {
            "needs_review": True,
            "note": db.with_status([db.REMOVED_LABEL], note),
        })
        result["removed"] += 1


# --- splitting a payment from the tracker -----------------------------------
#
# The other direction from everything above: a payment the tracker already has
# (usually a bank SMS) is posted to the app as a new expense, paid by the user.
# The tracker row then *becomes* that expense — source, dedupe_hash and raw_text
# rewritten exactly as if the sync had imported it — so the next sync finds a
# row for it and runs the ordinary `_update` path instead of creating a second
# one. Edits a friend makes in the app afterwards flow in like any import's.

SPLIT_TYPES = ("EQUAL", "EXACT", "SHARES")


class SplitRefused(ValueError):
    """The row or the split asked for can't be sent; the message says why."""


def _fetcher_or_default(fetcher):
    if fetcher is not None:
        return fetcher
    base = config.splitwise_api_url()
    if not base:
        raise LookupError("No Splitwise app is configured")
    return lambda path: fetch(base, path)             # noqa: E731


def groups_for_split(fetcher: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """The groups a payment could be split in, with who is in each.

    Same eligibility as the import — a group in another currency is left out,
    because a split posted there would come back as an import this tracker skips.
    Only ids and names leave here: the app's user records carry phone numbers.
    """
    fetcher = _fetcher_or_default(fetcher)
    me = resolve_user(fetcher("/users/"), config.splitwise_user())
    if me is None:
        raise LookupError(f"No user matching {config.splitwise_user()!r} in the app")
    groups = fetcher("/groups/") or []
    wanted = eligible_group_ids(groups, me, config.splitwise_currency())
    return {
        "me": me,
        "groups": [
            {
                "id": g.get("id"),
                "name": g.get("name"),
                "currency": g.get("currency"),
                "members": [{"id": m.get("id"), "name": m.get("name") or m.get("username")}
                            for m in (g.get("members") or [])],
            }
            for g in groups if g.get("id") in wanted
        ],
    }


def splittable(row: Dict[str, Any]) -> Optional[str]:
    """Why this row can't be split, or None if it can.

    Mirrored by `canSplit` in Transactions.jsx; this is the one that decides.
    """
    if row.get("direction") != "debit":
        return "Only money you paid out can be split"
    if row.get("source") == "splitwise":
        return "This is already in the Splitwise app"
    if row.get("own_share") is not None:
        return "This payment is already split"
    if row.get("superseded_by") is not None:
        return "This row has been replaced"
    if not row.get("amount") or float(row["amount"]) <= 0:
        return "There's no amount to split"
    if not row.get("txn_date"):
        return "This row has no date"
    return None


def _app_category(tracker_category: Optional[str]) -> str:
    for app_category, ours in config.splitwise_category_map().items():
        if ours and ours == tracker_category:
            return app_category
    return "OTHER"


def build_expense(row: Dict[str, Any], me: int, group: Dict[str, Any],
                  body: Dict[str, Any]) -> Dict[str, Any]:
    """The app's expense payload for this payment, or SplitRefused.

    Checked here as well as in the app so a mistake is explained in the
    tracker's words rather than as a DRF field error.
    """
    split_type = str(body.get("split_type") or "EQUAL").upper()
    if split_type not in SPLIT_TYPES:
        raise SplitRefused(f"Unknown way to split: {split_type}")
    amount = round(float(row["amount"]), 2)
    member_ids = {m.get("id") for m in group.get("members") or []}

    people = body.get("people") or []
    seen, shares = set(), []
    for person in people:
        try:
            user_id = int(person.get("user_id"))
        except (TypeError, ValueError):
            raise SplitRefused("Someone in the split couldn't be read")
        if user_id not in member_ids:
            raise SplitRefused("Someone in the split isn't in that group")
        if user_id in seen:
            continue
        seen.add(user_id)
        share: Dict[str, Any] = {"user_id": user_id}
        if split_type == "EXACT":
            try:
                share["amount_owed"] = round(float(person.get("amount")), 2)
            except (TypeError, ValueError):
                raise SplitRefused("Every person needs an amount")
            if share["amount_owed"] < 0:
                raise SplitRefused("An amount can't be below zero")
        elif split_type == "SHARES":
            try:
                share["share_units"] = float(person.get("units"))
            except (TypeError, ValueError):
                raise SplitRefused("Every person needs a number of shares")
            if share["share_units"] <= 0:
                raise SplitRefused("Shares must be above zero")
        shares.append(share)

    if not any(s["user_id"] != me for s in shares):
        raise SplitRefused("Pick at least one other person to split with")
    if split_type == "EXACT":
        total = round(sum(s["amount_owed"] for s in shares), 2)
        if abs(total - amount) > 0.005:
            raise SplitRefused(f"The amounts add up to {total:.2f}, not {amount:.2f}")

    description = (str(body.get("description") or "").strip()
                   or row.get("counterparty") or "Payment")[:200]
    return {
        "group_id": group["id"],
        "description": description,
        "amount": f"{amount:.2f}",
        "category": _app_category(row.get("category")),
        "split_type": split_type,
        "date": row["txn_date"],
        "payers": [{"user_id": me, "amount_paid": f"{amount:.2f}"}],
        "shares": shares,
        "created_by_id": me,
        # Who made the change: the app notifies everyone involved except them.
        "actor_id": me,
    }


def create_split(conn, txn_id: int, body: Dict[str, Any],
                 fetcher: Optional[Callable[[str], Any]] = None,
                 poster: Optional[Callable[[str, Dict[str, Any]], Any]] = None) -> Dict[str, Any]:
    """Post this payment to the app as a split, then turn the row into it.

    Raises KeyError (no such row), SplitRefused (the row or split isn't valid),
    AppRejected (the app said no), LookupError (not configured / user unknown),
    or whatever the network raises. Only after the app has accepted the expense
    is the row touched, so every failure leaves it exactly as it was.

    If the app saves and the rewrite below then fails, nothing is lost: the
    nightly import creates the row anyway and `duplicate_of` flags it against
    this one.
    """
    stored = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if stored is None:
        raise KeyError(txn_id)
    stored = dict(stored)
    reason = splittable(stored)
    if reason:
        raise SplitRefused(reason)

    fetcher = _fetcher_or_default(fetcher)
    if poster is None:
        base = config.splitwise_api_url()
        poster = lambda path, payload: post(base, path, payload)   # noqa: E731

    options = groups_for_split(fetcher)
    me = options["me"]
    try:
        group_id = int(body.get("group_id"))
    except (TypeError, ValueError):
        raise SplitRefused("Pick a group")
    group = next((g for g in options["groups"] if g["id"] == group_id), None)
    if group is None:
        raise SplitRefused("That group isn't one you can split in")

    reply = poster("/expenses/", build_expense(stored, me, group, body))
    mapped = map_expense(reply or {}, me)
    if mapped is None or not (reply or {}).get("id"):
        # Saved in the app but unreadable here: leave the row alone and let the
        # nightly import bring it in (flagged against this row as a duplicate).
        raise AppRejected("The Splitwise app saved it but its reply couldn't be read; "
                          "it will arrive with the next sync")

    # A note he wrote stays his. With none, the app's description becomes the
    # note — the same one an import would write, so it follows edits in the app.
    labels, written = db.split_status(stored.get("note"))
    note = stored.get("note") if written else db.with_status(labels, mapped.get("note"))
    db.link_to_splitwise(conn, txn_id, {
        "dedupe_hash": mapped["key"],
        "raw_text": json.dumps(reply, ensure_ascii=False),
        "txn_date": mapped["txn_date"],
        "amount": mapped["amount"],
        "own_share": mapped["own_share"],
        "note": db.without_duplicate_label(note),
    })
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    return {"transaction": dict(row), "expense_id": reply.get("id"), "group": group["name"]}


# --- the sync ---------------------------------------------------------------

def sync(conn, fetcher: Optional[Callable[[str], Any]] = None,
         dry_run: bool = False) -> Dict[str, Any]:
    """Fetch everything, import what's new, update what changed, flag the rest."""
    result: Dict[str, Any] = {
        "status": "ok", "created": 0, "updated": 0, "unchanged": 0,
        "flagged": 0, "diverged": 0, "removed": 0, "skipped": 0, "dismissed": 0,
        "would_create": [], "errors": [],
    }
    base = config.splitwise_api_url()
    if fetcher is None:
        if not base:
            return dict(result, status="disabled")
        fetcher = lambda path: fetch(base, path)      # noqa: E731

    try:
        users = fetcher("/users/")
        me = resolve_user(users, config.splitwise_user())
        if me is None:
            return dict(result, status="error",
                        errors=[f"no user matching {config.splitwise_user()!r} in the app"])
        groups = eligible_group_ids(fetcher("/groups/"), me, config.splitwise_currency())
        expenses = fetcher("/expenses/") or []
        settlements = fetcher("/settlements/") or []
    except Exception as exc:                           # noqa: BLE001 — see below
        # Never raise: this runs on a timer inside the web process, and an app
        # server that is down or slow must cost nothing but a logged line.
        message = f"{type(exc).__name__}: {exc}"
        if not dry_run:
            db.set_state(conn, LAST_ERROR_KEY, message)
        return dict(result, status="error", errors=[message])

    result["me"] = me
    result["groups"] = sorted(groups)
    floor = ensure_floor(conn, dry_run=dry_run)
    result["floor"] = floor
    since = config.splitwise_since()

    seen = set()
    for payload, mapper in ([(e, map_expense) for e in expenses]
                            + [(s, map_settlement) for s in settlements]):
        if payload.get("group_id") not in groups:
            continue
        mapped = mapper(payload, me)
        if mapped is None:
            continue
        seen.add(mapped["key"])
        stored = conn.execute(
            "SELECT * FROM transactions WHERE dedupe_hash = ?", (mapped["key"],)
        ).fetchone()
        if stored is None:
            # Deleted by hand after an earlier import. The expense is still in the
            # app, so without this check it would be recreated on every sync and
            # the delete button would do nothing that lasted.
            if db.is_dismissed(conn, mapped["key"]):
                result["dismissed"] += 1
                continue
            if not is_eligible(mapped.get("created_at"), mapped.get("txn_date"), floor, since):
                result["skipped"] += 1
                continue
            if dry_run:
                duplicate = duplicate_of(conn, mapped)
                result["would_create"].append(dict(mapped, duplicate_of=duplicate))
                result["created"] += 1
                result["flagged"] += 1 if duplicate else 0
                continue
            _create(conn, mapped, payload, result)
        elif not dry_run:
            stored = dict(stored)
            if db.has_removed_label(stored.get("note")):
                # Back in the app, so "removed" is no longer true — and a second
                # removal must be able to flag the row again.
                db.update_transaction(conn, stored["id"],
                                      {"note": db.without_removed_label(stored["note"])})
                stored = dict(conn.execute(
                    "SELECT * FROM transactions WHERE id = ?", (stored["id"],)).fetchone())
            _update(conn, stored, mapped, payload, me, result)

    # Only when the expense list really came back with something in it: an empty
    # or half-answered response would otherwise flag every row at once.
    if expenses and not dry_run:
        _flag_removed(conn, seen, me, result)

    if not dry_run:
        # The app's own figure, now that its expenses are in. Best effort: an
        # import that worked shouldn't be reported as failed because the balance
        # call didn't.
        try:
            result["position"] = anchor_from_app(conn, fetcher)["splitwise"]
        except Exception as exc:                      # noqa: BLE001
            result["errors"].append(f"position: {exc}")

        db.set_state(conn, LAST_SYNC_KEY, datetime.now().isoformat(timespec="seconds"))
        db.set_state(conn, LAST_ERROR_KEY, "")
        db.set_state(conn, LAST_RESULT_KEY, json.dumps(
            {k: result[k] for k in ("created", "updated", "flagged", "diverged", "removed")}))
    return result


def status(conn) -> Dict[str, Any]:
    """What the Splitwise tab shows about the import: when, and whether it worked."""
    last_result = db.get_state(conn, LAST_RESULT_KEY)
    try:
        counts = json.loads(last_result) if last_result else None
    except ValueError:
        counts = None
    at = config.splitwise_sync_at()
    return {
        "mode": config.splitwise_sync_mode(),
        "at": at,
        "review_all": config.splitwise_review_all(),
        "configured": bool(config.splitwise_api_url() and config.splitwise_user()),
        "floor": db.get_state(conn, FLOOR_KEY),
        "since": config.splitwise_since(),
        "last_synced_at": db.get_state(conn, LAST_SYNC_KEY),
        "last_error": db.get_state(conn, LAST_ERROR_KEY) or None,
        "live_at": db.get_state(conn, LIVE_AT_KEY) or None,
        "counts": counts,
    }


def _main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Import splits from the group Splitwise app.")
    parser.add_argument("--dry-run", action="store_true",
                        help="print what would be imported and write nothing")
    args = parser.parse_args()

    conn = db.get_conn()
    db.init_db(conn)
    try:
        result = sync(conn, dry_run=args.dry_run)
    finally:
        conn.close()

    if result["status"] != "ok":
        print(f"status: {result['status']}")
        for error in result["errors"]:
            print(f"  {error}")
        raise SystemExit(1)

    print(f"you are user {result['me']}; groups {result['groups']}")
    print(f"floor: {result['floor']}"
          + (f"   since: {config.splitwise_since()}" if config.splitwise_since() else ""))
    for row in result["would_create"]:
        flag = f"  DUPLICATE of #{row['duplicate_of']}" if row.get("duplicate_of") else ""
        share = "-" if row["own_share"] is None else f"{row['own_share']:.2f}"
        print(f"  + {row['txn_date']}  {row['counterparty'] or '?':<20} "
              f"paid {row['amount']:>8.2f}  share {share:>8}{flag}")
        if row.get("note"):
            print(f"      note: {row['note']}")
    verb = "would create" if args.dry_run else "created"
    print(f"{verb} {result['created']}, updated {result['updated']}, "
          f"unchanged {result['unchanged']}, flagged {result['flagged']}, "
          f"diverged {result['diverged']}, removed {result['removed']}, "
          f"dismissed by you {result['dismissed']}, skipped by the floor {result['skipped']}")


if __name__ == "__main__":
    _main()
