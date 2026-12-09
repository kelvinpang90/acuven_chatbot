"""The credentials kept in the `_enc` columns, encrypted (CHAT-TASK-008, DESIGN.md section 5.3).

A Meta App's secret, its callback handshake token and a channel's business
token have to be read back as they were, so they are encrypted rather than
hashed. The tenant configuration services (CHAT-009, CHAT-027) encrypt and
decrypt only through this module.

What a column holds, byte for byte: a version byte (1), a fresh 12-byte nonce,
then AES-256-GCM's ciphertext with its 16-byte tag. The associated data is
`table.column` in ASCII, so a ciphertext moved to another column, or another
table, no longer decrypts.

The key is 32 bytes, base64 in CHATBOT_SECRETS_KEY. To rotate it, the old one
goes to CHATBOT_SECRETS_KEY_PREVIOUS -- the same pair `crm_send_secret` has --
and `reencrypt` moves every row onto the new one. Both are read when a call
needs them, never at import: the app starts without them, and only encrypting
or decrypting says they are missing.

No message, log line or repr here carries a plaintext, a key or a ciphertext.
"""
from __future__ import annotations

import base64
import binascii
import logging
import os
from dataclasses import dataclass, field

import sqlalchemy as sa
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.engine import Connection

from app.config import settings
from app.tenancy.models import SECRET, Base

logger = logging.getLogger(__name__)

KEY_VAR = "CHATBOT_SECRETS_KEY"
PREVIOUS_KEY_VAR = "CHATBOT_SECRETS_KEY_PREVIOUS"
# Which key opened a value, as `Decrypted.key` reports it.
CURRENT = "current"
PREVIOUS = "previous"

VERSION = 1
KEY_BYTES = 32
NONCE_BYTES = 12
TAG_BYTES = 16
# The width of every `_enc` column, VARBINARY(2048).
COLUMN_BYTES = SECRET.length
# The longest plaintext, in UTF-8 bytes, whose ciphertext still fits the column:
# GCM's ciphertext is as long as its plaintext. For the service layer to check
# a value against before it gets this far.
MAX_PLAINTEXT_BYTES = COLUMN_BYTES - 1 - NONCE_BYTES - TAG_BYTES
ENC_SUFFIX = "_enc"


class VaultError(Exception):
    """Something this module refused; the subclass says which kind."""


class PlaintextRefused(VaultError, ValueError):
    """The value cannot be stored: empty, not text, or too long for the column."""


class KeyConfigError(VaultError):
    """A key variable is missing or malformed; the message names which."""


class CannotDecrypt(VaultError):
    """No configured key opens the value. Deliberately one message, whatever the cause."""


class UnreadableRow(CannotDecrypt):
    """`reencrypt` met a row neither key opens; the message names the table, column and row."""


class SecretsKey:
    """One usable key. Holds the cipher, not the bytes, and shows only where it came from."""

    __slots__ = ("variable", "_cipher")

    def __init__(self, variable: str, key: bytes):
        self.variable = variable
        self._cipher = AESGCM(key)

    def __repr__(self) -> str:
        return f"<SecretsKey from {self.variable}>"


@dataclass(frozen=True)
class Keys:
    current: SecretsKey
    previous: SecretsKey | None


@dataclass(frozen=True)
class Decrypted:
    # repr=False: a result printed into a log must not print the credential.
    plaintext: str = field(repr=False)
    # CURRENT or PREVIOUS.
    key: str


@dataclass
class Tally:
    """One column's outcome in `reencrypt`."""

    reencrypted: int = 0
    current: int = 0


def _parse(value: str, variable: str) -> SecretsKey:
    unusable = f"{variable} must be {KEY_BYTES} random bytes, base64-encoded"
    try:
        key = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        # `from None`: the cause would be printed with this one.
        raise KeyConfigError(f"{unusable}; it is not valid base64") from None
    if len(key) != KEY_BYTES:
        raise KeyConfigError(f"{unusable}; it decodes to {len(key)} bytes")
    return SecretsKey(variable, key)


def _previous() -> SecretsKey | None:
    value = settings.chatbot_secrets_key_previous
    return _parse(value, PREVIOUS_KEY_VAR) if value else None


def load_keys() -> Keys:
    """Both keys, read now. A previous key that is set but malformed is an error, not "unset"."""
    value = settings.chatbot_secrets_key
    if not value:
        raise KeyConfigError(f"{KEY_VAR} must be set to encrypt or decrypt credentials")
    return Keys(current=_parse(value, KEY_VAR), previous=_previous())


def previous_key_configured() -> bool:
    """Whether a rotation is under way, without running `reencrypt` to find out."""
    return _previous() is not None


def _associated_data(table: str, column: str) -> bytes:
    return f"{table}.{column}".encode("ascii")


def _seal(key: SecretsKey, plaintext: bytes, table: str, column: str) -> bytes:
    nonce = os.urandom(NONCE_BYTES)
    sealed = key._cipher.encrypt(nonce, plaintext, _associated_data(table, column))
    return bytes([VERSION]) + nonce + sealed


def _encode(plaintext: str) -> bytes:
    if not isinstance(plaintext, str):
        raise PlaintextRefused(f"a credential must be text, not {type(plaintext).__name__}")
    if not plaintext:
        raise PlaintextRefused("a credential cannot be empty")
    try:
        encoded = plaintext.encode("utf-8")
    except UnicodeEncodeError:
        # Its message quotes the offending character.
        raise PlaintextRefused("a credential must be valid text; it cannot be encoded as UTF-8") from None
    if len(encoded) > MAX_PLAINTEXT_BYTES:
        raise PlaintextRefused(
            f"a credential is at most {MAX_PLAINTEXT_BYTES} bytes in UTF-8, to fit the "
            f"{COLUMN_BYTES}-byte column; this one is {len(encoded)}"
        )
    return encoded


def encrypt(plaintext: str, *, table: str, column: str) -> bytes:
    """`plaintext` sealed with the current key, for `table.column`."""
    encoded = _encode(plaintext)
    return _seal(load_keys().current, encoded, table, column)


def _open(key: SecretsKey, data: bytes, table: str, column: str) -> str | None:
    """The plaintext, or None when this key does not open `data`."""
    if len(data) < 1 + NONCE_BYTES + TAG_BYTES or data[0] != VERSION:
        return None
    nonce = data[1 : 1 + NONCE_BYTES]
    try:
        opened = key._cipher.decrypt(nonce, data[1 + NONCE_BYTES :], _associated_data(table, column))
        return opened.decode("utf-8")
    except (InvalidTag, UnicodeDecodeError):
        return None


def _decrypt(keys: Keys, data: bytes, table: str, column: str) -> Decrypted:
    data = bytes(data)
    plaintext = _open(keys.current, data, table, column)
    if plaintext is not None:
        return Decrypted(plaintext, CURRENT)
    if keys.previous is not None:
        plaintext = _open(keys.previous, data, table, column)
        if plaintext is not None:
            return Decrypted(plaintext, PREVIOUS)
    # One message for a wrong key, altered data, an unknown version or too few
    # bytes: telling them apart would tell an attacker which one they hit.
    raise CannotDecrypt(f"cannot decrypt this {table}.{column} value with the configured keys")


def decrypt(data: bytes, *, table: str, column: str) -> Decrypted:
    """`data` from `table.column`, opened with the current key, else the previous one."""
    return _decrypt(load_keys(), data, table, column)


def encrypted_columns(metadata: sa.MetaData = Base.metadata) -> list[sa.Column]:
    """Every `_enc` column the models describe, so a new one is rotated without a change here."""
    return [
        column
        for table in metadata.sorted_tables
        for column in table.columns
        if column.name.endswith(ENC_SUFFIX)
    ]


def reencrypt(connection: Connection, metadata: sa.MetaData = Base.metadata) -> dict[str, Tally]:
    """Moves every row the previous key opens onto the current key, in the caller's transaction.

    Every `_enc` column is read under a row lock. A value the current key
    already opens is left as it is, so a second run changes nothing. A row
    neither key opens raises UnreadableRow before anything is written, and the
    caller rolls back. `updated_at` is kept: the credential has not changed,
    only the key it is sealed with. Nothing is committed here.

    Returns, for each `table.column`, how many rows were re-encrypted and how
    many were already on the current key.
    """
    keys = load_keys()
    report: dict[str, Tally] = {}
    updates = []
    for table in metadata.sorted_tables:
        columns = [column for column in table.columns if column.name.endswith(ENC_SUFFIX)]
        if not columns:
            continue
        for column in columns:
            report[f"{table.name}.{column.name}"] = Tally()
        primary = list(table.primary_key.columns)
        rows = connection.execute(
            sa.select(*primary, *columns).order_by(*primary).with_for_update()
        ).all()
        for row in rows:
            values = {}
            for column in columns:
                data = row._mapping[column]
                # A nullable `_enc` column, should one ever exist, has nothing to move.
                if data is None:
                    continue
                tally = report[f"{table.name}.{column.name}"]
                try:
                    opened = _decrypt(keys, data, table.name, column.name)
                except CannotDecrypt:
                    where = ", ".join(f"{key.name}={row._mapping[key]}" for key in primary)
                    raise UnreadableRow(
                        f"neither {KEY_VAR} nor {PREVIOUS_KEY_VAR} decrypts {table.name}.{column.name} "
                        f"of the row {where}; nothing was written, roll the transaction back"
                    ) from None
                if opened.key == CURRENT:
                    tally.current += 1
                    continue
                values[column.name] = _seal(
                    keys.current, opened.plaintext.encode("utf-8"), table.name, column.name
                )
                tally.reencrypted += 1
            if values:
                updates.append((table, [key == row._mapping[key] for key in primary], values))
    for table, where, values in updates:
        if "updated_at" in table.c:
            # Set to itself, so not even an ON UPDATE default could move it.
            values["updated_at"] = table.c.updated_at
        connection.execute(table.update().where(*where).values(**values))
    counts = ", ".join(
        f"{name} {tally.reencrypted} re-encrypted, {tally.current} already current"
        for name, tally in report.items()
    )
    logger.info("credentials re-encrypted with %s: %s", KEY_VAR, counts)
    return report
