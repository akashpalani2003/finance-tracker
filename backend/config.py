import json
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _data_dir():
    """Where this copy of the tracker keeps its database and config.json.

    One person's tracker uses <project>/data. A second person on the same server
    runs the same code as another process, pointed at their own directory by
    FINANCE_DATA_DIR (deploy/finance-user@.service), so the two never share a
    database, a config or a Splitwise identity."""
    override = os.environ.get("FINANCE_DATA_DIR", "").strip()
    return Path(override) if override else PROJECT_ROOT / "data"


DATA_DIR = _data_dir()
DB_PATH = DATA_DIR / "finance.db"
CREDENTIALS_PATH = DATA_DIR / "credentials.json"
TOKEN_PATH = DATA_DIR / "token.json"
LOG_DIR = DATA_DIR / "logs"

# Gmail search query for messages to ingest. The README explains how to set up
# a Gmail filter that applies the "bank-alerts" label to forwarded SMS and
# bank alert emails. Override via data/config.json: {"gmail_query": "..."}
DEFAULT_GMAIL_QUERY = "label:bank-alerts"

# On first ever sync, look back this many days.
INITIAL_LOOKBACK_DAYS = 30

# Subject marker the SMS forwarder adds, used to label a row's source as 'sms'
# rather than 'email'. Purely cosmetic — both are reconciled identically.
DEFAULT_SMS_SUBJECT_MARKER = "[BANKSMS]"

# Merchants pinned to the front of the one-tap chip row, in this order, however
# often they're actually used. Names must match what's stored on transactions so
# a pinned chip carries that merchant's remembered category; a name with no
# history still appears as a chip and simply has nothing to prefill yet.
# Override in data/config.json: {"pinned_merchants": ["SWIGGY", ...]}
DEFAULT_PINNED_MERCHANTS = [
    "SWIGGY",
    "UBER INDIA",
    "SWIGGY INSTAMART",
    "BLINKIT",
    "BIGBASKET",
]

# Categories that move money into an investment rather than spend it. These are
# excluded from every "spending" figure — the Expenses card, the category pie,
# daily spend, monthly bars and top merchants — and reported separately.
# The category IS the investment type, so a breakdown by type falls out of the
# category the user already picks; `instrument` on the row names the specific
# fund or stock within it. "Investments" stays for rows tagged before the split.
# Override in data/config.json: {"investment_categories": ["Investments", "SIP"]}
DEFAULT_INVESTMENT_CATEGORIES = [
    "Investments",
    "PF",
    "Mutual Funds",
    "Stocks",
    "Bonds",
    "NPS",
    "Fixed Deposit",
]

# Money that left the account but is still yours: lent to a friend, or paid on
# someone's behalf and owed back. Like an investment it moves the balance and is
# left out of every spending figure; unlike one, it adds up as "To get back".
# A credit in the same category is the repayment. Only rows dated on or after
# `receivable_since` count this way; earlier ones stay ordinary spending, so a
# history kept before this existed doesn't suddenly change meaning.
# Override in data/config.json: {"receivable_categories": [...],
# "receivable_since": "2026-12-01"}
DEFAULT_RECEIVABLE_CATEGORIES = ["Lending", "Reimbursed"]

# Investment categories that hold countable units (shares, fund units), where the
# add form asks for quantity and price per unit alongside the amount. Not PF, NPS
# or a fixed deposit: those have no unit price to type. Override in
# data/config.json: {"unit_categories": ["Stocks", "Mutual Funds"]}
DEFAULT_UNIT_CATEGORIES = ["Stocks"]

# Categories whose money lives in the YuLife pot rather than the bank account.
# A transaction tagged with one of these is stored with account='yulife': it
# counts toward Income and Expenses like any other, but never moves the bank
# balance. Override in data/config.json: {"yulife_categories": ["YuLife"]}
DEFAULT_YULIFE_CATEGORIES = ["YuLife"]

# Categories whose money is deducted at source and never passes through an
# account we track — an employer's PF contribution, which lands in the PF
# without ever touching the bank. Salary is recorded as the in-hand figure, so
# these must not move the bank balance and must stay out of the monthly cards,
# while still growing the investment corpus. Only *debits* count: a PF
# withdrawal really does land in the bank.
# Override in data/config.json: {"at_source_categories": ["PF", "NPS"]}
DEFAULT_AT_SOURCE_CATEGORIES = ["PF"]

# Categories that mean "settling up", not buying anything: a friend paying you
# back, or you paying them. The money really moves through the bank, and it
# cancels a debt rather than being income or spending — so a transaction tagged
# with one of these is recorded with own_share = 0, which the split model already
# handles. Override in data/config.json: {"settlement_categories": ["Splitwise"]}
DEFAULT_SETTLEMENT_CATEGORIES = ["Splitwise"]

# What POST /api/sms does with a message the phone forwards.
#   "capture" — write it to data/sms_capture.jsonl and create nothing. Start here:
#               the templates in ingest/parser.py were written against guessed
#               Canara wording, and capture builds the corpus to correct them
#               against before anything touches the ledger.
#   "live"    — capture, then create a transaction from it.
#   "off"     — refuse the endpoint.
# Override in data/config.json: {"sms_ingest_mode": "live"}
DEFAULT_SMS_INGEST_MODE = "capture"

# Senders whose messages count as bank alerts, matched on letters and digits
# only, ignoring case, spaces and punctuation. Canara's SMS ids carry a rotating
# operator prefix — AD-CANBNK-S, VM-CANBNK-S — and its chat (RCS) messages come
# from canara_bank_…@rbm.goog, so "CANBNK" covers the first and "Canara Bank" the
# second. See sms_ingest.sender_allowed.
# Override in data/config.json: {"sms_senders": ["CANBNK", "Canara Bank"]}
DEFAULT_SMS_SENDERS = ["CANBNK", "Canara Bank"]

# Hold every SMS-created row in the review strip until it's confirmed by hand,
# not only the ones the parser wasn't sure of. Same idea as
# DEFAULT_SPLITWISE_REVIEW_ALL: the import becomes observable without becoming
# consequential, for the stretch where the phone app is new and untrusted.
# Override in data/config.json: {"sms_review_all": true}
DEFAULT_SMS_REVIEW_ALL = False

# --- Group Splitwise app (backend/splitwise_sync.py) --------------------------
#
# A self-hosted Splitwise clone the user shares with friends. It already knows
# exactly who paid and whose share is whose, which is the one figure the tracker
# stores on a transaction, so the shares can flow straight in.
#
# The Mac binds to loopback and reaches the phone only through Tailscale, and
# `tailscale funnel` is ruled out by design — so the app's server cannot push to
# it. The Mac pulls instead, on a daily schedule — see DEFAULT_SPLITWISE_SYNC_AT.

# Base URL of the app's REST API, e.g. "http://10.0.0.1:5002/api". Empty
# disables the whole feature — fail closed, like sms_ingest_token, so a
# half-finished config can never start reaching out to a host on its own.
DEFAULT_SPLITWISE_API_URL = ""

# Who "you" are in that app: the numeric user id, or a username / display name
# matched case-insensitively against GET /users/.
DEFAULT_SPLITWISE_USER = ""

# "live" polls and imports; "off" does nothing at all. Ships off: the URL and
# the user have to be filled in first, and a wrong user id would import somebody
# else's shares.
DEFAULT_SPLITWISE_SYNC_MODE = "off"

# Local time of day, "HH:MM", the daily import runs at. Group splits are a
# once-a-day thing, not a live feed, so this is a schedule rather than a poll.
#
# The Mac is usually asleep and the dashboard is started by hand, so this time
# will often pass with nothing running. A missed run is picked up the next time
# the dashboard opens — see is_due in splitwise_sync.py. Without that catch-up a
# fixed time would quietly skip whole days.
DEFAULT_SPLITWISE_SYNC_AT = "21:00"

# Mutual-fund prices (NAV) pulled from the public AMFI-backed mfapi.in, turning
# units held into a value without typing it in. Off until switched on; weekly,
# because a fund moves little enough week to week that a Sunday figure (Friday's
# closing NAV) is plenty. Override in data/config.json:
#   {"mf_nav_sync_mode": "live", "mf_nav_sync_day": "sunday", "mf_nav_sync_at": "10:00"}
DEFAULT_MF_NAV_SYNC_MODE = "off"
DEFAULT_MF_NAV_SYNC_DAY = "sunday"
DEFAULT_MF_NAV_SYNC_AT = "10:00"
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]

# Hold every imported row in the review strip until it's confirmed by hand,
# not just the ones that look like a duplicate. needs_review already keeps a row
# out of every balance and chart, so this makes the import observable without
# making it consequential — the setting to use while you're still deciding
# whether to trust it.
DEFAULT_SPLITWISE_REVIEW_ALL = False

# Only groups whose currency matches are imported. A group kept in another
# currency would otherwise land in the ledger as if its numbers were rupees.
DEFAULT_SPLITWISE_CURRENCY = "\u20b9"

# The app's own expense categories, mapped onto tracker categories. Only a
# fallback: a merchant rule the user has already taught wins, exactly as it does
# for a typed entry and for bank SMS. Every target below is in DEFAULT_CATEGORIES.
DEFAULT_SPLITWISE_CATEGORY_MAP = {
    "FOOD": "Food & Dining",
    "UTILITIES": "Bills & Utilities",
    "TRANSPORT": "Transport",
    "ENTERTAINMENT": "Entertainment",
    "SHOPPING": "Shopping",
    "OTHER": "Other",
}


DEFAULT_CATEGORIES = [
    "Food & Dining",
    "Groceries",
    "Transport",
    "Shopping",
    "Bills & Utilities",
    "Entertainment",
    "Health",
    "Rent",
    "Transfers",
    "Splitwise",
    "Salary",
    "Investments",
    "PF",
    "Mutual Funds",
    "Stocks",
    "Bonds",
    "NPS",
    "Fixed Deposit",
    "YuLife",
    "Cash Withdrawal",
    "Lending",
    "Reimbursed",
    "Other",
]


def load_user_config():
    cfg_path = DATA_DIR / "config.json"
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def gmail_query():
    return load_user_config().get("gmail_query", DEFAULT_GMAIL_QUERY)


def sms_subject_marker():
    """Substring the Android forwarder puts in the subject of every forwarded SMS,
    used only to label the row's source. Override in data/config.json."""
    return load_user_config().get("sms_subject_marker", DEFAULT_SMS_SUBJECT_MARKER)


def pinned_merchants():
    return load_user_config().get("pinned_merchants", DEFAULT_PINNED_MERCHANTS)


def investment_categories():
    return load_user_config().get("investment_categories", DEFAULT_INVESTMENT_CATEGORIES)


def receivable_categories():
    """Categories for money owed back to you (see DEFAULT_RECEIVABLE_CATEGORIES)."""
    return load_user_config().get("receivable_categories", DEFAULT_RECEIVABLE_CATEGORIES)


def receivable_since():
    """First date (yyyy-mm-dd) a receivable category counts as owed; None = always."""
    value = load_user_config().get("receivable_since")
    return str(value) if value else None


def yulife_categories():
    """Categories routed to the YuLife pot instead of the bank account."""
    return load_user_config().get("yulife_categories", DEFAULT_YULIFE_CATEGORIES)


def at_source_categories():
    """Categories deducted at source, never passing through a tracked account."""
    return load_user_config().get("at_source_categories", DEFAULT_AT_SOURCE_CATEGORIES)


def settlement_categories():
    """Categories that settle a debt rather than being income or spending."""
    return load_user_config().get("settlement_categories", DEFAULT_SETTLEMENT_CATEGORIES)


def statement_pdf_password():
    """Canara statement PDFs are often password-protected (typically customer ID
    or DOB-based). Set {"statement_pdf_password": "..."} in data/config.json."""
    return load_user_config().get("statement_pdf_password")


def sms_ingest_mode():
    """'capture', 'live' or 'off' — see DEFAULT_SMS_INGEST_MODE."""
    return load_user_config().get("sms_ingest_mode", DEFAULT_SMS_INGEST_MODE)


def sms_ingest_token():
    """Shared secret the phone sends as the X-Finance-Token header.

    Unset disables /api/sms entirely — fail closed, so the endpoint can't be
    reached by accident. Nothing else in this app is authenticated, because
    Tailscale is the boundary; this route is the exception because the
    documented `HOST=0.0.0.0 ./run.sh` fallback would otherwise hand a write
    endpoint to everyone on the Wi-Fi.
    """
    return load_user_config().get("sms_ingest_token")


def sms_senders():
    return load_user_config().get("sms_senders", DEFAULT_SMS_SENDERS)


def sms_review_all():
    """Whether every SMS-created row waits for a ✓ — see DEFAULT_SMS_REVIEW_ALL."""
    return bool(load_user_config().get("sms_review_all", DEFAULT_SMS_REVIEW_ALL))


def splitwise_api_url():
    """Base URL of the group Splitwise app's API. Empty turns the feature off."""
    return (load_user_config().get("splitwise_api_url") or DEFAULT_SPLITWISE_API_URL).rstrip("/")


def splitwise_user():
    """Which user in that app is you — numeric id, username or display name."""
    return load_user_config().get("splitwise_user", DEFAULT_SPLITWISE_USER)


def splitwise_sync_mode():
    """'live' or 'off' — see DEFAULT_SPLITWISE_SYNC_MODE."""
    return load_user_config().get("splitwise_sync_mode", DEFAULT_SPLITWISE_SYNC_MODE)


def splitwise_sync_at():
    """Local "HH:MM" the daily import runs at.

    Falls back to the default on anything unparseable rather than raising: this
    is read from inside the poll loop, and a typo in config.json must not be able
    to stop the dashboard.
    """
    value = str(load_user_config().get("splitwise_sync_at", DEFAULT_SPLITWISE_SYNC_AT))
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
    except ValueError:
        return DEFAULT_SPLITWISE_SYNC_AT
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return DEFAULT_SPLITWISE_SYNC_AT
    return "%02d:%02d" % (hour, minute)


def unit_categories():
    return load_user_config().get("unit_categories", DEFAULT_UNIT_CATEGORIES)


def mf_nav_sync_mode():
    """'live' or 'off' — see DEFAULT_MF_NAV_SYNC_MODE."""
    return load_user_config().get("mf_nav_sync_mode", DEFAULT_MF_NAV_SYNC_MODE)


def mf_nav_sync_weekday():
    """Weekday number (Monday=0) the weekly price refresh runs on.

    Falls back to the default on anything unrecognised, for the same reason as
    splitwise_sync_at: this is read inside the poll loop.
    """
    name = str(load_user_config().get("mf_nav_sync_day", DEFAULT_MF_NAV_SYNC_DAY)).strip().lower()
    if name not in WEEKDAYS:
        name = DEFAULT_MF_NAV_SYNC_DAY
    return WEEKDAYS.index(name)


def mf_nav_sync_at():
    """Local "HH:MM" the weekly price refresh runs at (default on a bad value)."""
    value = str(load_user_config().get("mf_nav_sync_at", DEFAULT_MF_NAV_SYNC_AT))
    try:
        hour, minute = (int(part) for part in value.split(":", 1))
    except ValueError:
        return DEFAULT_MF_NAV_SYNC_AT
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return DEFAULT_MF_NAV_SYNC_AT
    return "%02d:%02d" % (hour, minute)


def splitwise_review_all():
    """Whether every imported row waits for a ✓ — see DEFAULT_SPLITWISE_REVIEW_ALL."""
    return bool(load_user_config().get("splitwise_review_all", DEFAULT_SPLITWISE_REVIEW_ALL))


def splitwise_currency():
    return load_user_config().get("splitwise_currency", DEFAULT_SPLITWISE_CURRENCY)


def splitwise_since():
    """Optional ISO date. Expenses dated on or after it are imported even if they
    predate the floor written on the first run — the one-line way to backfill."""
    return load_user_config().get("splitwise_since")


def splitwise_category_map():
    """App category -> tracker category, used only when no merchant rule matches."""
    configured = load_user_config().get("splitwise_category_map")
    return configured if isinstance(configured, dict) else DEFAULT_SPLITWISE_CATEGORY_MAP
