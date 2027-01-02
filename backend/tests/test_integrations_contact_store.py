"""The contact store (CHAT-TASK-235) without a database: what is unreadable, what cannot be sealed, what is shown.

DESIGN_CONTACT_FORM.md 7 and 12.8. The Connection is a stand-in that answers
the one row asked for; the database's own behaviour is in
test_integrations_contact_store_db.py.
"""
import logging
import re
import traceback
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa

from app.integrations import contact_store, contacts
from app.tenancy import vault
from tests.test_tenancy_vault import MALFORMED, NEW, OLD, OTHER, keys

MOMENT = datetime(2026, 12, 31, 10, 0)
INVOCATION_ID = "0a1b2c3d-0000-4000-8000-000000000001"
SUBJECT = "member-green-tree"
VERSION = "5f" * 16
CONTACT = contacts.Contact(
    name="陈小明",
    phone="+60123456789",
    email="ming@example.com",
    address=contacts.Address(line1="12 Jalan Demo", line2=None, postcode="50450", city="Kuala Lumpur", state="MY-14"),
)
WHERE = {"table": "action_contact", "column": "contact_enc"}
SECRETS = [CONTACT.name, CONTACT.phone, CONTACT.email, CONTACT.address.line1, VERSION, SUBJECT]


def _sealed(text: str, key: str = NEW) -> bytes:
    with keys(key):
        return vault.encrypt(text, **WHERE)


def _connection(row=None) -> MagicMock:
    connection = MagicMock()
    connection.execute.return_value.first.return_value = row
    return connection


def _row(sealed: bytes, **overrides) -> SimpleNamespace:
    values = {"id": 1, "contact_enc": sealed, "version": VERSION, "ref": "REF-1", "created_at": MOMENT, "sent_at": None}
    return SimpleNamespace(**{**values, **overrides})


def _write(connection, contact=CONTACT):
    return contact_store.write_contact(
        connection,
        tenant_id=1,
        integration_id=2,
        channel_id=3,
        conversation_id="c0000000-0000-4000-8000-000000000001",
        subject=SUBJECT,
        capability="service_report",
        invocation_id=INVOCATION_ID,
        contact=contact,
        now=MOMENT,
    )


def _shown(error: BaseException) -> str:
    return "".join(traceback.format_exception(error))


def _assert_hides(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


# --- reading


def test_a_row_the_keys_open_is_found():
    sealed = _sealed(contacts.dumps(CONTACT))

    with keys(NEW):
        reading = contact_store.read_contact(_connection(_row(sealed)), INVOCATION_ID)

    assert reading.outcome == contact_store.FOUND and reading.found
    assert (reading.contact, reading.version, reading.ref) == (CONTACT, VERSION, "REF-1")


def test_a_row_on_the_previous_key_is_found():
    sealed = _sealed(contacts.dumps(CONTACT), OLD)

    with keys(NEW, OLD):
        reading = contact_store.read_contact(_connection(_row(sealed)), INVOCATION_ID)

    assert reading.found and reading.contact == CONTACT


def test_no_row_is_missing_not_unreadable():
    with keys(NEW):
        reading = contact_store.read_contact(_connection(None), INVOCATION_ID)

    assert reading == contact_store.Reading(contact_store.MISSING)
    assert not reading.found


def _unreadable() -> dict[str, tuple[bytes, str, str]]:
    """Each way of not reading: the stored bytes, the current key and the previous one configured."""
    sealed = _sealed(contacts.dumps(CONTACT))
    tampered = bytearray(sealed)
    tampered[20] ^= 1
    cases = {
        "altered ciphertext": (bytes(tampered), NEW, ""),
        "another key": (sealed, OTHER, ""),
        "the key changed, the old one not kept": (_sealed(contacts.dumps(CONTACT), OLD), NEW, ""),
        "no key set": (sealed, "", ""),
        "not JSON": (_sealed("not json"), NEW, ""),
        "not the shape written": (_sealed('{"name":"x"}'), NEW, ""),
        "neither phone nor email": (
            _sealed('{"name":"x","phone":null,"email":null,"address":null}'), NEW, "",
        ),
    }
    for n, value in enumerate(MALFORMED):
        cases[f"a malformed key {n}"] = (sealed, value, "")
        cases[f"a malformed previous key {n}"] = (sealed, NEW, value)
    return cases


@pytest.mark.parametrize("case", list(_unreadable()))
def test_every_way_of_not_opening_it_is_unreadable(case, caplog):
    caplog.set_level(logging.DEBUG, logger=contact_store.logger.name)
    sealed, current, previous = _unreadable()[case]
    sent = datetime(2026, 12, 31, 10, 5)

    with keys(current, previous):
        reading = contact_store.read_contact(_connection(_row(sealed, sent_at=sent)), INVOCATION_ID)

    assert reading.outcome == contact_store.UNREADABLE and not reading.found
    assert (reading.contact, reading.version) == (None, None)
    # What is not encrypted is given all the same.
    assert (reading.ref, reading.created_at, reading.sent_at) == ("REF-1", MOMENT, sent)
    assert caplog.messages == [f"contact of the invocation {INVOCATION_ID}: unreadable"]


# --- writing


def test_without_a_key_writing_raises_its_own_error_and_writes_nothing():
    connection = _connection(None)

    with keys(""):
        with pytest.raises(contact_store.CannotSeal) as refused:
            _write(connection)

    assert not isinstance(refused.value, vault.VaultError)
    assert refused.value.__cause__ is None and refused.value.__suppress_context__
    assert INVOCATION_ID in str(refused.value)
    _assert_hides(_shown(refused.value))
    # Only the look for the row: nothing inserted.
    assert connection.execute.call_count == 1


@pytest.mark.parametrize("key", MALFORMED)
def test_a_malformed_key_cannot_seal(key):
    with keys(key):
        with pytest.raises(contact_store.CannotSeal):
            _write(_connection(None))


def test_details_the_vault_refuses_cannot_seal():
    # A lone surrogate, which no checked contact has, is refused by the vault.
    spoilt = contacts.Contact(name="Demo" + chr(0xD800), phone=CONTACT.phone, email=None, address=None)

    with keys(NEW):
        with pytest.raises(contact_store.CannotSeal) as refused:
            _write(_connection(None), spoilt)

    assert "Demo" not in _shown(refused.value)


def test_a_sent_contact_is_not_written_again():
    connection = _connection(_row(b"sealed", sent_at=MOMENT))

    with keys(NEW):
        with pytest.raises(ValueError, match="sent already") as refused:
            _write(connection)

    _assert_hides(_shown(refused.value))
    assert connection.execute.call_count == 1


def test_the_version_is_new_each_time_and_32_lowercase_hexadecimal_digits():
    with keys(NEW):
        versions = {_write(_connection(None)) for _ in range(3)}

    assert len(versions) == 3
    assert all(re.fullmatch("[0-9a-f]{32}", version) for version in versions)


def test_only_a_contact_is_written():
    with keys(NEW):
        with pytest.raises(TypeError):
            _write(_connection(None), contacts.dumps(CONTACT))


def test_an_error_from_the_database_hides_its_parameters():
    connection = _connection(None)
    found = connection.execute.return_value
    failed = sa.exc.IntegrityError("INSERT INTO action_contact", {"subject": SUBJECT, "version": VERSION}, Exception("no"))
    connection.execute.side_effect = [found, failed]

    with keys(NEW):
        with pytest.raises(sa.exc.IntegrityError) as refused:
            _write(connection)

    assert refused.value.hide_parameters
    _assert_hides(str(refused.value))


def test_a_ref_not_written_as_the_contract_says_is_refused():
    for ref in ("", "a b", "x" * 101, None, 7):
        with pytest.raises(ValueError):
            contact_store.record_ref(_connection(_row(b"sealed")), INVOCATION_ID, ref)


# --- what is shown


def test_a_reading_shows_neither_the_details_nor_the_version_nor_the_ref():
    sealed = _sealed(contacts.dumps(CONTACT))
    with keys(NEW):
        reading = contact_store.read_contact(_connection(_row(sealed, ref="REF-SECRET")), INVOCATION_ID)

    shown = repr(reading) + str(reading)
    _assert_hides(shown)
    assert "REF-SECRET" not in shown
    assert "found" in shown


def test_the_log_says_the_invocation_and_the_outcome_only(caplog):
    caplog.set_level(logging.DEBUG, logger=contact_store.logger.name)
    sealed = _sealed(contacts.dumps(CONTACT))

    with keys(NEW):
        _write(_connection(None))
        _write(_connection(_row(sealed)))
        contact_store.read_contact(_connection(_row(sealed)), INVOCATION_ID)
        contact_store.read_contact(_connection(None), INVOCATION_ID)

    assert caplog.messages == [
        f"contact of the invocation {INVOCATION_ID}: written",
        f"contact of the invocation {INVOCATION_ID}: replaced",
        f"contact of the invocation {INVOCATION_ID}: found",
        f"contact of the invocation {INVOCATION_ID}: missing",
    ]
    _assert_hides(caplog.text)
