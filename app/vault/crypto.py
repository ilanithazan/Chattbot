"""Field-level encryption and the keyed lookup index for the identity vault."""
from __future__ import annotations

import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION = b"\x01"


class FieldCipher:
    """AES-256-GCM. Each value is bound to its row and column (the `context`),
    so a ciphertext copied into another row or column fails to decrypt."""

    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: str | None, context: str) -> bytes | None:
        if plaintext is None or plaintext == "":
            return None
        nonce = os.urandom(12)
        return _VERSION + nonce + self._aead.encrypt(nonce, plaintext.encode(), context.encode())

    def decrypt(self, blob: bytes | None, context: str) -> str | None:
        if blob is None:
            return None
        blob = bytes(blob)
        if blob[:1] != _VERSION:
            raise ValueError("unknown ciphertext version")
        return self._aead.decrypt(blob[1:13], blob[13:], context.encode()).decode()


def lookup_hmac(key: bytes, kind: str, value: str) -> bytes:
    """Keyed HMAC used only inside the vault to recognise a value that was
    imported before (same client, same policy). Not a token, never leaves the
    vault, never sent to the LLM."""
    return hmac.new(key, f"{kind}\x00{value}".encode(), hashlib.sha256).digest()


def normalize_id_number(raw: str, id_type: str = "israeli_id") -> str:
    if id_type == "passport":
        value = "".join(raw.split()).upper()
        if not 3 <= len(value) <= 20:
            raise ValueError("passport number must have 3-20 characters")
        return value
    if id_type != "israeli_id":
        raise ValueError("unsupported id type")
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not 1 <= len(digits) <= 9:
        raise ValueError("ID number must have 1-9 digits")
    return digits.zfill(9)


def normalize_policy_number(raw: str) -> str:
    return "".join(raw.split()).upper()
