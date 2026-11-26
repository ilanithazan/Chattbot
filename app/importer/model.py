"""Parser output. Plain data, no database and no LLM code.

Everything in ``ParsedClient`` and ``ParsedPolicy.policy_number`` /
``client_id_number`` is an identifier and belongs in the vault. A
``RejectedRow`` never carries a value from the file: only where the problem
is (row number or element path) and a reason category.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal


@dataclass(frozen=True)
class ParsedClient:
    id_number: str
    first_name: str | None = None
    last_name: str | None = None
    phone: str | None = None
    email: str | None = None
    address: str | None = None
    date_of_birth: date | None = None
    gender: str | None = None
    marital_status: str | None = None
    num_children: int | None = None
    id_type: str = "israeli_id"  # ID_ISRAELI | ID_PASSPORT; clients are keyed by (id_type, id_number)


@dataclass(frozen=True)
class ParsedCoverage:
    coverage_type: str
    amount: Decimal | None = None
    payout_type: str | None = None  # PAYOUT_MONTHLY | PAYOUT_LUMP_SUM | None when unknown
    payout_type_source: str | None = None  # SOURCE_FILE | SOURCE_DEFAULT | None when payout_type is None


@dataclass(frozen=True)
class ParsedOwner:
    """Policy owner who is a person other than the insured / member.
    Corporate owners (employers) are never imported."""

    id_number: str
    id_type: str  # ID_ISRAELI | ID_PASSPORT
    name: str | None = None


@dataclass(frozen=True)
class ParsedPolicy:
    client_id_number: str
    policy_number: str
    managing_company: str
    product_type: str
    status: str | None = None
    balance: Decimal | None = None
    monthly_deposit: Decimal | None = None
    deposit_fee_pct: Decimal | None = None
    accumulation_fee_pct: Decimal | None = None
    investment_track: str | None = None
    join_date: date | None = None
    coverages: list[ParsedCoverage] = field(default_factory=list)
    agent_license: str | None = None
    client_id_type: str = "israeli_id"
    # Insurance premium brought to one month: Har HaBituach, and Mislaka pure risk products.
    monthly_premium: Decimal | None = None
    distributor_number: str | None = None  # the distributor's number at the managing company
    owner: ParsedOwner | None = None
    deposit_fee_source: str | None = None  # FEE_STRUCTURE | FEE_ACTUAL | None when the fee is None
    accumulation_fee_source: str | None = None


@dataclass(frozen=True)
class RejectedRow:
    location: str
    reason: str  # a category from REJECTION_REASONS, never a value from the file


@dataclass(frozen=True)
class ParseResult:
    source: str
    clients: list[ParsedClient] = field(default_factory=list)
    policies: list[ParsedPolicy] = field(default_factory=list)
    rejected: list[RejectedRow] = field(default_factory=list)


SOURCE_MISLAKA = "mislaka"
SOURCE_HAR_HABITUACH = "har_habituach"

REJECTION_REASONS = frozenset(
    {
        "schema_invalid",  # not well-formed, or fails the Mislaka XSDs
        "unsafe_xml",  # carries a DOCTYPE (entity declarations)
        "unsupported_format",  # not XLSX / CSV, or unreadable
        "header_not_found",  # Har HaBituach: the header row is missing
        "missing_id",
        "invalid_id_check_digit",
        "unsupported_id_type",  # Mislaka: the insured is not identified by ID or passport
        "missing_policy_number",
        "missing_company",
        "duplicate_policy",
    }
)

ID_ISRAELI = "israeli_id"
ID_PASSPORT = "passport"

PAYOUT_MONTHLY = "monthly"
PAYOUT_LUMP_SUM = "lump_sum"
SOURCE_FILE = "file"  # the file states how the amount is paid
SOURCE_DEFAULT = "default"  # decided by the coverage type

FEE_STRUCTURE = "structure"  # the yearly rate set for the client
FEE_ACTUAL = "actual"  # the rate actually charged in the reported month

# Display strings (Hebrew). The explicit code maps live next to each parser.
STATUS_ACTIVE = "פעיל"
STATUS_INACTIVE = "לא פעיל"

GENDER_MALE = "זכר"
GENDER_FEMALE = "נקבה"

COVERAGE_DEATH = "מוות"
COVERAGE_ACCIDENTAL_DEATH = "מוות מתאונה"
COVERAGE_DISABILITY = "נכות"
COVERAGE_ACCIDENTAL_DISABILITY = "נכות מתאונה"
COVERAGE_WORK_INCAPACITY = "אובדן כושר עבודה"
COVERAGE_DEATH_AND_INCAPACITY = "מוות ואובדן כושר עבודה"
COVERAGE_PREMIUM_WAIVER = "שחרור מתשלום"
COVERAGE_SURVIVORS = "שארים"
COVERAGE_PERSONAL_ACCIDENTS = "תאונות אישיות"
COVERAGE_CRITICAL_ILLNESS = "מחלות קשות"
COVERAGE_OTHER = "אחר"

PRODUCT_OTHER = "אחר"
