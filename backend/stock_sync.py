"""Value the stocks from their public share prices instead of by hand.

Groww's own API isn't needed for this: what a stock is worth is how many shares
are held (every stock entry records a quantity) times the exchange's latest
price, and that price is public. The prices come from Yahoo Finance's public
chart endpoint and the symbol lookup from its search endpoint. Neither has a key
or a guarantee: it is a free, unofficial source, so a failure leaves the figures
already recorded in place and says why rather than guessing.

    value = shares held on the price date * latest NSE price

The same weekly slot as the fund prices (`nav_sync`) runs it, and the result goes
through the same `db.set_investment_value` as a hand-typed value, so the holdings
table, the net-worth line and the roll-forward of buys made after a figure are
unchanged. Pure functions carry the logic and are what the tests cover.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from backend import db

STOCK_CATEGORY = "Stocks"

SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
# A generic client name: this carries nothing about who is asking.
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; personal-finance-tracker)"}
TIMEOUT = (5, 20)

LAST_SYNC_KEY = "stock_last_sync"
LAST_ATTEMPT_KEY = "stock_last_attempt"
LAST_ERROR_KEY = "stock_last_error"
PRICED_KEY = "stock_priced"                # JSON: what the last run worked out per stock
UNRESOLVED_KEY = "stock_unresolved"        # JSON: stocks no single symbol could be chosen for
NEEDS_QUANTITY_KEY = "stock_needs_quantity"  # JSON: stocks with an entry that has no quantity

# Words that describe the company form rather than name it.
_NOISE = {"ltd", "limited", "corp", "corpn", "corporation", "company", "co", "the", "and", "of"}


# --- fetching ---------------------------------------------------------------

def fetch(kind: str, arg: str) -> Any:
    """One request, decoded: ("search", name) -> quotes, ("chart", symbol) -> the
    chart result. Imported lazily so the tests and `import backend.app` never need
    requests present."""
    import requests

    if kind == "search":
        response = requests.get(SEARCH_URL, headers=HEADERS, timeout=TIMEOUT,
                                params={"q": arg, "quotesCount": 10, "newsCount": 0})
        response.raise_for_status()
        return response.json().get("quotes", [])
    response = requests.get(CHART_URL + requests.utils.quote(arg, safe=""), headers=HEADERS,
                            timeout=TIMEOUT, params={"range": "5d", "interval": "1d"})
    response.raise_for_status()
    body = response.json().get("chart", {})
    if body.get("error") or not body.get("result"):
        raise ValueError(f"no price data for {arg}")
    return body["result"][0]


# --- matching a stock's name to a symbol (pure) -----------------------------

def _tokens(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def wanted_words(instrument: str) -> List[str]:
    """The words a listing must carry. Anything in brackets is an alias ("Eternal
    (Zomato)": the company is called Eternal now), so it helps nobody match and
    must not be required to."""
    outside = re.sub(r"\([^)]*\)", "", instrument)
    return [t for t in _tokens(outside) if t not in _NOISE]


def _stands_for(listed: str, word: str) -> bool:
    """Whether a listing's word is the wanted word, whole or abbreviated."""
    return listed == word or (len(listed) >= 3 and word.startswith(listed))


def _nse_listings(quotes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [q for q in quotes
            if str(q.get("symbol", "")).endswith(".NS")
            and q.get("quoteType") in (None, "EQUITY", "ETF")]


def _named_like(wanted: Sequence[str], quote: Dict[str, Any]) -> bool:
    names = " ".join(filter(None, [quote.get("shortname"), quote.get("longname")]))
    have = set(_tokens(names))
    return all(any(_stands_for(h, w) for h in have) for w in wanted)


def _extra_words(wanted: Sequence[str], quote: Dict[str, Any]) -> set:
    """The words a listing's short name has that the name asked for doesn't."""
    words = _tokens(str(quote.get("shortname", "")))
    # The exchange cuts short names to a fixed width: a final "L" is "Ltd".
    if words and any(full.startswith(words[-1]) for full in ("limited", "ltd")):
        words = words[:-1]
    return {h for h in words
            if h not in _NOISE and not any(_stands_for(h, w) for w in wanted)}


def pick_symbol(instrument: str, quotes: Sequence[Dict[str, Any]]) -> Optional[str]:
    """The one NSE symbol that is this stock, or None.

    Strict, like the fund matcher: a wrong stock would put another company's price
    on real money, whereas an unresolved one just asks to be fixed by hand. Only
    NSE listings count. A name that is itself a listing's symbol is that listing
    ("Groww" is GROWW.NS, though the company is called something else). Otherwise
    every word of the name must be found in the listing's short or long name (a
    short name may be abbreviated, so a listing word that is a prefix of the wanted
    word counts: "nip" for "nippon"); a listing may not add more words of its own
    than the name has; and if several survive, only the one with no words beyond
    those asked for is kept (NTPC next to NTPC Green Energy), and only if that is
    unambiguous.
    """
    wanted = wanted_words(instrument)
    if not wanted:
        return None
    listings = _nse_listings(quotes)
    ticker = "".join(wanted).upper() + ".NS"
    if any(q["symbol"] == ticker for q in listings):
        return ticker
    survivors = [(q["symbol"], _extra_words(wanted, q))
                 for q in listings if _named_like(wanted, q)]
    # A listing with more unasked-for words than the name has words is a different
    # company that merely contains it: "Acme" is not "Acme Solar Holdings". A short
    # name from the broker ("Milky Mist Dairy" for "... Dairy Food") is fine.
    survivors = [s for s in survivors if len(s[1]) <= len(wanted)]
    if len(survivors) > 1:
        survivors = [s for s in survivors if not s[1]]
    return survivors[0][0] if len(survivors) == 1 else None


def resolve_symbol(instrument: str, fetcher: Callable[[str, str], Any]) -> Optional[str]:
    """Search for this stock's symbol, asking for less when the search finds nothing.

    The search gives up on a name it doesn't hold word for word: a broker's cut-off
    "Adani Ports &Special", or a plural the company doesn't use. So drop words from
    the end and ask again. Only the question gets shorter: a listing still has to
    carry every word of the name. The first search that turns up such a listing
    settles it, so a tie is never broken by asking something vaguer.
    """
    wanted = wanted_words(instrument)
    for length in range(len(wanted), 0, -1):
        query = " ".join(wanted[:length])
        # The free search now and then answers with nothing for a name it knows.
        quotes = fetcher("search", query) or fetcher("search", query)
        found = pick_symbol(instrument, quotes)
        if found is not None:
            return found
        if any(_named_like(wanted, q) for q in _nse_listings(quotes)):
            break
    return None


def full_symbol(typed: str) -> str:
    """A symbol typed by hand, on the NSE unless it names an exchange."""
    symbol = typed.strip().upper()
    return symbol if not symbol or "." in symbol else symbol + ".NS"


# --- price and quantity (pure) ----------------------------------------------

def latest_price(chart: Dict[str, Any]) -> tuple:
    """(ISO date, price) of the latest trade, the date read in the exchange's own
    time zone so an evening trade isn't filed under the next day."""
    meta = chart["meta"]
    if meta.get("currency") not in (None, "INR"):
        raise ValueError(f"priced in {meta.get('currency')}, not INR")
    price = float(meta["regularMarketPrice"])
    if price <= 0:
        raise ValueError("no price")
    zone = timezone(timedelta(seconds=int(meta.get("gmtoffset", 19800))))
    day = datetime.fromtimestamp(int(meta["regularMarketTime"]), zone).date().isoformat()
    return day, price


def held_quantity(conn, instrument: str, as_of: str) -> Optional[float]:
    """Shares held on `as_of`: bought minus sold, from entries dated on or before it.

    None when any of those entries has no quantity: a partial count would value a
    holding at less than it is, and unknown is not zero. Entries after `as_of` are
    left to the valuation roll-forward, which adds them at cost.
    """
    rows = conn.execute(
        """SELECT direction, quantity FROM transactions
           WHERE superseded_by IS NULL AND needs_review = 0 AND category = ?
             AND instrument = ? AND txn_date IS NOT NULL AND txn_date <= ?""",
        (STOCK_CATEGORY, instrument, as_of)).fetchall()
    if any(r["quantity"] is None for r in rows):
        return None
    return sum(r["quantity"] if r["direction"] == "debit" else -r["quantity"] for r in rows)


# --- the run ----------------------------------------------------------------

def _stocks(conn) -> List[str]:
    return [r["instrument"] for r in conn.execute(
        """SELECT DISTINCT instrument FROM transactions
           WHERE superseded_by IS NULL AND needs_review = 0 AND category = ?
             AND instrument IS NOT NULL ORDER BY instrument""", (STOCK_CATEGORY,))]


def symbol_for(conn, instrument: str) -> Optional[str]:
    row = conn.execute("SELECT symbol FROM stock_symbols WHERE instrument = ?",
                       (instrument,)).fetchone()
    return row["symbol"] if row else None


def save_symbol(conn, instrument: str, symbol: str) -> None:
    conn.execute(
        """INSERT INTO stock_symbols (instrument, symbol) VALUES (?, ?)
           ON CONFLICT(instrument) DO UPDATE SET symbol = excluded.symbol""",
        (instrument, symbol))
    conn.commit()


def _record(conn, instrument: str, value: float, price_date: str) -> None:
    """Record the value as of the price date, unless that is what is already
    recorded for the date. A figure someone typed for the same date is therefore
    never overwritten in place: a different price lands as a newer row beside it."""
    latest = conn.execute(
        """SELECT value FROM investment_valuations
           WHERE category = ? AND instrument = ? AND as_of_date = ?
           ORDER BY id DESC LIMIT 1""",
        (STOCK_CATEGORY, instrument, price_date)).fetchone()
    if latest is not None and abs(latest["value"] - round(value, 2)) < 0.005:
        return
    db.set_investment_value(conn, STOCK_CATEGORY, round(value, 2), price_date, instrument)


def sync(conn, fetcher: Optional[Callable[[str, str], Any]] = None) -> Dict[str, Any]:
    """Price every stock and record its value. Never raises: it runs on a timer
    inside the web process, and a price source that is down must cost only a figure
    staying a week old."""
    fetcher = fetcher or fetch
    result: Dict[str, Any] = {"status": "ok", "stocks": [], "unresolved": [],
                              "needs_quantity": [], "errors": []}
    db.set_state(conn, LAST_ATTEMPT_KEY, datetime.now().isoformat(timespec="seconds"))

    for instrument in _stocks(conn):
        try:
            symbol = symbol_for(conn, instrument)
            if symbol is None:
                symbol = resolve_symbol(instrument, fetcher)
                if symbol is None:
                    result["unresolved"].append(instrument)
                    continue
                save_symbol(conn, instrument, symbol)
            price_date, price = latest_price(fetcher("chart", symbol))
            quantity = held_quantity(conn, instrument, price_date)
            if quantity is None:
                result["needs_quantity"].append(instrument)
                continue
            if quantity <= 0:
                continue                      # fully sold: nothing left to value
            _record(conn, instrument, quantity * price, price_date)
            result["stocks"].append({"instrument": instrument, "symbol": symbol,
                                     "quantity": quantity, "price": price,
                                     "price_date": price_date})
        except Exception as exc:                       # noqa: BLE001 — see docstring
            result["errors"].append(f"{instrument}: {type(exc).__name__}: {exc}")

    if result["errors"]:
        result["status"] = "partial" if result["stocks"] else "error"
    db.set_state(conn, PRICED_KEY, json.dumps(result["stocks"]))
    db.set_state(conn, UNRESOLVED_KEY, json.dumps(result["unresolved"]))
    db.set_state(conn, NEEDS_QUANTITY_KEY, json.dumps(result["needs_quantity"]))
    db.set_state(conn, LAST_ERROR_KEY, "; ".join(result["errors"]))
    # Stamped only on a clean run, so a failure is retried instead of waiting a week.
    if result["status"] == "ok":
        db.set_state(conn, LAST_SYNC_KEY, datetime.now().isoformat(timespec="seconds"))
    return result
