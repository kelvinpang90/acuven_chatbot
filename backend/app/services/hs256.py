"""Checking an HS256 JWT's shape and signature, with the standard library alone (CHAT-TASK-192).

DESIGN_INTEGRATION.md 5.1 and 15.12: taken out of app.workbench.crm_login,
whose CRM login token it checks as before, and shared with
app.services.webchat_identity, which checks a website's member token. What
the claims must say is each caller's own.

Exactly three segments, each unpadded base64url in its one spelling; the
header and the claims JSON objects; the header's `alg` exactly `HS256`, its
other members (`kid`, `typ`) not looked at. The signature is checked with
every key, each the UTF-8 bytes of its text, by `hmac.compare_digest`, and
only a right one has its claims looked at.

No token or key goes into a log or an exception's message.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from collections.abc import Iterable

ALGORITHM = "HS256"

_SEGMENT = re.compile(r"[A-Za-z0-9_-]*")


def usable_keys(keys: object) -> list[bytes]:
    """The keys given, as the UTF-8 bytes each is checked with; empty ones and anything not text left out.

    One that cannot be spelled in UTF-8 (a lone surrogate) is left out too,
    rather than raised on with a message quoting it.
    """
    if isinstance(keys, (str, bytes)):
        raise TypeError("the keys must be a sequence of strings, not one string")
    if not isinstance(keys, Iterable):
        raise TypeError("the keys must be a sequence of strings")
    usable = []
    for key in keys:
        if not isinstance(key, str) or not key:
            continue
        try:
            usable.append(key.encode("utf-8"))
        except UnicodeEncodeError:
            continue
    return usable


def _segment(text: str) -> bytes | None:
    """An unpadded base64url segment's bytes, in its one spelling; None for anything else."""
    if _SEGMENT.fullmatch(text) is None or len(text) % 4 == 1:
        return None
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        return None
    # Bits left over in the last character must be zero: one token, one spelling.
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != text:
        return None
    return raw


def _json_object(raw: bytes) -> dict | None:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def signed_claims(token: object, keys: list[bytes]) -> dict | None:
    """The claims of a token of the right shape whose signature one key makes; None otherwise."""
    if not isinstance(token, str):
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header_text, claims_text, signature_text = parts
    header_raw, claims_raw, signature = (_segment(part) for part in parts)
    if header_raw is None or claims_raw is None or signature is None:
        return None
    header = _json_object(header_raw)
    if header is None or not isinstance(header.get("alg"), str) or header["alg"] != ALGORITHM:
        return None
    signing_input = f"{header_text}.{claims_text}".encode("ascii")
    # Every key is tried, whichever matches.
    matched = [hmac.compare_digest(hmac.new(key, signing_input, hashlib.sha256).digest(), signature) for key in keys]
    if not any(matched):
        return None
    return _json_object(claims_raw)
