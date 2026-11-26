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
