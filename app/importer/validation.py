"""Validation report for a real Mislaka or Har HaBituach file.

``build_report(filename, data)`` describes how well a file fits the parsers
without repeating anything that is written in it. It is meant to be run on a
real file on the owner's own machine (``scripts/validate_file.py``) and the
result sent back, so the report holds only:

* counts, sizes, line numbers and row numbers;
* names that come from our side: XSD element names, the 11 expected column
  headers, lxml error type names, rejection reasons and our own labels;
* codes of coded fields, and only when they are 1-3 digits long.

It never holds the file name, a cell value, an element text, an attribute
value, an lxml error message, or the name of an element or column that is not
in our vocabulary. The single exception is ``show_vocabulary=True``, which
lists the distinct values of five category columns of a Har HaBituach file
and marks the report with a warning.

No database, no network, no logging, no files written.
"""
from __future__ import annotations

import io
import re
from collections import Counter
from functools import lru_cache
from typing import Any

from lxml import etree

from app.dlp.israeli_id import is_valid_israeli_id
from app.importer import har_habituach as har
from app.importer import mislaka
from app.importer.model import (
    COVERAGE_ACCIDENTAL_DEATH,
    COVERAGE_ACCIDENTAL_DISABILITY,
    COVERAGE_CRITICAL_ILLNESS,
    COVERAGE_DEATH,
    COVERAGE_DEATH_AND_INCAPACITY,
    COVERAGE_DISABILITY,
    COVERAGE_OTHER,
    COVERAGE_PERSONAL_ACCIDENTS,
    COVERAGE_PREMIUM_WAIVER,
    COVERAGE_SURVIVORS,
    COVERAGE_WORK_INCAPACITY,
    FEE_ACTUAL,
    FEE_STRUCTURE,
    ID_ISRAELI,
    ID_PASSPORT,
    PAYOUT_LUMP_SUM,
    PAYOUT_MONTHLY,
    PRODUCT_OTHER,
    REJECTION_REASONS,
    SOURCE_DEFAULT,
    SOURCE_FILE,
    STATUS_ACTIVE,
    STATUS_INACTIVE,
    ParseResult,
)

REPORT_VERSION = 1
MAX_ERRORS = 50
MAX_REJECTIONS = 200
MAX_VOCABULARY = 200

KIND_MISLAKA = "mislaka_xml"
KIND_HAR_XLSX = "har_habituach_xlsx"
KIND_HAR_CSV = "har_habituach_csv"
KIND_OLD_XLS = "old_xls_not_supported"
KIND_EMPTY = "empty"

VOCABULARY_WARNING = (
    "This report was made with --show-vocabulary: the section 'vocabulary' lists cell values "
    "of the category columns. Read it before sending the report to anyone."
)

UNRECOGNISED = "unrecognised"
_CODE = re.compile(r"[0-9]{1,3}")
_XS = "{http://www.w3.org/2001/XMLSchema}"

# Our Hebrew display strings are not printed either: a cell or element of the
# file can hold the very same words. The report uses these ASCII names.
PRODUCT_SLUGS = {
    "ביטוח מנהלים": "managers_insurance",
    "קרן פנסיה": "pension_fund",
    "קרן פנסיה ותיקה": "old_pension_fund",
    "קופת גמל": "provident_fund",
    "קרן השתלמות": "study_fund",
    "פוליסת חיסכון": "savings_policy",
    "ביטוח סיכון": "risk_insurance",
    "ביטוח חיים למשכנתא": "mortgage_life_insurance",
    "ביטוח סיכון קולקטיבי": "group_risk_insurance",
    "קופת גמל להשקעה": "investment_provident_fund",
    "חיסכון לכל ילד": "child_savings",
    "ביטוח אובדן כושר עבודה": "work_incapacity_insurance",
    "ביטוח תאונות אישיות": "personal_accident_insurance",
    "ביטוח דירה": "home_insurance",
    "ביטוח רכב": "car_insurance",
    "ביטוח נסיעות": "travel_insurance",
    "ביטוח חיים": "life_insurance",
    "ביטוח בריאות": "health_insurance",
    "ביטוח סיעודי": "long_term_care_insurance",
    "ביטוח שיניים": "dental_insurance",
    "ביטוח מחלות קשות": "critical_illness_insurance",
    PRODUCT_OTHER: "other",
}
COVERAGE_SLUGS = {
    COVERAGE_DEATH: "death",
    COVERAGE_ACCIDENTAL_DEATH: "accidental_death",
    COVERAGE_DISABILITY: "disability",
    COVERAGE_ACCIDENTAL_DISABILITY: "accidental_disability",
    COVERAGE_WORK_INCAPACITY: "work_incapacity",
    COVERAGE_DEATH_AND_INCAPACITY: "death_and_work_incapacity",
    COVERAGE_PREMIUM_WAIVER: "premium_waiver",
    COVERAGE_SURVIVORS: "survivors",
    COVERAGE_PERSONAL_ACCIDENTS: "personal_accidents",
    COVERAGE_CRITICAL_ILLNESS: "critical_illness",
    COVERAGE_OTHER: "other",
}
STATUS_SLUGS = {STATUS_ACTIVE: "active", STATUS_INACTIVE: "inactive"}
_FIXED = {
    None: "none",
    FEE_STRUCTURE: FEE_STRUCTURE,
    FEE_ACTUAL: FEE_ACTUAL,
    PAYOUT_MONTHLY: PAYOUT_MONTHLY,
    PAYOUT_LUMP_SUM: PAYOUT_LUMP_SUM,
    SOURCE_FILE: SOURCE_FILE,
    SOURCE_DEFAULT: SOURCE_DEFAULT,
    ID_ISRAELI: ID_ISRAELI,
    ID_PASSPORT: ID_PASSPORT,
}
PREMIUM_TYPE_SLUGS = {1: "monthly", 3: "quarterly", 6: "half_yearly", 12: "yearly"}
DELIMITER_NAMES = {",": "comma", ";": "semicolon", "\t": "tab"}

# Coded Mislaka elements the parser interprets: (parent, element) -> the codes
# the parser gives a meaning to (None: every code of the XSD is acceptable).
CODED_FIELDS: dict[tuple[str, str], frozenset[str] | None] = {
    ("NetuneiMutzar", "SUG-MUTZAR"): frozenset(mislaka.PRODUCT_TYPES),
    ("HeshbonOPolisa", "STATUS-POLISA-O-CHESHBON"): frozenset(mislaka.STATUSES) | {"10"},
    ("HeshbonOPolisa", "PENSIA-VATIKA-O-HADASHA"): None,
    ("NetuneiAmitOmevutach", "KOD-ZIHUY-LAKOACH"): frozenset(mislaka.ID_TYPES),
    ("YeshutLakoach", "SUG-MEZAHE-LAKOACH"): frozenset(mislaka.ID_TYPES) | {"3", "4"},
    ("YeshutLakoach", "MIN"): frozenset(mislaka.GENDERS) | {"3"},
    ("YeshutLakoach", "MATZAV-MISHPACHTI"): frozenset(mislaka.MARITAL_STATUSES) | {"0", "5"},
    ("YeshutNimaansofi", "KOD-NIMAAN"): None,
    ("YeshutNimaansofi", "SUG-MEZAHE-NIMAAN"): None,
    ("PirteiKisuiBeMutzar", "SUG-KISUY-BITOCHI"): frozenset(mislaka.COVERAGE_TYPES) | {"8"},
    ("PirteiKisuiBeMutzar", "OFEN-TASHLUM-SCHUM-BITUACH"): None,
    ("PirteiKisuiBeMutzar", "SCHUM-SHEUR"): None,
    ("PirteiKisuiBeMutzar", "SUG-MEVUTACH"): None,
    ("PerutMitryot", "KAYAM-KISUY-BITUCHI-COLECTIVI-LEAMITIM"): None,
    ("PerutMitryot", "KOD-SUG-MUTZAR-BITUACH"): frozenset(mislaka.UMBRELLA_COVERAGE_TYPES),
    ("PerutMivneDmeiNihul", "SUG-HOTZAA"): None,
    ("PerutPirteiHafkadaAchrona", "SUG-HAFKADA"): None,
    ("NetuneiGvia", "TADIRUT-TASHLUM"): None,
    ("PirteiOved", "STATUS-MAASIK"): None,
}


# --- shared -----------------------------------------------------------------


def _slug(mapping: dict, value: object) -> str:
    return mapping.get(value, UNRECOGNISED)


def _filled(items: list, attribute: str) -> dict[str, int]:
    filled = sum(1 for item in items if getattr(item, attribute) is not None)
    return {"filled": filled, "missing": len(items) - filled}


def _distribution(values: list[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def _parser_outcome(result: ParseResult) -> dict[str, Any]:
    """What the parser made of the file: counts only, plus the rejections
    (their locations are element paths / row numbers written by the parser)."""
    policies, clients = result.policies, result.clients
    coverages = [c for p in policies for c in p.coverages]
    reasons = [r.reason if r.reason in REJECTION_REASONS else UNRECOGNISED for r in result.rejected]
    return {
        "clients": len(clients),
        "policies": len(policies),
        "rejected_count": len(result.rejected),
        "rejected_by_reason": _distribution(reasons),
        "rejected": [
            {"location": r.location, "reason": reason}
            for r, reason in list(zip(result.rejected, reasons))[:MAX_REJECTIONS]
        ],
        "rejected_list_truncated": len(result.rejected) > MAX_REJECTIONS,
        "client_fields": {
            "id_type": _distribution([_slug(_FIXED, c.id_type) for c in clients]),
            **{
                name: _filled(clients, name)
                for name in (
                    "first_name",
                    "last_name",
                    "phone",
                    "email",
                    "address",
                    "date_of_birth",
                    "gender",
                    "marital_status",
                    "num_children",
                )
            },
        },
        "policy_fields": {
            **{
                name: _filled(policies, name)
                for name in (
                    "status",
                    "balance",
                    "monthly_deposit",
                    "monthly_premium",
                    "deposit_fee_pct",
                    "accumulation_fee_pct",
                    "investment_track",
                    "join_date",
                    "agent_license",
                    "distributor_number",
                    "owner",
                )
            },
            "client_id_type": _distribution([_slug(_FIXED, p.client_id_type) for p in policies]),
            "product_type": _distribution([_slug(PRODUCT_SLUGS, p.product_type) for p in policies]),
            "status_value": _distribution(
                [_slug(STATUS_SLUGS, p.status) if p.status else "none" for p in policies]
            ),
            "deposit_fee_source": _distribution([_slug(_FIXED, p.deposit_fee_source) for p in policies]),
            "accumulation_fee_source": _distribution(
                [_slug(_FIXED, p.accumulation_fee_source) for p in policies]
            ),
            "owner_id_type": _distribution([_slug(_FIXED, p.owner.id_type) for p in policies if p.owner]),
        },
        "coverages": {
            "total": len(coverages),
            "policies_with_coverages": sum(1 for p in policies if p.coverages),
            "policies_without_coverages": sum(1 for p in policies if not p.coverages),
            "most_on_one_policy": max((len(p.coverages) for p in policies), default=0),
            "coverage_type": _distribution([_slug(COVERAGE_SLUGS, c.coverage_type) for c in coverages]),
            "amount": _filled(coverages, "amount"),
            "payout_type": _distribution([_slug(_FIXED, c.payout_type) for c in coverages]),
            "payout_type_source": _distribution([_slug(_FIXED, c.payout_type_source) for c in coverages]),
        },
    }


# --- Mislaka ----------------------------------------------------------------


@lru_cache(maxsize=1)
def _xsd_vocabulary() -> tuple[frozenset[tuple[str | None, str]], dict[tuple[str, str], frozenset[str]]]:
    """((parent, element) pairs of the four XSDs, enumerations of the coded fields)."""
    pairs: set[tuple[str | None, str]] = set()
    enumerations: dict[tuple[str, str], set[str]] = {}
    for kind in mislaka.SCHEMA_KINDS:
        path = mislaka.SCHEMA_DIR / f"mivneachid_holdings_{kind}_xsd_schema_009.xsd"
        xsd = etree.fromstring(path.read_bytes(), mislaka._parser())
        for element in xsd.iter(_XS + "element"):
            parent = next((a.get("name") for a in element.iterancestors(_XS + "element")), None)
            key = (parent, element.get("name"))
            pairs.add(key)
            if key in CODED_FIELDS:
                enumerations.setdefault(key, set()).update(
                    e.get("value") for e in element.iter(_XS + "enumeration")
                )
    return frozenset(pairs), {k: frozenset(v) for k, v in enumerations.items()}


def _errors(log) -> dict[str, Any]:
    """Line number and lxml error type name only. The message text is never
    used: it quotes the offending value."""
    entries = list(log)
    return {
        "error_count": len(entries),
        "errors_by_type": _distribution([str(e.type_name) for e in entries]),
        "errors": [{"line": int(e.line), "type": str(e.type_name)} for e in entries[:MAX_ERRORS]],
        "error_list_truncated": len(entries) > MAX_ERRORS,
    }


def _is_empty(element: etree._Element) -> bool:
    if element.get(mislaka._XSI_NIL) == "true":
        return True
    return len(element) == 0 and not (element.text or "").strip()


def _mislaka_structure(root: etree._Element) -> dict[str, Any]:
    pairs, enumerations = _xsd_vocabulary()
    counts: dict[str, list[int]] = {}
    codes: dict[tuple[str, str], dict[str, Any]] = {
        key: {"codes": Counter(), "empty_or_nil": 0, "non_code_value": 0} for key in CODED_FIELDS
    }
    unknown_elements = 0
    unknown_attributes = 0
    for element in root.iter():
        if not isinstance(element.tag, str):
            continue
        unknown_attributes += sum(1 for name in element.attrib if name != mislaka._XSI_NIL)
        parent = element.getparent()
        key = (parent.tag if parent is not None else None, element.tag)
        if key not in pairs:
            unknown_elements += 1  # its name is not ours to print
            continue
        entry = counts.setdefault("/".join(k for k in key if k), [0, 0])
        entry[0] += 1
        empty = _is_empty(element)
        entry[1] += empty
        if key in codes:
            text = (element.text or "").strip()
            if empty:
                codes[key]["empty_or_nil"] += 1
            elif _CODE.fullmatch(text):
                codes[key]["codes"][text] += 1
            else:
                codes[key]["non_code_value"] += 1

    coded: dict[str, Any] = {}
    for key, found in codes.items():
        seen = sorted(found["codes"], key=lambda code: (len(code), code))
        interpreted = CODED_FIELDS[key]
        coded["/".join(key)] = {
            "codes": {code: found["codes"][code] for code in seen},
            "empty_or_nil": found["empty_or_nil"],
            "non_code_value": found["non_code_value"],
            "codes_not_in_xsd": [c for c in seen if c not in enumerations.get(key, frozenset())],
            "codes_not_interpreted_by_parser": (
                [c for c in seen if c not in interpreted] if interpreted is not None else []
            ),
        }
    return {
        "unknown_elements": unknown_elements,
        "unknown_attributes": unknown_attributes,
        "coded_fields": coded,
        "elements": {name: {"count": n, "empty_or_nil": e} for name, (n, e) in sorted(counts.items())},
    }


def _mislaka_report(data: bytes) -> dict[str, Any]:
    report: dict[str, Any] = {
        "well_formed": False,
        "doctype_present": False,
        "schema_kind": None,
        "xsd_valid": False,
    }
    if b"<!DOCTYPE" in data[:65536]:
        report["doctype_present"] = True
        return report
    try:
        root = etree.fromstring(data, mislaka._parser())
    except etree.XMLSyntaxError as exc:
        report["syntax"] = _errors(exc.error_log)
        return report
    except ValueError:
        return report
    tree = root.getroottree()
    if tree.docinfo.internalDTD is not None or tree.docinfo.doctype:
        report["doctype_present"] = True
        return report
    report["well_formed"] = True

    candidates = mislaka._candidates(root)
    report["schema_tried_first"] = candidates[0]
    results: dict[str, Any] = {}
    for kind in candidates:
        schema = mislaka._schema(kind)
        valid = bool(schema.validate(tree))
        results[kind] = {"valid": valid, **_errors(schema.error_log if not valid else [])}
        if valid and report["schema_kind"] is None:
            report["schema_kind"] = kind
    report["xsd_valid"] = report["schema_kind"] is not None
    # Full error list only for the schema the file most likely follows.
    report["xsd"] = {
        kind: (result if kind == candidates[0] else {k: result[k] for k in ("valid", "error_count")})
        for kind, result in results.items()
    }
    report.update(_mislaka_structure(root))
    report["parser"] = _parser_outcome(mislaka.parse_mislaka(data))
    if not report["xsd_valid"]:
        # What the parser would read if the XSD check were skipped.
        try:
            report["parser_ignoring_xsd"] = _parser_outcome(mislaka._extract(root))
        except Exception as exc:  # noqa: BLE001 - an invalid structure may break extraction
            report["parser_ignoring_xsd"] = {"failed": type(exc).__name__}
    return report


# --- Har HaBituach ----------------------------------------------------------


def _best_header_guess(rows: list[tuple[int, list[object]]]) -> list[str]:
    """Expected header names of the row that has the most of them."""
    best: list[str] = []
    for _number, cells in rows[: har._HEADER_SEARCH_ROWS]:
        names = {har._norm(c) for c in cells}
        found = [h for h in har.HEADERS if h in names]
        if len(found) > len(best):
            best = found
    return best


def _har_rows(data: bytes, kind: str, report: dict[str, Any]) -> list[list[tuple[int, list[object]]]]:
    if kind == KIND_HAR_XLSX:
        import openpyxl

        workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        try:
            names = list(workbook.sheetnames)
        finally:
            workbook.close()
        report["sheet_count"] = len(names)
        report["expected_sheet_name_found"] = har.SHEET_NAME in names
        return har._xlsx_sheets(data)
    text, encoding = har._decode_csv(data)
    report["encoding"] = encoding
    report["delimiter"] = DELIMITER_NAMES[har._csv_delimiter(text)]
    return [har._csv_rows(data)]


def _vocabulary(rows: list[list[object]], columns: dict[str, int]) -> dict[str, Any]:
    """Distinct values of the category columns only; nothing with a digit or
    longer than 40 characters."""
    section: dict[str, Any] = {}
    for position, name in enumerate(har.HEADERS, 1):
        if name not in (
            har.COL_MAIN_BRANCH,
            har.COL_SECONDARY_BRANCH,
            har.COL_PRODUCT,
            har.COL_PREMIUM_TYPE,
            har.COL_CLASSIFICATION,
        ):
            continue
        index = columns.get(name)
        values = [har._norm(r[index]) for r in rows if index is not None and index < len(r)]
        values = [v for v in values if v]
        shown = Counter(v for v in values if len(v) <= 40 and not any(ch.isdigit() for ch in v))
        section[f"column_{position}"] = {
            "header": name,
            "values": dict(shown.most_common(MAX_VOCABULARY)),
            "distinct_values_not_listed": max(0, len(shown) - MAX_VOCABULARY),
            "cells_skipped": len(values) - sum(shown.values()),
        }
    return section


def _har_report(filename: str, data: bytes, kind: str, show_vocabulary: bool) -> dict[str, Any]:
    report: dict[str, Any] = {"readable": False, "header_found": False}
    try:
        sheets = _har_rows(data, kind, report)
    except Exception as exc:  # noqa: BLE001 - zip / XML / decoding errors of many kinds
        report["read_error"] = type(exc).__name__
        report["parser"] = _parser_outcome(har.parse_har_habituach(data, filename))
        return report
    report["readable"] = True

    found = None
    for rows in sheets:
        found = har._find_header(rows)
        if found is not None:
            break
    if found is None:
        best = max((_best_header_guess(rows) for rows in sheets), key=len, default=[])
        report["expected_headers_found"] = best
        report["expected_headers_missing"] = [h for h in har.HEADERS if h not in best]
        report["parser"] = _parser_outcome(har.parse_har_habituach(data, filename))
        return report

    index, columns = found
    header_number, header_cells = rows[index]
    header_names = [har._norm(c) for c in header_cells]
    report.update(
        {
            "header_found": True,
            "header_row": header_number,
            "non_empty_rows_above_header": sum(
                1 for _n, cells in rows[:index] if any(har._norm(c) for c in cells)
            ),
            "expected_headers_found": [h for h in har.HEADERS if h in columns],
            "expected_headers_missing": [h for h in har.HEADERS if h not in columns],
            "unexpected_header_count": sum(1 for n in header_names if n and n not in har.HEADERS),
            "columns_in_expected_order": [h for h in header_names if h in har.HEADERS]
            == [h for h in har.HEADERS if h in columns],
        }
    )

    body = [cells for _n, cells in rows[index + 1 :] if any(har._norm(c) for c in cells)]
    report["data_rows"] = len(body)
    report["blank_rows_after_header"] = len(rows) - index - 1 - len(body)

    def cell(cells: list[object], name: str) -> object:
        position = columns.get(name)
        return cells[position] if position is not None and position < len(cells) else None

    report["columns"] = {}
    for position, name in enumerate(har.HEADERS, 1):
        filled = sum(1 for cells in body if har._norm(cell(cells, name)))
        report["columns"][f"column_{position}"] = {
            "header": name,
            "present": name in columns,
            "filled": filled,
            "empty": len(body) - filled,
        }

    ids = Counter()
    premiums = Counter()
    premium_types = Counter()
    periods = Counter()
    products = Counter()
    coverages = Counter()
    known_products = {display for _keyword, display in har.PRODUCT_KEYWORDS}
    for cells in body:
        id_number = har._id_number(cell(cells, har.COL_ID))
        ids["empty" if not id_number else "valid" if is_valid_israeli_id(id_number) else "invalid"] += 1

        raw_premium = cell(cells, har.COL_PREMIUM)
        if not har._norm(raw_premium):
            premiums["empty"] += 1
        else:
            premiums["number" if har._premium(raw_premium) is not None else "not_a_number"] += 1

        premium_type = har._norm(cell(cells, har.COL_PREMIUM_TYPE))
        months = har._months(premium_type)
        premium_types[
            "empty" if not premium_type else PREMIUM_TYPE_SLUGS.get(months, UNRECOGNISED)
        ] += 1

        raw_period = cell(cells, har.COL_PERIOD)
        if not har._norm(raw_period):
            periods["empty"] += 1
        else:
            periods["start_date_found" if har._start_date(raw_period) else "no_date_found"] += 1

        main = har._norm(cell(cells, har.COL_MAIN_BRANCH))
        secondary = har._norm(cell(cells, har.COL_SECONDARY_BRANCH))
        product = har._norm(cell(cells, har.COL_PRODUCT))
        health = har._health_label(main, secondary, product)
        if health:
            products[_slug(PRODUCT_SLUGS, health)] += 1
            coverages["not_applicable_health_row"] += 1
            continue
        label = har._product_type(product, secondary, main)
        if label in known_products:
            products[_slug(PRODUCT_SLUGS, label)] += 1
        elif label == PRODUCT_OTHER:
            products["unrecognised_replaced_by_other"] += 1
        else:
            products["unrecognised_passed_on_as_written"] += 1
        coverage = har._coverage_type(secondary, product)
        coverages[_slug(COVERAGE_SLUGS, coverage) if coverage else "none"] += 1

    report["id_numbers"] = dict(sorted(ids.items()))
    report["premium"] = dict(sorted(premiums.items()))
    report["premium_type"] = dict(sorted(premium_types.items()))
    report["insurance_period"] = dict(sorted(periods.items()))
    report["product_classification"] = dict(sorted(products.items()))
    report["coverage_classification"] = dict(sorted(coverages.items()))
    if show_vocabulary:
        report["vocabulary"] = _vocabulary(body, columns)
    report["parser"] = _parser_outcome(har.parse_har_habituach(data, filename))
    return report


# --- entry point ------------------------------------------------------------


def detect_kind(filename: str, data: bytes) -> str:
    """The file name is used for its extension only."""
    extension = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if data[:4] == b"PK\x03\x04":
        return KIND_HAR_XLSX
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return KIND_OLD_XLS
    if not data.strip():
        return KIND_EMPTY
    head = data[:256].lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"<") or extension == "xml" or data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return KIND_MISLAKA
    return KIND_HAR_CSV


def build_report(filename: str, data: bytes, *, show_vocabulary: bool = False) -> dict[str, Any]:
    """JSON-serialisable description of the file with no value from it."""
    report: dict[str, Any] = {
        "report_version": REPORT_VERSION,
        "contains_cell_values": False,
        "size_bytes": len(data),
        "detected_kind": None,
    }
    try:
        kind = detect_kind(filename, data)
        report["detected_kind"] = kind
        if kind == KIND_MISLAKA:
            report["mislaka"] = _mislaka_report(data)
        elif kind in (KIND_HAR_XLSX, KIND_HAR_CSV):
            section = _har_report(filename, data, kind, show_vocabulary)
            report["har_habituach"] = section
            if "vocabulary" in section:
                report["contains_cell_values"] = True
                report["warning"] = VOCABULARY_WARNING
    except Exception as exc:  # noqa: BLE001 - a report, never a traceback with content
        report["error"] = type(exc).__name__
    return report
