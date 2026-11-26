"""Mislaka holdings parser. Synthetic files only (tests/fixtures/mislaka)."""
from __future__ import annotations

import ast
import inspect
from datetime import date
from decimal import Decimal

import pytest
from lxml import etree

from app.dlp.israeli_id import is_valid_israeli_id
from app.importer import mislaka
from app.importer.mislaka import detect_schema, parse_mislaka
from app.importer.model import REJECTION_REASONS, ParsedClient, ParsedCoverage, ParsedOwner, RejectedRow
from tests.importer import FIXTURES, ROOT, load_generator

gen = load_generator()
DIR = FIXTURES / "mislaka"
XSD_DIR = ROOT / "docs" / "specs" / "mislaka"

DANA = gen.CLIENTS["dana"]["id"]
YOAV = gen.CLIENTS["yoav"]["id"]
MICHAL = gen.CLIENTS["michal"]["id"]

VALID_FILES = {name: kind for name, (kind, _make) in gen.MISLAKA_FILES.items()}
CLEAN_FILES = [name for name in VALID_FILES if "dirty" not in name]

# Elements the parser must never read: health, underwriting, claims, free text.
NEVER_READ = (
    "ISHUN",
    "CHITUM",
    "HACHRAGA",
    "SIUD",
    "TOSEFET",
    "Tosafot",
    "Tvia",
    "TVIA",
    "ACHUZ-NECHUT",
    "MITPATAHAT",
    "Miktsoa",
    "TACHVIV",
    "MIKTZOA",
    "HEAROT",
    "SHEM-MAASIK",
    "MEZAHE-MAASIK",
    "YeshutMaasik",
    "Mutav",
    "MUTAV",
    "Sheer",
    "SHEERIM\"",  # survivors' identities (the survivors' pension amount is read)
    "Halvaa",
    "MeyupeKoach",
    "SACHAR",
)


def read(name: str) -> bytes:
    return (DIR / name).read_bytes()


def by_number(result, number: str):
    matches = [p for p in result.policies if p.policy_number == number]
    assert len(matches) == 1
    return matches[0]


# --- fixtures themselves ----------------------------------------------------


def test_fixtures_are_what_the_generator_writes():
    for path, payload in gen.render_all().items():
        assert path.read_bytes() == payload, f"{path.name}: run scripts/generate_synthetic_samples.py"


@pytest.mark.parametrize("name,kind", VALID_FILES.items())
def test_fixture_validates_against_its_xsd(name, kind):
    schema = etree.XMLSchema(etree.parse(str(XSD_DIR / f"mivneachid_holdings_{kind}_xsd_schema_009.xsd")))
    document = etree.fromstring(read(name))
    assert schema.validate(document), schema.error_log
    assert detect_schema(read(name)) == kind


def test_all_four_schema_types_are_covered():
    assert set(VALID_FILES.values()) == set(mislaka.SCHEMA_KINDS)


def test_synthetic_ids_are_valid_and_distinct():
    assert len({DANA, YOAV, MICHAL}) == 3
    assert all(is_valid_israeli_id(i) for i in (DANA, YOAV, MICHAL))
    assert MICHAL.startswith("0")


def test_one_client_appears_under_several_managing_companies():
    companies = set()
    for name in CLEAN_FILES:
        companies |= {p.managing_company for p in parse_mislaka(read(name)).policies if p.client_id_number == DANA}
    assert companies == {"אלון חברה לביטוח", "גפן גמל והשתלמות", "ברוש פנסיה וגמל"}


# --- clean files ------------------------------------------------------------


def test_insurance_company_file():
    result = parse_mislaka(read("hevrotbituah_alon.xml"))
    assert result.source == "mislaka"
    assert result.rejected == []
    assert [(c.id_type, c.id_number) for c in result.clients] == [
        ("israeli_id", DANA),
        ("israeli_id", YOAV),
        ("israeli_id", MICHAL),
    ]
    assert [p.policy_number for p in result.policies] == [
        "AL-1000001",
        "AL-2000002",
        "AL-1000003",
        "AL-3000004",
        "AL-3000005",
    ]
    assert {p.client_id_type for p in result.policies} == {"israeli_id"}
    assert {p.distributor_number for p in result.policies} == {"D-42"}  # MPR-MEFITZ-BE-YATZRAN
    # premium for the two risk policies, deposit for the savings products, never both
    assert [(p.monthly_deposit is not None, p.monthly_premium is not None) for p in result.policies] == [
        (True, False),
        (False, True),
        (False, False),  # frozen
        (True, False),
        (False, True),
    ]

    dana = result.clients[0]
    assert (dana.first_name, dana.last_name) == ("דנה", "בדיקה")
    assert dana.phone == "052-5550101"
    assert dana.email == "dana.bdika@example.test"
    assert dana.address.startswith("רחוב הדוגמה ") and "עיר לדוגמה" in dana.address
    assert dana.date_of_birth == date(1985, 3, 14)
    assert (dana.gender, dana.marital_status, dana.num_children) == ("נקבה", "נשוי/אה", 2)
    yoav = result.clients[1]
    assert (yoav.gender, yoav.marital_status, yoav.num_children) == ("זכר", "גרוש/ה", 1)

    managers = by_number(result, "AL-1000001")
    assert managers.client_id_number == DANA
    assert managers.owner is None  # the owner is the insured
    assert managers.managing_company == "אלון חברה לביטוח"
    assert managers.product_type == "ביטוח מנהלים"
    assert managers.status == "פעיל"
    assert managers.balance == Decimal("180000.75")  # two balance rows added up
    assert managers.monthly_deposit == Decimal("2500.00")
    assert managers.deposit_fee_pct == Decimal("3.50")
    assert managers.accumulation_fee_pct == Decimal("1.05")  # yearly, from the fee structure
    # the file also has actual charges (3.50 and 0.0875 a month): the structure wins
    assert (managers.deposit_fee_source, managers.accumulation_fee_source) == ("structure", "structure")
    assert managers.monthly_premium is None
    assert managers.investment_track == "מסלול כללי"  # the track holding most of the money
    assert managers.join_date == date(2015, 6, 1)
    assert managers.agent_license == gen.AGENT_LICENSE
    assert managers.coverages == [
        ParsedCoverage("מוות", Decimal("500000.00"), "lump_sum", "file"),  # basic cover: SCHUM-BITUAH-LEMAVET
        ParsedCoverage("אובדן כושר עבודה", Decimal("12000.00"), "monthly", "file"),
        ParsedCoverage("מחלות קשות", Decimal(gen.CRITICAL_ILLNESS_SUM), "lump_sum", "file"),
    ]

    risk = by_number(result, "AL-2000002")
    assert risk.client_id_number == YOAV
    assert risk.product_type == "ביטוח סיכון"
    assert risk.balance is None
    # a pure risk product: the payment is a premium, not a deposit
    assert risk.monthly_premium == Decimal("180.00")  # 2160.00 a year / 12
    assert risk.monthly_deposit is None
    assert risk.investment_track is None
    # no fee rows in the structure block and 0.00 in the mandatory "actual
    # charge" elements: no fee and no source
    assert risk.deposit_fee_pct is None and risk.accumulation_fee_pct is None
    assert risk.deposit_fee_source is None and risk.accumulation_fee_source is None
    assert risk.coverages == [ParsedCoverage("מוות", Decimal("1000000.00"), "lump_sum", "file")]
    assert risk.agent_license is None

    savings = by_number(result, "AL-1000003")
    assert savings.product_type == "פוליסת חיסכון"
    assert savings.status == "לא פעיל"
    assert savings.balance == Decimal("45000.00")
    assert savings.monthly_deposit is None  # frozen: the 2019 deposit is not a monthly deposit
    assert (savings.deposit_fee_pct, savings.deposit_fee_source) == (None, None)
    assert (savings.accumulation_fee_pct, savings.accumulation_fee_source) == (Decimal("1.20"), "structure")
    assert savings.coverages == []  # the savings component is not a cover


def test_corporate_owner_policy_goes_to_the_insured_and_owner_is_dropped():
    data = read("hevrotbituah_alon.xml")
    for value in (gen.CORPORATE_OWNER_ID, gen.CORPORATE_OWNER_NAME, gen.CORPORATE_OWNER_EMAIL):
        assert value in data.decode("utf-8")
    result = parse_mislaka(data)
    policy = by_number(result, "AL-3000004")
    assert (policy.client_id_type, policy.client_id_number) == ("israeli_id", YOAV)
    assert policy.owner is None
    assert policy.product_type == "ביטוח מנהלים"
    assert (policy.deposit_fee_pct, policy.accumulation_fee_pct) == (Decimal("4.00"), Decimal("0.90"))
    assert policy.coverages == [ParsedCoverage("מוות", Decimal("250000.00"), "lump_sum", "file")]
    text = repr(result)
    for value in (gen.CORPORATE_OWNER_ID, gen.CORPORATE_OWNER_NAME, gen.CORPORATE_OWNER_EMAIL):
        assert value not in text


def test_owner_who_is_another_person_is_linked_and_insured_has_only_an_id():
    result = parse_mislaka(read("hevrotbituah_alon.xml"))
    policy = by_number(result, "AL-3000005")
    assert (policy.client_id_type, policy.client_id_number) == ("israeli_id", MICHAL)
    assert policy.owner == ParsedOwner(id_number=DANA, id_type="israeli_id", name="דנה בדיקה")
    assert policy.coverages == [
        ParsedCoverage("מוות", Decimal("400000.00"), "lump_sum", "file"),
        ParsedCoverage("שחרור מתשלום", Decimal("95.00"), None, None),  # the file says "other": unknown
    ]
    assert (policy.monthly_premium, policy.monthly_deposit) == (Decimal("95.00"), None)
    # The schema has no name, contact details or date of birth for an insured
    # who is not the owner, and the owner's details must not be used for her.
    michal = next(c for c in result.clients if c.id_number == MICHAL)
    assert michal == ParsedClient(id_number=MICHAL, id_type="israeli_id")
    # Dana still gets her own details from the products she owns and is insured in.
    assert next(c for c in result.clients if c.id_number == DANA).first_name == "דנה"


def test_details_come_from_another_product_of_the_same_file_when_available():
    """Yoav is the insured of a corporate-owned policy and the owner of his own."""
    result = parse_mislaka(read("hevrotbituah_alon.xml"))
    yoav = next(c for c in result.clients if c.id_number == YOAV)
    assert (yoav.first_name, yoav.last_name, yoav.phone) == ("יואב", "דוגמה", "052-5550102")


def test_passport_member():
    data = read("kupotgemel_gefen.xml")
    assert gen.PASSPORT_RAW.encode() in data and gen.PASSPORT.encode() not in data
    result = parse_mislaka(data)
    client = result.clients[-1]
    assert (client.id_type, client.id_number) == ("passport", gen.PASSPORT)  # trimmed, upper case
    assert (client.first_name, client.last_name) == ("נועם", "אורח")
    assert client.date_of_birth == date(1990, 9, 9)
    assert client.email == "noam.oreach@example.test"
    policy = by_number(result, "GF-555005")
    assert (policy.client_id_type, policy.client_id_number) == ("passport", gen.PASSPORT)
    assert policy.owner is None
    assert policy.product_type == "קופת גמל"
    assert policy.balance == Decimal("17500.00")
    assert policy.monthly_deposit == Decimal("650.00")


def test_passport_owner_of_another_persons_policy():
    data = read("hevrotbituah_alon.xml").decode("utf-8")
    start = data.index("<MISPAR-POLISA-O-HESHBON>AL-3000005")
    block_start = data.rindex("<YeshutLakoach>", 0, start)
    block = data[block_start:start]
    changed_block = block.replace(
        "<SUG-MEZAHE-LAKOACH>1</SUG-MEZAHE-LAKOACH>", "<SUG-MEZAHE-LAKOACH>2</SUG-MEZAHE-LAKOACH>"
    ).replace(f"<MISPAR-ZIHUY-LAKOACH>{DANA}<", "<MISPAR-ZIHUY-LAKOACH> ab123456 <")
    assert changed_block != block
    result = parse_mislaka((data[:block_start] + changed_block + data[start:]).encode("utf-8"))
    assert result.rejected == []
    assert by_number(result, "AL-3000005").owner == ParsedOwner("AB123456", "passport", "דנה בדיקה")


def test_payout_type_falls_back_to_the_coverage_type_when_the_file_does_not_say():
    data = read("hevrotbituah_alon.xml")
    stated = b"<OFEN-TASHLUM-SCHUM-BITUACH>"
    assert data.count(stated + b"1<") and data.count(stated + b"2<")
    changed = data.replace(stated + b"1<", stated + b"5<").replace(stated + b"2<", stated + b"3<")
    assert detect_schema(changed) == "hevrotbituah"
    covers = by_number(parse_mislaka(changed), "AL-1000001").coverages
    assert [(c.coverage_type, c.payout_type, c.payout_type_source) for c in covers] == [
        ("מוות", "lump_sum", "default"),
        ("אובדן כושר עבודה", "monthly", "default"),
        ("מחלות קשות", "lump_sum", "default"),
    ]
    # and the file wins over the default when it does say
    flipped = data.replace(stated + b"2<", stated + b"1<")
    covers = by_number(parse_mislaka(flipped), "AL-1000001").coverages
    assert covers[1] == ParsedCoverage("אובדן כושר עבודה", Decimal("12000.00"), "lump_sum", "file")


def test_provident_fund_file():
    result = parse_mislaka(read("kupotgemel_gefen.xml"))
    assert result.rejected == []
    assert [c.id_number for c in result.clients] == [DANA, YOAV, MICHAL, gen.PASSPORT]
    assert [(p.policy_number, p.product_type, p.status) for p in result.policies] == [
        ("GF-555001", "קרן השתלמות", "פעיל"),
        ("GF-555002", "קופת גמל", "לא פעיל"),
        ("GF-555003", "קופת גמל להשקעה", "פעיל"),
        ("GF-555004", "קרן השתלמות", "לא פעיל"),
        ("GF-555005", "קופת גמל", "פעיל"),
    ]
    assert {p.managing_company for p in result.policies} == {"גפן גמל והשתלמות"}

    study = by_number(result, "GF-555001")
    assert study.balance == Decimal("88000.00")
    assert study.monthly_deposit == Decimal("1571.00")
    # 0 in the fee structure and 0 actually charged: "0 or missing = null"
    assert (study.deposit_fee_pct, study.deposit_fee_source) == (None, None)
    assert (study.accumulation_fee_pct, study.accumulation_fee_source) == (Decimal("0.70"), "structure")
    assert study.investment_track == "השתלמות כללי"
    assert study.join_date == date(2018, 9, 1)
    assert study.coverages == [  # group cover: no payout element, the type decides
        ParsedCoverage("מוות", Decimal("100000.00"), "lump_sum", "default"),
        ParsedCoverage("מחלות קשות", Decimal(gen.CRITICAL_ILLNESS_SUM), "lump_sum", "default"),
    ]
    assert study.agent_license == gen.AGENT_LICENSE

    blocked = by_number(result, "GF-555002")
    assert blocked.balance == Decimal("230500.10")
    assert blocked.monthly_deposit is None
    # 0 in the structure row counts as missing, so the 1.25 actually charged is used
    assert (blocked.deposit_fee_pct, blocked.deposit_fee_source) == (Decimal("1.25"), "actual")
    assert (blocked.accumulation_fee_pct, blocked.accumulation_fee_source) == (Decimal("0.55"), "structure")

    investment = by_number(result, "GF-555003")
    assert investment.monthly_deposit == Decimal("500.00")  # the one-off 7000.00 is not counted
    assert investment.investment_track == "מסלול מניות"
    # no structure rows: 0.05% a month actually charged x 12
    assert (investment.accumulation_fee_pct, investment.accumulation_fee_source) == (Decimal("0.60"), "actual")
    assert (investment.deposit_fee_pct, investment.deposit_fee_source) == (None, None)
    assert all(p.monthly_premium is None for p in result.policies)  # no risk products here

    assert by_number(result, "GF-555004").client_id_number == MICHAL
    assert by_number(result, "GF-555004").balance == Decimal("12345.67")


def test_new_pension_fund_file_with_two_managing_companies():
    result = parse_mislaka(read("karnotpensiahadashot_brosh_erez.xml"))
    assert result.rejected == []
    assert [c.id_number for c in result.clients] == [DANA, YOAV, MICHAL]
    assert [(p.policy_number, p.managing_company) for p in result.policies] == [
        ("BR-900001", "ברוש פנסיה וגמל"),
        ("BR-900002", "ברוש פנסיה וגמל"),
        ("ER-770001", "ארז קרנות פנסיה"),
    ]
    assert {p.product_type for p in result.policies} == {"קרן פנסיה"}

    dana = by_number(result, "BR-900001")
    assert dana.balance == Decimal("310000.00")
    assert dana.monthly_deposit == Decimal("4200.00")
    assert (dana.deposit_fee_pct, dana.accumulation_fee_pct) == (Decimal("1.49"), Decimal("0.10"))
    assert dana.investment_track == "מסלול לבני 50 ומטה"
    assert dana.join_date == date(2012, 3, 1)
    assert dana.coverages == [
        ParsedCoverage("נכות", Decimal("9000.00"), "monthly", "file"),  # pension amounts
        ParsedCoverage("שארים", Decimal("7200.00"), "monthly", "file"),
    ]

    yoav = by_number(result, "BR-900002")
    assert yoav.balance == Decimal("150000.00")  # current + previous employer
    assert yoav.monthly_deposit == Decimal("3000.00")  # previous employer's deposit left out
    assert (yoav.deposit_fee_pct, yoav.accumulation_fee_pct) == (Decimal("2.50"), Decimal("0.22"))  # highest

    michal = by_number(result, "ER-770001")
    assert michal.status == "לא פעיל"
    assert michal.join_date == date(2003, 1, 15)  # falls back to TAARICH-HITZTARFUT-RISHON
    assert michal.monthly_deposit is None
    assert michal.coverages == []  # zero amounts are "no cover"
    assert michal.agent_license is None


def test_old_pension_fund_file():
    result = parse_mislaka(read("karnotpensiavatikot_dekel.xml"))
    assert result.rejected == []
    assert [c.id_number for c in result.clients] == [MICHAL]
    michal = result.clients[0]
    assert (michal.first_name, michal.last_name) == ("מיכל", "ניסיון")
    assert (michal.gender, michal.marital_status, michal.num_children) == ("נקבה", "אלמן/ה", 3)
    assert michal.date_of_birth == date(1962, 7, 25)

    (policy,) = result.policies
    assert policy.policy_number == "DK-440001"
    assert policy.managing_company == "דקל קרן פנסיה ותיקה"
    assert policy.product_type == "קרן פנסיה ותיקה"
    assert policy.status == "פעיל"
    assert policy.balance == Decimal("520000.00")
    assert policy.monthly_deposit == Decimal("2100.00")
    assert policy.deposit_fee_pct is None and policy.accumulation_fee_pct is None  # nil in the file
    assert policy.deposit_fee_source is None and policy.accumulation_fee_source is None
    assert policy.investment_track is None
    assert policy.join_date == date(1988, 4, 1)
    assert policy.coverages == [
        ParsedCoverage("מוות ואובדן כושר עבודה", Decimal("6500.00"), "monthly", "file"),
        ParsedCoverage("שארים", Decimal("3900.00"), "monthly", "file"),
    ]


def test_id_with_extra_leading_zeros_is_normalised():
    padded = read("karnotpensiavatikot_dekel.xml").replace(MICHAL.encode(), b"0000000" + MICHAL.encode())
    result = parse_mislaka(padded)
    assert [c.id_number for c in result.clients] == [MICHAL]
    assert result.clients[0].first_name == "מיכל"  # owner and insured still recognised as one person
    assert result.policies[0].client_id_number == MICHAL


# --- rejections -------------------------------------------------------------


def test_dirty_file_rejections():
    result = parse_mislaka(read("kupotgemel_dirty.xml"))
    policy = "YeshutYatzran[1]/Mutzarim/Mutzar[{}]/HeshbonotOPolisot/HeshbonOPolisa[{}]"
    assert result.rejected == [
        RejectedRow(policy.format(1, 1) + "/NetuneiAmitOmevutach", "missing_id"),
        RejectedRow(policy.format(2, 1) + "/NetuneiAmitOmevutach", "invalid_id_check_digit"),
        RejectedRow(policy.format(3, 1) + "/NetuneiAmitOmevutach", "unsupported_id_type"),  # classified
        RejectedRow(policy.format(4, 1), "missing_policy_number"),
        RejectedRow(policy.format(4, 2), "duplicate_policy"),
    ]
    assert [c.id_number for c in result.clients] == [DANA]
    assert [p.policy_number for p in result.policies] == ["GF-DUP-1", "GF-OK-9"]
    assert by_number(result, "GF-DUP-1").balance == Decimal("200.00")  # the last one wins
    # nothing of the rejected products got through
    assert all(p.client_id_number == DANA for p in result.policies)
    assert not {"GF-BAD-1", "GF-BAD-2", "GF-BAD-3"} & {p.policy_number for p in result.policies}


def test_rejections_never_carry_a_value():
    results = [parse_mislaka(read(n)) for n in ("kupotgemel_dirty.xml", gen.SCHEMA_INVALID_FILE)]
    text = " ".join(f"{r.location} {r.reason}" for result in results for r in result.rejected)
    for value in (DANA, YOAV, MICHAL, gen.INVALID_ID, "C5550001", "GF-DUP-1", "GF-BAD", "דנה", "בדיקה", "052"):
        assert value not in text
    assert {r.reason for result in results for r in result.rejected} <= REJECTION_REASONS


def test_schema_invalid_file_yields_one_rejection_and_no_data():
    data = read(gen.SCHEMA_INVALID_FILE)
    assert DANA.encode() in data  # there is data in it, and none may come out
    result = parse_mislaka(data)
    assert result.clients == [] and result.policies == []
    assert len(result.rejected) == 1
    assert result.rejected[0].reason == "schema_invalid"
    assert result.rejected[0].location.startswith("line ")
    assert detect_schema(data) is None


@pytest.mark.parametrize(
    "data",
    [b"", b"not xml at all", b"<Mimshak>", b"<Other/>", "<Mimshak>שלום</Mimshak>".encode()],
)
def test_garbage_is_schema_invalid(data):
    result = parse_mislaka(data)
    assert result.clients == [] and result.policies == []
    assert [r.reason for r in result.rejected] == ["schema_invalid"]


def test_value_that_breaks_the_schema_is_not_echoed():
    bad = read("kupotgemel_gefen.xml").replace(b"<MIN>2</MIN>", b"<MIN>LEAK-" + DANA.encode() + b"</MIN>", 1)
    result = parse_mislaka(bad)
    assert result.clients == [] and result.policies == []
    assert [r.reason for r in result.rejected] == ["schema_invalid"]
    assert "LEAK" not in result.rejected[0].location and DANA not in result.rejected[0].location


# --- XXE and friends --------------------------------------------------------


def _with_doctype(name: str, doctype: str, first_name: str) -> bytes:
    text = read(name).decode("utf-8")
    declaration, rest = text.split("?>", 1)
    return (declaration + "?>\n" + doctype + rest).replace(
        "<SHEM-PRATI>דנה</SHEM-PRATI>", f"<SHEM-PRATI>{first_name}</SHEM-PRATI>"
    ).encode("utf-8")


def test_xxe_external_entity_is_refused(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-FILE-CONTENT")
    doctype = f'<!DOCTYPE Mimshak [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>'
    data = _with_doctype("kupotgemel_gefen.xml", doctype, "&xxe;")
    assert b"&xxe;" in data
    result = parse_mislaka(data)
    assert result.clients == [] and result.policies == []
    assert result.rejected == [RejectedRow("document", "unsafe_xml")]
    assert "TOP-SECRET" not in repr(result)


def test_xxe_is_refused_when_the_doctype_is_hidden_by_the_encoding(tmp_path):
    """UTF-16 hides "<!DOCTYPE" from a byte search; the parsed document still shows it."""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-FILE-CONTENT")
    doctype = f'<!DOCTYPE Mimshak [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]>'
    text = _with_doctype("kupotgemel_gefen.xml", doctype, "&xxe;").decode("utf-8")
    data = text.replace('encoding=\'UTF-8\'', 'encoding="UTF-16"').encode("utf-16")
    assert b"<!DOCTYPE" not in data
    result = parse_mislaka(data)
    assert result.clients == [] and result.policies == []
    assert [r.reason for r in result.rejected] == ["unsafe_xml"]
    assert "TOP-SECRET" not in repr(result)


def test_the_parser_itself_does_not_expand_entities(tmp_path):
    """Defence in depth: even without the DOCTYPE refusal nothing is resolved."""
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP-SECRET-FILE-CONTENT")
    document = f'<!DOCTYPE a [<!ENTITY xxe SYSTEM "{secret.as_uri()}">]><a>&xxe;</a>'.encode()
    root = etree.fromstring(document, mislaka._parser())
    assert "TOP-SECRET" not in etree.tostring(root, method="text", encoding="unicode")
    assert "TOP-SECRET" not in "".join(root.itertext())


def test_entity_bomb_is_refused():
    entities = '<!ENTITY a "aaaaaaaaaa">' + "".join(
        f'<!ENTITY {chr(98 + i)} "{("&" + chr(97 + i) + ";") * 10}">' for i in range(9)
    )
    data = _with_doctype("kupotgemel_gefen.xml", f"<!DOCTYPE Mimshak [{entities}]>", "&j;")
    result = parse_mislaka(data)
    assert result.rejected == [RejectedRow("document", "unsafe_xml")]
    assert result.clients == [] and result.policies == []


# --- health, free text and other fields that must stay out ------------------


@pytest.mark.parametrize("name", CLEAN_FILES + ["kupotgemel_dirty.xml"])
def test_planted_health_and_free_text_values_never_reach_the_result(name):
    data = read(name)
    text = repr(parse_mislaka(data))
    for value in (
        gen.SENTINEL_REMARK,
        gen.SENTINEL_HOBBY,
        gen.SENTINEL_CLAIM,
        gen.SENTINEL_LOADING,
        gen.SENTINEL_DISABILITY_PCT,
        gen.EMPLOYER_NAME,
        gen.EMPLOYER_ID,
        "SENTINEL",
    ):
        assert value not in text


def test_the_sentinels_really_are_in_the_file():
    data = read("hevrotbituah_alon.xml").decode("utf-8")
    for value in (
        gen.SENTINEL_REMARK,
        gen.SENTINEL_HOBBY,
        gen.SENTINEL_CLAIM,
        f"<SHEUR-TOSEFET>{gen.SENTINEL_LOADING}</SHEUR-TOSEFET>",
        f"<ACHUZ-NECHUT>{gen.SENTINEL_DISABILITY_PCT}</ACHUZ-NECHUT>",
        "<KOD-ISHUN>1</KOD-ISHUN>",
        "<SUG-HACHRAGA>1</SUG-HACHRAGA>",
        "<IND-CHITUM>1</IND-CHITUM>",
        gen.EMPLOYER_NAME,
    ):
        assert value in data


def test_changing_health_elements_does_not_change_the_result():
    """Every underwriting / claim / remark element gets another valid value:
    the result must be identical, because none of them is read."""
    original = read("hevrotbituah_alon.xml")
    changes = {
        "KOD-ISHUN": "2",
        "IND-CHITUM": "2",
        "TAARICH-CHITUM": "20010101",
        "HACHRAGA": "2",
        "SUG-HACHRAGA": "2",
        "KOLEL-SIUD": "2",
        "TOSEFET-TAARIF": "2",
        "KOD-SUG-TOSEFET": "2",
        "SHEUR-TOSEFET": "11.11",
        "YESH-TVIA": "2",
        "SHEM-KISUI-BE-YATZRAN": "אחר",
        "SUG-HATVIAA": "5",
        "ACHUZ-NECHUT": "99.00",
        "TACHVIVIM-O-ISUKIM": "אחר",
        "HEAROT": "אחר",
        "SHEM-MAASIK": "אחר",
        "MISPAR-MEZAHE-MAASIK": "1",
    }
    root = etree.fromstring(original)
    touched = set()
    for element in root.iter():
        if element.tag in changes and element.text:
            element.text = changes[element.tag]
            touched.add(element.tag)
    assert touched == set(changes)
    changed = etree.tostring(root, xml_declaration=True, encoding="UTF-8")
    assert detect_schema(changed) == "hevrotbituah"
    assert parse_mislaka(changed) == parse_mislaka(original)


def test_parser_source_does_not_name_health_or_out_of_scope_elements():
    """Only elements named in a string literal of the module can be read."""
    tree = ast.parse(inspect.getsource(mislaka))
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    literals = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings
    ]
    assert "MISPAR-ZIHUY-LAKOACH" in literals  # the check does see element names
    for forbidden in NEVER_READ:
        if forbidden.endswith('"'):
            assert not any(literal.endswith(forbidden[:-1]) for literal in literals), forbidden
        else:
            assert not any(forbidden in literal for literal in literals), forbidden


def test_agent_license_needs_a_distributor_identified_by_licence():
    data = read("kupotgemel_gefen.xml")
    assert by_number(parse_mislaka(data), "GF-555001").agent_license == gen.AGENT_LICENSE
    # the addressee is identified by a company number, not by a licence number
    other = data.replace(b"<SUG-MEZAHE-NIMAAN>12</SUG-MEZAHE-NIMAAN>", b"<SUG-MEZAHE-NIMAAN>1</SUG-MEZAHE-NIMAAN>")
    assert other != data
    assert by_number(parse_mislaka(other), "GF-555001").agent_license is None


def test_a_fee_is_never_zero():
    for name in VALID_FILES:
        for policy in parse_mislaka(read(name)).policies:
            for fee, source in (
                (policy.deposit_fee_pct, policy.deposit_fee_source),
                (policy.accumulation_fee_pct, policy.accumulation_fee_source),
            ):
                assert (fee is None) == (source is None)
                assert fee is None or fee > 0
            for cover in policy.coverages:
                assert (cover.payout_type is None) == (cover.payout_type_source is None)
