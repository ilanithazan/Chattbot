"""Import service: uploaded bytes -> parsers -> vault + analytics.

Raw files are handled in memory only. Nothing of an upload is written to
disk, logged or stored: after the import only the parsed fields remain,
identities encrypted in the vault and tokenized data in analytics. The file
name is echoed to the uploader in the response and kept nowhere.

Runs on Zone.IMPORT, which Postgres confines to the uploader's agency."""
from __future__ import annotations

import io
import json
import zipfile
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date

from sqlalchemy import Connection, text

from app.auth import Principal
from app.db import Zone, connect
from app.importer.har_habituach import parse_har_habituach
from app.importer.mislaka import parse_mislaka
from app.importer.model import ParsedClient, ParsedPolicy, ParseResult, RejectedRow
from app.vault.repository import ClientIdentity, PolicyOwner, upsert_client, upsert_policy

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 500
MAX_ARCHIVE_UNPACKED_BYTES = 200 * 1024 * 1024


class FileTooLarge(Exception):
    pass


@dataclass
class FileReport:
    name: str  # shown to the uploader only; never stored
    source: str
    clients: int
    policies: int
    rejected: list[dict] = field(default_factory=list)  # {"location", "reason"}


@dataclass
class ImportSummary:
    files: list[FileReport] = field(default_factory=list)
    clients_found: int = 0
    clients_new: int = 0
    policies_new: int = 0
    policies_updated: int = 0
    rows_rejected: int = 0
    # New clients that the distributor mapping gave to an agent other than the
    # uploader. A count only: the uploader may not be allowed to see who they are.
    clients_assigned_to_others: int = 0
    rejections_by_reason: dict[str, int] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


# -- reading the upload ------------------------------------------------------

def _failed(source: str, reason: str) -> ParseResult:
    return ParseResult(source=source, rejected=[RejectedRow("file", reason)])


def parse_upload(filename: str, data: bytes) -> list[tuple[str, ParseResult]]:
    """One uploaded file -> one or more (display name, ParseResult).
    A ZIP of Mislaka XML files yields one result per XML inside."""
    if len(data) > MAX_FILE_BYTES:
        raise FileTooLarge()
    head = data[:8]
    if head.startswith(b"PK\x03\x04"):
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
            members = archive.infolist()
        except zipfile.BadZipFile:
            return [(filename, _failed("unknown", "unsupported_format"))]
        if any(m.filename == "[Content_Types].xml" for m in members):  # an .xlsx is a zip too
            return [(filename, parse_har_habituach(data, filename))]
        return _parse_archive(filename, archive, members)
    if head.startswith(b"\xd0\xcf\x11\xe0"):  # legacy .xls: not supported
        return [(filename, _failed("har_habituach", "unsupported_format"))]
    if data.lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n\x00")[:1] == b"<":
        return [(filename, parse_mislaka(data))]
    return [(filename, parse_har_habituach(data, filename))]


def _parse_archive(filename, archive: zipfile.ZipFile, members) -> list[tuple[str, ParseResult]]:
    files = [m for m in members if not m.is_dir()]
    if len(files) > MAX_ARCHIVE_MEMBERS:
        return [(filename, _failed("mislaka", "archive_too_large"))]
    out, unpacked = [], 0
    for index, member in enumerate(files, 1):
        label = f"{filename} › {member.filename.rsplit('/', 1)[-1]}"
        # Sizes come from the archive directory, so a zip bomb is refused before unpacking.
        unpacked += member.file_size
        if member.file_size > MAX_FILE_BYTES or unpacked > MAX_ARCHIVE_UNPACKED_BYTES:
            out.append((label, _failed("mislaka", "archive_too_large")))
            break
        if not member.filename.lower().endswith(".xml") or member.flag_bits & 0x1:
            out.append((label, _failed("mislaka", "unsupported_format")))
            continue
        with archive.open(member) as handle:
            content = handle.read(MAX_FILE_BYTES + 1)
        if len(content) > MAX_FILE_BYTES:
            out.append((label, _failed("mislaka", "archive_too_large")))
            continue
        out.append((label, parse_mislaka(content)))
    return out or [(filename, _failed("mislaka", "unsupported_format"))]


# -- writing -----------------------------------------------------------------

def _age(born: date | None, today: date) -> int | None:
    if born is None:
        return None
    return today.year - born.year - ((today.month, today.day) < (born.month, born.day))


def _merge_client(a: ParsedClient, b: ParsedClient) -> ParsedClient:
    values = {k: (v if v is not None else getattr(b, k)) for k, v in asdict(a).items()}
    return ParsedClient(**values)


def import_files(principal: Principal, uploads: list[tuple[str, bytes]]) -> ImportSummary:
    """Parse and import. Raises FileTooLarge before anything is written."""
    parsed: list[tuple[str, ParseResult]] = []
    for filename, data in uploads:
        parsed.extend(parse_upload(filename, data))

    summary = ImportSummary()
    reasons: Counter[str] = Counter()
    clients: dict[tuple[str, str], ParsedClient] = {}
    for name, result in parsed:
        report = FileReport(name, result.source, len(result.clients), len(result.policies),
                            [asdict(r) for r in result.rejected])
        summary.files.append(report)
        reasons.update(r.reason for r in result.rejected)
        for client in result.clients:
            key = (client.id_type, client.id_number)
            clients[key] = _merge_client(clients[key], client) if key in clients else client
    summary.clients_found = len(clients)

    with connect(Zone.IMPORT, principal) as conn:
        distributors = {
            (r.managing_company, r.distributor_number): r.agent_user_id
            for r in conn.execute(
                text("SELECT managing_company, distributor_number, agent_user_id FROM analytics.distributor_map")
            )
        }
        tokens: dict[tuple[str, str], str] = {}
        new_clients: set[str] = set()
        for key, client in clients.items():
            token, created = _write_client(conn, principal, client)
            tokens[key] = token
            if created:
                new_clients.add(token)
        summary.clients_new = len(new_clients)

        assigned: set[str] = set()
        for (name, result), report in zip(parsed, summary.files):
            for policy in result.policies:
                token = tokens.get((policy.client_id_type, policy.client_id_number))
                if token is None:
                    report.rejected.append({"location": "policy", "reason": "client_not_imported"})
                    reasons["client_not_imported"] += 1
                    continue
                outcome = _write_policy(conn, principal, token, policy, result.source)
                if outcome == "other_client":
                    report.rejected.append({"location": "policy", "reason": "policy_of_another_client"})
                    reasons["policy_of_another_client"] += 1
                    continue
                summary.policies_new += outcome == "new"
                summary.policies_updated += outcome == "updated"
                # A new client goes to the agent the distributor number maps to, if any.
                agent = distributors.get((policy.managing_company, policy.distributor_number or ""))
                if agent and token in new_clients and token not in assigned:
                    _assign(conn, principal, token, agent)
                    assigned.add(token)
                    summary.clients_assigned_to_others += agent != principal.user_id
        for token in new_clients - assigned:  # otherwise: to the uploader
            _assign(conn, principal, token, principal.user_id)

        summary.rows_rejected = sum(reasons.values())
        summary.rejections_by_reason = dict(sorted(reasons.items()))
        sources = sorted({result.source for _, result in parsed})
        counts = {
            "clients_found": summary.clients_found, "clients_new": summary.clients_new,
            "policies_new": summary.policies_new, "policies_updated": summary.policies_updated,
            "rows_rejected": summary.rows_rejected,
            "clients_assigned_to_others": summary.clients_assigned_to_others,
        }
        conn.execute(
            text(
                "INSERT INTO analytics.import_runs (agency_id, user_id, source, clients_found,"
                " clients_new, policies_new, policies_updated, rows_rejected,"
                " clients_assigned_to_others, rejections)"
                " VALUES (:a, :u, :s, :clients_found, :clients_new, :policies_new,"
                " :policies_updated, :rows_rejected, :clients_assigned_to_others, CAST(:r AS jsonb))"
            ),
            counts | {"a": principal.agency_id, "u": principal.user_id, "s": ",".join(sources),
                      "r": json.dumps(summary.rejections_by_reason)},
        )
        conn.execute(
            text(
                "INSERT INTO analytics.audit_log (agency_id, user_id, action, detail)"
                " VALUES (:a, :u, 'import.run', CAST(:d AS jsonb))"
            ),
            {"a": principal.agency_id, "u": principal.user_id,
             "d": json.dumps(counts | {"files": len(parsed), "sources": sources})},
        )
    return summary


def _write_client(conn: Connection, principal: Principal, client: ParsedClient) -> tuple[str, bool]:
    token, created = upsert_client(
        conn,
        principal.agency_id,
        ClientIdentity(
            id_number=client.id_number, first_name=client.first_name, last_name=client.last_name,
            phone=client.phone, email=client.email, address=client.address,
            date_of_birth=client.date_of_birth, id_type=client.id_type,
        ),
    )
    params = {
        "t": token, "a": principal.agency_id, "age": _age(client.date_of_birth, date.today()),
        "g": client.gender, "m": client.marital_status, "c": client.num_children,
    }
    # The date of birth stays in the vault; analytics gets the age only. A file
    # without a value (Har HaBituach) keeps what an earlier file supplied.
    conn.execute(
        text(
            "INSERT INTO analytics.client_profile (client_token, agency_id, age, gender,"
            " marital_status, num_children) VALUES (:t, :a, :age, :g, :m, :c)"
            " ON CONFLICT (client_token) DO UPDATE SET"
            " age = coalesce(excluded.age, analytics.client_profile.age),"
            " gender = coalesce(excluded.gender, analytics.client_profile.gender),"
            " marital_status = coalesce(excluded.marital_status, analytics.client_profile.marital_status),"
            " num_children = coalesce(excluded.num_children, analytics.client_profile.num_children),"
            " updated_at = now()"
        ),
        params,
    )
    return token, created


def _assign(conn: Connection, principal: Principal, client_token: str, agent_user_id: str) -> None:
    conn.execute(
        text("INSERT INTO analytics.client_assignment VALUES (:t, :u, :a) ON CONFLICT DO NOTHING"),
        {"t": client_token, "u": agent_user_id, "a": principal.agency_id},
    )


def _write_policy(conn: Connection, principal: Principal, client_token: str, policy: ParsedPolicy, source: str) -> str:
    owner = policy.owner
    token, created = upsert_policy(
        conn, principal.agency_id, client_token, policy.managing_company, policy.policy_number,
        PolicyOwner(owner.id_number, owner.id_type, owner.name) if owner else None,
    )
    existing_client = conn.execute(
        text("SELECT client_token FROM vault.policy_identity WHERE policy_token = :p"), {"p": token}
    ).scalar()
    if existing_client != client_token:
        return "other_client"
    params = {
        "p": token, "t": client_token, "a": principal.agency_id,
        "product": policy.product_type, "company": policy.managing_company, "status": policy.status,
        "bal": policy.balance, "dep": policy.monthly_deposit, "prem": policy.monthly_premium,
        "fd": policy.deposit_fee_pct, "fa": policy.accumulation_fee_pct,
        "fds": getattr(policy, 'deposit_fee_source', None) if policy.deposit_fee_pct is not None else None,
        "fas": getattr(policy, 'accumulation_fee_source', None) if policy.accumulation_fee_pct is not None else None,
        "track": policy.investment_track,
        "jm": policy.join_date.month if policy.join_date else None,
        "jy": policy.join_date.year if policy.join_date else None,
    }
    insert = (
        "INSERT INTO analytics.policies (policy_token, client_token, agency_id, product_type,"
        " managing_company, status, balance, monthly_deposit, monthly_premium, deposit_fee_pct,"
        " accumulation_fee_pct, deposit_fee_source, accumulation_fee_source, investment_track,"
        " join_month, join_year)"
        " VALUES (:p, :t, :a, :product, :company, :status, :bal, :dep, :prem, :fd, :fa, :fds, :fas,"
        " :track, :jm, :jy)"
        " ON CONFLICT (policy_token) DO UPDATE SET updated_at = now(), "
    )
    if source == "mislaka":
        # The Mislaka file is the full picture of the policy: replace its fields
        # (a fee that is now missing becomes NULL, never 0) and its covers.
        conn.execute(
            text(
                insert + "product_type = excluded.product_type, status = excluded.status,"
                " balance = excluded.balance, monthly_deposit = excluded.monthly_deposit,"
                " deposit_fee_pct = excluded.deposit_fee_pct,"
                " accumulation_fee_pct = excluded.accumulation_fee_pct,"
                " deposit_fee_source = excluded.deposit_fee_source,"
                " accumulation_fee_source = excluded.accumulation_fee_source,"
                # Risk products carry a premium in Mislaka; otherwise keep the Har HaBituach one.
                " monthly_premium = coalesce(excluded.monthly_premium, analytics.policies.monthly_premium),"
                " investment_track = excluded.investment_track,"
                " join_month = excluded.join_month, join_year = excluded.join_year"
            ),
            params,
        )
        conn.execute(text("DELETE FROM analytics.coverages WHERE policy_token = :p"), {"p": token})
        covers = policy.coverages
    else:
        # Har HaBituach knows only product, company, premium and start date. It
        # adds the premium and fills gaps; it never overwrites Mislaka data.
        conn.execute(
            text(
                insert + "monthly_premium = coalesce(excluded.monthly_premium, analytics.policies.monthly_premium),"
                " join_month = coalesce(analytics.policies.join_month, excluded.join_month),"
                " join_year = coalesce(analytics.policies.join_year, excluded.join_year)"
            ),
            params,
        )
        has_covers = conn.execute(
            text("SELECT 1 FROM analytics.coverages WHERE policy_token = :p LIMIT 1"), {"p": token}
        ).first()
        covers = [] if has_covers else policy.coverages
    for cover in covers:
        conn.execute(
            text(
                "INSERT INTO analytics.coverages (policy_token, client_token, agency_id,"
                " coverage_type, amount, payout_type, payout_type_source)"
                " VALUES (:p, :t, :a, :ct, :amt, :pt, :pts)"
            ),
            {"p": token, "t": client_token, "a": principal.agency_id, "ct": cover.coverage_type,
             "amt": cover.amount, "pt": cover.payout_type,
             "pts": getattr(cover, 'payout_type_source', None) if cover.payout_type else None},
        )
    return "new" if created else "updated"
