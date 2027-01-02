"""The credentials vault (CHAT-TASK-008): the stored format, the keys, the errors, rotation.

Everything but rotation is a unit test. Rotation is marked integration and runs
against the migrated database, the rows written with the migration tests' own
helpers. The keys are made here from one repeated byte, so no file carries
anything that looks like a real one.
"""
import base64
import json
import logging
import os
import re
import subprocess
import sys
import traceback
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from app.config import Settings, settings
from app.main import create_app
from app.integrations import contacts
from app.tenancy import db, models, vault
from tests.test_business_systems_migration import integration_row, key_row
from tests.test_contact_form_migration import contact_row
from tests.test_migrations import at_head, bot_row, channel_row, insert, meta_app_row, raw, tenant_row
from tests.test_webchat_channel_migration import webchat_row

BACKEND = Path(__file__).resolve().parents[1]

OLD_BYTES = bytes([1]) * 32
NEW_BYTES = bytes([2]) * 32
OTHER_BYTES = bytes([3]) * 32
OLD = base64.b64encode(OLD_BYTES).decode()
NEW = base64.b64encode(NEW_BYTES).decode()
OTHER = base64.b64encode(OTHER_BYTES).decode()

PLAIN = "demo-app-secret"
WHERE = {"table": "meta_app", "column": "app_secret_enc"}
# The vault's own log. Not the root's: at DEBUG, SQLAlchemy would log the rows
# it reads, which is the caller's engine configuration, not this module's.
VAULT_LOGGER = vault.logger.name
ENC_COLUMNS = ("meta_app.app_secret_enc", "meta_app.verify_token_enc", "channel.business_token_enc")
# Migration 0016's, which may be empty: a WhatsApp channel has no identity key,
# and `_seed` makes no integration.
EMPTY_ENC_COLUMNS = ("channel.identity_key_enc", "channel.identity_key_previous_enc", "integration_key.secret_enc")
# Migration 0020's: required, but `_seed` makes no contact.
CONTACT_ENC_COLUMN = "action_contact.contact_enc"
EMPTY_ENC_COLUMNS += (CONTACT_ENC_COLUMN,)
NONE_TO_MOVE = {name: vault.Tally() for name in EMPTY_ENC_COLUMNS}


@contextmanager
def keys(current: str = "", previous: str = ""):
    with patch.multiple(
        settings, chatbot_secrets_key=current, chatbot_secrets_key_previous=previous
    ):
        yield


def _sealed(plaintext: str = PLAIN, key: str = NEW, **where) -> bytes:
    with keys(key):
        return vault.encrypt(plaintext, **(where or WHERE))


def _shown(error: BaseException) -> str:
    """The error as a log would print it: the message, the chain, the traceback."""
    return "".join(traceback.format_exception(error))


def _assert_hides(text: str, *, plaintexts=(), ciphertexts=()) -> None:
    for key, key_bytes in ((OLD, OLD_BYTES), (NEW, NEW_BYTES), (OTHER, OTHER_BYTES)):
        assert key not in text
        assert repr(key_bytes) not in text
        assert key_bytes.hex() not in text
    for plaintext in plaintexts:
        assert plaintext not in text
    for ciphertext in ciphertexts:
        assert repr(ciphertext) not in text
        assert ciphertext.hex() not in text
        assert base64.b64encode(ciphertext).decode() not in text


# --- the stored format


def test_the_stored_bytes_are_version_nonce_then_ciphertext_and_tag():
    sealed = _sealed()

    assert sealed[0] == 1
    assert len(sealed) == 1 + 12 + len(PLAIN.encode()) + 16
    nonce, body = sealed[1:13], sealed[13:]
    assert AESGCM(NEW_BYTES).decrypt(nonce, body, b"meta_app.app_secret_enc") == PLAIN.encode()


def test_the_associated_data_binds_the_value_to_its_column():
    sealed = _sealed()

    with keys(NEW):
        assert vault.decrypt(sealed, **WHERE).plaintext == PLAIN
        for table, column in [
            ("meta_app", "verify_token_enc"),
            ("channel", "app_secret_enc"),
            ("channel", "business_token_enc"),
        ]:
            with pytest.raises(vault.CannotDecrypt):
                vault.decrypt(sealed, table=table, column=column)


def test_the_same_plaintext_encrypts_differently_each_time():
    first, second = _sealed(), _sealed()

    assert first != second
    assert first[1:13] != second[1:13]


def test_the_plaintext_is_utf8():
    plaintext = "密钥-demo"
    sealed = _sealed(plaintext)

    assert AESGCM(NEW_BYTES).decrypt(sealed[1:13], sealed[13:], b"meta_app.app_secret_enc") == (
        plaintext.encode("utf-8")
    )
    with keys(NEW):
        assert vault.decrypt(sealed, **WHERE).plaintext == plaintext


# --- what is refused before encrypting


def test_the_longest_plaintext_is_what_the_column_holds():
    assert vault.MAX_PLAINTEXT_BYTES == 2048 - 1 - 12 - 16


def test_the_longest_plaintext_fills_the_column_exactly():
    sealed = _sealed("x" * vault.MAX_PLAINTEXT_BYTES)

    assert len(sealed) == 2048


@pytest.mark.parametrize(
    "plaintext",
    [
        "",
        "x" * (vault.MAX_PLAINTEXT_BYTES + 1),
        # Within the limit in characters, past it in UTF-8 bytes.
        "密" * (vault.MAX_PLAINTEXT_BYTES // 3 + 1),
    ],
)
def test_an_empty_or_too_long_plaintext_is_refused(plaintext):
    with keys(NEW):
        with pytest.raises(vault.PlaintextRefused) as refused:
            vault.encrypt(plaintext, **WHERE)

    assert not isinstance(refused.value, (vault.KeyConfigError, vault.CannotDecrypt))
    assert str(refused.value)


def test_too_long_says_the_limit_and_does_not_truncate():
    with keys(NEW):
        with pytest.raises(vault.PlaintextRefused, match=str(vault.MAX_PLAINTEXT_BYTES)):
            vault.encrypt("x" * (vault.MAX_PLAINTEXT_BYTES + 1), **WHERE)


def test_text_that_is_not_utf8_is_refused_without_quoting_it():
    # A lone surrogate; the codec's own error would quote it and its position.
    plaintext = PLAIN + chr(0xD800)
    with keys(NEW):
        with pytest.raises(vault.PlaintextRefused) as refused:
            vault.encrypt(plaintext, **WHERE)

    shown = _shown(refused.value)
    assert PLAIN not in shown
    assert "\\ud800" not in shown and "surrogate" not in shown


def test_the_three_kinds_of_error_are_distinct():
    kinds = (vault.PlaintextRefused, vault.KeyConfigError, vault.CannotDecrypt)
    for kind in kinds:
        assert issubclass(kind, vault.VaultError)
        assert [other for other in kinds if issubclass(kind, other)] == [kind]


# --- the settings and which key


def test_both_keys_default_to_empty(monkeypatch):
    monkeypatch.delenv("CHATBOT_SECRETS_KEY", raising=False)
    monkeypatch.delenv("CHATBOT_SECRETS_KEY_PREVIOUS", raising=False)
    fresh = Settings(_env_file=None)

    assert fresh.chatbot_secrets_key == ""
    assert fresh.chatbot_secrets_key_previous == ""


def test_the_keys_are_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("CHATBOT_SECRETS_KEY", NEW)
    monkeypatch.setenv("CHATBOT_SECRETS_KEY_PREVIOUS", OLD)
    fresh = Settings(_env_file=None)

    assert (fresh.chatbot_secrets_key, fresh.chatbot_secrets_key_previous) == (NEW, OLD)


def test_encrypting_always_uses_the_current_key():
    with keys(NEW, OLD):
        sealed = vault.encrypt(PLAIN, **WHERE)

    assert AESGCM(NEW_BYTES).decrypt(sealed[1:13], sealed[13:], b"meta_app.app_secret_enc")
    with keys(OLD):
        with pytest.raises(vault.CannotDecrypt):
            vault.decrypt(sealed, **WHERE)


def test_only_the_current_key_configured():
    sealed = _sealed(key=NEW)

    with keys(NEW):
        opened = vault.decrypt(sealed, **WHERE)

    assert (opened.plaintext, opened.key) == (PLAIN, vault.CURRENT)


def test_both_configured_and_the_current_key_opens_it():
    sealed = _sealed(key=NEW)

    with keys(NEW, OLD):
        opened = vault.decrypt(sealed, **WHERE)

    assert (opened.plaintext, opened.key) == (PLAIN, vault.CURRENT)


def test_only_the_previous_key_opens_it():
    sealed = _sealed(key=OLD)

    with keys(NEW, OLD):
        opened = vault.decrypt(sealed, **WHERE)

    assert (opened.plaintext, opened.key) == (PLAIN, vault.PREVIOUS)


def test_whether_a_previous_key_is_configured_can_be_asked():
    with keys(NEW):
        assert vault.previous_key_configured() is False
    with keys(NEW, OLD):
        assert vault.previous_key_configured() is True


# --- key errors


@pytest.mark.parametrize("call", ["encrypt", "decrypt"])
def test_without_the_current_key_nothing_is_encrypted_or_decrypted(call):
    sealed = _sealed(key=OLD)

    # Not even a value the previous key would open.
    with keys("", OLD):
        with pytest.raises(vault.KeyConfigError, match="CHATBOT_SECRETS_KEY must be set") as refused:
            if call == "encrypt":
                vault.encrypt(PLAIN, **WHERE)
            else:
                vault.decrypt(sealed, **WHERE)

    _assert_hides(_shown(refused.value), plaintexts=[PLAIN], ciphertexts=[sealed])


# Not base64; base64 of too few bytes; of too many; base64 wrapped in whitespace.
MALFORMED = [
    "not*base64*at*all",
    base64.b64encode(bytes([4]) * 16).decode(),
    base64.b64encode(bytes([5]) * 33).decode(),
    f" {base64.b64encode(bytes([6]) * 32).decode()}\n",
]


@pytest.mark.parametrize("value", MALFORMED)
def test_a_malformed_current_key_is_refused_naming_it(value):
    with keys(value):
        with pytest.raises(vault.KeyConfigError) as refused:
            vault.encrypt(PLAIN, **WHERE)

    message = str(refused.value)
    assert message.startswith("CHATBOT_SECRETS_KEY ")
    assert value.strip() not in _shown(refused.value)


@pytest.mark.parametrize("value", MALFORMED)
@pytest.mark.parametrize("call", ["encrypt", "decrypt", "previous_key_configured"])
def test_a_malformed_previous_key_is_refused_not_ignored(value, call):
    sealed = _sealed(key=NEW)

    with keys(NEW, value):
        with pytest.raises(vault.KeyConfigError) as refused:
            if call == "encrypt":
                vault.encrypt(PLAIN, **WHERE)
            elif call == "decrypt":
                vault.decrypt(sealed, **WHERE)
            else:
                vault.previous_key_configured()

    assert str(refused.value).startswith("CHATBOT_SECRETS_KEY_PREVIOUS ")
    assert value.strip() not in _shown(refused.value)


# --- what cannot be decrypted


def _undecryptable() -> dict[str, bytes]:
    sealed = _sealed(key=NEW)
    tampered = bytearray(sealed)
    tampered[20] ^= 1
    return {
        "wrong key": _sealed(key=OTHER),
        "altered ciphertext": bytes(tampered),
        "altered tag": sealed[:-1] + bytes([sealed[-1] ^ 1]),
        "unknown version": bytes([2]) + sealed[1:],
        "empty": b"",
        "too short": sealed[: 1 + 12 + 15],
    }


def test_every_way_of_not_decrypting_is_the_same_error():
    messages = set()
    for case, data in _undecryptable().items():
        with keys(NEW, OLD):
            with pytest.raises(vault.CannotDecrypt) as refused:
                vault.decrypt(data, **WHERE)
        assert type(refused.value) is vault.CannotDecrypt, case
        # Nothing chained that could tell the causes apart.
        assert refused.value.__cause__ is None and refused.value.__context__ is None, case
        messages.add(str(refused.value))
        _assert_hides(_shown(refused.value), plaintexts=[PLAIN], ciphertexts=[data] if data else [])

    assert len(messages) == 1


def test_a_value_from_the_database_may_come_as_any_bytes_type():
    sealed = _sealed()

    with keys(NEW):
        assert vault.decrypt(bytearray(sealed), **WHERE).plaintext == PLAIN
        assert vault.decrypt(memoryview(sealed), **WHERE).plaintext == PLAIN


# --- nothing secret is shown


def test_the_keys_and_a_result_show_no_secret():
    sealed = _sealed(key=OLD)

    with keys(NEW, OLD):
        loaded = vault.load_keys()
        opened = vault.decrypt(sealed, **WHERE)

    shown = " ".join([repr(loaded), str(loaded), repr(loaded.current), repr(loaded.previous), repr(opened)])
    _assert_hides(shown, plaintexts=[PLAIN], ciphertexts=[sealed])
    assert "CHATBOT_SECRETS_KEY" in repr(loaded.current)
    assert "CHATBOT_SECRETS_KEY_PREVIOUS" in repr(loaded.previous)


def test_errors_log_nothing_secret(caplog):
    caplog.set_level(logging.DEBUG, logger=VAULT_LOGGER)
    sealed = _sealed(key=OTHER)

    with keys(NEW, OLD):
        with pytest.raises(vault.CannotDecrypt):
            vault.decrypt(sealed, **WHERE)
        with pytest.raises(vault.PlaintextRefused):
            vault.encrypt("", **WHERE)

    _assert_hides(caplog.text, plaintexts=[PLAIN], ciphertexts=[sealed])


# --- the app without a key


def test_the_vault_and_the_app_import_without_a_key():
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("CHATBOT_SECRETS_KEY", "CHATBOT_SECRETS_KEY_PREVIOUS")
    }
    result = subprocess.run(
        [sys.executable, "-c", "import app.tenancy.vault, app.main"],
        cwd=BACKEND,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_the_app_starts_without_a_key():
    with keys(), patch.object(settings, "chatbot_env", "demo"):
        with TestClient(create_app()) as http:
            assert http.get("/health").status_code == 200

        with pytest.raises(vault.KeyConfigError):
            vault.encrypt(PLAIN, **WHERE)
        with pytest.raises(vault.KeyConfigError):
            vault.decrypt(_sealed(), **WHERE)


def test_only_the_tenant_service_and_cli_use_the_vault():
    """CHAT-009's service layer encrypts; CHAT-010's command line only names its key variables
    and reports its errors. Elsewhere a comment may name it, no import may."""
    imports = re.compile(r"^\s*(from|import)\s.*\bvault\b", re.MULTILINE)
    users = [
        path.relative_to(BACKEND).as_posix()
        for path in (BACKEND / "app").rglob("*.py")
        if path.name != "vault.py" and imports.search(path.read_text(encoding="utf-8"))
    ]
    # CHAT-012's resolve only decrypts, for the senders; CHAT-184's integrations seal and open their keys;
    # CHAT-235's store alone seals and opens a customer's contact details.
    assert sorted(users) == [
        "app/integrations/channel_identity.py",
        "app/integrations/contact_store.py",
        "app/integrations/refresh.py",
        "app/integrations/service.py",
        "app/tenancy/cli.py",
        "app/tenancy/resolve.py",
        "app/tenancy/service.py",
    ]


# --- which columns rotation covers


def test_rotation_covers_every_enc_column_of_the_models():
    assert [f"{column.table.name}.{column.name}" for column in vault.encrypted_columns()] == [
        "meta_app.app_secret_enc",
        "meta_app.verify_token_enc",
        "channel.business_token_enc",
        # Migration 0016's.
        "channel.identity_key_enc",
        "channel.identity_key_previous_enc",
        "integration_key.secret_enc",
        # Migration 0020's.
        "action_contact.contact_enc",
    ]


def test_a_new_enc_column_is_covered_without_naming_it():
    metadata = sa.MetaData()
    sa.Table(
        "future_integration",
        metadata,
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("note", sa.String(32)),
        sa.Column("api_key_enc", sa.LargeBinary),
    )

    assert [column.name for column in vault.encrypted_columns(metadata)] == ["api_key_enc"]


# --- rotation, against the migrated database


MOMENT = datetime(2026, 12, 6, 10, 0)
SECRETS = {
    ("meta_app", "app_secret_enc"): "demo-app-secret",
    ("meta_app", "verify_token_enc"): "demo-verify",
    ("channel", "business_token_enc"): "demo-business",
}


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    return mysql_url


def _seal_row(table: str, key: str, suffix: str = "") -> dict:
    return {
        column: _sealed(plaintext + suffix, key, table=table, column=column)
        for (owner, column), plaintext in SECRETS.items()
        if owner == table
    }


def _seed(url, *, app_keys: list[str], channel_key: str) -> list[int]:
    """One tenant, a Meta App per key in `app_keys`, one channel; the ids of the apps."""
    conn = raw(url)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        apps = [
            insert(conn, "meta_app", meta_app_row(f"100000000{n}", **_seal_row("meta_app", key, f"-{n}")))
            for n, key in enumerate(app_keys)
        ]
        insert(conn, "channel", channel_row(tenant, apps[0], "111", **_seal_row("channel", channel_key)))
    finally:
        conn.close()
    return apps


def _stored(url) -> dict[str, list[tuple]]:
    """Every `_enc` value and `updated_at`, by table, in id order."""
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT id, app_secret_enc, verify_token_enc, updated_at FROM meta_app ORDER BY id")
            apps = list(cursor.fetchall())
            cursor.execute("SELECT id, business_token_enc, updated_at FROM channel ORDER BY id")
            channels = list(cursor.fetchall())
    finally:
        conn.close()
    return {"meta_app": apps, "channel": channels}


def _reencrypt(url):
    engine = db.engine_from_url(url, feature="the vault tests")
    try:
        with engine.begin() as connection:
            return vault.reencrypt(connection)
    finally:
        engine.dispose()


def _opened_with(stored, current: str, previous: str = "") -> list[tuple[str, str]]:
    """(plaintext, which key) for every stored value."""
    found = []
    with keys(current, previous):
        for _id, secret, verify, _updated in stored["meta_app"]:
            found.append(_pair(vault.decrypt(secret, table="meta_app", column="app_secret_enc")))
            found.append(_pair(vault.decrypt(verify, table="meta_app", column="verify_token_enc")))
        for _id, token, _updated in stored["channel"]:
            found.append(_pair(vault.decrypt(token, table="channel", column="business_token_enc")))
    return found


def _pair(opened):
    return (opened.plaintext, opened.key)


@pytest.mark.integration
def test_rows_on_the_previous_key_move_to_the_current_one(migrated, caplog):
    caplog.set_level(logging.DEBUG, logger=VAULT_LOGGER)
    _seed(migrated, app_keys=[OLD], channel_key=OLD)
    before = _stored(migrated)

    with keys(NEW, OLD):
        report = _reencrypt(migrated)

    assert report == {**{name: vault.Tally(reencrypted=1, current=0) for name in ENC_COLUMNS}, **NONE_TO_MOVE}
    after = _stored(migrated)
    # Opened by the current key alone, to the same credentials.
    assert _opened_with(after, NEW) == [
        ("demo-app-secret-0", vault.CURRENT),
        ("demo-verify-0", vault.CURRENT),
        ("demo-business", vault.CURRENT),
    ]
    # The credential did not change, only its key: so neither did updated_at.
    assert [row[-1] for row in after["meta_app"] + after["channel"]] == [MOMENT, MOMENT]
    assert after != before
    old_bytes = [value for row in before["meta_app"] for value in row[1:3]] + [before["channel"][0][1]]
    _assert_hides(caplog.text, plaintexts=list(SECRETS.values()), ciphertexts=old_bytes)


@pytest.mark.integration
def test_reencrypting_again_changes_nothing(migrated):
    _seed(migrated, app_keys=[OLD], channel_key=OLD)
    with keys(NEW, OLD):
        _reencrypt(migrated)
    once = _stored(migrated)

    with keys(NEW, OLD):
        report = _reencrypt(migrated)

    assert report == {**{name: vault.Tally(reencrypted=0, current=1) for name in ENC_COLUMNS}, **NONE_TO_MOVE}
    assert _stored(migrated) == once


@pytest.mark.integration
def test_rows_already_on_the_current_key_are_left_alone(migrated):
    _old_app, new_app = _seed(migrated, app_keys=[OLD, NEW], channel_key=NEW)
    before = _stored(migrated)

    with keys(NEW, OLD):
        report = _reencrypt(migrated)

    assert report == {
        "meta_app.app_secret_enc": vault.Tally(reencrypted=1, current=1),
        "meta_app.verify_token_enc": vault.Tally(reencrypted=1, current=1),
        "channel.business_token_enc": vault.Tally(reencrypted=0, current=1),
        **NONE_TO_MOVE,
    }
    after = _stored(migrated)
    assert after["meta_app"][1] == before["meta_app"][1]
    assert after["meta_app"][1][0] == new_app
    assert after["channel"] == before["channel"]
    assert after["meta_app"][0][1:3] != before["meta_app"][0][1:3]
    assert _opened_with(after, NEW)[:2] == [
        ("demo-app-secret-0", vault.CURRENT),
        ("demo-verify-0", vault.CURRENT),
    ]


@pytest.mark.integration
def test_with_only_the_current_key_every_row_is_counted_current(migrated):
    _seed(migrated, app_keys=[NEW], channel_key=NEW)
    before = _stored(migrated)

    with keys(NEW):
        report = _reencrypt(migrated)

    assert report == {**{name: vault.Tally(reencrypted=0, current=1) for name in ENC_COLUMNS}, **NONE_TO_MOVE}
    assert _stored(migrated) == before


@pytest.mark.integration
def test_a_row_neither_key_opens_is_named_and_nothing_is_kept(migrated, caplog):
    caplog.set_level(logging.DEBUG, logger=VAULT_LOGGER)
    _old_app, stranger = _seed(migrated, app_keys=[OLD, OTHER], channel_key=OLD)
    before = _stored(migrated)

    with keys(NEW, OLD):
        with pytest.raises(vault.UnreadableRow) as refused:
            _reencrypt(migrated)

    message = str(refused.value)
    assert "meta_app.app_secret_enc" in message
    assert f"id={stranger}" in message
    assert isinstance(refused.value, vault.CannotDecrypt)
    stored = [value for row in before["meta_app"] for value in row[1:3]] + [before["channel"][0][1]]
    _assert_hides(_shown(refused.value) + caplog.text, plaintexts=list(SECRETS.values()), ciphertexts=stored)
    # The caller's transaction rolled back: the rows the old key opened are as they were.
    assert _stored(migrated) == before


@pytest.mark.integration
def test_rotation_without_the_current_key_touches_nothing(migrated):
    _seed(migrated, app_keys=[OLD], channel_key=OLD)
    before = _stored(migrated)

    with keys("", OLD):
        with pytest.raises(vault.KeyConfigError, match="CHATBOT_SECRETS_KEY must be set"):
            _reencrypt(migrated)

    assert _stored(migrated) == before


def _seed_business_keys(url) -> None:
    """Web chat channels with no identity key, a current one, and both; a shop's key in use and one revoked."""

    def sealed(plaintext, key, table, column):
        return _sealed(plaintext, key, table=table, column=column)

    conn = raw(url)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        bot = insert(conn, "bot", bot_row(tenant))
        insert(conn, "channel", webchat_row(tenant, bot, "ws_no-keys"))
        insert(
            conn,
            "channel",
            webchat_row(tenant, bot, "ws_old-key", identity_key_enc=sealed("demo-identity-old", OLD, "channel", "identity_key_enc")),
        )
        insert(
            conn,
            "channel",
            webchat_row(
                tenant,
                bot,
                "ws_two-keys",
                identity_key_enc=sealed("demo-identity-new", NEW, "channel", "identity_key_enc"),
                identity_key_previous_enc=sealed("demo-identity-before", OLD, "channel", "identity_key_previous_enc"),
            ),
        )
        shop = insert(conn, "integration", integration_row(tenant))
        insert(conn, "integration_key", key_row(shop, 1, status="revoked", secret_enc=None))
        insert(
            conn,
            "integration_key",
            key_row(shop, 2, secret_enc=sealed("demo-signing", OLD, "integration_key", "secret_enc")),
        )
    finally:
        conn.close()


def _business_keys(url) -> list[tuple]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT identity_key_enc, identity_key_previous_enc, updated_at FROM channel ORDER BY id")
            found = list(cursor.fetchall())
            cursor.execute("SELECT secret_enc, updated_at FROM integration_key ORDER BY id")
            return found + list(cursor.fetchall())
    finally:
        conn.close()


@pytest.mark.integration
def test_the_identity_keys_and_the_integration_keys_move_and_empty_ones_are_skipped(migrated):
    _seed_business_keys(migrated)

    with keys(NEW, OLD):
        report = _reencrypt(migrated)

    assert report == {
        "meta_app.app_secret_enc": vault.Tally(),
        "meta_app.verify_token_enc": vault.Tally(),
        "channel.business_token_enc": vault.Tally(),
        "channel.identity_key_enc": vault.Tally(reencrypted=1, current=1),
        "channel.identity_key_previous_enc": vault.Tally(reencrypted=1, current=0),
        "integration_key.secret_enc": vault.Tally(reencrypted=1, current=0),
        CONTACT_ENC_COLUMN: vault.Tally(),
    }
    [none, old, both, revoked, signing] = _business_keys(migrated)
    # Nothing to move stays empty; the rest, opened by the current key alone, to the same keys.
    assert none[:2] == (None, None) and revoked[0] is None
    with keys(NEW):
        opened = [
            vault.decrypt(old[0], table="channel", column="identity_key_enc"),
            vault.decrypt(both[0], table="channel", column="identity_key_enc"),
            vault.decrypt(both[1], table="channel", column="identity_key_previous_enc"),
            vault.decrypt(signing[0], table="integration_key", column="secret_enc"),
        ]
    assert [_pair(found) for found in opened] == [
        ("demo-identity-old", vault.CURRENT),
        ("demo-identity-new", vault.CURRENT),
        ("demo-identity-before", vault.CURRENT),
        ("demo-signing", vault.CURRENT),
    ]
    assert {row[-1] for row in (none, old, both, revoked, signing)} == {MOMENT}


# --- the customer's contact details (DESIGN_CONTACT_FORM.md section 7)


CONTACT = {"table": "action_contact", "column": "contact_enc"}
# Four bytes in UTF-8, in every field that takes any character, each filled to its limit.
WIDE = "🌸"
LONGEST = contacts.Contact(
    name=WIDE * contacts.MAX_NAME,
    phone="+" + "123456789012345",
    email="a" * 64 + "@" + "b" * (contacts.MAX_EMAIL - 69) + ".com",
    address=contacts.Address(
        line1=WIDE * contacts.MAX_LINE,
        line2=WIDE * contacts.MAX_LINE,
        postcode=WIDE * contacts.MAX_POSTCODE,
        city=WIDE * contacts.MAX_CITY,
        state=contacts.STATES[-1],
    ),
)
SHORT = contacts.Contact(name="Demo Tan", phone="+60123456789", email=None, address=None)


def _a_shop(url) -> tuple[int, int, int]:
    """A tenant's web chat channel and shop: where a contact is kept."""
    conn = raw(url)
    try:
        tenant = insert(conn, "tenant", tenant_row("acuven"))
        bot = insert(conn, "bot", bot_row(tenant))
        channel = insert(conn, "channel", webchat_row(tenant, bot))
        return tenant, insert(conn, "integration", integration_row(tenant)), channel
    finally:
        conn.close()


def _seed_contacts(url, sealed_with: list[str]) -> list[int]:
    """One contact per key in `sealed_with`, `SHORT` told apart by a number in the name; their ids."""
    where = _a_shop(url)
    conn = raw(url)
    try:
        return [
            insert(
                conn,
                "action_contact",
                contact_row(*where, f"invocation-{n}", contact_enc=_sealed(_contact_text(n), key, **CONTACT)),
            )
            for n, key in enumerate(sealed_with)
        ]
    finally:
        conn.close()


def _contact_text(n: int) -> str:
    return contacts.dumps(contacts.Contact(name=f"{SHORT.name} {n}", phone=SHORT.phone, email=None, address=None))


def _contacts(url) -> list[tuple]:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT id, invocation_id, version, created_at, sent_at, contact_enc FROM action_contact ORDER BY id"
            )
            return list(cursor.fetchall())
    finally:
        conn.close()


def test_the_longest_contact_fits_the_column_and_only_unescaped():
    text = contacts.dumps(LONGEST)

    assert len(text.encode("utf-8")) <= vault.MAX_PLAINTEXT_BYTES
    assert len(_sealed(text, **CONTACT)) <= vault.COLUMN_BYTES
    # Escaped, it would not (section 7).
    assert len(json.dumps(json.loads(text)).encode("utf-8")) > vault.MAX_PLAINTEXT_BYTES


@pytest.mark.integration
def test_the_longest_contact_comes_back_as_it_went_in(migrated):
    sealed = _sealed(contacts.dumps(LONGEST), **CONTACT)
    table = models.ActionContact.__table__
    engine = db.engine_from_url(migrated, feature="the vault tests")
    try:
        with engine.begin() as connection:
            made = connection.execute(
                sa.insert(table).values(**contact_row(*_a_shop(migrated), contact_enc=sealed))
            ).inserted_primary_key[0]
        with engine.connect() as connection:
            [stored] = connection.execute(sa.select(table.c.contact_enc).where(table.c.id == made)).scalars()
    finally:
        engine.dispose()

    assert stored == sealed
    with keys(NEW):
        opened = vault.decrypt(stored, **CONTACT)
    assert opened.key == vault.CURRENT
    assert contacts.loads(opened.plaintext) == LONGEST
    assert opened.plaintext == contacts.dumps(LONGEST)


@pytest.mark.integration
def test_a_contact_on_the_previous_key_moves_to_the_current_one(migrated, caplog):
    caplog.set_level(logging.DEBUG, logger=VAULT_LOGGER)
    _seed_contacts(migrated, [OLD, NEW])
    before = _contacts(migrated)

    with keys(NEW, OLD):
        report = _reencrypt(migrated)

    assert report[CONTACT_ENC_COLUMN] == vault.Tally(reencrypted=1, current=1)
    after = _contacts(migrated)
    # Only the ciphertext of the one on the old key is another; the rest is as it was.
    assert [row[:-1] for row in after] == [row[:-1] for row in before]
    assert after[0][-1] != before[0][-1] and after[1][-1] == before[1][-1]
    with keys(NEW):
        assert [_pair(vault.decrypt(row[-1], **CONTACT)) for row in after] == [
            (_contact_text(0), vault.CURRENT),
            (_contact_text(1), vault.CURRENT),
        ]
    _assert_hides(caplog.text, plaintexts=[SHORT.name, SHORT.phone], ciphertexts=[before[0][-1]])


@pytest.mark.integration
def test_a_contact_neither_key_opens_is_named_by_its_row_and_nothing_is_kept(migrated, caplog):
    caplog.set_level(logging.DEBUG, logger=VAULT_LOGGER)
    _old, stranger = _seed_contacts(migrated, [OLD, OTHER])
    before = _contacts(migrated)

    with keys(NEW, OLD):
        with pytest.raises(vault.UnreadableRow) as refused:
            _reencrypt(migrated)

    message = str(refused.value)
    assert CONTACT_ENC_COLUMN in message
    assert f"id={stranger}" in message
    _assert_hides(
        _shown(refused.value) + caplog.text,
        plaintexts=[SHORT.name, SHORT.phone],
        ciphertexts=[row[-1] for row in before],
    )
    assert _contacts(migrated) == before
