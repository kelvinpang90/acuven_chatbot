"""The daily cleanup: what is past its retention, deleted once a day (CHAT-TASK-088, 135, 136, 137, 149, 160).

DESIGN_WORKBENCH.md 0.5 sections 3, 7.3 (每天一次的清理) and 12 (保留期清理),
D-22 and W-16; DESIGN_RETENTION.md 1.0 sections 3 to 5 for 8 and 9 below;
DESIGN_FULL_RECORD.md 4.4 for the originals of 9 and for 12 to 14.
services/handover.py's background loop calls `run_daily` as
the third part of every round, after the workbench's; no thread of its own.

When: from 04:00 in the container's local time, on a day the instance record's
`daily_cleanup_on` is empty or before. A conditional UPDATE then writes today
there and commits, and only the process whose UPDATE changed the row goes on:
two processes at once clean once. Before 04:00 nothing is read; after, a day
already done costs one plain read. A cleanup stopped half-way is not started
again the same day: what it left is deleted the next, on purpose.

What, each "now less how long it is kept", only what is earlier than that:

1. `LOGIN_ATTEMPTS`: `workbench_login_attempt` by `occurred_at`, 90 days.
2. `SESSIONS`: `workbench_session` by the earlier of `expires_at` and
   `revoked_at`, 30 days.
3. `READ_NOTICES`: `workbench_notice` read, by `read_at`, 30 days.
4. `OUTBOUND`: `agent_outbound` by `created_at`, 30 days, whatever its status.
5. `EVENTS`: `assignment_event` by `created_at` and the tenant's
   `retention_months` -- but not those of the round a conversation is in
   now, when its `state` is not `ai` (a lapsed round nobody ended included):
   choosing a colleague reads them.
6. `UNREAD_NOTICES`: `workbench_notice` not read, by `created_at` and the
   tenant's `retention_months`.
7. `CONVERSATIONS`: `customer_conversation` rows with the AI whose
   `updated_at`, and `last_message_at` when it is set, are both before the
   tenant's retention. Not by the message alone: a conversation nobody wrote
   to for a year, claimed and handed back yesterday, would go today with the
   records just written. On a channel whose handover is not the workbench a
   message does not move the row, so its rows go as well when their time
   comes, on purpose: the retention holds for them too (D-22), and a customer
   who writes again gets a new row, without the colleague before.
   Never a row whose `crm_pushed` is set (CHAT-TASK-101, DESIGN_CRM_LINK
   section 15 rule 5, a change to D-22): the mark and the conversation's id
   are on it, and telling the CRM before its messages go needs them
   (DESIGN_RETENTION.md section 6), so it stays, past its retention or not:
   on the demo for good (K-1), on production with its messages (9). It is
   left out of the read, so it never counts towards `SEGMENTS` nor holds up
   the rows that do go, and checked again under the locks, for one marked in
   between. Its records of 4 to 6 go by their own conditions as any other's.

On the production instance alone, by the database's own instance record
(`chatbot_instance.env`, R-1) and never the environment, then:

8. `TOOL_CALLS`: `tool_calls` by `created_at` and the tenant's
   `retention_months`.
9. `MESSAGES`: `chat_messages` the same way, WhatsApp's and `web`'s, the
   operator's own chat page -- but never the web chat's, `channel` `webchat`
   (CHAT-TASK-160): the window on a tenant's website keeps its conversations
   for good, not by the retention (DESIGN_WEB_CHAT.md K-3, 4.3), without a
   tenant too. Nor those of a conversation whose row (by `channel_id` and
   `customer_ref`) has `crm_pushed` set (R-4). Production is not linked to the
   CRM and should have none; a message without a row, a channel or a
   customer goes as one not pushed. They are left out of the read, as in 7,
   and counted apart afterwards: more than none is one line of error with the
   count alone, not a failure of 9. Not counted on a day 9 failed or the
   time ran out.
   Each batch's originals (`message_media`, CHAT-TASK-149) are deleted first,
   by media_cleanup.py, then the messages, their `message_media` rows going
   with them by the foreign key. A message whose file could not be deleted is
   kept, and the day's next reads go on after it so it holds up none: tomorrow
   tries it again. More than none is a failure of 9, with the count,
   and the pushed are counted all the same. A file gone and its message not
   (the transaction failed, say) is a 404 until the next day deletes the
   message, accepted; so is one marked pushed between the read and its file,
   production being linked to no CRM. A pushed conversation's messages keep
   their originals. A message without one goes as before.
10. `COEXISTENCE_FILES` (CHAT-TASK-136): the coexistence sync files on disk,
   {COEXISTENCE_DIR}/{the instance record's env}/{channel id}/, those
   channels/coexistence_files.py deletes for tasks/cleanup_coexistence.py,
   and no other: of a file named by a day before the date of its channel's
   tenant's cutoff. Every channel's id and tenant read once, disabled
   channels and tenants not active included. Symbolic links, names it does
   not recognise and the directories of channels the database does not have
   are left and counted: more than none is one line of warning with the
   count alone. No directory is no files. A file not deleted is one line of
   error with the channel's id, the file's name and the error's type, and a
   directory not read one with the channel's id and the type; the rest go
   on, and 10 has failed. Counted: the files deleted.
11. `CONFIG_CHANGES` (CHAT-TASK-137): `config_change` by `created_at` and the
   tenant's `retention_months` (SCHEMA_PHASE0.md section 3.6, Q-16), the whole
   row, whatever the action or the actor: one may carry a number, one added to
   a whitelist say. Gone, a change past its retention no longer says who made
   it, as decided. Never a row without a tenant, however old: those are the
   Meta Apps' and the re-encryptions' records, of no tenant, with no retention
   to follow and no customer's number in them.

Then, after all of those, the originals (CHAT-TASK-149), by media_cleanup.py,
whatever MEDIA_STORE_ENABLED says:

12. `MEDIA_EXPIRED`, on the demo alone, by its instance record as for 8 to 11
   (not done on production, nor when the record is not read, and then
   failed): `message_media` rows `stored` and made, as the message came,
   before now less 90 days (K-3): the file deleted, then the row `expired`;
   the message stays, and so does its conversation's `updated_at`. A file not
   deleted keeps its row `stored`, out of the day's next reads; more than none
   is a failure, with the count. Counted: the rows.
13. `MEDIA_GIVEN_UP`, on both: rows `pending` and made before now less 6 days,
   `failed`, each in a transaction of its own that moves its conversation's
   `updated_at` on to the moment it is done, as message_media.py does: with
   the switch off no thread does it, and the page would say it is being
   fetched for good. One being downloaded is marked too, and marked `stored`
   again when the download is done. Counted: the rows.
14. `MEDIA_FILES`, on both: under this instance's directory of
   message_media.py's, the files of ours last modified before now less a day
   whose row is not there or is neither `pending` nor `stored` -- what a
   conversation deleted by hand (N-4) leaves -- and its downloads' temporary
   files as old, row or none. Rows asked 500 names at a time; a batch not
   asked has none deleted. Other names and symbolic links are left and
   counted. No MEDIA_DIR is no files. Counted: the files.

A file already not there is deleted, for 9's and for 12 to 14.

A row of 8 or 9 without a tenant is kept `DEFAULT_MONTHS`, the tenants'
default; only `tenant_id IS NULL` is, so a tenant whose cutoff falls before the
year 1 still has nothing deleted. One of 11 without a tenant is never deleted.
On any other instance -- the demo -- 8 to 11 are not done, not counted and not
named in the log line (K-1); the instance record read in error has them
failed, and 12 with them, and the seven, 13 and 14 done all the same.

A tenant's retention is cleanup_coexistence.py's `cutoff`: today,
`retention_months` calendar months back, the month's last day when it is
shorter, from that day's midnight. A tenant whose cutoff falls before the
year 1 has nothing of 5 to 11 deleted; the tenants' retention not read, none
of 5 to 11 is done.

How: 1 to 6, 8, 9 and 11 each read the ids with a plain read, at most `BATCH`,
and delete them by id in a short transaction of their own
(`operations.transaction`, the whole of it again on a deadlock), the same
condition in the DELETE once more; at most `BATCHES` a day each, the rest
left to the next day and said in the log. 1 to 6 and 11 read the smallest ids
first; 11 has no index of its own: rows are added only by the operator's
commands and the supervisors' settings, few enough to read whole once a day.
8 and 9 read the earliest first, by `created_at` and then id, and only
those before the latest of the tenants' cutoffs and the default's, so
`idx_created` finds them without reading the whole table. 9 reads each batch
after the batch before's last row, by its `created_at` and then its id, not
from the earliest again: the web chat's messages, kept for good, would pile
up in front of every read; the day's first still steps over them. 7 is read as 1 to
6 are, and each row deleted in a transaction of its own, at most `SEGMENTS` a day: the locks
in CHAT-TASK-049's order (`operations.lock`: the tenant's settings row, the
tenant's row shared, the conversation's exclusive; a tenant without settings
row has nothing locked by it, and then the tenant's row and the
conversation's alone), the condition checked again on the row as locked,
then the `assignment_event`, `workbench_notice` and `agent_outbound` rows
that point at it, then the row. Those three go by the conversation's index,
as bulk.py's `_LOCK_ON_CHANNEL` says why: on a small table the optimiser
would scan the primary key for a DELETE by conversation, locking every row,
and a single-table DELETE takes no FORCE INDEX -- so a locking read through
the index picks the ids, and the DELETE goes by them.

10 has no ceiling of its own: it deletes file by file, after the rows of 1 to 9
and before those of 11. 12 and 13 read the smallest ids first, after the
batch before's last, at most `BATCH` and `BATCHES` a day as 1 to 6, the
condition again in the UPDATE; 12 changes a batch in one transaction, 13 a
row. 14 has no ceiling of its own either, and goes last.

The whole of it takes at most `SECONDS` by the monotonic clock, looked at
before each batch, each row of 7 and 13 and each file of 10 and 14; then it stops, and the rest is the next
day's. The loop's timers wait meanwhile: every due moment is on its row, and
none is missed. A kind that fails, or a row of 7, is one line in the log, and
the rest goes on. At the end, one line: how many of each were deleted, and on
production the originals deleted with 9's messages, which were not finished,
which failed -- counts, ids and the errors' types, never a customer's number
nor a customer's file name. A kind not done on this instance is not named.

Never deleted here: `model_usage`, not a row and not a column, the customer's
number included (K-2); `chat_messages` and `tool_calls` on any instance but
production, and the web chat's `chat_messages` on production too; `config_change` on any instance but production, and a row of it
without a tenant on production too; accounts, groups, categories, settings,
templates; the coexistence sync files on any instance but production
(tasks/cleanup_coexistence.py deletes the demo's when it is run); an
original on production but with its message. Not here
either: the demo's reset. The caller gives the moment; the monotonic clock is
the only one read here. Moments are naive datetimes in the container's local time, cut
to the millisecond as DATETIME(3) keeps them.
"""
from __future__ import annotations

import calendar
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection, Engine

from app.channels import coexistence_files
from app.config import settings
from app.services import audit
from app.tenancy import db as tenancy_db
from app.workbench import media_cleanup, operations

logger = logging.getLogger(__name__)

# The hour of the day from which it is done (7.3).
HOUR = 4

# How long each is kept (section 3, D-22).
LOGIN_KEPT = timedelta(days=90)
SESSION_KEPT = timedelta(days=30)
READ_NOTICE_KEPT = timedelta(days=30)
OUTBOUND_KEPT = timedelta(days=30)

# The ceilings of one day's cleanup.
BATCH = 500
BATCHES = 20
SEGMENTS = 2000
SECONDS = 30.0

# The kinds, in the order they are done, as the result and the log line name them.
LOGIN_ATTEMPTS = "login_attempts"
SESSIONS = "sessions"
READ_NOTICES = "read_notices"
OUTBOUND = "outbound"
EVENTS = "events"
UNREAD_NOTICES = "unread_notices"
CONVERSATIONS = "conversations"
KINDS = (LOGIN_ATTEMPTS, SESSIONS, READ_NOTICES, OUTBOUND, EVENTS, UNREAD_NOTICES, CONVERSATIONS)
# Those kept by the tenant's retention_months.
BY_TENANT = (EVENTS, UNREAD_NOTICES, CONVERSATIONS)
# 8 and 9, after the seven, on the production instance alone (DESIGN_RETENTION.md R-1).
TOOL_CALLS = "tool_calls"
MESSAGES = "messages"
AUDIT = (TOOL_CALLS, MESSAGES)
# 10, after them, on the production instance alone too (CHAT-TASK-136).
COEXISTENCE_FILES = "coexistence_files"
# 11, the last, on the production instance alone too (CHAT-TASK-137).
CONFIG_CHANGES = "config_changes"
PRODUCTION_ONLY = (*AUDIT, COEXISTENCE_FILES, CONFIG_CHANGES)
PRODUCTION = "production"
# 12 to 14, the originals', after all of those (CHAT-TASK-149): 12 on the demo alone, 13 and 14 on both.
MEDIA_EXPIRED = "media_expired"
MEDIA_GIVEN_UP = "media_given_up"
MEDIA_FILES = "media_files"
DEMO_ONLY = (MEDIA_EXPIRED,)
EVERY_INSTANCE = (MEDIA_GIVEN_UP, MEDIA_FILES)
DEMO = "demo"
# How long a row of 8 or 9 without a tenant is kept: app/tenancy/service.py's
# DEFAULT_RETENTION_MONTHS, copied rather than imported as `tenant_cutoff` is (the tests keep the two equal).
DEFAULT_MONTHS = 12

AI = "ai"

_DONE_ON = sa.text("SELECT daily_cleanup_on FROM chatbot_instance WHERE singleton = 1")
_CLAIM = sa.text(
    "UPDATE chatbot_instance SET daily_cleanup_on = :today"
    " WHERE singleton = 1 AND (daily_cleanup_on IS NULL OR daily_cleanup_on < :today)"
)
_RETENTION = sa.text("SELECT id, retention_months FROM tenant ORDER BY id")
# Every channel, whatever its status or its tenant's.
_CHANNELS = sa.text("SELECT id, tenant_id FROM channel ORDER BY id")

# The conversations' rows that may be due, after `:after`, smallest first: a plain read. Never one pushed to the CRM.
_CANDIDATES = (
    "SELECT id, tenant_id FROM customer_conversation WHERE state = 'ai' AND crm_pushed = 0 AND updated_at < {cutoff}"
    " AND (last_message_at IS NULL OR last_message_at < {cutoff}) AND id > :after ORDER BY id LIMIT :limit"
)
_SHARE_TENANT = sa.text("SELECT id FROM tenant WHERE id = :id FOR SHARE")
_LOCK_CONVERSATION = sa.text("SELECT * FROM customer_conversation WHERE id = :id FOR UPDATE")
# What points at a conversation's row, each by the conversation's index, so only its own rows are locked.
_ATTACHED = tuple(
    (
        sa.text(
            f"SELECT id FROM {table} FORCE INDEX ({index}) WHERE customer_conversation_id = :id ORDER BY id FOR UPDATE"
        ),
        sa.text(f"DELETE FROM {table} WHERE id IN :ids").bindparams(sa.bindparam("ids", expanding=True)),
    )
    for table, index in (
        ("assignment_event", "idx_assignment_event_customer_conversation_id_round_no"),
        ("workbench_notice", "idx_workbench_notice_customer_conversation_id"),
        ("agent_outbound", "uq_agent_outbound_customer_conversation_id_idempotency_key"),
    )
)
_DELETE_CONVERSATION = sa.text("DELETE FROM customer_conversation WHERE id = :id")
# A message's conversation pushed to the CRM; none without a channel or a customer, as `=` matches no NULL.
_PUSHED = (
    "EXISTS (SELECT 1 FROM customer_conversation c WHERE c.channel_id = chat_messages.channel_id"
    " AND c.customer_ref = chat_messages.customer_ref AND c.crm_pushed <> 0)"
)
# 9's: never the web chat's, kept for good (DESIGN_WEB_CHAT.md K-3); `channel` is never NULL.
_NOT_WEBCHAT = "chat_messages.channel <> :webchat"
# 9's next batch, after the batch before's last row by `created_at` and then id; `>=` first, for `idx_created`.
_ONWARD = (
    "{table}.created_at >= CAST(:after_at AS DATETIME(3))"
    " AND ({table}.created_at > CAST(:after_at AS DATETIME(3)) OR {table}.id > :after_id)"
)


def _moment(at: object) -> datetime:
    """`at` cut to the millisecond, as DATETIME(3) keeps it."""
    if not isinstance(at, datetime):
        raise TypeError("the moment must be a datetime")
    if at.tzinfo is not None:
        raise ValueError("moments are the container's local time, without a timezone")
    return at.replace(microsecond=at.microsecond // 1000 * 1000)


# -- the rules, without a database ----------------------------------------------------------


def due(now: datetime, done_on: date | None) -> bool:
    """Whether the cleanup is to be done at `now`: from 04:00, on a day it was not done yet."""
    return now.hour >= HOUR and (done_on is None or done_on < now.date())


def tenant_cutoff(today: date, months: int) -> datetime | None:
    """The midnight before which a tenant's records go: `months` calendar months before `today`.

    tasks/cleanup_coexistence.py's `cutoff`, copied rather than imported
    because the service imports nothing of app.tasks (the tests keep the two
    equal): the same day of the month, or the month's last day when it is
    shorter; None when that is before the year 1, and then nothing of the
    tenant's goes.
    """
    index = today.year * 12 + today.month - 1 - months
    year, month = divmod(index, 12)
    if year < 1:
        return None
    month += 1
    return datetime(year, month, min(today.day, calendar.monthrange(year, month)[1]))


def tenant_cutoffs(today: date, retention: Iterable[tuple[int, int]]) -> dict[int, datetime]:
    """Each tenant's cutoff by its id, from (id, retention_months); those with none left out."""
    cutoffs = {}
    for tenant_id, months in retention:
        cutoff = tenant_cutoff(today, months)
        if cutoff is not None:
            cutoffs[tenant_id] = cutoff
    return cutoffs


def conversation_expired(row: Mapping[str, Any], cutoff: datetime) -> bool:
    """A conversation's row to delete: with the AI, not pushed, `updated_at` and a set `last_message_at` before `cutoff`."""
    if row["state"] != AI or row["crm_pushed"] or row["updated_at"] >= cutoff:
        return False
    return row["last_message_at"] is None or row["last_message_at"] < cutoff


# -- the result -------------------------------------------------------------------------------


@dataclass
class Cleanup:
    """What one day's cleanup came to.

    `deleted`: the rows of each kind, by its name, and the files of 10 and
    14, 8 to 11 there only on production and 12 only on the demo; `attached`: the
    `assignment_event`, `workbench_notice` and `agent_outbound` rows deleted
    with the conversations', counted there and not in their own kinds;
    `message_files`: the originals deleted with 9's messages, None but on
    production; `messages_kept`: 9's messages kept for their original not deleted.
    `unfinished`: the kinds with rows left for the next day, in order;
    `failed`: the kinds that raised, with the error's type, or that left files
    they could not delete, with the count; `failed_conversations`:
    the ids of the rows of `CONVERSATIONS` that did. `out_of_time`: stopped at
    `SECONDS`.
    """

    deleted: dict[str, int] = field(default_factory=lambda: dict.fromkeys(KINDS, 0))
    attached: int = 0
    message_files: int | None = None
    messages_kept: int = 0
    unfinished: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    failed_conversations: list[int] = field(default_factory=list)
    out_of_time: bool = False

    def line(self) -> str:
        """The log line: counts, kinds, ids and the errors' types only."""
        deleted = ", ".join(f"{kind} {count}" for kind, count in self.deleted.items())
        files = "" if self.message_files is None else f" and {self.message_files} originals with the messages"
        unfinished = ", ".join(self.unfinished) or "none"
        if self.out_of_time:
            unfinished += f" (stopped at {SECONDS:g} seconds)"
        failed = ", ".join(f"{kind} ({error})" for kind, error in self.failed.items()) or "none"
        if self.failed_conversations:
            ids = ", ".join(str(conversation_id) for conversation_id in self.failed_conversations)
            failed += f"; conversations {ids}"
        return (
            f"the daily cleanup deleted {deleted}, and {self.attached} records with the conversations{files};"
            f" left for tomorrow: {unfinished}; failed: {failed}"
        )


def _not_deleted(count: int) -> str | None:
    """What a kind that left files it could not delete has failed with."""
    return f"{count} originals not deleted" if count else None


def _fail(report: Cleanup, name: str, *reasons: str | None) -> None:
    """`name` failed with `reasons` too, after what it failed with already; nothing when there are none."""
    reasons = tuple(reason for reason in (report.failed.get(name), *reasons) if reason)
    if reasons:
        report.failed[name] = ", ".join(reasons)


# -- the kinds kept a fixed time, and by the tenant's records ---------------------------------


@dataclass(frozen=True)
class _Kind:
    """One kind of 1 to 6, 8, 9 or 11: its table, the condition its rows go by with its values, the read's order."""

    name: str
    table: str
    where: str
    params: dict[str, Any]
    order: str = "id"
    # 9's: each batch's originals deleted first (CHAT-TASK-149).
    files: bool = False
    # 9's: each batch read after the batch before's last row, by `order` (CHAT-TASK-160).
    onward: bool = False


def _by_tenant(column: str, cutoffs: Mapping[int, datetime]) -> tuple[str, dict[str, Any]]:
    """The SQL of `column`'s row's tenant's cutoff and its values: NULL, so nothing, for a tenant without one."""
    if not cutoffs:
        return "NULL", {}
    whens = []
    params: dict[str, Any] = {}
    for index, (tenant_id, cutoff) in enumerate(sorted(cutoffs.items())):
        whens.append(f"WHEN :tenant_{index} THEN CAST(:cutoff_{index} AS DATETIME(3))")
        params[f"tenant_{index}"] = tenant_id
        params[f"cutoff_{index}"] = cutoff
    return f"CASE {column} {' '.join(whens)} END", params


def _kinds(now: datetime, cutoffs: Mapping[int, datetime] | None) -> list[_Kind]:
    """1 to 6 at `now`; without 5 and 6 when the tenants' retention could not be read (`cutoffs` None)."""
    kinds = [
        _Kind(LOGIN_ATTEMPTS, "workbench_login_attempt", "occurred_at < :cutoff", {"cutoff": now - LOGIN_KEPT}),
        _Kind(
            SESSIONS,
            "workbench_session",
            "(expires_at < :cutoff OR revoked_at < :cutoff)",
            {"cutoff": now - SESSION_KEPT},
        ),
        _Kind(READ_NOTICES, "workbench_notice", "read_at < :cutoff", {"cutoff": now - READ_NOTICE_KEPT}),
        _Kind(OUTBOUND, "agent_outbound", "created_at < :cutoff", {"cutoff": now - OUTBOUND_KEPT}),
    ]
    if cutoffs is None:
        return kinds
    cutoff, params = _by_tenant("tenant_id", cutoffs)
    kinds.append(
        _Kind(
            EVENTS,
            "assignment_event",
            f"created_at < {cutoff} AND NOT EXISTS (SELECT 1 FROM customer_conversation c"
            " WHERE c.id = assignment_event.customer_conversation_id AND c.state <> 'ai'"
            " AND c.round_no = assignment_event.round_no)",
            params,
        )
    )
    kinds.append(_Kind(UNREAD_NOTICES, "workbench_notice", f"read_at IS NULL AND created_at < {cutoff}", params))
    return kinds


def _audit_due(table: str, today: date, cutoffs: Mapping[int, datetime]) -> tuple[str, dict[str, Any]] | None:
    """The SQL of `table`'s rows past their tenant's cutoff, or the default's without a tenant; None: nothing can be.

    Led by the latest of the cutoffs, for `idx_created`. The default only for
    `tenant_id IS NULL`, never as the CASE's ELSE: a tenant without a cutoff
    has nothing deleted.
    """
    by_tenant, params = _by_tenant(f"{table}.tenant_id", cutoffs)
    lines = list(cutoffs.values())
    where = f"{table}.created_at < {by_tenant}"
    default = tenant_cutoff(today, DEFAULT_MONTHS)
    if default is not None:
        where += f" OR ({table}.tenant_id IS NULL AND {table}.created_at < :default_cutoff)"
        params["default_cutoff"] = default
        lines.append(default)
    if not lines:
        return None
    params["latest"] = max(lines)
    return f"{table}.created_at < :latest AND ({where})", params


def _audit_kinds(today: date, cutoffs: Mapping[int, datetime]) -> list[_Kind]:
    """8 and 9 on `today`, earliest first; 9 without the web chat's nor the CRM's pushed, with its originals, onward."""
    kinds = []
    more = {TOOL_CALLS: "", MESSAGES: f" AND {_NOT_WEBCHAT} AND NOT {_PUSHED}"}
    for name, table in ((TOOL_CALLS, "tool_calls"), (MESSAGES, "chat_messages")):
        due_rows = _audit_due(table, today, cutoffs)
        if due_rows is not None:
            where, params = due_rows
            messages = name == MESSAGES
            if messages:
                params["webchat"] = audit.WEBCHAT
            kinds.append(
                _Kind(name, table, where + more[name], params, order="created_at, id", files=messages, onward=messages)
            )
    return kinds


def _config_change_kind(cutoffs: Mapping[int, datetime]) -> _Kind:
    """11: `config_change` past its tenant's cutoff; never a row without a tenant, nor of a tenant without a cutoff."""
    cutoff, params = _by_tenant("tenant_id", cutoffs)
    return _Kind(CONFIG_CHANGES, "config_change", f"tenant_id IS NOT NULL AND created_at < {cutoff}", params)


def _pushed_left(engine: Engine, today: date, cutoffs: Mapping[int, datetime]) -> None:
    """The due messages 9 kept for their conversation pushed to the CRM, counted: more than none is a line of error."""
    due_rows = _audit_due("chat_messages", today, cutoffs)
    if due_rows is None:
        return
    where, params = due_rows
    count_them = sa.text(f"SELECT COUNT(*) FROM chat_messages WHERE {where} AND {_PUSHED}")
    with engine.connect() as connection:
        count = connection.execute(count_them, params).scalar()
    if count:
        logger.error(
            "the daily cleanup kept %s due messages of conversations pushed to the CRM; telling the CRM first"
            " (DESIGN_RETENTION.md section 6) is to be done before they can go",
            count,
        )


def _delete_batch(connection: Connection, statement: sa.TextClause, params: dict[str, Any]) -> int:
    return connection.execute(statement, params).rowcount


def _read(kind: _Kind, onward: bool = False) -> sa.TextClause:
    """The plain read of a kind's next batch of ids, and of 9's `created_at`; `onward`: after `:after_at`, `:after_id`."""
    columns = f"id, {kind.table}.created_at" if kind.onward else "id"
    if not onward:
        return sa.text(f"SELECT {columns} FROM {kind.table} WHERE {kind.where} ORDER BY {kind.order} LIMIT :limit")
    after = _ONWARD.format(table=kind.table)
    return sa.text(
        f"SELECT {columns} FROM {kind.table} WHERE ({kind.where}) AND {after} ORDER BY {kind.order} LIMIT :limit"
    )


def _message_files(engine: Engine, ids: list[int], report: Cleanup) -> list[int]:
    """The originals of a batch of 9's deleted; the messages to delete, those whose original was."""
    deleted, kept = media_cleanup.message_files(engine, ids)
    report.message_files = (report.message_files or 0) + deleted
    if not kept:
        return ids
    report.messages_kept += len(kept)
    return [message_id for message_id in ids if message_id not in kept]


def _sweep(engine: Engine, kind: _Kind, report: Cleanup, out_of_time: Callable[[], bool]) -> None:
    """One kind of 1 to 6, 8, 9 or 11, batch by batch, as far as its ceilings let it."""
    delete = sa.text(f"DELETE FROM {kind.table} WHERE id IN :ids AND ({kind.where})").bindparams(
        sa.bindparam("ids", expanding=True)
    )
    # 9's: the batch before's last row, its `created_at` and its id; what it kept is behind it, read no more today.
    last: tuple[datetime, int] | None = None
    # One read more than the batches: whether anything is left once they are spent.
    for batch in range(BATCHES + 1):
        if out_of_time():
            report.unfinished.append(kind.name)
            return
        params = {**kind.params, "limit": BATCH}
        if last is not None:
            params["after_at"], params["after_id"] = last
        with engine.connect() as connection:
            rows = connection.execute(_read(kind, last is not None), params).all()
        if not rows:
            return
        if batch == BATCHES:
            report.unfinished.append(kind.name)
            return
        ids = [row[0] for row in rows]
        if kind.onward:
            last = (rows[-1][1], rows[-1][0])
        if kind.files:
            ids = _message_files(engine, ids, report)
            if not ids:
                continue
        deleted = operations.transaction(engine, partial(_delete_batch, statement=delete, params={**kind.params, "ids": ids}))
        report.deleted[kind.name] += deleted


# -- the conversations' rows ------------------------------------------------------------------


def _delete_conversation(connection: Connection, *, conversation_id: int, tenant_id: int, cutoff: datetime) -> int | None:
    """The row and what points at it, when it is still due under the locks; how many of the rest. None: kept."""
    locked = operations.lock(connection, tenant_id=tenant_id, conversation_ids=(conversation_id,))
    if locked is None:
        connection.execute(_SHARE_TENANT, {"id": tenant_id}).first()
        row = connection.execute(_LOCK_CONVERSATION, {"id": conversation_id}).mappings().first()
        if row is not None and row["tenant_id"] != tenant_id:
            row = None
    else:
        row = locked.conversations.get(conversation_id)
    if row is None or not conversation_expired(row, cutoff):
        return None
    attached = 0
    for select, delete in _ATTACHED:
        ids = list(connection.execute(select, {"id": conversation_id}).scalars())
        if ids:
            attached += connection.execute(delete, {"ids": ids}).rowcount
    connection.execute(_DELETE_CONVERSATION, {"id": conversation_id})
    return attached


def _conversations(
    engine: Engine, cutoffs: Mapping[int, datetime], report: Cleanup, out_of_time: Callable[[], bool]
) -> None:
    """7: the rows that may be due read in batches, each then deleted in its own transaction; at most `SEGMENTS`."""
    if not cutoffs:
        return
    cutoff_sql, params = _by_tenant("tenant_id", cutoffs)
    read = sa.text(_CANDIDATES.format(cutoff=cutoff_sql))
    after = 0
    segments = 0
    while True:
        if out_of_time():
            report.unfinished.append(CONVERSATIONS)
            return
        with engine.connect() as connection:
            rows = connection.execute(read, {**params, "after": after, "limit": BATCH}).all()
        if not rows:
            return
        for conversation_id, tenant_id in rows:
            if segments == SEGMENTS or out_of_time():
                report.unfinished.append(CONVERSATIONS)
                return
            segments += 1
            try:
                attached = operations.transaction(
                    engine,
                    partial(
                        _delete_conversation,
                        conversation_id=conversation_id,
                        tenant_id=tenant_id,
                        cutoff=cutoffs[tenant_id],
                    ),
                )
            except Exception as error:  # the next row all the same; this one is tried again tomorrow
                logger.error(
                    "the daily cleanup could not delete conversation %s (%s); the rest go on",
                    conversation_id,
                    type(error).__name__,
                )
                report.failed_conversations.append(conversation_id)
                continue
            if attached is not None:
                report.deleted[CONVERSATIONS] += 1
                report.attached += attached
        after = rows[-1][0]


# -- the coexistence sync files (CHAT-TASK-136) -------------------------------------------------


def _channels(engine: Engine) -> dict[str, int]:
    """Every channel's tenant by the channel's id, as its directory is named."""
    with engine.connect() as connection:
        return {str(channel_id): tenant_id for channel_id, tenant_id in connection.execute(_CHANNELS)}


def _file_not_deleted(report: Cleanup, channel: str, name: str, error: OSError) -> None:
    logger.error(
        "the daily cleanup could not delete the coexistence file %s/%s (%s); the rest go on",
        channel,
        name,
        type(error).__name__,
    )
    report.failed.setdefault(COEXISTENCE_FILES, type(error).__name__)


def _coexistence_files(
    engine: Engine, env: str, cutoffs: Mapping[int, datetime], report: Cleanup, out_of_time: Callable[[], bool]
) -> None:
    """10: each channel's files before the date of its tenant's cutoff, in `env`'s directory, file by file."""
    channels = _channels(engine)
    instance_dir = Path(settings.coexistence_dir) / env
    counts = coexistence_files.Counts()
    try:
        for channel, directory in coexistence_files.channel_dirs(instance_dir, channels, counts):
            cutoff = cutoffs.get(channels[channel])
            try:
                finished = coexistence_files.clean_channel(
                    directory,
                    None if cutoff is None else cutoff.date(),
                    counts,
                    failed=partial(_file_not_deleted, report, channel),
                    stop=out_of_time,
                )
            except OSError as error:  # the next channel all the same; this one is tried again tomorrow
                logger.error(
                    "the daily cleanup could not read the coexistence files of channel %s (%s); the rest go on",
                    channel,
                    type(error).__name__,
                )
                report.failed.setdefault(COEXISTENCE_FILES, type(error).__name__)
                continue
            if not finished:
                report.unfinished.append(COEXISTENCE_FILES)
                return
    finally:
        report.deleted[COEXISTENCE_FILES] = counts.deleted
        if counts.untouched:
            logger.warning(
                "the daily cleanup left %s coexistence entries untouched: symbolic links, names that are not a sync"
                " file or not a channel of this database; python -m app.tasks.cleanup_coexistence counts them too",
                counts.untouched,
            )


# -- the day's cleanup ------------------------------------------------------------------------


def _retention(engine: Engine, today: date) -> dict[int, datetime]:
    with engine.connect() as connection:
        return tenant_cutoffs(today, connection.execute(_RETENTION).all())


def _instance(engine: Engine) -> str | None:
    """The database's own instance record's `env`, never the environment's (R-1)."""
    with engine.connect() as connection:
        return tenancy_db.recorded_env(connection)


def clean(engine: Engine, *, now: datetime, monotonic: Callable[[], float] = time.monotonic) -> Cleanup:
    """The seven kinds at `now`, in order, then on production 8 to 11, on the demo 12, and 13 and 14, within `SECONDS`.

    Nothing is raised. Not claimed: `run_daily` claims.
    """
    now = _moment(now)
    report = Cleanup()
    deadline = monotonic() + SECONDS

    def out_of_time() -> bool:
        if monotonic() >= deadline:
            report.out_of_time = True
        return report.out_of_time

    # Before the first kind, whatever the time: on any instance but production 8 to 11 are not so much as
    # named, and on any but the demo 12.
    try:
        instance = _instance(engine)
    except Exception as error:  # the seven, 13 and 14 all the same
        logger.error(
            "the daily cleanup could not read the instance record (%s); %s are left for tomorrow, and %s",
            type(error).__name__,
            ", ".join(PRODUCTION_ONLY),
            ", ".join(DEMO_ONLY),
        )
        instance = None
        for kind in (*PRODUCTION_ONLY, *DEMO_ONLY):
            report.failed[kind] = type(error).__name__
    production = instance == PRODUCTION
    demo = instance == DEMO
    if production:
        report.deleted.update(dict.fromkeys(PRODUCTION_ONLY, 0))
        report.message_files = 0
    media_kinds = (*DEMO_ONLY, *EVERY_INSTANCE) if demo else EVERY_INSTANCE
    report.deleted.update(dict.fromkeys(media_kinds, 0))
    by_tenant = BY_TENANT + PRODUCTION_ONLY if production else BY_TENANT

    try:
        cutoffs = _retention(engine, now.date())
    except Exception as error:  # the kinds kept a fixed time all the same
        logger.error(
            "the daily cleanup could not read the tenants' retention (%s); %s are left for tomorrow",
            type(error).__name__,
            ", ".join(by_tenant),
        )
        cutoffs = None
        for kind in by_tenant:
            report.failed[kind] = type(error).__name__

    def run(name: str, work: Callable[[], None]) -> None:
        if report.out_of_time:
            report.unfinished.append(name)
            return
        try:
            work()
        except Exception as error:  # one kind never holds up the others; tomorrow tries it again
            logger.error("the daily cleanup's %s failed (%s); the rest go on", name, type(error).__name__)
            report.failed[name] = type(error).__name__

    for kind in _kinds(now, cutoffs):
        run(kind.name, partial(_sweep, engine, kind, report, out_of_time))
    if cutoffs is not None:
        run(CONVERSATIONS, partial(_conversations, engine, cutoffs, report, out_of_time))
    if production and cutoffs is not None:
        for kind in _audit_kinds(now.date(), cutoffs):
            run(kind.name, partial(_sweep, engine, kind, report, out_of_time))
        if not report.out_of_time and MESSAGES not in report.failed:
            try:
                _pushed_left(engine, now.date(), cutoffs)
            except Exception as error:  # not a failure of 9: its rows went, or were kept, as they should
                logger.error(
                    "the daily cleanup could not count the messages kept for the CRM (%s)", type(error).__name__
                )
        # After the count: the messages kept for their originals are not the pushed, and do not stop it.
        _fail(report, MESSAGES, _not_deleted(report.messages_kept))
        # The directory named by the instance record's value, `PRODUCTION` here, as this instance writes its files.
        run(COEXISTENCE_FILES, partial(_coexistence_files, engine, PRODUCTION, cutoffs, report, out_of_time))
        config_changes = _config_change_kind(cutoffs)
        run(config_changes.name, partial(_sweep, engine, config_changes, report, out_of_time))

    def media(name: str, work: Callable[[media_cleanup.Tally], None], tally: media_cleanup.Tally) -> None:
        try:
            work(tally)
        finally:
            report.deleted[name] += tally.done
            if tally.unfinished:
                report.unfinished.append(name)

    works = {
        MEDIA_EXPIRED: partial(
            media_cleanup.expire, engine, now, out_of_time=out_of_time, batch=BATCH, batches=BATCHES
        ),
        MEDIA_GIVEN_UP: partial(
            media_cleanup.give_up, engine, now, out_of_time=out_of_time, batch=BATCH, batches=BATCHES
        ),
        MEDIA_FILES: partial(media_cleanup.sweep_files, engine, now, out_of_time=out_of_time),
    }
    for name in media_kinds:
        tally = media_cleanup.Tally()
        run(name, partial(media, name, works[name], tally))
        _fail(report, name, tally.error, _not_deleted(tally.not_deleted))
    return report


def _claim(connection: Connection, today: date) -> bool:
    return connection.execute(_CLAIM, {"today": today}).rowcount == 1


def claim(engine: Engine, today: date) -> bool:
    """Write `today` on the instance record unless it is there already, committed; whether this call wrote it."""
    return operations.transaction(engine, partial(_claim, today=today))


def run_daily(
    engine: Engine | None = None, *, now: datetime, monotonic: Callable[[], float] = time.monotonic
) -> Cleanup | None:
    """The daily cleanup when it is due at `now` and this process claims it; None when it is not done.

    `engine` None is the runtime engine of app.tenancy.db. Before 04:00
    nothing is read. Done, its one line is logged. Nothing is raised: what
    fails is a line in the log.
    """
    try:
        now = _moment(now)
        if not due(now, None):
            return None
        engine = tenancy_db.runtime_engine() if engine is None else engine
        with engine.connect() as connection:
            done_on = connection.execute(_DONE_ON).scalar()
        if not due(now, done_on) or not claim(engine, now.date()):
            return None
    except Exception as error:
        logger.error("the daily cleanup did not start (%s)", type(error).__name__)
        return None
    try:
        report = clean(engine, now=now, monotonic=monotonic)
    except Exception as error:  # pragma: no cover - clean raises nothing; the day is claimed regardless
        logger.error("the daily cleanup stopped (%s); the rest is left for tomorrow", type(error).__name__)
        return None
    if report.failed or report.failed_conversations:
        logger.warning(report.line())
    else:
        logger.info(report.line())
    return report
