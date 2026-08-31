"""
Base62 encoding utilities.

Base62 (0-9, a-z, A-Z) is used instead of base64 because it is
URL-safe by construction — no '+', '/', or '=' characters that would
need escaping in a path segment.

With a 5-character limit, base62 gives us 62**5 = 916,132,832 possible
short codes. That is our hard capacity ceiling; see MAX_ID in models.py
for how we guard against exceeding it.
"""

import hashlib

from django.conf import settings

ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
BASE = len(ALPHABET)  # 62


def encode_base62(number: int) -> str:
    """Encode a non-negative integer into a base62 string."""
    if number < 0:
        raise ValueError("Cannot encode a negative number")
    if number == 0:
        return ALPHABET[0]

    digits = []
    while number > 0:
        number, remainder = divmod(number, BASE)
        digits.append(ALPHABET[remainder])
    return "".join(reversed(digits))


def decode_base62(code: str) -> int:
    """Decode a base62 string back into an integer."""
    number = 0
    for char in code:
        number = number * BASE + ALPHABET.index(char)
    return number


# ---------------------------------------------------------------------------
# ID obfuscation — makes short codes non-sequential / non-guessable.
#
# We still derive codes from the row's auto-increment primary key (so
# creation stays O(1) with no uniqueness retries — see models.py for
# why that matters). But instead of base62-encoding the raw id
# (which would make /1/, /2/, /3/... trivially enumerable), we first
# run the id through a keyed, reversible permutation. The result looks
# random, but is still a *bijection* — every id maps to exactly one
# code and vice versa, so there is still zero collision risk.
#
# Technique: a small keyed Feistel network (the same family of
# construction used inside DES/Blowfish) plus "cycle-walking"
# (Black & Rogaway, 2002) to keep the output inside our exact
# [0, MAX_ID] range even though a Feistel network naturally operates
# on power-of-two-sized spaces.
# ---------------------------------------------------------------------------

_FEISTEL_ROUNDS = 4
_DOMAIN_BITS = 30  # smallest power-of-two space that covers 62**5
_HALF_BITS = _DOMAIN_BITS // 2
_HALF_MASK = (1 << _HALF_BITS) - 1
_MAX_CYCLE_WALK_ITERATIONS = 1000


def _feistel_key() -> bytes:
    """Derive a stable secret key from Django's SECRET_KEY.

    Never log or expose this key — anyone who has it can invert codes
    back to sequential ids and enumerate the whole table, which is
    exactly what this scheme exists to prevent.
    """
    raw = f"{settings.SECRET_KEY}:shortener-code-obfuscation".encode()
    return hashlib.sha256(raw).digest()


def _round_function(value: int, key: bytes, round_index: int) -> int:
    data = value.to_bytes(4, "big") + key + bytes([round_index])
    digest = hashlib.sha256(data).digest()
    return int.from_bytes(digest[:4], "big") & _HALF_MASK


def _feistel_forward(x: int, key: bytes) -> int:
    left = (x >> _HALF_BITS) & _HALF_MASK
    right = x & _HALF_MASK
    for round_index in range(_FEISTEL_ROUNDS):
        left, right = right, left ^ _round_function(right, key, round_index)
    return (left << _HALF_BITS) | right


def _feistel_inverse(x: int, key: bytes) -> int:
    left = (x >> _HALF_BITS) & _HALF_MASK
    right = x & _HALF_MASK
    for round_index in reversed(range(_FEISTEL_ROUNDS)):
        left, right = right ^ _round_function(left, key, round_index), left
    return (left << _HALF_BITS) | right


def obfuscate_id(number: int, max_value: int) -> int:
    """Map `number` (0..max_value) to a different value in the same
    range, deterministically and reversibly, via a keyed permutation.

    This is what makes codes non-sequential while remaining a true
    bijection — no collisions, no retries, still a single DB write.
    """
    if not (0 <= number <= max_value):
        raise ValueError("number out of range for obfuscation")

    key = _feistel_key()
    value = number
    for _ in range(_MAX_CYCLE_WALK_ITERATIONS):
        value = _feistel_forward(value, key)
        if value <= max_value:
            return value
    raise RuntimeError("Cycle walk did not converge — check domain sizing")


def deobfuscate_id(value: int, max_value: int) -> int:
    """Inverse of obfuscate_id. Not needed on the redirect hot path
    (we look codes up by the stored string, not by re-deriving the
    id), but kept for admin tooling / debugging."""
    if not (0 <= value <= max_value):
        raise ValueError("value out of range for de-obfuscation")

    key = _feistel_key()
    number = value
    for _ in range(_MAX_CYCLE_WALK_ITERATIONS):
        number = _feistel_inverse(number, key)
        if number <= max_value:
            return number
    raise RuntimeError("Cycle walk did not converge — check domain sizing")
