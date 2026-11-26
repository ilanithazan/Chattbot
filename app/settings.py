"""Runtime configuration. Everything secret comes from the environment
(the secrets manager in staging/production); nothing is read from git."""
from __future__ import annotations

import base64
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"


def _key(name: str) -> bytes:
    raw = os.environ.get(name, "")
    if not raw:
        raise RuntimeError(f"{name} is not set")
    key = base64.b64decode(raw)
    if len(key) != 32:
        raise RuntimeError(f"{name} must be 32 bytes, base64-encoded")
    return key


@dataclass(frozen=True)
class Settings:
    env: str
    db_url_migrate: str
    db_url_app: str
    db_url_import: str
    db_url_reid: str
    db_url_dlp: str
    jwt_secret: str
    jwt_algorithm: str
    llm_model: str
    llm_max_tokens: int
    llm_effort: str
    llm_max_tool_rounds: int
    tool_row_cap: int
    price_input_per_mtok_usd: float
    price_output_per_mtok_usd: float
    conversation_retention_days: int
    alert_webhook_url: str

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    # Keys are read on demand so that code paths that never touch the vault
    # (and their tests) do not need them.
    @property
    def vault_encryption_key(self) -> bytes:
        return _key("VAULT_ENCRYPTION_KEY")

    @property
    def vault_hmac_key(self) -> bytes:
        return _key("VAULT_HMAC_KEY")

    @property
    def system_prompt(self) -> str:
        return (CONFIG_DIR / "system_prompt.txt").read_text(encoding="utf-8").strip()

    @property
    def system_prompt_tools(self) -> str:
        """Added to the system prompt in "all my clients" mode."""
        return (CONFIG_DIR / "system_prompt_tools.txt").read_text(encoding="utf-8").strip()


@lru_cache
def get_settings() -> Settings:
    env = os.environ
    return Settings(
        env=env.get("APP_ENV", "dev"),
        db_url_migrate=env.get("DATABASE_URL_MIGRATE", ""),
        db_url_app=env.get("DATABASE_URL_APP", ""),
        db_url_import=env.get("DATABASE_URL_IMPORT", ""),
        db_url_reid=env.get("DATABASE_URL_REID", ""),
        db_url_dlp=env.get("DATABASE_URL_DLP", ""),
        jwt_secret=env.get("JWT_SECRET", ""),
        jwt_algorithm=env.get("JWT_ALGORITHM", "HS256"),
        llm_model=env.get("LLM_MODEL", "claude-sonnet-5-5"),
        llm_max_tokens=int(env.get("LLM_MAX_TOKENS", "16000")),
        llm_effort=env.get("LLM_EFFORT", "medium"),
        llm_max_tool_rounds=int(env.get("LLM_MAX_TOOL_ROUNDS", "5")),
        tool_row_cap=int(env.get("TOOL_ROW_CAP", "200")),
        # Used only for the daily spend limit. Keep in line with the model in LLM_MODEL.
        price_input_per_mtok_usd=float(env.get("LLM_PRICE_INPUT_PER_MTOK_USD", "2.00")),
        price_output_per_mtok_usd=float(env.get("LLM_PRICE_OUTPUT_PER_MTOK_USD", "10.00")),
        conversation_retention_days=int(env.get("CONVERSATION_RETENTION_DAYS", "90")),
        alert_webhook_url=env.get("ALERT_WEBHOOK_URL", ""),
    )
