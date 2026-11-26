"""Har HaBituach parser. Synthetic files only (tests/fixtures/har_habituach)."""
from __future__ import annotations

import csv
import io
from datetime import date, datetime
from decimal import Decimal

import openpyxl
import pytest

from app.importer.har_habituach import HEADERS, SHEET_NAME, parse_har_habituach
from app.importer.model import REJECTION_REASONS, ParsedClient, ParsedCoverage, RejectedRow
from tests.importer import FIXTURES, ROOT, load_generator

gen = load_generator()
DIR = FIXTURES / "har_habituach"
TEMPLATE = ROOT / "docs" / "specs" / "har-habituach" / "HbResults-2026-11-26_11-51-18-AM.xlsx"

DANA = gen.CLIENTS["dana"]["id"]
YOAV = gen.CLIENTS["yoav"]["id"]
MICHAL = gen.CLIENTS["michal"]["id"]

CLEAN = "HbResults-synthetic"
DIRTY = "HbResults-synthetic-dirty"


def parse(name: str):
    return parse_har_habituach((DIR / name).read_bytes(), name)


def by_number(result, number: str):
    matches = [p for p in result.policies if p.policy_number == number]
    assert len(matches) == 1
    return matches[0]


def make_csv(rows: list[list[str]], *, delimiter: str = ",", header: bool = True, bom: bool = True) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.writer(text, delimiter=delimiter, lineterminator="\r\n")
    if header:
        writer.writerow(HEADERS)
    writer.writerows(rows)
    return (b"\xef\xbb\xbf" if bom else b"") + text.getvalue().encode("utf-8")


def row(id_number=DANA, main="ביטוח חיים", secondary="ריסק", product="ביטוח חיים - ריסק", company="תמר ביטוח",
        period="01/05/2022 - 30/04/2042", details="", premium="100.00", premium_type="חודשית",
        policy="TM-1", classification="אישי") -> list[str]:
    return [id_number, main, secondary, product, company, period, details, premium, premium_type, policy, classification]


# --- fixtures match the real export layout ----------------------------------


@pytest.mark.parametrize("stem", [CLEAN, DIRTY])
def test_xlsx_fixture_has_the_layout_of_the_real_template(stem):
    template = openpyxl.load_workbook(TEMPLATE).active
    fixture = openpyxl.load_workbook(DIR / f"{stem}.xlsx").active
    assert fixture.title == template.title == SHEET_NAME
    assert fixture.sheet_view.rightToLeft == template.sheet_view.rightToLeft
    assert [str(r) for r in fixture.merged_cells.ranges] == [str(r) for r in template.merged_cells.ranges]
    assert fixture["B2"].value == template["B2"].value  # title
    assert fixture["F2"].value == template["F2"].value  # date of the export
    assert [c.value for c in fixture[4]] == [c.value for c in template[4]] == list(HEADERS)
    assert all(c.value is None for c in fixture[1]) and all(c.value is None for c in fixture[3])


@pytest.mark.parametrize("stem", [CLEAN, DIRTY])
def test_csv_fixture_is_utf8_with_bom_and_the_same_columns(stem):
    data = (DIR / f"{stem}.csv").read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))
    assert rows[3] == list(HEADERS)
    assert all(len(r) == len(HEADERS) for r in rows)


@pytest.mark.parametrize("stem", [CLEAN, DIRTY])
def test_csv_and_xlsx_give_identical_results(stem):
    from_xlsx, from_csv = parse(f"{stem}.xlsx"), parse(f"{stem}.csv")
    assert from_xlsx == from_csv
    assert from_xlsx.policies  # and not trivially so


# --- clean file -------------------------------------------------------------


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_clean_file(suffix):
    result = parse(CLEAN + suffix)
    assert result.source == "har_habituach"
    assert result.rejected == []
    # no names in this export: only the ID number
    assert result.clients == [ParsedClient(DANA), ParsedClient(YOAV), ParsedClient(MICHAL)]
    assert {c.id_type for c in result.clients} == {"israeli_id"}
    assert [p.policy_number for p in result.policies] == [
        "AL-1000001",
        "HL-0000001",
        "HB-DIRA-77",
        "TM-300200",
        "TM-300201",
        "TM-300202",
        "88012345",
        "HL-0000002",
        "HL-0000003",
    ]
    # the premium is an insurance premium, never a savings deposit
    assert all(p.monthly_deposit is None for p in result.policies)
    for p in result.policies:
        assert (p.status, p.balance, p.deposit_fee_pct, p.accumulation_fee_pct) == (None,) * 4
        assert (p.investment_track, p.agent_license, p.distributor_number, p.owner) == (None,) * 4
        assert p.client_id_type == "israeli_id"

    life = by_number(result, "AL-1000001")  # two branch rows of one policy
    assert life.client_id_number == DANA
    assert life.managing_company == "אלון חברה לביטוח"
    assert life.product_type == "ביטוח סיכון"
    assert life.monthly_premium == Decimal("330.50")  # 120.50 + 210.00
    assert life.join_date == date(2015, 6, 1)  # the earlier start
    assert life.coverages == [ParsedCoverage("מוות"), ParsedCoverage("אובדן כושר עבודה")]

    home = by_number(result, "HB-DIRA-77")
    assert home.product_type == "ביטוח דירה"
    assert home.monthly_premium == Decimal("120.00")  # 1440.00 a year / 12
    assert home.join_date == date(2026, 2, 15)
    assert home.coverages == []

    mortgage = by_number(result, "TM-300200")
    assert mortgage.client_id_number == YOAV
    assert mortgage.managing_company == "תמר ביטוח"
    assert mortgage.product_type == "ביטוח חיים למשכנתא"
    assert mortgage.monthly_premium == Decimal("95.90")

    accidents = by_number(result, "TM-300201")
    assert accidents.product_type == "ביטוח תאונות אישיות"
    assert accidents.monthly_premium == Decimal("40.00")  # 480.00 a year / 12

    one_off = by_number(result, "88012345")
    assert one_off.client_id_number == MICHAL
    assert one_off.monthly_premium is None  # a one-off premium is not a monthly premium
    assert one_off.join_date == date(2010, 10, 10)


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_health_rows_are_imported_with_the_allowed_fields_only(suffix):
    result = parse(CLEAN + suffix)
    expected = {
        # policy: (client, label, company, monthly premium, start)
        "HL-0000001": (DANA, "ביטוח בריאות", "אלון חברה לביטוח", Decimal("89.90"), date(2019, 1, 1)),
        "TM-300202": (YOAV, "ביטוח מחלות קשות", "תמר ביטוח", Decimal("64.00"), date(2021, 3, 1)),
        "HL-0000002": (MICHAL, "ביטוח סיעודי", "דקל ביטוח", Decimal("150.00"), date(2012, 1, 1)),
        "HL-0000003": (YOAV, "ביטוח שיניים", "תמר ביטוח", Decimal("45.00"), date(2025, 7, 1)),
    }
    for number, (client, label, company, premium, start) in expected.items():
        policy = by_number(result, number)
        assert policy.client_id_number == client
        assert policy.product_type == label
        assert policy.managing_company == company
        assert policy.monthly_premium == premium
        assert policy.join_date == start
        assert policy.coverages == []
        assert policy.monthly_deposit is None
    # the wording of the branch / product cells of a health row is not passed on
    text = repr(result)
    for value in ("ניתוח", "טיפולים", "קבוצתי"):
        assert value not in text


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_free_text_column_is_not_imported(suffix):
    data = (DIR / (CLEAN + suffix)).read_bytes()
    if suffix == ".csv":
        assert gen.SENTINEL_HAR_FREE_TEXT.encode() in data
    else:
        sheet = openpyxl.load_workbook(io.BytesIO(data)).active
        assert gen.SENTINEL_HAR_FREE_TEXT in sheet["G5"].value
    text = repr(parse_har_habituach(data, CLEAN + suffix))  # health rows carry the note too
    assert "SENTINEL" not in text and "הערה חופשית" not in text


def test_health_label_never_echoes_the_cell_text():
    rows = [
        row(policy="H1", main="ביטוח בריאות", secondary="תרופות", product="תרופות שלא בסל - פירוט אישי"),
        row(policy="H2", main="ביטוח בריאות", secondary="אמבולטורי", product="ייעוץ רפואי"),
        row(policy="H3", main="בריאות", secondary="סיעוד", product="סיעודי לכל החיים"),
        row(policy="H4", main="בריאות", secondary="שיניים", product="טיפולי שיניים משמרים"),
        row(policy="H5", main="ביטוח חיים", secondary="מחלות קשות", product="מחלות קשות מורחב"),
    ]
    result = parse_har_habituach(make_csv(rows), "x.csv")
    assert result.rejected == []
    assert {p.policy_number: p.product_type for p in result.policies} == {
        "H1": "ביטוח בריאות",
        "H2": "ביטוח בריאות",
        "H3": "ביטוח סיעודי",
        "H4": "ביטוח שיניים",
        "H5": "ביטוח מחלות קשות",
    }
    assert all(p.coverages == [] and p.monthly_premium == Decimal("100.00") for p in result.policies)


def test_health_rider_on_a_life_policy_adds_premium_but_no_coverage():
    rows = [
        row(policy="L1", secondary="ריסק", product="ביטוח חיים - ריסק", premium="100"),
        row(policy="L1", main="ביטוח בריאות", secondary="ניתוחים", product="ניתוחים", premium="30"),
    ]
    (policy,) = parse_har_habituach(make_csv(rows), "x.csv").policies
    assert policy.product_type == "ביטוח סיכון"
    assert policy.monthly_premium == Decimal("130.00")
    assert policy.coverages == [ParsedCoverage("מוות")]


# --- dirty file -------------------------------------------------------------


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_dirty_file_rejections(suffix):
    result = parse(DIRTY + suffix)
    assert result.rejected == [
        RejectedRow("row 6", "missing_id"),
        RejectedRow("row 7", "invalid_id_check_digit"),
        RejectedRow("row 8", "missing_policy_number"),
        RejectedRow("row 9", "duplicate_policy"),  # the earlier of the two identical rows
    ]
    assert result.clients == [ParsedClient(YOAV), ParsedClient(DANA)]
    assert [p.policy_number for p in result.policies] == ["TM-400100", "TM-400200"]
    assert by_number(result, "TM-400200").monthly_premium == Decimal("55.00")  # the last row wins
    assert by_number(result, "TM-400100").monthly_premium == Decimal("75.00")


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_rejections_never_carry_a_value(suffix):
    for stem in (CLEAN, DIRTY):
        result = parse(stem + suffix)
        text = " ".join(f"{r.location} {r.reason}" for r in result.rejected)
        for value in (DANA, YOAV, MICHAL, gen.INVALID_ID, "TM-", "HL-", "תמר"):
            assert value not in text
        assert {r.reason for r in result.rejected} <= REJECTION_REASONS
        assert all(r.location.startswith("row ") for r in result.rejected)


# --- layout variations ------------------------------------------------------


def test_title_row_is_optional_and_columns_may_be_reordered():
    order = [9, 0, 4, 7, 8, 3, 1, 2, 5, 6, 10]
    values = row(policy="TM-9", premium="1,200.00", premium_type="שנתית")
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow([HEADERS[i] for i in order])
    writer.writerow([values[i] for i in order])
    result = parse_har_habituach(text.getvalue().encode("utf-8"), "export.csv")  # no BOM either
    assert result.rejected == []
    (policy,) = result.policies
    assert (policy.policy_number, policy.client_id_number) == ("TM-9", DANA)
    assert policy.monthly_premium == Decimal("100.00")


@pytest.mark.parametrize("delimiter", [";", "\t"])
def test_other_csv_delimiters(delimiter):
    result = parse_har_habituach(make_csv([row()], delimiter=delimiter), "export.csv")
    assert [p.policy_number for p in result.policies] == ["TM-1"]


def test_windows_1255_csv():
    data = make_csv([row()], bom=False).decode("utf-8").encode("cp1255")
    result = parse_har_habituach(data, "export.csv")
    assert [p.managing_company for p in result.policies] == ["תמר ביטוח"]


def test_content_decides_the_format_not_the_extension():
    xlsx = (DIR / f"{CLEAN}.xlsx").read_bytes()
    assert parse_har_habituach(xlsx, "export.csv") == parse(f"{CLEAN}.xlsx")
    assert parse_har_habituach((DIR / f"{CLEAN}.csv").read_bytes(), "export.xlsx") == parse(f"{CLEAN}.csv")


def test_numeric_cells_in_xlsx():
    """Excel may store the ID and the policy number as numbers (leading zero
    lost) and the period start as a date."""
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = SHEET_NAME
    sheet.append(list(HEADERS))
    sheet.append([int(MICHAL), "ביטוח חיים", "ריסק", "ריסק", "תמר ביטוח", datetime(2021, 4, 1), None, 600, "שנתית", 88012345.0, "אישי"])
    raw = io.BytesIO()
    workbook.save(raw)
    result = parse_har_habituach(raw.getvalue(), "export.xlsx")
    assert result.rejected == []
    assert result.clients == [ParsedClient(MICHAL)]
    (policy,) = result.policies
    assert policy.policy_number == "88012345"
    assert policy.monthly_premium == Decimal("50.00")
    assert policy.join_date == date(2021, 4, 1)


def test_header_on_another_sheet_is_found():
    workbook = openpyxl.Workbook()
    workbook.active.title = "אחר"
    workbook.active.append(["משהו"])
    sheet = workbook.create_sheet(SHEET_NAME)
    sheet.append(list(HEADERS))
    sheet.append(row())
    raw = io.BytesIO()
    workbook.save(raw)
    assert [p.policy_number for p in parse_har_habituach(raw.getvalue(), "x.xlsx").policies] == ["TM-1"]


def test_premium_types():
    rows = [
        row(policy="P-M", premium="100", premium_type="חודשית"),
        row(policy="P-Y", premium="1000", premium_type="שנתית"),  # 83.333.. -> 83.33
        row(policy="P-H", premium="600", premium_type="חצי שנתית"),
        row(policy="P-Q", premium="300", premium_type="רבעונית"),
        row(policy="P-O", premium="5000", premium_type="חד פעמית"),
        row(policy="P-U", premium="77", premium_type=""),
        row(policy="P-X", premium="לא ידוע", premium_type="חודשית"),
    ]
    result = parse_har_habituach(make_csv(rows), "x.csv")
    assert result.rejected == []
    assert all(p.monthly_deposit is None for p in result.policies)
    assert {p.policy_number: p.monthly_premium for p in result.policies} == {
        "P-M": Decimal("100.00"),
        "P-Y": Decimal("83.33"),
        "P-H": Decimal("100.00"),
        "P-Q": Decimal("100.00"),
        "P-O": None,
        "P-U": None,
        "P-X": None,
    }


def test_product_type_fallback_and_unknown_values():
    rows = [
        row(policy="A", product="", secondary="אובדן כושר עבודה"),  # falls back to the branch
        row(policy="B", product="", secondary="", main="ביטוח חיים"),
        row(policy="C", product="ביטוח חקלאי", secondary="", main="ביטוח כללי"),  # unknown but a plain category
        row(policy="D", product="תכנית 4471 של לקוח", secondary="", main=""),  # digits: not passed on
        row(policy="E", product="", secondary="", main=""),
    ]
    result = parse_har_habituach(make_csv(rows), "x.csv")
    assert {p.policy_number: p.product_type for p in result.policies} == {
        "A": "ביטוח אובדן כושר עבודה",
        "B": "ביטוח חיים",
        "C": "ביטוח חקלאי",
        "D": "אחר",
        "E": "אחר",
    }


def test_same_policy_number_at_two_companies_is_two_policies():
    rows = [row(company="תמר ביטוח"), row(company="אלון חברה לביטוח")]
    result = parse_har_habituach(make_csv(rows), "x.csv")
    assert result.rejected == []
    assert sorted(p.managing_company for p in result.policies) == ["אלון חברה לביטוח", "תמר ביטוח"]


def test_missing_company_is_rejected():
    result = parse_har_habituach(make_csv([row(company="")]), "x.csv")
    assert result.rejected == [RejectedRow("row 2", "missing_company")]
    assert result.policies == []


# --- unusable files ---------------------------------------------------------


def test_header_not_found():
    data = make_csv([row()], header=False)
    result = parse_har_habituach(data, "x.csv")
    assert result.clients == [] and result.policies == []
    assert result.rejected == [RejectedRow("document", "header_not_found")]
    assert DANA not in repr(result)


def test_header_only_template_gives_an_empty_result():
    result = parse_har_habituach(TEMPLATE.read_bytes(), TEMPLATE.name)
    assert (result.clients, result.policies, result.rejected) == ([], [], [])


@pytest.mark.parametrize(
    "data,filename",
    [
        (b"PK\x03\x04 this is not really a zip", "x.xlsx"),
        (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64, "old.xls"),
        (b"\x00\x01\x02 binary", "x.csv"),
        (b"anything", "old.XLS"),
    ],
)
def test_unsupported_or_broken_files(data, filename):
    result = parse_har_habituach(data, filename)
    assert result.clients == [] and result.policies == []
    assert result.rejected == [RejectedRow("document", "unsupported_format")]


def test_empty_file():
    result = parse_har_habituach(b"", "x.csv")
    assert result.rejected == [RejectedRow("document", "header_not_found")]
