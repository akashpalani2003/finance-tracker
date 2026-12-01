"""Parse bank transaction alerts: Canara Bank, and DCB Bank.

Canara wording varies by channel (UPI, NEFT, IMPS, ATM) and has changed over the
years, so parsing is template-based: each template is a named-group regex tried in
order, followed by a permissive fallback. Messages that clearly aren't transactions
(OTPs, promos) are skipped outright; messages that look transactional but don't
parse are kept with needs_review=1 so they surface in the dashboard instead of
being silently dropped.

Every template below was written against real messages — 52 of them captured from
the phone over four months. The example above each template is one of those, with
the account, names, references and balances replaced. The first version guessed
the wording and matched 5 of those 52; the guessed templates that never matched a
real message were deleted rather than kept "just in case", because a template that
matches confidently is exactly what lets a row skip review. Wording nobody has seen
yet belongs in the fallback, where it waits for a ✓.
"""
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Optional

AMOUNT = r"(?:INR|Rs\.?|₹)\s*(?P<amount>\d[\d,]*(?:\.\d{1,2})?)"
DATE = r"(?P<date>\d{1,2}[-/]\d{1,2}[-/]\d{2,4}|\d{1,2}[-/ ]?[A-Za-z]{3}[-/ ]?\d{2,4})"
ACCOUNT = r"(?:a/c|acct|account)\s*(?:no\.?\s*)?(?P<account>[Xx\*]*\d{3,6}|[Xx\*]{4,})"
# Canara always masks the account (XXX123, XX1123), so requiring the mask stops a
# bare number elsewhere in a message being read as one. The all-mask form
# (XXX***) is what redact() leaves behind.
MASKED_ACCOUNT = r"(?P<account>[Xx\*]+\d{3,6}|[Xx\*]{4,})"
UPI_REF = r"(?P<ref>\d{6,})"
# DCB writes the last four digits bare ("a/c 1123"); redact() turns them to ****.
DCB_ACCOUNT = r"(?P<account>[Xx\*]*\d{3,6}|\*{3,6})"

SKIP_PATTERNS = [
    re.compile(p, re.IGNORECASE)
    for p in [
        r"\bOTP\b",
        r"one\s*time\s*password",
        r"\bwill be debited\b",          # e-mandate / AutoPay pre-debit notices
        r"\bAutoPay\b",
        r"has requested money",
        r"\bEMI\s+due\b",
        r"\bapply\s+now\b",              # promos
        r"login attempt",
    ]
]

TEMPLATES = [
    # The everyday UPI debit, from July 2026 on:
    # "Dear Customer, Acct XXX123 Dr. INR 1,031.00 on 23/06/26 to ANAND KUMAR;
    #  UPI: 617400000072; Bal INR 84,230.15.Not you?SMS BLOCKUPI to 9901771222-CanaraBank"
    # The payee is cut to 12 characters in most of them ("SWIGGY INSTA").
    (
        "upi_debit",
        re.compile(
            rf"\bAcct\s+{MASKED_ACCOUNT}\s+(?P<direction>Dr)\.?\s+{AMOUNT}\s+on\s+{DATE}"
            rf"\s+to\s+(?P<counterparty>[^;]+?)\s*;\s*UPI\s*:\s*{UPI_REF}",
            re.IGNORECASE,
        ),
    ),
    # Its credit twin — note no space after "UPI:":
    # "Dear Customer, Acct XXX123 credited with INR 625.00 on 05/08/26 from
    #  RAVI KUMAR .K; UPI:621700000095; Bal INR 1,05,772.40-CanaraBank"
    (
        "upi_credit",
        re.compile(
            rf"\bAcct\s+{MASKED_ACCOUNT}\s+(?P<direction>credited)\s+with\s+{AMOUNT}\s+on\s+{DATE}"
            rf"\s+from\s+(?P<counterparty>[^;]+?)\s*;\s*UPI\s*:\s*{UPI_REF}",
            re.IGNORECASE,
        ),
    ),
    # The older UPI debit, seen until late June 2026, with a time after the date:
    # "Rs.100.00 paid thru A/C XX1123 on 16-6-26 17:51:33 to RAVI  KUMAR,
    #  UPI Ref 653300000008. If not done, SMS BLOCKUPI to 9901771222.-Canara Bank"
    (
        "upi_paid",
        re.compile(
            rf"{AMOUNT}\s+(?P<direction>paid)\s+thru\s+A/C\s+{MASKED_ACCOUNT}\s+on\s+{DATE}"
            rf"(?:\s+\d{{1,2}}:\d{{2}}(?::\d{{2}})?)?\s+to\s+(?P<counterparty>.+?)\s*,\s*UPI\s+Ref\s+{UPI_REF}",
            re.IGNORECASE,
        ),
    ),
    # Money in by NEFT — salary arrives this way:
    # "An amount of INR 98,750.00 has been credited to XXX123 on 31/08/2026 towards
    #  NEFT by Sender ACME RESEARCH PAYROLL, IFSC ABCD0000001, Sender A/c XXXX1111, Example
    #  Bank, Mumbai Br, UTR ABCDH00050000087, Total Avail. Bal INR 245310.75- Canara Bank"
    (
        "neft_credit",
        re.compile(
            rf"an amount of {AMOUNT}\s+has been\s+(?P<direction>credited)\s+to\s+(?:your\s+account\s+)?"
            rf"{MASKED_ACCOUNT}\s+on\s+{DATE}\s+towards\s+NEFT\s+by\s+Sender\s+(?P<counterparty>[^,]+?)\s*,"
            rf".*?\bUTR\s+(?P<ref>\w{{6,}})",
            re.IGNORECASE,
        ),
    ),
    # A debit that names no payee at all — likely a card or mandate:
    # "An amount of INR 2,450.00 has been DEBITED to your account XXX123 on
    #  16/06/2026. Total Avail.bal INR 61,204.35.Dial 1930 to report cyber fraud - Canara Bank"
    # The optional "towards UPI/DR/<ref>/<payee>" is the demo data's wording.
    (
        "amount_of",
        re.compile(
            rf"an amount of {AMOUNT}\s+(?:has been|is|was|stands)\s+(?P<direction>debited|credited)"
            rf"\s+(?:to|from|in)\s+(?:your\s+)?(?:(?:a/c|acct|account)\s*(?:no\.?\s*)?)?{MASKED_ACCOUNT}\s+on\s+{DATE}"
            rf"(?:\s+towards\s+(?P<towards>[^.\n]+?))?(?:\s*[.,\n]|\s+Total|\s+Avl|\s*-\s*Canara|$)",
            re.IGNORECASE,
        ),
    ),
    # DCB Bank, written against real messages from December 2026. Its two UPI
    # alerts carry no date, so the day the phone received them is used.
    # "INR 1031.00 debited DCB a/c 1123; to SWIGGY INSTAMART; UPI 617400000072.
    #  Not you? Call 04068157777 or SMS BLOCKUPI 9821878789. Bal INR 84230.15"
    (
        "dcb_upi_debit",
        re.compile(
            rf"{AMOUNT}\s+(?P<direction>debited)\s+DCB\s+a/c\s+{DCB_ACCOUNT}\s*;"
            rf"\s*to\s+(?P<counterparty>[^;]+?)\s*;\s*UPI\s+{UPI_REF}",
            re.IGNORECASE,
        ),
    ),
    # "INR 625.00 credited to your DCB Bank a/c 1123 from UPI ID anandkumar105@oksbi.
    #  UPI ref. 621700000095. Available balance INR 92415.60."
    (
        "dcb_upi_credit",
        re.compile(
            rf"{AMOUNT}\s+(?P<direction>credited)\s+to\s+your\s+DCB\s+Bank\s+a/c\s+{DCB_ACCOUNT}"
            rf"\s+from\s+UPI\s+ID\s+(?P<counterparty>\S+?)\.?\s+UPI\s+ref\.?\s*{UPI_REF}",
            re.IGNORECASE,
        ),
    ),
    # A scheduled (mandate) payment. Its "will be debited" notice two days before
    # is skipped above.
    # "Your DCB Bank account was debited with Rs. 99.00 on 16-Jun-2026 for Google Play. 653300000008."
    (
        "dcb_mandate",
        re.compile(
            rf"Your\s+DCB\s+Bank\s+account\s+was\s+(?P<direction>debited)\s+with\s+{AMOUNT}"
            rf"\s+on\s+{DATE}\s+for\s+(?P<counterparty>.+?)\s*\.\s*{UPI_REF}",
            re.IGNORECASE,
        ),
    ),
]

# Permissive fallback: any amount + a direction keyword somewhere in the text.
FALLBACK_AMOUNT = re.compile(AMOUNT, re.IGNORECASE)
FALLBACK_DIRECTION = re.compile(
    r"\b(?P<direction>debited|credited|withdrawn|deposited|spent|received|paid)\b", re.IGNORECASE
)
FALLBACK_DATE = re.compile(DATE, re.IGNORECASE)
FALLBACK_ACCOUNT = re.compile(ACCOUNT, re.IGNORECASE)

# "Total Avail.bal INR 61,204.35", "Total Avail. Bal INR 245310.75", and the UPI
# messages' bare "Bal INR 84,230.15".
BALANCE_RE = re.compile(
    r"(?:Total\s+)?(?:Avail(?:able)?\.?\s*)?\bbal(?:ance)?\.?\s*(?:is\s+)?(?:INR|Rs\.?|₹)\s*(?P<balance>\d[\d,]*(?:\.\d{1,2})?)",
    re.IGNORECASE,
)
# What redact() removes: the balance in any wording seen so far, colon or not, and
# the digits of every masked account — the sender's too, in NEFT credits.
REDACT_BALANCE_RE = re.compile(
    r"(?:Total\s+)?(?:Avail(?:able)?|Avl)?\.?\s*\bbal(?:ance)?\.?\s*(?:is\s+)?:?\s*"
    r"(?:INR|Rs\.?|₹)\s*\d[\d,]*(?:\.\d{1,2})?",
    re.IGNORECASE,
)
REDACT_ACCOUNT_RE = re.compile(r"(?<![A-Za-z0-9*])([Xx*]{2,})(\d{3,6})(?!\d)")
# Digits written with no mask at all, as DCB does: "a/c 1123".
REDACT_BARE_ACCOUNT_RE = re.compile(r"(?<![A-Za-z])(a/c\s+(?:no\.?\s*)?)(\d{3,6})(?!\d)", re.IGNORECASE)
REF_RE = re.compile(r"(?:UPI\s*|IMPS\s*|NEFT\s*)?\bref(?:erence)?\s*(?:no|num|number)?\.?\s*:?\s*(?P<ref>\w{6,22})", re.IGNORECASE)
VPA_RE = re.compile(r"\b(?P<vpa>[\w.\-]{2,}@[A-Za-z]\w{1,15})\b")
ATM_RE = re.compile(r"\bat\s+(?P<atm>[A-Z][\w &.\-]{2,40}?ATM)\b", re.IGNORECASE)

DIRECTION_MAP = {
    "debited": "debit", "withdrawn": "debit", "spent": "debit", "paid": "debit", "dr": "debit",
    "credited": "credit", "deposited": "credit", "received": "credit",
}

DATE_FORMATS = [
    "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y",
    "%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%d%b%Y", "%d/%b/%Y",
]


@dataclass
class ParsedTxn:
    txn_date: Optional[str] = None       # ISO yyyy-mm-dd
    amount: Optional[float] = None
    direction: Optional[str] = None      # 'credit' | 'debit'
    counterparty: Optional[str] = None
    account_last4: Optional[str] = None
    balance_after: Optional[float] = None
    ref: Optional[str] = None
    template: str = ""
    needs_review: bool = False
    raw_text: str = field(default="", repr=False)


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def redact(text: str) -> str:
    """The message minus what the tracker has no use for: the balance, and the
    digits of every masked account.

    The phone does this before a message leaves it (RelayRules.redact in the
    Android app); sms_ingest does it again on arrival, so a relay that predates
    the rule still can't leave a balance on a public server. Both copies are
    pinned to the same samples by the tests. Idempotent.
    """
    text = REDACT_BALANCE_RE.sub(" Bal ****", text)
    text = REDACT_ACCOUNT_RE.sub(lambda m: m.group(1) + "*" * len(m.group(2)), text)
    text = REDACT_BARE_ACCOUNT_RE.sub(lambda m: m.group(1) + "*" * len(m.group(2)), text)
    return normalize(text)


def dedupe_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).lower().encode("utf-8")).hexdigest()


def parse_amount(s: str) -> float:
    return float(s.replace(",", ""))


def parse_date(s: str) -> Optional[str]:
    s = s.strip()
    for fmt in DATE_FORMATS:
        try:
            d = datetime.strptime(s, fmt).date()
            # Two-digit years: strptime maps 26 -> 2026 already (69 pivot); sanity-check range.
            if date(2000, 1, 1) <= d <= date(2100, 1, 1):
                return d.isoformat()
        except ValueError:
            continue
    return None


def _counterparty_from_towards(towards: str) -> Optional[str]:
    """Extract a readable name from strings like 'UPI/DR/551912345678/ZOMATO'
    or 'NEFT/N182260123456789/ACME CORP PVT LTD' or 'merchant@okaxis'."""
    towards = towards.strip().rstrip(".,-")
    if not towards:
        return None
    vpa = VPA_RE.search(towards)
    if "/" in towards:
        parts = [p.strip() for p in towards.split("/") if p.strip()]
        # Drop channel/direction/reference-looking segments; the first name-like
        # segment is the payee (later ones are bank handles / remarks, e.g.
        # "UPI/DR/551912345678/ZOMATO LTD/okaxis/food order").
        name_parts = [
            p for p in parts
            # Channel/scheme codes that prefix Indian bank narrations. Anything
            # matching one of these is plumbing, not the payee.
            if not re.fullmatch(
                r"(UPI|NEFT|IMPS|RTGS|POS|DR|CR|P2A|P2M|MB|IB|CMS|ATM|CASH|WDL|CASH WDL"
                r"|INB|BIL|BPAY|TPT|ACH|NACH|ECS|EMI|CHQ|CLG|INF|MMT|ATW|NWD|EAW"
                r"|ONL|PUR|TFR|VPS|MOB|SI)",
                p, re.IGNORECASE,
            )
            and not re.fullmatch(r"[A-Z]?[\d\- ]{6,}", p)
            and len(re.sub(r"[^A-Za-z@]", "", p)) >= 3
        ]
        if name_parts:
            return name_parts[0][:80]
    if vpa:
        return vpa.group("vpa")
    return towards[:80] if len(towards) >= 3 else None


# Canara cuts payee names to 12 characters — "SWIGGY INSTA". A payee that is the
# start of one of these names, at that length or longer, is written out in full,
# so a bank SMS lands under the same merchant as the Splitwise import and the
# rows he typed. Add a name here when another truncation shows up.
FULL_MERCHANT_NAMES = ["SWIGGY INSTAMART"]
PAYEE_CUT_AT = 12


def full_merchant_name(name: str) -> str:
    """ "SWIGGY INSTA" -> "SWIGGY INSTAMART"; anything else unchanged.

    Twelve characters is the floor because a shorter payee wasn't cut — plain
    "Swiggy" is Swiggy, not Instamart. A prefix of two known names is left alone
    rather than guessed.
    """
    if len(name) < PAYEE_CUT_AT:
        return name
    matches = [full for full in FULL_MERCHANT_NAMES if full.upper().startswith(name.upper())]
    return matches[0] if len(matches) == 1 else name


def clean_name(name: str) -> Optional[str]:
    """A payee as the bank wrote it, minus stray trailing punctuation, and in
    full where Canara truncated a merchant we know.

    "ANAND KUMAR ." loses its dot; "RAVI KUMAR .K" keeps it, because there it's part
    of the name. Case is otherwise left alone: merchant rules match
    case-insensitively.
    """
    name = normalize(name).rstrip(" .,;-")
    return full_merchant_name(name)[:80] if len(name) >= 2 else None


def extract_counterparty(text: str, towards: Optional[str]) -> Optional[str]:
    if towards:
        cp = _counterparty_from_towards(towards)
        if cp:
            return cp
    vpa = VPA_RE.search(text)
    if vpa:
        return vpa.group("vpa")
    atm = ATM_RE.search(text)
    if atm:
        return atm.group("atm")
    return None


def should_skip(text: str) -> bool:
    return any(p.search(text) for p in SKIP_PATTERNS)


def parse_message(text: str, fallback_date: Optional[str] = None) -> Optional[ParsedTxn]:
    """Returns a ParsedTxn, or None if the message should be ignored entirely.

    fallback_date: ISO date to use when the message itself has no parseable date
    (typically the email's received date).
    """
    text = normalize(text)
    if not text or should_skip(text):
        return None

    balance_m = BALANCE_RE.search(text)
    balance = parse_amount(balance_m.group("balance")) if balance_m else None
    ref_m = REF_RE.search(text)
    ref = ref_m.group("ref") if ref_m else None

    for name, pattern in TEMPLATES:
        m = pattern.search(text)
        if not m:
            continue
        groups = m.groupdict()
        # Templates that know where the payee and reference sit capture them
        # directly; the rest dig them out of a "towards" narration.
        counterparty = (clean_name(groups["counterparty"]) if groups.get("counterparty")
                        else extract_counterparty(text, groups.get("towards")))
        return ParsedTxn(
            txn_date=(parse_date(groups["date"]) if groups.get("date") else None) or fallback_date,
            amount=parse_amount(groups["amount"]),
            direction=DIRECTION_MAP[groups["direction"].lower()],
            counterparty=counterparty,
            account_last4=(groups.get("account") or "").lstrip("Xx*")[-4:] or None,
            balance_after=balance,
            ref=groups.get("ref") or ref,
            template=name,
            raw_text=text,
        )

    # Fallback: amount + direction keyword anywhere.
    amount_m = FALLBACK_AMOUNT.search(text)
    if not amount_m:
        return None  # no money amount at all -> not a transaction alert
    direction_m = FALLBACK_DIRECTION.search(text)
    if direction_m:
        date_m = FALLBACK_DATE.search(text)
        account_m = FALLBACK_ACCOUNT.search(text)
        return ParsedTxn(
            txn_date=(parse_date(date_m.group("date")) if date_m else None) or fallback_date,
            amount=parse_amount(amount_m.group("amount")),
            direction=DIRECTION_MAP[direction_m.group("direction").lower()],
            counterparty=extract_counterparty(text, None),
            account_last4=(account_m.group("account").lstrip("Xx*")[-4:] if account_m else None),
            balance_after=balance,
            ref=ref,
            template="fallback",
            raw_text=text,
        )

    # Has an amount but we can't tell what happened — keep for manual review.
    return ParsedTxn(needs_review=True, template="unparsed", raw_text=text)
