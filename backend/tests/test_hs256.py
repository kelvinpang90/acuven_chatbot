"""Checking an HS256 JWT's shape and signature (CHAT-TASK-192), without a database.

DESIGN_INTEGRATION.md 15.12. The CRM login token's own cases stay in
test_workbench_crm_login.py, which checks this module through
app.workbench.crm_login; these are the shared module's on its own. The keys
are plainly fake.
"""
import ast
import base64
import hashlib
import hmac
import json
from pathlib import Path

import pytest

from app.services import hs256

KEY = "fake-hs256-key-current"
OTHER_KEY = "fake-hs256-key-other"
CLAIMS = {"iss": "someone", "sub": "a-subject", "n": 1}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def sign(claims=None, *, key=KEY, header=None, raw_claims: bytes | None = None) -> str:
    header = {"alg": "HS256", "typ": "JWT"} if header is None else header
    head = b64(json.dumps(header).encode())
    payload = b64(raw_claims if raw_claims is not None else json.dumps(CLAIMS if claims is None else claims).encode())
    signature = b64(hmac.new(key.encode("utf-8"), f"{head}.{payload}".encode(), hashlib.sha256).digest())
    return f"{head}.{payload}.{signature}"


def _claims(token, keys=(KEY,)):
    return hs256.signed_claims(token, hs256.usable_keys(keys))


def test_a_right_token_gives_its_claims_whatever_they_say():
    assert _claims(sign()) == CLAIMS
    assert _claims(sign({})) == {}


@pytest.mark.parametrize("keys", [[KEY], [OTHER_KEY, KEY], [KEY, OTHER_KEY], ["", None, KEY]])
def test_every_key_is_tried(keys):
    assert _claims(sign(), keys) == CLAIMS


@pytest.mark.parametrize("keys", [[], [""], [OTHER_KEY], ["\ud800"], [None]])
def test_with_no_key_that_signed_it_there_are_no_claims(keys):
    assert _claims(sign(), keys) is None


GOOD = sign()
HEAD, PAYLOAD, SIGNATURE = GOOD.split(".")


@pytest.mark.parametrize(
    "token",
    [
        pytest.param(sign(header={"alg": "none"}), id="alg-none"),
        pytest.param(sign(header={"alg": "HS512"}), id="alg-hs512"),
        pytest.param(sign(header={"alg": "hs256"}), id="alg-lowercase"),
        pytest.param(sign(header={"alg": ["HS256"]}), id="alg-not-a-string"),
        pytest.param(sign(header={"typ": "JWT"}), id="alg-missing"),
        pytest.param(sign(header=["HS256"]), id="header-not-an-object"),
        pytest.param(sign(key=OTHER_KEY), id="wrong-key"),
        pytest.param(f"{HEAD}.{PAYLOAD}.", id="empty-signature"),
        pytest.param(f"{HEAD}.{PAYLOAD}", id="two-segments"),
        pytest.param(f"{GOOD}.", id="four-segments"),
        pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE}=", id="padded"),
        pytest.param(f"{HEAD}.{PAYLOAD}.{SIGNATURE} ", id="trailing-space"),
        pytest.param(sign(raw_claims=b"[1]"), id="claims-not-an-object"),
        pytest.param(sign(raw_claims=b"not json"), id="claims-not-json"),
        pytest.param("", id="empty"),
        pytest.param(None, id="not-text"),
        pytest.param(b"a.b.c", id="bytes"),
    ],
)
def test_a_token_of_the_wrong_shape_or_signature_has_no_claims(token):
    assert _claims(token) is None


@pytest.mark.parametrize(
    "segment, raw",
    [("", b""), ("AA", b"\x00"), ("AAAA", b"\x00\x00\x00"), ("_-8", b"\xff\xef"),
     ("AB", None), ("A", None), ("AA==", None), ("A+", None), ("A/", None), ("ÀA", None)],
)
def test_a_segment_is_unpadded_base64url_in_its_one_spelling(segment, raw):
    assert hs256._segment(segment) == raw


def test_the_claims_are_not_read_before_the_signature(monkeypatch):
    looked = []
    real = hs256._json_object
    monkeypatch.setattr(hs256, "_json_object", lambda raw: looked.append(raw) or real(raw))

    assert _claims(sign(key=OTHER_KEY)) is None
    # The header only.
    assert len(looked) == 1


@pytest.mark.parametrize("keys", [KEY, KEY.encode(), 7, None])
def test_keys_not_a_sequence_of_strings_are_refused_without_quoting_them(keys):
    with pytest.raises(TypeError) as raised:
        hs256.usable_keys(keys)
    assert KEY not in str(raised.value)


def test_the_module_reads_no_clock_logs_nothing_and_imports_no_jwt_library():
    tree = ast.parse(Path(hs256.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}

    assert not called & {"now", "utcnow", "today", "time", "monotonic"}
    assert "logging" not in imported
    assert not any(name and ("jwt" in name.lower() or "jose" in name.lower()) for name in imported)
