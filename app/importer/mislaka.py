"""Mislaka Pensionit "holdings" (אחזקות) XML, interface version 009.

``parse_mislaka(data)`` works on bytes in memory. The file is parsed with a
hardened lxml parser, validated against one of the four official XSDs in
docs/specs/mislaka and reduced to the fields listed in docs/field-mapping.md.

Only the elements named in this module are ever read. Medical underwriting
elements (smoking, underwriting, exclusions, medical loadings, claims,
occupation and hobbies), free text remarks, employer details, beneficiaries,
survivors and loans are never read, so they cannot reach a ``ParseResult``.
A critical illness cover is imported as a cover type with its amount, like
any other cover.

A policy is attached to its insured person / fund member
(``NetuneiAmitOmevutach``), not to the policy owner (``YeshutLakoach``). The
schema gives only an identifier for the insured: name, contact details and
date of birth exist for the owner alone, so they are filled in only when the
owner is the insured.

Rejections carry an element path and a reason category, never a value.
"""
from __future__ import annotations

import dataclasses
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from lxml import etree

from app.dlp.israeli_id import is_valid_israeli_id
from app.importer.model import (
    COVERAGE_ACCIDENTAL_DEATH,
    COVERAGE_ACCIDENTAL_DISABILITY,
    COVERAGE_CRITICAL_ILLNESS,
    COVERAGE_DEATH,
    COVERAGE_DEATH_AND_INCAPACITY,
    COVERAGE_DISABILITY,
    COVERAGE_OTHER,
    COVERAGE_PREMIUM_WAIVER,
    COVERAGE_SURVIVORS,
    COVERAGE_WORK_INCAPACITY,
    FEE_ACTUAL,
    FEE_STRUCTURE,
    GENDER_FEMALE,
    GENDER_MALE,
    ID_ISRAELI,
    ID_PASSPORT,
    PAYOUT_LUMP_SUM,
    PAYOUT_MONTHLY,
    PRODUCT_OTHER,
    SOURCE_DEFAULT,
    SOURCE_FILE,
    SOURCE_MISLAKA,
    STATUS_ACTIVE,
    STATUS_INACTIVE,
    ParsedClient,
    ParsedCoverage,
    ParsedOwner,
    ParsedPolicy,
    ParseResult,
    RejectedRow,
)

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "docs" / "specs" / "mislaka"
SCHEMA_KINDS = ("hevrotbituah", "kupotgemel", "karnotpensiahadashot", "karnotpensiavatikot")

_XSI_NIL = "{http://www.w3.org/2001/XMLSchema-instance}nil"
_CENT = Decimal("0.01")

# --- explicit code maps -----------------------------------------------------

# NetuneiMutzar/SUG-MUTZAR
PRODUCT_TYPES = {
    "1": "ביטוח מנהלים",  # פוליסת ביטוח חיים משולב חיסכון
    "2": "קרן פנסיה",
    "3": "קופת גמל",
    "4": "קרן השתלמות",
    "5": "פוליסת חיסכון",
    "6": "ביטוח סיכון",  # ריסק מוות ו/או אובדן כושר עבודה
    "7": "ביטוח חיים למשכנתא",
    "8": "ביטוח סיכון קולקטיבי",
    "9": "קופת גמל להשקעה",
    "10": "חיסכון לכל ילד",
}
PRODUCT_OLD_PENSION = "קרן פנסיה ותיקה"  # SUG-MUTZAR=2 and PENSIA-VATIKA-O-HADASHA=1

# Pure risk products: what is paid is an insurance premium, not a savings deposit.
RISK_PRODUCT_CODES = frozenset({"6", "7", "8"})

# HeshbonOPolisa/STATUS-POLISA-O-CHESHBON. 10 = "not relevant" -> no status.
STATUSES = {
    "1": STATUS_ACTIVE,
    "2": STATUS_INACTIVE,  # מוקפא / מסולק / לא פעיל
    "3": STATUS_INACTIVE,  # מבוטל
    "4": STATUS_INACTIVE,  # ריסק זמני
    "6": STATUS_INACTIVE,  # חסום להפקדות
    "7": STATUS_INACTIVE,  # תום תקופה
    "8": STATUS_INACTIVE,  # ריסק זמני אוטומטי
    "9": STATUS_INACTIVE,  # שמירת כיסוי ביטוחי
}

# YeshutLakoach/MIN. 3 = unknown -> None.
GENDERS = {"1": GENDER_MALE, "2": GENDER_FEMALE}

# YeshutLakoach/MATZAV-MISHPACHTI. 0 = not relevant, 5 = unknown -> None.
MARITAL_STATUSES = {
    "1": "רווק/ה",
    "2": "נשוי/אה",
    "3": "גרוש/ה",
    "4": "אלמן/ה",
    "6": "ידוע/ה בציבור",
}

# NetuneiAmitOmevutach/KOD-ZIHUY-LAKOACH and YeshutLakoach/SUG-MEZAHE-LAKOACH.
# Anything else (classified, corporation, other) is not a person we can identify.
ID_TYPES = {"1": ID_ISRAELI, "2": ID_PASSPORT}

# Kisuim/ZihuiKisui/PirteiKisuiBeMutzar/SUG-KISUY-BITOCHI.
# 8 (תוכנית משולבת חיסכון) is the savings component, not a risk cover.
COVERAGE_TYPES = {
    "1": COVERAGE_DEATH,
    "2": COVERAGE_DISABILITY,  # נכות מקצועית
    "3": COVERAGE_ACCIDENTAL_DEATH,
    "4": COVERAGE_ACCIDENTAL_DISABILITY,
    "5": COVERAGE_WORK_INCAPACITY,
    "6": COVERAGE_PREMIUM_WAIVER,
    "7": COVERAGE_CRITICAL_ILLNESS,
    "9": COVERAGE_DEATH_AND_INCAPACITY,  # old pension funds only
    "10": COVERAGE_OTHER,
}

# PerutMitryot/KOD-SUG-MUTZAR-BITUACH (group cover bought by the fund).
# The numbering differs from SUG-KISUY-BITOCHI.
UMBRELLA_COVERAGE_TYPES = {
    "1": COVERAGE_DEATH,
    "2": COVERAGE_DISABILITY,
    "3": COVERAGE_ACCIDENTAL_DEATH,
    "4": COVERAGE_ACCIDENTAL_DISABILITY,
    "5": COVERAGE_WORK_INCAPACITY,
    "6": COVERAGE_CRITICAL_ILLNESS,
    "7": COVERAGE_OTHER,
    "8": COVERAGE_PREMIUM_WAIVER,
}

# PirteiKisuiBeMutzar/OFEN-TASHLUM-SCHUM-BITUACH: how the insured amount is paid.
# 3 (periodic payments), 4 (other) and 5 (capital + annuity) do not say.
PAYOUT_BY_CODE = {"1": PAYOUT_LUMP_SUM, "2": PAYOUT_MONTHLY}

# Used when the file does not say (the codes above, or a group cover, which has
# no such element): insured sums are paid once, income replacement monthly.
# Old pension funds (death + work incapacity) pay pensions only.
PAYOUT_BY_COVERAGE = {
    COVERAGE_DEATH: PAYOUT_LUMP_SUM,
    COVERAGE_ACCIDENTAL_DEATH: PAYOUT_LUMP_SUM,
    COVERAGE_CRITICAL_ILLNESS: PAYOUT_LUMP_SUM,
    COVERAGE_DISABILITY: PAYOUT_LUMP_SUM,
    COVERAGE_ACCIDENTAL_DISABILITY: PAYOUT_LUMP_SUM,
    COVERAGE_WORK_INCAPACITY: PAYOUT_MONTHLY,
    COVERAGE_DEATH_AND_INCAPACITY: PAYOUT_MONTHLY,
    # COVERAGE_PREMIUM_WAIVER, COVERAGE_OTHER: unknown
}

# NetuneiGvia/TADIRUT-TASHLUM -> months covered by one payment. 5 = one-off.
_PAYMENT_MONTHS = {"1": 12, "2": 6, "3": 3, "4": 1}

# SUG-MUTZAR -> the schema that normally carries it (only a hint, see _candidates).
_KIND_BY_PRODUCT = {
    "1": "hevrotbituah",
    "5": "hevrotbituah",
    "6": "hevrotbituah",
    "7": "hevrotbituah",
    "8": "hevrotbituah",
    "3": "kupotgemel",
    "4": "kupotgemel",
    "9": "kupotgemel",
    "10": "kupotgemel",
}


# --- XML and schema handling ------------------------------------------------


def _parser() -> etree.XMLParser:
    """No entity expansion, no network, no DTD loading, no huge documents."""
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        attribute_defaults=False,
        huge_tree=False,
        remove_comments=True,
        remove_pis=True,
        recover=False,
    )


@lru_cache(maxsize=None)
def _schema(kind: str) -> etree.XMLSchema:
    path = SCHEMA_DIR / f"mivneachid_holdings_{kind}_xsd_schema_009.xsd"
    return etree.XMLSchema(etree.fromstring(path.read_bytes(), _parser()))


def _candidates(root: etree._Element) -> list[str]:
    """Schemas to try, most likely first.

    The four XSDs share the root element and have no namespace, so a file does
    not say which one it follows. The product codes in it are used as a hint;
    the file is accepted by the first schema it validates against.
    """
    hinted: list[str] = []
    old_fund = any(el.text and el.text.strip() == "1" for el in root.iter("PENSIA-VATIKA-O-HADASHA"))
    for el in root.iter("SUG-MUTZAR"):
        code = (el.text or "").strip()
        if code == "2":
            kind = "karnotpensiavatikot" if old_fund else "karnotpensiahadashot"
        else:
            kind = _KIND_BY_PRODUCT.get(code)
        if kind and kind not in hinted:
            hinted.append(kind)
    return hinted + [k for k in SCHEMA_KINDS if k not in hinted]


def _load(data: bytes) -> tuple[etree._Element | None, str | None, RejectedRow | None]:
    """Parse and validate. Returns (root, schema kind, rejection)."""
    if b"<!DOCTYPE" in data[:65536]:
        return None, None, RejectedRow("document", "unsafe_xml")
    try:
        root = etree.fromstring(data, _parser())
    except (etree.XMLSyntaxError, ValueError):
        return None, None, RejectedRow("document", "schema_invalid")
    tree = root.getroottree()
    if tree.docinfo.internalDTD is not None or tree.docinfo.doctype:
        return None, None, RejectedRow("document", "unsafe_xml")
    if any(not isinstance(el.tag, str) for el in root.iter()):  # entity reference nodes
        return None, None, RejectedRow("document", "unsafe_xml")

    first_error_line: int | None = None
    for position, kind in enumerate(_candidates(root)):
        schema = _schema(kind)
        if schema.validate(tree):
            return root, kind, None
        if position == 0 and schema.error_log:
            # Only the line number is kept: lxml messages quote the offending value.
            first_error_line = schema.error_log[0].line
    location = f"line {first_error_line}" if first_error_line else "document"
    return None, None, RejectedRow(location, "schema_invalid")


def detect_schema(data: bytes) -> str | None:
    """Which of the four XSDs the file validates against, or None."""
    return _load(data)[1]


# --- value helpers ----------------------------------------------------------


def _text(parent: etree._Element | None, name: str) -> str | None:
    """Trimmed text of a direct child; None when absent, xsi:nil or empty."""
    if parent is None:
        return None
    el = parent.find(name)
    if el is None or el.get(_XSI_NIL) == "true":
        return None
    value = (el.text or "").strip()
    return value or None


def _decimal(parent: etree._Element | None, name: str) -> Decimal | None:
    value = _text(parent, name)
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _int(parent: etree._Element | None, name: str) -> int | None:
    value = _text(parent, name)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _date(parent: etree._Element | None, name: str) -> date | None:
    """YYYYMMDD."""
    value = _text(parent, name)
    if value is None or len(value) != 8 or not value.isdigit():
        return None
    try:
        return date(int(value[:4]), int(value[4:6]), int(value[6:]))
    except ValueError:
        return None


def _normalise_id(raw: str) -> str:
    """IDs arrive with leading zeros, sometimes padded beyond 9 digits."""
    if raw.isascii() and raw.isdigit():
        return raw.lstrip("0").zfill(9)
    return raw


def _identity(type_code: str | None, raw: str | None) -> tuple[tuple[str, str] | None, str | None]:
    """((id_type, id_number), None) for a person, else (None, reason)."""
    if raw is None:
        return None, "missing_id"
    id_type = ID_TYPES.get(type_code or "")
    if id_type is None:
        return None, "unsupported_id_type"
    if id_type == ID_PASSPORT:
        return (ID_PASSPORT, raw.upper()), None
    id_number = _normalise_id(raw)
    if not is_valid_israeli_id(id_number):
        return None, "invalid_id_check_digit"
    return (ID_ISRAELI, id_number), None


# --- extraction -------------------------------------------------------------


def _client(lakoach: etree._Element, id_type: str, id_number: str) -> ParsedClient:
    """Details of the owner block; only used when the owner is the insured."""
    street = _text(lakoach, "SHEM-RECHOV")
    house = _text(lakoach, "MISPAR-BAIT")
    flat = _text(lakoach, "MISPAR-DIRA")
    parts = [
        " ".join(p for p in (street, house) if p) or None,
        f"דירה {flat}" if flat and flat != "0" else None,
        _text(lakoach, "SHEM-YISHUV"),
        _text(lakoach, "MIKUD"),
    ]
    address = ", ".join(p for p in parts if p) or None
    return ParsedClient(
        id_number=id_number,
        first_name=_text(lakoach, "SHEM-PRATI"),
        last_name=_text(lakoach, "SHEM-MISHPACHA"),
        phone=_text(lakoach, "MISPAR-CELLULARI") or _text(lakoach, "MISPAR-TELEPHONE-KAVI"),
        email=_text(lakoach, "E-MAIL"),
        address=address,
        date_of_birth=_date(lakoach, "TAARICH-LEYDA"),
        gender=GENDERS.get(_text(lakoach, "MIN") or ""),
        marital_status=MARITAL_STATUSES.get(_text(lakoach, "MATZAV-MISHPACHTI") or ""),
        num_children=_int(lakoach, "MISPAR-YELADIM"),
        id_type=id_type,
    )


def _owner(lakoach: etree._Element, identity: tuple[str, str]) -> ParsedOwner:
    name = " ".join(p for p in (_text(lakoach, "SHEM-PRATI"), _text(lakoach, "SHEM-MISHPACHA")) if p)
    return ParsedOwner(id_number=identity[1], id_type=identity[0], name=name or None)


def _merge(first: ParsedClient, later: ParsedClient) -> ParsedClient:
    """Same person in several products: the first non-empty value wins."""
    updates = {
        f.name: getattr(later, f.name)
        for f in dataclasses.fields(ParsedClient)
        if getattr(first, f.name) is None and getattr(later, f.name) is not None
    }
    return dataclasses.replace(first, **updates) if updates else first


def _agent_license(mutzar: etree._Element) -> str | None:
    """YeshutNimaansofi/MISPAR-ZIHUI-NIMAAN, only when the addressee is a
    distributor (KOD-NIMAAN=3) identified by licence number (SUG-MEZAHE-NIMAAN=12)."""
    nimaan = mutzar.find("YeshutNimaansofi")
    if nimaan is None:
        return None
    if _text(nimaan, "KOD-NIMAAN") != "3" or _text(nimaan, "SUG-MEZAHE-NIMAAN") != "12":
        return None
    return _text(nimaan, "MISPAR-ZIHUI-NIMAAN")


def _balance(policy: etree._Element) -> Decimal | None:
    amounts = [
        _decimal(row, "TOTAL-CHISACHON-MTZBR")
        for row in policy.iterfind("PirteiTaktziv/BlockItrot/Yitrot/PerutYitrot")
    ]
    amounts = [a for a in amounts if a is not None]
    return sum(amounts, Decimal("0")) if amounts else None


def _monthly_deposit(policy: etree._Element) -> Decimal | None:
    """Last regular deposit of each current budget block, brought to one month."""
    total: Decimal | None = None
    for taktziv in policy.iterfind("PirteiTaktziv"):
        if _text(taktziv.find("PirteiOved"), "STATUS-MAASIK") in ("2", "3"):
            continue  # previous employers: nothing is deposited any more
        months = _PAYMENT_MONTHS.get(_text(taktziv.find("NetuneiGvia"), "TADIRUT-TASHLUM") or "")
        if months is None:
            continue
        by_month: dict[str, Decimal] = {}
        for row in taktziv.iterfind("PirteiHafkadaAchrona/PerutPirteiHafkadaAchrona"):
            if _text(row, "SUG-HAFKADA") != "1":  # 2 = one-off, 3 = transfer in
                continue
            month = _text(row, "TAARICH-HAFKADA-ACHARON")
            amount = _decimal(row, "TOTAL-HAFKADA")
            if month and amount is not None:
                by_month[month] = by_month.get(month, Decimal("0")) + amount
        if by_month:
            latest = by_month[max(by_month)]
            total = (total or Decimal("0")) + latest / months
    return total.quantize(_CENT, rounding=ROUND_HALF_UP) if total is not None else None


def _fees(
    policy: etree._Element,
) -> tuple[tuple[Decimal | None, str | None], tuple[Decimal | None, str | None]]:
    """((deposit fee %, source), (accumulation fee %, source)).

    Per fee, in this order:

    1. "structure": the yearly rate set for the client in the fee structure
       block (the highest row of that kind), when it is above 0;
    2. "actual": the rate actually charged in the reported month, when it is
       above 0 (for accumulation the monthly rate x 12);
    3. otherwise the fee and its source are None.

    A fee is never 0 in the output: 0 and missing both mean "not known". The
    actual-charge elements are mandatory in three of the four schemas, so a 0
    there is often a filler.
    """
    structure: dict[str, list[Decimal]] = {"1": [], "2": []}
    for row in policy.iterfind("PirteiTaktziv/PerutHotzaot/MivneDmeiNihul/PerutMivneDmeiNihul"):
        kind = _text(row, "SUG-HOTZAA")  # 1 = from accumulation, 2 = from deposit
        rate = _positive(_decimal(row, "SHEUR-DMEI-NIHUL"))
        if kind in structure and rate is not None:
            structure[kind].append(rate)

    actual_deposit: list[Decimal] = []
    actual_accumulation: list[Decimal] = []
    for row in policy.iterfind("PirteiTaktziv/PerutHotzaot/HotzaotBafoalLehodeshDivoach"):
        rate = _positive(_decimal(row, "SHEUR-DMEI-NIHUL-HAFKADA"))
        if rate is not None:
            actual_deposit.append(rate)
        monthly = _positive(_decimal(row, "SHEUR-DMEI-NIHUL-TZVIRA"))
        if monthly is not None:
            actual_accumulation.append((monthly * 12).quantize(Decimal("0.0001"), ROUND_HALF_UP))

    def pick(from_structure: list[Decimal], from_actual: list[Decimal]) -> tuple[Decimal | None, str | None]:
        if from_structure:
            return max(from_structure), FEE_STRUCTURE
        if from_actual:
            return max(from_actual), FEE_ACTUAL
        return None, None

    return pick(structure["2"], actual_deposit), pick(structure["1"], actual_accumulation)


def _positive(amount: Decimal | None) -> Decimal | None:
    return amount if amount is not None and amount > 0 else None


def _investment_track(policy: etree._Element) -> str | None:
    """Name of the track holding most of the money."""
    totals: dict[str, Decimal] = {}
    for row in policy.iterfind("PirteiTaktziv/PerutMasluleiHashkaa"):
        name = _text(row, "SHEM-MASLUL-HASHKAA")
        if name:
            totals[name] = totals.get(name, Decimal("0")) + (
                _decimal(row, "SCHUM-TZVIRA-BAMASLUL") or Decimal("0")
            )
    if not totals:
        return None
    return max(totals, key=lambda name: totals[name])  # ties: first in the file


def _default_payout(coverage_type: str, amount: Decimal | None) -> ParsedCoverage:
    """The file does not say how the amount is paid: decide by coverage type."""
    payout = PAYOUT_BY_COVERAGE.get(coverage_type)
    return ParsedCoverage(coverage_type, amount, payout, SOURCE_DEFAULT if payout else None)


def _coverages(policy: etree._Element) -> list[ParsedCoverage]:
    """Type, amount and how it is paid. Underwriting, smoking, exclusions,
    loadings, occupation and beneficiaries in the same blocks are not read."""
    found: list[ParsedCoverage] = []
    for kisui in policy.iterfind("Kisuim/ZihuiKisui"):
        details = kisui.find("PirteiKisuiBeMutzar")
        if details is not None and _text(details, "SUG-MEVUTACH") in (None, "1", "4"):
            coverage_type = COVERAGE_TYPES.get(_text(details, "SUG-KISUY-BITOCHI") or "")
            if coverage_type:
                amount = None
                if _text(details, "SCHUM-SHEUR") != "2":  # 2 = the field holds a rate
                    amount = _positive(_decimal(details, "SCHUM-BITUACH"))
                if amount is None and coverage_type == COVERAGE_DEATH:
                    amount = _positive(
                        _decimal(kisui.find("SchumeiBituahYesodi"), "SCHUM-BITUAH-LEMAVET")
                    )
                payout = PAYOUT_BY_CODE.get(_text(details, "OFEN-TASHLUM-SCHUM-BITUACH") or "")
                if payout:
                    found.append(ParsedCoverage(coverage_type, amount, payout, SOURCE_FILE))
                else:
                    found.append(_default_payout(coverage_type, amount))
        pension = kisui.find("KisuiBKerenPensia")
        if pension is not None:  # pension fund covers are monthly pensions
            disability = _positive(_decimal(pension, "SACH-PENSIAT-NECHUT"))
            if disability is not None:
                found.append(
                    ParsedCoverage(COVERAGE_DISABILITY, disability, PAYOUT_MONTHLY, SOURCE_FILE)
                )
            survivors = _positive(_decimal(pension, "KITZBAT-SHEERIM-LEALMAN-O-ALMANA"))
            if survivors is not None:
                found.append(
                    ParsedCoverage(COVERAGE_SURVIVORS, survivors, PAYOUT_MONTHLY, SOURCE_FILE)
                )
    for row in policy.iterfind("PerutMitryot"):
        if _text(row, "KAYAM-KISUY-BITUCHI-COLECTIVI-LEAMITIM") != "1":
            continue
        coverage_type = UMBRELLA_COVERAGE_TYPES.get(_text(row, "KOD-SUG-MUTZAR-BITUACH") or "")
        if coverage_type:
            found.append(_default_payout(coverage_type, _positive(_decimal(row, "SCHUM-BITUACH"))))
    return found


def _policy(
    policy: etree._Element,
    *,
    client: tuple[str, str],
    owner: ParsedOwner | None,
    company: str,
    product_code: str,
    agent_license: str | None,
    policy_number: str,
) -> ParsedPolicy:
    product_type = PRODUCT_TYPES.get(product_code, PRODUCT_OTHER)
    if product_code == "2" and _text(policy, "PENSIA-VATIKA-O-HADASHA") == "1":
        product_type = PRODUCT_OLD_PENSION
    status = STATUSES.get(_text(policy, "STATUS-POLISA-O-CHESHBON") or "")
    (deposit_fee, deposit_source), (accumulation_fee, accumulation_source) = _fees(policy)
    # A stale "last deposit" of a frozen account is not a monthly payment.
    payment = _monthly_deposit(policy) if status == STATUS_ACTIVE else None
    is_risk = product_code in RISK_PRODUCT_CODES
    return ParsedPolicy(
        client_id_number=client[1],
        client_id_type=client[0],
        policy_number=policy_number,
        managing_company=company,
        product_type=product_type,
        status=status,
        balance=_balance(policy),
        monthly_deposit=None if is_risk else payment,
        monthly_premium=payment if is_risk else None,
        deposit_fee_pct=deposit_fee,
        accumulation_fee_pct=accumulation_fee,
        investment_track=_investment_track(policy),
        join_date=_date(policy, "TAARICH-HITZTARFUT-MUTZAR")
        or _date(policy, "TAARICH-HITZTARFUT-RISHON"),
        coverages=_coverages(policy),
        agent_license=agent_license,
        distributor_number=_text(policy, "MPR-MEFITZ-BE-YATZRAN"),
        owner=owner,
        deposit_fee_source=deposit_source,
        accumulation_fee_source=accumulation_source,
    )


def parse_mislaka(data: bytes) -> ParseResult:
    """Parse one Mislaka holdings XML file.

    A file that is not well-formed, carries a DOCTYPE or fails XSD validation
    yields a single rejection and no data. Inside a valid file:

    * every policy goes to its insured / member. A policy whose insured has no
      identifier (``missing_id``), an Israeli ID that fails the check digit
      (``invalid_id_check_digit``) or an identifier that is neither an ID nor
      a passport (``unsupported_id_type``) is rejected;
    * an owner who is another person (ID or passport) is returned as
      ``ParsedPolicy.owner``; a corporate / other owner is not imported;
    * a policy without a number is rejected;
    * the same managing company + policy number twice: the last one is kept and
      the earlier one is recorded as ``duplicate_policy``.
    """
    root, _kind, rejection = _load(data)
    if root is None:
        return ParseResult(SOURCE_MISLAKA, rejected=[rejection] if rejection else [])
    return _extract(root)


def _extract(root: etree._Element) -> ParseResult:
    """Read a parsed document. ``parse_mislaka`` only calls this after XSD
    validation; the validation report also runs it on a file that failed."""
    clients: dict[tuple[str, str], ParsedClient] = {}
    policies: dict[tuple[str, str], tuple[ParsedPolicy, str]] = {}
    rejected: list[RejectedRow] = []

    for yi, yatzran in enumerate(root.iterfind("YeshutYatzran"), 1):
        company = _text(yatzran, "SHEM-YATZRAN")
        for mi, mutzar in enumerate(yatzran.iterfind("Mutzarim/Mutzar"), 1):
            where = f"YeshutYatzran[{yi}]/Mutzarim/Mutzar[{mi}]"
            if company is None:
                rejected.append(RejectedRow(where, "missing_company"))
                continue
            netunei = mutzar.find("NetuneiMutzar")
            lakoach = netunei.find("YeshutLakoach") if netunei is not None else None
            # None when the owner is a corporation, unidentified or has a bad ID.
            owner_identity, _ = _identity(
                _text(lakoach, "SUG-MEZAHE-LAKOACH"), _text(lakoach, "MISPAR-ZIHUY-LAKOACH")
            )
            product_code = _text(netunei, "SUG-MUTZAR") or ""
            agent_license = _agent_license(mutzar)

            for pi, policy in enumerate(mutzar.iterfind("HeshbonotOPolisot/HeshbonOPolisa"), 1):
                policy_path = f"{where}/HeshbonotOPolisot/HeshbonOPolisa[{pi}]"
                insured = policy.find("NetuneiAmitOmevutach")
                identity, reason = _identity(
                    _text(insured, "KOD-ZIHUY-LAKOACH"), _text(insured, "MISPAR-ZIHUY")
                )
                if identity is None:
                    rejected.append(RejectedRow(f"{policy_path}/NetuneiAmitOmevutach", reason))
                    continue
                policy_number = _text(policy, "MISPAR-POLISA-O-HESHBON")
                if policy_number is None:
                    rejected.append(RejectedRow(policy_path, "missing_policy_number"))
                    continue

                if identity == owner_identity:
                    parsed, owner = _client(lakoach, *identity), None
                else:
                    parsed = ParsedClient(id_number=identity[1], id_type=identity[0])
                    owner = _owner(lakoach, owner_identity) if owner_identity else None
                clients[identity] = _merge(clients[identity], parsed) if identity in clients else parsed

                key = (company, policy_number)
                if key in policies:
                    rejected.append(RejectedRow(policies[key][1], "duplicate_policy"))
                policies[key] = (
                    _policy(
                        policy,
                        client=identity,
                        owner=owner,
                        company=company,
                        product_code=product_code,
                        agent_license=agent_license,
                        policy_number=policy_number,
                    ),
                    policy_path,
                )

    return ParseResult(
        SOURCE_MISLAKA,
        clients=list(clients.values()),
        policies=[p for p, _ in policies.values()],
        rejected=rejected,
    )
