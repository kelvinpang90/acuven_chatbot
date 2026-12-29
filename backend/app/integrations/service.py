"""Connecting a tenant to a business system, its signing keys in both directions, and its manifest.

CHAT-TASK-184 and 185. DESIGN_INTEGRATION.md 3.2 (I-1, I-4 to I-7), the rules
common to sections 15.7 to 15.14, and 15.7. Six writes -- making an
integration, changing it, enabling or disabling it, and generating, switching
and revoking a key -- the reads that give the address, the keys and the stored
manifest, and `fetch_manifest`, which fetches the manifest at once. The
capabilities are app.integrations.capabilities'. Besides the tests and that
module, only app.tenancy.cli's `integration` commands (CHAT-TASK-189) call this.

As app.tenancy.service, whose refusals these are (`Refused`, `NotFound`,
`AlreadyExists`): every write runs on the caller's Connection, in the caller's
transaction, and neither commits nor rolls back; only `fetch_manifest` takes an
Engine and runs transactions of its own. A write locks the tenant's row
FOR UPDATE, then the integration's, then the rows it judges; every read a rule
is judged on after that is a locking read. A change writes one config_change
row, written here as app.workbench.templates writes its own; nothing that
changes nothing writes anything. Moments are the application's, never the
database's clock.

An integration is made disabled, named by its tenant's slug and its kind (I-1:
one of each kind in a tenant), and given a public id, `ig_` and 24 random
lowercase hexadecimal digits. Its address is checked as a web chat channel's
allowed origin (I-5), the instance read from the database's own record. The
address and `tenant_ref` change only while it is disabled, with no card
waiting and nothing sent within `UNSETTLED_HOURS` still unsettled, and, once a
member has written through it, only when the operator says it is still the
same system; the last check is cleared then, the manifest kept.

A key is `secrets.token_urlsafe(32)`, sealed by the vault (I-6), its version
counted up from 1 in each direction and never used again. Its plaintext is in
the result of generating it and nowhere else: not in config_change, which only
says the key changed, not in a log line, a message or a repr. How each
direction's keys move is 15.7's table (I-7):

- `outbound` (we sign): a first key is current, a second the next one, a third
  refused; switching makes the next one current and revokes the old at once;
  only the next one can be revoked.
- `inbound` (the business system signs): a first key is current, a second is
  current with the first previous, a third refused; there is no switching; the
  previous one can be revoked any time, the current one only while there is a
  previous one, which is current again.

A revoked key keeps its row and loses its ciphertext. A key the vault cannot
open is `KeyUnreadable`, this module's own, never taken for no key.

Enabling needs a manifest that can be read, a check with no error less than
`CHECKED_WITHIN_HOURS` ago, and a current key in each direction; the refusal
names each one missing. Disabling is never refused.

The manifest is stored as the other side wrote it, `{"text": "..."}`: stored
as JSON, MySQL would make a large whole number a float and order the keys
anew, and what was read back might no longer pass 15.3. Read back, the text is
encoded again and read with the same `read_manifest`; one that cannot be read
is no manifest, and a warning names only the public id.

`fetch_manifest` holds no transaction while the request is out: a short one
reads the address and the current outbound key, the request is sent with
`FETCH_SECONDS`, and another transaction locks the rows and stores what came,
run again once on a deadlock without sending again. The result is dropped when
the address or the tenant_ref changed meanwhile. Answered, the text, the
manifest's time and the check's are stored and the error cleared; otherwise
only the check's time and its error code, the manifest kept (I-4). An error
is logged as one when it is not the last check's, and a recovery as info. The
fetch writes no config_change of the operator's: what changed is the other
side's. A manifest stored suspends, in the same transaction, each open
capability it shows looser than it was opened (CHAT-TASK-186, I-3), recorded
as `system` and logged as an error once committed.
"""
from __future__ import annotations

import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.integrations import client
from app.integrations import manifest as manifests
from app.tenancy import db, service, vault
from app.tenancy.models import (
    INTEGRATION_STATUSES,
    KEY_DIRECTIONS,
    REVOKED,
    BusinessAction,
    ConfigChange,
    Integration,
    IntegrationKey,
    Tenant,
)

logger = logging.getLogger(__name__)

TENANT = Tenant.__table__
INTEGRATION = Integration.__table__
KEY = IntegrationKey.__table__
ACTION = BusinessAction.__table__
CONFIG_CHANGE = ConfigChange.__table__

OUTBOUND, INBOUND = KEY_DIRECTIONS
NEXT = "next"
CURRENT = "current"
PREVIOUS = "previous"
ACTIVE = "active"
DISABLED = "disabled"
DEMO = "demo"
# The statuses of a card that may yet be sent again under its invocation_id (section 7.2).
DRAFT = "draft"
UNSETTLED = ("sending", "unknown")
# How long the contract keeps an invocation_id from being done twice.
UNSETTLED_HOURS = 24

PUBLIC_ID_PREFIX = "ig_"
PUBLIC_ID_HEX_DIGITS = 24
NAME_CHARS = INTEGRATION.c.name.type.length
TENANT_REF_CHARS = INTEGRATION.c.tenant_ref.type.length
# What config_change says of a key, in place of any value.
CHANGED = service.CHANGED

# How long a check without an error lets an integration be enabled; a check exactly this old is too old.
CHECKED_WITHIN_HOURS = 1
# What the request for the manifest is given (15.7).
FETCH_SECONDS = 10.0
# The key the manifest's text is stored under.
MANIFEST_TEXT = "text"
# What a check stores when the manifest did not come (15.7), the client's outcome by outcome.
NOT_SENT = "not_sent"
SIGNATURE_REFUSED = "signature_refused"
NO_MANIFEST = "no_manifest"
UNSURE = "unsure"
MANIFEST_ERROR_PREFIX = "manifest_"
_CHECK_ERRORS = {
    client.NOT_SENT: NOT_SENT,
    client.SIGNATURE_REFUSED: SIGNATURE_REFUSED,
    client.NO_CAPABILITY: NO_MANIFEST,
    client.UNSURE: UNSURE,
}
# MySQL's number for a deadlock, and how many more times the transaction that hit one is run (15.7's common rules).
ER_LOCK_DEADLOCK = 1213
DEADLOCK_RETRIES = 1

T = TypeVar("T")

# The contract's `system.kind` (SUPPORT_CONTRACT_V1.md section 3).
KIND = re.compile(r"[a-z][a-z0-9]{1,15}")
PUBLIC_ID = re.compile(rf"{PUBLIC_ID_PREFIX}[0-9a-f]{{{PUBLIC_ID_HEX_DIGITS}}}")
TENANT_REF = re.compile(rf"[\x21-\x7e]{{1,{TENANT_REF_CHARS}}}")


class KeyUnreadable(Exception):
    """A key is there and the vault cannot open it; the message names the integration and the key, never a value."""


class SameSystemUnsaid(service.Refused):
    """The address or tenant_ref moved after members wrote through it, without `same_system` said (15.7)."""


@dataclass(frozen=True)
class Created:
    """What `create_integration` made: the integration's id and its public id."""

    id: int
    public_id: str


@dataclass(frozen=True)
class GeneratedKey:
    """A key just generated, and its plaintext, shown once; the repr leaves the plaintext out.

    `alongside` is the version of the live key it stands beside, for the
    operator's next step: the current outbound key a next one is to replace, or
    the inbound key that became the previous one. None when it stands alone.
    """

    integration_id: int
    public_id: str
    direction: str
    key_version: int
    status: str
    secret: str = field(repr=False)
    alongside: int | None = None


@dataclass(frozen=True)
class KeyView:
    """A key without its secret: only its direction, version and status."""

    direction: str
    key_version: int
    status: str


@dataclass(frozen=True)
class IntegrationView:
    id: int
    public_id: str
    kind: str
    name: str
    base_url: str
    tenant_ref: str
    status: str
    manifest_at: datetime | None
    checked_at: datetime | None
    check_error: str | None
    created_at: datetime
    updated_at: datetime
    keys: tuple[KeyView, ...]


@dataclass(frozen=True)
class Outbound:
    """What a request to the business system needs: its `client.Endpoint`, whose repr shows neither address nor key."""

    integration_id: int
    tenant_id: int
    kind: str
    tenant_ref: str
    status: str
    endpoint: client.Endpoint


@dataclass(frozen=True)
class InboundKey:
    """A key the business system signs with, current or previous; the repr leaves the secret out."""

    integration_id: int
    tenant_id: int
    public_id: str
    key_version: int
    secret: str = field(repr=False)


@dataclass(frozen=True)
class StoredManifest:
    """The last good manifest, read from its text, and when it came; the repr leaves the text out."""

    manifest: manifests.Manifest = field(repr=False)
    text: str = field(repr=False)
    at: datetime


@dataclass(frozen=True)
class Checked:
    """What fetching the manifest came to, as 15.7 has it.

    `ok` only when a manifest came and was stored. `error_code` is what the
    check stored, or would have, and `where` the place 15.3 gives for a
    manifest refused ("" for the whole of it). The count of capabilities, and
    the names added and removed since the last good manifest, are None when
    nothing was stored: never the old manifest's. `suspended` names the
    capabilities stopped for loosening (I-3) in the same transaction, by
    app.integrations.capabilities; empty when nothing was stored. `discarded` when the address or the tenant_ref changed while the request
    was out, and nothing was written.
    """

    integration_id: int
    public_id: str
    ok: bool
    error_code: str | None
    where: str | None
    capabilities: int | None
    added: tuple[str, ...] | None
    removed: tuple[str, ...] | None
    suspended: tuple[str, ...]
    discarded: bool


# --- checks, without a database


def new_public_id() -> str:
    return PUBLIC_ID_PREFIX + secrets.token_hex(PUBLIC_ID_HEX_DIGITS // 2)


def check_kind(kind: object) -> str:
    if not isinstance(kind, str) or not KIND.fullmatch(kind):
        raise service.Refused(
            "an integration's kind is the contract's system.kind: 2 to 16 lowercase letters and digits, "
            f"starting with a letter, no underscore; got {kind!r}"
        )
    return kind


def check_tenant_ref(tenant_ref: object) -> str:
    """What the business system calls the tenant, as given. The messages never quote it."""
    if not isinstance(tenant_ref, str) or not TENANT_REF.fullmatch(tenant_ref):
        raise service.Refused(
            f"the tenant_ref must be 1 to {TENANT_REF_CHARS} visible ASCII characters, with no space"
        )
    return tenant_ref


def check_direction(direction: object) -> str:
    return service.check_choice(direction, KEY_DIRECTIONS, "key direction")


def check_key_version(key_version: object) -> int:
    if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
        raise service.Refused(f"a key version is a whole number from 1; got {key_version!r}")
    return key_version


def error_of(answer: client.Answer) -> tuple[str | None, str | None]:
    """The error code a check stores for the client's answer, and 15.3's place; (None, None) when answered."""
    if answer.outcome == client.ANSWERED:
        return None, None
    if answer.manifest_error is not None:
        return MANIFEST_ERROR_PREFIX + answer.manifest_error.code, answer.manifest_error.where
    return _CHECK_ERRORS[answer.outcome], None


def stored_value(text: str) -> dict[str, str]:
    """What the manifest column holds: the text as written, under one key."""
    return {MANIFEST_TEXT: text}


def read_stored(value: object, kind: str, public_id: str) -> tuple[manifests.Manifest, str] | None:
    """The manifest the column holds and its text, read as one fetched is; None for none, or one that cannot be read.

    One that cannot be read is logged as a warning naming the public id only.
    """
    if value is None:
        return None
    text = value.get(MANIFEST_TEXT) if isinstance(value, dict) else None
    read: object = None
    if isinstance(text, str):
        try:
            raw = text.encode("utf-8")
        except UnicodeEncodeError:
            raw = None
        if raw is not None:
            read = manifests.read_manifest(raw, kind)
    if not isinstance(read, manifests.Manifest):
        logger.warning("integration %s: the stored manifest cannot be read, and is taken as none", public_id)
        return None
    return read, text


def _now() -> datetime:
    return datetime.now()


def _sql(moment: datetime | None) -> str | None:
    """A moment as services/clock.py spells it, for a DATETIME(3) column and for config_change."""
    return None if moment is None else moment.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


# --- in the caller's transaction


def _is_demo_instance(connection: Connection) -> bool:
    """Whether the database's own instance record says demo; the process's CHATBOT_ENV is not asked."""
    return db.has_instance_table(connection) and db.recorded_env(connection) == DEMO


def _check_base_url(connection: Connection, base_url: object) -> str:
    return service.check_origin(base_url, "the integration's address", _is_demo_instance(connection))


def _lock_tenant(connection: Connection, slug: str) -> sa.Row:
    row = connection.execute(sa.select(TENANT).where(TENANT.c.slug == slug).with_for_update()).first()
    if row is None:
        raise service.NotFound(f"no tenant has the slug {slug!r}")
    return row


def _integration_of(connection: Connection, tenant: sa.Row, kind: str) -> sa.Row | None:
    return connection.execute(
        sa.select(INTEGRATION)
        .where(INTEGRATION.c.tenant_id == tenant.id, INTEGRATION.c.kind == kind)
        .with_for_update()
    ).first()


def _lock_integration(connection: Connection, slug: str, kind: str) -> tuple[sa.Row, sa.Row]:
    """The tenant and then its integration of `kind`, each FOR UPDATE, in that order."""
    tenant = _lock_tenant(connection, slug)
    row = _integration_of(connection, tenant, kind)
    if row is None:
        raise service.NotFound(f"the tenant {slug!r} has no {kind} integration")
    return tenant, row


def _record(
    connection: Connection, *, actor: str, operation: str, integration_id: int, tenant_id: int,
    changes: dict[str, Any], at: str,
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=f"{INTEGRATION.name}.{operation}",
            target_type=INTEGRATION.name,
            target_id=integration_id,
            changes=changes,
            created_at=at,
        )
    )


def create_integration(
    connection: Connection, *, actor: str, slug: str, kind: str, name: str, base_url: str, tenant_ref: str
) -> Created:
    """A new integration, disabled, with a new public id; refused when the tenant has one of this kind (I-1)."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = check_kind(kind)
    name = service.check_name(name, "integration name", NAME_CHARS)
    tenant_ref = check_tenant_ref(tenant_ref)
    base_url = _check_base_url(connection, base_url)
    tenant = _lock_tenant(connection, slug)
    taken = f"the tenant {slug!r} already has a {kind} integration: a tenant connects one system of each kind"
    if _integration_of(connection, tenant, kind) is not None:
        raise service.AlreadyExists(taken)
    public_id = new_public_id()
    values = {
        "tenant_id": tenant.id,
        "public_id": public_id,
        "kind": kind,
        "name": name,
        "base_url": base_url,
        "tenant_ref": tenant_ref,
        "status": DISABLED,
    }
    at = _sql(_now())
    try:
        integration_id = connection.execute(
            INTEGRATION.insert().values(**values, created_at=at, updated_at=at)
        ).inserted_primary_key[0]
    except sa.exc.IntegrityError as error:
        # Another connection made it after this one's locking read: the unique key says so.
        if error.orig.args[:1] == (service.ER_DUP_ENTRY,) and "uq_integration_tenant_id_kind" in str(error.orig):
            raise service.AlreadyExists(taken) from None
        raise
    _record(
        connection,
        actor=actor,
        operation="create",
        integration_id=integration_id,
        tenant_id=tenant.id,
        changes={column: {"from": None, "to": value} for column, value in values.items()},
        at=at,
    )
    return Created(integration_id, public_id)


def _refuse_moving(connection: Connection, row: sa.Row, whose: str, same_system: bool, now: datetime) -> None:
    """Refused when the address or tenant_ref may not change now (section 15.7); the cards read under a shared lock."""
    if row.status != DISABLED:
        raise service.Refused(
            f"{whose} is {row.status}: its address and tenant_ref change only while it is disabled; disable it first"
        )
    mine = ACTION.c.integration_id == row.id
    waiting = connection.execute(
        sa.select(sa.func.count())
        .select_from(ACTION)
        .where(mine, ACTION.c.status == DRAFT, ACTION.c.expires_at > _sql(now))
        .with_for_update(read=True)
    ).scalar()
    unsettled = connection.execute(
        sa.select(sa.func.count())
        .select_from(ACTION)
        .where(
            mine,
            ACTION.c.status.in_(UNSETTLED),
            ACTION.c.sent_at > _sql(now - timedelta(hours=UNSETTLED_HOURS)),
        )
        .with_for_update(read=True)
    ).scalar()
    if waiting or unsettled:
        raise service.Refused(
            f"{whose} has {waiting} card(s) waiting for a customer and {unsettled} write(s) sent within "
            f"{UNSETTLED_HOURS} hours whose result is not known: sent again to another system, a write would be "
            f"done twice; wait until the cards have expired and the writes are settled or {UNSETTLED_HOURS} hours old"
        )
    if same_system:
        return
    member = connection.execute(
        sa.select(ACTION.c.id).where(mine, ACTION.c.subject.is_not(None)).limit(1).with_for_update(read=True)
    ).first()
    if member is not None:
        raise SameSystemUnsaid(
            f"members have written through {whose}: say that it is still the same system with the same member "
            "numbers (same_system), or a new member could see an old member's requests; a system that is not the "
            "same is connected under a new tenant"
        )


def update_integration(
    connection: Connection,
    *,
    actor: str,
    slug: str,
    kind: str,
    name: str | None = None,
    base_url: str | None = None,
    tenant_ref: str | None = None,
    same_system: bool = False,
) -> service.Outcome:
    """The integration's name, address and tenant_ref, each kept when not given; its kind never changes.

    The name changes any time. A new address or tenant_ref is refused unless
    `_refuse_moving` allows it, and clears the last check, keeping the
    manifest: it has to be fetched again before the integration is enabled.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = check_kind(kind)
    same_system = service.check_flag(same_system, "same_system")
    if name is None and base_url is None and tenant_ref is None:
        raise service.Refused("give a name, an address or a tenant_ref to change")
    values: dict[str, Any] = {}
    if name is not None:
        values["name"] = service.check_name(name, "integration name", NAME_CHARS)
    if tenant_ref is not None:
        values["tenant_ref"] = check_tenant_ref(tenant_ref)
    if base_url is not None:
        values["base_url"] = _check_base_url(connection, base_url)
    _tenant, row = _lock_integration(connection, slug, kind)
    current = row._mapping
    changed = {column: value for column, value in values.items() if current[column] != value}
    if not changed:
        return service.Outcome(row.id, False)
    now = _now()
    changes: dict[str, Any] = {column: {"from": current[column], "to": value} for column, value in changed.items()}
    if "base_url" in changed or "tenant_ref" in changed:
        _refuse_moving(connection, row, f"the {kind} integration of the tenant {slug!r}", same_system, now)
        changed.update(checked_at=None, check_error=None)
        changes["checked_at"] = {"from": _sql(row.checked_at), "to": None}
        changes["check_error"] = {"from": row.check_error, "to": None}
        if same_system:
            changes["same_system"] = True
    at = _sql(now)
    connection.execute(INTEGRATION.update().where(INTEGRATION.c.id == row.id).values(**changed, updated_at=at))
    _record(
        connection,
        actor=actor,
        operation="update",
        integration_id=row.id,
        tenant_id=row.tenant_id,
        changes=changes,
        at=at,
    )
    return service.Outcome(row.id, True)


def _refuse_enabling(connection: Connection, row: sa.Row, whose: str, now: datetime) -> None:
    """Refused, naming each thing missing, unless the integration may be enabled now (15.7)."""
    missing = []
    if read_stored(row.manifest, row.kind, row.public_id) is None:
        missing.append("it has no manifest that can be read: fetch it")
    if row.checked_at is None:
        missing.append(
            "it has not been checked since it was made or its address or tenant_ref changed: fetch the manifest"
        )
    elif row.check_error is not None:
        missing.append(f"its last check failed ({row.check_error}): fetch the manifest again once that is put right")
    elif now - row.checked_at >= timedelta(hours=CHECKED_WITHIN_HOURS):
        missing.append(
            f"its last check was {CHECKED_WITHIN_HOURS} hour(s) ago or more: fetch the manifest again"
        )
    current = set(
        connection.execute(
            sa.select(KEY.c.direction)
            .where(KEY.c.integration_id == row.id, KEY.c.status == CURRENT)
            .with_for_update(read=True)
        ).scalars()
    )
    for direction in KEY_DIRECTIONS:
        if direction not in current:
            missing.append(f"it has no current {direction} key: generate one")
    if missing:
        raise service.Refused(f"{whose} cannot be enabled: " + "; ".join(missing))


def set_integration_status(connection: Connection, *, actor: str, slug: str, kind: str, status: str) -> service.Outcome:
    """The integration enabled, when `_refuse_enabling` allows it, or disabled, which is never refused."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = check_kind(kind)
    status = service.check_choice(status, INTEGRATION_STATUSES, "integration status")
    _tenant, row = _lock_integration(connection, slug, kind)
    if row.status == status:
        return service.Outcome(row.id, False)
    now = _now()
    if status == ACTIVE:
        _refuse_enabling(connection, row, f"the {kind} integration of the tenant {slug!r}", now)
    at = _sql(now)
    connection.execute(INTEGRATION.update().where(INTEGRATION.c.id == row.id).values(status=status, updated_at=at))
    _record(
        connection,
        actor=actor,
        operation="set_status",
        integration_id=row.id,
        tenant_id=row.tenant_id,
        changes={"status": {"from": row.status, "to": status}},
        at=at,
    )
    logger.info("integration %s is %s", row.public_id, status)
    return service.Outcome(row.id, True)


# --- keys


def _lock_keys(connection: Connection, integration_id: int, direction: str) -> list[sa.Row]:
    """Every key of the direction, revoked ones too, read FOR UPDATE; never their ciphertext."""
    return connection.execute(
        sa.select(KEY.c.id, KEY.c.key_version, KEY.c.status)
        .where(KEY.c.integration_id == integration_id, KEY.c.direction == direction)
        .order_by(KEY.c.key_version)
        .with_for_update()
    ).all()


def _live(keys: list[sa.Row]) -> dict[str, sa.Row]:
    """The keys not revoked, by status: at most one of each, as the operations here keep them."""
    return {key.status: key for key in keys if key.status != REVOKED}


def _move(connection: Connection, key: sa.Row, status: str, at: str) -> None:
    values: dict[str, Any] = {"status": status, "updated_at": at}
    if status == REVOKED:
        values["secret_enc"] = None
    connection.execute(KEY.update().where(KEY.c.id == key.id).values(**values))


def _record_keys(
    connection: Connection, actor: str, operation: str, row: sa.Row, direction: str,
    moves: dict[int, tuple[str | None, str]], at: str,
) -> None:
    """One config_change row: which versions went from which status to which, and that a secret changed."""
    changes = {
        "direction": direction,
        "keys": {str(version): {"from": before, "to": after} for version, (before, after) in sorted(moves.items())},
        KEY.c.secret_enc.name: CHANGED,
    }
    _record(
        connection,
        actor=actor,
        operation=operation,
        integration_id=row.id,
        tenant_id=row.tenant_id,
        changes=changes,
        at=at,
    )
    for version, (_before, after) in sorted(moves.items()):
        logger.info("integration %s: %s key %s is %s", row.public_id, direction, version, after)


def _insert_key(connection: Connection, values: dict[str, Any]) -> int:
    try:
        return connection.execute(KEY.insert().values(**values)).inserted_primary_key[0]
    except sa.exc.StatementError as error:
        # Its message would print the parameters, the ciphertext among them.
        error.hide_parameters = True
        raise


def generate_key(connection: Connection, *, actor: str, slug: str, kind: str, direction: str) -> GeneratedKey:
    """A new key for one direction, its plaintext returned once (I-6); how it fits in is 15.7's table."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = check_kind(kind)
    direction = check_direction(direction)
    _tenant, row = _lock_integration(connection, slug, kind)
    keys = _lock_keys(connection, row.id, direction)
    live = _live(keys)
    whose = f"the {kind} integration of the tenant {slug!r}"
    moves: dict[int, tuple[str | None, str]] = {}
    if direction == OUTBOUND:
        if NEXT in live:
            raise service.Refused(
                f"{whose} has a next {OUTBOUND} key already, version {live[NEXT].key_version}: switch to it once "
                "the business system has it, or revoke it, before generating another"
            )
        status = NEXT if CURRENT in live else CURRENT
    else:
        if PREVIOUS in live:
            raise service.Refused(
                f"{whose} has a previous {INBOUND} key still, version {live[PREVIOUS].key_version}: revoke it once "
                "the business system signs with the current one, before generating another"
            )
        status = CURRENT
    version = max((key.key_version for key in keys), default=0) + 1
    plaintext = secrets.token_urlsafe(32)
    sealed = vault.encrypt(plaintext, table=KEY.name, column=KEY.c.secret_enc.name)
    at = _sql(_now())
    if direction == INBOUND and CURRENT in live:
        _move(connection, live[CURRENT], PREVIOUS, at)
        moves[live[CURRENT].key_version] = (CURRENT, PREVIOUS)
    _insert_key(
        connection,
        {
            "integration_id": row.id,
            "direction": direction,
            "key_version": version,
            "secret_enc": sealed,
            "status": status,
            "created_at": at,
            "updated_at": at,
        },
    )
    moves[version] = (None, status)
    _record_keys(connection, actor, "generate_key", row, direction, moves, at)
    alongside = live[CURRENT].key_version if CURRENT in live else None
    return GeneratedKey(row.id, row.public_id, direction, version, status, plaintext, alongside)


def switch_key(connection: Connection, *, actor: str, slug: str, kind: str, direction: str) -> service.Outcome:
    """The next outbound key made current, and the current one revoked at once (I-7)."""
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = check_kind(kind)
    direction = check_direction(direction)
    if direction == INBOUND:
        raise service.Refused(
            f"an {INBOUND} key is not switched to: a new one is current as soon as it is generated, and the old one "
            "is still taken until it is revoked"
        )
    _tenant, row = _lock_integration(connection, slug, kind)
    live = _live(_lock_keys(connection, row.id, direction))
    if NEXT not in live:
        raise service.Refused(
            f"the {kind} integration of the tenant {slug!r} has no next {OUTBOUND} key to switch to: generate one, "
            "and put it in the business system's configuration first"
        )
    at = _sql(_now())
    moves: dict[int, tuple[str | None, str]] = {}
    if CURRENT in live:
        _move(connection, live[CURRENT], REVOKED, at)
        moves[live[CURRENT].key_version] = (CURRENT, REVOKED)
    _move(connection, live[NEXT], CURRENT, at)
    moves[live[NEXT].key_version] = (NEXT, CURRENT)
    _record_keys(connection, actor, "switch_key", row, direction, moves, at)
    return service.Outcome(row.id, True)


def revoke_key(
    connection: Connection, *, actor: str, slug: str, kind: str, direction: str, key_version: int
) -> service.Outcome:
    """The key of this direction and version revoked, its ciphertext cleared, as 15.7's table allows.

    One revoked already is not changed.
    """
    actor = service.check_actor(actor)
    slug = service.check_slug(slug)
    kind = check_kind(kind)
    direction = check_direction(direction)
    key_version = check_key_version(key_version)
    _tenant, row = _lock_integration(connection, slug, kind)
    keys = _lock_keys(connection, row.id, direction)
    whose = f"the {kind} integration of the tenant {slug!r}"
    key = next((key for key in keys if key.key_version == key_version), None)
    if key is None:
        raise service.NotFound(f"{whose} has no {direction} key with the version {key_version}")
    if key.status == REVOKED:
        return service.Outcome(row.id, False)
    live = _live(keys)
    at = _sql(_now())
    moves: dict[int, tuple[str | None, str]] = {key_version: (key.status, REVOKED)}
    if direction == OUTBOUND:
        if key.status != NEXT:
            raise service.Refused(
                f"the {OUTBOUND} key {key_version} of {whose} is the {key.status} one: only the next one can be "
                "revoked. If the current one has leaked, disable the integration, or generate a new one, put it "
                "in the business system and switch to it"
            )
        _move(connection, key, REVOKED, at)
    elif key.status == PREVIOUS:
        _move(connection, key, REVOKED, at)
    else:
        if PREVIOUS not in live:
            raise service.Refused(
                f"the {INBOUND} key {key_version} of {whose} is the only one: a request it signs would no longer "
                "be taken; to stop them, disable the integration"
            )
        _move(connection, key, REVOKED, at)
        _move(connection, live[PREVIOUS], CURRENT, at)
        moves[live[PREVIOUS].key_version] = (PREVIOUS, CURRENT)
    _record_keys(connection, actor, "revoke_key", row, direction, moves, at)
    return service.Outcome(row.id, True)


# --- reading


def _shared(query: sa.Select, lock: bool) -> sa.Select:
    return query.with_for_update(read=True) if lock else query


def _lock_tenant_shared(connection: Connection, tenant_id: int) -> None:
    """The tenant's row under a shared lock, before the integration's, as the lock order has it."""
    connection.execute(sa.select(TENANT.c.id).where(TENANT.c.id == tenant_id).with_for_update(read=True)).one()


def _open(sealed: bytes, public_id: str, direction: str, key_version: int) -> str:
    try:
        return vault.decrypt(bytes(sealed), table=KEY.name, column=KEY.c.secret_enc.name).plaintext
    except vault.VaultError as error:
        raise KeyUnreadable(
            f"the {direction} key {key_version} of the integration {public_id} cannot be opened "
            f"({type(error).__name__}): check the configured keys"
        ) from None


def list_integrations(connection: Connection, slug: str, *, lock: bool = False) -> list[IntegrationView]:
    """The tenant's integrations and, for each key, its direction, version and status; no secret."""
    slug = service.check_slug(slug)
    tenant = connection.execute(_shared(sa.select(TENANT).where(TENANT.c.slug == slug), lock)).first()
    if tenant is None:
        raise service.NotFound(f"no tenant has the slug {slug!r}")
    rows = connection.execute(
        _shared(sa.select(INTEGRATION).where(INTEGRATION.c.tenant_id == tenant.id).order_by(INTEGRATION.c.id), lock)
    ).all()
    keys: dict[int, list[KeyView]] = {row.id: [] for row in rows}
    if rows:
        found = connection.execute(
            _shared(
                sa.select(KEY.c.integration_id, KEY.c.direction, KEY.c.key_version, KEY.c.status)
                .where(KEY.c.integration_id.in_(list(keys)))
                .order_by(KEY.c.integration_id, KEY.c.direction, KEY.c.key_version),
                lock,
            )
        )
        for key in found:
            keys[key.integration_id].append(KeyView(key.direction, key.key_version, key.status))
    return [
        IntegrationView(
            id=row.id,
            public_id=row.public_id,
            kind=row.kind,
            name=row.name,
            base_url=row.base_url,
            tenant_ref=row.tenant_ref,
            status=row.status,
            manifest_at=row.manifest_at,
            checked_at=row.checked_at,
            check_error=row.check_error,
            created_at=row.created_at,
            updated_at=row.updated_at,
            keys=tuple(keys[row.id]),
        )
        for row in rows
    ]


def outbound_key(connection: Connection, integration_id: int, *, lock: bool = False) -> Outbound | None:
    """The address and the current outbound key, read now; None when there is no current one.

    Disabled or not: the manifest is fetched before an integration is enabled.
    With `lock`, the tenant, the integration and the key are read under shared locks, in that order.
    """
    tenant_id = connection.execute(
        sa.select(INTEGRATION.c.tenant_id).where(INTEGRATION.c.id == integration_id)
    ).scalar()
    if tenant_id is None:
        raise service.NotFound(f"no integration has the id {integration_id!r}")
    if lock:
        _lock_tenant_shared(connection, tenant_id)
    row = connection.execute(_shared(sa.select(INTEGRATION).where(INTEGRATION.c.id == integration_id), lock)).one()
    key = connection.execute(
        _shared(
            sa.select(KEY.c.key_version, KEY.c.secret_enc).where(
                KEY.c.integration_id == row.id, KEY.c.direction == OUTBOUND, KEY.c.status == CURRENT
            ),
            lock,
        )
    ).first()
    if key is None:
        return None
    secret = _open(key.secret_enc, row.public_id, OUTBOUND, key.key_version)
    endpoint = client.Endpoint(row.base_url, row.public_id, key.key_version, secret)
    return Outbound(row.id, row.tenant_id, row.kind, row.tenant_ref, row.status, endpoint)


def inbound_key(
    connection: Connection, public_id: object, key_version: object, *, lock: bool = False
) -> InboundKey | None:
    """The key the business system signs with under this public id and version, read now.

    The current and the previous inbound keys are given; None for any other: a
    revoked or unknown version, an outbound key, another integration's, an
    integration disabled, or a public id or version out of form, as a request's
    headers may carry anything. With `lock`, as `outbound_key`.
    """
    if not isinstance(public_id, str) or not PUBLIC_ID.fullmatch(public_id):
        return None
    if isinstance(key_version, bool) or not isinstance(key_version, int) or key_version < 1:
        return None
    tenant_id = connection.execute(
        sa.select(INTEGRATION.c.tenant_id).where(INTEGRATION.c.public_id == public_id)
    ).scalar()
    if tenant_id is None:
        return None
    if lock:
        _lock_tenant_shared(connection, tenant_id)
    row = connection.execute(
        _shared(sa.select(INTEGRATION).where(INTEGRATION.c.public_id == public_id), lock)
    ).first()
    if row is None or row.status != ACTIVE:
        return None
    key = connection.execute(
        _shared(
            sa.select(KEY.c.secret_enc).where(
                KEY.c.integration_id == row.id,
                KEY.c.direction == INBOUND,
                KEY.c.key_version == key_version,
                KEY.c.status.in_((CURRENT, PREVIOUS)),
            ),
            lock,
        )
    ).first()
    if key is None:
        return None
    secret = _open(key.secret_enc, row.public_id, INBOUND, key_version)
    return InboundKey(row.id, row.tenant_id, row.public_id, key_version, secret)


def stored_manifest(connection: Connection, integration_id: int, *, lock: bool = False) -> StoredManifest | None:
    """The integration's last good manifest, read now; None when there is none or it cannot be read.

    With `lock`, the tenant and the integration are read under shared locks, in that order.
    """
    tenant_id = connection.execute(
        sa.select(INTEGRATION.c.tenant_id).where(INTEGRATION.c.id == integration_id)
    ).scalar()
    if tenant_id is None:
        raise service.NotFound(f"no integration has the id {integration_id!r}")
    if lock:
        _lock_tenant_shared(connection, tenant_id)
    row = connection.execute(
        _shared(
            sa.select(
                INTEGRATION.c.kind, INTEGRATION.c.public_id, INTEGRATION.c.manifest, INTEGRATION.c.manifest_at
            ).where(INTEGRATION.c.id == integration_id),
            lock,
        )
    ).one()
    read = read_stored(row.manifest, row.kind, row.public_id)
    if read is None:
        return None
    return StoredManifest(read[0], read[1], row.manifest_at)


# --- fetching the manifest, in transactions of its own


def _error_number(error: Exception) -> int | None:
    args = getattr(getattr(error, "orig", None), "args", ())
    return args[0] if args and isinstance(args[0], int) else None


def _transaction(engine: Engine, work: Callable[[Connection], T]) -> T:
    """`work` in one transaction, committed; the whole of it run again on a deadlock, `DEADLOCK_RETRIES` times.

    `work` starts from nothing each time. Any other error, and the last deadlock, is raised as it is.
    """
    for attempt in range(1 + DEADLOCK_RETRIES):
        try:
            with engine.begin() as connection:
                return work(connection)
        except sa.exc.SQLAlchemyError as error:
            if _error_number(error) == ER_LOCK_DEADLOCK and attempt < DEADLOCK_RETRIES:
                continue
            raise
    raise AssertionError("unreachable")  # pragma: no cover


def _names(manifest: manifests.Manifest) -> list[str]:
    return [capability.name for capability in manifest.capabilities]


def _store_check(connection: Connection, sent: Outbound, answer: client.Answer) -> tuple[Checked, str | None]:
    """What the fetch came to, stored under the locks; and the last check's error, for the log.

    Locks the tenant's row shared, then the integration's FOR UPDATE. Nothing
    is written when the address or the tenant_ref is not the one the request
    was sent with.
    """
    public_id = sent.endpoint.public_id
    code, where = error_of(answer)
    _lock_tenant_shared(connection, sent.tenant_id)
    row = connection.execute(
        sa.select(INTEGRATION).where(INTEGRATION.c.id == sent.integration_id).with_for_update()
    ).one()
    unchanged = (row.base_url, row.tenant_ref) == (sent.endpoint.base_url, sent.tenant_ref)
    nothing = Checked(
        integration_id=row.id,
        public_id=public_id,
        ok=False,
        error_code=code,
        where=where,
        capabilities=None,
        added=None,
        removed=None,
        suspended=(),
        discarded=not unchanged,
    )
    if not unchanged:
        return nothing, row.check_error
    at = _sql(_now())
    if code is not None:
        connection.execute(
            INTEGRATION.update().where(INTEGRATION.c.id == row.id).values(checked_at=at, check_error=code)
        )
        return nothing, row.check_error
    if answer.manifest is None or answer.manifest_text is None:
        raise AssertionError("an answered manifest carries its text")  # pragma: no cover
    before = read_stored(row.manifest, row.kind, row.public_id)
    old = _names(before[0]) if before is not None else []
    new = _names(answer.manifest)
    connection.execute(
        INTEGRATION.update()
        .where(INTEGRATION.c.id == row.id)
        .values(
            manifest=stored_value(answer.manifest_text),
            manifest_at=at,
            checked_at=at,
            check_error=None,
            updated_at=at,
        )
    )
    # Imported here: app.integrations.capabilities is built on this module.
    from app.integrations import capabilities

    suspended = capabilities.suspend_loosened(connection, row, answer.manifest, at)
    checked = Checked(
        integration_id=row.id,
        public_id=public_id,
        ok=True,
        error_code=None,
        where=None,
        capabilities=len(new),
        added=tuple(name for name in new if name not in old),
        removed=tuple(name for name in old if name not in new),
        suspended=suspended,
        discarded=False,
    )
    return checked, row.check_error


def fetch_manifest(
    engine: Engine, integration_id: int, *, transport_factory: client.TransportFactory | None = None
) -> Checked:
    """The integration's manifest fetched now and stored, in three steps, no transaction open while it is out.

    Disabled or not: the manifest is looked at before the integration is
    enabled. Refused, with nothing sent or written, when there is no current
    outbound key. `transport_factory` is the client's, for the tests.
    """
    sent = _transaction(engine, lambda connection: outbound_key(connection, integration_id))
    if sent is None:
        raise service.Refused(
            f"the integration with the id {integration_id!r} has no current {OUTBOUND} key to sign the request "
            "with: generate one, and put it in the business system's configuration first"
        )
    answer = client.fetch_manifest(
        sent.endpoint, sent.kind, seconds_left=FETCH_SECONDS, transport_factory=transport_factory
    )
    checked, last_error = _transaction(engine, lambda connection: _store_check(connection, sent, answer))
    # Logged once committed, so a transaction run again does not log twice.
    if checked.discarded:
        logger.warning(
            "integration %s: its address or the tenant's reference changed while the manifest was fetched; "
            "the result is dropped",
            checked.public_id,
        )
    elif checked.error_code is not None and checked.error_code != last_error:
        logger.error(
            "integration %s: the manifest check failed: %s%s",
            checked.public_id,
            checked.error_code,
            f" at {checked.where}" if checked.where else "",
        )
    elif checked.ok and last_error is not None:
        logger.info("integration %s: the manifest check succeeded again", checked.public_id)
    for name in checked.suspended:
        logger.error(
            "integration %s: the capability %s is looser than when it was opened, and is suspended until it is "
            "opened again",
            checked.public_id,
            name,
        )
    return checked
