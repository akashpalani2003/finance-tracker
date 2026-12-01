"""Value the mutual funds from their public daily prices instead of by hand.

Groww has no documented way to read holdings out of it, but the two facts a
value needs are available without it: what was put into each fund (every
purchase is already a transaction with the fund named on it) and what a unit is
worth (the NAV, published daily by AMFI and served free by api.mfapi.in).

    units  = sum over purchases of  amount / NAV on the purchase date
    value  = units * latest NAV

Units are an estimate: a fund's cut-off time decides which day's NAV a purchase
gets and stamp duty trims a sliver off the amount, so the figure can sit a
fraction of a percent off the fund app. `units_override` on `fund_schemes` is the
fix when that matters: the exact count typed once, with purchases after its date
added on top.

The result is recorded with `db.set_investment_value`, exactly as a hand-typed
value would be, so everything that reads valuations (the holdings table, the
net-worth line, the roll-forward of purchases made after a figure) needs no
change. Pure functions below carry the logic and are what the tests cover; the
only network code is `fetch`.
"""
import bisect
import json
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote

from backend import config, db

MF_CATEGORY = "Mutual Funds"
API = "https://api.mfapi.in"

LAST_SYNC_KEY = "nav_last_sync"
LAST_ATTEMPT_KEY = "nav_last_attempt"
LAST_ERROR_KEY = "nav_last_error"
FUNDS_KEY = "nav_funds"            # JSON: what the last run worked out per fund
UNRESOLVED_KEY = "nav_unresolved"  # JSON: funds no single scheme could be chosen for

# An error is retried, but not every five-minute tick: the poll loop would
# otherwise hammer a free community API that is already struggling.
RETRY_AFTER = timedelta(hours=1)

TIMEOUT = (5, 30)

# Words that describe the plan rather than name the fund.
_NOISE = {"direct", "growth", "plan", "option", "fund", "the", "and", "of"}
# A scheme that pays out or reinvests dividends is a different price series.
_NOT_GROWTH = ("idcw", "dividend", "payout", "reinvest", "bonus")


# --- fetching ---------------------------------------------------------------

def fetch(path: str) -> Any:
    """One GET against mfapi, decoded. Imported lazily so the test suite and
    `import backend.app` never need requests present."""
    import requests

    response = requests.get(API + path, timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


# --- schedule (pure) --------------------------------------------------------

def weekly_slot(now: datetime, weekday: int, at: str) -> datetime:
    """The most recent moment the weekly run was supposed to happen.

    This week's slot once `now` has passed it, otherwise last week's. As with the
    daily Splitwise schedule, everything reduces to this one question, so the
    poll loop needs no state beyond the last successful run.
    """
    hour, minute = (int(part) for part in at.split(":", 1))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    slot -= timedelta(days=(now.weekday() - weekday) % 7)
    return slot if slot <= now else slot - timedelta(days=7)


def is_due(now: datetime, last_sync: Optional[str], last_attempt: Optional[str],
           weekday: int, at: str) -> bool:
    """Whether a run is owed: none since the latest slot, and not tried too lately.

    Asking "has the latest slot been served?" rather than "is it that time now?"
    makes a missed slot recoverable: a server that was down on Sunday morning
    runs as soon as it is back.
    """
    slot = weekly_slot(now, weekday, at)
    served = _parse(last_sync)
    if served is not None and served >= slot:
        return False
    tried = _parse(last_attempt)
    return tried is None or now - tried >= RETRY_AFTER


def _parse(stamp: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(stamp) if stamp else None
    except (TypeError, ValueError):
        return None


# --- matching a fund name to a scheme (pure) --------------------------------

def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def search_query(instrument: str) -> str:
    """What to ask the search for: the fund's own words plus "direct"."""
    words = [t for t in _tokens(instrument) if t not in _NOISE]
    return " ".join(words + ["direct"])


def _fund_words(text: str) -> List[str]:
    """The words that name a fund, without the ones that describe its plan."""
    return [t for t in _tokens(text) if t not in _NOISE]


def is_same_name(instrument: str, scheme_name: str) -> bool:
    """Whether a scheme's name carries no words beyond the fund's own."""
    return set(_fund_words(scheme_name)) == set(_fund_words(instrument))


def pick_scheme(instrument: str, candidates: Sequence[Dict[str, Any]]) -> Optional[int]:
    """The one Direct-Growth scheme that is this fund, or None.

    Deliberately strict: a wrong fund would put someone else's price on real
    money, whereas an unresolved one just asks to be fixed by hand. Every word of
    the fund's name must appear in the scheme's, it must be a Direct plan, and it
    must not be a dividend option. More than one survivor is also None.
    """
    wanted = _fund_words(instrument)
    if not wanted:
        return None
    survivors = []
    for cand in candidates:
        name = str(cand.get("schemeName", "")).lower()
        words = set(_tokens(name))
        if "direct" not in words:
            continue
        if any(bad in name for bad in _NOT_GROWTH):
            continue
        if not all(w in words for w in wanted):
            continue
        survivors.append(cand)
    if len(survivors) > 1:
        # A longer name that merely contains this one ("... Gilt Plus - Liquid
        # Plan" next to "... Liquid Fund") is a different fund. Keep only the
        # scheme with no words beyond the ones asked for, and only if that is
        # unambiguous.
        survivors = [c for c in survivors
                     if is_same_name(instrument, str(c.get("schemeName", "")))]
    code = survivors[0].get("schemeCode") if len(survivors) == 1 else None
    return code


# Some funds are published with no plan or option in the name: every variant is
# just "X Midcap Fund", so the name search cannot say which one is Direct-Growth.
MAX_UNLABELLED = 8
# Direct and Regular are one portfolio charged two fees, so their prices stay
# close. Two schemes further apart than this are not that pair.
MAX_PLAN_GAP = 1.5


def unlabelled_schemes(instrument: str, candidates: Sequence[Dict[str, Any]]) -> List[int]:
    """The schemes named exactly this fund that don't say which plan they are."""
    out = []
    for cand in candidates:
        name = str(cand.get("schemeName", ""))
        if {"direct", "regular"} & set(_tokens(name)):
            continue
        if any(bad in name.lower() for bad in _NOT_GROWTH):
            continue
        if is_same_name(instrument, name):
            out.append(cand.get("schemeCode"))
    return out


def pick_direct_by_price(quotes: Sequence[Dict[str, Any]]) -> Optional[int]:
    """Which of a fund's unlabelled schemes is Direct-Growth, from each one's
    latest price and identifiers, or None.

    A dividend option is recognisable by its reinvestment ISIN, and a closed
    scheme by an old price date. What should be left is the two growth plans,
    Direct and Regular. Direct charges less, so its price is the higher one.
    Anything other than exactly two is left unresolved.
    """
    live = []
    for quote_ in quotes:
        try:
            meta, latest = quote_["meta"], quote_["data"][0]
            day = datetime.strptime(latest["date"], "%d-%m-%Y").date()
            live.append((day, float(latest["nav"]), meta))
        except (IndexError, KeyError, TypeError, ValueError):
            return None             # a scheme we can't read could be the right one
    if not live:
        return None
    newest = max(day for day, _, _ in live)
    growth = sorted(
        ((nav, meta.get("scheme_code")) for day, nav, meta in live
         if day == newest and meta.get("isin_growth")
         and not meta.get("isin_div_reinvestment")),
        key=lambda pair: pair[0])
    if len(growth) != 2:
        return None
    (low, _), (high, code) = growth
    return code if 0 < low < high <= low * MAX_PLAN_GAP else None


def resolve_scheme(instrument: str, fetcher: Callable[[str], Any]) -> Optional[int]:
    """Search for this fund's Direct-Growth scheme.

    In order of how sure each answer is: a scheme labelled Direct with exactly
    this name; schemes with exactly this name and no label, told apart by price;
    and only if the exact name isn't published at all, a lone Direct scheme whose
    name is longer than the one typed.
    """
    candidates = fetcher("/mf/search?q=" + quote(search_query(instrument)))
    labelled = pick_scheme(instrument, candidates)
    if labelled is not None and any(
            c.get("schemeCode") == labelled
            and is_same_name(instrument, str(c.get("schemeName", ""))) for c in candidates):
        return labelled
    words = _fund_words(instrument)
    if not words:
        return None
    unlabelled = unlabelled_schemes(
        instrument, fetcher("/mf/search?q=" + quote(" ".join(words))))
    if not unlabelled:
        return labelled
    if len(unlabelled) > MAX_UNLABELLED:
        return None
    return pick_direct_by_price([fetcher(f"/mf/{code}/latest") for code in unlabelled])


# --- units and value (pure) -------------------------------------------------

def parse_history(raw: Sequence[Dict[str, Any]]) -> List[Tuple[str, float]]:
    """mfapi's newest-first dd-mm-yyyy list as ascending (ISO date, NAV) pairs.
    Rows that don't parse are dropped rather than failing the whole fund."""
    out = []
    for item in raw or []:
        try:
            day = datetime.strptime(item["date"], "%d-%m-%Y").date().isoformat()
            nav = float(item["nav"])
        except (KeyError, TypeError, ValueError):
            continue
        if nav > 0:
            out.append((day, nav))
    out.sort()
    return out


def nav_on_or_after(history: Sequence[Tuple[str, float]], day: str) -> Optional[Tuple[str, float]]:
    """The NAV a purchase on `day` gets: that day's, or the next one published
    (a weekend or holiday order is processed on the next business day)."""
    i = bisect.bisect_left([d for d, _ in history], day)
    return history[i] if i < len(history) else None


def estimate_units(movements: Sequence[Tuple],
                   history: Sequence[Tuple[str, float]],
                   override: Optional[float] = None,
                   override_as_of: Optional[str] = None) -> float:
    """Units held, from signed money movements (+ bought, - redeemed).

    Each movement is (date, money) or (date, money, units): a row that recorded
    its real units uses them, one that didn't is estimated from that day's NAV.

    A movement dated after the newest NAV has no price yet and is skipped either
    way: the valuation roll-forward adds it at cost until the next run prices it,
    so counting its units here would count it twice. With an override, movements
    on or before its date are already inside it.
    """
    units = override or 0.0
    for item in movements:
        day, placed = item[0], item[1]
        recorded = item[2] if len(item) > 2 else None
        if override is not None and override_as_of and day <= override_as_of:
            continue
        priced = nav_on_or_after(history, day)
        if priced is None:
            continue
        units += recorded if recorded is not None else placed / priced[1]
    return units


# --- the run ----------------------------------------------------------------

def _funds(conn) -> List[str]:
    return [r["instrument"] for r in conn.execute(
        """SELECT DISTINCT instrument FROM transactions
           WHERE superseded_by IS NULL AND needs_review = 0 AND category = ?
             AND instrument IS NOT NULL ORDER BY instrument""", (MF_CATEGORY,))]


def _movements(conn, instrument: str) -> List[Tuple[str, float, Optional[float]]]:
    return [(r["txn_date"], r["placed"], r["units"]) for r in conn.execute(
        f"""SELECT txn_date, {db.INVESTMENT_PLACED} AS placed,
                   CASE WHEN quantity IS NULL THEN NULL
                        WHEN direction = 'debit' THEN quantity ELSE -quantity END AS units
            FROM transactions
            WHERE superseded_by IS NULL AND needs_review = 0 AND category = ?
              AND instrument = ? AND txn_date IS NOT NULL ORDER BY txn_date, id""",
        (MF_CATEGORY, instrument))]


def scheme_row(conn, instrument: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM fund_schemes WHERE instrument = ?", (instrument,)).fetchone()
    return dict(row) if row else {"instrument": instrument, "scheme_code": None,
                                  "units_override": None, "units_as_of": None}


def save_scheme(conn, instrument: str, scheme_code: Optional[int] = None,
                units: Optional[float] = None, units_as_of: Optional[str] = None,
                clear_units: bool = False) -> Dict[str, Any]:
    """Pin a fund to a scheme and/or give its exact units. Only what is passed
    changes, so fixing the scheme never wipes a units figure and vice versa."""
    row = scheme_row(conn, instrument)
    if scheme_code is not None:
        row["scheme_code"] = scheme_code
    if clear_units:
        row["units_override"], row["units_as_of"] = None, None
    elif units is not None:
        row["units_override"] = units
        row["units_as_of"] = units_as_of or datetime.now().date().isoformat()
    conn.execute(
        """INSERT INTO fund_schemes (instrument, scheme_code, units_override, units_as_of)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(instrument) DO UPDATE SET scheme_code = excluded.scheme_code,
               units_override = excluded.units_override, units_as_of = excluded.units_as_of""",
        (instrument, row["scheme_code"], row["units_override"], row["units_as_of"]))
    conn.commit()
    return row


def _write_value(conn, instrument: str, value: float, nav_date: str) -> None:
    """Record the fund's value as of its NAV date. A second run on the same NAV
    date updates that row rather than stacking another beside it."""
    existing = conn.execute(
        """SELECT id FROM investment_valuations
           WHERE category = ? AND instrument = ? AND as_of_date = ?""",
        (MF_CATEGORY, instrument, nav_date)).fetchone()
    if existing is None:
        db.set_investment_value(conn, MF_CATEGORY, round(value, 2), nav_date, instrument)
        return
    max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM transactions").fetchone()[0]
    conn.execute("UPDATE investment_valuations SET value = ?, after_txn_id = ? WHERE id = ?",
                 (round(value, 2), max_id, existing["id"]))
    conn.commit()


def sync(conn, fetcher: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
    """Price every mutual fund and record its value. Never raises: it runs on a
    timer inside the web process, and a down price API must cost only a figure
    staying a week old."""
    fetcher = fetcher or fetch
    result: Dict[str, Any] = {"status": "ok", "funds": [], "unresolved": [], "errors": []}
    db.set_state(conn, LAST_ATTEMPT_KEY, datetime.now().isoformat(timespec="seconds"))

    for instrument in _funds(conn):
        try:
            row = scheme_row(conn, instrument)
            code = row["scheme_code"]
            if code is None:
                found = resolve_scheme(instrument, fetcher)
                if found is None:
                    result["unresolved"].append(instrument)
                    continue
                code = save_scheme(conn, instrument, scheme_code=found)["scheme_code"]
            history = parse_history((fetcher(f"/mf/{code}") or {}).get("data"))
            if not history:
                raise ValueError("no prices returned")
            nav_date, nav = history[-1]
            units = estimate_units(_movements(conn, instrument), history,
                                   row["units_override"], row["units_as_of"])
            if units <= 0:
                continue                      # fully redeemed: nothing left to value
            _write_value(conn, instrument, units * nav, nav_date)
            result["funds"].append({"instrument": instrument, "scheme_code": code,
                                    "units": round(units, 4), "nav": nav,
                                    "nav_date": nav_date,
                                    "exact": row["units_override"] is not None})
        except Exception as exc:                       # noqa: BLE001 — see docstring
            result["errors"].append(f"{instrument}: {type(exc).__name__}: {exc}")

    if result["errors"]:
        result["status"] = "partial" if result["funds"] else "error"
    db.set_state(conn, FUNDS_KEY, json.dumps(result["funds"]))
    db.set_state(conn, UNRESOLVED_KEY, json.dumps(result["unresolved"]))
    db.set_state(conn, LAST_ERROR_KEY, "; ".join(result["errors"]))
    # Stamped only on a clean run, so a failure is retried (after RETRY_AFTER)
    # instead of waiting a week.
    if result["status"] == "ok":
        db.set_state(conn, LAST_SYNC_KEY, datetime.now().isoformat(timespec="seconds"))
    return result
