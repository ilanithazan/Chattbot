from __future__ import annotations

from fastapi import Depends, FastAPI

from app.auth import Principal, current_principal

app = FastAPI(title="Formaly pension chat", docs_url=None, redoc_url=None)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/api/me")
def me(principal: Principal = Depends(current_principal)) -> dict:
    return {
        "user_id": principal.user_id,
        "agency_id": principal.agency_id,
        "role": principal.role.value,
    }


@app.get("/api/clients")
def list_clients(principal: Principal = Depends(current_principal)) -> list[dict]:
    """The client picker. Tokens come from analytics (RLS decides which);
    names are attached for display by the re-identification step."""
    from sqlalchemy import text

    from app.db import Zone, connect
    from app.vault.reidentify import client_names

    with connect(Zone.APP, principal) as conn:
        tokens = conn.execute(text("SELECT client_token FROM analytics.client_profile")).scalars().all()
    names = client_names(principal, tokens)
    return sorted(
        ({"client_token": t, "name": names.get(t, t)} for t in tokens), key=lambda c: c["name"]
    )
