"""Seed realistic demo data so the dashboard can be explored before real syncs.

Rows are generated in bank-alert wording and pushed through the alert parser
purely as a convenient way to produce realistic dates, amounts and merchants;
they are stored as ordinary manual entries, which is the only kind the app has.

    python -m backend.seed_demo           # insert ~3 months of demo transactions
    python -m backend.seed_demo --clear   # remove them again
"""
import random
import sys
from datetime import date, timedelta

from backend import db
from backend.ingest.parser import parse_message

# (upi_name, typical amount range, weekly frequency)
MERCHANTS = [
    ("ZOMATO", (150, 600), 3),
    ("SWIGGY", (150, 550), 2),
    ("AMAZON PAY", (300, 2500), 1),
    ("BIGBASKET", (400, 1800), 1),
    ("UBER INDIA", (80, 450), 3),
    ("BLINKIT", (100, 700), 2),
    ("APOLLO PHARMACY", (150, 900), 0.5),
    ("BOOKMYSHOW", (300, 900), 0.5),
]

# Every demo row carries this account so --clear can find them all again.
DEMO_ACCOUNT = "4321"
RULES = [
    ("ZOMATO", "Food & Dining"),
    ("SWIGGY", "Food & Dining"),
    ("BIGBASKET", "Groceries"),
    ("BLINKIT", "Groceries"),
    ("UBER", "Transport"),
    ("JIO", "Bills & Utilities"),
    ("ELECTRICITY", "Bills & Utilities"),
    ("ACME CORP", "Salary"),
    ("landlord@okhdfcbank", "Rent"),
    ("ATM", "Cash Withdrawal"),
    ("APOLLO", "Health"),
    ("BOOKMYSHOW", "Entertainment"),
]


def sms(amount, direction, d, towards, balance):
    return (
        f"An amount of INR {amount:,.2f} has been {direction} to your account XXX{DEMO_ACCOUNT} "
        f"on {d.strftime('%d/%m/%Y')} towards {towards}. "
        f"Total Avail.bal INR {balance:,.2f} - Canara Bank"
    )


def generate(days=90):
    rng = random.Random(42)
    ref = 551900000000
    balance = 61_500.00
    today = date.today()
    messages = []

    def add(amount, direction, d, towards):
        nonlocal balance, ref
        ref += rng.randint(2, 99)
        balance += amount if direction == "CREDITED" else -amount
        messages.append(sms(amount, direction, d, f"{towards}/{ref}" if "/" not in towards else towards.replace("REF", str(ref)), balance))

    for offset in range(days, -1, -1):
        d = today - timedelta(days=offset)
        if d.day == 1:  # salary
            add(85_000.00, "CREDITED", d, "NEFT/CMS/REF/ACME CORP PVT LTD")
        if d.day == 2:  # rent
            add(18_000.00, "DEBITED", d, "UPI/DR/REF/landlord@okhdfcbank")
        if d.day == 5:  # electricity
            add(round(rng.uniform(800, 1600), 2), "DEBITED", d, "UPI/DR/REF/STATE ELECTRICITY BOARD")
        if d.day == 10:  # mobile recharge
            add(419.00, "DEBITED", d, "UPI/DR/REF/JIO RECHARGE")
        if d.day == 15:  # ATM
            add(float(rng.choice([2000, 3000, 5000])), "DEBITED", d, "ATM/CASH WDL/REF/CANARA BANK MAIN BRANCH ATM")
        for name, (lo, hi), freq in MERCHANTS:
            if rng.random() < freq / 7:
                add(round(rng.uniform(lo, hi), 2), "DEBITED", d, f"UPI/DR/REF/{name}")

    return messages


def extras(days=90):
    """Rows with no bank-alert equivalent, built directly rather than parsed.

    Splits, named holdings and the YuLife pot never appear in an SMS, so there's
    nothing to parse — but the demo is useless for exploring those features if it
    doesn't contain any.
    """
    rng = random.Random(7)
    start = date.today()
    rows = []

    def add(**row):
        rows.append({"counterparty": None, "category": None, "instrument": None,
                     "own_share": None, "note": None, "direction": "debit", **row})

    for offset in range(days, -1, -1):
        d = (start - timedelta(days=offset)).isoformat()
        day = (start - timedelta(days=offset)).day
        weekday = (start - timedelta(days=offset)).weekday()

        if day == 1:                       # payday: SIP, PF and the YuLife award
            add(txn_date=d, amount=7200.0, counterparty="EPFO", category="PF")
            add(txn_date=d, amount=float(rng.randint(400, 900)), direction="credit",
                counterparty="YULIFE", category="YuLife", note="wellness reward")
        if day == 3:
            add(txn_date=d, amount=10000.0, counterparty="ZERODHA COIN",
                category="Mutual Funds", instrument="Parag Parikh Flexi Cap")
        if day == 12:
            add(txn_date=d, amount=float(rng.choice([5000, 8000])), counterparty="ZERODHA",
                category="Stocks", instrument=rng.choice(["INFY", "HDFCBANK", "TATAMOTORS"]))
        if day == 20:
            add(txn_date=d, amount=350.0, counterparty="AMAZON VOUCHER",
                category="YuLife", note="spent YuLife credit")
        if weekday == 5:                   # Saturday dinner, split three ways
            total = float(rng.randint(1200, 3600))
            add(txn_date=d, amount=total, own_share=round(total / 3, 2),
                counterparty=rng.choice(["THE BISTRO", "CORNER CAFE", "THE TAP ROOM"]),
                category="Food & Dining", note="split with the flat")
        if weekday == 2 and rng.random() < 0.4:   # someone settles up midweek
            add(txn_date=d, amount=float(rng.randint(600, 2000)), direction="credit",
                own_share=0.0, counterparty="SPLIT SETTLE", category="Transfers",
                note="paid back")

    return rows


def seed():
    conn = db.get_conn()
    db.init_db(conn)
    inserted = 0

    for text in generate():
        parsed = parse_message(text)
        assert parsed and not parsed.needs_review, f"demo message failed to parse: {text}"
        created = db.create_transaction(
            conn,
            {
                "txn_date": parsed.txn_date,
                "amount": parsed.amount,
                "direction": parsed.direction,
                "counterparty": parsed.counterparty,
            },
        )
        # create_transaction doesn't take account_last4; --clear finds rows by it.
        conn.execute(
            "UPDATE transactions SET account_last4 = ? WHERE id = ?",
            (DEMO_ACCOUNT, created["id"]),
        )
        inserted += 1

    for row in extras():
        created = db.create_transaction(conn, row)
        conn.execute(
            "UPDATE transactions SET account_last4 = ? WHERE id = ?",
            (DEMO_ACCOUNT, created["id"]),
        )
        inserted += 1
    conn.commit()

    for pattern, category in RULES:
        db.upsert_rule(conn, pattern, category)
    categorized = db.apply_rules(conn)

    for template in (
        {"label": "Rent", "amount": 18000.0, "direction": "debit",
         "counterparty": "landlord@okhdfcbank", "category": "Rent", "day_of_month": 2},
        {"label": "Salary", "amount": 85000.0, "direction": "credit",
         "counterparty": "ACME CORP PVT LTD", "category": "Salary", "day_of_month": 1},
    ):
        db.upsert_recurring(conn, template)

    conn.close()
    print(f"Seeded {inserted} demo transactions ({categorized} auto-categorized) "
          f"and 2 recurring templates, including split dinners, named holdings and "
          f"a YuLife pot.\n"
          f"AMAZON PAY left uncategorized on purpose — try tagging it in the UI.")


def clear():
    conn = db.get_conn()
    db.init_db(conn)
    # Every seeded row is stamped with DEMO_ACCOUNT above, which is the only safe
    # way to find them. This used to also delete source IN ('demo','sms','statement')
    # to catch rows from older seeders — but 'sms' is now real imported data, and
    # --clear promises to remove the demo and keep everything the user recorded.
    cur = conn.execute(
        "DELETE FROM transactions WHERE account_last4 = ?",
        (DEMO_ACCOUNT,),
    )
    conn.execute("DELETE FROM statement_periods WHERE source_ref LIKE 'demo:%'")
    conn.execute("DELETE FROM recurring WHERE label IN ('Rent', 'Salary')")
    conn.commit()
    conn.close()
    print(f"Removed {cur.rowcount} demo transactions.")


if __name__ == "__main__":
    clear() if "--clear" in sys.argv else seed()
