"""Authentication. The only module that reads the JWT.

Currently verifies dev-signed HS256 tokens. When the real Formaly SSO details
arrive, only `decode_token` changes (algorithm, key source, claim names)."""
from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.settings import Settings, get_settings


class Role(StrEnum):
    AGENCY_ADMIN = "agency_admin"  # sees every client of the agency
    AGENT = "agent"  # sees only clients assigned to them


@dataclass(frozen=True)
class Principal:
    user_id: str
    agency_id: str
    role: Role


class AuthError(Exception):
    pass


def decode_token(token: str, settings: Settings) -> Principal:
    if not settings.jwt_secret:
        raise AuthError("auth is not configured")
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["exp", "sub"]},
        )
        return Principal(
            user_id=str(claims["sub"]),
            agency_id=str(claims["agency_id"]),
            role=Role(claims["role"]),
        )
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise AuthError("invalid token") from exc


def make_dev_token(principal: Principal, settings: Settings, ttl_seconds: int = 3600) -> str:
    """Dev and tests only."""
    if settings.is_production:
        raise RuntimeError("dev tokens are disabled in production")
    return jwt.encode(
        {
            "sub": principal.user_id,
            "agency_id": principal.agency_id,
            "role": principal.role.value,
            "exp": int(time.time()) + ttl_seconds,
        },
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


_bearer = HTTPBearer(auto_error=False)


def current_principal(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    settings: Settings = Depends(get_settings),
) -> Principal:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing token")
    try:
        return decode_token(creds.credentials, settings)
    except AuthError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from None
