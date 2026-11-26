"""Har HaBituach (הר הביטוח) export: the "תיק ביטוחי" sheet as .xlsx or .csv.

``parse_har_habituach(data, filename)`` works on bytes in memory.

Decisions (also in docs/field-mapping.md):

* The header row is found by its column names; a title row above it is optional.
* "פרטים נוספים" is free text and is never read.
* Health, long-term-care, dental and critical illness rows are imported with
  a fixed label as product type ("ביטוח בריאות", "ביטוח סיעודי", "ביטוח שיניים",
  "ביטוח מחלות קשות") plus company, premium and start date. The text of their
  branch / product cells is never passed on and they get no coverages.
* The export lists one row per branch of a policy. Rows that share ID,
  company and policy number become one policy; their premiums are added up.
  A row that repeats an earlier row of the same policy with the same branches
  and product is a duplicate: the last one is kept, the earlier one is
  rejected as ``duplicate_policy``.
* The premium becomes ``monthly_premium``: monthly as is, yearly / 12,
  half-yearly / 6, quarterly / 3 (rounded to agorot). One-off or unknown
  premium types give no monthly premium. ``monthly_deposit`` is always None.
* There are no names, balances, fees or statuses in this export.
* "סיווג תכנית" is not read.

Rejections carry a row number and a reason category, never a value.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from app.dlp.israeli_id import is_valid_israeli_id
from app.importer.model import (
    COVERAGE_ACCIDENTAL_DISABILITY,
    COVERAGE_DEATH,
    COVERAGE_DISABILITY,
    COVERAGE_PERSONAL_ACCIDENTS,
    COVERAGE_WORK_INCAPACITY,
    PRODUCT_OTHER,
    SOURCE_HAR_HABITUACH,
    ParsedClient,
    ParsedCoverage,
    ParsedPolicy,
    ParseResult,
    RejectedRow,
)

SHEET_NAME = "תיק ביטוחי"

COL_ID = "תעודת זהות"
COL_MAIN_BRANCH = "ענף ראשי"
COL_SECONDARY_BRANCH = "ענף (משני)"
COL_PRODUCT = "סוג מוצר"
COL_COMPANY = "חברה"
COL_PERIOD = "תקופת ביטוח"
COL_DETAILS = "פרטים נוספים"  # free text: never read
COL_PREMIUM = 'פרמיה בש"ח'
COL_PREMIUM_TYPE = "סוג פרמיה"
COL_POLICY = "מספר פוליסה"
COL_CLASSIFICATION = "סיווג תכנית"  # not read

HEADERS = (
    COL_ID,
    COL_MAIN_BRANCH,
    COL_SECONDARY_BRANCH,
    COL_PRODUCT,
    COL_COMPANY,
    COL_PERIOD,
    COL_DETAILS,
    COL_PREMIUM,
    COL_PREMIUM_TYPE,
    COL_POLICY,
    COL_CLASSIFICATION,
)
_REQUIRED_HEADERS = (COL_ID, COL_POLICY, COL_COMPANY)
_HEADER_SEARCH_ROWS = 30

# Health rows. Checked on ענף ראשי, ענף (משני) and סוג מוצר; the first match
# gives the product type, and nothing else of those cells is kept.
HEALTH_LABELS = (
    ("שיניים", "ביטוח שיניים"),
    ("סיעוד", "ביטוח סיעודי"),
    ("מחלות קשות", "ביטוח מחלות קשות"),
    ("בריאות", "ביטוח בריאות"),
    ("רפוא", "ביטוח בריאות"),
    ("מחלות", "ביטוח בריאות"),
    ("ניתוח", "ביטוח בריאות"),
    ("תרופות", "ביטוח בריאות"),
    ("השתלות", "ביטוח בריאות"),
    ("אמבולטורי", "ביטוח בריאות"),
    ("אשפוז", "ביטוח בריאות"),
)

# First match wins; checked on סוג מוצר, then ענף (משני), then ענף ראשי.
PRODUCT_KEYWORDS = (
    ("משכנתא", "ביטוח חיים למשכנתא"),
    ("מנהלים", "ביטוח מנהלים"),
    ("אובדן כושר", "ביטוח אובדן כושר עבודה"),
    ("אבדן כושר", "ביטוח אובדן כושר עבודה"),
    ("ריסק", "ביטוח סיכון"),
    ("סיכון", "ביטוח סיכון"),
    ("תאונות", "ביטוח תאונות אישיות"),
    ("חיסכון", "פוליסת חיסכון"),
    ("חסכון", "פוליסת חיסכון"),
    ("פנסי", "קרן פנסיה"),
    ("השתלמות", "קרן השתלמות"),
    ("גמל", "קופת גמל"),
    ("דירה", "ביטוח דירה"),
    ("רכב", "ביטוח רכב"),
    ("נסיעות", "ביטוח נסיעות"),
    ("חיים", "ביטוח חיים"),
)

# Checked on ענף (משני) and סוג מוצר. Har HaBituach has no insured amounts.
COVERAGE_KEYWORDS = (
    ("אובדן כושר", COVERAGE_WORK_INCAPACITY),
    ("אבדן כושר", COVERAGE_WORK_INCAPACITY),
    ("נכות מתאונה", COVERAGE_ACCIDENTAL_DISABILITY),
    ("נכות", COVERAGE_DISABILITY),
    ("תאונות אישיות", COVERAGE_PERSONAL_ACCIDENTS),
    ("ריסק", COVERAGE_DEATH),
    ("מוות", COVERAGE_DEATH),
    ("משכנתא", COVERAGE_DEATH),
)

# סוג פרמיה -> months covered by one premium. Checked in this order.
PREMIUM_MONTHS = (
    ("חצי שנתי", 6),
    ("חצי-שנתי", 6),
    ("רבעוני", 3),
    ("חודשי", 1),
    ("שנתי", 12),
)

_CENT = Decimal("0.01")
_CATEGORY_LIKE = re.compile(r"[א-ת \"'().\-/]{1,40}")
_DATE_DMY = re.compile(r"(?<!\d)(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})(?!\d)")
_DATE_YMD = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")


class _Unreadable(Exception):
    pass


# --- reading ----------------------------------------------------------------


def _norm(value: object) -> str:
    """Cell as trimmed text with single spaces and plain quotes."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).replace("״", '"').replace("׳", "'").replace("‏", "")
    return " ".join(text.split())


def _xlsx_sheets(data: bytes) -> list[list[tuple[int, list[object]]]]:
    import openpyxl

    try:
        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # zipfile / XML errors of many kinds
        raise _Unreadable from exc
    try:
        sheets = sorted(workbook.worksheets, key=lambda ws: ws.title != SHEET_NAME)
        return [
            [(number, list(row)) for number, row in enumerate(ws.iter_rows(values_only=True), 1)]
            for ws in sheets
        ]
    finally:
        workbook.close()


def _decode_csv(data: bytes) -> tuple[str, str]:
    """(text, encoding)."""
    if b"\x00" in data:
        raise _Unreadable
    for encoding in ("utf-8-sig", "cp1255"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise _Unreadable


def _csv_delimiter(text: str) -> str:
    for line in text.splitlines()[:_HEADER_SEARCH_ROWS]:
        if COL_ID in line and COL_POLICY in line:
            return max(",;\t", key=line.count)
    return ","


def _csv_rows(data: bytes) -> list[tuple[int, list[object]]]:
    text, _encoding = _decode_csv(data)
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter=_csv_delimiter(text))
        return [(number, list(row)) for number, row in enumerate(reader, 1)]
    except csv.Error as exc:
        raise _Unreadable from exc


def _find_header(rows: list[tuple[int, list[object]]]) -> tuple[int, dict[str, int]] | None:
    """(index in rows, column name -> position) of the header row."""
    for index, (_number, cells) in enumerate(rows[:_HEADER_SEARCH_ROWS]):
        names = [_norm(c) for c in cells]
        if all(h in names for h in _REQUIRED_HEADERS):
            return index, {h: names.index(h) for h in HEADERS if h in names}
    return None


# --- values -----------------------------------------------------------------


def _identifier(value: object) -> str:
    """ID or policy number: text without inner spaces; a numeric cell loses its '.0'."""
    return _norm(value).replace(" ", "")


def _id_number(value: object) -> str:
    text = _identifier(value).replace("-", "")
    if text.isascii() and text.isdigit():
        return text.lstrip("0").zfill(9)
    return text


def _premium(value: object) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        text = repr(value) if isinstance(value, float) else str(value)
    else:
        text = _norm(value).replace(",", "").replace("₪", "").replace('ש"ח', "").strip()
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount >= 0 else None


def _months(premium_type: str) -> int | None:
    for keyword, months in PREMIUM_MONTHS:
        if keyword in premium_type:
            return months
    return None


def _start_date(value: object) -> date | None:
    """Start of "תקופת ביטוח": the first date in the cell."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = _norm(value)
    candidates: list[tuple[int, tuple[int, int, int]]] = []
    match = _DATE_DMY.search(text)
    if match:
        day, month, year = (int(g) for g in match.groups())
        candidates.append((match.start(), (year, month, day)))
    match = _DATE_YMD.search(text)
    if match:
        year, month, day = (int(g) for g in match.groups())
        candidates.append((match.start(), (year, month, day)))
    for _position, (year, month, day) in sorted(candidates):
        try:
            return date(year, month, day)
        except ValueError:
            continue
    return None


def _health_label(*cells: str) -> str | None:
    for keyword, label in HEALTH_LABELS:
        if any(keyword in cell for cell in cells):
            return label
    return None


def _product_type(product: str, secondary: str, main: str) -> str:
    """A known display string, else the file's own category if it looks like a
    plain Hebrew category (no digits, short), else "אחר"."""
    for value in (product, secondary, main):
        for keyword, display in PRODUCT_KEYWORDS:
            if keyword in value:
                return display
    for value in (product, secondary, main):
        if value:
            return value if _CATEGORY_LIKE.fullmatch(value) else PRODUCT_OTHER
    return PRODUCT_OTHER


def _coverage_type(secondary: str, product: str) -> str | None:
    for value in (secondary, product):
        for keyword, display in COVERAGE_KEYWORDS:
            if keyword in value:
                return display
    return None


# --- parsing ----------------------------------------------------------------


class _Row:
    __slots__ = ("location", "main", "secondary", "product", "monthly", "start", "health")

    def __init__(
        self,
        location: str,
        main: str,
        secondary: str,
        product: str,
        monthly: Decimal | None,
        start: date | None,
        health: str | None,
    ) -> None:
        self.location = location
        self.main = main
        self.secondary = secondary
        self.product = product
        self.monthly = monthly
        self.start = start
        self.health = health


def _parse_rows(rows: list[tuple[int, list[object]]], columns: dict[str, int]) -> ParseResult:
    def cell(cells: list[object], name: str) -> object:
        position = columns.get(name)
        return cells[position] if position is not None and position < len(cells) else None

    rejected: list[RejectedRow] = []
    # (id, company, policy number) -> {(main, secondary, product) -> row}
    groups: dict[tuple[str, str, str], dict[tuple[str, str, str], _Row]] = {}

    for number, cells in rows:
        if not any(_norm(c) for c in cells):
            continue
        location = f"row {number}"
        main = _norm(cell(cells, COL_MAIN_BRANCH))
        secondary = _norm(cell(cells, COL_SECONDARY_BRANCH))
        product = _norm(cell(cells, COL_PRODUCT))
        health = _health_label(main, secondary, product)
        id_number = _id_number(cell(cells, COL_ID))
        if not id_number:
            rejected.append(RejectedRow(location, "missing_id"))
            continue
        if not is_valid_israeli_id(id_number):
            rejected.append(RejectedRow(location, "invalid_id_check_digit"))
            continue
        policy_number = _identifier(cell(cells, COL_POLICY))
        if not policy_number:
            rejected.append(RejectedRow(location, "missing_policy_number"))
            continue
        company = _norm(cell(cells, COL_COMPANY))
        if not company:
            rejected.append(RejectedRow(location, "missing_company"))
            continue

        premium = _premium(cell(cells, COL_PREMIUM))
        months = _months(_norm(cell(cells, COL_PREMIUM_TYPE)))
        monthly = premium / months if premium is not None and months else None
        start = _start_date(cell(cells, COL_PERIOD))
        row = _Row(location, main, secondary, product, monthly, start, health)

        group = groups.setdefault((id_number, company, policy_number), {})
        branch_key = (main, secondary, product)
        if branch_key in group:
            rejected.append(RejectedRow(group[branch_key].location, "duplicate_policy"))
        group[branch_key] = row

    clients: dict[str, ParsedClient] = {}
    policies: list[ParsedPolicy] = []
    for (id_number, company, policy_number), group in groups.items():
        branch_rows = list(group.values())
        first = branch_rows[0]
        monthly_parts = [r.monthly for r in branch_rows if r.monthly is not None]
        starts = [r.start for r in branch_rows if r.start is not None]
        coverage_types: list[str] = []
        for r in branch_rows:
            coverage = None if r.health else _coverage_type(r.secondary, r.product)
            if coverage and coverage not in coverage_types:
                coverage_types.append(coverage)
        clients.setdefault(id_number, ParsedClient(id_number=id_number))
        policies.append(
            ParsedPolicy(
                client_id_number=id_number,
                policy_number=policy_number,
                managing_company=company,
                product_type=first.health or _product_type(first.product, first.secondary, first.main),
                monthly_premium=(
                    sum(monthly_parts, Decimal("0")).quantize(_CENT, rounding=ROUND_HALF_UP)
                    if monthly_parts
                    else None
                ),
                join_date=min(starts) if starts else None,
                coverages=[ParsedCoverage(c) for c in coverage_types],
            )
        )
    return ParseResult(
        SOURCE_HAR_HABITUACH, clients=list(clients.values()), policies=policies, rejected=rejected
    )


def _failure(reason: str) -> ParseResult:
    return ParseResult(SOURCE_HAR_HABITUACH, rejected=[RejectedRow("document", reason)])


def parse_har_habituach(data: bytes, filename: str) -> ParseResult:
    """Parse a Har HaBituach export. The content decides the format (an .xlsx
    is a zip archive); the extension is only used to refuse old .xls files."""
    is_xlsx = data[:4] == b"PK\x03\x04"
    is_old_xls = data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    if is_old_xls or (filename.lower().endswith(".xls") and not is_xlsx):
        return _failure("unsupported_format")
    try:
        sheets = _xlsx_sheets(data) if is_xlsx else [_csv_rows(data)]
    except _Unreadable:
        return _failure("unsupported_format")

    for rows in sheets:
        header = _find_header(rows)
        if header is not None:
            index, columns = header
            return _parse_rows(rows[index + 1 :], columns)
    return _failure("header_not_found")
