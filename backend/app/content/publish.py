"""Publishing the draft, the difference from the version in use, the versions, and restoring one (CHAT-TASK-227).

DESIGN_SELF_SERVICE_CONTENT.md section 15.7, C-7, C-8, C-12, C-15, C-16 and C-18.

- `judge` is the pure rule of whether a draft may be published: every reason
  at once, never only the first, and the notices that do not stop it.
- `publish` and `restore` are a supervisor's changes, each one transaction
  through `manage.change`, then the bot and `bot_content` locked in C-7's
  order. The new version, the bot's configuration, the version in use and the
  config_change row are written together or not at all; a refusal is a
  `manage.Refused` with a fixed reason, or one of the subclasses here, and
  nothing is written. The bot's channels are checked with the function
  `bot import` shares (15.6), told apart by the refusal's kind.
- `changes`, `versions` and `version` are plain reads, a supervisor's alone.

Alcohol's and over-the-counter medicine's switches are only read here
(`opened_kinds`): nothing in this batch opens them. The record says which
version was in use before and after, and for a restore the one restored from:
never a word of the content (C-8). Tobacco or prescription medicine taken out
while building is logged as one warning line, with the tenant's id and how
many, no more.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.content import build
from app.content import document as doc
from app.content import service
from app.tenancy import db as tenancy_db
from app.tenancy import service as tenancy
from app.tenancy.models import CHECK_STATES, OPENABLE_RESTRICTED, RESTORE_SOURCE
from app.workbench import manage, views

logger = logging.getLogger(__name__)

T = TypeVar("T")

TENANT = service.TENANT
BOT = service.BOT
CONTENT = service.CONTENT
VERSION = service.VERSION

WAITING, CHECKING, DONE, UNAVAILABLE = CHECK_STATES
PUBLISH_SOURCE = "publish"
# The newest kept at each publish and restore; the one in use is never deleted (section 5).
KEPT_VERSIONS = 20

# Why a draft may not be published (15.7).
NO_COMPANY_NAME = "no_company_name"
NOTHING_TO_SAY = "nothing_to_say"
TOO_LONG = "too_long"
RESTRICTION_UNSET = "restriction_unset"
RESTRICTION_UNSEEN = "restriction_unseen"
CONFLICTS_OPEN = "conflicts_open"
CONFLICTS_PENDING = "conflicts_pending"
CONFLICTS_UNCHECKED = "conflicts_unchecked"

# What is told, and does not stop publishing.
NO_HOURS = "no_hours"
NO_CONTACT = "no_contact"
NO_PRICE = "no_price"
NOT_OPENED = {doc.ALCOHOL: "alcohol_not_opened", doc.OTC_MEDICINE: "otc_medicine_not_opened"}

# Why publishing or restoring was refused, besides manage's `supervisor_only`
# and the service's `not_page_managed` and `stale_revision`.
NOT_PAGE_MANAGED = service.NOT_PAGE_MANAGED
BOT_DISABLED = "bot_disabled"
STALE_VERSION = "stale_version"
NOT_PUBLISHABLE = "not_publishable"
TOOL_UNAVAILABLE = "tool_unavailable"
WEB_CHAT_TOOLS = "web_chat_tools"
WHATSAPP_CAPABILITIES = "whatsapp_capabilities"
NO_VERSION = "no_version"

# What the difference is of (15.7).
FIRST = "first"
NOT_COMPARABLE = "not_comparable"
COMPARED = "compared"

_ACCOUNT = sa.text(
    "SELECT role, disabled_at, expires_at FROM workbench_account WHERE id = :id AND tenant_id = :tenant_id"
)
# Under `manage.change`'s locks: the operator's row is shared already.
_SHARE_STAFF = sa.text("SELECT platform_staff FROM workbench_account WHERE id = :id FOR SHARE")


# --- what is answered


@dataclass(frozen=True)
class Reason:
    """Why a draft may not be published, or a notice; `items` the ids it is about, where it is about some."""

    code: str
    items: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "items": list(self.items)}


@dataclass(frozen=True)
class Judgement:
    """Every reason the draft may not be published, and every notice."""

    reasons: tuple[Reason, ...]
    notices: tuple[Reason, ...]

    @property
    def publishable(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class StaleVersion(manage.Refused):
    """Another version is in use than the page saw; `live_version` is the one in use (None: never published)."""

    reason: str = STALE_VERSION
    live_version: int | None = None


@dataclass(frozen=True)
class NotPublishable(manage.Refused):
    """The draft may not be published; `reasons` are every `Reason.as_dict()`."""

    reason: str = NOT_PUBLISHABLE
    reasons: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Live:
    """Published or restored: the version in use now, and whether anything was written.

    `notices` are the draft's, for a publish; `blocked` how many tobacco or
    prescription items building took out, which is logged.
    """

    version: int
    changed: bool
    notices: tuple[dict[str, Any], ...] = ()
    blocked: int = 0


@dataclass(frozen=True)
class Changes:
    """The draft against the version in use: `kind` is `first`, `not_comparable` or `compared`.

    Only a comparison has `sections`, `document.diff`'s, and the kinds opened
    and closed since that version.
    """

    kind: str
    live_version: int | None
    sections: dict[str, Any]
    opened: tuple[str, ...] = ()
    closed: tuple[str, ...] = ()


@dataclass(frozen=True)
class VersionSummary:
    """One version on the list: no content and no configuration."""

    version: int
    source: str
    source_version: int | None
    username: str | None
    platform_staff: bool
    created_at: datetime
    conflicts_checked: bool | None
    has_content: bool
    live: bool


@dataclass(frozen=True)
class VersionContent:
    """One version's document; `document` None for one handed over, or restored to that. Never its configuration."""

    version: int
    source: str
    source_version: int | None
    created_at: datetime
    document: dict[str, Any] | None


# --- the rules, without a database


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def opened_kinds(switches: object) -> tuple[str, ...]:
    """The kinds open in `bot_content.restricted_sales`: `open` true and `blocked` false; anything else closed (15.5)."""
    if not isinstance(switches, Mapping):
        return ()
    opened = []
    for kind in OPENABLE_RESTRICTED:
        switch = switches.get(kind)
        if isinstance(switch, Mapping) and switch.get("open") is True and switch.get("blocked") is False:
            opened.append(kind)
    return tuple(opened)


def checked(check_state: str | None, check_revision: int | None, revision: int) -> bool:
    """Whether the conflicts of this revision were checked: what a version's `conflicts_checked` says."""
    return check_state == DONE and check_revision == revision


def judge(
    document: Mapping,
    *,
    revision: int,
    check_state: str | None,
    check_revision: int | None,
    conflicts: object,
    seen: Mapping[str, str] | None,
    opened: Iterable[str],
    unchecked_ok: bool = False,
    found: Mapping[str, Iterable[str]] | None = None,
) -> Judgement:
    """Every reason `document` may not be published, and every notice (15.7).

    `conflicts` are the ones found in the draft and not dealt with: any stops
    it, whatever the check's state. `found` is what the AI took for restricted
    (section 13's task 11b), added to the name list's. `unchecked_ok` counts
    only when the check of this revision could not be made.
    """
    opened = frozenset(opened)
    products = document[doc.PRODUCTS]
    reasons = []
    if not build.company_name(document):
        reasons.append(Reason(NO_COMPANY_NAME))
    if not any(document[section] for section in doc.ITEM_SECTIONS):
        reasons.append(Reason(NOTHING_TO_SAY))
    if doc.too_large_to_publish(document):
        reasons.append(Reason(TOO_LONG))
    unset = doc.unset_products(products)
    if unset:
        reasons.append(Reason(RESTRICTION_UNSET, tuple(unset)))
    unseen = doc.unseen_suspects(products, seen or {}, found)
    if unseen:
        reasons.append(Reason(RESTRICTION_UNSEEN, tuple(unseen)))
    if isinstance(conflicts, list) and conflicts:
        reasons.append(Reason(CONFLICTS_OPEN))
    if check_state in (None, WAITING, CHECKING) or check_revision != revision:
        reasons.append(Reason(CONFLICTS_PENDING))
    elif check_state == UNAVAILABLE and not unchecked_ok:
        reasons.append(Reason(CONFLICTS_UNCHECKED))

    notices = []
    hours = document[doc.HOURS]
    if not hours.get("regular") and not hours.get("holidays"):
        notices.append(Reason(NO_HOURS))
    company = document[doc.COMPANY]
    if not company.get("phone") and not company.get("email"):
        notices.append(Reason(NO_CONTACT))
    unpriced = [product["id"] for product in products if not product.get("price")]
    if unpriced:
        notices.append(Reason(NO_PRICE, tuple(unpriced)))
    for kind, code in NOT_OPENED.items():
        closed = [product["id"] for product in products if product.get("restricted") == kind]
        if closed and kind not in opened:
            notices.append(Reason(code, tuple(closed)))
    return Judgement(tuple(reasons), tuple(notices))


def same_as_live(draft: Mapping, opened: Iterable[str], content: Mapping | None, live_opened: object) -> bool:
    """Whether publishing `draft` under `opened` would change nothing of the version in use (15.7, step 2).

    `content` is that version's document; one without (handed over, or
    restored to that) is always different. Sources and order are not compared.
    """
    if content is None:
        return False
    before = frozenset(live_opened) if isinstance(live_opened, list) else frozenset()
    return not doc.diff(content, draft) and before == frozenset(opened)


def _in_order(kinds: Iterable[str]) -> tuple[str, ...]:
    kinds = frozenset(kinds)
    return tuple(kind for kind in OPENABLE_RESTRICTED if kind in kinds)


def compare(draft: Mapping, opened: Iterable[str], live_version: int | None, content: Mapping | None,
            live_opened: object) -> Changes:
    """The draft against the version in use: the first when none is, not comparable when that one has no document."""
    if live_version is None:
        return Changes(FIRST, None, {})
    if content is None:
        return Changes(NOT_COMPARABLE, live_version, {})
    now = frozenset(opened)
    before = frozenset(live_opened) if isinstance(live_opened, list) else frozenset()
    return Changes(COMPARED, live_version, doc.diff(content, draft), _in_order(now - before), _in_order(before - now))


# --- in the database


def _lock(connection: Connection, tenant_id: int) -> tuple[sa.Row, sa.Row | None, sa.Row] | manage.Refused:
    """The tenant (shared by `manage.change` already), then the bot and `bot_content` locked (C-7).

    The bot's key is read plainly first: it is never changed, and handing over
    takes the settings row `manage.change` holds.
    """
    found = connection.execute(sa.select(CONTENT.c.bot_key).where(CONTENT.c.tenant_id == tenant_id)).first()
    if found is None:
        return manage.Refused(NOT_PAGE_MANAGED)
    tenant = connection.execute(sa.select(TENANT).where(TENANT.c.id == tenant_id)).one()
    bot = connection.execute(
        sa.select(BOT).where(BOT.c.tenant_id == tenant_id, BOT.c.bot_key == found.bot_key).with_for_update()
    ).first()
    content = connection.execute(
        sa.select(CONTENT).where(CONTENT.c.tenant_id == tenant_id).with_for_update()
    ).one()
    if content.managed_by != service.PAGE:
        return manage.Refused(NOT_PAGE_MANAGED)
    if bot is not None and bot.status != tenancy.ACTIVE:
        return manage.Refused(BOT_DISABLED)
    return tenant, bot, content


def _share_version(connection: Connection, tenant_id: int, version: int | None) -> sa.Row | None:
    if version is None:
        return None
    return connection.execute(
        sa.select(VERSION).where(VERSION.c.tenant_id == tenant_id, VERSION.c.version == version)
        .with_for_update(read=True)
    ).first()


def _checked_config(connection: Connection, tenant: sa.Row, bot: sa.Row | None, bot_key: str,
                    config: Any) -> dict[str, Any] | manage.Refused:
    """The configuration as stored, once the instance has its tools and the bot's channels take it (C-12)."""
    env = tenancy_db.recorded_env(connection) if tenancy_db.has_instance_table(connection) else None
    if env is None:
        return manage.Refused(TOOL_UNAVAILABLE)
    try:
        _, stored = tenancy.check_bot_tools(config, env)
    except tenancy.Refused:
        return manage.Refused(TOOL_UNAVAILABLE)
    try:
        tenancy.check_bot_channels(connection, tenant, bot, bot_key, stored)
    except tenancy.WebChatToolsRefused:
        return manage.Refused(WEB_CHAT_TOOLS)
    except tenancy.WhatsAppCapabilitiesRefused:
        return manage.Refused(WHATSAPP_CAPABILITIES)
    return stored


def _prune(connection: Connection, tenant_id: int, live: int) -> None:
    """All but the newest `KEPT_VERSIONS` deleted; the one in use never."""
    kept = connection.execute(
        sa.select(VERSION.c.version).where(VERSION.c.tenant_id == tenant_id)
        .order_by(VERSION.c.version.desc()).limit(KEPT_VERSIONS)
    ).scalars().all()
    connection.execute(
        VERSION.delete().where(
            VERSION.c.tenant_id == tenant_id, VERSION.c.version.not_in(kept), VERSION.c.version != live
        )
    )


def _go_live(
    connection: Connection,
    supervisor: manage.Supervisor,
    *,
    bot: sa.Row | None,
    content: sa.Row,
    stored: dict[str, Any],
    opened: tuple[str, ...],
    values: dict[str, Any],
    action: str,
    recorded: dict[str, Any],
    now: datetime,
) -> int:
    """The tenant's next version written, the bot's configuration set (the bot made if not there), and recorded."""
    tenant_id = supervisor.tenant_id
    latest = connection.execute(
        sa.select(sa.func.max(VERSION.c.version)).where(VERSION.c.tenant_id == tenant_id).with_for_update(read=True)
    ).scalar()
    number = (latest or 0) + 1
    staff = bool(connection.execute(_SHARE_STAFF, {"id": supervisor.account_id}).scalar_one())
    connection.execute(
        VERSION.insert().values(
            tenant_id=tenant_id,
            version=number,
            config=stored,
            username=supervisor.username,
            platform_staff=staff,
            opened=list(opened),
            created_at=now,
            **values,
        )
    )
    if bot is None:
        connection.execute(
            BOT.insert().values(tenant_id=tenant_id, bot_key=content.bot_key, config=stored, status=tenancy.ACTIVE,
                                created_at=now, updated_at=now)
        )
    else:
        connection.execute(BOT.update().where(BOT.c.id == bot.id).values(config=stored, updated_at=now))
    connection.execute(CONTENT.update().where(CONTENT.c.id == content.id).values(live_version=number, updated_at=now))
    manage.record(
        connection,
        supervisor,
        action=action,
        target_type=CONTENT.name,
        target_id=content.id,
        changes={"live_version": {"from": content.live_version, "to": number}, **recorded},
        now=now,
    )
    _prune(connection, tenant_id, number)
    return number


def _log_blocked(viewer: views.Viewer, done: object) -> None:
    if isinstance(done, Live) and done.changed and done.blocked:
        logger.warning("content of tenant %s: %s tobacco or prescription item(s) taken out while building",
                       viewer.tenant_id, done.blocked)


def publish(
    viewer: views.Viewer,
    *,
    revision: int,
    live_version: int | None,
    unchecked_ok: bool = False,
    now: datetime,
) -> Live | manage.Refused:
    """The draft at `revision` published over `live_version`, the one the page saw in use (15.7).

    Refused, with nothing written: `supervisor_only`; `not_page_managed`;
    `bot_disabled`; `stale_revision`, with the draft's revision; `stale_version`,
    with the version in use; `not_publishable`, with every reason;
    `tool_unavailable`, `web_chat_tools`, `whatsapp_capabilities`. The same as
    the version in use -- the document as 15.2 compares it, and the kinds open
    -- succeeds and writes nothing.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    if not _whole(revision) or revision < 0:
        raise ValueError("the revision must be a whole number from 0")
    if live_version is not None and (not _whole(live_version) or live_version < 1):
        raise ValueError("the version in use must be a whole number from 1, or None")
    if not isinstance(unchecked_ok, bool):
        raise TypeError("unchecked_ok must be True or False")

    def work(connection: Connection, supervisor: manage.Supervisor) -> Live | manage.Refused:
        locked = _lock(connection, supervisor.tenant_id)
        if isinstance(locked, manage.Refused):
            return locked
        tenant, bot, content = locked
        if content.revision != revision:
            return service.StaleRevision(revision=content.revision)
        if content.live_version != live_version:
            return StaleVersion(live_version=content.live_version)
        opened = opened_kinds(content.restricted_sales)
        live = _share_version(connection, tenant.id, content.live_version)
        if live is not None and same_as_live(content.draft, opened, live.content, live.opened):
            return Live(live.version, False)
        judgement = judge(
            content.draft,
            revision=content.revision,
            check_state=content.check_state,
            check_revision=content.check_revision,
            conflicts=content.conflicts,
            seen=content.seen,
            opened=opened,
            unchecked_ok=unchecked_ok,
        )
        if not judgement.publishable:
            return NotPublishable(reasons=tuple(reason.as_dict() for reason in judgement.reasons))
        built = build.build(content.bot_key, content.draft, None if bot is None else bot.config, opened)
        stored = _checked_config(connection, tenant, bot, content.bot_key, built.config)
        if isinstance(stored, manage.Refused):
            return stored
        number = _go_live(
            connection,
            supervisor,
            bot=bot,
            content=content,
            stored=stored,
            opened=opened,
            values={
                "content": content.draft,
                "source": PUBLISH_SOURCE,
                "source_version": None,
                "template_version": build.TEMPLATE_VERSION,
                "conflicts_checked": checked(content.check_state, content.check_revision, content.revision),
            },
            action=f"{CONTENT.name}.publish",
            recorded={},
            now=now,
        )
        return Live(number, True, tuple(notice.as_dict() for notice in judgement.notices), built.blocked)

    done = manage.change("publish the content", viewer, now=now, work=work)
    _log_blocked(viewer, done)
    return done


def restore(viewer: views.Viewer, *, version: int, live_version: int | None, now: datetime) -> Live | manage.Refused:
    """The tenant's `version` made live again as a new version, over `live_version` the page saw (15.7, C-18).

    Refused, with nothing written: `supervisor_only`; `not_page_managed`;
    `bot_disabled`; `stale_version`; `no_version`; `tool_unavailable`,
    `web_chat_tools`, `whatsapp_capabilities`. The version in use succeeds and
    writes nothing. The draft is not touched, nor judged publishable. The
    version's document is filtered again under the switches as they are now;
    one without keeps the context data it had.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    if not _whole(version) or version < 1:
        raise ValueError("the version must be a whole number from 1")
    if live_version is not None and (not _whole(live_version) or live_version < 1):
        raise ValueError("the version in use must be a whole number from 1, or None")

    def work(connection: Connection, supervisor: manage.Supervisor) -> Live | manage.Refused:
        locked = _lock(connection, supervisor.tenant_id)
        if isinstance(locked, manage.Refused):
            return locked
        tenant, bot, content = locked
        if content.live_version != live_version:
            return StaleVersion(live_version=content.live_version)
        target = _share_version(connection, tenant.id, version)
        if target is None:
            return manage.Refused(NO_VERSION)
        if target.version == content.live_version:
            return Live(target.version, False)
        opened = opened_kinds(content.restricted_sales)
        # A version is kept only of a bot that is there; should it be gone, the one kept stands in for it.
        current = target.config if bot is None else bot.config
        built = build.restore(target.content, target.config, current, opened)
        stored = _checked_config(connection, tenant, bot, content.bot_key, built.config)
        if isinstance(stored, manage.Refused):
            return stored
        number = _go_live(
            connection,
            supervisor,
            bot=bot,
            content=content,
            stored=stored,
            opened=opened,
            values={
                "content": target.content,
                "source": RESTORE_SOURCE,
                "source_version": target.version,
                "template_version": target.template_version,
                "conflicts_checked": target.conflicts_checked,
            },
            action=f"{CONTENT.name}.restore",
            recorded={"restored_from": target.version},
            now=now,
        )
        return Live(number, True, (), built.blocked)

    done = manage.change("restore a content version", viewer, now=now, work=work)
    _log_blocked(viewer, done)
    return done


# --- reading, for the page


def _read(what: str, viewer: views.Viewer, now: datetime,
          work: Callable[[Connection, sa.Row], T]) -> T | manage.Refused:
    """`work` given the tenant's `bot_content`, for a supervisor alone, when the content is on the page."""
    viewer = views.check_viewer(viewer)
    now = _moment(now)

    def run(connection: Connection) -> T | manage.Refused:
        account = connection.execute(
            _ACCOUNT, {"id": viewer.account_id, "tenant_id": viewer.tenant_id}
        ).mappings().first()
        if not manage.supervising(account, now):
            return manage.Refused(manage.SUPERVISOR_ONLY)
        row = connection.execute(sa.select(CONTENT).where(CONTENT.c.tenant_id == viewer.tenant_id)).first()
        if row is None or row.managed_by != service.PAGE:
            return manage.Refused(NOT_PAGE_MANAGED)
        return work(connection, row)

    return manage.read(what, run)


def _version_row(connection: Connection, tenant_id: int, version: int) -> sa.Row | None:
    return connection.execute(
        sa.select(VERSION).where(VERSION.c.tenant_id == tenant_id, VERSION.c.version == version)
    ).first()


def changes(viewer: views.Viewer, *, now: datetime) -> Changes | manage.Refused:
    """The draft against the version in use, the kinds opened and closed included (15.7)."""

    def work(connection: Connection, row: sa.Row) -> Changes:
        live = None if row.live_version is None else _version_row(connection, row.tenant_id, row.live_version)
        opened = opened_kinds(row.restricted_sales)
        if live is None:
            return compare(row.draft, opened, None, None, None)
        return compare(row.draft, opened, live.version, live.content, live.opened)

    return _read("read the content changes", viewer, now, work)


def versions(viewer: views.Viewer, *, now: datetime) -> tuple[VersionSummary, ...] | manage.Refused:
    """The tenant's versions, the newest first, without their content or configuration."""

    def work(connection: Connection, row: sa.Row) -> tuple[VersionSummary, ...]:
        listed = connection.execute(
            sa.select(
                VERSION.c.version, VERSION.c.source, VERSION.c.source_version, VERSION.c.username,
                VERSION.c.platform_staff, VERSION.c.created_at, VERSION.c.conflicts_checked,
                VERSION.c.content.is_not(sa.null()).label("has_content"),
            )
            .where(VERSION.c.tenant_id == row.tenant_id)
            .order_by(VERSION.c.version.desc())
        ).all()
        return tuple(
            VersionSummary(
                version=item.version,
                source=item.source,
                source_version=item.source_version,
                username=item.username,
                platform_staff=bool(item.platform_staff),
                created_at=item.created_at,
                conflicts_checked=None if item.conflicts_checked is None else bool(item.conflicts_checked),
                has_content=bool(item.has_content),
                live=item.version == row.live_version,
            )
            for item in listed
        )

    return _read("list the content versions", viewer, now, work)


def version(viewer: views.Viewer, number: int, *, now: datetime) -> VersionContent | manage.Refused:
    """One of the tenant's versions with its document (`no_version` when it has none such); never its configuration."""
    if not _whole(number) or number < 1:
        raise ValueError("the version must be a whole number from 1")

    def work(connection: Connection, row: sa.Row) -> VersionContent | manage.Refused:
        found = _version_row(connection, row.tenant_id, number)
        if found is None:
            return manage.Refused(NO_VERSION)
        return VersionContent(found.version, found.source, found.source_version, found.created_at, found.content)

    return _read("read a content version", viewer, now, work)
