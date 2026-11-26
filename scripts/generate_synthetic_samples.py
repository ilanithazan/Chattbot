#!/usr/bin/env python3
"""Write the synthetic import fixtures. Deterministic: same files on every run.

    python scripts/generate_synthetic_samples.py

Output:
    tests/fixtures/mislaka/        Mislaka holdings XML, one or more per XSD type
    tests/fixtures/har_habituach/  Har HaBituach export as .xlsx and .csv

Everything here is invented. The three clients, the companies, the employer
and the agent do not exist. ID numbers are built with the check-digit helper,
phones are 052-555xxxx and e-mails are @example.test.

The Mislaka files are built from the official XSDs: every element the schema
requires is emitted (as xsi:nil when the schema allows it, else with a neutral
default), and the values below are laid on top. Each file is validated against
its XSD before it is written.
"""
from __future__ import annotations

import csv
import io
import random
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lxml import etree  # noqa: E402
from openpyxl import Workbook  # noqa: E402

from app.dlp.israeli_id import is_valid_israeli_id, with_check_digit  # noqa: E402

SEED = 20261126
XSD_DIR = ROOT / "docs" / "specs" / "mislaka"
MISLAKA_OUT = ROOT / "tests" / "fixtures" / "mislaka"
HAR_OUT = ROOT / "tests" / "fixtures" / "har_habituach"

XS = "{http://www.w3.org/2001/XMLSchema}"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
NIL = object()  # force xsi:nil
OMIT = object()  # leave an optional element out

REPORT_DATE = "20261031"
REPORT_MONTH = "202610"

# --- the synthetic world ----------------------------------------------------

CLIENTS = {
    "dana": {
        "id": with_check_digit("20000001"),
        "first": "דנה",
        "last": "בדיקה",
        "gender": 2,
        "born": "19850314",
        "marital": 2,
        "children": 2,
        "street": "רחוב הדוגמה",
        "city": "עיר לדוגמה",
        "email": "dana.bdika@example.test",
    },
    "yoav": {
        "id": with_check_digit("20000002"),
        "first": "יואב",
        "last": "דוגמה",
        "gender": 1,
        "born": "19781102",
        "marital": 3,
        "children": 1,
        "street": "שדרות הניסוי",
        "city": "כפר בדיקות",
        "email": "yoav.dugma@example.test",
    },
    "michal": {  # leading zero on purpose
        "id": with_check_digit("03000003"),
        "first": "מיכל",
        "last": "ניסיון",
        "gender": 2,
        "born": "19620725",
        "marital": 4,
        "children": 3,
        "street": "סמטת המבחן",
        "city": "עיר לדוגמה",
        "email": "michal.nisayon@example.test",
    },
}
_rng = random.Random(SEED)
for _number, _client in enumerate(CLIENTS.values(), 1):
    _client["phone"] = f"052-55501{_number:02d}"
    _client["house"] = str(_rng.randint(1, 120))
    _client["flat"] = _rng.randint(1, 30)
    _client["zip"] = 1000000 + _rng.randint(0, 899999)

# A fourth person, identified by passport. Written in lower case with a
# trailing space in the file; the parser trims and upper-cases it.
PASSPORT = "P5550044"
PASSPORT_RAW = "p5550044 "
PASSPORT_CLIENT = {
    "id": PASSPORT_RAW,
    "first": "נועם",
    "last": "אורח",
    "gender": 1,
    "born": "19900909",
    "marital": 1,
    "children": 0,
    "street": "דרך התרגול",
    "city": "כפר בדיקות",
    "email": "noam.oreach@example.test",
    "phone": "052-5550104",
    "house": "7",
    "flat": 2,
    "zip": 1000007,
}

# A corporate policy owner (an employer). Nothing about it may be imported.
CORPORATE_OWNER_ID = "510000077"
CORPORATE_OWNER_NAME = "חברה לדוגמה בעמ"
CORPORATE_OWNER_EMAIL = "office@example.test"

INVALID_ID = with_check_digit("20000009")
INVALID_ID = INVALID_ID[:8] + str((int(INVALID_ID[8]) + 1) % 10)
assert not is_valid_israeli_id(INVALID_ID)

COMPANIES = {
    "alon": ("אלון חברה לביטוח", 510000011),
    "gefen": ("גפן גמל והשתלמות", 510000022),
    "brosh": ("ברוש פנסיה וגמל", 510000033),
    "erez": ("ארז קרנות פנסיה", 510000044),
    "dekel": ("דקל קרן פנסיה ותיקה", 510000055),
}
EMPLOYER_NAME = "מעסיק לדוגמה בעמ"
EMPLOYER_ID = "510000099"
AGENT_LICENSE = "70012345"

# Values planted in elements the parser must never read (tests look for them).
SENTINEL_REMARK = "SENTINEL-REMARK-FREE-TEXT"
SENTINEL_HOBBY = "SENTINEL-HOBBY-FREE-TEXT"
SENTINEL_CLAIM = "SENTINEL-CLAIM-COVER-NAME"
SENTINEL_LOADING = "77.77"  # medical loading %
SENTINEL_DISABILITY_PCT = "55.55"  # claim: disability %
CRITICAL_ILLNESS_SUM = "333333.33"  # imported: a cover type with its amount
SENTINEL_HAR_FREE_TEXT = "SENTINEL-HAR-FREE-TEXT"

# --- XSD driven builder -----------------------------------------------------

# Required yes/no style elements default to "no" / "unknown" instead of the
# first enumeration value.
ENUM_DEFAULTS = {
    "PTIRA": "2",
    "HUTAL-SHIABUD": "2",
    "HUTAL-IKUL": "2",
    "YESH-HALVAA-BAMUTZAR": "2",
    "YESH-TVIA": "2",
    "KAYAM-CHOV-O-PIGUR": "2",
    "KAYAM-MEYUPE-KOACH": "2",
    "TOSEFET-TAARIF": "2",
    "KAYAM-KISUY-BITUCHI-COLECTIVI-LEAMITIM": "2",
    "KAYAM-KISUY-HIZONI": "2",
    "TIKUN-190": "2",
    "KOD-ISHUN": "3",
    "IND-CHITUM": "3",
    "HACHRAGA": "3",
    "HANACHA": "2",
    "HATNAYA-LAHANACHA-DMEI-BITUAH": "2",
    "HATAVA-BITUCHIT": "2",
    "KAYAM-RETZEF-PITZUIM-KITZBA": "3",
    "KAYAM-RETZEF-ZECHUYOT-PITZUIM": "3",
    "KOLEL-ZAKAUT-AGACH": "4",
    "NECHUT-MITPATAHAT": "2",
    "VITUR-KISUY-BITUCHI": "2",
    "GOVA-DMEI-NIHUL-NIKBA-AL-PI-HOTZAOT-BAPOAL": "2",
    "KOD-SVIVAT-AVODA": "1",  # TEST
    "KIVUN-MIMSHAK-XML": "3",  # clearing house -> distributor
    "TADIRUT-TASHLUM": "4",  # monthly
    "MATZAV-MISHPACHTI": "5",
    "MIN": "3",
}
PATTERN_CANDIDATES = (REPORT_DATE, REPORT_MONTH, "0" * 30, REPORT_DATE + "120000", "0")


def _children(xsd_element):
    complex_type = xsd_element.find(XS + "complexType")
    if complex_type is None:
        return None
    return list(complex_type.find(XS + "sequence").findall(XS + "element"))


def _default(xsd_element) -> str:
    name = xsd_element.get("name")
    restriction = xsd_element.find(f"{XS}simpleType/{XS}restriction")
    if restriction is None:
        raise ValueError(f"no default for {name}")
    base = restriction.get("base").replace("xsd:", "")
    enums = [e.get("value") for e in restriction.findall(XS + "enumeration")]
    if enums:
        wanted = ENUM_DEFAULTS.get(name)
        return wanted if wanted in enums else enums[0]
    pattern = restriction.find(XS + "pattern")
    if pattern is not None:
        regex = re.compile(pattern.get("value"))
        for candidate in PATTERN_CANDIDATES:
            if regex.fullmatch(candidate):
                return candidate
        raise ValueError(f"no candidate matches the pattern of {name}")
    if base == "string":
        return "-" if restriction.find(XS + "minLength") is not None else ""
    if base == "decimal":
        return "0.00"
    if base == "int":
        if restriction.find(XS + "minExclusive") is not None:
            return "1"
        low = restriction.find(XS + "minInclusive")
        return low.get("value") if low is not None else "0"
    raise ValueError(f"no default for {name} ({base})")


def build(xsd_element, data, parent=None):
    """Create the XML element described by ``xsd_element``.

    ``data`` holds the values to lay on top of the defaults: a scalar for a
    leaf, a dict for a block, a list of dicts for a repeated block.
    """
    name = xsd_element.get("name")
    if parent is None:
        node = etree.Element(name, nsmap={"xsi": XSI})
    else:
        node = etree.SubElement(parent, name)
    children = _children(xsd_element)
    if children is None:  # leaf
        if data is NIL or (data is None and xsd_element.get("nillable") == "true"):
            if xsd_element.get("nillable") != "true":
                raise ValueError(f"{name} is not nillable")
            node.set(f"{{{XSI}}}nil", "true")
        else:
            node.text = _default(xsd_element) if data is None else str(data)
        return node
    data = data or {}
    unknown = set(data) - {c.get("name") for c in children}
    if unknown:
        raise KeyError(f"{name}: unknown children {sorted(unknown)}")
    for child in children:
        child_name = child.get("name")
        value = data.get(child_name)
        if value is OMIT:
            continue
        optional = child.get("minOccurs", "1") == "0"
        if child_name not in data and optional:
            continue
        if _children(child) is not None and isinstance(value, list):
            for item in value:
                build(child, item, node)
        else:
            build(child, value, node)
    return node


# --- Mislaka building blocks ------------------------------------------------


def lakoach(client: dict, **extra) -> dict:
    block = {
        "SUG-MEZAHE-LAKOACH": 1,
        "MISPAR-ZIHUY-LAKOACH": client["id"],
        "SHEM-PRATI": client["first"],
        "SHEM-MISHPACHA": client["last"],
        "MIN": client["gender"],
        "TAARICH-LEYDA": client["born"],
        "PTIRA": 2,
        "MATZAV-MISHPACHTI": client["marital"],
        "ERETZ": "ישראל",
        "SHEM-YISHUV": client["city"],
        "SHEM-RECHOV": client["street"],
        "MISPAR-BAIT": client["house"],
        "MISPAR-DIRA": client["flat"],
        "MIKUD": client["zip"],
        "MISPAR-CELLULARI": client["phone"],
        "E-MAIL": client["email"],
        "MISPAR-YELADIM": client["children"],
    }
    block.update(extra)
    return block


EMPLOYER = {
    "MPR-MAASIK-BE-YATZRAN": "E-0001",
    "SUG-MEZAHE-MAASIK": 1,
    "MISPAR-MEZAHE-MAASIK": EMPLOYER_ID,
    "SHEM-MAASIK": EMPLOYER_NAME,
    "SHEM-YISHUV": "עיר לדוגמה",
}

AGENT = {  # the distributor the file is addressed to, identified by licence number
    "KOD-NIMAAN": 3,
    "SUG-MEZAHE-NIMAAN": 12,
    "MISPAR-ZIHUI-NIMAAN": AGENT_LICENSE,
}


def taktziv(
    *,
    balances=(),
    deposit=None,
    deposit_month=REPORT_MONTH,
    frequency=4,
    deposit_fee=None,
    accumulation_fee=None,
    actual_deposit_fee="0.00",
    actual_monthly_accumulation_fee="0.0000",
    tracks=(),
    previous_employer=False,
    one_off=None,
) -> dict:
    """One PirteiTaktziv block (the money side of a policy for one employer)."""
    block: dict = {
        "PirteiOved": {
            "SUG-TOCHNIT-O-CHESHBON": 1,
            "MPR-MAASIK-BE-YATZRAN": "E-0001",
            "STATUS-MAASIK": 2 if previous_employer else 1,
        },
        "NetuneiGvia": {
            "SHEM-MESHALEM": EMPLOYER_NAME,
            "SUG-TEUDA-MESHALEM": 1,
            "MISPAR-ZIHUY-MESHALEM": EMPLOYER_ID,
            "TADIRUT-TASHLUM": frequency,
        },
        "PerutHafrashotLePolisa": [
            {"SUG-HAMAFKID": 1, "SUG-HAFRASHA": 2, "ACHUZ-HAFRASHA": "6.00"},
            {"SUG-HAMAFKID": 2, "SUG-HAFRASHA": 3, "ACHUZ-HAFRASHA": "6.50"},
        ],
        "PerutHotzaot": {
            "HotzaotBafoalLehodeshDivoach": {
                "SHEUR-DMEI-NIHUL-HAFKADA": actual_deposit_fee,
                "SHEUR-DMEI-NIHUL-TZVIRA": actual_monthly_accumulation_fee,
            },
            "MivneDmeiNihul": {"PerutMivneDmeiNihul": []},
        },
    }
    fee_rows = block["PerutHotzaot"]["MivneDmeiNihul"]["PerutMivneDmeiNihul"]
    if accumulation_fee is not None:
        fee_rows.append({"SUG-HOTZAA": 1, "SHEUR-DMEI-NIHUL": accumulation_fee, "DMEI-NIHUL-ACHIDIM": 1})
    if deposit_fee is not None:
        fee_rows.append({"SUG-HOTZAA": 2, "SHEUR-DMEI-NIHUL": deposit_fee, "DMEI-NIHUL-ACHIDIM": 1})
    if not fee_rows:
        fee_rows.append({"SUG-HOTZAA": 0})  # "not relevant" row, required by the XSD

    deposits = []
    if deposit is not None:
        deposits.append(
            {
                "TAARICH-HAFKADA-ACHARON": deposit_month,
                "TOTAL-HAFKADA": deposit,
                "SUG-HAFKADA": 1,
                "TOTAL-HAFKADA-ACHRONA": deposit,
            }
        )
    if one_off is not None:
        deposits.append(
            {
                "TAARICH-HAFKADA-ACHARON": REPORT_MONTH,
                "TOTAL-HAFKADA": one_off,
                "SUG-HAFKADA": 2,
                "TOTAL-HAFKADA-ACHRONA": one_off,
            }
        )
    if deposits:
        block["PirteiHafkadaAchrona"] = {"PerutPirteiHafkadaAchrona": deposits}

    if tracks:
        block["PerutMasluleiHashkaa"] = [
            {
                "KOD-SUG-MASLUL": 1,
                "KOD-SUG-HAFRASHA": 2,
                "ACHUZ-HAFKADA-LEHASHKAA": "100.00",
                "SCHUM-TZVIRA-BAMASLUL": amount,
                "SHEM-MASLUL-HASHKAA": name,
            }
            for name, amount in tracks
        ]
    if balances:
        block["BlockItrot"] = {
            "Yitrot": {
                "TAARICH-ERECH-TZVIROT": REPORT_DATE,
                "PerutYitrot": [
                    {
                        "KOD-SUG-ITRA": 2,
                        "KOD-SUG-HAFRASHA": kind,
                        "TOTAL-CHISACHON-MTZBR": amount,
                        "TOTAL-ERKEI-PIDION": amount,
                    }
                    for kind, amount in balances
                ],
                "PerutYitraLeTkufa": [
                    {"KOD-TECHULAT-SHICHVA": 4, "REKIV-ITRA-LETKUFA": kind, "SUG-ITRA-LETKUFA": 2,
                     "SACH-ITRA-LESHICHVA-BESHACH": amount}
                    for kind, amount in balances
                ],
                "NesilutTag": [{}],
                "YitrotShonot": {},
            }
        }
    return block


def kisui(name: str, *, basic=False, coverage=None, amount="0.00", death_sum=None, pension=None, **extra) -> dict:
    """One Kisuim block. ``extra`` goes into PirteiKisuiBeMutzar."""
    block: dict = {
        "ZihuiKisui": {
            "SHEM-KISUI-YATZRAN": name,
            "SUG-KISUI-ETZEL-YATZRAN": 1 if basic else 2,
        },
    }
    if death_sum is not None:
        block["ZihuiKisui"]["SchumeiBituahYesodi"] = {"SCHUM-BITUAH-LEMAVET": death_sum}
    if coverage is not None:
        details = {"SUG-MEVUTACH": 1, "SUG-KISUY-BITOCHI": coverage, "SCHUM-BITUACH": amount, "SCHUM-SHEUR": 1}
        details.update(extra)
        block["ZihuiKisui"]["PirteiKisuiBeMutzar"] = details
    if pension is not None:
        block["ZihuiKisui"]["KisuiBKerenPensia"] = pension
    return block


def policy(number, plan, *, status=1, joined=REPORT_DATE, first_joined=None, budgets, covers=(), **extra) -> dict:
    block = {
        "MISPAR-POLISA-O-HESHBON": number,
        "SHEM-TOCHNIT": plan,
        "KIDOD-ACHID": "0" * 30,
        "MPR-MEFITZ-BE-YATZRAN": "D-42",
        "TAARICH-NECHONUT": REPORT_DATE,
        "TAARICH-HITZTARFUT-MUTZAR": joined,
        "TAARICH-HITZTARFUT-RISHON": first_joined or (joined if joined is not NIL else REPORT_DATE),
        "TAARICH-IDKUN-STATUS": REPORT_DATE,
        "STATUS-POLISA-O-CHESHBON": status,
        "SUG-TOCHNIT-O-CHESHBON": 1,
        "PirteiTaktziv": list(budgets),
        "Kisuim": list(covers or [kisui(plan, basic=True)]),
    }
    block.update(extra)
    return block


def corporate_owner() -> dict:
    return {
        "SUG-MEZAHE-LAKOACH": 3,
        "MISPAR-ZIHUY-LAKOACH": CORPORATE_OWNER_ID,
        "SHEM-PRATI": "",
        "SHEM-MISHPACHA": CORPORATE_OWNER_NAME,
        "MIN": 3,
        "TAARICH-LEYDA": "19000101",
        "PTIRA": 2,
        "MATZAV-MISHPACHTI": 0,
        "ERETZ": "ישראל",
        "SHEM-YISHUV": "עיר לדוגמה",
        "E-MAIL": CORPORATE_OWNER_EMAIL,
    }


def mutzar(client_block: dict, product: int, company_id: int, policies: list, *, agent=False, insured=None) -> dict:
    """``client_block`` is the policy owner (YeshutLakoach). ``insured`` is the
    (identifier type, identifier) of the insured / member of every policy;
    by default the owner."""
    if insured is None:
        owner_type = client_block["SUG-MEZAHE-LAKOACH"]
        insured = (owner_type if owner_type in (1, 2) else 1, client_block["MISPAR-ZIHUY-LAKOACH"])
    for item in policies:
        item.setdefault("NetuneiAmitOmevutach", {"KOD-ZIHUY-LAKOACH": insured[0], "MISPAR-ZIHUY": insured[1]})
    block = {
        "NetuneiMutzar": {
            "KOD-MEZAHE-YATZRAN": company_id,
            "SUG-MUTZAR": product,
            "STATUS-RESHOMA": 1,
            "YeshutMaasik": [EMPLOYER],
            "YeshutLakoach": client_block,
        },
        "HeshbonotOPolisot": {"HeshbonOPolisa": policies},
    }
    if agent:
        block["YeshutNimaansofi"] = AGENT
    return block


def yatzran(company_key: str, products: list) -> dict:
    name, company_id = COMPANIES[company_key]
    return {
        "KOD-MEZAHE-YATZRAN": company_id,
        "SHEM-YATZRAN": name,
        "IshKesherYeshutYatzran": [{"SHEM-PRATI": "מוקד", "SHEM-MISHPACHA": "שירות"}],
        "Mutzarim": {"Mutzar": products},
    }


def mimshak(yatzranim: list) -> dict:
    sender_name, sender_id = "מסלקה לדוגמה", 510000001
    products = [m for y in yatzranim for m in y["Mutzarim"]["Mutzar"]]
    return {
        "KoteretKovetz": {
            "SUG-MIMSHAK": 1,
            "MISPAR-GIRSAT-XML": "009",
            "TAARICH-BITZUA": REPORT_DATE + "120000",
            "KOD-SHOLEACH": sender_id,
            "SHEM-SHOLEACH": sender_name,
            "MEZAHE-HAAVARA": "SYNTHETIC-0001",
            "MISPAR-HAKOVETZ": f"{REPORT_DATE}120000{sender_id}",
        },
        "YeshutYatzran": yatzranim,
        "ReshumatSgira": {
            "KAMUT-YATZRANIM": len(yatzranim),
            "KAMUT-METAFELIM": 0,
            "KAMUT-MUTZARIM": len(products),
            "KAMUT-YESHUYOT-MAASIK": len(products),
            "KAMUT-YESHUYOT-MEFITZ": sum("YeshutNimaansofi" in m for m in products),
            "MISPAR-YESHUYUT-LAKOACH-BAKOVETZ": len(products),
            "KAMUT-POLISOT": sum(len(m["HeshbonotOPolisot"]["HeshbonOPolisa"]) for m in products),
        },
    }


# --- the Mislaka files ------------------------------------------------------


def hevrotbituah() -> dict:
    dana, yoav = CLIENTS["dana"], CLIENTS["yoav"]
    _, company_id = COMPANIES["alon"]
    managers = policy(
        "AL-1000001",
        "מנהלים לדוגמה",
        joined="20150601",
        budgets=[
            taktziv(
                balances=[(2, "120000.50"), (3, "60000.25")],
                deposit="2500.00",
                deposit_fee="3.50",
                accumulation_fee="1.05",
                actual_deposit_fee="3.50",
                actual_monthly_accumulation_fee="0.0875",
                tracks=[("מסלול כללי", "150000.00"), ("מסלול מניות", "30000.75")],
            )
        ],
        covers=[
            kisui("ביטוח יסודי", basic=True, coverage=1, death_sum="500000.00"),
            kisui(
                "אובדן כושר עבודה",
                coverage=5,
                amount="12000.00",
                **{
                    "OFEN-TASHLUM-SCHUM-BITUACH": 2,
                    # health / underwriting elements: must never be read
                    "KOD-ISHUN": 1,
                    "IND-CHITUM": 1,
                    "TAARICH-CHITUM": "20150520",
                    "HACHRAGA": 1,
                    "SUG-HACHRAGA": 1,
                    "KOLEL-SIUD": 1,
                },
            ),
            kisui("מחלות קשות", coverage=7, amount=CRITICAL_ILLNESS_SUM),
        ],
        PirteyTvia=[
            {
                "YESH-TVIA": 1,
                "SHEM-KISUI-BE-YATZRAN": SENTINEL_CLAIM,
                "SUG-HATVIAA": 3,
                "ACHUZ-NECHUT": SENTINEL_DISABILITY_PCT,
            }
        ],
    )
    # medical loading and hobby text on the work-incapacity cover
    managers["Kisuim"][1]["ZihuiKisui"]["PirteiTosafot"] = [
        {"TOSEFET-TAARIF": 1, "KOD-SUG-TOSEFET": 1, "SHEUR-TOSEFET": SENTINEL_LOADING}
    ]
    managers["Kisuim"][1]["ZihuiKisui"]["Miktsoa-Isuk-Tachviv"] = [{"TACHVIVIM-O-ISUKIM": SENTINEL_HOBBY}]

    risk = policy(
        "AL-2000002",
        "ריסק לדוגמה",
        joined="20200101",
        budgets=[taktziv(deposit="2160.00", frequency=1)],  # yearly premium
        covers=[kisui("ריסק", coverage=1, amount="1000000.00")],
        **{"SUG-POLISA": 4},
    )
    savings = policy(
        "AL-1000003",
        "חיסכון לדוגמה",
        status=2,
        joined="20090915",
        budgets=[
            taktziv(
                balances=[(10, "45000.00")],
                deposit="700.00",
                deposit_month="201903",
                accumulation_fee="1.20",
                tracks=[("מסלול אגח", "45000.00")],
            )
        ],
        covers=[kisui("חיסכון", basic=True, coverage=8)],
    )
    employer_owned = policy(
        "AL-3000004",
        "מנהלים לדוגמה",
        joined="20170301",
        budgets=[
            taktziv(
                balances=[(2, "70000.00")],
                deposit="1900.00",
                deposit_fee="4.00",
                accumulation_fee="0.90",
                tracks=[("מסלול כללי", "70000.00")],
            )
        ],
        covers=[kisui("ביטוח יסודי", basic=True, coverage=1, death_sum="250000.00")],
    )
    family_risk = policy(
        "AL-3000005",
        "ריסק לדוגמה",
        joined="20230801",
        budgets=[taktziv(deposit="95.00")],
        covers=[
            kisui("ריסק", coverage=1, amount="400000.00"),
            kisui("שחרור מתשלום", coverage=6, amount="95.00", **{"OFEN-TASHLUM-SCHUM-BITUACH": 4}),
        ],
        **{"SUG-POLISA": 4},
    )
    return mimshak(
        [
            yatzran(
                "alon",
                [
                    mutzar(lakoach(dana, HEAROT=SENTINEL_REMARK), 1, company_id, [managers], agent=True),
                    mutzar(lakoach(yoav), 6, company_id, [risk]),
                    mutzar(lakoach(dana), 5, company_id, [savings], agent=True),
                    # owner: a corporation; insured: Yoav
                    mutzar(corporate_owner(), 1, company_id, [employer_owned], insured=(1, yoav["id"])),
                    # owner: Dana; insured: Michal
                    mutzar(lakoach(dana), 6, company_id, [family_risk], insured=(1, CLIENTS["michal"]["id"])),
                ],
            )
        ]
    )


def kupotgemel() -> dict:
    dana, yoav, michal = CLIENTS["dana"], CLIENTS["yoav"], CLIENTS["michal"]
    _, company_id = COMPANIES["gefen"]
    study_fund = policy(
        "GF-555001",
        "השתלמות לדוגמה",
        joined="20180901",
        budgets=[
            taktziv(
                balances=[(8, "30000.00"), (9, "58000.00")],
                deposit="1571.00",
                deposit_fee="0.00",
                accumulation_fee="0.70",
                tracks=[("השתלמות כללי", "88000.00")],
            )
        ],
        PerutMitryot=[
            {
                "KAYAM-KISUY-BITUCHI-COLECTIVI-LEAMITIM": 1,
                "KOD-SUG-MUTZAR-BITUACH": 1,
                "SCHUM-BITUACH": "100000.00",
            },
            {  # critical illness group cover
                "KAYAM-KISUY-BITUCHI-COLECTIVI-LEAMITIM": 1,
                "KOD-SUG-MUTZAR-BITUACH": 6,
                "SCHUM-BITUACH": CRITICAL_ILLNESS_SUM,
            },
        ],
    )
    provident = policy(
        "GF-555002",
        "גמל לדוגמה",
        status=6,
        joined="20050210",
        budgets=[
            taktziv(
                balances=[(2, "100500.10"), (3, "130000.00")],
                deposit="900.00",
                deposit_month="201712",
                deposit_fee="0.00",  # a 0 in the structure block counts as missing ...
                actual_deposit_fee="1.25",  # ... so the rate actually charged is used
                accumulation_fee="0.55",
                tracks=[("גמל לבני 50 עד 60", "230500.10")],
            )
        ],
    )
    investment = policy(
        "GF-555003",
        "גמל להשקעה לדוגמה",
        joined="20210405",
        budgets=[
            taktziv(
                balances=[(10, "15000.00")],
                deposit="500.00",
                one_off="7000.00",
                # no fee structure rows: 0.05% a month actually charged -> 0.60% a year
                actual_monthly_accumulation_fee="0.0500",
                tracks=[("מסלול מניות", "9000.00"), ("מסלול כללי", "6000.00")],
            )
        ],
    )
    old_study_fund = policy(
        "GF-555004",
        "השתלמות לדוגמה",
        status=2,
        joined="20101101",
        budgets=[
            taktziv(
                balances=[(8, "12345.67")],
                accumulation_fee="0.80",
                tracks=[("השתלמות כללי", "12345.67")],
            )
        ],
    )
    passport_fund = policy(
        "GF-555005",
        "גמל לדוגמה",
        joined="20220620",
        budgets=[
            taktziv(
                balances=[(2, "8000.00"), (3, "9500.00")],
                deposit="650.00",
                accumulation_fee="0.65",
                tracks=[("מסלול כללי", "17500.00")],
            )
        ],
    )
    return mimshak(
        [
            yatzran(
                "gefen",
                [
                    mutzar(lakoach(dana), 4, company_id, [study_fund], agent=True),
                    mutzar(lakoach(yoav), 3, company_id, [provident]),
                    mutzar(lakoach(yoav), 9, company_id, [investment]),
                    mutzar(lakoach(michal), 4, company_id, [old_study_fund]),
                    # member identified by passport
                    mutzar(lakoach(PASSPORT_CLIENT, **{"SUG-MEZAHE-LAKOACH": 2}), 3, company_id, [passport_fund]),
                ],
            )
        ]
    )


PENSION_COVER_REQUIRED = {  # non-nillable in the new pension funds XSD
    "ALUT-KISUI-NECHUT": "85.00",
    "ALUT-KISUI-PNS-SHRM-NECHE": "0.00",
    "SHEUR-KISUY-NECHUT": "75.00",
    "SACHAR-KOVEA-LE-NECHUT-VE-SHEERIM": "12000.00",
    "TAARICH-MASKORET-NECHUT-VE-SHEERIM": REPORT_DATE,
    "ALUT-KISUY-SHEERIM": "60.00",
    "SHIUR-KISUY-YATOM": "30.00",
    "KITZBAT-SHEERIM-LEYATOM": "0.00",
    "KITZBAT-SHEERIM-LEHORE-NITMACH": "0.00",
    "SHIUR-KISUY-ALMAN-O-ALMANA": "60.00",
    "SHIUR-KISUY-HORE-NITMACH": "0.00",
    "GIL-PRISHA-LEPENSIYAT-ZIKNA": "67.00",
    "MISPAR-HODSHEI-HAVERUT-BEKEREN-HAPENSIYA": 120,
    "TAARICH-TCHILAT-HAVERUT": "20120301",
    "TAARICH-ERECH-LANENTUNIM": REPORT_DATE,
}


def pension_cover(name: str, disability: str, survivors: str) -> dict:
    return kisui(
        name,
        basic=True,
        pension={
            **PENSION_COVER_REQUIRED,
            "SACH-PENSIAT-NECHUT": disability,
            "KITZBAT-SHEERIM-LEALMAN-O-ALMANA": survivors,
        },
    )


def karnotpensiahadashot() -> dict:
    dana, yoav, michal = CLIENTS["dana"], CLIENTS["yoav"], CLIENTS["michal"]
    _, brosh_id = COMPANIES["brosh"]
    _, erez_id = COMPANIES["erez"]
    common = {"SUG-KEREN-PENSIA": 2, "PENSIA-VATIKA-O-HADASHA": 2}
    track = {"MaslulBituach": {"MASLUL-BITUACH-BAKEREN-PENSIA": "0" * 30, "SHEM-MASLUL-HABITUAH": "מסלול ביטוח כללי"}}
    forecast = {"YitraLefiGilPrisha": [{"GIL-PRISHA": "67.00", "Kupot": {"Kupa": [{"SUG-KUPA": 1}]}}]}
    dana_pension = policy(
        "BR-900001",
        "פנסיה מקיפה לדוגמה",
        joined="20120301",
        budgets=[
            taktziv(
                balances=[(1, "100000.00"), (2, "100000.00"), (3, "110000.00")],
                deposit="4200.00",
                deposit_fee="1.49",
                accumulation_fee="0.10",
                tracks=[("מסלול לבני 50 ומטה", "310000.00")],
            )
        ],
        covers=[pension_cover("מסלול ביטוח כללי", "9000.00", "7200.00")],
        MEVUTACH=1,
        **common,
        **track,
        **forecast,
    )
    yoav_pension = policy(
        "BR-900002",
        "פנסיה מקיפה לדוגמה",
        joined="20160701",
        budgets=[
            taktziv(  # current employer
                balances=[(2, "50000.00"), (3, "60000.00")],
                deposit="3000.00",
                deposit_fee="2.00",
                accumulation_fee="0.20",
                tracks=[("מסלול לבני 50 עד 60", "110000.00")],
            ),
            taktziv(  # previous employer: balance counts, deposit does not
                balances=[(1, "40000.00")],
                deposit="1800.00",
                deposit_month="202001",
                deposit_fee="2.50",
                accumulation_fee="0.22",
                tracks=[("מסלול לבני 50 עד 60", "40000.00")],
                previous_employer=True,
            ),
        ],
        covers=[pension_cover("מסלול ביטוח כללי", "7500.00", "6000.00")],
        MEVUTACH=1,
        **common,
        **track,
        **forecast,
    )
    michal_pension = policy(
        "ER-770001",
        "פנסיה כללית לדוגמה",
        status=2,
        joined=NIL,  # not reported for an inactive member of a new fund
        first_joined="20030115",
        budgets=[
            taktziv(
                balances=[(2, "20000.00"), (3, "21000.00")],
                accumulation_fee="0.30",
                tracks=[("מסלול לבני 60 ומעלה", "41000.00")],
            )
        ],
        covers=[pension_cover("ללא כיסוי", "0.00", "0.00")],
        MEVUTACH=2,
        **{"SUG-KEREN-PENSIA": 3, "PENSIA-VATIKA-O-HADASHA": 2},
        **track,
        **forecast,
    )
    return mimshak(
        [
            yatzran(
                "brosh",
                [
                    mutzar(lakoach(dana), 2, brosh_id, [dana_pension], agent=True),
                    mutzar(lakoach(yoav), 2, brosh_id, [yoav_pension], agent=True),
                ],
            ),
            yatzran("erez", [mutzar(lakoach(michal), 2, erez_id, [michal_pension])]),
        ]
    )


def karnotpensiavatikot() -> dict:
    michal = CLIENTS["michal"]
    _, company_id = COMPANIES["dekel"]
    budget = taktziv(balances=[(2, "200000.00"), (3, "320000.00")], deposit="2100.00")
    # An old fund has no personal fee rates or investment tracks: all nil.
    budget["PerutHotzaot"] = {
        "HotzaotBafoalLehodeshDivoach": {
            "SHEUR-DMEI-NIHUL-HAFKADA": NIL,
            "SHEUR-DMEI-NIHUL-TZVIRA": NIL,
            "TOTAL-DMEI-NIHUL-HAFKADA": NIL,
            "TOTAL-DMEI-NIHUL-TZVIRA": NIL,
            "SACH-DMEI-NIHUL-ACHERIM": NIL,
            "TOTAL-DMEI-NIHUL-POLISA-O-HESHBON": NIL,
            "MEMOTZA-SHEUR-DMEI-NIHUL-HAFKADA": NIL,
            "MEMOTZA-TOTAL-DMEI-NIHUL-HAFKADA": NIL,
        },
        "MivneDmeiNihul": {
            "PerutMivneDmeiNihul": [
                {
                    "GOVA-DMEI-NIHUL-NIKBA-AL-PI-HOTZAOT-BAPOAL": NIL,
                    "SUG-HOTZAA": NIL,
                    "SHEUR-DMEI-NIHUL": NIL,
                    "TAARICH-IDKUN-SHEUR-DNHL": NIL,
                    "DMEI-NIHUL-ACHIDIM": NIL,
                    "OFEN-HAFRASHA": NIL,
                }
            ]
        },
    }
    old_pension = policy(
        "DK-440001",
        "קרן ותיקה לדוגמה",
        joined="19880401",
        budgets=[budget],
        covers=[
            kisui(
                "פנסיית נכות ושארים",
                basic=True,
                coverage=9,
                amount="6500.00",
                pension={
                    "KITZBAT-SHEERIM-LEALMAN-O-ALMANA": "3900.00",
                    "KITZBAT-SHEERIM-LEYATOM": "0.00",
                    "KITZBAT-SHEERIM-LEHORE-NITMACH": "0.00",
                    "GIL-PRISHA-LEPENSIYAT-ZIKNA": "67.00",
                    "MISPAR-HODSHEI-HAVERUT-BEKEREN-HAPENSIYA": 460,
                    "TAARICH-TCHILAT-HAVERUT": "19880401",
                    "TAARICH-ERECH-LANENTUNIM": REPORT_DATE,
                },
                **{"TKUFAT-ACHSHARA": 0, "TAARICH-TCHILAT-KISUY": "19880401", "OFEN-TASHLUM-SCHUM-BITUACH": 2},
            )
        ],
        **{"SUG-KEREN-PENSIA": 2, "PENSIA-VATIKA-O-HADASHA": 1},
        YitraLefiGilPrisha=[
            {"GIL-PRISHA": "67.00", "SHEUR-PNS-ZIKNA-TZFUYA": "62.00", "Kupot": {"Kupa": [{"SUG-KUPA": 1}]}}
        ],
    )
    return mimshak([yatzran("dekel", [mutzar(lakoach(michal), 2, company_id, [old_pension])])])


def kupotgemel_dirty() -> dict:
    """Valid against the XSD, but with rows the parser has to reject."""
    dana, yoav = CLIENTS["dana"], CLIENTS["yoav"]
    _, company_id = COMPANIES["gefen"]

    def simple(number: str, balance: str) -> dict:
        return policy(
            number,
            "גמל לדוגמה",
            joined="20190101",
            budgets=[taktziv(balances=[(2, balance)], accumulation_fee="0.50", tracks=[("מסלול כללי", balance)])],
        )

    return mimshak(
        [
            yatzran(
                "gefen",
                [
                    # 1. no ID number (owner and member)
                    mutzar(lakoach(yoav, **{"MISPAR-ZIHUY-LAKOACH": ""}), 3, company_id, [simple("GF-BAD-1", "1.00")]),
                    # 2. ID fails the check digit
                    mutzar(
                        lakoach(yoav, **{"MISPAR-ZIHUY-LAKOACH": INVALID_ID}), 3, company_id, [simple("GF-BAD-2", "2.00")]
                    ),
                    # 3. the member's identity is classified (KOD-ZIHUY-LAKOACH = 3)
                    mutzar(lakoach(yoav), 3, company_id, [simple("GF-BAD-3", "3.00")], insured=(3, "C5550001")),
                    # 4. good client: missing policy number, a duplicate pair, one good policy
                    mutzar(
                        lakoach(dana),
                        3,
                        company_id,
                        [
                            simple("", "4.00"),
                            simple("GF-DUP-1", "100.00"),
                            simple("GF-DUP-1", "200.00"),
                            simple("GF-OK-9", "900.00"),
                        ],
                    ),
                ],
            )
        ]
    )


MISLAKA_FILES = {
    "hevrotbituah_alon.xml": ("hevrotbituah", hevrotbituah),
    "kupotgemel_gefen.xml": ("kupotgemel", kupotgemel),
    "karnotpensiahadashot_brosh_erez.xml": ("karnotpensiahadashot", karnotpensiahadashot),
    "karnotpensiavatikot_dekel.xml": ("karnotpensiavatikot", karnotpensiavatikot),
    "kupotgemel_dirty.xml": ("kupotgemel", kupotgemel_dirty),
}
SCHEMA_INVALID_FILE = "kupotgemel_schema_invalid.xml"


def _xsd_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def render_mislaka() -> dict[Path, bytes]:
    rendered: dict[Path, bytes] = {}
    for filename, (kind, make) in MISLAKA_FILES.items():
        xsd = etree.fromstring((XSD_DIR / f"mivneachid_holdings_{kind}_xsd_schema_009.xsd").read_bytes(), _xsd_parser())
        schema = etree.XMLSchema(xsd)
        root = build(xsd.find(XS + "element"), make())
        payload = etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
        if not schema.validate(etree.fromstring(payload, _xsd_parser())):
            errors = "\n".join(f"  line {e.line}: {e.message}" for e in list(schema.error_log)[:15])
            raise SystemExit(f"{filename} does not validate against the {kind} XSD:\n{errors}")
        rendered[MISLAKA_OUT / filename] = payload

        if filename == "kupotgemel_gefen.xml":
            # Same data with one mandatory element removed: fails the XSD.
            status = next(root.iter("STATUS-POLISA-O-CHESHBON"))
            status.getparent().remove(status)
            broken = etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
            assert not schema.validate(etree.fromstring(broken, _xsd_parser()))
            rendered[MISLAKA_OUT / SCHEMA_INVALID_FILE] = broken
    return rendered


# --- Har HaBituach ----------------------------------------------------------

HAR_SHEET = "תיק ביטוחי"
HAR_TITLE = "התיק הביטוחי, הופק מאתר 'הר הביטוח' של משרד האוצר, בתאריך"
HAR_DATE = "26/11/2026"
HAR_HEADERS = [
    "תעודת זהות",
    "ענף ראשי",
    "ענף (משני)",
    "סוג מוצר",
    "חברה",
    "תקופת ביטוח",
    "פרטים נוספים",
    'פרמיה בש"ח',
    "סוג פרמיה",
    "מספר פוליסה",
    "סיווג תכנית",
]


def har_rows() -> list[list[str]]:
    dana, yoav, michal = (CLIENTS[k]["id"] for k in ("dana", "yoav", "michal"))
    alon, tamar, dekel = "אלון חברה לביטוח", "תמר ביטוח", "דקל ביטוח"
    note = f"{SENTINEL_HAR_FREE_TEXT} הערה חופשית"
    return [
        # one policy, two branches: becomes a single policy, premiums added
        [dana, "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", alon, "01/06/2015 - 31/05/2045", note, "120.50", "חודשית", "AL-1000001", "אישי"],
        [dana, "ביטוח חיים", "אובדן כושר עבודה", "אובדן כושר עבודה", alon, "01/09/2016 - 31/05/2045", "", "210.00", "חודשית", "AL-1000001", "אישי"],
        # health rows: imported with a fixed label, company, premium and start date only
        [dana, "ביטוח בריאות", "ניתוחים", "ניתוחים וטיפולים מחליפי ניתוח", alon, "01/01/2019 - 31/12/2099", note, "89.90", "חודשית", "HL-0000001", "אישי"],
        # yearly premium
        [dana, "ביטוח כללי", "דירה", "ביטוח דירה", alon, "15/02/2026 - 14/02/2027", "", "1440.00", "שנתית", "HB-DIRA-77", "אישי"],
        [yoav, "ביטוח חיים", "משכנתא", "ביטוח חיים למשכנתא", tamar, "01/01/2020 - 31/12/2044", "", "95.90", "חודשית", "TM-300200", "אישי"],
        [yoav, "תאונות אישיות", "תאונות אישיות", "ביטוח תאונות אישיות", tamar, "01/03/2024 - 28/02/2027", "", "480.00", "שנתית", "TM-300201", "קבוצתי"],
        # critical illness, listed under a life main branch
        [yoav, "ביטוח חיים", "מחלות קשות", "ביטוח מחלות קשות", tamar, "01/03/2021 - 28/02/2051", "", "64.00", "חודשית", "TM-300202", "אישי"],
        # one-off premium: no monthly deposit; numeric-looking policy number
        [michal, "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", dekel, "10/10/2010 - 09/10/2030", "", "5000.00", "חד פעמית", "88012345", "אישי"],
        [michal, "ביטוח בריאות", "סיעודי", "ביטוח סיעודי קבוצתי", dekel, "01/01/2012 - 31/12/2099", "", "150.00", "חודשית", "HL-0000002", "קבוצתי"],
        [yoav, "ביטוח בריאות", "שיניים", "ביטוח שיניים", tamar, "01/07/2025 - 30/06/2026", note, "540.00", "שנתית", "HL-0000003", "קבוצתי"],
    ]


def har_dirty_rows() -> list[list[str]]:
    dana, yoav = CLIENTS["dana"]["id"], CLIENTS["yoav"]["id"]
    tamar = "תמר ביטוח"
    good = [yoav, "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", tamar, "01/05/2022 - 30/04/2042", "", "75.00", "חודשית", "TM-400100", "אישי"]
    duplicate_first = [dana, "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", tamar, "01/07/2021 - 30/06/2041", "", "50.00", "חודשית", "TM-400200", "אישי"]
    duplicate_last = list(duplicate_first)
    duplicate_last[7] = "55.00"
    return [
        good,
        ["", "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", tamar, "01/05/2022 - 30/04/2042", "", "10.00", "חודשית", "TM-400101", "אישי"],
        [INVALID_ID, "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", tamar, "01/05/2022 - 30/04/2042", "", "20.00", "חודשית", "TM-400102", "אישי"],
        [dana, "ביטוח חיים", "ריסק", "ביטוח חיים - ריסק", tamar, "01/05/2022 - 30/04/2042", "", "30.00", "חודשית", "", "אישי"],
        duplicate_first,
        duplicate_last,
    ]


def _xlsx_bytes(rows: list[list[str]]) -> bytes:
    """Same layout as the real export template: title in B2 (merged B2:E2),
    date in F2, headers in row 4, data from row 5, right-to-left sheet."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = HAR_SHEET
    sheet.sheet_view.rightToLeft = True
    sheet["B2"] = HAR_TITLE
    sheet.merge_cells("B2:E2")
    sheet["F2"] = HAR_DATE
    for column, header in enumerate(HAR_HEADERS, 1):
        sheet.cell(row=4, column=column, value=header)
    for offset, row in enumerate(rows):
        for column, value in enumerate(row, 1):
            if value == "":
                continue
            cell = sheet.cell(row=5 + offset, column=column)
            if column == 8:  # the premium is a number in the real export
                cell.value = float(value)
                cell.number_format = "0.00"
            else:
                cell.value = value
    raw = io.BytesIO()
    workbook.save(raw)
    # Rewrite the zip with fixed timestamps so the file is byte-stable.
    stable = io.BytesIO()
    with zipfile.ZipFile(raw) as source, zipfile.ZipFile(stable, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            info = zipfile.ZipInfo(item.filename, date_time=(2026, 11, 26, 11, 51, 18))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = item.external_attr
            content = source.read(item.filename)
            if item.filename == "docProps/core.xml":  # openpyxl stamps "now" on save
                content = re.sub(rb"(<dcterms:(created|modified)[^>]*>)[^<]*", rb"\g<1>2026-11-26T11:51:18Z", content)
            target.writestr(info, content)
    return stable.getvalue()


def _csv_bytes(rows: list[list[str]]) -> bytes:
    """What "save as CSV" gives for the sheet: same rows, UTF-8 with BOM."""
    width = len(HAR_HEADERS)
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\r\n")
    writer.writerow([""] * width)
    writer.writerow(["", HAR_TITLE, "", "", "", HAR_DATE] + [""] * (width - 6))
    writer.writerow([""] * width)
    writer.writerow(HAR_HEADERS)
    writer.writerows(rows)
    return b"\xef\xbb\xbf" + text.getvalue().encode("utf-8")


def render_har_habituach() -> dict[Path, bytes]:
    rendered: dict[Path, bytes] = {}
    for stem, rows in (("HbResults-synthetic", har_rows()), ("HbResults-synthetic-dirty", har_dirty_rows())):
        rendered[HAR_OUT / f"{stem}.xlsx"] = _xlsx_bytes(rows)
        rendered[HAR_OUT / f"{stem}.csv"] = _csv_bytes(rows)
    return rendered


def render_all() -> dict[Path, bytes]:
    return {**render_mislaka(), **render_har_habituach()}


def main() -> None:
    for path, payload in render_all().items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        print(f"wrote {path.relative_to(ROOT)} ({len(payload)} bytes)")


if __name__ == "__main__":
    main()
