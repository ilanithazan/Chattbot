"""Database access. Every connection is opened for one Principal and one
DB role ("zone"); row-level security in Postgres does the filtering.

Zones map to separate Postgres roles with different grants:

  APP     analytics only (tokens, no identifiers). Used by chat and the API.
  IMPORT  vault + analytics, read/write. Used only by the import service.
  REID    vault read, limited to clients the principal may see. Re-identification.
  DLP     vault read, agency-wide. Used only to build the in-memory blocklist.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum

from sqlalchemy import Connection, Engine, create_engine, text

from app.auth import Principal
from app.settings import get_settings


class Zone(StrEnum):
    APP = "app"
    IMPORT = "import"
    REID = "reid"
    DLP = "dlp"


_engines: dict[Zone, Engine] = {}


def _engine(zone: Zone) -> Engine:
    if zone not in _engines:
        s = get_settings()
        url = {
            Zone.APP: s.db_url_app,
            Zone.IMPORT: s.db_url_import,
            Zone.REID: s.db_url_reid,
            Zone.DLP: s.db_url_dlp,
        }[zone]
        if not url:
            raise RuntimeError(f"database URL for zone '{zone}' is not set")
        _engines[zone] = create_engine(url, pool_pre_ping=True)
    return _engines[zone]


def dispose_engines() -> None:
    for e in _engines.values():
        e.dispose()
    _engines.clear()


@contextmanager
def connect(zone: Zone, principal: Principal) -> Iterator[Connection]:
    """One transaction, scoped to the principal. The settings are
    transaction-local, so a pooled connection never carries them over."""
    with _engine(zone).begin() as conn:
        conn.execute(
            text(
                "SELECT set_config('app.agency_id', :a, true),"
                " set_config('app.user_id', :u, true),"
                " set_config('app.role', :r, true)"
            ),
            {"a": principal.agency_id, "u": principal.user_id, "r": principal.role.value},
        )
        yield conn
