"""Checks the Claude API key in ANTHROPIC_API_KEY and says what is wrong
with it. Prints the key's length and first 11 characters only, never the key.

    python scripts/check_api_key.py
"""
from __future__ import annotations

import os
import re
import sys

import anthropic


def describe(exc: anthropic.APIStatusError) -> str:
    body = exc.body if isinstance(exc.body, dict) else {}
    err = body.get("error") if isinstance(body.get("error"), dict) else {}
    return f"status {exc.status_code} | type: {err.get('type')} | message: {err.get('message')}"


def main() -> int:
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    print(f"1. key present: {'yes' if key else 'NO'} | length: {len(key)} | starts with: {key[:11]}")
    if not key:
        print("   -> ANTHROPIC_API_KEY is empty in this terminal window. Export it and run again.")
        return 2
    odd = sorted({ch for ch in key if not re.match(r"[A-Za-z0-9_\-]", ch)})
    print(f"2. unexpected characters in the key: {len(odd)}"
          + (" (quotes, spaces or other symbols were copied along with it)" if odd else ""))
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        print("   note: ANTHROPIC_AUTH_TOKEN is also set and is sent too. Run: unset ANTHROPIC_AUTH_TOKEN")
    if os.environ.get("ANTHROPIC_BASE_URL"):
        print("   note: ANTHROPIC_BASE_URL is set, so requests do not go to api.anthropic.com.")

    client = anthropic.Anthropic(max_retries=0)
    try:
        models = [m.id for m in client.models.list(limit=100)]
        print(f"3. key accepted: yes | models this key can use: {len(models)}")
        wanted = os.environ.get("LLM_MODEL", "claude-sonnet-5-5")
        print(f"4. {wanted} available: {'yes' if wanted in models else 'NO'}")
        if wanted not in models:
            print("   models available:", ", ".join(sorted(models)[:30]))
    except anthropic.APIStatusError as exc:
        print("3. key accepted: NO |", describe(exc))
        return 1
    except anthropic.APIConnectionError:
        print("3. could not reach the API (network, VPN or proxy).")
        return 1
    try:
        client.messages.create(model=wanted, max_tokens=16, messages=[{"role": "user", "content": "ping"}])
        print("5. test message: OK. The key works; run scripts/e2e_real_api.py now.")
        return 0
    except anthropic.APIStatusError as exc:
        print("5. test message: FAILED |", describe(exc))
        return 1


if __name__ == "__main__":
    sys.exit(main())
