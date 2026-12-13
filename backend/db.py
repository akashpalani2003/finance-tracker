import json
import re
import sqlite3
import uuid
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from backend.config import (
    DATA_DIR,
    DB_PATH,
    DEFAULT_CATEGORIES,
    investment_categories,
    mf_nav_sync_mode,
    unit_categories,
    at_source_categories,
    pinned_merchants,
    receivable_categories,
    receivable_since,
    settlement_categories,
    yulife_categories,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    txn_date TEXT,                 -- ISO yyyy-mm-dd; NULL only for needs-review rows
    amount REAL,
    direction TEXT CHECK (direction IN ('credit', 'debit') OR direction IS NULL),
    counterparty TEXT,
    account_last4 TEXT,
    balance_after REAL,
    ref TEXT,
    raw_text TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'manual',
    dedupe_hash TEXT NOT NULL UNIQUE,
    category TEXT,
    note TEXT,
    -- How much of `amount` was actually the user's. NULL = all of it (not split).
    -- May exceed `amount` when someone else paid the user's share outright.
    own_share REAL,
    -- The specific fund or stock within an investment category.
    instrument TEXT,
    -- How many shares or fund units this row bought (or, on a credit, sold), and
    -- the price of one. NULL = not recorded. `amount` stays the cash that moved,
    -- which brokerage and duties make differ slightly from quantity * price.
    quantity REAL,
    price REAL,
    -- Which pot the money lives in: 'bank' or 'yulife'. Derived from the
    -- category when the row is written, then stored — see _account_for_category.
    account TEXT NOT NULL DEFAULT 'bank',
    needs_review INTEGER NOT NULL DEFAULT 0,
    -- Set when this row was matched to an authoritative statement row, which then
    -- represents the transaction. NULL = active; every read path filters on it.
    superseded_by INTEGER REFERENCES transactions (id),
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- Date ranges covered by an imported statement. Anything inside a covered range
-- has been confirmed against the bank's own records.
CREATE TABLE IF NOT EXISTS statement_periods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    source_ref TEXT,
    imported_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime')),
    UNIQUE (start_date, end_date, source_ref)
);

CREATE TABLE IF NOT EXISTS merchant_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL UNIQUE,  -- substring matched case-insensitively against counterparty
    category TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- Fixed monthly items (rent, salary, subscriptions) that would otherwise be
-- retyped every month. Adding one is a single tap.
CREATE TABLE IF NOT EXISTS recurring (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    amount REAL NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('credit', 'debit')),
    counterparty TEXT,
    category TEXT,
    note TEXT,
    day_of_month INTEGER,          -- NULL = no particular day
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- The tracker can't know the real bank balance, so it's anchored to a figure the
-- user supplies and adjusted by later activity. after_txn_id records the highest
-- transaction id at the moment of anchoring, so a same-day entry made afterwards
-- still counts while a back-dated one (already reflected in the bank's figure)
-- does not.
CREATE TABLE IF NOT EXISTS balance_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    balance REAL NOT NULL,
    as_of_date TEXT NOT NULL,
    after_txn_id INTEGER NOT NULL DEFAULT 0,
    -- Which pot this anchors. YuLife has its own balance and its own history.
    account TEXT NOT NULL DEFAULT 'bank',
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- Net Splitwise position. Positive = owed TO the user, negative = owed BY them.
-- Anchored to a figure copied from the Splitwise app and then adjusted by the
-- splits on later transactions, exactly like balance_checkpoints — as_of_date
-- and after_txn_id keep a back-dated split (already in the copied figure) from
-- being counted twice.
CREATE TABLE IF NOT EXISTS splitwise_checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    amount REAL NOT NULL,
    as_of_date TEXT NOT NULL DEFAULT '1970-01-01',
    after_txn_id INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS investment_valuations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    -- The investment type, which is just the category the user already picks.
    category TEXT NOT NULL,
    -- The specific fund or stock this values, or NULL to value the whole
    -- category at once. Both levels coexist; see current_investment_value for
    -- which one wins.
    instrument TEXT,
    -- What the whole category was worth on as_of_date, read off the fund house's
    -- or employer's own statement. Unlike every other figure here this is NOT
    -- derived from transactions — market movement is unknowable from them.
    value REAL NOT NULL,
    as_of_date TEXT NOT NULL,
    after_txn_id INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT
);

-- Imported rows the user deleted, by the dedupe_hash they were imported under.
-- An import refetches its whole source every run and recreates any expense that
-- has no row, so without this a deleted import comes back on the next sync and
-- the delete button does nothing durable. A new table, so CREATE TABLE IF NOT
-- EXISTS covers existing databases with no MIGRATIONS entry.
CREATE TABLE IF NOT EXISTS import_dismissals (
    dedupe_hash TEXT PRIMARY KEY,
    dismissed_at TEXT NOT NULL DEFAULT (datetime('now', 'localtime'))
);

-- Which exchange symbol each stock (by the `instrument` text on its rows) is, so
-- its price can be looked up. A new table, so CREATE TABLE IF NOT EXISTS covers
-- existing databases.
CREATE TABLE IF NOT EXISTS stock_symbols (
    instrument TEXT PRIMARY KEY,
    symbol TEXT NOT NULL
);

-- Which public scheme each mutual fund (by the `instrument` text on its rows) is,
-- so its price can be looked up. units_override is the exact count read off the
-- fund app, true on units_as_of; without it units are estimated from purchases.
-- A new table, so CREATE TABLE IF NOT EXISTS covers existing databases.
CREATE TABLE IF NOT EXISTS fund_schemes (
    instrument TEXT PRIMARY KEY,
    scheme_code INTEGER,
    units_override REAL,
    units_as_of TEXT
);
"""

# Applied after migrations: on a pre-existing database the indexed columns don't
# exist until ADD COLUMN has run.
INDEXES = """
CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions (txn_date);
CREATE INDEX IF NOT EXISTS idx_superseded ON transactions (superseded_by);
"""


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after the first release, applied to existing databases on
# startup as (table, column, DDL). SQLite allows ADD COLUMN with a REFERENCES
# clause only when the default is NULL, and with NOT NULL only when the default
# is a constant — both hold below.
MIGRATIONS = [
    ("transactions", "superseded_by",
     "ALTER TABLE transactions ADD COLUMN superseded_by INTEGER REFERENCES transactions (id)"),
    ("transactions", "own_share",
     "ALTER TABLE transactions ADD COLUMN own_share REAL"),
    ("transactions", "instrument",
     "ALTER TABLE transactions ADD COLUMN instrument TEXT"),
    ("transactions", "account",
     "ALTER TABLE transactions ADD COLUMN account TEXT NOT NULL DEFAULT 'bank'"),
    ("transactions", "quantity",
     "ALTER TABLE transactions ADD COLUMN quantity REAL"),
    ("transactions", "price",
     "ALTER TABLE transactions ADD COLUMN price REAL"),
    ("balance_checkpoints", "account",
     "ALTER TABLE balance_checkpoints ADD COLUMN account TEXT NOT NULL DEFAULT 'bank'"),
    # Existing rows anchor from the epoch with after_txn_id 0, so every prior
    # transaction is summed into the position — harmless, because rows written
    # before splits existed have own_share NULL and contribute zero.
    ("splitwise_checkpoints", "as_of_date",
     "ALTER TABLE splitwise_checkpoints ADD COLUMN as_of_date TEXT NOT NULL DEFAULT '1970-01-01'"),
    ("splitwise_checkpoints", "after_txn_id",
     "ALTER TABLE splitwise_checkpoints ADD COLUMN after_txn_id INTEGER NOT NULL DEFAULT 0"),
    # NULL means "values the whole category", which is what every valuation
    # written before holdings-level valuation existed meant.
    ("investment_valuations", "instrument",
     "ALTER TABLE investment_valuations ADD COLUMN instrument TEXT"),
]


def init_db(conn: Optional[sqlite3.Connection] = None) -> None:
    own = conn is None
    conn = conn or get_conn()
    conn.executescript(SCHEMA)
    columns = {}
    for table, column, ddl in MIGRATIONS:
        if table not in columns:
            columns[table] = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns[table]:
            conn.execute(ddl)
            columns[table].add(column)
    conn.executescript(INDEXES)
    conn.commit()
    if own:
        conn.close()


def insert_transaction(conn: sqlite3.Connection, txn: Dict[str, Any]) -> bool:
    """Insert a transaction; returns False if it's a duplicate."""
    # Exact-duplicate guard (same raw message seen twice).
    row = conn.execute(
        "SELECT 1 FROM transactions WHERE dedupe_hash = ?", (txn["dedupe_hash"],)
    ).fetchone()
    if row:
        return False
    # Cross-source guard: the same transaction arriving via both SMS and email
    # has different raw text but the same bank reference number.
    if txn.get("ref") and txn.get("amount") is not None:
        row = conn.execute(
            "SELECT 1 FROM transactions WHERE ref = ? AND amount = ? AND direction IS ?",
            (txn["ref"], txn["amount"], txn.get("direction")),
        ).fetchone()
        if row:
            return False
    conn.execute(
        """INSERT INTO transactions
           (txn_date, amount, direction, counterparty, account_last4, balance_after,
            ref, raw_text, source, dedupe_hash, category, note, own_share,
            instrument, account, needs_review, quantity, price)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            txn.get("txn_date"),
            txn.get("amount"),
            txn.get("direction"),
            txn.get("counterparty"),
            txn.get("account_last4"),
            txn.get("balance_after"),
            txn.get("ref"),
            txn["raw_text"],
            txn.get("source", "manual"),
            txn["dedupe_hash"],
            txn.get("category"),
            txn.get("note"),
            txn.get("own_share"),
            txn.get("instrument"),
            txn.get("account") or _account_for(txn.get("category"), txn.get("direction")),
            1 if txn.get("needs_review") else 0,
            txn.get("quantity"),
            txn.get("price"),
        ),
    )
    conn.commit()
    return True


def list_transactions(
    conn: sqlite3.Connection,
    month: Optional[str] = None,
    needs_review: Optional[bool] = None,
    limit: int = 500,
) -> List[Dict[str, Any]]:
    clauses, params = ["superseded_by IS NULL"], []
    if month:
        clauses.append("substr(txn_date, 1, 7) = ?")
        params.append(month)
    if needs_review is not None:
        clauses.append("needs_review = ?")
        params.append(1 if needs_review else 0)
    where = "WHERE " + " AND ".join(clauses)
    rows = conn.execute(
        f"""SELECT * FROM transactions {where}
            ORDER BY txn_date DESC, id DESC LIMIT ?""",
        params + [limit],
    ).fetchall()
    return [dict(r) for r in rows]


# Labels an import puts in front of a note to say why a row is held for review:
# "possible duplicate of #69 · Bread ₹45", "removed in the Splitwise app · …".
# Both importers write them and accepting a row reads them, so the format lives
# here, in one place, rather than in three regexes that could drift apart.
DUPLICATE_LABEL = "possible duplicate of #{}"
REMOVED_LABEL = "removed in the Splitwise app"
_STATUS_LABEL = re.compile(r"^(possible duplicate of #\d+|removed in the Splitwise app)(?: · |$)")


def with_status(labels: List[str], note: Optional[str]) -> Optional[str]:
    return " · ".join([*labels, note] if note else labels) or None


def split_status(note: Optional[str]) -> tuple:
    """(status labels, the rest) — so a note can be refreshed with its labels kept."""
    labels, rest = [], note or ""
    match = _STATUS_LABEL.match(rest)
    while match:
        labels.append(match.group(1))
        rest = rest[match.end():]
        match = _STATUS_LABEL.match(rest)
    return labels, rest


def without_duplicate_label(note: Optional[str]) -> Optional[str]:
    """The note once "possible duplicate" has been answered.

    Accepting a flagged row is the answer — he looked and kept it — so the label
    has done its job and only the note underneath remains. "Removed in the
    Splitwise app" stays: that's still true of the row after he keeps it.
    """
    labels, rest = split_status(note)
    return with_status([l for l in labels if not l.startswith("possible duplicate")], rest)


def has_removed_label(note: Optional[str]) -> bool:
    return REMOVED_LABEL in split_status(note)[0]


def without_removed_label(note: Optional[str]) -> Optional[str]:
    """The note once the expense is back in the app, so "removed" is no longer true."""
    labels, rest = split_status(note)
    return with_status([l for l in labels if l != REMOVED_LABEL], rest)


# `account` is deliberately absent: which pot a row belongs to follows from its
# category, and is re-derived below rather than set directly.
UPDATABLE_FIELDS = {
    "txn_date", "amount", "direction", "counterparty",
    "category", "note", "own_share", "instrument", "needs_review",
    "quantity", "price",
}


def update_transaction(conn: sqlite3.Connection, txn_id: int, fields: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    fields = {k: v for k, v in fields.items() if k in UPDATABLE_FIELDS}
    if "needs_review" in fields and not fields["needs_review"]:
        # ✓, or saving a correction from the review strip. The note to clean is
        # the one being saved if there is one, else the one already stored.
        held = conn.execute(
            "SELECT needs_review, note FROM transactions WHERE id = ?", (txn_id,)
        ).fetchone()
        if held is not None and held["needs_review"]:
            fields["note"] = without_duplicate_label(fields.get("note", held["note"]))
    # Re-tagging a row can move it between pots — tag something YuLife and the
    # money must leave the bank balance — so the stored account follows. Direction
    # matters too, since it decides whether a PF row is a contribution or a
    # withdrawal, so whichever wasn't supplied is read back off the row.
    if "category" in fields or "direction" in fields:
        stored = conn.execute(
            "SELECT category, direction FROM transactions WHERE id = ?", (txn_id,)
        ).fetchone()
        category = fields.get("category", stored["category"] if stored else None)
        fields["account"] = _account_for(
            category,
            fields.get("direction", stored["direction"] if stored else None),
        )
        # The share follows the category the same way. Re-tagging *away* from a
        # settlement clears it, so a row fixed from Splitwise to Groceries counts
        # as real spending again instead of silently staying at ₹0.
        if "category" in fields and "own_share" not in fields:
            was_settlement = stored is not None and _settles(stored["category"])
            if _settles(category):
                fields["own_share"] = 0.0
            elif was_settlement:
                fields["own_share"] = None
    if fields:
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(
            f"UPDATE transactions SET {sets} WHERE id = ?",
            list(fields.values()) + [txn_id],
        )
        conn.commit()
    row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    return dict(row) if row else None


def confirm_transactions(conn: sqlite3.Connection, ids: List[int]) -> int:
    """Accept held rows — the review strip's "Accept all". Returns rows accepted.

    Only rows still held are touched, so an id already accepted or deleted is a
    no-op rather than an error: the list came from a page that may be a few
    seconds stale. One commit, so the batch lands whole or not at all.
    """
    if not ids:
        return 0
    placeholders = ", ".join("?" * len(ids))
    held = conn.execute(
        f"""SELECT id, note FROM transactions
             WHERE id IN ({placeholders}) AND needs_review = 1 AND superseded_by IS NULL""",
        list(ids),
    ).fetchall()
    for row in held:
        conn.execute(
            "UPDATE transactions SET needs_review = 0, note = ? WHERE id = ?",
            (without_duplicate_label(row["note"]), row["id"]),
        )
    conn.commit()
    return len(held)


def upsert_rule(conn: sqlite3.Connection, pattern: str, category: str) -> None:
    pattern = pattern.strip()
    if not pattern:
        return
    conn.execute(
        """INSERT INTO merchant_rules (pattern, category) VALUES (?, ?)
           ON CONFLICT(pattern) DO UPDATE SET category = excluded.category""",
        (pattern, category),
    )
    conn.commit()


def apply_rules(conn: sqlite3.Connection) -> int:
    """Auto-categorize uncategorized transactions using merchant rules. Returns rows changed."""
    # Longest pattern first. Each rule below only fills rows still uncategorized,
    # so with two patterns matching one merchant the first to run wins — and in
    # insertion order that's the *older*, vaguer one. "SWIGGY INSTAMART" would
    # keep inheriting whatever "SWIGGY" was last tagged, and re-tagging it (which
    # is how every category is taught here) would appear to do nothing.
    rules = conn.execute(
        "SELECT pattern, category FROM merchant_rules ORDER BY length(pattern) DESC, id"
    ).fetchall()
    changed = 0
    for rule in rules:
        # `account` follows the category here as it does in update_transaction:
        # a rule that tags something YuLife must also move it out of the bank pot,
        # or the balance would keep counting money that was never in the account.
        # The CASE is because one rule can produce two different pots — a PF
        # contribution is at-source, a PF withdrawal lands in the bank.
        cur = conn.execute(
            """UPDATE transactions
               SET category = ?,
                   account = CASE WHEN direction = 'debit' THEN ? ELSE ? END
               WHERE category IS NULL AND counterparty IS NOT NULL
                 AND superseded_by IS NULL
                 AND instr(upper(counterparty), upper(?)) > 0""",
            (rule["category"],
             _account_for(rule["category"], "debit"),
             _account_for(rule["category"], "credit"),
             rule["pattern"]),
        )
        changed += cur.rowcount
    conn.commit()
    return changed


def get_state(conn: sqlite3.Connection, key: str) -> Optional[str]:
    row = conn.execute("SELECT value FROM sync_state WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_state(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        """INSERT INTO sync_state (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )
    conn.commit()


def record_statement_period(
    conn: sqlite3.Connection, start_date: str, end_date: str, source_ref: Optional[str] = None
) -> None:
    """Remember that a statement covered [start_date, end_date]."""
    conn.execute(
        """INSERT INTO statement_periods (start_date, end_date, source_ref) VALUES (?, ?, ?)
           ON CONFLICT (start_date, end_date, source_ref) DO NOTHING""",
        (start_date, end_date, source_ref),
    )
    conn.commit()


def _merge_periods(periods: List[Dict[str, str]]) -> List[Dict[str, str]]:
    """Collapse overlapping and back-to-back ranges into contiguous blocks."""
    ordered = sorted(periods, key=lambda p: (p["start_date"], p["end_date"]))
    merged: List[Dict[str, str]] = []
    for period in ordered:
        if merged:
            prev_end = date.fromisoformat(merged[-1]["end_date"])
            if date.fromisoformat(period["start_date"]) <= prev_end + timedelta(days=1):
                merged[-1]["end_date"] = max(merged[-1]["end_date"], period["end_date"])
                continue
        merged.append({"start_date": period["start_date"], "end_date": period["end_date"]})
    return merged


def coverage(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Which dates have been confirmed against a bank statement."""
    rows = [
        dict(r)
        for r in conn.execute(
            "SELECT start_date, end_date FROM statement_periods ORDER BY start_date"
        ).fetchall()
    ]
    blocks = _merge_periods(rows)
    gaps = [
        {"start_date": (date.fromisoformat(a["end_date"]) + timedelta(days=1)).isoformat(),
         "end_date": (date.fromisoformat(b["start_date"]) - timedelta(days=1)).isoformat()}
        for a, b in zip(blocks, blocks[1:])
    ]
    unconfirmed = conn.execute(
        """SELECT COUNT(*) AS n FROM (
               SELECT t.id FROM transactions t
               JOIN statement_periods p
                 ON t.txn_date BETWEEN p.start_date AND p.end_date
               WHERE t.superseded_by IS NULL AND t.source IN ('sms', 'email')
               GROUP BY t.id)"""
    ).fetchone()["n"]
    return {
        "verified_through": blocks[-1]["end_date"] if blocks else None,
        "periods": blocks,
        "gaps": gaps,
        "unconfirmed_count": unconfirmed,
    }


def list_unconfirmed(conn: sqlite3.Connection, limit: int = 200) -> List[Dict[str, Any]]:
    """Alert-sourced rows inside a statement-covered range that no statement row
    matched — most likely a misparse or a duplicate, so worth a human look."""
    rows = conn.execute(
        """SELECT t.* FROM transactions t
           JOIN statement_periods p ON t.txn_date BETWEEN p.start_date AND p.end_date
           WHERE t.superseded_by IS NULL AND t.source IN ('sms', 'email')
           GROUP BY t.id
           ORDER BY t.txn_date DESC, t.id DESC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def list_categories(conn: sqlite3.Connection) -> List[str]:
    used = [
        r["category"]
        for r in conn.execute(
            "SELECT DISTINCT category FROM transactions "
            "WHERE category IS NOT NULL AND superseded_by IS NULL"
        ).fetchall()
    ]
    merged = list(DEFAULT_CATEGORIES)
    for c in used:
        if c not in merged:
            merged.append(c)
    return merged


# The user's own share of a transaction — what actually counts as their income
# or their spending. A NULL own_share means the whole amount was theirs.
#
# Defined once and reused by every spending query for the same reason
# _investment_predicate exists below: eight aggregates have to agree, and a
# category pie that doesn't sum to the Expenses card is worse than no pie.
EFFECTIVE_AMOUNT = "COALESCE(own_share, amount)"

# How far this transaction moves the Splitwise position.
# Positive = more owed TO the user, negative = they owe more.
#
#   dinner they fronted:  paid 3000, share 1000  ->  +2000  owed to them
#   friend covered them:  paid    0, share  500  ->   -500  they owe
#   friend repays them:   got  2000, share    0  ->  -2000  settles up
#   they repay a friend:  paid 2000, share    0  ->  +2000  settles up
#
# One expression, right sign in all four cases. Rows that aren't split have
# own_share NULL and contribute exactly zero.
SPLIT_DELTA = (
    f"CASE WHEN direction = 'credit' THEN {EFFECTIVE_AMOUNT} - amount "
    f"ELSE amount - {EFFECTIVE_AMOUNT} END"
)

# What a transaction does to the balance of its own pot: the full amount, split
# or not. A split changes who owes whom, not what left the account.
POT_MOVEMENT = "CASE WHEN direction = 'credit' THEN amount ELSE -amount END"

# How far a transaction moves an investment corpus: a contribution adds to it, a
# redemption takes away. Shared by the holdings breakdown and by the valuation
# roll-forward below, which have to agree on what "placed" means or the gain
# figure drifts from the cost it is measured against.
INVESTMENT_PLACED = (
    f"CASE WHEN direction = 'debit' THEN {EFFECTIVE_AMOUNT} "
    f"ELSE -{EFFECTIVE_AMOUNT} END"
)

BANK = "bank"
YULIFE = "yulife"
# Money that never passed through any account we track: an employer's PF
# contribution, deducted at source. It grows the investment corpus but was never
# part of the in-hand pay the monthly cards are built from.
EXTERNAL = "external"


def _account_for(category: Optional[str], direction: Optional[str]) -> str:
    """Which pot a transaction's money moves.

    Resolved when the row is written and then stored, unlike investment status
    which is judged fresh on every query. Config may freely reclassify what
    counts as spending; it must never silently move money between accounts.

    Direction matters for at-source categories: a PF *contribution* never touches
    the bank, but a PF *withdrawal* very much does.
    """
    if category and category in yulife_categories():
        return YULIFE
    if direction == "debit" and category and category in at_source_categories():
        return EXTERNAL
    return BANK


def _settles(category: Optional[str]) -> bool:
    """Whether this category means "settling up" rather than buying anything.

    A settlement is exactly `own_share = 0` — the money moves through the bank
    but none of it was yours to spend or earn, so it cancels a debt instead.
    That's already what the split model does with a zero share; this just saves
    typing the zero.
    """
    return bool(category) and category in settlement_categories()


def _investment_predicate() -> tuple:
    """SQL fragment + params matching transactions that move money into an
    investment. Defined once because five different 'spending' queries must
    exclude it identically — if they drift, the dashboard contradicts itself."""
    cats = investment_categories()
    if not cats:
        return "0", []          # nothing counts as an investment
    placeholders = ", ".join("?" * len(cats))
    return f"COALESCE(category, '') IN ({placeholders})", list(cats)


def _receivable_predicate() -> tuple:
    """SQL fragment + params matching money lent or owed back to you.

    Shaped like _investment_predicate and OR'd into the same exclusion, so every
    spending figure leaves these out by the one rule. Rows before
    `receivable_since` don't match: they stay ordinary spending.
    """
    cats = receivable_categories()
    if not cats:
        return "0", []
    placeholders = ", ".join("?" * len(cats))
    since = receivable_since()
    if since:
        return (f"(COALESCE(category, '') IN ({placeholders}) AND txn_date >= ?)",
                list(cats) + [since])
    return f"COALESCE(category, '') IN ({placeholders})", list(cats)


# A receivable row's effect on what you're owed: a debit lends, a credit repays.
# The full amount, not the share: it's what left (or came back to) the account.
RECEIVABLE_DELTA = "CASE WHEN direction = 'debit' THEN amount ELSE -amount END"


def current_receivable(conn: sqlite3.Connection, as_of: Optional[str] = None) -> float:
    """How much you should get back: lent and paid-on-behalf, less repayments.

    `as_of` (yyyy-mm-dd, inclusive) is for the net-worth series, so a sampled
    point and the card agree on the same day.
    """
    is_receivable, params = _receivable_predicate()
    clause = ""
    if as_of:
        clause = " AND txn_date <= ?"
        params = params + [as_of]
    row = conn.execute(
        f"""SELECT COALESCE(SUM({RECEIVABLE_DELTA}), 0) AS total FROM transactions
             WHERE superseded_by IS NULL AND needs_review = 0
               AND {is_receivable}{clause}""",
        params,
    ).fetchone()
    return round(row["total"], 2)


def receivable_ledger(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Every lend, paid-on-behalf and repayment that counts, newest first —
    what the To get back card opens."""
    is_receivable, params = _receivable_predicate()
    rows = [dict(r) for r in conn.execute(
        f"""SELECT id, txn_date, direction, amount, counterparty, category, note
              FROM transactions
             WHERE superseded_by IS NULL AND needs_review = 0 AND {is_receivable}
             ORDER BY txn_date DESC, id DESC""",
        params,
    ).fetchall()]
    return {"rows": rows, "total": current_receivable(conn),
            "since": receivable_since(), "categories": receivable_categories()}


def checkpoint_at(conn: sqlite3.Connection, as_of: Optional[str] = None,
                  account: str = BANK) -> Optional[Dict[str, Any]]:
    """The balance anchor in force on a date — the newest one dated at or before
    it — or the newest of all when `as_of` is None.

    Re-anchoring writes history, not just a correction: every figure the user has
    ever entered says what the balance really was on that day. The chart series
    have to pick the one in force at each point they plot, or a date before the
    latest anchor reads that anchor's figure and the line sits flat then steps.
    Same shape as _valuation_in_effect, which already works this way.
    """
    clauses = ["account = ?"]
    params: List[Any] = [account]
    if as_of:
        clauses.append("as_of_date <= ?")
        params.append(as_of)
    row = conn.execute(
        f"""SELECT * FROM balance_checkpoints WHERE {' AND '.join(clauses)}
            ORDER BY as_of_date DESC, id DESC LIMIT 1""",
        params,
    ).fetchone()
    return dict(row) if row else None


def earliest_checkpoint(conn: sqlite3.Connection, account: str = BANK) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM balance_checkpoints WHERE account = ? "
        "ORDER BY as_of_date ASC, id ASC LIMIT 1",
        (account,),
    ).fetchone()
    return dict(row) if row else None


def latest_checkpoint(conn: sqlite3.Connection, account: str = BANK) -> Optional[Dict[str, Any]]:
    """The newest anchor. What `current_balance` wants — today's figure follows
    from the most recent thing the user told us, not from any earlier one."""
    return checkpoint_at(conn, None, account)


def set_balance(conn: sqlite3.Connection, balance: float, as_of_date: Optional[str] = None,
                account: str = BANK) -> Dict[str, Any]:
    """Anchor a pot's balance to a real figure from the bank (or from YuLife).

    Records the highest transaction id at this moment so that entries made later
    today still adjust the balance, while back-dated entries — which the bank has
    already accounted for in this very figure — do not.
    """
    as_of = as_of_date or date.today().isoformat()
    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM transactions").fetchone()[0]
    conn.execute(
        "INSERT INTO balance_checkpoints (balance, as_of_date, after_txn_id, account) "
        "VALUES (?, ?, ?, ?)",
        (balance, as_of, max_id, account),
    )
    conn.commit()
    return latest_checkpoint(conn, account)


def _movement_since_checkpoint(conn: sqlite3.Connection, checkpoint: Dict[str, Any],
                               up_to: Optional[str] = None,
                               value_expr: str = POT_MOVEMENT,
                               account: Optional[str] = None,
                               category: Optional[str] = None,
                               instrument: Optional[str] = None) -> float:
    """Net movement after an anchor, optionally only up to a given date.

    Shared by five callers — the bank balance, the YuLife balance, the Splitwise
    position, an investment category's value and a single holding's — which differ
    only in what they sum and which rows they read. The back-dating rule is identical for all of
    them: an entry the anchored figure already reflected must never be counted a
    second time.
    """
    clauses = ["superseded_by IS NULL", "needs_review = 0", "txn_date IS NOT NULL",
               "(txn_date > ? OR (txn_date = ? AND id > ?))"]
    params = [checkpoint["as_of_date"], checkpoint["as_of_date"], checkpoint["after_txn_id"]]
    if account:
        clauses.append("account = ?")
        params.append(account)
    if category:
        clauses.append("category = ?")
        params.append(category)
    if instrument:
        clauses.append("instrument = ?")
        params.append(instrument)
    if up_to:
        clauses.append("txn_date <= ?")
        params.append(up_to)
    row = conn.execute(
        f"""SELECT COALESCE(SUM({value_expr}), 0) AS movement
            FROM transactions WHERE {' AND '.join(clauses)}""",
        params,
    ).fetchone()
    return row["movement"]


def _movement_before_checkpoint(conn: sqlite3.Connection, checkpoint: Dict[str, Any],
                                after: str, value_expr: str = POT_MOVEMENT,
                                account: Optional[str] = None) -> float:
    """Net movement already *inside* an anchor but later than a given date.

    The mirror of _movement_since_checkpoint, for plotting a date earlier than
    any anchor: subtract what happened between then and the anchor to unwind back
    to it. The cut is the same one, read the other way — a row counts as inside
    the anchor when it falls before as_of_date, or on it with id <= after_txn_id.
    """
    clauses = ["superseded_by IS NULL", "needs_review = 0", "txn_date IS NOT NULL",
               "(txn_date < ? OR (txn_date = ? AND id <= ?))", "txn_date > ?"]
    params: List[Any] = [checkpoint["as_of_date"], checkpoint["as_of_date"],
                         checkpoint["after_txn_id"], after]
    if account:
        clauses.append("account = ?")
        params.append(account)
    row = conn.execute(
        f"""SELECT COALESCE(SUM({value_expr}), 0) AS movement
            FROM transactions WHERE {' AND '.join(clauses)}""",
        params,
    ).fetchone()
    return row["movement"]


def balance_at(conn: sqlite3.Connection, on: str,
               account: str = BANK) -> Optional[float]:
    """The balance on a date, using the anchor that was in force then.

    Rolls forward from that anchor, or unwinds backwards from the earliest one
    for a date that predates every anchor. None when nothing has ever been
    anchored — a balance is genuinely unknowable until the user supplies one.
    """
    checkpoint = checkpoint_at(conn, on, account)
    if checkpoint:
        return checkpoint["balance"] + _movement_since_checkpoint(
            conn, checkpoint, up_to=on, account=account)
    first = earliest_checkpoint(conn, account)
    if not first:
        return None
    return first["balance"] - _movement_before_checkpoint(
        conn, first, after=on, account=account)


def splitwise_position_at(conn: sqlite3.Connection, on: str) -> float:
    """The Splitwise position on a date. No account filter, deliberately: a
    YuLife-funded split still leaves a friend owing real rupees."""
    checkpoint = splitwise_at(conn, on)
    if checkpoint:
        return checkpoint["amount"] + _movement_since_checkpoint(
            conn, checkpoint, up_to=on, value_expr=SPLIT_DELTA)
    first = earliest_splitwise(conn)
    if not first:
        # Never anchored: splits accumulate from the epoch, as current_splitwise does.
        return _UNANCHORED_SPLITWISE["amount"] + _movement_since_checkpoint(
            conn, _UNANCHORED_SPLITWISE, up_to=on, value_expr=SPLIT_DELTA)
    return first["amount"] - _movement_before_checkpoint(
        conn, first, after=on, value_expr=SPLIT_DELTA)


def current_balance(conn: sqlite3.Connection, account: str = BANK) -> Optional[float]:
    """None until a balance has been anchored — better an invitation to set one
    than a confident, meaningless zero."""
    checkpoint = latest_checkpoint(conn, account)
    if not checkpoint:
        return None
    return checkpoint["balance"] + _movement_since_checkpoint(
        conn, checkpoint, account=account)


def splitwise_at(conn: sqlite3.Connection,
                 as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The Splitwise anchor in force on a date, or the newest when `as_of` is None.

    Ordered by as_of_date then id, matching checkpoint_at. This function's
    predecessor ordered by id alone, so an anchor entered late carrying an
    earlier date would win over a genuinely newer one.
    """
    clauses: List[str] = []
    params: List[Any] = []
    if as_of:
        clauses.append("as_of_date <= ?")
        params.append(as_of)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    row = conn.execute(
        f"""SELECT * FROM splitwise_checkpoints {where}
            ORDER BY as_of_date DESC, id DESC LIMIT 1""",
        params,
    ).fetchone()
    return dict(row) if row else None


def earliest_splitwise(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM splitwise_checkpoints ORDER BY as_of_date ASC, id ASC LIMIT 1"
    ).fetchone()
    return dict(row) if row else None


def latest_splitwise(conn: sqlite3.Connection) -> Optional[Dict[str, Any]]:
    return splitwise_at(conn, None)


def set_splitwise(conn: sqlite3.Connection, amount: float,
                  as_of_date: Optional[str] = None) -> Dict[str, Any]:
    """Anchor the net Splitwise position to the figure shown in the app.

    Positive = owed to the user. Splits on later transactions move it on from
    here, so this is a correction when the two drift apart rather than a running
    total kept entirely by hand.
    """
    as_of = as_of_date or date.today().isoformat()
    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM transactions").fetchone()[0]
    conn.execute(
        "INSERT INTO splitwise_checkpoints (amount, as_of_date, after_txn_id) VALUES (?, ?, ?)",
        (amount, as_of, max_id),
    )
    conn.commit()
    return latest_splitwise(conn)


# Never anchored: treat it as zero at the epoch, so splits still accumulate and
# the card is useful from the first split dinner rather than only after a visit
# to the Splitwise app.
_UNANCHORED_SPLITWISE = {"amount": 0.0, "as_of_date": "1970-01-01", "after_txn_id": 0}


def current_splitwise(conn: sqlite3.Connection) -> float:
    """The anchored figure plus every split recorded since.

    Deliberately spans both pots. Spending YuLife credit on a shared meal leaves
    a friend owing real rupees they'll repay by UPI — the debt is denominated in
    money whichever pot funded it, so filtering to the bank account here would
    lose it.
    """
    checkpoint = latest_splitwise(conn) or _UNANCHORED_SPLITWISE
    return checkpoint["amount"] + _movement_since_checkpoint(
        conn, checkpoint, value_expr=SPLIT_DELTA)


def splitwise_ledger(conn: sqlite3.Connection) -> Dict[str, Any]:
    """The rows that explain the current Splitwise position, newest first.

    The position card is a single number anchored to whatever the Splitwise app
    said at the time. When the two drift apart the only remedy used to be
    re-anchoring, which threw the discrepancy away. This lists every row that has
    moved the figure since that anchor, with a running total that lands exactly
    on it — so a disagreement can be traced to a row instead of papered over.

    Deliberately ignores the month selector: a debt from July is still owed in
    September, and month-scoping this would answer a question nobody asked.

    The window matches `current_splitwise` exactly, or the running total wouldn't
    tie out. Rows with own_share NULL are omitted because SPLIT_DELTA gives them
    exactly zero — leaving them out changes no total and keeps the list readable.

    `running` is each row's position *after* it, so it has to accumulate from the
    anchor forwards; the list is then reversed to match every other list in the
    app. The newest row therefore carries the current position and the oldest
    sits nearest the anchor it builds on.
    """
    anchor = latest_splitwise(conn)
    checkpoint = anchor or _UNANCHORED_SPLITWISE
    window = "(txn_date > ? OR (txn_date = ? AND id > ?))"
    params = [checkpoint["as_of_date"], checkpoint["as_of_date"], checkpoint["after_txn_id"]]
    # No account filter: a YuLife-funded split still leaves a friend owing real
    # rupees, exactly as current_splitwise documents.
    base = ["superseded_by IS NULL", "txn_date IS NOT NULL", "own_share IS NOT NULL", window]

    def fetch(review_flag: int):
        return [
            dict(r)
            for r in conn.execute(
                f"""SELECT *, {SPLIT_DELTA} AS delta FROM transactions
                    WHERE {' AND '.join(base)} AND needs_review = ?
                    ORDER BY txn_date, id""",
                params + [review_flag],
            ).fetchall()
        ]

    opening = checkpoint["amount"]
    running = opening
    rows = fetch(0)
    for row in rows:
        running += row["delta"]
        row["running"] = round(running, 2)
    rows.reverse()

    return {
        "anchor": dict(anchor) if anchor else None,
        "opening": opening,
        "position": round(running, 2),
        "rows": rows,
        # Split rows still awaiting confirmation. They render as ordinary splits
        # in the transaction list but contribute nothing to the position, which
        # makes them the likeliest cause of a figure that won't reconcile.
        "unconfirmed": list(reversed(fetch(1))),
    }


def stats(conn: sqlite3.Connection, month: str) -> Dict[str, Any]:
    """All dashboard aggregates in one payload.

    Investment transactions are money moved, not money spent, so they are
    excluded from every spending figure here and reported on their own.
    """
    def q(sql, params=()):
        return [dict(r) for r in conn.execute(sql, params).fetchall()]

    is_investment, investment_params = _investment_predicate()
    is_receivable, receivable_params = _receivable_predicate()
    # Money moved rather than spent — into an investment, or lent / paid on
    # someone's behalf — is left out of every spending figure by this one rule.
    # The name stays `not_investment` because that's what most of the queries
    # below were written against; `inv_params` carries both lists' params.
    not_investment = f"NOT ({is_investment} OR {is_receivable})"
    inv_params = investment_params + receivable_params
    live = "superseded_by IS NULL AND needs_review = 0"
    # The monthly cards are about money that actually passed through an account.
    # An employer's PF contribution grows the corpus but was never part of the
    # in-hand pay, so subtracting it from Income would understate what was kept.
    # `total_invested` and the holdings breakdown deliberately keep using `live`.
    handled = f"{live} AND account <> '{EXTERNAL}'"
    # Every figure below is the user's own share, not the full amount that moved:
    # a ₹3,000 dinner split three ways is ₹1,000 of spending, and the other
    # ₹2,000 is a receivable that lands in the Splitwise position instead.
    # Money placed into investments, net of redemptions.
    placed = INVESTMENT_PLACED

    summary_rows = q(
        f"""SELECT direction, COALESCE(SUM({EFFECTIVE_AMOUNT}), 0) AS total
            FROM transactions
            WHERE substr(txn_date, 1, 7) = ? AND {handled} AND {not_investment}
            GROUP BY direction""",
        [month] + inv_params,
    )
    income = next((r["total"] for r in summary_rows if r["direction"] == "credit"), 0)
    expense = next((r["total"] for r in summary_rows if r["direction"] == "debit"), 0)

    investment = conn.execute(
        f"""SELECT COALESCE(SUM({placed}), 0) AS total
            FROM transactions
            WHERE substr(txn_date, 1, 7) = ? AND {handled} AND {is_investment}""",
        [month] + investment_params,
    ).fetchone()["total"]

    # Lent out (or paid on someone's behalf) this month, net of repayments.
    lent = conn.execute(
        f"""SELECT COALESCE(SUM({RECEIVABLE_DELTA}), 0) AS total
            FROM transactions
            WHERE substr(txn_date, 1, 7) = ? AND {handled} AND {is_receivable}""",
        [month] + receivable_params,
    ).fetchone()["total"]
    monthly_lent = {
        r["month"]: r["total"]
        for r in conn.execute(
            f"""SELECT substr(txn_date, 1, 7) AS month,
                       COALESCE(SUM({RECEIVABLE_DELTA}), 0) AS total
                FROM transactions
                WHERE txn_date IS NOT NULL AND {handled} AND {is_receivable}
                GROUP BY substr(txn_date, 1, 7)""",
            receivable_params,
        ).fetchall()
    }

    # Redemptions (investment credits) net off, so this is money currently placed.
    total_invested = conn.execute(
        f"""SELECT COALESCE(SUM({placed}), 0) AS total
            FROM transactions WHERE {live} AND {is_investment}""",
        investment_params,
    ).fetchone()["total"]

    categories = q(
        f"""SELECT COALESCE(category, 'Uncategorized') AS category, SUM({EFFECTIVE_AMOUNT}) AS total
            FROM transactions
            WHERE substr(txn_date, 1, 7) = ? AND direction = 'debit' AND {handled}
              AND {not_investment}
            GROUP BY COALESCE(category, 'Uncategorized')
            HAVING total <> 0
            ORDER BY total DESC""",
        [month] + inv_params,
    )
    daily = q(
        f"""SELECT txn_date AS date,
                   SUM(CASE WHEN direction = 'debit' THEN {EFFECTIVE_AMOUNT} ELSE 0 END) AS spent
            FROM transactions
            WHERE substr(txn_date, 1, 7) = ? AND {handled} AND {not_investment}
            GROUP BY txn_date ORDER BY txn_date""",
        [month] + inv_params,
    )
    monthly = q(
        f"""SELECT substr(txn_date, 1, 7) AS month,
                   SUM(CASE WHEN direction = 'credit' THEN {EFFECTIVE_AMOUNT} ELSE 0 END) AS income,
                   SUM(CASE WHEN direction = 'debit' THEN {EFFECTIVE_AMOUNT} ELSE 0 END) AS expense
            FROM transactions
            WHERE txn_date IS NOT NULL AND {handled} AND {not_investment}
            GROUP BY substr(txn_date, 1, 7)
            ORDER BY month DESC LIMIT 12""",
        inv_params,
    )
    monthly_investment = {
        r["month"]: r["total"]
        for r in q(
            f"""SELECT substr(txn_date, 1, 7) AS month,
                       COALESCE(SUM({placed}), 0) AS total
                FROM transactions
                WHERE txn_date IS NOT NULL AND {handled} AND {is_investment}
                GROUP BY substr(txn_date, 1, 7)""",
            investment_params,
        )
    }
    for row in monthly:
        row["investment"] = monthly_investment.get(row["month"], 0)
        row["lent"] = monthly_lent.get(row["month"], 0)
        # Counts investing as money kept, unlike the Net card which treats it as
        # money that left the account. The chart is labelled to say so.
        row["savings_rate"] = (
            round((row["income"] - row["expense"]) / row["income"] * 100, 1)
            if row["income"] else None
        )

    top = q(
        f"""SELECT counterparty, SUM({EFFECTIVE_AMOUNT}) AS total, COUNT(*) AS count
            FROM transactions
            WHERE substr(txn_date, 1, 7) = ? AND direction = 'debit' AND {handled}
              AND counterparty IS NOT NULL AND {not_investment}
            GROUP BY counterparty HAVING total <> 0
            ORDER BY total DESC LIMIT 8""",
        [month] + inv_params,
    )
    months = [
        r["month"]
        for r in q(
            f"""SELECT DISTINCT substr(txn_date, 1, 7) AS month FROM transactions
                WHERE txn_date IS NOT NULL AND superseded_by IS NULL
                ORDER BY month DESC"""
        )
    ]

    balance = current_balance(conn)
    checkpoint = latest_checkpoint(conn)
    splitwise = current_splitwise(conn)
    splitwise_checkpoint = latest_splitwise(conn)
    to_get_back = current_receivable(conn)
    yulife = current_balance(conn, YULIFE)
    yulife_checkpoint = latest_checkpoint(conn, YULIFE)

    return {
        "summary": {
            "income": income,
            "expense": expense,
            "investment": investment,
            "lent": lent,
            "net": income - expense - investment - lent,
        },
        "balance": balance,
        "balance_set_at": checkpoint["created_at"] if checkpoint else None,
        "splitwise": splitwise,
        "splitwise_set_at": splitwise_checkpoint["created_at"] if splitwise_checkpoint else None,
        # Spendable position. None while the bank balance is unanchored — showing
        # just the Splitwise figure there would read as a bank balance and mislead.
        # Investments are excluded: that money isn't spendable today.
        # Money lent or owed back is still yours, so it counts here too.
        "net_balance": None if balance is None else balance + splitwise + to_get_back,
        "to_get_back": to_get_back,
        "receivables": receivable_ledger(conn),
        "receivable_categories": receivable_categories(),
        "receivable_since": receivable_since(),
        "total_invested": total_invested,
        "investments": investment_breakdown(conn),
        # YuLife money is real rupees in a different pot: it counts toward Income
        # and Expenses above, but never moves the bank balance.
        "yulife_balance": yulife,
        "yulife_balance_set_at": yulife_checkpoint["created_at"] if yulife_checkpoint else None,
        # Shared with the UI so a queued offline entry is classified the same way
        # here and there, rather than the two drifting apart.
        "investment_categories": investment_categories(),
        "unit_categories": unit_categories(),
        "yulife_categories": yulife_categories(),
        "at_source_categories": at_source_categories(),
        "settlement_categories": settlement_categories(),
        "categories": categories,
        "daily": daily,
        "monthly": list(reversed(monthly)),
        "top": top,
        "months": months,
        "balance_series": _balance_series(conn, monthly, balance),
        "net_worth_series": _net_worth_series(conn, monthly, balance),
        "month_comparison": _month_comparison(conn, month, inv_params, not_investment, handled),
        "category_trends": _category_trends(conn, inv_params, not_investment, handled),
    }


def _balance_series(conn: sqlite3.Connection, monthly: List[Dict[str, Any]],
                    balance: Optional[float]) -> List[Dict[str, Any]]:
    """Month-end balances, each read through the anchor that was in force then.

    Every figure the user has ever entered says what the balance really was that
    day, so a point picks the newest anchor at or before it and rolls forward
    from there; a point earlier than any anchor unwinds backwards from the first.
    Using one anchor for every point made each date at or before it read that
    anchor's figure, which showed as a flat line and then a step.
    """
    if balance is None:
        return []
    series = []
    for row in sorted(monthly, key=lambda r: r["month"]):
        at = balance_at(conn, _month_end(row["month"]), BANK)
        series.append({
            "month": row["month"],
            "balance": round(at, 2) if at is not None else None,
        })
    return series


def _investments_at(conn: sqlite3.Connection, month_end: str) -> float:
    """What the investments were worth at a month end, as best anyone could know.

    Runs the same precedence the Insights table uses, frozen at that date — a
    valuation recorded later says nothing about what a fund was worth back then.
    Where nothing had been valued yet, cost is the honest stand-in: there was no
    market figure to have.
    """
    cats = [
        r["category"]
        for r in conn.execute(
            """SELECT DISTINCT category FROM transactions
               WHERE superseded_by IS NULL AND needs_review = 0
                 AND category IS NOT NULL AND txn_date IS NOT NULL
                 AND txn_date <= ?""",
            (month_end,),
        ).fetchall()
        if r["category"] in investment_categories()
    ]
    total = 0.0
    for category in cats:
        value = current_investment_value(conn, category, as_of=month_end)
        total += value if value is not None else _placed_total(conn, category, up_to=month_end)
    return total


# Four points a month on fixed days. Even spacing matters on a line chart:
# 1/8/15/22 would leave a ten-day hole across each month boundary, and an
# irregular gap reads as a change of slope that never happened. Every month has
# a 24th, February included, so no month loses a point.
NET_WORTH_SAMPLE_DAYS = (1, 8, 16, 24)


def _sample_dates(months: List[str]) -> List[str]:
    """Sample dates across the given months, never later than today.

    Today is deliberately not appended as an extra point: it would reintroduce
    the irregular final gap the fixed days exist to avoid, and the cards already
    carry the live figures. The line therefore trails the cards by up to a week.
    """
    today = date.today().isoformat()
    dates = []
    for month in sorted(months):
        year, mon = (int(p) for p in month.split("-"))
        for day in NET_WORTH_SAMPLE_DAYS:
            sample = f"{year:04d}-{mon:02d}-{day:02d}"
            if sample <= today:
                dates.append(sample)
    return dates


def _net_worth_series(conn: sqlite3.Connection, _monthly: List[Dict[str, Any]],
                      balance: Optional[float]) -> List[Dict[str, Any]]:
    """Everything you own, sampled four times a month: bank + Splitwise +
    investments + money owed back to you.

    Empty until the bank balance has been anchored, for the same reason the
    balance line is: before that the bank figure is genuinely unknowable, and a
    net worth missing its largest component would be worse than no chart.

    Note the line can step visibly at the point you first value an investment,
    as cost gives way to market value. That step is real information about how
    long the holding went unmeasured, not an artefact to smooth out.
    """
    if balance is None:
        return []
    # Deliberately not the `monthly` list the other charts use: that one excludes
    # investment rows, so a month spent only buying a fund has no entry there —
    # and a month like that still very much has a net worth.
    months = [
        r["month"]
        for r in conn.execute(
            """SELECT DISTINCT substr(txn_date, 1, 7) AS month FROM transactions
               WHERE txn_date IS NOT NULL AND superseded_by IS NULL AND needs_review = 0
               ORDER BY month DESC LIMIT 12"""
        ).fetchall()
    ]
    series = []
    for sample in _sample_dates(months):
        bank = balance_at(conn, sample, BANK) or 0.0
        splitwise = splitwise_position_at(conn, sample)
        investments = _investments_at(conn, sample)
        receivables = current_receivable(conn, as_of=sample)
        series.append({
            "date": sample,
            "month": sample[:7],
            "bank": round(bank, 2),
            "splitwise": round(splitwise, 2),
            "investments": round(investments, 2),
            "receivables": round(receivables, 2),
            "net_worth": round(bank + splitwise + investments + receivables, 2),
        })
    return series


def _month_end(month: str) -> str:
    year, mon = (int(p) for p in month.split("-"))
    return (date(year + (mon == 12), (mon % 12) + 1, 1) - timedelta(days=1)).isoformat()


def _previous_month(month: str) -> str:
    year, mon = (int(p) for p in month.split("-"))
    return f"{year - (mon == 1)}-{12 if mon == 1 else mon - 1:02d}"


def _month_comparison(conn, month: str, inv_params, not_investment, handled) -> List[Dict[str, Any]]:
    """Cumulative spend by day of month for this month and last, so a glance says
    whether spending is ahead of or behind the previous month."""
    previous = _previous_month(month)
    rows = conn.execute(
        f"""SELECT substr(txn_date, 1, 7) AS month,
                   CAST(substr(txn_date, 9, 2) AS INTEGER) AS day,
                   SUM({EFFECTIVE_AMOUNT}) AS spent
            FROM transactions
            WHERE substr(txn_date, 1, 7) IN (?, ?) AND direction = 'debit'
              AND {handled} AND {not_investment}
            GROUP BY month, day ORDER BY day""",
        [month, previous] + inv_params,
    ).fetchall()

    totals = {month: {}, previous: {}}
    for r in rows:
        totals[r["month"]][r["day"]] = r["spent"]

    series, running_this, running_prev = [], 0.0, 0.0
    for day in range(1, 32):
        running_this += totals[month].get(day, 0)
        running_prev += totals[previous].get(day, 0)
        series.append({
            "day": day,
            "this_month": round(running_this, 2) if totals[month] else None,
            "last_month": round(running_prev, 2) if totals[previous] else None,
        })
    return series


def _category_trends(conn, inv_params, not_investment, handled) -> Dict[str, Any]:
    """Spend per category per month — catches costs creeping up in a way a
    single-month pie cannot."""
    rows = conn.execute(
        f"""SELECT substr(txn_date, 1, 7) AS month,
                   COALESCE(category, 'Uncategorized') AS category,
                   SUM({EFFECTIVE_AMOUNT}) AS total
            FROM transactions
            WHERE txn_date IS NOT NULL AND direction = 'debit' AND {handled}
              AND {not_investment}
            GROUP BY month, category ORDER BY month""",
        inv_params,
    ).fetchall()

    months, totals = [], {}
    for r in rows:
        if r["month"] not in totals:
            totals[r["month"]] = {}
            months.append(r["month"])
        totals[r["month"]][r["category"]] = r["total"]

    months = months[-12:]
    # Only the categories that actually matter, so the chart stays readable.
    ranked = sorted(
        {c for m in months for c in totals[m]},
        key=lambda c: -sum(totals[m].get(c, 0) for m in months),
    )[:6]
    return {
        "categories": ranked,
        "data": [{"month": m, **{c: round(totals[m].get(c, 0), 2) for c in ranked}} for m in months],
    }


def _manual_raw_text(txn: Dict[str, Any]) -> str:
    """Human-readable record of what was typed. `raw_text` is NOT NULL and, for
    imported rows, held the original message; for manual rows it's the audit trail."""
    sign = "+" if txn.get("direction") == "credit" else "-"
    parts = [f"{sign}{txn.get('amount')}", str(txn.get("txn_date"))]
    if txn.get("counterparty"):
        parts.append(str(txn["counterparty"]))
    if txn.get("own_share") is not None:
        parts.append(f"(own share {txn['own_share']})")
    return "manual entry: " + " ".join(parts)


def create_transaction(conn: sqlite3.Connection, txn: Dict[str, Any]) -> Dict[str, Any]:
    """Insert a hand-entered transaction and return the stored row.

    Every manual entry gets a unique dedupe_hash. Deduplication exists to stop the
    same *message* being imported twice; two identical ₹50 coffees on the same day
    are two real transactions, and a content-derived hash would silently drop the
    second one.

    A `client_id` may be supplied by the phone so a queued entry can be replayed
    safely: the retry collides on the UNIQUE dedupe_hash, insert_transaction
    reports the duplicate, and the lookup below returns the row already stored.
    That makes this idempotent without any extra bookkeeping.
    """
    row = {
        "txn_date": txn.get("txn_date"),
        "amount": txn.get("amount"),
        "direction": txn.get("direction"),
        "counterparty": (txn.get("counterparty") or "").strip() or None,
        "category": (txn.get("category") or "").strip() or None,
        "note": (txn.get("note") or "").strip() or None,
        # A settlement category implies the whole amount was someone else's. An
        # explicitly supplied share still wins, for a payment only partly settling up.
        "own_share": (0.0 if txn.get("own_share") is None and _settles(txn.get("category"))
                      else txn.get("own_share")),
        "instrument": (txn.get("instrument") or "").strip() or None,
        "quantity": txn.get("quantity"),
        "price": txn.get("price"),
        "source": "manual",
        "dedupe_hash": f"manual:{txn.get('client_id') or uuid.uuid4()}",
    }
    row["account"] = _account_for(row["category"], row["direction"])
    row["raw_text"] = _manual_raw_text(row)
    insert_transaction(conn, row)
    created = conn.execute(
        "SELECT * FROM transactions WHERE dedupe_hash = ?", (row["dedupe_hash"],)
    ).fetchone()
    return dict(created)


def _valuation_in_effect(conn: sqlite3.Connection, category: str,
                         instrument: Optional[str] = None,
                         as_of: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """The newest valuation at exactly this level, optionally as it stood on a
    date. `instrument=None` means the category-level figure, not "any valuation
    inside this category" — SQLite's IS handles the NULL that = cannot.

    The `as_of` cutoff is what keeps the net-worth line honest: a figure recorded
    in August says nothing about what a fund was worth in July.
    """
    clauses = ["category = ?", "instrument IS ?"]
    params: List[Any] = [category, instrument]
    if as_of:
        clauses.append("as_of_date <= ?")
        params.append(as_of)
    row = conn.execute(
        f"""SELECT * FROM investment_valuations WHERE {' AND '.join(clauses)}
            ORDER BY as_of_date DESC, id DESC LIMIT 1""",
        params,
    ).fetchone()
    return dict(row) if row else None


def latest_valuation(conn: sqlite3.Connection, category: str,
                     instrument: Optional[str] = None) -> Optional[Dict[str, Any]]:
    return _valuation_in_effect(conn, category, instrument)


def set_investment_value(conn: sqlite3.Connection, category: str, value: float,
                         as_of_date: Optional[str] = None,
                         instrument: Optional[str] = None) -> Dict[str, Any]:
    """Record what an investment is currently worth, by type or by holding.

    Anchored exactly like a bank balance, and for the same reason: the figure
    comes from outside (a fund house's statement, the EPFO passbook) and cannot
    be derived from anything recorded here. Storing the highest transaction id
    means a SIP entered later today still rolls the value forward, while a
    back-dated one — already inside the figure just typed — does not.
    """
    as_of = as_of_date or date.today().isoformat()
    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM transactions").fetchone()[0]
    conn.execute(
        "INSERT INTO investment_valuations (category, instrument, value, as_of_date, after_txn_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (category, instrument, value, as_of, max_id),
    )
    conn.commit()
    return latest_valuation(conn, category, instrument)


def _placed_total(conn: sqlite3.Connection, category: str,
                  instrument: Optional[str] = None,
                  no_instrument: bool = False,
                  up_to: Optional[str] = None) -> float:
    """Cost basis: what was put in, net of redemptions. Matches the `live` filter
    the breakdown uses, so cost and value are measured over the same rows."""
    clauses = ["superseded_by IS NULL", "needs_review = 0", "category = ?"]
    params: List[Any] = [category]
    if no_instrument:
        clauses.append("instrument IS NULL")
    elif instrument is not None:
        clauses.append("instrument = ?")
        params.append(instrument)
    if up_to:
        clauses.append("txn_date IS NOT NULL AND txn_date <= ?")
        params.append(up_to)
    row = conn.execute(
        f"""SELECT COALESCE(SUM({INVESTMENT_PLACED}), 0) AS total
            FROM transactions WHERE {' AND '.join(clauses)}""",
        params,
    ).fetchone()
    return row["total"]


def _instruments_in(conn: sqlite3.Connection, category: str,
                    up_to: Optional[str] = None) -> List[str]:
    clauses = ["superseded_by IS NULL", "needs_review = 0", "category = ?",
               "instrument IS NOT NULL"]
    params: List[Any] = [category]
    if up_to:
        clauses.append("txn_date IS NOT NULL AND txn_date <= ?")
        params.append(up_to)
    return [
        r["instrument"]
        for r in conn.execute(
            f"SELECT DISTINCT instrument FROM transactions WHERE {' AND '.join(clauses)}",
            params,
        ).fetchall()
    ]


def _rolled(conn: sqlite3.Connection, checkpoint: Dict[str, Any], category: str,
            instrument: Optional[str] = None, as_of: Optional[str] = None) -> float:
    return checkpoint["value"] + _movement_since_checkpoint(
        conn, checkpoint, up_to=as_of, value_expr=INVESTMENT_PLACED,
        category=category, instrument=instrument)


def holding_value(conn: sqlite3.Connection, category: str, instrument: str,
                  as_of: Optional[str] = None) -> Optional[float]:
    """One fund or stock, or None if nobody has valued it."""
    checkpoint = _valuation_in_effect(conn, category, instrument, as_of)
    return None if not checkpoint else _rolled(conn, checkpoint, category, instrument, as_of)


def current_investment_value(conn: sqlite3.Connection, category: str,
                             as_of: Optional[str] = None) -> Optional[float]:
    """What a whole investment type is worth, or None if nothing says.

    Two levels can both carry valuations, so the precedence is fixed here once
    rather than left for each caller to reinvent:

      1. A valuation of the category itself wins outright.
      2. Otherwise, if any holding inside it has been valued, the category is the
         sum of each holding's *best known* figure — its valuation where one
         exists, its cost where none does — plus the cost of anything in the
         category with no fund named.
      3. Otherwise the category is unvalued and reports None.

    Rule 2 never claims a holding is worth zero just because nobody looked it up;
    cost is the honest stand-in when there is no market figure to have. And the
    gain it produces still holds still between valuations, because a contribution
    raises value and cost by the same amount either way.

    `as_of` re-runs the whole thing as it stood on a date, which is what the
    net-worth series needs — and what keeps that line from disagreeing with the
    Insights table, since both now come through here.
    """
    checkpoint = _valuation_in_effect(conn, category, None, as_of)
    if checkpoint:
        return _rolled(conn, checkpoint, category, None, as_of)

    instruments = _instruments_in(conn, category, up_to=as_of)
    valued = {i: holding_value(conn, category, i, as_of) for i in instruments}
    if not any(v is not None for v in valued.values()):
        return None

    total = sum(
        v if v is not None else _placed_total(conn, category, instrument=i, up_to=as_of)
        for i, v in valued.items()
    )
    return total + _placed_total(conn, category, no_instrument=True, up_to=as_of)


def investment_breakdown(conn: sqlite3.Connection) -> Dict[str, Any]:
    """Where the invested money actually sits.

    Two levels, both derived from what the user already types: the category is
    the investment type (PF, Mutual Funds, Stocks...) and `instrument` names the
    specific fund or stock inside it. Redemptions net off, matching
    `total_invested`, so these figures are money currently placed rather than
    money ever placed.
    """
    is_investment, inv_params = _investment_predicate()
    live = "superseded_by IS NULL AND needs_review = 0"
    # The monthly cards are about money that actually passed through an account.
    # An employer's PF contribution grows the corpus but was never part of the
    # in-hand pay, so subtracting it from Income would understate what was kept.
    # `total_invested` and the holdings breakdown deliberately keep using `live`.
    handled = f"{live} AND account <> '{EXTERNAL}'"
    placed = (f"CASE WHEN direction = 'debit' THEN {EFFECTIVE_AMOUNT} "
              f"ELSE -{EFFECTIVE_AMOUNT} END")

    by_type = [
        dict(r)
        for r in conn.execute(
            f"""SELECT COALESCE(category, 'Uncategorized') AS type,
                       COALESCE(SUM({placed}), 0) AS total
                FROM transactions WHERE {live} AND {is_investment}
                GROUP BY COALESCE(category, 'Uncategorized')
                HAVING total <> 0
                ORDER BY total DESC""",
            inv_params,
        ).fetchall()
    ]
    holdings = [
        dict(r)
        for r in conn.execute(
            f"""SELECT instrument,
                       COALESCE(category, 'Uncategorized') AS type,
                       COALESCE(SUM({placed}), 0) AS total,
                       COUNT(*) AS count,
                       -- Shares held and what was paid per share, only when every
                       -- row of the holding recorded a quantity: a partial sum would
                       -- understate the holding, and unknown is not zero.
                       CASE WHEN COUNT(quantity) = COUNT(*) THEN
                            SUM(CASE WHEN direction = 'debit' THEN quantity ELSE -quantity END)
                       END AS quantity,
                       CASE WHEN COUNT(quantity) = COUNT(*) THEN
                            SUM(CASE WHEN direction = 'debit' THEN quantity ELSE 0 END)
                       END AS bought_quantity,
                       CASE WHEN COUNT(quantity) = COUNT(*) THEN
                            SUM(CASE WHEN direction = 'debit' THEN {EFFECTIVE_AMOUNT} ELSE 0 END)
                       END AS bought_amount
                FROM transactions
                WHERE {live} AND {is_investment} AND instrument IS NOT NULL
                GROUP BY instrument, COALESCE(category, 'Uncategorized')
                HAVING total <> 0
                ORDER BY total DESC""",
            inv_params,
        ).fetchall()
    ]
    for row in holdings:
        bought_quantity = row.pop("bought_quantity")
        bought_amount = row.pop("bought_amount")
        row["avg_price"] = (bought_amount / bought_quantity
                            if bought_quantity and bought_amount is not None else None)
        row["invested"] = row["total"]
        row["value"] = holding_value(conn, row["type"], row["instrument"])
        row["valued_at"] = (
            latest_valuation(conn, row["type"], row["instrument"]) or {}
        ).get("as_of_date")
        row["gain"] = None if row["value"] is None else row["value"] - row["invested"]

    # What the last price refresh worked out per fund, so the table can show the
    # units behind a value and whether they are exact or estimated.
    priced = {f["instrument"]: f for f in _json_state(conn, "nav_funds", [])}
    stock_priced = {f["instrument"]: f for f in _json_state(conn, "stock_priced", [])}
    for row in holdings:
        info = priced.get(row["instrument"])
        row["units"] = info["units"] if info else None
        row["units_exact"] = bool(info and info.get("exact"))
        quoted = stock_priced.get(row["instrument"]) if row["type"] == "Stocks" else None
        row["symbol"] = quoted["symbol"] if quoted else None
        row["price"] = quoted["price"] if quoted else None

    # What each type is actually worth, against what was put into it. Types with
    # no valuation yet carry None rather than 0 — "not looked up" and "worth
    # nothing" are very different claims to make about someone's money.
    invested_total = valued_total = valued_cost = 0.0
    any_valued = False
    for row in by_type:
        row["invested"] = row["total"]
        row["value"] = current_investment_value(conn, row["type"])
        # Only a category-level valuation carries an "as of" date; a figure rolled
        # up from holdings has several, so it reports none rather than one of them.
        row["valued_at"] = (latest_valuation(conn, row["type"]) or {}).get("as_of_date")
        row["gain"] = None if row["value"] is None else row["value"] - row["invested"]
        invested_total += row["invested"]
        if row["value"] is not None:
            any_valued = True
            valued_total += row["value"]
            # Only the valued types belong in the headline gain; adding unvalued
            # cost to the value side would read as a loss of exactly that amount.
            valued_cost += row["invested"]

    return {
        "by_type": by_type,
        "holdings": holdings,
        "invested_total": invested_total,
        "portfolio_value": valued_total if any_valued else None,
        "portfolio_gain": (valued_total - valued_cost) if any_valued else None,
        # True when some types are valued and others aren't, so the UI can say
        # the total covers only part of the portfolio instead of quietly misleading.
        "partially_valued": any_valued and valued_cost != invested_total,
        "prices": {
            "mode": mf_nav_sync_mode(),
            "last_synced_at": get_state(conn, "nav_last_sync"),
            "last_error": get_state(conn, "nav_last_error") or None,
            "unresolved": _json_state(conn, "nav_unresolved", []),
        },
        "stock_prices": {
            "last_synced_at": get_state(conn, "stock_last_sync"),
            "last_error": get_state(conn, "stock_last_error") or None,
            "unresolved": _json_state(conn, "stock_unresolved", []),
            "needs_quantity": _json_state(conn, "stock_needs_quantity", []),
        },
    }


def _json_state(conn: sqlite3.Connection, key: str, default: Any) -> Any:
    try:
        return json.loads(get_state(conn, key) or "")
    except (TypeError, ValueError):
        return default


def instrument_suggestions(conn: sqlite3.Connection, limit: int = 60) -> List[Dict[str, Any]]:
    """Past fund and stock names for autocomplete, with the type last used for
    each so picking one can prefill the category — the same trick
    merchant_suggestions plays for merchants."""
    rows = conn.execute(
        """SELECT instrument,
                  COUNT(*) AS uses,
                  MAX(txn_date) AS last_used,
                  (SELECT t2.category FROM transactions t2
                    WHERE t2.instrument = t.instrument AND t2.category IS NOT NULL
                      AND t2.superseded_by IS NULL
                    ORDER BY t2.txn_date DESC, t2.id DESC LIMIT 1) AS category
           FROM transactions t
           WHERE instrument IS NOT NULL AND superseded_by IS NULL
           GROUP BY instrument
           ORDER BY uses DESC, last_used DESC
           LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


# Sources whose importer refetches everything each run, and so would recreate a
# deleted row unless told not to. SMS is deliberately absent: the phone only
# resends a message it failed to deliver, so a delivered one never comes back.
REFETCHED_SOURCES = ("splitwise",)


def link_to_splitwise(conn: sqlite3.Connection, txn_id: int, fields: Dict[str, Any]) -> None:
    """Turn a row into the import of an expense just posted to the group app.

    source and dedupe_hash aren't updatable fields — nothing else should ever
    change them — so this is its own statement. After it, the row is
    indistinguishable from one splitwise_sync imported: the next sync finds it
    by its hash and updates it rather than creating a duplicate.

    Splitting is the decision about the payment, so a held row is accepted.
    Merchant, category and ref stay; the ref keeps the cross-source guard
    blocking a resent bank SMS.
    """
    conn.execute(
        """UPDATE transactions
              SET source = 'splitwise', dedupe_hash = ?, raw_text = ?, txn_date = ?,
                  amount = ?, own_share = ?, note = ?, needs_review = 0
            WHERE id = ?""",
        (fields["dedupe_hash"], fields["raw_text"], fields["txn_date"], fields["amount"],
         fields["own_share"], fields["note"], txn_id),
    )
    conn.commit()


def delete_transaction(conn: sqlite3.Connection, txn_id: int) -> bool:
    """Remove a transaction. Manual entry means typos, so this is a normal action.

    Deleting an imported row also records that it was dismissed, in the same
    commit — otherwise the next sync would find no row for that expense and put
    it straight back.
    """
    row = conn.execute(
        "SELECT source, dedupe_hash FROM transactions WHERE id = ?", (txn_id,)
    ).fetchone()
    if row and row["source"] in REFETCHED_SOURCES:
        conn.execute(
            "INSERT OR IGNORE INTO import_dismissals (dedupe_hash) VALUES (?)",
            (row["dedupe_hash"],),
        )
    cur = conn.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))
    conn.commit()
    return cur.rowcount > 0


def is_dismissed(conn: sqlite3.Connection, dedupe_hash: str) -> bool:
    """Whether the user deleted the row imported under this hash."""
    return conn.execute(
        "SELECT 1 FROM import_dismissals WHERE dedupe_hash = ?", (dedupe_hash,)
    ).fetchone() is not None


def merchant_suggestions(conn: sqlite3.Connection, limit: int = 40) -> List[Dict[str, Any]]:
    """Past merchants with the category and amount last used for each.

    Powers both the merchant autocomplete and the one-tap chips, ordered by how
    often each is used and then how recently.
    """
    rows = conn.execute(
        """SELECT t.counterparty AS counterparty,
                  COUNT(*) AS uses,
                  MAX(t.txn_date) AS last_used,
                  (SELECT t2.category FROM transactions t2
                    WHERE t2.counterparty = t.counterparty AND t2.category IS NOT NULL
                      AND t2.superseded_by IS NULL
                    ORDER BY t2.txn_date DESC, t2.id DESC LIMIT 1) AS category,
                  (SELECT t3.amount FROM transactions t3
                    WHERE t3.counterparty = t.counterparty AND t3.superseded_by IS NULL
                    ORDER BY t3.txn_date DESC, t3.id DESC LIMIT 1) AS last_amount,
                  (SELECT t4.direction FROM transactions t4
                    WHERE t4.counterparty = t.counterparty AND t4.superseded_by IS NULL
                    ORDER BY t4.txn_date DESC, t4.id DESC LIMIT 1) AS direction
           FROM transactions t
           WHERE t.counterparty IS NOT NULL AND t.superseded_by IS NULL
           GROUP BY t.counterparty
           ORDER BY uses DESC, last_used DESC
           LIMIT ?""",
        (limit,),
    ).fetchall()
    return _apply_pinned_order([dict(r) for r in rows])


def _apply_pinned_order(suggestions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Put the configured merchants first, in their configured order, then the
    rest by how often they're used.

    A pinned name with no history is still included so it can be tapped from day
    one — it just has nothing to prefill until the first time it's categorized.
    Matching is case-insensitive so 'swiggy' in config finds 'SWIGGY' on rows.
    """
    by_name = {s["counterparty"].upper(): s for s in suggestions if s.get("counterparty")}
    pinned_order = pinned_merchants()
    pinned_keys = {name.upper() for name in pinned_order}

    pinned = [
        by_name.get(
            name.upper(),
            {"counterparty": name, "uses": 0, "last_used": None,
             "category": None, "last_amount": None, "direction": None},
        )
        for name in pinned_order
    ]
    rest = [s for s in suggestions if (s.get("counterparty") or "").upper() not in pinned_keys]
    return pinned + rest


# ---------------------------------------------------------------------------
# Recurring templates
# ---------------------------------------------------------------------------

RECURRING_FIELDS = ("label", "amount", "direction", "counterparty", "category", "note", "day_of_month")


def list_recurring(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    rows = conn.execute(
        """SELECT * FROM recurring WHERE active = 1
           ORDER BY COALESCE(day_of_month, 99), label"""
    ).fetchall()
    return [dict(r) for r in rows]


def upsert_recurring(conn: sqlite3.Connection, template: Dict[str, Any]) -> Dict[str, Any]:
    values = {k: template.get(k) for k in RECURRING_FIELDS}
    if template.get("id"):
        sets = ", ".join(f"{k} = ?" for k in RECURRING_FIELDS)
        conn.execute(
            f"UPDATE recurring SET {sets} WHERE id = ?",
            list(values.values()) + [template["id"]],
        )
        recurring_id = template["id"]
    else:
        cur = conn.execute(
            f"""INSERT INTO recurring ({', '.join(RECURRING_FIELDS)})
                VALUES ({', '.join('?' * len(RECURRING_FIELDS))})""",
            list(values.values()),
        )
        recurring_id = cur.lastrowid
    conn.commit()
    return dict(conn.execute("SELECT * FROM recurring WHERE id = ?", (recurring_id,)).fetchone())


def delete_recurring(conn: sqlite3.Connection, recurring_id: int) -> bool:
    cur = conn.execute("DELETE FROM recurring WHERE id = ?", (recurring_id,))
    conn.commit()
    return cur.rowcount > 0
