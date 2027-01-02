"""The contact store (CHAT-TASK-235) against the migrated database.

DESIGN_CONTACT_FORM.md 7 and 12.8. Each test has one tenant's web chat channel
and shop, and writes through the store on a real Connection; what is in the
table is read back with the migration tests' own connection.
"""
import logging
import traceback
from dataclasses import dataclass
from datetime import datetime

import pytest
import sqlalchemy as sa

from app.integrations import contact_store, contacts
from app.tenancy import db, vault
from tests.test_business_systems_migration import integration_row
from tests.test_migrations import at_head, bot_row, insert, raw, tenant_row
from tests.test_tenancy_vault import NEW, OLD, keys
from tests.test_webchat_channel_migration import webchat_row

pytestmark = pytest.mark.integration

MOMENT = datetime(2026, 12, 31, 10, 0)
LATER = datetime(2026, 12, 31, 10, 4, 30, 250000)
SENT = datetime(2026, 12, 31, 10, 6)
INVOCATION_ID = "0a1b2c3d-0000-4000-8000-000000000001"
CONVERSATION_ID = "c0000000-0000-4000-8000-000000000001"
SUBJECT = "member-green-tree"
FIRST = contacts.Contact(
    name="陈小明",
    phone="+60123456789",
    email=None,
    address=contacts.Address(line1="12 Jalan Demo", line2="Taman Contoh", postcode="50450", city="Kuala Lumpur", state="MY-14"),
)
SECOND = contacts.Contact(name="Demo Tan", phone=None, email="tan@example.com", address=None)
# The columns of DESIGN_CONTACT_FORM.md 12.5, and nothing else.
COLUMNS = [
    "id", "tenant_id", "integration_id", "channel_id", "conversation_id", "subject", "capability",
    "invocation_id", "version", "ref", "contact_enc", "created_at", "sent_at",
]


@dataclass
class Shop:
    url: str
    engine: sa.Engine
    # The tenant, integration and channel a contact is kept under.
    where: dict


@pytest.fixture
def shop(mysql_url, monkeypatch):
    """The database at head with one tenant's web chat channel and shop; the engine, and where a contact is kept."""
    at_head(monkeypatch, mysql_url, "demo")
    conn = raw(mysql_url)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        bot = insert(conn, "bot", bot_row(tenant))
        channel = insert(conn, "channel", webchat_row(tenant, bot))
        integration = insert(conn, "integration", integration_row(tenant))
    finally:
        conn.close()
    engine = db.engine_from_url(mysql_url, feature="the contact store tests")
    try:
        yield Shop(mysql_url, engine, {"tenant_id": tenant, "integration_id": integration, "channel_id": channel})
    finally:
        engine.dispose()


def _write(connection, shop, contact=FIRST, now=MOMENT, invocation_id=INVOCATION_ID) -> str:
    return contact_store.write_contact(
        connection,
        **shop.where,
        conversation_id=CONVERSATION_ID,
        subject=SUBJECT,
        capability="service_report",
        invocation_id=invocation_id,
        contact=contact,
        now=now,
    )


def _rows(url) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM action_contact ORDER BY id")
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row)) for row in cursor.fetchall()]
    finally:
        conn.close()


def _read(shop, invocation_id=INVOCATION_ID) -> contact_store.Reading:
    with shop.engine.connect() as connection:
        return contact_store.read_contact(connection, invocation_id)


def _secrets(*kept: contacts.Contact) -> list[str]:
    found = [SUBJECT]
    for contact in kept:
        found += [value for value in (contact.name, contact.phone, contact.email) if value]
        if contact.address is not None:
            found += [contact.address.line1, contact.address.line2]
    return found


def test_what_is_written_reads_back_as_it_went_in_and_only_the_ciphertext_holds_it(shop):
    with keys(NEW), shop.engine.begin() as connection:
        version = _write(connection, shop)

    with keys(NEW):
        reading = _read(shop)
    assert reading.outcome == contact_store.FOUND
    assert (reading.contact, reading.version, reading.ref, reading.sent_at) == (FIRST, version, None, None)
    assert reading.created_at == MOMENT

    [row] = _rows(shop.url)
    assert list(row) == COLUMNS
    assert row["version"] == version and row["subject"] == SUBJECT
    # Not one field in plain text in any column but the ones it belongs in.
    stored = b" ".join(
        value if isinstance(value, bytes) else str(value).encode("utf-8")
        for name, value in row.items()
        if name != "subject"
    )
    for secret in _secrets(FIRST)[1:]:
        assert secret.encode("utf-8") not in stored
    with keys(NEW):
        assert vault.decrypt(row["contact_enc"], table="action_contact", column="contact_enc").plaintext == (
            contacts.dumps(FIRST)
        )


def test_written_again_before_it_is_sent_the_one_row_takes_everything_new(shop):
    with keys(NEW):
        with shop.engine.begin() as connection:
            first = _write(connection, shop)
        [before] = _rows(shop.url)
        with shop.engine.begin() as connection:
            second = _write(connection, shop, SECOND, LATER)
        reading = _read(shop)

    [after] = _rows(shop.url)
    assert after["id"] == before["id"]
    assert second != first and after["version"] == second
    assert after["created_at"] == LATER
    assert after["contact_enc"] != before["contact_enc"]
    assert (reading.contact, reading.version) == (SECOND, second)


def test_once_sent_it_is_not_written_again_and_is_left_as_it_was(shop):
    with keys(NEW):
        with shop.engine.begin() as connection:
            version = _write(connection, shop)
            assert contact_store.record_sent(connection, INVOCATION_ID, SENT) is True
        before = _rows(shop.url)
        with shop.engine.begin() as connection:
            with pytest.raises(ValueError, match="sent already"):
                _write(connection, shop, SECOND, LATER)
        reading = _read(shop)

    assert _rows(shop.url) == before
    assert (reading.contact, reading.version, reading.sent_at) == (FIRST, version, SENT)


def test_written_on_the_old_key_it_still_reads_after_the_key_changes(shop):
    with keys(OLD), shop.engine.begin() as connection:
        version = _write(connection, shop)

    with keys(NEW, OLD):
        reading = _read(shop)
    assert (reading.outcome, reading.contact, reading.version) == (contact_store.FOUND, FIRST, version)

    # And after rotation moves it, on the new key alone.
    with keys(NEW, OLD), shop.engine.begin() as connection:
        assert vault.reencrypt(connection)["action_contact.contact_enc"] == vault.Tally(reencrypted=1)
    with keys(NEW):
        assert _read(shop).contact == FIRST
    # The old key alone no longer opens it, and that is unreadable, not missing.
    with keys(OLD):
        assert _read(shop).outcome == contact_store.UNREADABLE


def test_unreadable_still_gives_what_is_not_encrypted(shop):
    with keys(OLD), shop.engine.begin() as connection:
        _write(connection, shop)
        contact_store.record_sent(connection, INVOCATION_ID, SENT)
        contact_store.record_ref(connection, INVOCATION_ID, "REF-1")

    with keys(NEW):
        reading = _read(shop)

    assert reading == contact_store.Reading(contact_store.UNREADABLE, ref="REF-1", created_at=MOMENT, sent_at=SENT)


def test_the_moment_sent_and_the_ref_are_kept_the_first_time_only(shop):
    with keys(NEW):
        with shop.engine.begin() as connection:
            _write(connection, shop)
            assert contact_store.record_sent(connection, INVOCATION_ID, SENT) is True
            assert contact_store.record_ref(connection, INVOCATION_ID, "REF-1") is True
        with shop.engine.begin() as connection:
            assert contact_store.record_sent(connection, INVOCATION_ID, LATER) is True
            assert contact_store.record_ref(connection, INVOCATION_ID, "REF-2") is True
        reading = _read(shop)

    assert (reading.sent_at, reading.ref) == (SENT, "REF-1")


def test_with_no_contact_recording_does_nothing_and_says_so(shop):
    with keys(NEW), shop.engine.begin() as connection:
        assert contact_store.record_sent(connection, INVOCATION_ID, SENT) is False
        assert contact_store.record_ref(connection, INVOCATION_ID, "REF-1") is False
        assert contact_store.delete_contact(connection, INVOCATION_ID) is False

    assert _rows(shop.url) == []
    with keys(NEW):
        assert _read(shop) == contact_store.Reading(contact_store.MISSING)


def test_deleting_leaves_it_missing(shop):
    with keys(NEW):
        with shop.engine.begin() as connection:
            _write(connection, shop)
            _write(connection, shop, invocation_id="0a1b2c3d-0000-4000-8000-000000000002")
        with shop.engine.begin() as connection:
            assert contact_store.delete_contact(connection, INVOCATION_ID) is True
        assert _read(shop).outcome == contact_store.MISSING

    assert [row["invocation_id"] for row in _rows(shop.url)] == ["0a1b2c3d-0000-4000-8000-000000000002"]


def test_an_unreadable_contact_is_deleted_all_the_same(shop):
    with keys(OLD), shop.engine.begin() as connection:
        _write(connection, shop)

    with keys(NEW), shop.engine.begin() as connection:
        assert contact_store.delete_contact(connection, INVOCATION_ID) is True

    assert _rows(shop.url) == []


def test_when_the_caller_rolls_back_nothing_is_left(shop):
    with keys(NEW):
        with shop.engine.connect() as connection:
            transaction = connection.begin()
            _write(connection, shop)
            contact_store.record_sent(connection, INVOCATION_ID, SENT)
            contact_store.record_ref(connection, INVOCATION_ID, "REF-1")
            transaction.rollback()

    assert _rows(shop.url) == []


def test_a_rewrite_rolled_back_leaves_the_one_before(shop):
    with keys(NEW):
        with shop.engine.begin() as connection:
            version = _write(connection, shop)
        before = _rows(shop.url)
        with shop.engine.connect() as connection:
            transaction = connection.begin()
            _write(connection, shop, SECOND, LATER)
            transaction.rollback()
        reading = _read(shop)

    assert _rows(shop.url) == before
    assert (reading.contact, reading.version) == (FIRST, version)


def test_of_two_transactions_writing_one_after_the_other_the_later_one_stays(shop):
    with keys(NEW):
        first = shop.engine.connect()
        second = shop.engine.connect()
        try:
            with first.begin():
                _write(first, shop)
            with second.begin():
                version = _write(second, shop, SECOND, LATER)
        finally:
            first.close()
            second.close()
        reading = _read(shop)

    assert len(_rows(shop.url)) == 1
    assert (reading.contact, reading.version, reading.created_at) == (SECOND, version, LATER)


def test_the_log_and_a_database_error_carry_no_details_version_or_subject(shop, caplog):
    caplog.set_level(logging.DEBUG, logger=contact_store.logger.name)
    with keys(NEW):
        with shop.engine.begin() as connection:
            versions = [_write(connection, shop), _write(connection, shop, SECOND, LATER)]
            contact_store.record_sent(connection, INVOCATION_ID, SENT)
            contact_store.record_ref(connection, INVOCATION_ID, "REF-1")
            reading = contact_store.read_contact(connection, INVOCATION_ID, lock=True)
            contact_store.delete_contact(connection, INVOCATION_ID)
        # A channel that is not there: the database refuses the row.
        with shop.engine.begin() as connection:
            with pytest.raises(sa.exc.IntegrityError) as refused:
                contact_store.write_contact(
                    connection,
                    **{**shop.where, "channel_id": shop.where["channel_id"] + 1000},
                    conversation_id=CONVERSATION_ID,
                    subject=SUBJECT,
                    capability="service_report",
                    invocation_id=INVOCATION_ID,
                    contact=FIRST,
                    now=MOMENT,
                )

    shown = caplog.text + "".join(traceback.format_exception(refused.value)) + repr(reading)
    for secret in _secrets(FIRST, SECOND) + versions:
        assert secret not in shown
    assert caplog.messages[0] == f"contact of the invocation {INVOCATION_ID}: written"
