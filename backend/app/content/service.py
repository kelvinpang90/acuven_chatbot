"""Handing a bot's content to the page, taking it back, and the draft (CHAT-TASK-226).

DESIGN_SELF_SERVICE_CONTENT.md section 15.6, C-3, C-6 to C-9 and C-11.

- `enable` and `disable` are for the operator commands (section 13's task 7),
  written as the tenant services' writes are: given the caller's connection,
  the actor and the tenant, run in the caller's transaction, neither
  committing nor rolling back, and refused with `app.tenancy.service.Refused`
  before anything is written. Their locks are in C-7's order -- the tenant's
  settings row exclusive, the tenant's row shared, the bot, then
  `bot_content` -- the tenant's row never exclusive, so a login and a
  handover do not wait on each other the other way round.
- `read_draft` and `save_section` are for the page: a supervisor's alone,
  judged by `manage.supervising` in the same transaction. Saving goes through
  `manage.change`, then locks `bot_content`. A refusal is a `manage.Refused`,
  or one of the subclasses here carrying what the page needs.

Handing over and taking back each write one config_change row, of who
manages the content and the version in use, from and to, and never a word of
the content (C-8). Saving writes none. The log says the tenant's id, the
section and the revision alone: no content, no company name, no file name.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.bots import registry
from app.content import document as doc
from app.services.clock import sql_timestamp
from app.tenancy import service as tenancy
from app.tenancy.models import (
    CHECK_UNAVAILABLE,
    CONTENT_MANAGERS,
    HANDOVER_SOURCE,
    Bot,
    BotContent,
    BotContentVersion,
    ConfigChange,
    Tenant,
)
from app.workbench import manage, operations, views

logger = logging.getLogger(__name__)

TENANT = Tenant.__table__
BOT = Bot.__table__
CONTENT = BotContent.__table__
VERSION = BotContentVersion.__table__
CONFIG_CHANGE = ConfigChange.__table__

PAGE, COMMAND = CONTENT_MANAGERS
# The one tool a bot managed on the page must have, and keeps (15.6, Kelvin 2026-12-31).
HUMAN_HELP = "request_human_help"
# Until the conflict check is built (section 13's task 11b), every saved revision is this (15.1).
NOT_BUILT = "not_built"

# Why the page's request was refused, besides manage's `supervisor_only`.
NOT_PAGE_MANAGED = "not_page_managed"
STALE_REVISION = "stale_revision"
INVALID_CONTENT = "invalid_content"
DRAFT_TOO_LARGE = "draft_too_large"
# The field a product seen in the pop-up is named by, in a problem.
RESTRICTION_SEEN = "restriction_seen"

_ACCOUNT = sa.text(
    "SELECT role, disabled_at, expires_at FROM workbench_account WHERE id = :id AND tenant_id = :tenant_id"
)
# Under `manage.change`'s locks: the operator's row is shared already.
_SHARE_STAFF = sa.text("SELECT platform_staff FROM workbench_account WHERE id = :id FOR SHARE")


@dataclass(frozen=True)
class StaleRevision(manage.Refused):
    """The draft is at another revision than the page's; `revision` is the one it is at (C-6)."""

    reason: str = STALE_REVISION
    revision: int = 0


@dataclass(frozen=True)
class ContentRefused(manage.Refused):
    """The section is refused whole; `problems` are `document.Problem.as_dict()`s, without a word of the content."""

    reason: str = INVALID_CONTENT
    problems: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class DraftTooLarge(manage.Refused):
    """The whole draft would be more than `document.DRAFT_LIMIT_BYTES`; `size_bytes` is how much (15.2)."""

    reason: str = DRAFT_TOO_LARGE
    size_bytes: int = 0


@dataclass(frozen=True)
class Draft:
    """The draft as the page reads it."""

    document: dict[str, Any]
    revision: int
    live_version: int | None
    draft_by: str | None
    draft_by_staff: bool | None
    draft_at: datetime | None
    check_state: str | None
    check_reason: str | None
    checked_at: datetime | None
    seen: dict[str, str]


@dataclass(frozen=True)
class Saved:
    """A section saved: the draft's revision now, and whether anything changed."""

    revision: int
    changed: bool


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


def has_human_help(config: object) -> bool:
    """Whether a stored bot configuration declares `request_human_help`."""
    tools = config.get("tools") if isinstance(config, dict) else None
    return isinstance(tools, list) and HUMAN_HELP in tools


def kept_seen(seen: object, products: list[dict[str, Any]], looked_at: int | None) -> dict[str, str]:
    """What was seen, of the products still there, and the one seen in the pop-up now (from 1) as it is now."""
    ids = {product["id"] for product in products}
    kept = {key: value for key, value in (seen or {}).items() if key in ids} if isinstance(seen, dict) else {}
    if looked_at is not None:
        product = products[looked_at - 1]
        kept[product["id"]] = doc.fingerprint(product)
    return kept


# --- handing over and taking back, for the commands


def _record(connection: Connection, *, actor: str, action: str, tenant_id: int, target_id: int,
            changes: dict[str, Any], at: str) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=action,
            target_type=CONTENT.name,
            target_id=target_id,
            changes=changes,
            created_at=at,
        )
    )


def _lock(connection: Connection, slug: str) -> sa.Row:
    """The tenant's settings row exclusive and then the tenant's row shared (C-7); the tenant's row.

    The tenant is found by a plain read first: a tenant's id never changes.
    Refused when it has no settings row: no workbench account, so no supervisor.
    """
    tenant_id = connection.execute(sa.select(TENANT.c.id).where(TENANT.c.slug == slug)).scalar()
    if tenant_id is None:
        raise tenancy.NotFound(f"no tenant has the slug {slug!r}")
    if operations.lock(connection, tenant_id=tenant_id) is None:
        raise tenancy.Refused(
            f"the tenant {slug!r} has no assignment settings row, so no workbench account: "
            "its content cannot be managed on the page"
        )
    return connection.execute(sa.select(TENANT).where(TENANT.c.id == tenant_id).with_for_update(read=True)).one()


def _lock_content(connection: Connection, tenant_id: int) -> sa.Row | None:
    return connection.execute(sa.select(CONTENT).where(CONTENT.c.tenant_id == tenant_id).with_for_update()).first()


def _share_version(connection: Connection, tenant_id: int, version: int) -> sa.Row | None:
    return connection.execute(
        sa.select(VERSION.c.config)
        .where(VERSION.c.tenant_id == tenant_id, VERSION.c.version == version)
        .with_for_update(read=True)
    ).first()


def _hand_over(connection: Connection, tenant_id: int, config: dict[str, Any], at: str) -> int:
    """The bot's configuration now, kept as the tenant's next version, a handover's: no content (section 5)."""
    latest = connection.execute(
        sa.select(sa.func.max(VERSION.c.version)).where(VERSION.c.tenant_id == tenant_id).with_for_update(read=True)
    ).scalar()
    version = (latest or 0) + 1
    connection.execute(
        VERSION.insert().values(
            tenant_id=tenant_id,
            version=version,
            content=None,
            config=config,
            source=HANDOVER_SOURCE,
            source_version=None,
            template_version=None,
            username=None,
            platform_staff=True,
            conflicts_checked=None,
            opened=[],
            created_at=at,
        )
    )
    return version


def enable(connection: Connection, *, actor: str, slug: str, bot_key: str) -> tenancy.Outcome:
    """The tenant's bot `bot_key` handed to the page (15.6); the Outcome's id is the `bot_content` row's.

    The same bot already on the page changes nothing, whatever its status.
    Refused: the tenant not active, without a settings row, or the industry
    demo tenant (C-11); the bot disabled, or without `request_human_help`;
    the tenant's content of another bot. The first time the draft is empty at
    revision 0; a bot already there has its configuration kept as a handover
    version, which is then the one in use; one not there yet has none. Handed
    over again after being taken back, the draft stays as it was, and a
    handover version is kept only when the bot is there and either no version
    is in use or its configuration is not that version's.
    """
    actor = tenancy.check_actor(actor)
    slug = tenancy.check_slug(slug)
    bot_key = tenancy.check_bot_key(bot_key)
    tenant = _lock(connection, slug)
    bot = connection.execute(
        sa.select(BOT.c.id, BOT.c.status, BOT.c.config)
        .where(BOT.c.tenant_id == tenant.id, BOT.c.bot_key == bot_key)
        .with_for_update(read=True)
    ).first()
    content = _lock_content(connection, tenant.id)
    if content is not None and content.managed_by == PAGE and content.bot_key == bot_key:
        return tenancy.Outcome(content.id, False)
    if tenant.status != tenancy.ACTIVE:
        raise tenancy.Refused(f"the tenant {slug!r} is {tenant.status}: only an active tenant's content goes to the page")
    if slug == registry.demo_tenant():
        raise tenancy.Refused(
            f"the tenant {slug!r} is the industry demo tenant, whose bots each seed import replaces: "
            "make another tenant for the page"
        )
    if bot is not None and bot.status != tenancy.ACTIVE:
        raise tenancy.Refused(f"the bot {bot_key!r} of the tenant {slug!r} is {bot.status}: enable it first")
    if bot is not None and not has_human_help(bot.config):
        raise tenancy.Refused(
            f"the bot {bot_key!r} of the tenant {slug!r} does not declare {HUMAN_HELP}, which a bot on the page "
            "must have and cannot be given there: import it with the tool first"
        )
    if content is not None and content.bot_key != bot_key:
        raise tenancy.Refused(
            f"the tenant {slug!r} has its content for the bot {content.bot_key!r}, not {bot_key!r}"
        )

    at = sql_timestamp()
    before_live = None if content is None else content.live_version
    live = before_live
    if bot is not None:
        kept = None if before_live is None else _share_version(connection, tenant.id, before_live)
        if kept is None or kept.config != bot.config:
            live = _hand_over(connection, tenant.id, bot.config, at)
    if content is None:
        content_id = connection.execute(
            CONTENT.insert().values(
                tenant_id=tenant.id,
                bot_key=bot_key,
                managed_by=PAGE,
                draft=doc.empty_document(),
                revision=0,
                live_version=live,
                created_at=at,
                updated_at=at,
            )
        ).inserted_primary_key[0]
        before_manager = None
    else:
        content_id = content.id
        before_manager = content.managed_by
        connection.execute(
            CONTENT.update().where(CONTENT.c.id == content_id).values(managed_by=PAGE, live_version=live, updated_at=at)
        )
    changes = {"managed_by": {"from": before_manager, "to": PAGE}}
    if live != before_live:
        changes["live_version"] = {"from": before_live, "to": live}
    _record(connection, actor=actor, action=f"{CONTENT.name}.enable", tenant_id=tenant.id, target_id=content_id,
            changes=changes, at=at)
    return tenancy.Outcome(content_id, True)


def disable(connection: Connection, *, actor: str, slug: str) -> tenancy.Outcome:
    """The tenant's content taken back to the commands (15.6): only who manages it changes.

    The draft, the versions and the bot stay as they are. Already the
    commands' changes nothing; never handed to the page is refused.
    """
    actor = tenancy.check_actor(actor)
    slug = tenancy.check_slug(slug)
    tenant_id = connection.execute(sa.select(TENANT.c.id).where(TENANT.c.slug == slug)).scalar()
    if tenant_id is None:
        raise tenancy.NotFound(f"no tenant has the slug {slug!r}")
    # A tenant without a settings row never had its content handed over.
    content = None
    if operations.lock(connection, tenant_id=tenant_id) is not None:
        connection.execute(sa.select(TENANT.c.id).where(TENANT.c.id == tenant_id).with_for_update(read=True))
        content = _lock_content(connection, tenant_id)
    if content is None:
        raise tenancy.Refused(f"the content of the tenant {slug!r} was never handed to the page")
    if content.managed_by == COMMAND:
        return tenancy.Outcome(content.id, False)
    at = sql_timestamp()
    connection.execute(CONTENT.update().where(CONTENT.c.id == content.id).values(managed_by=COMMAND, updated_at=at))
    _record(connection, actor=actor, action=f"{CONTENT.name}.disable", tenant_id=tenant_id, target_id=content.id,
            changes={"managed_by": {"from": PAGE, "to": COMMAND}}, at=at)
    return tenancy.Outcome(content.id, True)


# --- the draft, for the page


def _page_content(row: Any) -> bool:
    return row is not None and row.managed_by == PAGE


def _draft(row: Any) -> Draft:
    return Draft(
        document=row.draft,
        revision=row.revision,
        live_version=row.live_version,
        draft_by=row.draft_by,
        draft_by_staff=None if row.draft_by_staff is None else bool(row.draft_by_staff),
        draft_at=row.draft_at,
        check_state=row.check_state,
        check_reason=row.check_reason,
        checked_at=row.checked_at,
        seen=dict(row.seen or {}),
    )


def read_draft(viewer: views.Viewer, *, now: datetime) -> Draft | manage.Refused:
    """The tenant's draft, for a supervisor alone (`supervisor_only`); `not_page_managed` when it is not on the page."""
    viewer = views.check_viewer(viewer)
    now = _moment(now)

    def work(connection: Connection) -> Draft | manage.Refused:
        account = connection.execute(
            _ACCOUNT, {"id": viewer.account_id, "tenant_id": viewer.tenant_id}
        ).mappings().first()
        if not manage.supervising(account, now):
            return manage.Refused(manage.SUPERVISOR_ONLY)
        row = connection.execute(sa.select(CONTENT).where(CONTENT.c.tenant_id == viewer.tenant_id)).first()
        if not _page_content(row):
            return manage.Refused(NOT_PAGE_MANAGED)
        return _draft(row)

    return manage.read("read the content draft", work)


def save_section(
    viewer: views.Viewer,
    *,
    revision: int,
    section: str,
    content: object,
    seen: int | None = None,
    now: datetime,
) -> Saved | manage.Refused:
    """One section of the draft replaced whole (15.6, C-6); `seen` the product looked at in the pop-up, from 1.

    Refused, with nothing written: `supervisor_only`; `not_page_managed`;
    `stale_revision`, with the revision the draft is at; `invalid_content`,
    with every problem (a `seen` past the products, or given for another
    section, is `bad_value`); `draft_too_large`, with how large. The very same
    draft and seen products succeed and change nothing. Otherwise the revision
    goes up by one, who and when are written, the check is `unavailable`
    (`not_built`, 15.1), and what was seen is kept only of the products still
    there. No config_change row (C-8). `section` must be one of the
    document's: the endpoint answers any other as not found.
    """
    viewer = views.check_viewer(viewer)
    now = _moment(now)
    if section not in doc.SECTIONS:
        raise ValueError("no such section")
    if not _whole(revision) or revision < 0:
        raise ValueError("the revision must be a whole number from 0")
    bad_seen = ContentRefused(problems=(doc.Problem(doc.BAD_VALUE, section, None, RESTRICTION_SEEN).as_dict(),))
    if seen is not None and (section != doc.PRODUCTS or not _whole(seen) or seen < 1):
        return bad_seen

    def work(connection: Connection, supervisor: manage.Supervisor) -> Saved | manage.Refused:
        row = _lock_content(connection, supervisor.tenant_id)
        if not _page_content(row):
            return manage.Refused(NOT_PAGE_MANAGED)
        if row.revision != revision:
            return StaleRevision(revision=row.revision)
        try:
            after = doc.replace_section(row.draft, section, content, username=supervisor.username)
        except doc.InvalidContent as invalid:
            return ContentRefused(problems=tuple(problem.as_dict() for problem in invalid.problems))
        if seen is not None and seen > len(after[doc.PRODUCTS]):
            return bad_seen
        size = doc.size_bytes(after)
        if size > doc.DRAFT_LIMIT_BYTES:
            return DraftTooLarge(size_bytes=size)
        kept = kept_seen(row.seen, after[doc.PRODUCTS], seen)
        if after == row.draft and kept == dict(row.seen or {}):
            return Saved(row.revision, False)
        staff = bool(connection.execute(_SHARE_STAFF, {"id": supervisor.account_id}).scalar_one())
        saved = row.revision + 1
        connection.execute(
            CONTENT.update()
            .where(CONTENT.c.id == row.id)
            .values(
                draft=after,
                revision=saved,
                draft_by=supervisor.username,
                draft_by_staff=staff,
                draft_at=now,
                check_state=CHECK_UNAVAILABLE,
                check_revision=saved,
                check_reason=NOT_BUILT,
                checked_at=now,
                seen=kept or None,
                updated_at=now,
            )
        )
        return Saved(saved, True)

    done = manage.change("save a content section", viewer, now=now, work=work)
    if isinstance(done, Saved) and done.changed:
        logger.info("content draft of tenant %s: section %s saved at revision %s", viewer.tenant_id, section,
                    done.revision)
    return done
