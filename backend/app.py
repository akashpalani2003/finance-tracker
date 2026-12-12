"""FastAPI backend: manual transaction entry, dashboard stats, recurring templates.

Run from the project root:  uvicorn backend.app:app --port 8000
Serves the built frontend from frontend/dist when it exists.

Transactions are entered by hand, forwarded from the phone as bank SMS or chat
messages by the SMS Relay app (android/) and parsed by backend/sms_ingest.py, or
pulled from the group Splitwise app. The Gmail and statement halves of the old
import code still live in backend/ingest/ unused — see the README if you want
them back.
"""
import asyncio
import contextlib
import csv
import io
import secrets
from datetime import date, datetime
from typing import List, Optional

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend import (config, db, nav_sync, notification_capture, sms_ingest, splitwise_sync,
                     stock_sync)
from backend.config import PROJECT_ROOT

# How often the loop below wakes to ask whether the daily run is owed. Short
# deliberately: see the note in _splitwise_poll about sleeping across a suspend.
SYNC_TICK_SECONDS = 300


@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """Run the daily Splitwise import while the dashboard is up.

    A pull, not a push: this machine binds to loopback and is reachable only over
    Tailscale, so the app's server has no route back here — see the module
    docstring in backend/splitwise_sync.py.

    Only starts when the import is configured and switched on, which it isn't by
    default. Existing tests build TestClient(app) without a `with`, so lifespan
    never runs under pytest either; the mode check is the second guard.
    """
    tasks = []
    if config.splitwise_sync_mode() == "live" and config.splitwise_api_url():
        tasks.append(asyncio.ensure_future(_splitwise_poll()))
    if config.mf_nav_sync_mode() == "live":
        tasks.append(asyncio.ensure_future(_nav_poll()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def _splitwise_poll() -> None:
    """Wake regularly, import when a scheduled run is owed, never raise.

    Two decisions worth keeping:

    Ticking rather than sleeping until the appointed time. asyncio sleeps on the
    monotonic clock, which macOS pauses while the machine is suspended — a sleep
    aimed at 9pm would come due however long after 9pm the lid stayed shut. A
    short tick compared against `datetime.now()` is immune to that, and costs two
    datetime comparisons when nothing is due.

    The first tick runs immediately, which is the catch-up: the Mac is usually
    asleep at the appointed hour, so opening the dashboard the next day is what
    actually triggers the run that was missed.

    The fetch is blocking, so it goes to a thread: a slow cloud box must not stall
    the event loop serving the dashboard. sync() already swallows its own network
    errors; the bare except here is for everything else, because an import that
    breaks must cost the user his splits, never his dashboard.
    """
    while True:
        try:
            await asyncio.to_thread(_splitwise_sync_if_due)
        except asyncio.CancelledError:
            raise
        except Exception:                               # noqa: BLE001
            pass
        await asyncio.sleep(SYNC_TICK_SECONDS)


async def _nav_poll() -> None:
    """The weekly mutual-fund price refresh, on the same ticking loop as above
    and for the same reasons: compare against the wall clock rather than sleeping
    until Sunday, run immediately on start as the catch-up, never raise."""
    while True:
        try:
            await asyncio.to_thread(_nav_sync_if_due)
        except asyncio.CancelledError:
            raise
        except Exception:                               # noqa: BLE001
            pass
        await asyncio.sleep(SYNC_TICK_SECONDS)


def _nav_sync_if_due() -> Optional[dict]:
    """One tick of the weekly price refresh: funds, then stocks.

    Each has its own last-run stamp, so one failing and being retried never makes
    the other run again, and neither blocks the other.
    """
    conn = db.get_conn()
    try:
        ran = {}
        for name, job in (("funds", nav_sync), ("stocks", stock_sync)):
            due = nav_sync.is_due(
                datetime.now(),
                db.get_state(conn, job.LAST_SYNC_KEY),
                db.get_state(conn, job.LAST_ATTEMPT_KEY),
                config.mf_nav_sync_weekday(),
                config.mf_nav_sync_at(),
            )
            if due:
                ran[name] = job.sync(conn)
        return ran or None
    finally:
        conn.close()


def _splitwise_sync_if_due() -> Optional[dict]:
    """One tick: import if the day's run hasn't happened, otherwise do nothing."""
    conn = db.get_conn()
    try:
        due = splitwise_sync.is_due(
            datetime.now(),
            db.get_state(conn, splitwise_sync.LAST_SYNC_KEY),
            config.splitwise_sync_at(),
        )
        return splitwise_sync.sync(conn) if due else None
    finally:
        conn.close()


app = FastAPI(title="Finance Tracker", lifespan=lifespan)

# Allow the Vite dev server during frontend development.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

db.init_db()

DIRECTIONS = ("credit", "debit")


def _validate(amount: Optional[float], direction: Optional[str], txn_date: Optional[str],
              allow_zero_amount: bool = False) -> None:
    if amount is not None:
        if amount < 0:
            raise HTTPException(400, "amount cannot be negative")
        if amount == 0 and not allow_zero_amount:
            raise HTTPException(400, "amount must be greater than zero")
    if direction is not None and direction not in DIRECTIONS:
        raise HTTPException(400, "direction must be 'credit' or 'debit'")
    if txn_date is not None:
        try:
            date.fromisoformat(txn_date)
        except ValueError:
            raise HTTPException(400, "txn_date must be YYYY-MM-DD")


def _validate_units(quantity: Optional[float], price: Optional[float],
                    category: Optional[str]) -> None:
    """Quantity and price describe units of an investment, so they need an
    investment category and sane numbers. Both are optional."""
    if quantity is None and price is None:
        return
    if quantity is not None and quantity <= 0:
        raise HTTPException(400, "quantity must be greater than zero")
    if price is not None and price < 0:
        raise HTTPException(400, "price cannot be negative")
    if category not in config.investment_categories():
        raise HTTPException(400, "quantity and price only apply to an investment category")


def _validate_split(amount: Optional[float], own_share: Optional[float]) -> None:
    """Check the split half of a transaction.

    `own_share` is allowed to exceed `amount` — that's someone else covering the
    user's share outright, which moves the Splitwise position without any money
    leaving the account. What can't be allowed is a row describing nothing at
    all: no money moved and no share owed.
    """
    if own_share is not None and own_share < 0:
        raise HTTPException(400, "your share cannot be negative")
    if amount == 0 and not own_share:
        raise HTTPException(400, "a zero amount needs a share, or nothing happened")


class TxnCreate(BaseModel):
    amount: float
    direction: str
    txn_date: Optional[str] = None      # defaults to today
    counterparty: Optional[str] = None
    category: Optional[str] = None
    note: Optional[str] = None
    # How much of `amount` was actually the user's. None = all of it.
    own_share: Optional[float] = None
    # The specific fund or stock, for investment categories.
    instrument: Optional[str] = None
    # Shares or fund units bought (sold, on a credit) and the price of one. The
    # amount stays the cash that moved: charges make it differ from quantity * price.
    quantity: Optional[float] = None
    price: Optional[float] = None
    # Remember counterparty -> category so the same merchant auto-fills next time.
    remember: bool = True
    # Supplied by the phone for entries queued while the Mac was unreachable, so a
    # replay is deduplicated rather than creating a second copy.
    client_id: Optional[str] = None


class TxnUpdate(BaseModel):
    txn_date: Optional[str] = None
    amount: Optional[float] = None
    direction: Optional[str] = None
    counterparty: Optional[str] = None
    category: Optional[str] = None
    note: Optional[str] = None
    own_share: Optional[float] = None
    instrument: Optional[str] = None
    quantity: Optional[float] = None
    price: Optional[float] = None
    remember: bool = False
    # Confirming an SMS-imported row the parser wasn't sure about. Until this is
    # false the row is excluded from every balance and every chart.
    needs_review: Optional[bool] = None


class ConfirmBody(BaseModel):
    # The rows the user is looking at. Explicit ids rather than "everything in
    # review" because the transaction list is month-scoped — a server-side "all"
    # would clear rows in months the banner never counted.
    ids: List[int]


class SmsIn(BaseModel):
    body: str
    sender: Optional[str] = None
    # Epoch millis or a timestamp, used as the date when the message has none.
    received_at: Optional[str] = None
    # The phone's own id for the message, so a resend collides with itself.
    sms_id: Optional[str] = None
    # The phone's history backfill: log the message for template tuning and
    # never create a row, whatever sms_ingest_mode says. Also skips the sender
    # filter, so a Canara sender id nobody knew about shows up in the log instead
    # of being dropped unseen.
    capture_only: bool = False
    # "sms" or "rcs" — Canara sends each alert once, as a chat message when it
    # can and an SMS otherwise. Logged so the capture file shows which; the row
    # itself is the same bank alert either way.
    channel: Optional[str] = None


class NotificationIn(BaseModel):
    # Android package that posted it, e.g. com.google.android.apps.nbu.paisa.user.
    package: str
    title: Optional[str] = None
    text: Optional[str] = None
    big_text: Optional[str] = None
    sub_text: Optional[str] = None
    # Epoch millis from the notification itself.
    posted_at: Optional[str] = None
    key: Optional[str] = None


class BalanceBody(BaseModel):
    balance: float
    as_of_date: Optional[str] = None    # defaults to today
    account: str = "bank"               # 'bank' or 'yulife'


class InvestmentValueBody(BaseModel):
    # The investment type — the category the user already picks on the form.
    category: str
    # What it's worth today, from the fund house's or employer's own statement.
    value: float
    as_of_date: Optional[str] = None    # defaults to today
    # A specific fund or stock, or omitted to value the whole category at once.
    instrument: Optional[str] = None


class SplitwiseBody(BaseModel):
    # Positive = owed to you, negative = you owe.
    amount: float


class ConfirmSplitwiseBody(BaseModel):
    # Set once the user has been told that splits still awaiting a ✓ will be
    # stranded behind the new anchor. See the route for why that happens.
    acknowledge_held: bool = False


class RecurringBody(BaseModel):
    id: Optional[int] = None
    label: str
    amount: float
    direction: str
    counterparty: Optional[str] = None
    category: Optional[str] = None
    note: Optional[str] = None
    day_of_month: Optional[int] = None


@app.get("/api/transactions")
def get_transactions(month: Optional[str] = None):
    conn = db.get_conn()
    try:
        return db.list_transactions(conn, month=month)
    finally:
        conn.close()


@app.post("/api/transactions", status_code=201)
def create_transaction(body: TxnCreate):
    txn_date = body.txn_date or date.today().isoformat()
    _validate(body.amount, body.direction, txn_date, allow_zero_amount=True)
    _validate_split(body.amount, body.own_share)
    _validate_units(body.quantity, body.price, (body.category or "").strip() or None)
    if body.client_id is not None and not 1 <= len(body.client_id) <= 100:
        raise HTTPException(400, "client_id must be 1-100 characters")
    conn = db.get_conn()
    try:
        created = db.create_transaction(
            conn,
            {
                "txn_date": txn_date,
                "amount": body.amount,
                "direction": body.direction,
                "counterparty": body.counterparty,
                "category": body.category,
                "note": body.note,
                "own_share": body.own_share,
                "instrument": body.instrument,
                "quantity": body.quantity,
                "price": body.price,
                "client_id": body.client_id,
            },
        )
        if body.remember and body.category and created.get("counterparty"):
            db.upsert_rule(conn, created["counterparty"], body.category)
        elif not body.category and created.get("counterparty"):
            # No category given — let an existing merchant rule fill it in.
            db.apply_rules(conn)
            created = db.update_transaction(conn, created["id"], {})
        # Typed from memory after the bank's SMS already brought it in. A warning,
        # not a refusal: two identical spends in two days are sometimes both real.
        created["possible_duplicate_of"] = sms_ingest.typed_after_sms(conn, created)
        return created
    finally:
        conn.close()


@app.patch("/api/transactions/{txn_id}")
def patch_transaction(txn_id: int, body: TxnUpdate):
    _validate(body.amount, body.direction, body.txn_date, allow_zero_amount=True)
    _validate_split(body.amount, body.own_share)
    fields = body.model_dump(exclude_unset=True, exclude={"remember"})
    conn = db.get_conn()
    try:
        if fields.get("quantity") is not None or fields.get("price") is not None:
            # The category the row will have once this lands: the one sent, else
            # the one it already has.
            stored = conn.execute("SELECT category FROM transactions WHERE id = ?",
                                  (txn_id,)).fetchone()
            _validate_units(fields.get("quantity"), fields.get("price"),
                            fields["category"] if "category" in fields
                            else (stored["category"] if stored else None))
        updated = db.update_transaction(conn, txn_id, fields)
        if not updated:
            raise HTTPException(404, "transaction not found")
        if body.remember and body.category and updated.get("counterparty"):
            db.upsert_rule(conn, updated["counterparty"], body.category)
            db.apply_rules(conn)
        # Renaming the merchant of a row that has no category yet — correcting
        # what a bank message called a shop, before accepting it — lets the
        # sticky rules do their job, exactly as they do for a typed entry.
        elif "counterparty" in fields and not updated.get("category"):
            db.apply_rules(conn)
            updated = db.update_transaction(conn, txn_id, {}) or updated
        return updated
    finally:
        conn.close()


@app.post("/api/transactions/confirm")
def confirm_transactions(body: ConfirmBody):
    """Accept several reviewed rows at once — the review strip's "Accept all"."""
    if len(body.ids) > 500:
        raise HTTPException(400, "too many ids")
    conn = db.get_conn()
    try:
        return {"confirmed": db.confirm_transactions(conn, body.ids)}
    finally:
        conn.close()


@app.delete("/api/transactions/{txn_id}", status_code=204)
def remove_transaction(txn_id: int):
    conn = db.get_conn()
    try:
        if not db.delete_transaction(conn, txn_id):
            raise HTTPException(404, "transaction not found")
    finally:
        conn.close()


@app.post("/api/sms")
def ingest_sms(body: SmsIn, x_finance_token: Optional[str] = Header(default=None)):
    """Take one bank SMS forwarded by the phone.

    The only authenticated route in the app. Everything else relies on Tailscale
    being the boundary, which holds for reads over a private tailnet — but this
    one writes, and the README's `HOST=0.0.0.0 ./run.sh` fallback would otherwise
    expose it to every device on the Wi-Fi.

    Always 200 for a message that simply isn't wanted (wrong sender, an OTP, a
    promo). The phone must not retry those, and a queue that treats them as
    failures would never drain.
    """
    mode = config.sms_ingest_mode()
    if mode == "off":
        raise HTTPException(503, "SMS ingest is off")
    _check_phone_token(x_finance_token)
    if mode not in ("capture", "live"):
        raise HTTPException(500, f"unknown sms_ingest_mode {mode!r}")
    allowed = sms_ingest.sender_allowed(body.sender, config.sms_senders())
    log_extra = {"channel": body.channel} if body.channel else {}
    if body.capture_only:
        mode = "capture"
        log_extra.update({"capture_only": True, "sender_allowed": allowed})
    elif not allowed:
        return {"status": "ignored", "reason": "sender"}

    conn = db.get_conn()
    try:
        return sms_ingest.record(
            conn, body.body, sender=body.sender, received_at=body.received_at,
            sms_id=body.sms_id, mode=mode, log_extra=log_extra or None,
        )
    finally:
        conn.close()


@app.post("/api/notifications/capture")
def capture_notification(body: NotificationIn,
                         x_finance_token: Optional[str] = Header(default=None)):
    """Log a payment-app notification the phone saw. Never creates a transaction.

    Shares the SMS token: it's the same phone app, and a second secret would be
    one more thing to pair. See backend/notification_capture.py for why these are
    only logged.
    """
    _check_phone_token(x_finance_token)
    return notification_capture.record(body.model_dump())


def _check_phone_token(given: Optional[str]) -> None:
    """The phone app's shared secret. Fails closed when none is configured."""
    token = config.sms_ingest_token()
    if not token:
        raise HTTPException(503, "SMS ingest is not configured")
    if not secrets.compare_digest(given or "", token):
        raise HTTPException(403, "bad token")


@app.get("/api/merchants")
def get_merchants():
    """Past merchants for autocomplete and the one-tap chips."""
    conn = db.get_conn()
    try:
        return db.merchant_suggestions(conn)
    finally:
        conn.close()


@app.get("/api/instruments")
def get_instruments():
    """Past fund and stock names, for autocomplete on investment entries."""
    conn = db.get_conn()
    try:
        return db.instrument_suggestions(conn)
    finally:
        conn.close()


@app.get("/api/recurring")
def get_recurring():
    conn = db.get_conn()
    try:
        return db.list_recurring(conn)
    finally:
        conn.close()


@app.post("/api/recurring")
def save_recurring(body: RecurringBody):
    _validate(body.amount, body.direction, None)
    if body.day_of_month is not None and not 1 <= body.day_of_month <= 31:
        raise HTTPException(400, "day_of_month must be between 1 and 31")
    conn = db.get_conn()
    try:
        return db.upsert_recurring(conn, body.model_dump())
    finally:
        conn.close()


@app.delete("/api/recurring/{recurring_id}", status_code=204)
def remove_recurring(recurring_id: int):
    conn = db.get_conn()
    try:
        if not db.delete_recurring(conn, recurring_id):
            raise HTTPException(404, "template not found")
    finally:
        conn.close()


@app.post("/api/balance")
def set_balance(body: BalanceBody):
    """Anchor a pot's balance to its real figure — the bank's, or YuLife's."""
    _validate(None, None, body.as_of_date)
    if body.account not in (db.BANK, db.YULIFE):
        raise HTTPException(400, f"account must be '{db.BANK}' or '{db.YULIFE}'")
    conn = db.get_conn()
    try:
        checkpoint = db.set_balance(conn, body.balance, body.as_of_date, body.account)
        return {"checkpoint": checkpoint,
                "balance": db.current_balance(conn, body.account)}
    finally:
        conn.close()


@app.post("/api/splitwise")
def set_splitwise(body: SplitwiseBody):
    """Mirror the net Splitwise position. Positive = owed to you."""
    conn = db.get_conn()
    try:
        db.set_splitwise(conn, body.amount)
        return {"splitwise": db.current_splitwise(conn), "net_balance": (
            None if db.current_balance(conn) is None
            else db.current_balance(conn) + db.current_splitwise(conn))}
    finally:
        conn.close()


@app.post("/api/splitwise/confirm")
def confirm_splitwise(body: ConfirmSplitwiseBody):
    """Re-anchor at the figure already shown: "I checked, and it still matches".

    The figure is read here rather than taken from the request on purpose. The
    page may have been open since before tonight's import, and anchoring a stale
    figure against a fresh after_txn_id would quietly swallow whatever moved in
    between — the one thing this is supposed not to do.

    The refusal exists because an anchor sets after_txn_id = MAX(id), and the
    position only counts rows *after* that. A split still awaiting its ✓ would
    therefore sit behind the new anchor and never move the figure, however long
    afterwards it's confirmed. That's worth one question before it happens.
    """
    conn = db.get_conn()
    try:
        # The ledger's own list, so this count is by construction the one the
        # Splitwise tab prints under "not counted yet".
        held = len(db.splitwise_ledger(conn)["unconfirmed"])
        if held and not body.acknowledge_held:
            raise HTTPException(409, (
                f"{held} split{'s' if held != 1 else ''} "
                f"{'are' if held != 1 else 'is'} still waiting to be confirmed, and "
                f"{'they are' if held != 1 else 'it is'} not in this figure. Marking it "
                f"checked now leaves {'them' if held != 1 else 'it'} behind the new "
                f"starting point, so confirming "
                f"{'them' if held != 1 else 'it'} later will not move the figure. "
                f"Mark it checked anyway?"))
        position = db.current_splitwise(conn)
        anchor = db.set_splitwise(conn, position)
        return {"splitwise": db.current_splitwise(conn), "anchor": anchor}
    finally:
        conn.close()


class FundSchemeBody(BaseModel):
    instrument: str
    scheme_code: Optional[int] = None     # the public scheme this fund's price comes from
    units: Optional[float] = None         # exact units held, read off the fund app
    units_as_of: Optional[str] = None     # the date those units were true; defaults to today
    clear_units: bool = False             # go back to estimating units from purchases


@app.post("/api/investments/nav-sync")
def sync_fund_prices():
    """Price the mutual funds now, rather than waiting for the weekly run.

    Runs even when the weekly schedule is off — pressing the button is the user
    asking for it. A total failure is a 502 so the UI says so; a partial one
    returns normally with the errors listed.
    """
    conn = db.get_conn()
    try:
        result = nav_sync.sync(conn)
    finally:
        conn.close()
    if result["status"] == "error":
        raise HTTPException(502, "; ".join(result["errors"]) or "price sync failed")
    return result


class StockSymbolBody(BaseModel):
    instrument: str
    symbol: str          # the NSE symbol, e.g. POWERGRID (".NS" is added if left off)


@app.post("/api/investments/stock-sync")
def sync_stock_prices():
    """Price the stocks now, rather than waiting for the weekly run. A total
    failure is a 502 so the UI says so; a partial one returns normally."""
    conn = db.get_conn()
    try:
        result = stock_sync.sync(conn)
    finally:
        conn.close()
    if result["status"] == "error":
        raise HTTPException(502, "; ".join(result["errors"]) or "price sync failed")
    return result


@app.post("/api/investments/symbol")
def set_stock_symbol(body: StockSymbolBody):
    """Pin a stock to its exchange symbol, then re-price it. The symbol is checked
    against a real price first, so a typo is refused instead of saved."""
    instrument = body.instrument.strip()
    symbol = stock_sync.full_symbol(body.symbol)
    if not instrument or not symbol:
        raise HTTPException(400, "instrument and symbol are required")
    conn = db.get_conn()
    try:
        known = conn.execute(
            "SELECT 1 FROM transactions WHERE category = ? AND instrument = ? LIMIT 1",
            (stock_sync.STOCK_CATEGORY, instrument)).fetchone()
        if not known:
            raise HTTPException(404, f"no stock called {instrument!r}")
        try:
            stock_sync.latest_price(stock_sync.fetch("chart", symbol))
        except Exception as exc:                       # noqa: BLE001
            raise HTTPException(400, f"no price found for {symbol}: {exc}")
        stock_sync.save_symbol(conn, instrument, symbol)
        return stock_sync.sync(conn)
    finally:
        conn.close()


@app.post("/api/investments/scheme")
def set_fund_scheme(body: FundSchemeBody):
    """Pin a fund to a price scheme and/or give its exact units, then re-price it."""
    instrument = body.instrument.strip()
    if not instrument:
        raise HTTPException(400, "instrument is required")
    if body.units is not None and body.units < 0:
        raise HTTPException(400, "units cannot be negative")
    _validate(None, None, body.units_as_of)
    conn = db.get_conn()
    try:
        known = conn.execute(
            "SELECT 1 FROM transactions WHERE category = ? AND instrument = ? LIMIT 1",
            (nav_sync.MF_CATEGORY, instrument)).fetchone()
        if not known:
            raise HTTPException(404, f"no mutual fund called {instrument!r}")
        nav_sync.save_scheme(conn, instrument, body.scheme_code, body.units,
                             body.units_as_of, body.clear_units)
        return nav_sync.sync(conn)
    finally:
        conn.close()


@app.post("/api/investments/value")
def set_investment_value(body: InvestmentValueBody):
    """Anchor what an investment type is currently worth.

    Records an observation, not a transaction: no money moved, so this touches
    no balance, no Expenses and no Splitwise position. It only changes what the
    Insights tab reports the corpus as being worth against what went into it.
    """
    _validate(None, None, body.as_of_date)
    category = body.category.strip()
    if not category:
        raise HTTPException(400, "category is required")
    if category not in config.investment_categories():
        raise HTTPException(400, f"{category!r} is not an investment category")
    if body.value < 0:
        raise HTTPException(400, "value cannot be negative")
    instrument = (body.instrument or "").strip() or None
    conn = db.get_conn()
    try:
        db.set_investment_value(conn, category, body.value, body.as_of_date, instrument)
        return {"category": category,
                "instrument": instrument,
                "value": (db.holding_value(conn, category, instrument) if instrument
                          else db.current_investment_value(conn, category))}
    finally:
        conn.close()


@app.get("/api/splitwise/ledger")
def get_splitwise_ledger():
    """Every row that has moved the Splitwise position since it was last anchored.

    Not month-scoped, unlike the transaction list: the position spans months by
    nature, and a debt from July is still owed today.
    """
    conn = db.get_conn()
    try:
        ledger = db.splitwise_ledger(conn)
        # Carried on this payload rather than a GET route of its own: every
        # @app.get is pinned to CACHEABLE_API in sw.js by test_offline_cache, and
        # the tab that shows this already loads the ledger.
        ledger["sync"] = splitwise_sync.status(conn)
        return ledger
    finally:
        conn.close()


@app.post("/api/splitwise/refresh")
def refresh_splitwise():
    """Read the position straight out of the group app, and anchor it here.

    The app knows what everyone is owed; before this, the tracker only knew what
    it had been told by hand plus whatever it had imported since. Now the card
    shows the app's own figure, and the manual `update` is left for the cases
    the app can't answer: a split with someone who isn't in it at all.

    Unreachable is not an error worth shouting about — the figure already on
    screen stays, which is what it was before this existed.
    """
    if not config.splitwise_api_url() or not config.splitwise_user():
        raise HTTPException(503, "No Splitwise app is configured")
    conn = db.get_conn()
    try:
        return splitwise_sync.anchor_from_app(conn)
    except LookupError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:                          # noqa: BLE001
        # Broad on purpose: requests is imported lazily (see splitwise_sync.fetch),
        # so its exception types aren't available to name here
        raise HTTPException(502, f"Could not reach the Splitwise app: {exc}")
    finally:
        conn.close()


@app.get("/api/splitwise/groups")
def get_splitwise_groups():
    """Who a payment can be split with: the Split window's group and people."""
    if not config.splitwise_api_url() or not config.splitwise_user():
        raise HTTPException(503, "No Splitwise app is configured")
    try:
        return splitwise_sync.groups_for_split()
    except LookupError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:                          # noqa: BLE001 — see refresh_splitwise
        raise HTTPException(502, f"Could not reach the Splitwise app: {exc}")


class SplitPerson(BaseModel):
    user_id: int
    amount: Optional[float] = None
    units: Optional[float] = None


class SplitBody(BaseModel):
    group_id: int
    split_type: str = "EQUAL"
    description: Optional[str] = None
    people: List[SplitPerson]


@app.post("/api/transactions/{txn_id}/split")
def split_transaction(txn_id: int, body: SplitBody):
    """Add this payment to the Splitwise app as a split you paid, and make the
    row that expense — so the nightly import updates it instead of duplicating it."""
    if not config.splitwise_api_url() or not config.splitwise_user():
        raise HTTPException(503, "No Splitwise app is configured")
    conn = db.get_conn()
    try:
        return splitwise_sync.create_split(conn, txn_id, {
            "group_id": body.group_id,
            "split_type": body.split_type,
            "description": body.description,
            "people": [p.model_dump() for p in body.people],
        })
    except KeyError:
        raise HTTPException(404, "transaction not found")
    except (splitwise_sync.SplitRefused, splitwise_sync.AppRejected) as exc:
        raise HTTPException(400, str(exc))
    except LookupError as exc:
        raise HTTPException(502, str(exc))
    except Exception as exc:                          # noqa: BLE001 — see refresh_splitwise
        raise HTTPException(502, f"Could not reach the Splitwise app: {exc}")
    finally:
        conn.close()


@app.post("/api/splitwise/sync")
def sync_splitwise():
    """Import splits from the group app now, rather than waiting for the poll.

    Runs even when the mode is "off", as long as a URL and user are configured —
    pressing the button is the user asking for it, and it's how the first import
    gets checked without leaving a timer running.
    """
    if not config.splitwise_api_url() or not config.splitwise_user():
        raise HTTPException(503, "Splitwise import is not configured")
    conn = db.get_conn()
    try:
        result = splitwise_sync.sync(conn)
    finally:
        conn.close()
    if result["status"] == "error":
        raise HTTPException(502, "; ".join(result["errors"]) or "sync failed")
    return result


EXPORT_COLUMNS = ["txn_date", "amount", "own_share", "direction", "counterparty",
                  "category", "instrument", "quantity", "price", "account", "note", "source",
                  "created_at"]


@app.get("/api/export.csv")
def export_csv(month: Optional[str] = None):
    """Every transaction as CSV.

    Written with the csv module rather than joining strings: notes are free text
    and a single comma, quote or newline in one would silently corrupt the file.
    """
    conn = db.get_conn()
    try:
        rows = db.list_transactions(conn, month=month, limit=1_000_000)
    finally:
        conn.close()

    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=EXPORT_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k) for k in EXPORT_COLUMNS})

    stamp = date.today().isoformat()
    suffix = f"-{month}" if month else ""
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="finance-tracker{suffix}-{stamp}.csv"'},
    )


@app.get("/api/categories")
def get_categories():
    conn = db.get_conn()
    try:
        return db.list_categories(conn)
    finally:
        conn.close()


@app.get("/api/stats")
def get_stats(month: Optional[str] = None):
    month = month or date.today().isoformat()[:7]
    conn = db.get_conn()
    try:
        result = db.stats(conn, month)
        result["month"] = month
        return result
    finally:
        conn.close()


# Serve the built frontend (must be mounted after the API routes).
_dist = PROJECT_ROOT / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=str(_dist), html=True), name="frontend")
