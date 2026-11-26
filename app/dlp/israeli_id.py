"""Israeli ID number (ת"ז) check digit."""
from __future__ import annotations


def is_valid_israeli_id(digits: str) -> bool:
    """True for a 1-9 digit string that passes the check digit once left-padded
    to 9 digits. All-zero strings are rejected."""
    if not digits.isascii() or not digits.isdigit() or not 1 <= len(digits) <= 9:
        return False
    padded = digits.zfill(9)
    if padded == "000000000":
        return False
    total = 0
    for i, ch in enumerate(padded):
        n = int(ch) * (1 + i % 2)
        total += n if n < 10 else n - 9
    return total % 10 == 0


def with_check_digit(first_eight: str) -> str:
    """Synthetic data helper: complete 8 digits into a valid 9-digit ID."""
    assert len(first_eight) == 8 and first_eight.isdigit()
    for d in "0123456789":
        if is_valid_israeli_id(first_eight + d):
            return first_eight + d
    raise AssertionError("unreachable")
