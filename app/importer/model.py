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


@dataclass(frozen=True)
class ParsedCoverage:
    coverage_type: str
    amount: Decimal | None = None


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
        "unsupported_id_type",  # Mislaka: passport / corporation / other
        "missing_policy_number",
        "missing_company",
        "duplicate_policy",
        "health_not_imported",
    }
)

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
COVERAGE_OTHER = "אחר"

PRODUCT_OTHER = "אחר"
