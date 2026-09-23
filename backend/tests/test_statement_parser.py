"""Statement parser tests using plausible Canara e-statement layouts.

When the real daily statement arrives, add its exact rows/format here (redact
account numbers) and adjust COLUMN_PATTERNS / extractors until green.
"""
import io

import pytest

from backend.ingest import statement_parser as sp
from backend.ingest.parser import dedupe_hash

CSV_STATEMENT = """Account Statement,,,,,
Account No: XXXX1234,,,,,
Txn Date,Value Date,Cheque No,Description,Debit,Credit,Balance
01-07-2026,01-07-2026,,UPI/DR/551912345678/ZOMATO LTD/okaxis,250.00,,12345.67
01-07-2026,01-07-2026,,NEFT/N182261234567890/ACME CORP PVT LTD,,"50,000.00","62,345.67"
02-07-2026,02-07-2026,,UPI/DR/551912345680/landlord@okhdfcbank,"18,000.00",,"44,345.67"
,,,TOTAL,"18,250.00","50,000.00",
"""


def test_csv_statement():
    txns = sp.from_csv_bytes(CSV_STATEMENT.encode())
    assert len(txns) == 3  # preamble and TOTAL rows skipped
    debit, credit, rent = txns
    assert debit["txn_date"] == "2026-07-01"
    assert debit["amount"] == 250.0
    assert debit["direction"] == "debit"
    assert debit["counterparty"] == "ZOMATO LTD"
    assert debit["balance_after"] == 12345.67
    assert credit["direction"] == "credit"
    assert credit["amount"] == 50000.0
    assert credit["counterparty"] == "ACME CORP PVT LTD"
    assert rent["counterparty"] == "landlord@okhdfcbank"
    assert not any(t["needs_review"] for t in txns)


def test_html_statement():
    html = """
    <html><body><p>Dear Customer, your account statement:</p>
    <table>
      <tr><th>Date</th><th>Particulars</th><th>Withdrawal</th><th>Deposit</th><th>Balance</th></tr>
      <tr><td>01/07/2026</td><td>UPI/DR/551912345678/SWIGGY</td><td>320.00</td><td>-</td><td>9,680.00</td></tr>
      <tr><td>02/07/2026</td><td>IMPS/P2A/123456789012/JOHN DOE</td><td>-</td><td>1,500.00</td><td>11,180.00</td></tr>
    </table></body></html>
    """
    txns = sp.from_html(html)
    assert len(txns) == 2
    assert txns[0]["counterparty"] == "SWIGGY"
    assert txns[0]["direction"] == "debit"
    assert txns[1]["direction"] == "credit"
    assert txns[1]["amount"] == 1500.0


@pytest.mark.parametrize("description,expected", [
    ("UPI/DR/551912345678/ZOMATO LTD/okaxis", "ZOMATO LTD"),
    ("BIL/BPAY/ELECTRICITY BOARD", "ELECTRICITY BOARD"),
    ("NACH/ACME MUTUAL FUND SIP", "ACME MUTUAL FUND SIP"),
    ("ATW/551234/CANARA ATM MG ROAD", "CANARA ATM MG ROAD"),
    ("IMPS/P2A/123456789012/JOHN DOE", "JOHN DOE"),
])
def test_channel_codes_are_not_mistaken_for_merchants(description, expected):
    rows = [
        ["Txn Date", "Description", "Debit", "Credit", "Balance"],
        ["01-07-2026", description, "100.00", "", "900.00"],
    ]
    assert sp.rows_to_transactions(rows)[0]["counterparty"] == expected


def test_single_amount_column_with_drcr():
    rows = [
        ["Txn Date", "Description", "Amount", "Dr/Cr", "Balance"],
        ["01-07-2026", "UPI/DR/5519/ZOMATO", "250.00", "DR", "12,345.67"],
        ["02-07-2026", "SALARY CREDIT ACME", "85,000.00", "CR", "97,345.67"],
    ]
    txns = sp.rows_to_transactions(rows)
    assert txns[0]["direction"] == "debit"
    assert txns[1]["direction"] == "credit"


def test_single_amount_no_marker_goes_to_review():
    rows = [
        ["Date", "Description", "Amount"],
        ["01-07-2026", "SOMETHING", "999.00"],
    ]
    txns = sp.rows_to_transactions(rows)
    assert len(txns) == 1
    assert txns[0]["needs_review"]
    assert txns[0]["direction"] is None


def test_wrapped_description_rows_merge():
    # PDFs often wrap long narrations onto a second physical row.
    rows = [
        ["Txn Date", "Description", "Debit", "Credit", "Balance"],
        ["01-07-2026", "NEFT/N18226123456", "1,000.00", "", "10,000.00"],
        ["", "7890/ACME CORP PVT LTD", "", "", ""],
    ]
    txns = sp.rows_to_transactions(rows)
    assert len(txns) == 1
    assert txns[0]["counterparty"] == "ACME CORP PVT LTD"


def test_repeated_page_headers_skipped():
    rows = [
        ["Txn Date", "Description", "Debit", "Credit", "Balance"],
        ["01-07-2026", "UPI/DR/1/ZOMATO", "100.00", "", "900.00"],
        ["Txn Date", "Description", "Debit", "Credit", "Balance"],  # page 2 header
        ["02-07-2026", "UPI/DR/2/SWIGGY", "200.00", "", "700.00"],
    ]
    txns = sp.rows_to_transactions(rows)
    assert len(txns) == 2


def test_xlsx_statement():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Txn Date", "Description", "Debit", "Credit", "Balance"])
    ws.append(["01-07-2026", "UPI/DR/5519/BIGBASKET", 750.5, None, 9249.5])
    buf = io.BytesIO()
    wb.save(buf)

    txns = sp.from_attachment("statement.xlsx", buf.getvalue())
    assert len(txns) == 1
    assert txns[0]["amount"] == 750.5
    assert txns[0]["counterparty"] == "BIGBASKET"


def test_overlap_dedupe_stability():
    # The same row appearing in consecutive days' statements must hash the same.
    txns_day1 = sp.from_csv_bytes(CSV_STATEMENT.encode())
    txns_day2 = sp.from_csv_bytes(CSV_STATEMENT.encode())
    assert dedupe_hash(txns_day1[0]["raw_text"]) == dedupe_hash(txns_day2[0]["raw_text"])


def test_unknown_attachment_type_returns_empty():
    assert sp.from_attachment("statement.zip", b"junk") == []
