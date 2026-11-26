"""Synthetic data only. Names, ID numbers, phones and policy numbers here are
invented; ID numbers are generated to pass the check digit."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from sqlalchemy import text

from app.auth import Principal
from app.db import Zone, connect
from app.dlp.israeli_id import with_check_digit
from app.vault.repository import ClientIdentity, upsert_client, upsert_policy


@dataclass
class SeededPolicy:
    token: str
    number: str
    company: str


@dataclass
class SeededClient:
    token: str
    identity: ClientIdentity
    policies: list[SeededPolicy] = field(default_factory=list)

    @property
    def full_name(self) -> str:
        return f"{self.identity.first_name} {self.identity.last_name}"


def identity(n: int, first: str, last: str) -> ClientIdentity:
    return ClientIdentity(
        id_number=with_check_digit(f"{31000000 + n * 7919:08d}"),
        first_name=first,
        last_name=last,
        phone=f"052-{5550000 + n:07d}",
        email=f"synthetic{n}@example.test",
        address=f"רחוב הדוגמה {n}, קריית בדיה",
        date_of_birth=date(1970 + n % 30, 1 + n % 12, 1 + n % 28),
    )


DEFAULT_POLICIES = [
    # product, company, policy number, balance, deposit, dep fee, acc fee, track, month, year
    ("קרן פנסיה", "מנורה מבטחים", "7700{n:04d}11", 412345.67, 2150.00, 1.49, 0.22, "מסלול לבני 50 ומטה", 3, 2012),
    ("קופת גמל", "אלטשולר שחם", "8800{n:04d}22", 98765.43, 800.00, 0.00, 0.65, "מניות", 11, 2018),
    ("ביטוח מנהלים", "הפניקס", "9900{n:04d}33", 250000.00, 1200.00, 3.50, 1.05, "כללי", 6, 2005),
]


def seed_client(
    uploader: Principal,
    ident: ClientIdentity,
    *,
    n: int = 1,
    assign_to: list[str] | None = None,
    age: int = 45,
) -> SeededClient:
    """Insert one synthetic client the way the import service will: identity to
    the vault, tokenized data to analytics, all on the IMPORT role."""
    with connect(Zone.IMPORT, uploader) as conn:
        token, created = upsert_client(conn, uploader.agency_id, ident)
        seeded = SeededClient(token=token, identity=ident)
        if created:
            conn.execute(
                text(
                    "INSERT INTO analytics.client_profile (client_token, agency_id, age, gender,"
                    " marital_status, num_children) VALUES (:t, :a, :age, 'F', 'married', 2)"
                ),
                {"t": token, "a": uploader.agency_id, "age": age},
            )
            for agent in assign_to if assign_to is not None else [uploader.user_id]:
                conn.execute(
                    text("INSERT INTO analytics.client_assignment VALUES (:t, :u, :a)"),
                    {"t": token, "u": agent, "a": uploader.agency_id},
                )
        for product, company, number, bal, dep, fee_d, fee_a, track, month, year in DEFAULT_POLICIES:
            number = number.format(n=n)
            ptoken, pcreated = upsert_policy(conn, uploader.agency_id, token, company, number)
            seeded.policies.append(SeededPolicy(ptoken, number, company))
            if not pcreated:
                continue
            conn.execute(
                text(
                    "INSERT INTO analytics.policies (policy_token, client_token, agency_id,"
                    " product_type, managing_company, status, balance, monthly_deposit,"
                    " deposit_fee_pct, accumulation_fee_pct, investment_track, join_month, join_year)"
                    " VALUES (:p, :t, :a, :product, :company, 'active', :bal, :dep, :fd, :fa,"
                    " :track, :m, :y)"
                ),
                {
                    "p": ptoken, "t": token, "a": uploader.agency_id, "product": product,
                    "company": company, "bal": bal + n, "dep": dep, "fd": fee_d, "fa": fee_a,
                    "track": track, "m": month, "y": year,
                },
            )
            conn.execute(
                text(
                    "INSERT INTO analytics.coverages (policy_token, client_token, agency_id,"
                    " coverage_type, amount) VALUES (:p, :t, :a, 'death', :amt)"
                ),
                {"p": ptoken, "t": token, "a": uploader.agency_id, "amt": 500000 + n},
            )
    return seeded
