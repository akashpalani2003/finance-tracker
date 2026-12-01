"""Parser tests against real Canara Bank and DCB Bank alerts.

Every fixture below has the shape of a message the phone actually received,
kept verbatim — spacing, punctuation, the missing space after "UPI:" — with
names, references, account digits, amounts, balances and timestamps replaced
by invented ones. The shape is the part that matters; don't tidy it.

When Canara changes its wording, add the new message here the same way before
touching a template.
"""
import pytest

from backend.ingest.parser import TEMPLATES, dedupe_hash, parse_message, redact

# --- DCB Bank ----------------------------------------------------------------

DCB_DEBIT = (
    "INR 1031.00 debited DCB a/c 1123; to SWIGGY INSTAMART; UPI 617400000072. "
    "Not you? Call 04068157777 or SMS BLOCKUPI 9821878789. Bal INR 84230.15"
)
DCB_DEBIT_TO_VPA = (
    "INR 10.00 debited DCB a/c 1123; to 9000000001@ptyes; UPI 621600000024. "
    "Not you? Call 04068157777 or SMS BLOCKUPI 9821878789. Bal INR 61204.35"
)
DCB_CREDIT = (
    "INR 625.00 credited to your DCB Bank a/c 1123 from UPI ID anandkumar105@oksbi. "
    "UPI ref. 621700000095. Available balance INR 92415.60."
)
DCB_MANDATE = (
    "Your DCB Bank account was debited with Rs. 99.00 on 16-Jun-2026 for Google Play. 653300000008."
)
DCB_MANDATE_NOTICE = (
    "Your DCB Bank a/c no. xx1123 will be debited for INR 99.00 on 16/06/2026 for Google Play."
)
DCB_NOT_TRANSACTIONS = [
    "UPI biometric authentication enabled for DCB Bank a/c **1123. You may make PIN-less UPI "
    "payments. Not you? Pls call 040-68157777 or SMS BLOCKUPI to 9821878789.",
    "Dear customer, you have initiated adding DCB Bank account in okicici UPI app. Not you? "
    "Please contact Customer Care 040-68157777.",
    "Earn attractive interest rate up to 7.75% p.a. on DCB Fixed Deposit. Give DCB Bank a "
    "missed call on 7097299672. T&C apply.",
]

# --- transactions, one per template ------------------------------------------

UPI_DEBIT = (
    "Dear Customer, Acct XXX123 Dr. INR 1,031.00 on 23/06/26 to Amazon India; "
    "UPI: 617400000072; Bal INR 84,230.15.Not you?SMS BLOCKUPI to 9901771222-CanaraBank"
)
# The payee is cut to 12 characters, and sometimes ends in a stray " .".
UPI_DEBIT_TRUNCATED = (
    "Dear Customer, Acct XXX123 Dr. INR 10.00 on 04/08/26 to ANAND KUMAR .; "
    "UPI: 621600000024; Bal INR 92,415.60.Not you?SMS BLOCKUPI to 9901771222-CanaraBank"
)
UPI_CREDIT = (
    "Dear Customer, Acct XXX123 credited with INR 625.00 on 05/08/26 from RAVI KUMAR .K; "
    "UPI:621700000095; Bal INR 1,05,772.40-CanaraBank"
)
# The older debit wording, until late June 2026: a time after the date, no balance.
UPI_PAID = (
    "Rs.100.00 paid thru A/C XX1123 on 16-6-26 17:51:33 to RAVI  KUMAR, "
    "UPI Ref 653300000008. If not done, SMS BLOCKUPI to 9901771222.-Canara Bank"
)
UPI_PAID_TO_VPA = (
    "Rs.182.00 paid thru A/C XX1123 on 21-6-26 01:03:14 to friend77@o, "
    "UPI Ref 617200000007. If not done, SMS BLOCKUPI to 9901771222.-Canara Bank"
)
NEFT_SALARY = (
    "An amount of INR 98,750.00 has been credited to XXX123 on 31/08/2026 towards NEFT "
    "by Sender ACME RESEARCH PAYROLL, IFSC ABCD0000001, Sender A/c XXXX1111, Example Bank, "
    "Mumbai Br, UTR ABCDH00050000087, Total Avail. Bal INR 245310.75- Canara Bank"
)
DEBIT_NO_PAYEE = (
    "An amount of INR 2,450.00 has been DEBITED to your account XXX123 on 16/06/2026. "
    "Total Avail.bal INR 61,204.35.Dial 1930 to report cyber fraud - Canara Bank"
)

# --- real messages that are not transactions ---------------------------------

NOT_TRANSACTIONS = [
    "SECURITY ALERT: You have logged in to Net Banking on 01.07.26 09:15:22. If not you, "
    "to lock IB services, SMS LOCKIBU <USERID> to 7799735705. -Canara Bank",
    "MB Passcode reset successful @Canara ai1 on 12-08-2026 at 18:40:11. If not you, "
    "send SUSPECT to 56161. Helpline 1800 1030.-Canara Bank.",
    "Dear Customer, reset MPIN request @Canara ai1 has been failed due to 12-08-2026 on "
    "18:40:45. If not you, send SUSPECT to 56161. Helpline 1800 1030.-Canara Bank",
    "MPIN changed successfully @Canara ai1 on 12-08-2026 at 18:41:03. If not you, send "
    "SUSPECT to 56161. Helpline 1800 1030.-Canara Bank.",
    "You've entered incorrect login Passcode 1 times @Canara ai1. Please reset using Forgot "
    "Passcode on login screen. If not you, send SUSPECT to 56161.-Canara Bank.",
]

OTP_MESSAGE = "123456 is your OTP for Canara Bank net banking login. Do not share it with anyone."
PROMO = "Get a pre-approved personal loan up to Rs.5,00,000. Apply now! - Canara Bank"
WEIRD_BUT_MONEY = "Txn of INR 750.00 spent using your Canara card ending 1234 on 01/07/2026 at NEW MERCHANT"
UNKNOWN_WITH_AMOUNT = "INR 900.00 something entirely unrecognizable happened 01/07/2026"


def test_upi_debit():
    t = parse_message(UPI_DEBIT)
    assert t.template == "upi_debit"
    assert t.amount == 1031.0
    assert t.direction == "debit"
    assert t.txn_date == "2026-06-23"
    assert t.counterparty == "Amazon India"
    assert t.ref == "617400000072"
    assert t.balance_after == 84230.15          # Indian digit grouping: 84,230.15
    assert t.account_last4 == "123"
    assert not t.needs_review


def test_a_truncated_payee_loses_its_stray_dot():
    t = parse_message(UPI_DEBIT_TRUNCATED)
    assert t.counterparty == "ANAND KUMAR"
    assert t.amount == 10.0


def test_swiggy_insta_is_written_out_as_swiggy_instamart():
    """The name the Splitwise import and the typed rows already use."""
    message = UPI_DEBIT.replace("Amazon India", "SWIGGY INSTA")
    assert parse_message(message).counterparty == "SWIGGY INSTAMART"
    assert parse_message(UPI_DEBIT.replace("Amazon India", "Swiggy Instam")).counterparty == "SWIGGY INSTAMART"


def test_other_swiggy_payees_are_not_instamart():
    """Shorter than the 12-character cut, so the bank didn't truncate them."""
    for payee in ("Swiggy Ltd", "Swiggy", "SWIGGY"):
        assert parse_message(UPI_DEBIT.replace("Amazon India", payee)).counterparty == payee
    assert parse_message(UPI_DEBIT.replace("Amazon India", "Swiggy Limit")).counterparty == "Swiggy Limit"


def test_upi_credit():
    t = parse_message(UPI_CREDIT)
    assert t.template == "upi_credit"
    assert t.amount == 625.0
    assert t.direction == "credit"
    assert t.txn_date == "2026-08-05"
    # The dot inside a name is part of it; only trailing punctuation goes.
    assert t.counterparty == "RAVI KUMAR .K"
    assert t.ref == "621700000095"                # no space after "UPI:"
    assert t.balance_after == 105772.40


def test_the_older_paid_thru_wording():
    t = parse_message(UPI_PAID)
    assert t.template == "upi_paid"
    assert t.amount == 100.0
    assert t.direction == "debit"
    assert t.txn_date == "2026-06-16"            # single-digit month, time after it
    assert t.counterparty == "RAVI KUMAR"         # the double space collapses
    assert t.ref == "653300000008"
    assert t.balance_after is None
    assert t.account_last4 == "1123"


def test_a_payee_vpa_cut_short_is_kept_as_written():
    assert parse_message(UPI_PAID_TO_VPA).counterparty == "friend77@o"


def test_neft_salary():
    t = parse_message(NEFT_SALARY)
    assert t.template == "neft_credit"
    assert t.amount == 98750.0
    assert t.direction == "credit"
    assert t.txn_date == "2026-08-31"
    assert t.counterparty == "ACME RESEARCH PAYROLL"
    assert t.ref == "ABCDH00050000087"
    assert t.balance_after == 245310.75


def test_a_debit_with_no_payee():
    t = parse_message(DEBIT_NO_PAYEE)
    assert t.template == "amount_of"
    assert t.amount == 2450.0
    assert t.direction == "debit"
    assert t.txn_date == "2026-06-16"
    assert t.counterparty is None
    assert t.balance_after == 61204.35


@pytest.mark.parametrize("message, template, amount, direction, payee, ref", [
    (DCB_DEBIT, "dcb_upi_debit", 1031.0, "debit", "SWIGGY INSTAMART", "617400000072"),
    (DCB_DEBIT_TO_VPA, "dcb_upi_debit", 10.0, "debit", "9000000001@ptyes", "621600000024"),
    (DCB_CREDIT, "dcb_upi_credit", 625.0, "credit", "anandkumar105@oksbi", "621700000095"),
])
def test_dcb_upi_alerts_take_the_day_the_phone_got_them(message, template, amount, direction, payee, ref):
    for text in (message, redact(message)):
        t = parse_message(text, fallback_date="2026-06-23")
        assert (t.template, t.amount, t.direction, t.counterparty, t.ref) == (template, amount, direction, payee, ref)
        assert t.txn_date == "2026-06-23"


def test_dcb_scheduled_payment_and_its_notice():
    t = parse_message(DCB_MANDATE, fallback_date="2026-06-30")
    assert (t.template, t.amount, t.direction, t.counterparty) == ("dcb_mandate", 99.0, "debit", "Google Play")
    assert t.txn_date == "2026-06-16"
    assert t.ref == "653300000008"
    # Two days ahead the bank says it *will* debit; counting that would double it.
    assert parse_message(DCB_MANDATE_NOTICE) is None


def test_dcb_notices_are_not_transactions():
    for message in DCB_NOT_TRANSACTIONS:
        assert parse_message(message) is None, message


def test_every_template_has_a_real_message():
    """A template nothing real matches is a guess, and guesses skip review."""
    real = [UPI_DEBIT, UPI_CREDIT, UPI_PAID, NEFT_SALARY, DEBIT_NO_PAYEE,
            DCB_DEBIT, DCB_CREDIT, DCB_MANDATE]
    assert {parse_message(m).template for m in real} == {name for name, _ in TEMPLATES}


# --- redaction ----------------------------------------------------------------
# The phone strips these before sending (android RelayRules.redact, pinned to
# the same samples in RelayRulesTest) and the server strips them again.

REAL_TRANSACTIONS = [UPI_DEBIT, UPI_DEBIT_TRUNCATED, UPI_CREDIT, UPI_PAID, UPI_PAID_TO_VPA,
                     NEFT_SALARY, DEBIT_NO_PAYEE,
                     DCB_DEBIT, DCB_DEBIT_TO_VPA, DCB_CREDIT, DCB_MANDATE]


@pytest.mark.parametrize("message", REAL_TRANSACTIONS)
def test_a_redacted_message_parses_to_the_same_transaction(message):
    before, after = parse_message(message), parse_message(redact(message))
    assert after.template == before.template
    for name in ("txn_date", "amount", "direction", "counterparty", "ref"):
        assert getattr(after, name) == getattr(before, name), name
    assert after.balance_after is None
    assert after.account_last4 is None


@pytest.mark.parametrize("message", REAL_TRANSACTIONS)
def test_redaction_leaves_no_balance_or_account_digits(message):
    redacted = redact(message)
    for balance in ("84,230.15", "92,415.60", "1,05,772.40", "245310.75", "61,204.35",
                    "84230.15", "92415.60", "61204.35"):
        assert balance not in redacted
    for account in ("XXX123", "XX1123", "XXXX1111", "a/c 1123"):
        assert account not in redacted
    assert redact(redacted) == redacted


def test_security_and_passcode_alerts_are_not_transactions():
    for message in NOT_TRANSACTIONS:
        assert parse_message(message) is None, message


def test_otp_skipped():
    assert parse_message(OTP_MESSAGE) is None


def test_promo_skipped():
    assert parse_message(PROMO) is None


def test_fallback_parses_unseen_format():
    t = parse_message(WEIRD_BUT_MONEY)
    assert t.template == "fallback"
    assert t.amount == 750.0
    assert t.direction == "debit"  # via the "spent" keyword
    assert t.txn_date == "2026-07-01"
    assert not t.needs_review


def test_unknown_with_amount_goes_to_review():
    t = parse_message(UNKNOWN_WITH_AMOUNT)
    assert t is not None
    assert t.needs_review
    assert t.template == "unparsed"


def test_fallback_uses_the_received_date_when_missing():
    t = parse_message("Rs.100.00 debited from a/c XXX1234 towards something", fallback_date="2026-07-02")
    assert t.txn_date == "2026-07-02"
    assert t.amount == 100.0


def test_dedupe_hash_ignores_whitespace_and_case():
    a = dedupe_hash("An amount of INR 250.00  has been DEBITED")
    b = dedupe_hash("an amount of inr 250.00 has been debited")
    assert a == b


def test_email_wrapper_still_parses():
    wrapped = f"From: CP-CANBNK\nReceived: 01/07/2026 14:02\n\n{UPI_DEBIT}\n\n--\nForwarded by SMS Forwarder"
    t = parse_message(wrapped)
    assert t.amount == 1031.0
    assert t.direction == "debit"


def test_the_demo_data_still_parses():
    """seed_demo builds its rows by parsing generated messages and asserts none
    need review — so a template change can quietly break the demo."""
    from backend.seed_demo import generate

    for message in generate(days=40):
        parsed = parse_message(message)
        assert parsed and not parsed.needs_review, message
