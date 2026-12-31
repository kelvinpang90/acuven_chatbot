"""A web chat channel's identity token keys against the migrated database (CHAT-TASK-188).

DESIGN_INTEGRATION.md 15.9: each case of generating and revoking, the key
moved between the two columns and opened again, only web chat channels, the
reading, the listing, the record, and the vault's rotation and check taking
both columns. Every test here writes, so all are marked integration. The
vault's keys are made from one repeated byte, so no file carries anything
that looks like a real one.
"""
import base64
import json
import logging
import re
from contextlib import contextmanager
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.integrations import channel_identity
from app.tenancy import db, service, vault
from tests.test_migrations import at_head, bot_row, channel_row, insert, meta_app_row, raw, tenant_row
from tests.test_tenancy_web_channels import SITE_KEY, web_row

pytestmark = pytest.mark.integration

KEY = base64.b64encode(bytes([7]) * 32).decode()
NEW_KEY = base64.b64encode(bytes([8]) * 32).decode()
ACTOR = "kelvin"
PNID = "3000000001"
MISSING = "ws_" + "f" * 24
CURRENT_COLUMN = "identity_key_enc"
PREVIOUS_COLUMN = "identity_key_previous_enc"


@contextmanager
def keys(current: str = KEY, previous: str = ""):
    with patch.multiple(settings, chatbot_secrets_key=current, chatbot_secrets_key_previous=previous):
        yield


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    with keys():
        yield mysql_url


@pytest.fixture
def engine(migrated):
    engine = db.engine_from_url(migrated, feature="the channel identity tests")
    yield engine
    engine.dispose()


def _run(engine, operation, **arguments):
    """One operation in a transaction of its own, committed."""
    with engine.begin() as connection:
        return operation(connection, **arguments)


def _generate(engine):
    return _run(engine, channel_identity.generate_identity_key, actor=ACTOR, site_key=SITE_KEY)


def _revoke(engine, which):
    return _run(engine, channel_identity.revoke_identity_key, actor=ACTOR, site_key=SITE_KEY, which=which)


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _execute(url, sql, params=()):
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _seed(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _world(url, whatsapp=True) -> dict:
    """A tenant, its bot, a web chat channel and, with `whatsapp`, a WhatsApp channel, written directly."""
    ids = {"tenant": _seed(url, "tenant", tenant_row("acuven"))}
    ids["bot"] = _seed(url, "bot", bot_row(ids["tenant"]))
    ids["web"] = _seed(url, "channel", web_row(ids["tenant"], ids["bot"]))
    if whatsapp:
        app = _seed(url, "meta_app", meta_app_row())
        ids["whatsapp"] = _seed(url, "channel", channel_row(ids["tenant"], app, PNID, bot_id=ids["bot"]))
    return ids


def _web(url) -> dict:
    [row] = _rows(url, "SELECT * FROM channel WHERE site_key = %s", (SITE_KEY,))
    return row


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _everything(url) -> dict:
    return {
        "tenant": _rows(url, "SELECT * FROM tenant ORDER BY id"),
        "bot": _rows(url, "SELECT * FROM bot ORDER BY id"),
        "channel": _rows(url, "SELECT * FROM channel ORDER BY id"),
        "config_change": _rows(url, "SELECT * FROM config_change ORDER BY id"),
    }


def _opened(data, column) -> str:
    return vault.decrypt(bytes(data), table="channel", column=column).plaintext


def _what(record):
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


def _shows(text: str, *values: bytes | str) -> bool:
    """Whether `text` carries any of `values`: a plaintext, or a ciphertext in any spelling a log or record might use."""
    for value in values:
        if isinstance(value, str):
            if value in text:
                return True
            continue
        data = bytes(value)
        if any(spelled in text for spelled in (data.hex(), base64.b64encode(data).decode(), repr(data)[2:-1])):
            return True
    return False


def _keys(engine, channel_id, lock=False):
    with engine.begin() as connection:
        return channel_identity.identity_keys(connection, channel_id, lock=lock)


# --- generating


def test_the_first_key_is_current_recorded_as_changed_and_shown_only_in_the_result(engine, migrated, caplog):
    caplog.set_level(logging.DEBUG)
    ids = _world(migrated)

    made = _generate(engine)

    row = _web(migrated)
    assert made == channel_identity.GeneratedIdentityKey(ids["web"], SITE_KEY, False, made.secret)
    assert len(made.secret) >= 43
    assert _opened(row[CURRENT_COLUMN], CURRENT_COLUMN) == made.secret
    assert row[PREVIOUS_COLUMN] is None
    [record] = _records(migrated)
    assert _what(record) == {
        "tenant_id": ids["tenant"],
        "actor": ACTOR,
        "action": "channel.generate_identity_key",
        "target_type": "channel",
        "target_id": ids["web"],
        "changes": {CURRENT_COLUMN: "changed"},
    }
    assert record["created_at"] == row["updated_at"]
    for text in (repr(made), str(record), caplog.text):
        assert not _shows(text, made.secret, row[CURRENT_COLUMN])
    assert SITE_KEY in caplog.text


def test_a_second_key_is_current_and_the_first_previous_sealed_again_for_its_column(engine, migrated, caplog):
    caplog.set_level(logging.DEBUG)
    ids = _world(migrated)
    first = _generate(engine)
    sealed_first = _web(migrated)[CURRENT_COLUMN]

    second = _generate(engine)

    row = _web(migrated)
    assert second == channel_identity.GeneratedIdentityKey(ids["web"], SITE_KEY, True, second.secret)
    assert second.secret != first.secret
    assert _opened(row[CURRENT_COLUMN], CURRENT_COLUMN) == second.secret
    assert _opened(row[PREVIOUS_COLUMN], PREVIOUS_COLUMN) == first.secret
    # Not moved as it was: a ciphertext is bound to its column.
    assert bytes(row[PREVIOUS_COLUMN]) != bytes(sealed_first)
    with pytest.raises(vault.CannotDecrypt):
        vault.decrypt(bytes(row[PREVIOUS_COLUMN]), table="channel", column=CURRENT_COLUMN)
    record = _records(migrated)[-1]
    assert (record["action"], record["changes"]) == (
        "channel.generate_identity_key", {CURRENT_COLUMN: "changed", PREVIOUS_COLUMN: "changed"}
    )
    for text in (repr(second), str(_records(migrated)), caplog.text):
        assert not _shows(text, first.secret, second.secret, row[CURRENT_COLUMN], row[PREVIOUS_COLUMN], sealed_first)
    with engine.begin() as connection:
        assert channel_identity.identity_keys(connection, ids["web"]).keys == (second.secret, first.secret)


def test_a_third_key_is_refused_while_there_is_a_previous_one_and_nothing_is_written(engine, migrated):
    _world(migrated)
    _generate(engine)
    _generate(engine)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match=f"{SITE_KEY}.*previous identity key still"):
        _generate(engine)

    assert _everything(migrated) == before


# --- revoking


def test_the_previous_key_is_revoked_any_time_and_the_current_one_kept(engine, migrated):
    ids = _world(migrated)
    _generate(engine)
    second = _generate(engine)
    current = _web(migrated)[CURRENT_COLUMN]

    assert _revoke(engine, "previous") == service.Outcome(ids["web"], True)

    row = _web(migrated)
    assert (bytes(row[CURRENT_COLUMN]), row[PREVIOUS_COLUMN]) == (bytes(current), None)
    record = _records(migrated)[-1]
    assert (record["action"], record["changes"]) == ("channel.revoke_identity_key", {PREVIOUS_COLUMN: "changed"})
    assert _keys(engine, ids["web"]).keys == (second.secret,)
    # A third key can be generated again.
    assert _generate(engine).previous


def test_revoking_the_current_key_makes_the_previous_one_current_again(engine, migrated):
    ids = _world(migrated)
    first = _generate(engine)
    _generate(engine)

    assert _revoke(engine, "current").changed

    row = _web(migrated)
    assert _opened(row[CURRENT_COLUMN], CURRENT_COLUMN) == first.secret
    assert row[PREVIOUS_COLUMN] is None
    record = _records(migrated)[-1]
    assert (record["action"], record["changes"]) == (
        "channel.revoke_identity_key", {CURRENT_COLUMN: "changed", PREVIOUS_COLUMN: "changed"}
    )
    assert not _shows(str(record), first.secret, row[CURRENT_COLUMN])
    assert _keys(engine, ids["web"]).keys == (first.secret,)


def test_revoking_the_only_key_leaves_the_channel_knowing_no_members(engine, migrated):
    ids = _world(migrated)
    _generate(engine)

    assert _revoke(engine, "current").changed

    row = _web(migrated)
    assert (row[CURRENT_COLUMN], row[PREVIOUS_COLUMN]) == (None, None)
    assert _records(migrated)[-1]["changes"] == {CURRENT_COLUMN: "changed"}
    found = _keys(engine, ids["web"])
    assert found == channel_identity.IdentityKeys(ids["web"], ())
    assert not found.knows_members


def test_both_revoked_in_turn_leave_no_key_either(engine, migrated):
    ids = _world(migrated)
    _generate(engine)
    _generate(engine)

    _revoke(engine, "current")
    _revoke(engine, "current")

    assert not _keys(engine, ids["web"]).knows_members


@pytest.mark.parametrize(
    ("generated", "which", "says"),
    [
        (0, "current", "no identity key to revoke"),
        (0, "previous", "no previous identity key"),
        (1, "previous", "no previous identity key"),
    ],
)
def test_a_key_that_is_not_there_is_refused_and_nothing_is_written(engine, migrated, generated, which, says):
    _world(migrated)
    for _ in range(generated):
        _generate(engine)
    before = _everything(migrated)

    with pytest.raises(service.Refused, match=says) as refused:
        _revoke(engine, which)

    assert not isinstance(refused.value, service.NotFound)
    assert _everything(migrated) == before


# --- web chat channels only


@pytest.mark.parametrize(
    "operation",
    [
        lambda engine: _run(engine, channel_identity.generate_identity_key, actor=ACTOR, site_key=MISSING),
        lambda engine: _run(engine, channel_identity.revoke_identity_key, actor=ACTOR, site_key=MISSING,
                            which="current"),
    ],
    ids=["generate", "revoke"],
)
def test_a_channel_with_no_such_site_key_is_not_found(engine, migrated, operation):
    _world(migrated)
    before = _everything(migrated)

    with pytest.raises(service.NotFound, match=MISSING):
        operation(engine)

    assert _everything(migrated) == before


def test_a_whatsapp_channel_has_no_identity_keys_to_read(engine, migrated):
    ids = _world(migrated)

    with pytest.raises(service.NotFound, match=f"no web chat channel has the id {ids['whatsapp']}"):
        _keys(engine, ids["whatsapp"])
    with pytest.raises(service.NotFound):
        _keys(engine, ids["web"] + 1000)


def test_another_web_channel_and_the_whatsapp_channel_are_left_alone(engine, migrated):
    ids = _world(migrated)
    other_key = "ws_" + "a" * 24
    other = _seed(migrated, "channel", web_row(ids["tenant"], ids["bot"], site_key=other_key))
    before = _rows(migrated, "SELECT * FROM channel WHERE id <> %s ORDER BY id", (ids["web"],))

    _generate(engine)
    _generate(engine)

    assert _rows(migrated, "SELECT * FROM channel WHERE id <> %s ORDER BY id", (ids["web"],)) == before
    assert not _keys(engine, other).knows_members


# --- reading and listing


def test_the_keys_are_read_now_the_current_first_and_under_shared_locks_when_asked(engine, migrated):
    ids = _world(migrated)
    first = _generate(engine)
    second = _generate(engine)
    sent = []
    sa.event.listen(engine, "before_cursor_execute", lambda conn, cursor, statement, *rest: sent.append(statement))

    found = _keys(engine, ids["web"], lock=True)

    assert found.keys == (second.secret, first.secret)
    assert not _shows(repr(found), first.secret, second.secret)
    locked = [statement for statement in sent if statement.rstrip().upper().endswith(("FOR SHARE", "LOCK IN SHARE MODE"))]
    assert [re.search(r"\bFROM\s+`?(\w+)", statement).group(1) for statement in locked] == ["tenant", "channel"]
    sent.clear()
    assert _keys(engine, ids["web"]).keys == (second.secret, first.secret)
    assert not any(statement.rstrip().upper().endswith(("FOR SHARE", "FOR UPDATE")) for statement in sent)


def _has(engine, channel_id) -> bool:
    with engine.connect() as connection:
        return channel_identity.has_identity_key(connection, channel_id)


def test_whether_a_key_is_stored_is_read_without_opening_one(engine, migrated):
    """15.15 and 15.18: only whether one is there; a key the vault cannot open is one all the same."""
    ids = _world(migrated)
    assert _has(engine, ids["web"]) is False

    _generate(engine)
    _generate(engine)
    with patch.object(vault, "decrypt", side_effect=AssertionError("opened")):
        assert _has(engine, ids["web"]) is True
    _revoke(engine, "current")
    assert _has(engine, ids["web"]) is True
    _revoke(engine, "current")
    assert _has(engine, ids["web"]) is False

    _execute(migrated, f"UPDATE channel SET {CURRENT_COLUMN} = %s WHERE id = %s", (b"\x01" + b"\x00" * 40, ids["web"]))
    assert _has(engine, ids["web"]) is True


def test_whether_a_key_is_stored_is_not_found_for_any_other_channel(engine, migrated):
    ids = _world(migrated)

    with pytest.raises(service.NotFound, match=f"no web chat channel has the id {ids['whatsapp']}"):
        _has(engine, ids["whatsapp"])
    with pytest.raises(service.NotFound):
        _has(engine, ids["web"] + 1000)


def test_a_key_the_vault_cannot_open_is_refused_as_unreadable_and_nothing_is_written(engine, migrated):
    ids = _world(migrated)
    _execute(migrated, f"UPDATE channel SET {CURRENT_COLUMN} = %s WHERE id = %s", (b"\x01" + b"\x00" * 40, ids["web"]))
    before = _everything(migrated)

    with pytest.raises(channel_identity.KeyUnreadable, match=f"current identity key of .*{SITE_KEY}"):
        _keys(engine, ids["web"])
    with pytest.raises(channel_identity.KeyUnreadable):
        _generate(engine)

    assert _everything(migrated) == before


def test_the_channel_list_says_whether_each_knows_members_and_shows_no_key(engine, migrated):
    ids = _world(migrated)

    with engine.connect() as connection:
        assert [(view.id, view.knows_members) for view in service.list_channels(connection, "acuven")] == [
            (ids["web"], False), (ids["whatsapp"], False)
        ]
    first = _generate(engine)
    second = _generate(engine)
    row = _web(migrated)

    with engine.connect() as connection:
        listed = service.list_channels(connection, "acuven")
    assert [(view.id, view.knows_members) for view in listed] == [(ids["web"], True), (ids["whatsapp"], False)]
    assert not _shows(repr(listed), first.secret, second.secret, row[CURRENT_COLUMN], row[PREVIOUS_COLUMN])

    _revoke(engine, "current")
    _revoke(engine, "current")
    with engine.connect() as connection:
        assert not service.list_channels(connection, "acuven")[0].knows_members


# --- the vault's own key


def test_rotating_the_vaults_key_and_checking_the_credentials_take_both_columns(engine, migrated):
    ids = _world(migrated, whatsapp=False)
    first = _generate(engine)
    second = _generate(engine)

    with keys(NEW_KEY, KEY):
        with engine.connect() as connection:
            counted = service.check_credentials(connection)
        assert (counted[f"channel.{CURRENT_COLUMN}"], counted[f"channel.{PREVIOUS_COLUMN}"]) == (
            service.KeyCount(previous=1), service.KeyCount(previous=1)
        )
        moved = _run(engine, service.reencrypt_credentials, actor=ACTOR)
        assert moved.changed
        assert (moved.columns[f"channel.{CURRENT_COLUMN}"], moved.columns[f"channel.{PREVIOUS_COLUMN}"]) == (
            vault.Tally(reencrypted=1), vault.Tally(reencrypted=1)
        )
        record = _records(migrated)[-1]
        assert record["changes"] == {f"channel.{CURRENT_COLUMN}": "changed", f"channel.{PREVIOUS_COLUMN}": "changed"}
        assert not _shows(str(record), first.secret, second.secret)

    # Only the new key now: both open, each from its own column.
    with keys(NEW_KEY):
        assert _keys(engine, ids["web"]).keys == (second.secret, first.secret)
        with engine.connect() as connection:
            counted = service.check_credentials(connection)
        assert counted[f"channel.{CURRENT_COLUMN}"] == service.KeyCount(current=1)
        assert counted[f"channel.{PREVIOUS_COLUMN}"] == service.KeyCount(current=1)


def test_a_previous_key_moved_back_is_sealed_with_the_vaults_current_key(engine, migrated):
    ids = _world(migrated, whatsapp=False)
    first = _generate(engine)
    _generate(engine)

    with keys(NEW_KEY, KEY):
        _revoke(engine, "current")

    with keys(NEW_KEY):
        assert _keys(engine, ids["web"]).keys == (first.secret,)


# --- the caller's transaction and the locks


@pytest.mark.parametrize("ending", ["commit", "rollback"])
def test_the_change_and_its_record_are_the_callers_to_commit(engine, migrated, ending):
    _world(migrated)
    before = _everything(migrated)

    with engine.connect() as connection:
        channel_identity.generate_identity_key(connection, actor=ACTOR, site_key=SITE_KEY)
        channel_identity.generate_identity_key(connection, actor=ACTOR, site_key=SITE_KEY)
        channel_identity.revoke_identity_key(connection, actor=ACTOR, site_key=SITE_KEY, which="previous")
        assert _everything(migrated) == before
        getattr(connection, ending)()

    after = _everything(migrated)
    if ending == "rollback":
        assert after == before
    else:
        assert len(after["config_change"]) == 3
        assert _web(migrated)[CURRENT_COLUMN] is not None


TABLE_READ = re.compile(r"^\s*SELECT\b.*\bFROM\s+`?(tenant|bot|channel)\b", re.IGNORECASE | re.DOTALL)


@pytest.mark.parametrize("which", ["generate", "revoke_current", "revoke_previous"])
def test_the_tenant_is_locked_first_and_every_later_read_is_a_locking_one(engine, migrated, which):
    _world(migrated)
    _generate(engine)
    _generate(engine)
    sent = []
    sa.event.listen(engine, "before_cursor_execute", lambda conn, cursor, statement, *rest: sent.append(statement))

    if which == "generate":
        _revoke(engine, "previous")
        sent.clear()
        _generate(engine)
    else:
        _revoke(engine, which.removeprefix("revoke_"))

    selects = [statement for statement in sent if TABLE_READ.match(statement)]
    locking = [statement.rstrip().upper().endswith("FOR UPDATE") for statement in selects]
    first = locking.index(True)
    assert "FROM tenant" in selects[first]
    assert all(locking[first:]), selects
