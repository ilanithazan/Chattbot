"""Validation report: it must describe a file without repeating its content.
Synthetic fixtures only."""
from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
import sys

import openpyxl
import pytest
from lxml import etree

from app.importer import har_habituach as har
from app.importer import mislaka, validation
from app.importer.validation import build_report
from tests.importer import FIXTURES, ROOT, load_generator

gen = load_generator()
SCRIPT = ROOT / "scripts" / "validate_file.py"
ALL_FIXTURES = sorted((FIXTURES / "mislaka").glob("*.xml")) + sorted((FIXTURES / "har_habituach").glob("*.*"))
MISLAKA_FIXTURES = [p for p in ALL_FIXTURES if p.suffix == ".xml"]
HAR_FIXTURES = [p for p in ALL_FIXTURES if p.suffix != ".xml"]
XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"

IDS = [c["id"] for c in gen.CLIENTS.values()] + [gen.PASSPORT, gen.PASSPORT_RAW.strip(), gen.INVALID_ID]


def dump(report: dict) -> str:
    return json.dumps(report, ensure_ascii=False, indent=2)


def input_values(path) -> set[str]:
    """Every text value in the file: element texts and tails, attribute
    values, cell values. Not included: what belongs to the format itself or to
    our own vocabulary (the xsi:nil flag, the 11 expected column headers)."""
    values: set[str] = set()
    if path.suffix == ".xml":
        for element in etree.fromstring(path.read_bytes()).iter():
            values.add((element.text or "").strip())
            values.add((element.tail or "").strip())
            values.update(v for name, v in element.attrib.items() if name != XSI_NIL)
    elif path.suffix == ".xlsx":
        for sheet in openpyxl.load_workbook(path).worksheets:
            for row in sheet.iter_rows(values_only=True):
                for cell in row:
                    if cell is not None:
                        values.add(str(cell).strip())
                        if isinstance(cell, float):
                            values.add(f"{cell:.2f}")
    else:
        for row in csv.reader(io.StringIO(path.read_bytes().decode("utf-8-sig"), newline="")):
            values.update(cell.strip() for cell in row)
    return {v for v in values if v} - set(har.HEADERS)


def walk(node, path=()):
    """(path, string) for every key and every string leaf of the report."""
    if isinstance(node, dict):
        for key, value in node.items():
            yield path, key
            yield from walk(value, path + (key,))
    elif isinstance(node, list):
        for item in node:
            yield from walk(item, path)
    elif isinstance(node, str):
        yield path, node


def in_code_section(path) -> bool:
    return bool(path) and path[-1] in ("codes", "codes_not_in_xsd", "codes_not_interpreted_by_parser")


# --- nothing from the file reaches the report -------------------------------


@pytest.mark.parametrize("path", ALL_FIXTURES, ids=lambda p: p.name)
def test_no_input_value_appears_in_the_report(path):
    report = build_report(path.name, path.read_bytes())
    text = dump(report)
    values = input_values(path)
    assert len(values) > 20
    leaked = sorted(v for v in values if len(v) >= 4 and v in text)
    assert leaked == []
    assert path.name not in text and path.stem not in text
    for identifier in IDS:
        assert identifier not in text


@pytest.mark.parametrize("path", ALL_FIXTURES, ids=lambda p: p.name)
def test_codes_are_the_only_strings_that_come_from_the_input(path):
    report = build_report(path.name, path.read_bytes())
    values = input_values(path)
    for where, string in walk(report):
        if in_code_section(where):
            assert re.fullmatch(r"[0-9]{1,3}", string), where
        else:
            assert string not in values, where  # of any length
            assert not string.isdigit(), where


@pytest.mark.parametrize("path", MISLAKA_FIXTURES, ids=lambda p: p.name)
def test_element_names_in_the_report_come_from_the_xsds(path):
    pairs, _ = validation._xsd_vocabulary()
    names = {"/".join(k for k in pair if k) for pair in pairs}
    report = build_report(path.name, path.read_bytes())["mislaka"]
    assert report["elements"] and set(report["elements"]) <= names
    assert set(report["coded_fields"]) <= names
    assert report["unknown_elements"] == 0 and report["unknown_attributes"] == 0


def test_planted_values_do_not_appear():
    path = FIXTURES / "mislaka" / "hevrotbituah_alon.xml"
    source = path.read_bytes().decode("utf-8")
    planted = [
        gen.SENTINEL_REMARK,  # free text remark
        gen.SENTINEL_HOBBY,  # occupation / hobby free text
        gen.SENTINEL_CLAIM,  # claim
        gen.SENTINEL_LOADING,  # medical loading
        gen.SENTINEL_DISABILITY_PCT,
        gen.EMPLOYER_NAME,
        gen.EMPLOYER_ID,
        gen.CORPORATE_OWNER_NAME,
        gen.CORPORATE_OWNER_ID,
        gen.CORPORATE_OWNER_EMAIL,
        gen.AGENT_LICENSE,
        "AL-1000001",
        "D-42",
        "דנה",
        "בדיקה",
        "052-5550101",
        "example.test",
        "אלון",
    ]
    assert all(value in source for value in planted)
    text = dump(build_report(path.name, path.read_bytes()))
    assert [value for value in planted if value in text] == []

    path = FIXTURES / "har_habituach" / "HbResults-synthetic.xlsx"
    text = dump(build_report(path.name, path.read_bytes()))
    for value in (gen.SENTINEL_HAR_FREE_TEXT, "SENTINEL", "הערה חופשית", "HL-0000001", "88012345", "תמר", "ניתוח"):
        assert value not in text


def test_hostile_mislaka_content_is_counted_not_printed():
    source = (FIXTURES / "mislaka" / "kupotgemel_gefen.xml").read_bytes()
    hostile = (
        source.replace(b"<MIN>2</MIN>", b"<MIN>LEAK-VALUE-123456782</MIN>", 1)  # text in a code field
        .replace(b"<SUG-MUTZAR>4</SUG-MUTZAR>", b"<SUG-MUTZAR>4821</SUG-MUTZAR>", 1)  # 4 digits: not a code
        .replace(b"<SUG-MUTZAR>3</SUG-MUTZAR>", b"<SUG-MUTZAR>77</SUG-MUTZAR>", 1)  # a code we do not know
        .replace(b"<PTIRA>", b"<SECRET-ELEMENT-0544>x</SECRET-ELEMENT-0544><PTIRA>", 1)
        .replace(b"<ERETZ>", b'<ERETZ secretattr="ATTR-VALUE-9911">', 1)
    )
    assert hostile != source
    report = build_report("x.xml", hostile)
    text = dump(report)
    for value in ("LEAK", "123456782", "4821", "SECRET", "0544", "secretattr", "ATTR-VALUE", "9911"):
        assert value not in text
    section = report["mislaka"]
    assert section["well_formed"] and not section["xsd_valid"]
    assert section["unknown_elements"] == 1 and section["unknown_attributes"] == 1
    gender = section["coded_fields"]["YeshutLakoach/MIN"]
    assert gender["non_code_value"] == 1
    product = section["coded_fields"]["NetuneiMutzar/SUG-MUTZAR"]
    assert product["non_code_value"] == 1
    assert product["codes"]["77"] == 1
    assert product["codes_not_in_xsd"] == ["77"] and product["codes_not_interpreted_by_parser"] == ["77"]
    # XSD errors: line and lxml type name only
    errors = section["xsd"][section["schema_tried_first"]]
    assert errors["error_count"] >= 4
    for error in errors["errors"]:
        assert set(error) == {"line", "type"}
        assert isinstance(error["line"], int) and re.fullmatch(r"[A-Z0-9_]+", error["type"])
    # the strict parser refuses the file; the lenient pass still reports what it would read
    assert section["parser"]["rejected_by_reason"] == {"schema_invalid": 1}
    assert section["parser"]["policies"] == 0
    assert section["parser_ignoring_xsd"]["policies"] == 5


def test_error_list_is_capped(monkeypatch):
    monkeypatch.setattr(validation, "MAX_ERRORS", 2)
    source = (FIXTURES / "mislaka" / "kupotgemel_gefen.xml").read_bytes()
    broken = source.replace(b"<MIN>", b"<MIN>X")
    first = build_report("x.xml", broken)["mislaka"]["xsd"]["kupotgemel"]
    assert first["error_count"] > 2
    assert len(first["errors"]) == 2 and first["error_list_truncated"] is True


# --- what the report says ---------------------------------------------------


def test_mislaka_report_content():
    path = FIXTURES / "mislaka" / "hevrotbituah_alon.xml"
    report = build_report(path.name, path.read_bytes())
    assert report["detected_kind"] == "mislaka_xml"
    assert report["size_bytes"] == path.stat().st_size
    assert report["contains_cell_values"] is False and "warning" not in report
    section = report["mislaka"]
    assert (section["well_formed"], section["xsd_valid"], section["schema_kind"]) == (True, True, "hevrotbituah")
    assert section["xsd"]["hevrotbituah"] == {
        "valid": True,
        "error_count": 0,
        "errors_by_type": {},
        "errors": [],
        "error_list_truncated": False,
    }
    assert section["coded_fields"]["NetuneiMutzar/SUG-MUTZAR"]["codes"] == {"1": 2, "5": 1, "6": 2}
    assert section["coded_fields"]["PirteiKisuiBeMutzar/SUG-KISUY-BITOCHI"]["codes"] == {
        "1": 4, "5": 1, "6": 1, "7": 1, "8": 1,
    }
    assert section["coded_fields"]["YeshutLakoach/SUG-MEZAHE-LAKOACH"]["codes"] == {"1": 4, "3": 1}
    assert section["elements"]["YeshutLakoach/SHEM-PRATI"] == {"count": 5, "empty_or_nil": 1}
    assert section["elements"]["HeshbonOPolisa/MPR-MEFITZ-BE-YATZRAN"] == {"count": 5, "empty_or_nil": 0}

    parser = section["parser"]
    assert (parser["clients"], parser["policies"], parser["rejected_count"]) == (3, 5, 0)
    fields = parser["policy_fields"]
    assert fields["balance"] == {"filled": 3, "missing": 2}
    assert fields["monthly_deposit"] == {"filled": 2, "missing": 3}
    assert fields["monthly_premium"] == {"filled": 2, "missing": 3}
    assert fields["owner"] == {"filled": 1, "missing": 4}
    assert fields["owner_id_type"] == {"israeli_id": 1}
    assert fields["distributor_number"] == {"filled": 5, "missing": 0}
    assert fields["deposit_fee_source"] == {"none": 3, "structure": 2}
    assert fields["accumulation_fee_source"] == {"none": 2, "structure": 3}
    assert fields["product_type"] == {"managers_insurance": 2, "risk_insurance": 2, "savings_policy": 1}
    assert fields["status_value"] == {"active": 4, "inactive": 1}
    assert parser["client_fields"]["first_name"] == {"filled": 2, "missing": 1}  # insured who is not the owner
    coverages = parser["coverages"]
    assert coverages["coverage_type"] == {
        "critical_illness": 1, "death": 4, "premium_waiver": 1, "work_incapacity": 1,
    }
    assert coverages["payout_type"] == {"lump_sum": 5, "monthly": 1, "none": 1}
    assert coverages["payout_type_source"] == {"file": 6, "none": 1}
    assert "parser_ignoring_xsd" not in section


def test_mislaka_rejections_are_reported_as_location_and_reason():
    path = FIXTURES / "mislaka" / "kupotgemel_dirty.xml"
    parser = build_report(path.name, path.read_bytes())["mislaka"]["parser"]
    assert parser["rejected_by_reason"] == {
        "duplicate_policy": 1,
        "invalid_id_check_digit": 1,
        "missing_id": 1,
        "missing_policy_number": 1,
        "unsupported_id_type": 1,
    }
    assert all(set(r) == {"location", "reason"} for r in parser["rejected"])
    assert all(r["location"].startswith("YeshutYatzran[1]/Mutzarim/Mutzar[") for r in parser["rejected"])


def test_schema_invalid_fixture():
    path = FIXTURES / "mislaka" / gen.SCHEMA_INVALID_FILE
    section = build_report(path.name, path.read_bytes())["mislaka"]
    assert section["well_formed"] and not section["xsd_valid"] and section["schema_kind"] is None
    assert section["schema_tried_first"] == "kupotgemel"
    assert section["xsd"]["kupotgemel"]["errors"] == [{"line": 123, "type": "SCHEMAV_ELEMENT_CONTENT"}]
    assert section["parser"]["rejected"] == [{"location": "line 123", "reason": "schema_invalid"}]
    assert section["parser_ignoring_xsd"]["policies"] == 5


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_har_habituach_report_content(suffix):
    path = FIXTURES / "har_habituach" / f"HbResults-synthetic{suffix}"
    report = build_report(path.name, path.read_bytes())
    assert report["detected_kind"] == f"har_habituach_{suffix[1:]}"
    assert report["contains_cell_values"] is False and "warning" not in report
    section = report["har_habituach"]
    assert "vocabulary" not in section
    assert section["header_found"] and section["header_row"] == 4
    assert section["expected_headers_found"] == list(har.HEADERS)
    assert section["expected_headers_missing"] == []
    assert section["unexpected_header_count"] == 0
    assert section["data_rows"] == 10
    assert section["columns"]["column_1"] == {"header": har.COL_ID, "present": True, "filled": 10, "empty": 0}
    assert section["columns"]["column_7"]["filled"] == 3  # the free text column: counted only
    assert section["id_numbers"] == {"valid": 10}
    assert section["premium"] == {"number": 10}
    assert section["premium_type"] == {"monthly": 6, "unrecognised": 1, "yearly": 3}  # one-off: no label
    assert section["insurance_period"] == {"start_date_found": 10}
    assert section["product_classification"] == {
        "critical_illness_insurance": 1,
        "dental_insurance": 1,
        "health_insurance": 1,
        "home_insurance": 1,
        "long_term_care_insurance": 1,
        "mortgage_life_insurance": 1,
        "personal_accident_insurance": 1,
        "risk_insurance": 2,
        "work_incapacity_insurance": 1,
    }
    parser = section["parser"]
    assert (parser["clients"], parser["policies"], parser["rejected_count"]) == (3, 9, 0)
    assert parser["policy_fields"]["monthly_premium"] == {"filled": 8, "missing": 1}
    assert parser["policy_fields"]["monthly_deposit"] == {"filled": 0, "missing": 9}
    if suffix == ".xlsx":
        assert (section["sheet_count"], section["expected_sheet_name_found"]) == (1, True)
    else:
        assert (section["encoding"], section["delimiter"]) == ("utf-8-sig", "comma")


def test_har_habituach_dirty_report():
    path = FIXTURES / "har_habituach" / "HbResults-synthetic-dirty.csv"
    section = build_report(path.name, path.read_bytes())["har_habituach"]
    assert section["id_numbers"] == {"empty": 1, "invalid": 1, "valid": 4}
    assert section["columns"]["column_10"]["empty"] == 1
    assert section["parser"]["rejected"] == [
        {"location": "row 6", "reason": "missing_id"},
        {"location": "row 7", "reason": "invalid_id_check_digit"},
        {"location": "row 8", "reason": "missing_policy_number"},
        {"location": "row 9", "reason": "duplicate_policy"},
    ]


def _csv(header: list[str], rows: list[list[str]]) -> bytes:
    text = io.StringIO(newline="")
    writer = csv.writer(text)
    writer.writerow(header)
    writer.writerows(rows)
    return text.getvalue().encode("utf-8")


def _row(**changes) -> list[str]:
    values = dict(zip(har.HEADERS, [
        gen.CLIENTS["dana"]["id"], "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", "תמר ביטוח",
        "01/05/2022 - 30/04/2042", "", "100.00", "חודשית", "TM-1", "אישי",
    ]))
    values.update(changes)
    return [values[h] for h in har.HEADERS]


def test_unexpected_headers_and_unrecognised_cells_are_counted_not_printed():
    header = list(har.HEADERS) + ["SECRET-COLUMN-NAME"]
    rows = [
        _row() + ["x"],
        _row(**{har.COL_PRODUCT: "מוצר לא מוכר", har.COL_SECONDARY_BRANCH: "", har.COL_MAIN_BRANCH: "",
                har.COL_PREMIUM_TYPE: "תשלום משונה", har.COL_PERIOD: "ללא תאריך",
                har.COL_PREMIUM: "הרבה", har.COL_POLICY: "TM-2"}) + ["y"],
        _row(**{har.COL_PRODUCT: "תכנית 4471 של SECRETNAME", har.COL_SECONDARY_BRANCH: "",
                har.COL_MAIN_BRANCH: "", har.COL_POLICY: "TM-3"}) + ["z"],
    ]
    report = build_report("export.csv", _csv(header, rows))
    section = report["har_habituach"]
    assert section["unexpected_header_count"] == 1
    assert section["product_classification"] == {
        "risk_insurance": 1,
        "unrecognised_passed_on_as_written": 1,
        "unrecognised_replaced_by_other": 1,
    }
    assert section["premium_type"] == {"monthly": 2, "unrecognised": 1}
    assert section["premium"] == {"not_a_number": 1, "number": 2}
    assert section["insurance_period"] == {"no_date_found": 1, "start_date_found": 2}
    assert section["parser"]["policy_fields"]["product_type"] == {
        "other": 1, "risk_insurance": 1, "unrecognised": 1,
    }
    text = dump(report)
    for value in ("SECRET", "מוצר לא מוכר", "תשלום משונה", "ללא תאריך", "הרבה", "4471", "TM-"):
        assert value not in text


def test_missing_headers_are_named_and_nothing_else():
    keep = [h for h in har.HEADERS if h not in (har.COL_POLICY, har.COL_PREMIUM)]
    positions = [har.HEADERS.index(h) for h in keep]
    data = _csv(keep, [[_row()[i] for i in positions]])
    report = build_report("export.csv", data)
    section = report["har_habituach"]
    assert section["header_found"] is False
    assert section["expected_headers_missing"] == [har.COL_PREMIUM, har.COL_POLICY]
    assert section["expected_headers_found"] == keep
    assert section["parser"]["rejected"] == [{"location": "document", "reason": "header_not_found"}]
    text = dump(report)
    assert gen.CLIENTS["dana"]["id"] not in text and "תמר" not in text


# --- --show-vocabulary ------------------------------------------------------


def test_show_vocabulary_lists_only_the_category_columns():
    long_value = "ערך ארוך מאוד " * 4
    rows = [
        _row(),
        _row(**{har.COL_POLICY: "TM-2", har.COL_PRODUCT: "תכנית 4471", har.COL_CLASSIFICATION: long_value}),
        _row(**{har.COL_POLICY: "TM-3", har.COL_DETAILS: "SECRET-FREE-TEXT", har.COL_MAIN_BRANCH: "ביטוח כללי"}),
    ]
    data = _csv(list(har.HEADERS), rows)
    assert len(long_value.strip()) > 40
    report = build_report("export.csv", data, show_vocabulary=True)
    assert report["contains_cell_values"] is True
    assert "cell values" in report["warning"]
    vocabulary = report["har_habituach"]["vocabulary"]
    assert {entry["header"] for entry in vocabulary.values()} == {
        har.COL_MAIN_BRANCH, har.COL_SECONDARY_BRANCH, har.COL_PRODUCT, har.COL_PREMIUM_TYPE, har.COL_CLASSIFICATION,
    }
    by_header = {entry["header"]: entry for entry in vocabulary.values()}
    assert by_header[har.COL_MAIN_BRANCH]["values"] == {"ביטוח חיים": 2, "ביטוח כללי": 1}
    assert by_header[har.COL_PREMIUM_TYPE]["values"] == {"חודשית": 3}
    assert by_header[har.COL_PRODUCT]["values"] == {"ביטוח חיים - ריסק": 2}
    assert by_header[har.COL_PRODUCT]["cells_skipped"] == 1  # the value with digits
    assert by_header[har.COL_CLASSIFICATION]["values"] == {"אישי": 2}
    assert by_header[har.COL_CLASSIFICATION]["cells_skipped"] == 1  # longer than 40 characters
    text = dump(report)
    for value in (gen.CLIENTS["dana"]["id"], "TM-", "תמר", "SECRET", "4471", "ארוך", "01/05/2022", "100"):
        assert value not in text

    default = build_report("export.csv", data)
    assert "vocabulary" not in default["har_habituach"] and "warning" not in default
    assert "ביטוח חיים" not in dump(default)


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_show_vocabulary_on_the_fixture_has_no_identifier(suffix):
    path = FIXTURES / "har_habituach" / f"HbResults-synthetic{suffix}"
    report = build_report(path.name, path.read_bytes(), show_vocabulary=True)
    text = dump(report)
    allowed = set()
    for entry in report["har_habituach"]["vocabulary"].values():
        allowed |= set(entry["values"])
    assert "ביטוח בריאות" in allowed
    leaked = sorted(v for v in input_values(path) - allowed if len(v) >= 4 and v in text)
    assert leaked == []
    for value in IDS + ["AL-1000001", "HL-0000001", "88012345", "תמר", "אלון", "SENTINEL"]:
        assert value not in text


@pytest.mark.parametrize("path", MISLAKA_FIXTURES, ids=lambda p: p.name)
def test_show_vocabulary_changes_nothing_for_mislaka(path):
    data = path.read_bytes()
    assert build_report(path.name, data, show_vocabulary=True) == build_report(path.name, data)


# --- broken input -----------------------------------------------------------


@pytest.mark.parametrize(
    "filename,data,kind",
    [
        ("a.xml", b"<Mimshak><SHEM-PRATI>SECRETNAME-123456782</SHEM", "mislaka_xml"),
        ("a.xml", b"SECRETNAME-123456782 is not xml", "mislaka_xml"),
        ("a.xml", b'<!DOCTYPE a [<!ENTITY x "SECRETNAME-123456782">]><a>&x;</a>', "mislaka_xml"),
        ("a.xml", b"<Other><SECRETNAME-123456782/></Other>", "mislaka_xml"),
        ("a.xlsx", b"PK\x03\x04 SECRETNAME-123456782", "har_habituach_xlsx"),
        ("a.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 SECRETNAME-123456782", "old_xls_not_supported"),
        ("a.csv", b"SECRETNAME-123456782,\x00\x01\x02", "har_habituach_csv"),
        ("a.csv", "SECRETNAME-123456782,שלום\n1,2\n".encode(), "har_habituach_csv"),
        ("123456782-SECRETNAME.bin", b"", "empty"),
        ("", b"\xff\xfe\x00\x00 SECRETNAME-123456782", "mislaka_xml"),
    ],
)
def test_broken_input_gives_a_report_without_content(filename, data, kind):
    report = build_report(filename, data)
    assert report["detected_kind"] == kind
    assert report["size_bytes"] == len(data)
    text = dump(report)
    for value in ("SECRETNAME", "123456782", "Traceback", "שלום"):
        assert value not in text
    json.loads(text)


def test_malformed_xml_reports_line_and_type_only():
    report = build_report("a.xml", b"<Mimshak>\n<SHEM-PRATI>SECRETNAME</SHEM\n")["mislaka"]
    assert report["well_formed"] is False
    assert report["syntax"]["error_count"] >= 1
    for error in report["syntax"]["errors"]:
        assert set(error) == {"line", "type"} and re.fullmatch(r"[A-Z0-9_]+", error["type"])


def test_doctype_is_reported_and_the_file_is_not_read_further():
    report = build_report("a.xml", b'<!DOCTYPE Mimshak [<!ENTITY x SYSTEM "file:///etc/passwd">]><Mimshak>&x;</Mimshak>')
    assert report["mislaka"] == {
        "well_formed": False,
        "doctype_present": True,
        "schema_kind": None,
        "xsd_valid": False,
    }


# --- our labels are never printed in Hebrew ---------------------------------


def test_every_parser_label_has_an_ascii_name():
    products = set(mislaka.PRODUCT_TYPES.values()) | {mislaka.PRODUCT_OLD_PENSION}
    products |= {display for _k, display in har.PRODUCT_KEYWORDS} | {label for _k, label in har.HEALTH_LABELS}
    assert products <= set(validation.PRODUCT_SLUGS)
    coverages = set(mislaka.COVERAGE_TYPES.values()) | set(mislaka.UMBRELLA_COVERAGE_TYPES.values())
    coverages |= {display for _k, display in har.COVERAGE_KEYWORDS} | {"שארים"}
    assert coverages <= set(validation.COVERAGE_SLUGS)
    for name in list(validation.PRODUCT_SLUGS.values()) + list(validation.COVERAGE_SLUGS.values()):
        assert name.isascii()


@pytest.mark.parametrize("path", ALL_FIXTURES, ids=lambda p: p.name)
def test_the_only_hebrew_in_a_default_report_is_the_expected_headers(path):
    report = build_report(path.name, path.read_bytes())
    for _where, string in walk(report):
        if not string.isascii():
            assert string in har.HEADERS


# --- command line -----------------------------------------------------------


def run_cli(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, cwd=ROOT)


def test_cli_prints_the_report_and_never_the_file_name(tmp_path):
    source = FIXTURES / "mislaka" / "kupotgemel_gefen.xml"
    secret_dir = tmp_path / "client-123456782"
    secret_dir.mkdir()
    copy = secret_dir / "SECRETNAME_123456782.xml"
    shutil.copy(source, copy)
    done = run_cli(copy)
    assert done.returncode == 0 and done.stderr == ""
    assert json.loads(done.stdout) == build_report("x.xml", source.read_bytes())
    assert "SECRETNAME" not in done.stdout and "123456782" not in done.stdout
    assert sorted(p.name for p in secret_dir.iterdir()) == [copy.name]  # nothing else written


def test_cli_out_and_show_vocabulary(tmp_path):
    source = FIXTURES / "har_habituach" / "HbResults-synthetic.csv"
    out = tmp_path / "report-SECRETNAME.json"
    done = run_cli(source, "--out", out, "--show-vocabulary")
    assert done.returncode == 0
    assert done.stdout.strip() == "report written" and done.stderr == ""
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report == build_report(source.name, source.read_bytes(), show_vocabulary=True)
    assert report["contains_cell_values"] is True and "warning" in report


@pytest.mark.parametrize("target", ["missing-SECRETNAME-123456782.xml", "."])
def test_cli_on_something_that_is_not_a_file(tmp_path, target):
    done = run_cli(tmp_path / target if target != "." else tmp_path)
    assert done.returncode == 2
    report = json.loads(done.stdout)
    assert report["error"] == "cannot_read_file"
    assert set(report) == {"report_version", "error", "error_type"}
    for stream in (done.stdout, done.stderr):
        assert "SECRETNAME" not in stream and "123456782" not in stream and "Traceback" not in stream
        assert str(tmp_path) not in stream
