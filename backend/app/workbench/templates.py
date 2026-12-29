"""Registering and disabling a channel's message templates (CHAT-TASK-073).

DESIGN_WORKBENCH.md 0.4 sections 5.12, 9, 10 and W-15's template part. Two
operations, `add` and `disable`, each on the channel with a phone_number_id;
the operator commands are `channel-template add` and `disable`.

A template is one Acuven staff submitted in the tenant's WABA and Meta
approved: its purpose (`agent_reply`, `queue_reminder`, `timeout_reminder`,
`person_waiting`), Meta's name and language for it, and its body. Nothing here asks Meta whether
it is approved; what is registered is taken as the operator gives it. Neither
operation asks whether the channel assigns or is handed over to the workbench:
a template can be registered first and assignment switched on after.

The body is tidied before anything is judged on it, and the tidied body is
what is stored and compared: a leading byte order mark dropped, line ends made
"\\n", surrounding whitespace taken off. It must then say something and be at
most `MAX_BODY_CHARS` characters, as Python counts them. Its parameters are
its placeholders: `{{1}}`, `{{2}}` ..., numbered from 1 with none skipped,
each as often as wanted; `slot_count` is the highest. Anything else in double
braces is refused rather than taken as text -- a skipped number, `{{0}}`, a
leading 0, spaces, a name, a `{{` or `}}` on its own, and three or more of the
same brace in a row (two placeholders side by side are not). A single brace is
text. A reminder takes exactly what `REMINDER_SLOTS` says, and is refused with
any other number: a supervisor's, the group's name alone (D-16); `person_waiting`
the customer's last four digits and how many wait (DESIGN_WAITING_NOTICE.md).
`agent_reply` takes up to `MAX_AGENT_SLOTS`.

Each runs on the caller's Connection, in the caller's transaction, and neither
commits nor rolls back, as app.tenancy.service's channel writes do. It takes
their locks in their order: the channel's tenant found by a plain read, then
the tenant's row and the channel's, each FOR UPDATE, so two registrations on
one tenant run one after the other. Every read a rule is judged on after that
is a locking read, which sees what the other committed. A change writes one
config_change row in the same transaction: the actor as given, target the
template, the purpose, name, language and parameter count, and `reason` the
operator's words as given; never the body. A call that changes nothing writes
nothing and says so in its result. Rows are never deleted.

`add`, for a name and language the channel has:

- disabled, with the same purpose and body: enabled again;
- active, with the same purpose and body: nothing changed;
- with another purpose or body: refused, as Meta's template under that name
  is not this one; submit it to Meta under a new name.

A reminder of a purpose the channel has an active one of already, under
another name or language, is refused naming that one: disable it first.

A refusal raises `TemplateRefused`, one of app.tenancy.service's refusals,
with one of the kinds below for the command to word its hint by.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy.engine import Connection

from app.services.clock import sql_timestamp
from app.tenancy import service
from app.tenancy.models import ON_OFF, REMINDER_PURPOSES, TEMPLATE_PURPOSES, ChannelTemplate, ConfigChange

TEMPLATE = ChannelTemplate.__table__
CONFIG_CHANGE = ConfigChange.__table__

ACTIVE, DISABLED = ON_OFF
AGENT_REPLY = "agent_reply"
# Meta's limits on a template's body and name.
MAX_BODY_CHARS = 1024
NAME_CHARS = TEMPLATE.c.name.type.length
# What an agent_reply template may take.
MAX_AGENT_SLOTS = 10
# What each reminder's parameters are, in their order.
REMINDER_SLOTS = {
    "queue_reminder": ("the group's name",),
    "timeout_reminder": ("the group's name",),
    "person_waiting": ("the last four digits of the customer's number", "how many customers are waiting"),
}
# ASCII only, as Meta has them: `en`, `zh_CN`, `fil`.
NAME = re.compile(rf"[a-z0-9_]{{1,{NAME_CHARS}}}")
LANGUAGE = re.compile(r"[a-z]{2,3}(_[A-Z]{2})?")
BOM = "﻿"
# The key of `changes` the operator's reason goes under; channel_template has no such column.
REASON = "reason"

# What `add` did.
CREATED = "created"
ENABLED = "enabled"
UNCHANGED = "unchanged"

# What a TemplateRefused is about, for the command to word its hint by.
INVALID_ACTOR = "invalid_actor"
INVALID_REASON = "invalid_reason"
INVALID_CHANNEL = "invalid_channel"
CHANNEL_NOT_FOUND = "channel_not_found"
INVALID_PURPOSE = "invalid_purpose"
INVALID_NAME = "invalid_name"
INVALID_LANGUAGE = "invalid_language"
INVALID_BODY = "invalid_body"
INVALID_SLOTS = "invalid_slots"
REGISTERED_OTHERWISE = "registered_otherwise"
REMINDER_TAKEN = "reminder_taken"
TEMPLATE_NOT_FOUND = "template_not_found"
KINDS = (
    INVALID_ACTOR,
    INVALID_REASON,
    INVALID_CHANNEL,
    CHANNEL_NOT_FOUND,
    INVALID_PURPOSE,
    INVALID_NAME,
    INVALID_LANGUAGE,
    INVALID_BODY,
    INVALID_SLOTS,
    REGISTERED_OTHERWISE,
    REMINDER_TAKEN,
    TEMPLATE_NOT_FOUND,
)

# A placeholder as a whole, whatever is inside; what is inside is judged after.
_DOUBLE = re.compile(r"\{\{([^{}]*)\}\}")
_THREE_BRACES = re.compile(r"\{{3,}|\}{3,}")
_NUMBER = re.compile(r"[1-9][0-9]*")
_DIGITS = re.compile(r"[0-9]+")

_CHANNEL_TENANT = sa.text("SELECT tenant_id FROM channel WHERE phone_number_id = :phone_number_id")
_LOCK_TENANT = sa.text("SELECT id, slug FROM tenant WHERE id = :id FOR UPDATE")
_LOCK_CHANNEL = sa.text("SELECT id, tenant_id FROM channel WHERE phone_number_id = :phone_number_id FOR UPDATE")
_LOCK_TEMPLATE = sa.text(
    "SELECT id, purpose, name, language, body, slot_count, status FROM channel_template"
    " WHERE channel_id = :channel_id AND name = :name AND language = :language FOR UPDATE"
)
_LOCK_ACTIVE_OF_PURPOSE = sa.text(
    "SELECT id, name, language FROM channel_template"
    " WHERE channel_id = :channel_id AND purpose = :purpose AND status = 'active' ORDER BY id FOR UPDATE"
)
_SET_STATUS = sa.text("UPDATE channel_template SET status = :status WHERE id = :id")


class TemplateRefused(service.Refused):
    """Refused, with nothing written: `kind` is one of `KINDS`, the message says what is wrong."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Body:
    """A body as it is stored, and the parameters its placeholders take."""

    text: str
    slot_count: int


@dataclass(frozen=True)
class Added:
    """What `add` did: `CREATED`, `ENABLED` again, or `UNCHANGED` (and nothing written)."""

    template_id: int
    channel_id: int
    tenant_id: int
    outcome: str
    slot_count: int

    @property
    def changed(self) -> bool:
        return self.outcome != UNCHANGED


@dataclass(frozen=True)
class Disabled:
    """What `disable` did: `changed` false when it was disabled already, and nothing was written."""

    template_id: int
    channel_id: int
    tenant_id: int
    changed: bool
    purpose: str


# -- checks, without a database ------------------------------------------------------


def check_reason(reason: object) -> str:
    """The operator's reason, as given; it must say something."""
    if not isinstance(reason, str) or not reason.strip():
        raise TemplateRefused(INVALID_REASON, "the reason is required: say why this change is made")
    return reason


def check_purpose(purpose: object) -> str:
    if not isinstance(purpose, str) or purpose not in TEMPLATE_PURPOSES:
        raise TemplateRefused(
            INVALID_PURPOSE, f"the purpose must be one of {', '.join(TEMPLATE_PURPOSES)}; got {purpose!r}"
        )
    return purpose


def check_name(name: object) -> str:
    """Meta's name for the template, exactly as Meta has it."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise TemplateRefused(
            INVALID_NAME,
            f"a template's name is 1 to {NAME_CHARS} lowercase letters, digits and underscores, as Meta has it; "
            f"got {name!r}",
        )
    return name


def check_language(language: object) -> str:
    """Meta's code for the template's language: `en`, `ms`, `zh_CN`."""
    if not isinstance(language, str) or not LANGUAGE.fullmatch(language):
        raise TemplateRefused(
            INVALID_LANGUAGE,
            "a template's language is Meta's code: two or three lowercase letters, then optionally an "
            f"underscore and two capitals, as en, ms or zh_CN; got {language!r}",
        )
    return language


def tidy_body(text: object) -> str:
    """The body as it is stored: no leading byte order mark, "\\n" line ends, no surrounding whitespace."""
    if not isinstance(text, str):
        raise TemplateRefused(INVALID_BODY, "the body must be text")
    if text.startswith(BOM):
        text = text[len(BOM):]
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def _placeholder_refused(inside: str) -> TemplateRefused:
    if not inside:
        why = "with nothing in it"
    elif any(char.isspace() for char in inside):
        why = "with spaces in it"
    elif _DIGITS.fullmatch(inside) and not inside.strip("0"):
        why = "numbered 0; they are numbered from 1"
    elif _DIGITS.fullmatch(inside):
        why = "numbered with a leading 0"
    else:
        why = "that is not a number"
    return TemplateRefused(
        INVALID_BODY,
        f"the body has the placeholder {{{{{inside}}}}}, {why}: a placeholder is a number from 1 in double "
        "braces, as {{1}}, with nothing else in them",
    )


def count_slots(text: str) -> int:
    """The parameters the placeholders of a tidied body take: the highest of 1, 2, ... with none skipped."""
    run = _THREE_BRACES.search(text)
    if run is not None:
        raise TemplateRefused(
            INVALID_BODY,
            f"the body has {run.group()[0]!r} {len(run.group())} times in a row: a placeholder is a number "
            "in double braces, as {{1}}, and Meta takes no other run of braces",
        )
    numbers = set()
    for found in _DOUBLE.finditer(text):
        inside = found.group(1)
        if not _NUMBER.fullmatch(inside):
            raise _placeholder_refused(inside)
        numbers.add(int(inside))
    rest = _DOUBLE.sub(" ", text)
    for pair in ("{{", "}}"):
        if pair in rest:
            raise TemplateRefused(
                INVALID_BODY,
                f"the body has a {pair} that is not part of a placeholder: a placeholder is a number in "
                "double braces, as {{1}}; a single brace is text",
            )
    if not numbers:
        return 0
    highest = max(numbers)
    missing = highest - len(numbers)
    if missing:
        # The first few skipped, without counting up to a number that may have hundreds of digits.
        shown = [n for n in range(1, min(highest, len(numbers) + 5) + 1) if n not in numbers][:5]
        raise TemplateRefused(
            INVALID_BODY,
            f"the body's placeholders skip {', '.join(f'{{{{{n}}}}}' for n in shown)}"
            f"{' and more' if missing > len(shown) else ''}: they are numbered 1, 2, 3 ... with none skipped",
        )
    return highest


def check_body(text: object) -> Body:
    """The tidied body and its parameter count; refused when empty, too long or with a placeholder wrong."""
    tidied = tidy_body(text)
    if not tidied:
        raise TemplateRefused(INVALID_BODY, "the body is empty once surrounding whitespace is taken off")
    if len(tidied) > MAX_BODY_CHARS:
        raise TemplateRefused(
            INVALID_BODY, f"the body is at most {MAX_BODY_CHARS} characters; this one is {len(tidied)}"
        )
    return Body(tidied, count_slots(tidied))


def check_slots(purpose: str, slot_count: int) -> int:
    """A reminder takes exactly its `REMINDER_SLOTS`; agent_reply up to `MAX_AGENT_SLOTS`."""
    slots = REMINDER_SLOTS.get(purpose)
    if slots is not None and slot_count != len(slots):
        named = " and ".join(f"{{{{{n}}}}}, {what}" for n, what in enumerate(slots, 1))
        raise TemplateRefused(
            INVALID_SLOTS,
            f"a {purpose} template has exactly {len(slots)} parameter{'s' if len(slots) > 1 else ''}: {named}; "
            f"this body has {slot_count}",
        )
    if slot_count > MAX_AGENT_SLOTS:
        raise TemplateRefused(
            INVALID_SLOTS, f"a template has at most {MAX_AGENT_SLOTS} parameters; this body has {slot_count}"
        )
    return slot_count


def _translated(kind: str, check, *args) -> Any:
    """`check(*args)`, its refusal raised again as a TemplateRefused of `kind`, saying the same."""
    try:
        return check(*args)
    except service.Refused as error:
        raise TemplateRefused(kind, str(error)) from None


def _common(actor: object, reason: object, phone_number_id: object) -> tuple[str, str, str]:
    return (
        _translated(INVALID_ACTOR, service.check_actor, actor),
        check_reason(reason),
        _translated(INVALID_CHANNEL, service.check_meta_id, phone_number_id, "phone_number_id"),
    )


def _template(name: str, language: str) -> str:
    return f"the template {name!r} in {language}"


# -- in the caller's transaction ------------------------------------------------------


def _lock_channel(connection: Connection, phone_number_id: str) -> sa.Row:
    """The channel's tenant and then the channel, each FOR UPDATE, as app.tenancy.service locks them."""
    tenant_id = connection.execute(_CHANNEL_TENANT, {"phone_number_id": phone_number_id}).scalar()
    if tenant_id is None:
        raise TemplateRefused(CHANNEL_NOT_FOUND, f"no channel has the phone_number_id {phone_number_id!r}")
    connection.execute(_LOCK_TENANT, {"id": tenant_id}).one()
    return connection.execute(_LOCK_CHANNEL, {"phone_number_id": phone_number_id}).one()


def _record(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    operation: str,
    tenant_id: int,
    template_id: int,
    changes: dict[str, Any],
) -> None:
    connection.execute(
        CONFIG_CHANGE.insert().values(
            tenant_id=tenant_id,
            actor=actor,
            action=f"{TEMPLATE.name}.{operation}",
            target_type=TEMPLATE.name,
            target_id=template_id,
            changes={**changes, REASON: reason},
            created_at=sql_timestamp(),
        )
    )


def _described(channel_id: int, purpose: str, name: str, language: str, slot_count: int) -> dict[str, Any]:
    """What config_change keeps of a template: never its body."""
    return {"channel_id": channel_id, "purpose": purpose, "name": name, "language": language, "slot_count": slot_count}


def _refuse_a_second_reminder(connection: Connection, channel_id: int, purpose: str, phone_number_id: str) -> None:
    if purpose not in REMINDER_PURPOSES:
        return
    active = connection.execute(_LOCK_ACTIVE_OF_PURPOSE, {"channel_id": channel_id, "purpose": purpose}).first()
    if active is not None:
        raise TemplateRefused(
            REMINDER_TAKEN,
            f"the channel with the phone_number_id {phone_number_id!r} has an active {purpose} template already, "
            f"{_template(active.name, active.language)}: a channel has one of each reminder; disable that one first",
        )


def add(
    connection: Connection,
    *,
    actor: str,
    reason: str,
    phone_number_id: str,
    purpose: str,
    name: str,
    language: str,
    body: str,
) -> Added:
    """Register a template Meta approved for the channel, or enable again the same one disabled.

    Refused with nothing written: a value wrong, as one of the INVALID_ kinds;
    `CHANNEL_NOT_FOUND`; `REGISTERED_OTHERWISE`, the name and language the
    channel's with another purpose or body; `REMINDER_TAKEN`.
    """
    actor, reason, phone_number_id = _common(actor, reason, phone_number_id)
    purpose = check_purpose(purpose)
    name = check_name(name)
    language = check_language(language)
    checked = check_body(body)
    slot_count = check_slots(purpose, checked.slot_count)

    channel = _lock_channel(connection, phone_number_id)
    found = connection.execute(
        _LOCK_TEMPLATE, {"channel_id": channel.id, "name": name, "language": language}
    ).first()
    if found is not None:
        if found.purpose != purpose or found.body != checked.text:
            differs = "purpose" if found.purpose != purpose else "body"
            raise TemplateRefused(
                REGISTERED_OTHERWISE,
                f"the channel with the phone_number_id {phone_number_id!r} has {_template(name, language)} "
                f"registered already, {found.status}, with another {differs}: a template registered is the one "
                "Meta approved under its name; submit this one to Meta under a new name",
            )
        if found.status == ACTIVE:
            return Added(found.id, channel.id, channel.tenant_id, UNCHANGED, found.slot_count)
        _refuse_a_second_reminder(connection, channel.id, purpose, phone_number_id)
        connection.execute(_SET_STATUS, {"id": found.id, "status": ACTIVE})
        template_id, outcome, operation = found.id, ENABLED, "enable"
        status = {"from": DISABLED, "to": ACTIVE}
    else:
        _refuse_a_second_reminder(connection, channel.id, purpose, phone_number_id)
        template_id = connection.execute(
            TEMPLATE.insert().values(
                channel_id=channel.id,
                purpose=purpose,
                name=name,
                language=language,
                body=checked.text,
                slot_count=slot_count,
                status=ACTIVE,
            )
        ).inserted_primary_key[0]
        outcome, operation = CREATED, "add"
        status = {"from": None, "to": ACTIVE}
    _record(
        connection,
        actor=actor,
        reason=reason,
        operation=operation,
        tenant_id=channel.tenant_id,
        template_id=template_id,
        changes={**_described(channel.id, purpose, name, language, slot_count), "status": status},
    )
    return Added(template_id, channel.id, channel.tenant_id, outcome, slot_count)


def disable(
    connection: Connection, *, actor: str, reason: str, phone_number_id: str, name: str, language: str
) -> Disabled:
    """Disable the channel's template with the name and language; the row is kept.

    Refused as `CHANNEL_NOT_FOUND` or `TEMPLATE_NOT_FOUND`, with nothing
    written. One disabled already is not changed.
    """
    actor, reason, phone_number_id = _common(actor, reason, phone_number_id)
    name = check_name(name)
    language = check_language(language)

    channel = _lock_channel(connection, phone_number_id)
    found = connection.execute(
        _LOCK_TEMPLATE, {"channel_id": channel.id, "name": name, "language": language}
    ).first()
    if found is None:
        raise TemplateRefused(
            TEMPLATE_NOT_FOUND,
            f"the channel with the phone_number_id {phone_number_id!r} has no {_template(name, language)}",
        )
    if found.status == DISABLED:
        return Disabled(found.id, channel.id, channel.tenant_id, False, found.purpose)
    connection.execute(_SET_STATUS, {"id": found.id, "status": DISABLED})
    _record(
        connection,
        actor=actor,
        reason=reason,
        operation="disable",
        tenant_id=channel.tenant_id,
        template_id=found.id,
        changes={
            **_described(channel.id, found.purpose, name, language, found.slot_count),
            "status": {"from": ACTIVE, "to": DISABLED},
        },
    )
    return Disabled(found.id, channel.id, channel.tenant_id, True, found.purpose)
