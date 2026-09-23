"""Extract transactions from daily account-statement emails.

A statement is a *table* of transactions (unlike per-transaction alerts), arriving
as a PDF / CSV / Excel attachment or an HTML table in the email body. The exact
Canara layout isn't pinned down yet, so extraction is deliberately generic:

1. Pull raw rows out of whatever container the statement came in.
2. Find the header row by fuzzy-matching column names (Txn Date / Particulars /
   Debit / Credit / Balance and common variants).
3. Map each following row to a transaction dict; description-only rows are
   treated as wrapped continuations of the previous row (common in PDFs).

When the real statement format is known, only the column keywords or one
extractor below should need adjusting.
"""
import csv
import io
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from backend.ingest.parser import (
    REF_RE,
    extract_counterparty,
    normalize,
    parse_date,
)

# field -> regex matched against a cleaned header cell
COLUMN_PATTERNS = [
    ("date", r"txn\s*date|trans(?:action)?\.?\s*date|^date\b|value\s*date"),
    ("description", r"description|particular|narration|remark|detail"),
    ("debit", r"debit|withdrawal"),
    ("credit", r"credit|deposit"),
    ("amount", r"^amount"),
    ("drcr", r"^dr\s*/\s*cr$|^cr\s*/\s*dr$|^type$|^dr/cr\b"),
    ("balance", r"balance"),
    ("ref", r"cheque|chq|ref|utr"),
]
COMPILED_COLUMNS = [(f, re.compile(p, re.IGNORECASE)) for f, p in COLUMN_PATTERNS]

DRCR_DEBIT = re.compile(r"\bDR\b|\bdebit\b", re.IGNORECASE)
DRCR_CREDIT = re.compile(r"\bCR\b|\bcredit\b", re.IGNORECASE)
# Summary rows that carry amounts but aren't transactions.
TOTALS_RE = re.compile(
    r"\b(total|opening balance|closing balance|carried forward|brought forward|b/f|c/f)\b",
    re.IGNORECASE,
)


def _clean(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, (datetime, date)):
        return cell.strftime("%d-%m-%Y")
    return normalize(str(cell))


def _amount(cell: str) -> Optional[float]:
    """Parse '1,234.56', '₹ 1,234.56', '1234.56 Cr', '-' / '' -> None."""
    s = re.sub(r"(?i)INR|Rs\.?|₹|\bDR\b|\bCR\b", "", _clean(cell)).strip()
    if not s or s in {"-", "--", "—", "0", "0.0", "0.00"}:
        return None
    s = s.replace(",", "")
    try:
        value = abs(float(s))
        return value if value > 0 else None
    except ValueError:
        return None


def _detect_header(row: List[str]) -> Optional[Dict[int, str]]:
    """Map column index -> field name if this row looks like a statement header."""
    mapping: Dict[int, str] = {}
    taken = set()
    for idx, cell in enumerate(row):
        cell = _clean(cell)
        if not cell:
            continue
        for field, pattern in COMPILED_COLUMNS:
            if field not in taken and pattern.search(cell):
                mapping[idx] = field
                taken.add(field)
                break
    if "date" in taken and ({"debit", "credit"} & taken or "amount" in taken):
        return mapping
    return None


def rows_to_transactions(rows: List[List[Any]]) -> List[Dict[str, Any]]:
    """Core: raw table rows -> transaction dicts ready for db.insert_transaction
    (minus source/dedupe_hash, which the sync layer owns)."""
    header: Optional[Dict[int, str]] = None
    records: List[Dict[str, Any]] = []

    for raw_row in rows:
        row = [_clean(c) for c in raw_row]
        if not any(row):
            continue
        detected = _detect_header(row)
        if detected:
            header = detected  # also skips repeated headers on later pages
            continue
        if header is None:
            continue  # preamble before the header (account holder info etc.)

        get = lambda f: next((row[i] for i, fld in header.items() if fld == f and i < len(row)), "")
        txn_date = parse_date(get("date"))
        debit = _amount(get("debit"))
        credit = _amount(get("credit"))
        single = _amount(get("amount"))
        description = get("description")

        if txn_date is None and debit is None and credit is None and single is None:
            # Wrapped continuation of the previous row's description (PDF quirk).
            if records and description:
                records[-1]["description"] += " " + description
            continue

        if txn_date is None and TOTALS_RE.search(description or " ".join(row)):
            continue  # TOTAL / balance-forward summary rows

        if debit is not None:
            direction, amount = "debit", debit
        elif credit is not None:
            direction, amount = "credit", credit
        elif single is not None:
            marker = get("drcr") or get("amount")
            if DRCR_CREDIT.search(marker):
                direction, amount = "credit", single
            elif DRCR_DEBIT.search(marker):
                direction, amount = "debit", single
            else:
                direction, amount = None, single  # can't tell -> review
        else:
            continue  # totals/footer rows

        records.append(
            {
                "txn_date": txn_date,
                "amount": amount,
                "direction": direction,
                "description": description,
                "ref_cell": get("ref"),
                "balance_after": _amount(get("balance")),
                "cells": [c for c in row if c],
            }
        )

    transactions: List[Dict[str, Any]] = []
    for r in records:
        desc = normalize(r["description"])
        ref = r["ref_cell"] or None
        if not ref:
            m = REF_RE.search(desc)
            ref = m.group("ref") if m else None
        transactions.append(
            {
                "txn_date": r["txn_date"],
                "amount": r["amount"],
                "direction": r["direction"],
                "counterparty": extract_counterparty(desc, desc) if desc else None,
                "balance_after": r["balance_after"],
                "ref": ref,
                "raw_text": " | ".join(r["cells"]),
                "needs_review": r["txn_date"] is None or r["direction"] is None,
            }
        )
    return transactions


# ---------- container extractors ----------

def from_csv_bytes(data: bytes) -> List[Dict[str, Any]]:
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return rows_to_transactions(list(csv.reader(io.StringIO(text), dialect)))


def from_xlsx_bytes(data: bytes) -> List[Dict[str, Any]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    rows: List[List[Any]] = []
    for sheet in wb.worksheets:
        rows.extend(list(r) for r in sheet.iter_rows(values_only=True))
    return rows_to_transactions(rows)


def from_xls_bytes(data: bytes) -> List[Dict[str, Any]]:
    import xlrd

    wb = xlrd.open_workbook(file_contents=data)
    rows: List[List[Any]] = []
    for sheet in wb.sheets():
        for i in range(sheet.nrows):
            row = []
            for cell in sheet.row(i):
                if cell.ctype == xlrd.XL_CELL_DATE:
                    row.append(datetime(*xlrd.xldate_as_tuple(cell.value, wb.datemode)))
                else:
                    row.append(cell.value)
            rows.append(row)
    return rows_to_transactions(rows)


def from_pdf_bytes(data: bytes, password: Optional[str] = None) -> List[Dict[str, Any]]:
    import pdfplumber

    rows: List[List[Any]] = []
    with pdfplumber.open(io.BytesIO(data), password=password) as pdf:
        for page in pdf.pages:
            for table in page.extract_tables():
                rows.extend(table)
    return rows_to_transactions(rows)


def from_html(html: str) -> List[Dict[str, Any]]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    best: List[Dict[str, Any]] = []
    for table in soup.find_all("table"):
        rows = [
            [cell.get_text(" ", strip=True) for cell in tr.find_all(["td", "th"])]
            for tr in table.find_all("tr")
        ]
        txns = rows_to_transactions(rows)
        if len(txns) > len(best):
            best = txns
    return best


STATEMENT_EXTENSIONS = {".pdf", ".csv", ".txt", ".xlsx", ".xls"}


def from_attachment(filename: str, data: bytes, password: Optional[str] = None) -> List[Dict[str, Any]]:
    name = (filename or "").lower()
    if name.endswith(".pdf"):
        return from_pdf_bytes(data, password=password)
    if name.endswith(".xlsx"):
        return from_xlsx_bytes(data)
    if name.endswith(".xls"):
        return from_xls_bytes(data)
    if name.endswith((".csv", ".txt")):
        return from_csv_bytes(data)
    return []
