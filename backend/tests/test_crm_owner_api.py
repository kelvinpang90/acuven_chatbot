"""The CRM's notice that a visitor's owner changed: `POST /internal/crm/owner` (CHAT-TASK-103).

DESIGN_CRM_LINK.md 0.3 section 6.1 point 2, section 7 and section 14's third
point the CRM made: the body is `type`, `visitor`, `owner_ref` and
`owner_set_at`; `type` is exactly `owner_changed`, so a body captured from
another route here is refused; the visitor is a number, a BSUID or both;
`owner_ref` must be there and may be null. The door is `test_internal_crm.py`'s
-- the same keys, 503 with none, 401 on a bad signature, 422 on a bad body --
and every signature is computed here, never by the module under test.

The write itself is conftest's stand-in for `conversation_store.set_crm_owner`;
`test_crm_owner_api_db.py` is the same route against a database. Numbers and
owners are plainly examples.
"""
import hashlib
import hmac
import json
import logging
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.routers import internal_crm

client = TestClient(app)

URL = "/internal/crm/owner"
SECRET = "test-send-secret"
OLD_SECRET = "test-send-secret-before-rotation"
NOW = 1_760_000_000
PHONE = "60123450103"
BSUID = "MY.7c1e0103"
OWNER = "crm-user-0103"
SET_AT = "2026-12-10T08:00:00.123Z"


@pytest.fixture(autouse=True)
def configured():
    with patch.object(settings, "crm_send_secret", SECRET), \
            patch.object(settings, "crm_send_secret_previous", OLD_SECRET), \
            patch.object(internal_crm, "_now", lambda: NOW):
        yield


def _notice(**overrides) -> dict:
    notice = {
        "type": "owner_changed",
        "visitor": {"phone": PHONE},
        "owner_ref": OWNER,
        "owner_set_at": SET_AT,
    }
    notice.update(overrides)
    return notice


def _without(key: str) -> dict:
    notice = _notice()
    del notice[key]
    return notice


def _post(notice: dict | None = None, *, secret: str = SECRET, body: bytes | None = None, headers=None):
    body = json.dumps(_notice() if notice is None else notice).encode() if body is None else body
    if headers is None:
        signature = "sha256=" + hmac.new(secret.encode(), f"{NOW}.".encode() + body, hashlib.sha256).hexdigest()
        headers = {"X-Acuven-Timestamp": str(NOW), "X-Acuven-Signature": signature}
    return client.post(URL, content=body, headers={"Content-Type": "application/json", **headers})


# --- written, or not --------------------------------------------------------------


def test_a_notice_that_writes_a_row_is_stored(conversations):
    conversations.owner_written = True

    response = _post()

    assert (response.status_code, response.json()) == (200, {"result": "stored"})
    ((identifiers, owner_ref, set_at),) = conversations.owners
    assert identifiers == [PHONE, None]
    assert owner_ref == OWNER
    assert set_at == datetime(2026, 12, 10, 8, 0, 0, 123000, timezone.utc)


def test_a_notice_that_writes_no_row_is_ignored(conversations):
    response = _post()

    assert (response.status_code, response.json()) == (200, {"result": "ignored"})
    assert len(conversations.owners) == 1


@pytest.mark.parametrize(
    "visitor, identifiers",
    [
        ({"phone": PHONE}, [PHONE, None]),
        ({"bsuid": BSUID}, [None, BSUID]),
        ({"phone": PHONE, "bsuid": BSUID}, [PHONE, BSUID]),
        ({"phone": None, "bsuid": BSUID}, [None, BSUID]),
    ],
    ids=["number alone", "bsuid alone", "both", "null number"],
)
def test_either_identifier_alone_or_both_is_taken(conversations, visitor, identifiers):
    assert _post(_notice(visitor=visitor)).status_code == 200
    assert conversations.owners[0][0] == identifiers


def test_no_owner_is_written_as_none(conversations):
    conversations.owner_written = True

    assert _post(_notice(owner_ref=None)).json() == {"result": "stored"}
    assert conversations.owners[0][1] is None


def test_the_previous_key_is_taken_too(conversations):
    assert _post(secret=OLD_SECRET).status_code == 200
    assert len(conversations.owners) == 1


def test_the_moment_is_the_crms_and_now_is_the_containers():
    seen = {}

    def write(identifiers, owner_ref, set_at, now):
        seen.update(set_at=set_at, now=now)
        return True

    with patch("app.conversations.store.set_crm_owner", write):
        _post(_notice(owner_set_at="2026-12-10T16:00:00.123+08:00"))

    assert seen["set_at"] == datetime(2026, 12, 10, 8, 0, 0, 123000, timezone.utc)
    assert seen["now"] == datetime.fromtimestamp(NOW)


def test_a_database_that_cannot_be_written_is_503_and_the_crm_retries(conversations, caplog):
    conversations.fail_writes = True

    response = _post(_notice(visitor={"phone": PHONE, "bsuid": BSUID}))

    assert (response.status_code, response.json()) == (503, {"result": "unavailable"})
    assert any(record.levelname == "ERROR" for record in caplog.records)


# --- turned away, and nothing written ----------------------------------------------


def test_without_a_secret_it_is_503_and_nothing_is_written(conversations):
    with patch.object(settings, "crm_send_secret", ""):
        response = _post(secret=OLD_SECRET)

    assert response.status_code == 503
    assert conversations.owners == []


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no headers"),
        pytest.param({"X-Acuven-Timestamp": str(NOW)}, id="no signature"),
        pytest.param({"X-Acuven-Timestamp": str(NOW), "X-Acuven-Signature": "sha256=" + "0" * 64}, id="wrong"),
        pytest.param(
            {"X-Acuven-Timestamp": str(NOW + 301),
             "X-Acuven-Signature": "sha256=" + hmac.new(
                 SECRET.encode(), f"{NOW + 301}.".encode() + json.dumps(_notice()).encode(), hashlib.sha256
             ).hexdigest()},
            id="too far off",
        ),
    ],
)
def test_a_bad_signature_is_401_and_nothing_is_written(conversations, headers):
    response = _post(headers=headers)

    assert response.status_code == 401
    assert conversations.owners == []


def test_a_signature_by_another_key_is_401_even_on_an_invalid_body(conversations):
    assert _post({"type": "nope"}, secret="some-other-secret").status_code == 401
    assert conversations.owners == []


@pytest.mark.parametrize(
    "notice",
    [
        pytest.param(_without("type"), id="no type"),
        pytest.param(_notice(type="handover_changed"), id="another type"),
        pytest.param(_notice(type="Owner_Changed"), id="type in another case"),
        pytest.param(_notice(type=None), id="null type"),
        pytest.param(_without("visitor"), id="no visitor"),
        pytest.param(_notice(visitor={}), id="visitor with neither"),
        pytest.param(_notice(visitor={"phone": None, "bsuid": None}), id="visitor both null"),
        pytest.param(_notice(visitor={"phone": "+60123450103"}), id="number not normalised"),
        pytest.param(_notice(visitor={"bsuid": "not a bsuid"}), id="not a bsuid"),
        pytest.param(_notice(visitor=PHONE), id="visitor not an object"),
        pytest.param(_without("owner_ref"), id="no owner_ref"),
        pytest.param(_notice(owner_ref=""), id="blank owner"),
        pytest.param(_notice(owner_ref="crm user"), id="owner with a space"),
        pytest.param(_notice(owner_ref="x" * 65), id="owner too long"),
        pytest.param(_notice(owner_ref=42), id="owner a number"),
        pytest.param(_without("owner_set_at"), id="no owner_set_at"),
        pytest.param(_notice(owner_set_at=None), id="null moment"),
        pytest.param(_notice(owner_set_at="2026-12-10T08:00:00.123"), id="moment without timezone"),
        pytest.param(_notice(owner_set_at="yesterday"), id="moment not iso"),
        pytest.param(_notice(owner_set_at=1765353600), id="moment a number"),
        pytest.param(
            {"request_id": "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d", "visitor": {"phone": PHONE, "bsuid": None},
             "agent": {"id": "user-9", "name": "Manager Lim"}},
            id="a hand-back's body",
        ),
        pytest.param(
            {"type": "customer_message", "occurred_at": SET_AT, "visitor": {"phone": PHONE}, "owner_ref": OWNER,
             "owner_set_at": SET_AT},
            id="an event's body",
        ),
    ],
)
def test_a_malformed_notice_is_422_and_nothing_is_written(conversations, notice):
    response = _post(notice)

    assert response.status_code == 422
    assert conversations.owners == []


def test_a_body_that_is_not_json_is_422(conversations):
    assert _post(body=b"not json at all").status_code == 422
    assert conversations.owners == []


# --- what the logs and the answers may say -------------------------------------------


@pytest.mark.parametrize(
    "notice",
    [
        pytest.param(_notice(visitor={"phone": PHONE, "bsuid": BSUID}), id="written"),
        pytest.param(_notice(visitor={"phone": PHONE, "bsuid": BSUID}, owner_set_at="yesterday"), id="malformed"),
        pytest.param(_notice(visitor={"phone": PHONE, "bsuid": BSUID}, owner_ref=OWNER + " x"), id="bad owner"),
    ],
)
@pytest.mark.parametrize("fail", [False, True], ids=["database up", "database down"])
def test_neither_the_logs_nor_the_answer_name_the_visitor_or_the_owner(conversations, caplog, notice, fail):
    caplog.set_level(logging.DEBUG)
    conversations.fail_writes = fail

    response = _post(notice)

    logged = "\n".join(record.getMessage() for record in caplog.records)
    for said in (PHONE, BSUID, OWNER):
        assert said not in logged
        assert said not in response.text
