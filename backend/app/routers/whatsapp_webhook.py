from __future__ import annotations

import copy
import dataclasses
import hmac
import json
import logging
import math
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from fastapi import APIRouter, BackgroundTasks, Request, Response
from fastapi.concurrency import run_in_threadpool

from app.bots.registry import BotConfig, get_bot, list_bots, tenant_bot
from app.channels import admin_commands, allowlist, coexistence, echo
from app.config import settings
from app.console import events
from app.conversations import store as conversation_store
from app.services import (
    audit,
    crm_events,
    doc_store,
    handover,
    llm,
    media_arrival,
    notify,
    outbox,
    transcribe,
    whatsapp,
    whatsapp_media,
)
from app.services import language, message_lines
from app.services.language import Localized
from app.services.message_lines import DOCUMENT_MARKER, PHOTO_MARKER
from app.services.user_store import UserProfile, identity, user_store
from app.session_store import session_store
from app.tenancy import db as tenancy_db
from app.tenancy import resolve
from app.tools import erp, human, realestate
from app.workbench import answering, customer_texts, followup, grouping, inbound, intake, rounds

router = APIRouter(prefix="/webhook/whatsapp")
logger = logging.getLogger(__name__)

# The canned replies, in all three languages. The production instance's real
# customers read them too, so none says "demo", and none claims voice can be
# read: it cannot on an instance without OPENAI_API_KEY.
#
# These are the only things a customer reads that the model did not write, and
# they turn up mid-conversation. Seen on a real phone on 2026-09-11: a
# conversation in Chinese about a helmet, and then one flat English sentence,
# which reads as the seam it is. So they went out in all three at once -- until
# 2026-09-17 (task 38.1), when "找人工客服" answered in three languages read as a
# seam of its own. Now each is sent once, in the language on the customer's
# record (`language.remember`), and in all three only while we have not read a
# word of theirs. `llm.FALLBACK_REPLY` has the same shape; anything added here
# follows it too.
RATE_LIMIT_MESSAGE = Localized(
    zh="您今天的消息次数已用完，请明天再试。",
    en="You've reached today's message limit - please try again tomorrow.",
    ms="Anda telah mencapai had mesej harian - sila cuba lagi esok.",
)
UNSUPPORTED_TYPE_MESSAGE = Localized(
    zh="抱歉，这种消息我看不了，请直接打字告诉我。",
    en="Sorry, I can't read this type of message - please type your question instead.",
    ms="Maaf, saya tidak dapat membaca jenis mesej ini - sila taip soalan anda.",
)
# One line for both ways a voice note can come to nothing, because the customer's
# next move is the same either way. Which of the two it was is on the console.
VOICE_UNREADABLE_MESSAGE = Localized(
    zh="抱歉，这条语音我没听清，请直接打字告诉我。",
    en="Sorry, I couldn't make out that voice message - please type your question instead.",
    ms="Maaf, saya tidak dapat menangkap mesej suara itu - sila taip soalan anda.",
)
# Same posture for a photo. Three ways it can come to nothing -- the download
# failed, the file was over the cap, or it is a format the model cannot read --
# and one thing left for the customer to do about any of them.
IMAGE_UNREADABLE_MESSAGE = Localized(
    zh="抱歉，这张照片我打不开，麻烦再发一次，或者直接说说您看到的是什么。",
    en="Sorry, I couldn't open that photo - please try sending it again, "
    "or describe what you're seeing.",
    ms="Maaf, saya tidak dapat membuka gambar itu - sila hantar semula, "
    "atau ceritakan apa yang anda lihat.",
)
# A file has one more way to come to nothing than a photo does -- it can be a
# type the model cannot read at all -- and that one is worth naming, because
# unlike a failed download it tells the customer something they can act on.
DOCUMENT_UNREADABLE_MESSAGE = Localized(
    zh="抱歉，这个文件我打不开，我目前只能读 PDF，麻烦转成 PDF 再发一次。",
    en="Sorry, I couldn't open that file - I can only read PDFs, "
    "so please export it as a PDF and send it again.",
    ms="Maaf, saya tidak dapat membuka fail itu - saya hanya boleh membaca PDF, "
    "sila hantar semula dalam bentuk PDF.",
)
GREETING_SUFFIX_EN = "How can I help you today?"
# Not a tool the model called, but the same thing to the person watching the
# console: a step that took time, against an input, producing an output worth
# reading. Emitted as a tool span so it renders on the director's screen without
# a new event type nothing knows how to draw.
VOICE_TOOL = "voice.transcribe"
NOTHING_AUDIBLE = "(nothing audible)"
# Same reasoning as VOICE_TOOL: a download the customer is waiting on, with an
# input and an outcome, drawn as the span it already is.
IMAGE_TOOL = "image.download"
# Same reasoning again for a download the customer waits on.
DOCUMENT_TOOL = "document.download"
# PHOTO_MARKER and DOCUMENT_MARKER, the lines a photo and a file stand in as,
# are `message_lines`': the row filed on arrival is written with them too.
MENU_KEYWORDS = {"menu", "菜单"}
# Why a round ended on `menu`, as assignment_event keeps it (CHAT-TASK-067).
MENU_REASON = "menu_keyword"
# Asking for a person, in the words a customer actually uses -- and only when
# they are actually asking. A floor under the `request_human_help` tool, never a
# replacement for it: the tool is where judgement lives, and the model reads
# "能不能帮我转接一下人工" the way a person does. This only has to catch the
# unambiguous cases without catching anything else.
#
# It has now been wrong in both directions, which is the argument for keeping it
# narrow and giving every bot the tool:
#
#   round 1, bare words as substrings -- 人工智能 ("artificial intelligence")
#            contains 人工, so "is this an AI?" muted the bot for seven days
#   round 2, fixed phrases -- 23 of 25 realistic phrasings missed, 转接人工
#            among them, which is how every Malaysian bank chat words it
#
#   round 3, the nouns near a verb -- "I want an AI agent for my shop" and
#            "你是真人吗？" silenced the bot for a day, and Acuven sells AI
#            agents: its own customers ask about bots, agents and people
#
# So: the words of asking right beside the noun, or a message that is little but
# the noun. And a message that may be about the product, or says no to a person,
# is left to the model (`NOT_OURS_TO_JUDGE`), which can tell "AI 答不了能转人工吗"
# from the same words meant for us; "no more bot, get me a person" it hands over
# by the tool.
HUMAN_REQUEST = re.compile(
    r"""
    (?:[转轉]\s*接?|接|找|[换換]|叫|[联聯][系繫]|我(?:现在|現在)?(?:想|需)?要|(?:^|[\s，,。！!])要|有(?:没有|沒有)?)
      \s*(?:到|给|給|个|個|一个|一個|一下|一位|位|你们的?|您们的?)*\s*
      (?:人工|真人)(?:客服|服务|服務|同事)?          # 转人工 / 找真人 / 有真人客服吗
      (?=\s*(?:$|[，。！？、,.!?~]|吗|嗎|吧|呢|啊|了|谢|謝|可以|行|好|帮|幫|来|來|跟|和|聊|谈|談|说|說|处理|處理))
  | (?:跟|和|与|與)\s*(?:人工|真人)(?:客服)?\s*(?:聊|谈|談|说|說|讲|講|沟通|溝通|对话|對話)
  | (?:人工|真人)(?:客服|服务|服務)?\s*(?:在吗|在嗎|在不在|在么)
  | ^\W*(?:(?:你好|您好|在吗|在嗎|hi|hello)\W*)?(?:人工|真人)(?:客服|服务|服務)?\W*(?:谢谢|謝謝)?\W*$
  | [转轉]\s*接?\s*(?:客服|专员|專員)               # 转接客服
  | (?:\b(?:speak|talk)|(?<!\ba\s)(?<!\bthe\s)(?<!\bthis\s)\bchat)\s+(?:directly\s+)?(?:to|with)\s+
      (?:(?:a|an|the|your|any|some|real|live|actual|human|customer\s+service)\s+){0,4}
      (?:human|agent|person)\b(?!\s+(?:resources?|in\s+charge))
  | (?:\b(?:connect|transfer|escalate|put)\s+(?:me|us|this)\s+(?:through\s+)?(?:to|with)\s+
        | ^\W*(?:please\s+|pls\s+)?transfer\s+to\s+
        | \b(?:get|give)\s+(?:me|us)\s+)
      (?:(?:a|an|the|your|any|some|real|live|actual|human|customer\s+service)\s+){0,4}
      (?:human|agent|person)\b
      (?=\s*(?:$|[,.!?]|please|pls|now|right\s+now|asap|instead|who\s+can|to\s+(?:help|talk|speak)))
  | \b(?:need|want)\s+(?:a\s+|an\s+)?(?:human|(?:real|live|actual)\s+(?:person|agent|human))\b
      (?=\s*(?:$|[,.!?]|please|pls|now|agent|help|to\s+(?:help|talk|speak)))
  | ^\W*(?:(?:a|real|live|human|customer\s+service)\s+)*(?:human|agent|person)\W*(?:please|pls|now)?\W*$
  | \b(?:cakap|bercakap|berbual|chat|hubungkan|sambungkan)\b[\s\w]{0,20}
      \b(?:manusia|orang\s+sebenar|wakil)\b         # Malay: a human being, a real person, a representative
    """,
    re.IGNORECASE | re.VERBOSE,
)
# What marks a message as one the keywords do not judge: it speaks of bots, of a
# system or its customers ("顾客可以转客服吗"), or says it does not want a person.
NOT_OURS_TO_JUDGE = re.compile(
    r"""
    (?<![a-z])(?:ai|(?:chat)?bots?)(?![a-z]) | [机機]器人 | 人工智能 | 人工智慧 | 智能客服
  | (?:系统|系統).{0,6}(?:能|可以|会|會|支持) | [顾顧]客 | 客[户戶人] | 用[户戶] | [买買]家 | [访訪]客
  | (?:[软軟]件|平[台臺]|[设設]置|功能|whatsapp)[^，。！？,.!?\s]{0,6}[转轉]
  | 不用 | 不要 | 不想 | 不需要 | 无需 | 無需 | (?:怎么|怎麼|怎样|怎樣|如何)[转轉]
  | \b(?:users|clients|visitors|feature)\b | \bcustomers?\b(?!\s+(?:service|support|care)) | \b(?:it|your\s+system|the\s+system)\s+(?:can|will|transfers?)\b
  | \b(?:can|does|will|could)\s+(?:it|(?:your|the|this)\s+(?:system|app|software))\b
  | \b(?:don['’]?t|do\s+not|no\s+need|not)\s+(?:need\s+|want\s+|have\s+)?(?:to\s+)?(?:speak|talk|chat|human|a\s+human|an\s+agent|transfer|connect)
  | (?<!khidmat\s)\bpelanggan\b | \b(?:tak|tidak)\s+(?:nak|mahu|perlu)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)
# What the keywords in a message still are to it (CHAT-TASK-068). All of them, as
# ever; none, for a tapped row of the category menu and for a message whose answer
# to the menu came to nothing (void); and for a message that has just set the
# group, asking for a person is only recorded -- the customer has been told
# where they went, and a second line on top of it says the same thing twice.
KEYWORDS = "keywords"
NO_KEYWORDS = "no_keywords"
GROUPED = "grouped"
# How many of the customer's own latest messages the category is judged from (7.1 step 2).
RECENT_MESSAGES = 6

# The supervisors' WhatsApp reminders a turn claimed (CHAT-TASK-068), sent by
# `_answer` once every reply to the message went out, sent or refused: a
# customer never waits on them. Per message, like the outbox; None outside
# `_answer`, so `dispatch_message` called on its own sends none of them.
_reminders: ContextVar[list | None] = ContextVar("webhook_reminders", default=None)


@router.get("")
async def verify_webhook(request: Request) -> Response:
    """Meta's subscription check: the verify token has to be one of our Meta Apps'.

    Compared in constant time against every app's, and an empty one -- ours or
    theirs -- never matches. The tokens are read from the database, so off the
    event loop; one that cannot be read is a 503, which Meta tries again.
    """
    mode = request.query_params.get("hub.mode")
    token = request.query_params.get("hub.verify_token") or ""
    challenge = request.query_params.get("hub.challenge", "")

    try:
        known = await run_in_threadpool(resolve.verify_tokens)
    except resolve.ChannelUnavailable:
        logger.exception("Could not read the Meta Apps' verify tokens")
        return Response(status_code=503)

    if mode == "subscribe" and _matches_any(token, known):
        return Response(content=challenge, media_type="text/plain")
    return Response(status_code=403)


def _matches_any(token: str, known: tuple[str, ...]) -> bool:
    """Whether `token` is one of `known`, every one compared, none of them empty."""
    given = token.encode("utf-8")
    matched = False
    for candidate in known:
        if candidate and given and hmac.compare_digest(given, candidate.encode("utf-8")):
            matched = True
    return matched


# More different numbers than this in one call is refused before any is looked
# up: until the signature is checked anyone can send this, and each number is a
# read of the database.
MAX_NUMBERS_PER_CALL = 10


@dataclass(frozen=True)
class _Change:
    """One change of a webhook call: the number it came in on and what it carries.

    `field` is the change's own, empty when it is not a string; `raw` is the
    change as Meta sent it, which is what a coexistence sync keeps. `echoes`
    are the objects in `value.message_echoes` of an `ECHO_FIELD` change, and
    none of any other.
    """

    phone_number_id: str
    messages: list[tuple[dict, dict]]
    statuses: list[dict]
    field: str = ""
    raw: dict = dataclasses.field(default_factory=dict)
    echoes: list[dict] = dataclasses.field(default_factory=list)


# What a colleague sends from the WhatsApp Business app on a coexistence number
# comes back as (CHAT-TASK-038).
ECHO_FIELD = "smb_message_echoes"


@router.post("")
async def receive_webhook(request: Request, background_tasks: BackgroundTasks) -> Response:
    """One call from Meta, each change handled on the channel it came in on.

    DESIGN.md section 5.2 point 1: the channel is found by each change's
    `metadata.phone_number_id`, and the signature is checked with the secret of
    that channel's Meta App. A number with no channel -- or one that is not
    active, or whose tenant is not -- is skipped with a warning (N-5), and a
    call with no known channel at all is a 200 with nothing done, so Meta stops
    retrying it. Nothing is queued, written or emitted before the signature
    holds. A message from a customer its channel does not answer is not queued
    at all (CHAT-TASK-018); the rest of the call is handled as ever. A message
    from one of the channel's admin numbers is queued as a management command
    before that check, and a receipt for one of them is not forwarded
    (CHAT-TASK-019). A coexistence channel's sync is written to disk before anything is queued,
    and a write that fails is a 500 with nothing queued (CHAT-TASK-023). After
    it, a coexistence channel's echoes of a colleague's replies from the phone
    are carried out, under the same rule (CHAT-TASK-038).
    """
    raw_body = await request.body()
    try:
        payload = json.loads(raw_body)
    except ValueError:
        logger.warning("Rejected a WhatsApp webhook call whose body is not JSON")
        return Response(status_code=400)

    changes = _changes(payload)
    numbers = {change.phone_number_id for change in changes if change.phone_number_id}
    if len(numbers) > MAX_NUMBERS_PER_CALL:
        logger.warning("Rejected a WhatsApp webhook call naming %d numbers", len(numbers))
        return Response(status_code=401)

    try:
        found = await run_in_threadpool(_channels_for, numbers)
    except resolve.ChannelUnavailable:
        logger.exception("Could not read the channels of a WhatsApp webhook call")
        return Response(status_code=503)

    for change in changes:
        if change.phone_number_id not in found:
            logger.warning("WhatsApp webhook for a number with no active channel: %r", change.phone_number_id)
    channels = list(found.values())
    if not channels:
        return Response(status_code=200)

    app_ids = {channel.app_id for channel in channels}
    if len(app_ids) > 1:
        logger.warning("Rejected a WhatsApp webhook call for the channels of %d Meta Apps", len(app_ids))
        return Response(status_code=401)
    # verify_signature takes an empty secret as any other, so it is refused here.
    app_secret = channels[0].app_secret
    signature = request.headers.get("X-Hub-Signature-256")
    if not app_secret or not whatsapp.verify_signature(raw_body, signature, app_secret):
        logger.warning("Rejected WhatsApp webhook call with invalid signature")
        return Response(status_code=401)

    # A coexistence number's sync (CHAT-TASK-023) is written whole before
    # anything is queued: Meta sends each sync once, so a write that fails is a
    # 500 with nothing queued, and Meta sends the whole call again. Whoever the
    # channel answers, its sync is kept.
    for change in changes:
        channel = found.get(change.phone_number_id)
        if channel is None or change.field not in coexistence.SYNC_FIELDS:
            continue
        if not channel.coexistence:
            logger.warning(
                "Did not keep a WhatsApp %s change for %r: its channel is not in coexistence",
                change.field,
                channel.phone_number_id,
            )
            continue
        try:
            await run_in_threadpool(coexistence.record, change.field, change.raw, channel)
        except Exception as failure:
            # The number and the kind of failure only: the change is customers' chats.
            logger.error(
                "Could not keep a coexistence sync for %r (%s); answering 500 so Meta sends it again",
                channel.phone_number_id,
                type(failure).__name__,
            )
            return Response(status_code=500)

    # A colleague's replies from the phone (CHAT-TASK-038), carried out before
    # anything is queued, by the same rule as the sync: one that fails is a 500
    # with nothing queued, and Meta sends the whole call again. Whatever
    # takeover the channel otherwise uses (Q-27).
    for change in changes:
        channel = found.get(change.phone_number_id)
        if channel is None or change.field != ECHO_FIELD:
            continue
        if not channel.coexistence:
            logger.warning(
                "Did not handle a WhatsApp %s change for %r: its channel is not in coexistence",
                change.field,
                channel.phone_number_id,
            )
            continue
        for item in change.echoes:
            # A customer the channel does not answer is left whole to the
            # colleagues, as their messages are (CHAT-TASK-018); an admin
            # number is no customer (CHAT-TASK-019). The channel only: not the
            # number, nor the echo id, which encodes it.
            to = item.get("to")
            if not allowlist.answers(channel, to) or admin_commands.is_admin(channel, to):
                logger.info(
                    "Left a WhatsApp echo on %r alone: outside its reply scope or to an admin number",
                    channel.phone_number_id,
                )
                continue
            try:
                await run_in_threadpool(echo.handle, item, channel)
            except Exception as failure:
                logger.error(
                    "Could not handle a WhatsApp echo for %r (%s); answering 500 so Meta sends it again",
                    channel.phone_number_id,
                    type(failure).__name__,
                )
                return Response(status_code=500)

    for change in changes:
        channel = found.get(change.phone_number_id)
        if channel is None:
            continue
        for message, contact in change.messages:
            # A colleague's management command (CHAT-TASK-019), before the
            # allowlist and whoever the channel answers: never the bot's.
            if admin_commands.is_admin(channel, message.get("from")):
                background_tasks.add_task(_handle_admin_command, message, channel)
                continue
            # A customer the channel does not answer is left whole to a
            # colleague (CHAT-TASK-018): no reply, no record, no count, nothing
            # to the CRM. The line names the channel only: not the customer's
            # number, nor the message id, which encodes that number.
            if not allowlist.answers(channel, message.get("from")):
                logger.info(
                    "Left a WhatsApp message on %r to a colleague: outside its reply scope",
                    channel.phone_number_id,
                )
                continue
            background_tasks.add_task(_handle_incoming_message, message, contact, channel)
        # Off the request like the messages are, so a slow Redis never holds up
        # Meta's callback (task 40.2). Every receipt, whoever the channel
        # answers -- but the answers to an admin number, which the CRM never
        # saw go out (CHAT-TASK-019). One of those that failed is said in the
        # log: Meta can take a message and fail it only after, and a colleague
        # not told that a customer waits (DESIGN_WAITING_NOTICE.md) shows
        # nowhere else.
        for status in change.statuses:
            if admin_commands.is_admin(channel, status.get("recipient_id")):
                if status.get("status") == "failed":
                    logger.error(
                        "Meta did not deliver a message to an admin number of channel %s (error %s)",
                        channel.id,
                        _error_codes(status),
                    )
                continue
            background_tasks.add_task(_forward_status, status, channel)

    return Response(status_code=200)


def _channels_for(numbers: set[str]) -> dict[str, resolve.ResolvedChannel]:
    """The active channel of each of `numbers` whose tenant is active too; the rest left out."""
    found = {}
    for number in sorted(numbers):
        channel = resolve.find_channel(number)
        if channel is not None and channel.status == "active" and channel.tenant_status == "active":
            found[number] = channel
    return found


def _changes(payload) -> list[_Change]:
    """Every change in a webhook call, or none when the call is not shaped like Meta's.

    A change whose value or metadata is missing or misshapen keeps an empty
    number, which no channel has.
    """
    if not isinstance(payload, dict):
        return []
    entries = payload.get("entry", [])
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        return []
    found: list[_Change] = []
    for entry in entries:
        changes = entry.get("changes", [])
        if not isinstance(changes, list) or not all(isinstance(change, dict) for change in changes):
            return []
        for change in changes:
            value = change.get("value")
            if not isinstance(value, dict):
                value = {}
            metadata = value.get("metadata")
            number = metadata.get("phone_number_id") if isinstance(metadata, dict) else None
            field = change.get("field")
            found.append(
                _Change(
                    phone_number_id=number if isinstance(number, str) else "",
                    messages=_messages_of(value),
                    statuses=_dicts(value.get("statuses")),
                    field=field if isinstance(field, str) else "",
                    raw=change,
                    echoes=_dicts(value.get("message_echoes")) if field == ECHO_FIELD else [],
                )
            )
    return found


def _error_codes(status: dict) -> str:
    """Meta's codes for why a receipt failed, and nothing of its words, which can quote a number."""
    codes = [error.get("code") for error in _dicts(status.get("errors"))]
    return ", ".join(str(code) for code in codes if isinstance(code, int)) or "unknown"


def _dicts(items) -> list[dict]:
    """The objects in a list Meta sent; anything else in it, or a list that is not one, is none."""
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _messages_of(value: dict) -> list[tuple[dict, dict]]:
    """Each inbound message of one change, paired with the contact block describing its sender."""
    contacts = _dicts(value.get("contacts"))
    return [(message, _contact_for(message, contacts)) for message in _dicts(value.get("messages"))]


# What Meta reports about a message we sent that the CRM shows. Anything else
# Meta adds later is skipped rather than guessed at.
FORWARDED_STATUSES = {"sent", "delivered", "read", "failed"}


def _forward_status(status: dict, channel: resolve.ResolvedChannel | None = None) -> None:
    """Pass one delivery receipt to the CRM, as a turn on the channel it came in on.

    Every one, without asking whether it is about a message the CRM has: a
    receipt for one it never saw comes back `ignored`, which is how the contract
    wants it. The recipient is a phone number or, for a customer who hid theirs,
    a BSUID -- `crm_events.visitor` tells the two apart -- and the second
    spelling is read too, the way `_identify` reads both of the sender's.
    """
    state = status.get("status")
    if state not in FORWARDED_STATUSES:
        return
    error = (status.get("errors") or [{}])[0] if state == "failed" else {}
    with resolve.serving(channel or resolve.turn_channel()):
        crm_events.enqueue(
            "delivery_status",
            crm_events.visitor(status.get("recipient_id"), status.get("recipient_user_id"), None),
            occurred_at=_meta_time(status),
            status={
                "wa_message_id": status.get("id"),
                "status": state,
                "error_code": error.get("code"),
                "error_title": error.get("title"),
            },
        )


def _meta_time(block: dict) -> float | None:
    """When Meta says something happened. It sends the Unix seconds as a string."""
    try:
        return float(block["timestamp"])
    except (KeyError, TypeError, ValueError):
        return None


def _extract_messages(payload: dict) -> list[tuple[dict, dict]]:
    """Each inbound message paired with the contact block describing its sender.

    The contact used to be dropped. It carries the two things a customer who has
    hidden their phone number is known by -- `user_id` and `profile.username` --
    and neither appears on the message itself, so throwing it away left nothing
    to identify such a sender with.

    Whatever number each came in on; the webhook itself goes change by change.
    """
    return [pair for change in _changes(payload) for pair in change.messages]


def _contact_for(message: dict, contacts: list[dict]) -> dict:
    """The contact entry describing this message's sender.

    Matched on `wa_id` where there is one to match. A batch normally carries a
    single contact, so one unambiguous entry is taken as the sender's rather
    than dropped for want of a phone number to match it by -- which is exactly
    the case where the phone number is the thing we do not have.
    """
    sender = message.get("from")
    if sender:
        matched = next((c for c in contacts if c.get("wa_id") == sender), None)
        if matched:
            return matched
    return contacts[0] if len(contacts) == 1 else {}


@dataclass(frozen=True)
class Sender:
    """Who wrote in, and what to write back to.

    `key` is both the identifier the record is filed under and the address a
    reply is sent to: the phone number wherever WhatsApp gives us one, and the
    BSUID for a customer who has hidden theirs. One value for both, because a
    record we can find and a customer we cannot answer is no better than neither.
    """

    key: str
    phone: str | None
    user_id: str | None
    username: str | None


def _identify(message: dict, contact: dict) -> Sender | None:
    """Work out who this message is from, or None if it cannot be told.

    The phone number is preferred over the BSUID even though the BSUID is always
    present and never changes. Keying on it would quietly undo the rest of the
    design: the back offices are searched by phone, the web chat in task 33 asks
    for a phone, and a BSUID is scoped to the business portfolio -- so moving
    portfolio, which this project has done once already, would reissue every id
    and forget every customer.
    """
    phone_number = message.get("from")
    profile = contact.get("profile") or {}
    # Meta's docs put the id on the message as `from_user_id` and on the contact
    # as `user_id`. Both are read: this cannot be tried against a live customer
    # yet, and guessing one spelling wrong means dropping the message.
    user_id = message.get("from_user_id") or contact.get("user_id")
    username = profile.get("username") or None
    name = profile.get("name") or None

    if phone_number:
        return Sender(key=phone_number, phone=phone_number, user_id=user_id, username=username or name)
    if user_id:
        return Sender(key=user_id, phone=None, user_id=user_id, username=username or name)
    return None


def _handle_incoming_message(
    message: dict, contact: dict | None = None, channel: resolve.ResolvedChannel | None = None
) -> None:
    """Answer one inbound message, the whole turn on `channel` (CHAT-TASK-013).

    Every send and upload in the turn that is given no channel -- the reply
    here, a file a tool puts up -- uses it through `resolve.turn_channel`.
    Without one the turn keeps whichever channel is already being served.
    """
    with resolve.serving(channel or resolve.turn_channel()):
        _answer(message, contact)


def _handle_admin_command(message: dict, channel: resolve.ResolvedChannel) -> None:
    """Carry out one admin number's command, the whole of it a turn on `channel` (CHAT-TASK-019)."""
    with resolve.serving(channel):
        admin_commands.handle(message)


def _answer(message: dict, contact: dict | None) -> None:
    _reminders.set([])
    try:
        # Before the work, not after it: a reply that strings together several
        # real ERP calls takes long enough that a silent chat reads as a hung
        # one, and the honest tool calls this project exists to show off would
        # be mistaken for the thing being slow. Deliberately outside
        # `dispatch_message`, which is contracted to send nothing itself --
        # under the gateway path it only returns payloads, and the indicator is
        # a side effect with a different lifetime from a reply.
        if _expects_the_bot(message, contact):
            whatsapp.send_typing_indicator(str(message.get("id") or ""))
        for payload in dispatch_message(message, contact):
            try:
                response = whatsapp.send_raw(payload)
            except whatsapp.WhatsAppSendError as refused:
                fallback = realestate.undelivered_form_fallback(payload)
                if fallback is None:
                    raise
                _say_instead_of_the_form(payload, fallback, refused)
            else:
                # A customer who hid their number is addressed by `recipient` alone.
                to = str(payload.get("to") or payload.get("recipient") or "")
                crm_events.outbound("ai_reply", payload, response)
                # Once Meta has it, and before the row moves on (F-5).
                if isinstance(payload, outbox.Unfiled):
                    _file_sent(to, payload)
                _last_message_now(to)
    except Exception as failure:
        logger.exception("Unhandled error processing WhatsApp message %s", message.get("id"))
        # The customer is looking at a chat where nothing arrived. Say so on the
        # console too: a log line is found afterwards, a console line is seen
        # while the room is still watching.
        events.emit(
            type=events.SEND_FAILED,
            tool="whatsapp.send",
            tool_use_id=str(message.get("id", "")),
            output=f"{type(failure).__name__}: {failure}",
            status="error",
        )
    finally:
        # After the replies, and whether or not they went (CHAT-TASK-068).
        _send_reminders()


def _expects_the_bot(message: dict, contact: dict | None) -> bool:
    """Whether to tell the customer the message was read and somebody is typing; Meta has the one call do both.

    Not while a person has the conversation: the customer would watch a bot
    type what never comes, and the colleague's phone may show as read what
    nobody has. Nor for what is not answered. Never raises: not known is not.
    """
    if _unanswered(message):
        return False
    try:
        sender = _identify(message, contact or {})
        return sender is not None and not _person_has_it(user_store.get(sender.key), sender.key)
    except Exception as error:
        logger.warning("who has the conversation was not read; no typing indicator (%s)", type(error).__name__)
        return False


def _file_sent(to: str, payload: dict) -> None:
    """A message Meta accepted that nothing filed when it was made, filed now (DESIGN_FULL_RECORD F-5).

    As the line the CRM's inbox shows for it, under the conversation on the
    customer's record as it reads now; no record, or one with no conversation
    id, is nothing filed. The audit log only: the history is the model's.
    A file is registered against its row as the original, by the id we
    uploaded it as (CHAT-TASK-147). Never raises: the kind of failure is a
    line of log, nothing of the customer's, and the messages after this one
    go all the same.
    """
    try:
        profile = user_store.get(to) if to else None
        if profile is None or not profile.conversation_id:
            return
        audit.begin_for(profile, audit.WHATSAPP)
        try:
            row_id = audit.record_message("assistant", crm_events.outbound_body(payload))
        finally:
            audit.close()
        media_arrival.register(row_id, resolve.turn_channel(), payload)
    except Exception as error:
        logger.error("a message we sent was not filed (%s)", type(error).__name__)


def _remind_later(engine, claims) -> None:
    """Keep the supervisors' reminders `claims` for `_answer` to send after the replies; none outside it."""
    pending = _reminders.get()
    if claims and pending is not None:
        pending.append((engine, tuple(claims)))


def _send_reminders() -> None:
    """Send the reminders this message's turn kept, and forget them. Never raises."""
    pending = _reminders.get() or []
    _reminders.set(None)
    for engine, claims in pending:
        try:
            followup.remind(engine, claims)
        except Exception as error:  # the customer has had their replies; a reminder is never worth more
            logger.error("the supervisors' reminders were not sent (%s)", type(error).__name__)


def _say_instead_of_the_form(payload: dict, fallback: Localized, refused: Exception) -> None:
    """Meta would not deliver a form: ask for the same details in the chat.

    Here in the send loop, because this is the first moment anybody knows. The
    model's turn ended when it wrote "a form is coming", and on 2026-09-13 Meta
    refused every Flow this account sent (#139000, Blocked by Integrity) -- so
    without this the customer was told about a form that never came and then
    heard nothing at all.

    Three things happen, and each is for a different reader. The customer gets
    the question in the chat. The model gets the same line in the history, so
    their answer arrives in a conversation that already says the form failed and
    it books with `book_property_viewing` instead of waiting for a submission.
    And the console gets SEND_FAILED anyway: the fallback worked, but the room
    should still see that Meta said no, because that is a fact about the account
    and not about this one customer.
    """
    to = str(payload.get("to") or payload.get("recipient") or "")
    events.emit(
        type=events.SEND_FAILED,
        tool="whatsapp.send",
        tool_use_id="flow",
        output=f"{type(refused).__name__}: {refused}",
        status="error",
    )
    logger.warning("a booking form to %s was refused, asking in chat instead: %s", to, refused)
    if not to:
        return

    profile = user_store.get(to)
    if _person_has_it(profile, to):
        # The same rule `_canned` keeps: a person has this conversation, and a
        # canned line from the bot is the join made visible.
        logger.info("not sending the form fallback to %s: a person has it", to)
        return

    text = fallback.pick(profile.language if profile else None)
    said = whatsapp.build_text_message(to, text)
    crm_events.outbound("ai_reply", said, whatsapp.send_raw(said))
    _last_message_now(to)
    if profile is None:
        return
    profile.add_message("assistant", text)
    user_store.save(profile)
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        audit.record_message("assistant", text)
    finally:
        audit.close()


def dispatch_message(message: dict, contact: dict | None = None) -> list[dict]:
    """Process one raw Meta message object and return the reply payload(s) to send.

    Builds payloads rather than calling whatsapp.send_* itself: the caller sends them.

    Run as a turn of `handover`'s own, so the check after the model answers can
    tell a round this message's turn started itself from one a person started
    meanwhile (see `handover.turn`). One message inside another's turn gets its own.

    The row this message is filed as on arrival is this message's only: none
    to begin with, and none once it is handled, however that went.
    """
    audit.forget_arrival()
    try:
        with handover.turn():
            return _dispatch_message(message, contact)
    finally:
        audit.forget_arrival()


def _dispatch_message(message: dict, contact: dict | None) -> list[dict]:
    """`dispatch_message`, in its handover turn."""
    message_id = message.get("id")
    sender = _identify(message, contact or {})
    if not message_id or sender is None:
        # Used to be a bare `return []`. A message we cannot attribute is a
        # customer writing into silence, and the only class of inbound failure
        # left that said nothing at all -- so it says something now, including
        # which fields did arrive, since the shape of these payloads is changing
        # under us as Meta rolls usernames out.
        logger.error(
            "Could not tell who sent WhatsApp message %s; message keys=%s contact keys=%s",
            message_id,
            sorted(message),
            sorted(contact or {}),
        )
        events.emit(
            type=events.SEND_FAILED,
            tool="whatsapp.receive",
            tool_use_id=str(message_id or ""),
            output="could not identify the sender: no phone number and no user id",
            status="error",
        )
        return []

    # Everything the console hears about this message from here on is this
    # customer's -- the voice or photo download that runs before the turn opens,
    # the model's tool calls, and the send loop in _handle_incoming_message after
    # this returns (same context). Not reset on the way out, like the outbox: the
    # next message gets a context of its own. See events.set_customer.
    events.set_customer(sender.key)

    # A tool that produces a file cannot send it: this function is the one place
    # that decides what goes out, and the gateway path below returns payloads
    # rather than sending them. So a tool leaves the file here and it travels
    # with the reply. Opened per message, so nothing can leak into the next one.
    outbox.begin()
    # And the same again for something a tool wants said a minute from now, when
    # there is no reply left to put it in. Opened here rather than in
    # `_handle_text_message` so that a tool can tell, from anywhere in the turn,
    # whether this conversation is one that can be followed up at all.
    notify.begin()

    if session_store.is_duplicate_message(message_id):
        logger.info("Skipping duplicate WhatsApp message %s", message_id)
        return []

    # First, so the row filed next names the bot too.
    _settle_bot(sender, message)
    # Filed before anything decides who answers it (DESIGN_FULL_RECORD F-1):
    # over the cap, with a colleague, unreadable or of a kind nothing reads,
    # every message the customer sent is on the record.
    _file_arrival(sender, message)

    # Before the cap and everything else, so every message the customer sent
    # moves the conversation on, whatever comes of it (7.4 step 1), and the
    # moment they wrote with it (CHAT-TASK-075).
    started = time.monotonic()
    _last_message_now(sender.key, customer_message=message)

    msg_type = message.get("type")
    unanswered = _unanswered(message)
    over_limit = not unanswered and not session_store.check_and_increment_daily_count(sender.key)
    # Heard before anything else so the CRM gets the words rather than "a voice
    # note" (Kelvin, 2026-10-12) -- and not for a customer over the cap, who was
    # never transcribed: transcription is paid for per minute.
    spoken = ""
    if msg_type == "audio" and not over_limit:
        spoken = _transcribe_voice_note(message.get("audio") or {})
    # The one place a customer's message goes to the CRM (task 40.2): after the
    # duplicate check, so Meta's retry of the same message is not pushed twice,
    # and before the cap, because a customer the cap turns away is still a
    # visitor the CRM should see. Under the key the record is filed by, which
    # names the conversation's row (CHAT-TASK-098).
    crm_events.enqueue(
        "customer_message",
        crm_events.visitor(sender.phone, sender.user_id, sender.username),
        occurred_at=_meta_time(message),
        key_id=_filing_key(sender.key),
        message={"wa_message_id": message_id, "body": _customer_message_body(message, spoken)},
    )

    if unanswered:
        return []

    if over_limit:
        logger.info("Rate limit hit for %s", sender.key)
        return _canned(sender, RATE_LIMIT_MESSAGE, (message.get("text") or {}).get("body", ""))

    # The one place a message answers the category menu (7.4 step 2), whatever
    # its type; its line goes out ahead of everything else this message gets,
    # and then the message goes on as any other.
    try:
        told, keywords = _answer_the_menu(sender, message, spoken)
        return told + _dispatch_by_type(sender, message, spoken, keywords)
    finally:
        # A message slow to hear, download or answer may reach the record after
        # the page's second read: the row is moved on once more, and the page
        # reads again (CHAT-TASK-141). Not the customer's moment: that is set.
        if time.monotonic() - started >= SLOW_MESSAGE_SECONDS:
            _last_message_now(sender.key)


def _file_arrival(sender: Sender, message: dict) -> None:
    """The customer's message, filed the moment it arrives as `message_lines` words it (F-1, F-3).

    Under their record's conversation: a customer with no record is given one,
    with who they are, and one with no conversation id is given one, both saved
    so the steps after file under the same. A record that has both is not
    written here, so nothing another message saved meanwhile is undone. Two
    messages from a stranger at the same moment may each mint an id; the one
    saved last stands, and the other message's row stays under the other id
    (accepted: the workbench reads by customer). The row is remembered for the
    rest of this message (`audit.arrive`), and the original the message
    carries registered against it (CHAT-TASK-147): a row only written later,
    the first write having failed, has none. Never raises: whatever fails is
    a line of log, and the message is handled all the same.
    """
    try:
        line = message_lines.line_of(message)
        if line is None:
            return
        content, source = line
        profile = user_store.get(sender.key)
        created = profile is None
        if created:
            profile = user_store.get_or_create(sender.key)
            _remember_identity(profile, sender)
        minted = not profile.conversation_id
        audit.begin_for(profile, audit.WHATSAPP)
        try:
            if created or minted:
                user_store.save(profile)
            row_id = audit.arrive(content, source, rewrite=_rewritten_later(message))
        finally:
            audit.close()
        media_arrival.register(row_id, resolve.turn_channel(), message)
    except Exception as error:
        # The kind of failure only: nothing of the customer's.
        logger.error("a customer's message was not filed on arrival (%s)", type(error).__name__)


def _channel_bot() -> str | None:
    """The key of the one bot that answers the turn's channel; None where the customer picks one off the menu."""
    channel = resolve.turn_channel()
    return channel.bot_key if channel is not None and channel.bot_selection == resolve.SINGLE else None


def _find_bot(bot_id: str) -> BotConfig | None:
    """The bot `bot_id` of the channel's tenant where the channel has one bot, of the industry demo elsewhere."""
    if _channel_bot() is None:
        return get_bot(bot_id)
    return tenant_bot(resolve.turn_channel().tenant_slug, bot_id)


def _settle_bot(sender: Sender, message: dict) -> None:
    """On a channel with one bot, the customer's record says that bot, before anything asks which they picked.

    So nobody there meets the demo list. Written once, at their first message
    or after the channel was given another bot. Not for what is not answered.
    """
    key = _channel_bot()
    if key is None or _unanswered(message):
        return
    profile = user_store.get_or_create(sender.key)
    if profile.bot_id == key:
        return
    _remember_identity(profile, sender)
    profile.bot_id = key
    user_store.save(profile)


def _unanswered(message: dict) -> bool:
    """Whether nothing is said to `message`, whoever has the conversation.

    A message taken back, and an edit with no words we can read; and on a
    channel with one bot a reaction and Meta's own notices, since a thumbs-up
    on what we said is no question. On the menu's channel those two are as ever.
    """
    kind = message.get("type")
    if kind == message_lines.EDIT:
        return not message_lines.edited_words(message)
    return kind == message_lines.REVOKE or (_channel_bot() is not None and kind in ("system", "reaction"))


def _is_menu(text: str) -> bool:
    """Whether `text` asks for the demo list; never on a channel with one bot, where `menu` is a word like any other."""
    return _channel_bot() is None and text.strip().lower() in MENU_KEYWORDS


def _rewritten_later(message: dict) -> bool:
    """Whether a later step's words take the place of the row filed on arrival: a voice note's, a form's."""
    kind = message.get("type")
    if kind == "audio":
        return True
    block = message.get("interactive")
    return kind == "interactive" and isinstance(block, dict) and block.get("type") == "nfm_reply"


def _dispatch_by_type(sender: Sender, message: dict, spoken: str, keywords: str) -> list[dict]:
    """`_dispatch_message` from the message's type on; `keywords` as `_handle_text_message` takes it."""
    msg_type = message.get("type")

    if msg_type == "interactive":
        return _handle_interactive_reply(sender, message.get("interactive", {}), keywords)

    if msg_type == "audio":
        if not spoken:
            return _canned(sender, VOICE_UNREADABLE_MESSAGE)
        # From here it is a text message and nothing downstream is told otherwise:
        # "menu" said out loud resets the demo, a spoken product name searches the
        # ERP, and the history the model reads holds the words, not the audio.
        return _handle_text_message(sender, spoken, source=audit.VOICE, keywords=keywords)

    if msg_type == "image":
        block = message.get("image") or {}
        photo = _fetch_photo(block)
        if photo is None:
            return _canned(sender, IMAGE_UNREADABLE_MESSAGE, str(block.get("caption") or ""))
        # The picture travels beside the turn, not inside it: what the history
        # keeps is the caption under a marker, which is all the model can use on
        # a later turn anyway.
        return _handle_text_message(
            sender,
            _photo_text(str(block.get("caption") or "")),
            source=audit.IMAGE,
            image=photo,
            their_words=str(block.get("caption") or ""),
            keywords=keywords,
        )

    if msg_type == "document":
        block = message.get("document") or {}
        document = _fetch_document(block)
        if document is None:
            return _canned(sender, DOCUMENT_UNREADABLE_MESSAGE, str(block.get("caption") or ""))
        # Filed before the turn runs, because this is not a one-turn attachment:
        # every message from here on hangs it back on the line below until the
        # customer sends another file or starts the demo over.
        doc_store.remember(sender.key, document)
        # The caption is theirs; the filename in the marker is not, and
        # "Quotation_2026.pdf" would read as English.
        return _handle_text_message(
            sender,
            document.marker,
            source=audit.DOCUMENT,
            their_words=str(block.get("caption") or ""),
            keywords=keywords,
        )

    if msg_type == message_lines.EDIT:
        # Answered as a message of its own, since what it changed may matter:
        # five where it said three. The words alone are theirs, not our marker.
        words = message_lines.edited_words(message)
        return _handle_text_message(
            sender, f"{message_lines.EDITED_MARKER} {words}", their_words=words, keywords=keywords
        )

    if msg_type != "text":
        logger.info("Ignoring unsupported message type '%s' from %s", msg_type, sender.key)
        # Someone who has not picked a demo yet -- a stranger, or anyone back at
        # the menu -- gets the menu, whatever their first word was. A sticker is
        # as likely an opener as "hi", and "I can't read this" is the
        # wrong first thing to tell a person we have never spoken to. The
        # record is the one filed on arrival (`_file_arrival`); none, where that
        # could not be written. What the menu files for the message is what was
        # filed on arrival, and nothing for a reaction taken back or a notice of
        # Meta's: neither was filed at all.
        profile = user_store.get(sender.key)
        if not _person_has_it(profile, sender.key) and (profile is None or profile.bot_id is None):
            their_line, source = message_lines.line_of(message) or ("", audit.OTHER)
            return _menu(sender, their_line, source)
        return _canned(sender, UNSUPPORTED_TYPE_MESSAGE)

    text = message.get("text", {}).get("body", "")
    return _handle_text_message(sender, text, keywords=keywords)


def _assigning() -> bool:
    """Whether the channel of the turn assigns, as this turn resolved it (up to `resolve.CACHE_SECONDS` old)."""
    channel = resolve.turn_channel()
    return channel is not None and channel.assignment_enabled


def _menu_words(message: dict, spoken: str) -> dict | None:
    """What of this message answers the category menu, as `intake.answer_menu` takes it; None for `menu`.

    The customer's own words only: a text's body, a voice note's transcript,
    a photo's or a file's caption, an edit's new words, the title of a button
    or list row tapped
    -- or a row of the category menu itself, by its id. Nothing else is
    theirs, so a sticker or a form is `text` None. A text or a voice note
    that is `menu` whole is `menu`, not an answer, even where a category
    shares the name: that one can still be tapped or picked by its number
    (7.1 says nothing of it; decided so on purpose, CHAT-TASK-068).
    """
    kind = message.get("type")
    block = message.get(kind) or {}
    if kind == "interactive":
        reply_type = block.get("type")
        selected = (block.get(reply_type) or {}) if reply_type in ("list_reply", "button_reply") else {}
        title = str(selected.get("title") or "")
        if grouping.category_of_row(selected.get("id")) is not None:
            return {"row_id": selected["id"], "row_title": title}
        said = title
    elif kind == "text":
        said = str(block.get("body") or "")
    elif kind == "audio":
        said = spoken
    elif kind in ("image", "document"):
        said = str(block.get("caption") or "")
    elif kind == message_lines.EDIT:
        said = message_lines.edited_words(message)
    elif kind == "button":
        said = str(block.get("text") or "")
    else:
        said = ""
    if kind in ("text", "audio") and _is_menu(said):
        return None
    return {"text": said if said.strip() else None}


def _answer_the_menu(sender: Sender, message: dict, spoken: str) -> tuple[list[dict], str]:
    """This message as the answer to the category menu, when the menu is out (7.4 step 2, CHAT-TASK-068).

    Returns the line to send ahead of everything else -- 分到了同事 or 进了队列
    -- and what the keywords still are to the message (`KEYWORDS`,
    `NO_KEYWORDS`, `GROUPED`). On a channel that does not assign, with no
    database, or with the menu not out, nothing is changed and nothing said.
    The record is saved, its language read from this message (a tap: the
    record's own), before the model may be asked; the line goes onto the
    record as read again after, ahead of the message itself, and into the
    audit log. A result that came to nothing (void) says nothing, and the
    message is not taken as asking for a person; one that failed is the
    message's as it would have been. Then the message is dispatched as ever,
    and the conversation as it stands says whether the bot answers it.
    """
    channel = resolve.turn_channel()
    if channel is None or not channel.assignment_enabled:
        return [], KEYWORDS
    words = _menu_words(message, spoken)
    if words is None:
        return [], KEYWORDS
    try:
        engine = tenancy_db.runtime_engine()
    except tenancy_db.InstanceError:
        # The reading further on finds no database either, and keeps the bot quiet (D-1).
        return [], KEYWORDS
    customer_ref = identity(sender.key)
    if answering.read(channel.id, customer_ref, _now(), engine=engine).situation != answering.MENU_OUT:
        return [], KEYWORDS

    profile = user_store.get_or_create(sender.key)
    _remember_identity(profile, sender)
    if message.get("type") not in ("interactive", "button"):
        language.remember(profile, words.get("text") or "")
    user_store.save(profile)
    answer = intake.answer_menu(
        engine, tenant_id=channel.tenant_id, channel_id=channel.id, customer_ref=customer_ref, clock=_now, **words
    )
    logger.info("on channel %s: the category menu answered, %s", channel.id, answer.outcome)
    if answer.outcome == intake.VOID:
        return [], NO_KEYWORDS
    if answer.outcome not in (intake.ASSIGNED, intake.QUEUED):
        return [], KEYWORDS
    _remind_later(engine, answer.claims)
    return _tell(sender, user_store.get(sender.key) or profile, answer), GROUPED


def _tell(sender: Sender, profile, answer: intake.Answer) -> list[dict]:
    """What `answer` says to the customer, as the message to send; filed as sent, history and audit log.

    A section 11 line in the record's language, or the category menu, filed
    as the line the CRM's inbox shows for it -- as the demo list is. Nothing
    to say is nothing filed.
    """
    spoken = _spoken(sender, answer, profile.language)
    if spoken is None:
        return []
    payload, said = spoken
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        profile.add_message("assistant", said)
        audit.record_message("assistant", said)
        user_store.save(profile)
    finally:
        audit.close()
    return [payload]


def _spoken(sender: Sender, answer: intake.Answer, language: str | None) -> tuple[dict, str] | None:
    """What `answer` says, as the message to send and the line it is filed as; None for nothing to say."""
    if answer.say is None:
        return None
    if answer.say == intake.SAY_MENU:
        try:
            payload = customer_texts.menu_message(sender.key, answer.menu, language)
        except whatsapp.UnsendableMessage:
            logger.error("conversation %s: a category menu with no row in it was not sent", answer.conversation_id)
            return None
        return payload, crm_events.outbound_body(payload)
    said = intake.LINES[answer.say].pick(language)
    return whatsapp.build_text_message(sender.key, said), said


def _customer_message_body(message: dict, spoken: str) -> str:
    """A customer's message as the line the CRM's inbox shows (task 40.2).

    The CRM keeps text only, so media becomes a marker and whatever words came
    with it. A tapped button or list row is what the customer saw on it, the
    title, not our id for it.
    """
    kind = message.get("type")
    block = message.get(kind) or {}
    if kind == "text":
        return block.get("body", "")
    if kind == "image":
        return " ".join(part for part in ("[image]", block.get("caption")) if part)
    if kind == "document":
        return " ".join(part for part in ("[document]", block.get("filename"), block.get("caption")) if part)
    if kind == "audio":
        return " ".join(part for part in ("[voice]", spoken) if part)
    if kind == "interactive":
        reply_type = block.get("type")
        if reply_type == "nfm_reply":
            return "[form]"
        return (block.get(reply_type) or {}).get("title") or f"[{reply_type}]"
    if kind == "button":
        return block.get("text") or "[button]"
    return f"[{kind or 'unknown'}]"


def _transcribe_voice_note(audio: dict) -> str:
    """What the customer said, or "" if we could not tell.

    The console line this leaves behind is the point of the feature as much as the
    reply is: the customer hears nothing happen, while the room watching the
    second screen sees the sentence the bot heard before it acts on it.
    """
    media_id = audio.get("id")
    if not media_id:
        logger.error("Audio message arrived with no media id: keys=%s", sorted(audio))
        events.emit(
            type=events.SEND_FAILED,
            tool=VOICE_TOOL,
            tool_use_id="",
            output="audio message carried no media id",
            status="error",
        )
        return ""

    events.emit(
        type=events.TOOL_START,
        tool=VOICE_TOOL,
        tool_use_id=media_id,
        input={"mime_type": audio.get("mime_type", "")},
    )
    started = time.monotonic()
    try:
        media = whatsapp_media.fetch_media(media_id)
        spoken = transcribe.transcribe(media.content, media.mime_type)
    except (whatsapp_media.MediaError, transcribe.TranscriptionError) as failure:
        logger.exception("Could not transcribe voice note %s", media_id)
        events.emit(
            type=events.TOOL_END,
            tool=VOICE_TOOL,
            tool_use_id=media_id,
            output=f"{type(failure).__name__}: {failure}",
            duration_ms=int((time.monotonic() - started) * 1000),
            status="error",
        )
        return ""

    events.emit(
        type=events.TOOL_END,
        tool=VOICE_TOOL,
        tool_use_id=media_id,
        # An empty transcript is a successful call that heard nothing, and on a
        # screen a blank line reads as a bug rather than as silence.
        output=(spoken or NOTHING_AUDIBLE)[: llm.MAX_CONSOLE_OUTPUT_CHARS],
        duration_ms=int((time.monotonic() - started) * 1000),
        status="ok",
    )
    return spoken


def _photo_text(caption: str) -> str:
    """A photo as the line that stands in for it in the transcript.

    One string doing both jobs, so there is no branch: it is the text block sent
    alongside the picture this turn, and it is what stays in the history once the
    picture is gone. The marker also keeps a photo captioned "menu" from resetting
    the demo -- `MENU_KEYWORDS` matches the whole message and this is never one.
    """
    return f"{PHOTO_MARKER} {caption}".strip() if caption.strip() else PHOTO_MARKER


def _fetch_photo(image: dict) -> llm.Image | None:
    """The picture the customer sent, or None if we cannot put it before the model.

    The console line is half the point, as with a voice note: the customer sees
    only a pause, while the room watching the second screen sees the file arrive
    with its type and size before anything is said about it.
    """
    media_id = image.get("id")
    if not media_id:
        logger.error("Image message arrived with no media id: keys=%s", sorted(image))
        events.emit(
            type=events.SEND_FAILED,
            tool=IMAGE_TOOL,
            tool_use_id="",
            output="image message carried no media id",
            status="error",
        )
        return None

    events.emit(
        type=events.TOOL_START,
        tool=IMAGE_TOOL,
        tool_use_id=media_id,
        input={"mime_type": image.get("mime_type", "")},
    )
    started = time.monotonic()
    try:
        media = whatsapp_media.fetch_media(media_id)
    except whatsapp_media.MediaError as failure:
        logger.exception("Could not download image %s", media_id)
        _end_image_span(media_id, started, f"{type(failure).__name__}: {failure}", "error")
        return None

    # Checked after the download rather than off the webhook's `mime_type`,
    # because the type Meta reports on the metadata hop is the one the bytes
    # actually came with -- and the model is the party that gets to refuse.
    media_type = llm.image_media_type(media.mime_type)
    if not media_type:
        logger.error("Image %s is of unreadable type '%s'", media_id, media.mime_type)
        _end_image_span(
            media_id, started, f"cannot read an image of type '{media.mime_type}'", "error"
        )
        return None

    _end_image_span(media_id, started, f"{media_type}, {len(media.content)} bytes", "ok")
    return llm.Image(data=media.content, media_type=media_type)


def _document_text(filename: str, caption: str) -> str:
    """A file as the line that stands in for it in the transcript.

    The filename is in it because this line has a second job the photo marker
    does not have: it is what the PDF is hung back on every turn afterwards, so
    two different files cannot share it. It also reads as what happened -- "the
    customer sent price-list.pdf" -- to anyone reading the transcript later.
    """
    return " ".join(part for part in (DOCUMENT_MARKER, filename, caption.strip()) if part)


def _fetch_document(document: dict) -> llm.Document | None:
    """The file the customer sent, or None if we cannot put it before the model.

    Held to its own size cap rather than the photo's: see
    `settings.whatsapp_document_max_bytes`.
    """
    media_id = document.get("id")
    if not media_id:
        logger.error("Document message arrived with no media id: keys=%s", sorted(document))
        events.emit(
            type=events.SEND_FAILED,
            tool=DOCUMENT_TOOL,
            tool_use_id="",
            output="document message carried no media id",
            status="error",
        )
        return None

    filename = str(document.get("filename") or "").strip()
    events.emit(
        type=events.TOOL_START,
        tool=DOCUMENT_TOOL,
        tool_use_id=media_id,
        input={"mime_type": document.get("mime_type", ""), "filename": filename},
    )
    started = time.monotonic()
    try:
        media = whatsapp_media.fetch_media(
            media_id, max_bytes=settings.whatsapp_document_max_bytes
        )
    except whatsapp_media.MediaError as failure:
        logger.exception("Could not download document %s", media_id)
        _end_document_span(media_id, started, f"{type(failure).__name__}: {failure}", "error")
        return None

    # After the download, for the same reason a photo's type is: what Meta put on
    # the webhook and what the bytes actually are can differ, and the second one
    # is what the API answers to.
    if not llm.document_media_type(media.mime_type):
        logger.error("Document %s is of unreadable type '%s'", media_id, media.mime_type)
        _end_document_span(
            media_id, started, f"cannot read a document of type '{media.mime_type}'", "error"
        )
        return None

    # A file Meta sent us with no name still has to be called something: the
    # citations under the reply are labelled with it.
    filename = filename or f"{media_id}.pdf"
    _end_document_span(media_id, started, f"{filename}, {len(media.content)} bytes", "ok")
    return llm.Document(
        data=media.content,
        filename=filename,
        marker=_document_text(filename, str(document.get("caption") or "")),
    )


def _end_document_span(media_id: str, started: float, output: str, status: str) -> None:
    events.emit(
        type=events.TOOL_END,
        tool=DOCUMENT_TOOL,
        tool_use_id=media_id,
        output=output[: llm.MAX_CONSOLE_OUTPUT_CHARS],
        duration_ms=int((time.monotonic() - started) * 1000),
        status=status,
    )


def _end_image_span(media_id: str, started: float, output: str, status: str) -> None:
    events.emit(
        type=events.TOOL_END,
        tool=IMAGE_TOOL,
        tool_use_id=media_id,
        output=output[: llm.MAX_CONSOLE_OUTPUT_CHARS],
        duration_ms=int((time.monotonic() - started) * 1000),
        status=status,
    )


def _start_over(sender: Sender, *, by_menu: bool = False) -> bool:
    """Put this customer back at the demo menu, without forgetting them.

    The conversation goes; the customer record stays, which is the whole
    difference between "menu" and never having written in. A stranger who opens
    with "menu" has the record their message was filed under on arrival
    (`_file_arrival`), and it is cleared like anyone's; with none, where that
    could not be written, there is nothing to clear.

    On a channel that assigns (CHAT-TASK-067), `menu` itself (`by_menu`) ends
    the round going on with the workbench's 结束一轮, by the customer's
    reference, record or none; a demo retired under them ends nothing, and a
    round in the queue stays there. A round that could not be ended is False,
    with nothing cleared: the menu is not sent over a colleague who may have
    the conversation by now (D-1), and the customer can send `menu` again.
    """
    channel = resolve.turn_channel()
    assigning = channel is not None and channel.assignment_enabled
    if assigning and by_menu:
        try:
            ended = inbound.end_round(
                tenancy_db.runtime_engine(),
                tenant_id=channel.tenant_id,
                channel_id=channel.id,
                customer_ref=identity(sender.key),
                now=_now(),
                actor_kind=rounds.SYSTEM,
                reason=MENU_REASON,
            )
        except (inbound.InboundUnavailable, tenancy_db.InstanceError) as error:
            # The channel and the kind of failure only: not the customer.
            logger.error(
                "menu on channel %s: the round was not ended (%s); no menu sent, nothing cleared",
                channel.id,
                type(error).__name__,
            )
            return False
        # Switched off since the channel was read: the handover's, as on any other.
        assigning = ended.applies
    # Not part of the record, so it has to be dropped by name. A fresh demo that
    # could still quote the last one's PDF is not a fresh demo.
    doc_store.forget(sender.key)
    profile = user_store.get(sender.key)
    if profile is None:
        return True
    profile.bot_id = None
    profile.history.clear()
    # Whatever they pick next is a new transcript.
    profile.conversation_id = None
    # And whoever was holding it does not hold the next one. Without this a
    # customer who typed `menu` while a person had them would be shown the demo
    # list and then met with silence for every message after it, because the
    # flag outlived the conversation it belonged to.
    if not assigning:
        handover.end(profile)
    user_store.save(profile)
    return True


def _now() -> datetime:
    """The moment, as the conversation table keeps one: the container's local time, no timezone."""
    return datetime.now()


# A customer's message whose handling took this long moves the last message on
# again once it is done (CHAT-TASK-141). Under the page's read again ten
# seconds after a change, so a message filed after that read is still shown.
SLOW_MESSAGE_SECONDS = 5.0


# The message types that move the last message on but not the moment the customer wrote.
NOT_CUSTOMER_WRITING = frozenset({"system", "reaction", message_lines.EDIT, message_lines.REVOKE})


def _customer_wrote_at(message: dict, now: datetime) -> datetime | None:
    """When the customer wrote `message`, for the 24-hour window (CHAT-TASK-075, D-30); None for no writing of theirs.

    Meta's moment in the container's local time. One missing, unreadable, that
    cannot be converted, or later than `now` is `now`. A `system` message is
    not the customer's words, and a reaction, an edit and a message taken back
    are not taken to open the window: Meta's documents say a message or a call
    does, and say nothing of them.
    """
    if message.get("type") in NOT_CUSTOMER_WRITING:
        return None
    seconds = _meta_time(message)
    if seconds is None or not math.isfinite(seconds):
        return now
    try:
        wrote = datetime.fromtimestamp(seconds)
    except (OverflowError, OSError, ValueError):
        return now
    return min(wrote, now)


def _last_message_now(key: str, customer_message: dict | None = None) -> None:
    """Move the conversation's last message on to now (CHAT-TASK-063, 7.4 step 1).

    Given the customer's own message, the moment they wrote it too
    (`_customer_wrote_at`); for anything else said in the conversation, not.
    On a workbench channel only, assigning or not; elsewhere nothing is read or
    written. A failure is a line of log without the customer, and the message
    in hand goes on all the same.
    """
    channel = resolve.turn_channel()
    if channel is None or channel.handover != conversation_store.WORKBENCH or not key:
        return
    try:
        now = _now()
        customer_at = None if customer_message is None else _customer_wrote_at(customer_message, now)
        if customer_at is None:
            conversation_store.message_at(channel, identity(key), now)
        else:
            conversation_store.message_at(channel, identity(key), now, customer_at=customer_at)
    except Exception as error:
        logger.warning(
            "on channel %s: the last message's moment was not moved on (%s)", channel.id, type(error).__name__
        )


def _filing_key(key: str) -> str | None:
    """The key a record of `key` is filed under; None for one that files under nothing."""
    try:
        return identity(key)
    except ValueError:
        return None


def _remember_identity(profile, sender: Sender) -> None:
    """Bring the record level with what this message just told us.

    A username is filled in as the display name only where we have nothing
    better. It is what a customer with no phone number is called, and being
    greeted by their own handle is the difference between being recognised and
    being addressed as nobody -- but a name they gave us in conversation
    outranks a handle they may change tomorrow.
    """
    profile.phone = sender.phone or profile.phone
    profile.user_id = sender.user_id or profile.user_id
    profile.username = sender.username or profile.username
    if not profile.display_name and sender.username:
        profile.display_name = sender.username


def _person_has_it(profile, key: str | None = None) -> bool:
    """Whether a person has this conversation, so the bot says nothing: the one
    place every path through this module asks (CHAT-TASK-021).

    Asked of `answering.silent` (CHAT-TASK-067). On a channel that does not
    assign that is whether a round is in progress, as it always was, and a
    stranger is asked nothing. On one that assigns it is 6.1 read by the
    customer's reference -- `key`, else the record's -- with a record or
    without: the bot answers with no round going on and in the queue, and a
    conversation that cannot be read is not answered (D-1). The timed pushes
    in `notify` and the console's reply keep checks of their own.
    """
    if key is None:
        key = profile.key_id if profile is not None else ""
    return answering.silent(key, profile)


def _canned(sender: "Sender", message: Localized, their_words: str = "") -> list[dict]:
    """One of the bot's own apologies -- unless a person has the conversation.

    Every one of these sits on a path that returns before `_handle_text_message`
    and therefore before the handover check inside it: a sticker, a voice note
    that would not transcribe, a photo that would not download, the daily cap.
    A cold review found all five, and they are the worst possible thing for the
    bot to say while somebody is typing, because they are the sentences that
    announce there is a bot. "I can't read this type of message" arriving in the
    middle of a human conversation is the join made visible in one line.

    In the language of `their_words` if this message had any we can read, else
    the one on their record, else all three (task 38.1). Nothing is filed here:
    the customer's message was filed on arrival (`_file_arrival`), and the
    apology is filed by `_answer` once Meta has it (`outbox.Unfiled`) -- the
    audit log only, never the history.
    """
    profile = user_store.get(sender.key)
    if _person_has_it(profile, sender.key):
        logger.info("swallowing a canned reply to %s: a person has it", sender.key)
        return []
    known = language.detect(their_words) or (profile.language if profile else None)
    return [outbox.Unfiled(whatsapp.build_text_message(sender.key, message.pick(known)))]


def _asked_for_a_person(text: str) -> bool:
    """Whether the customer has asked to stop talking to a machine.

    Matched inside the message rather than against the whole of it, unlike
    `menu`: nobody types this on its own, they type "can I speak to a human
    please". See `HUMAN_REQUEST` for what three rounds of review taught this about
    being wrong in each direction.
    """
    said = " ".join(text.split())
    return HUMAN_REQUEST.search(said) is not None and NOT_OURS_TO_JUDGE.search(said) is None


def _record_while_silent(profile, text: str, source: str, reply: str = "") -> None:
    """File a turn the bot is not answering.

    The transcript has to be whole whoever was typing -- it is the thing the
    console reads back and the thing the model is replayed when it gets the
    conversation back. A customer who explained their problem to a person and
    then finds the bot has never heard of it has been handed back badly.
    """
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        profile.add_message("user", text)
        audit.record_message("user", text, source)
        if reply:
            profile.add_message("assistant", reply)
            audit.record_message("assistant", reply)
        user_store.save(profile)
    finally:
        audit.close()


def _handle_text_message(
    sender: Sender,
    text: str,
    source: str = audit.TEXT,
    image: llm.Image | None = None,
    their_words: str | None = None,
    keywords: str = KEYWORDS,
) -> list[dict]:
    """`their_words` is what the customer wrote themselves, when `text` is not
    all theirs: a photo's caption without our marker, a file's caption without
    its filename, nothing at all for a button they tapped. Left out, it is `text`.

    `keywords`: whether `menu` and asking for a person are read in `text` --
    `KEYWORDS`, as ever; `NO_KEYWORDS`, neither; `GROUPED`, the message just
    set the group, and asking for a person in it is only recorded.
    """
    if keywords == KEYWORDS and _is_menu(text):
        logger.info("Menu reset requested by %s", sender.key)
        if not _start_over(sender, by_menu=True):
            return []
        return _menu(sender, text, source)

    profile = user_store.get_or_create(sender.key)
    # The record as read, before this turn changes anything: on a channel that
    # assigns, what the turn changed is told from what it did not by this
    # (CHAT-TASK-069, `_Filing`).
    base = copy.deepcopy(profile)
    _remember_identity(profile, sender)
    # Before anything answers, so the handover line below is already in the
    # language this very message was written in.
    language.remember(profile, text if their_words is None else their_words)

    # In their own words where there are any: our marker before them would hide
    # a message that is only "human please".
    asking = keywords != NO_KEYWORDS and _asked_for_a_person(their_words or text)
    if asking and keywords == GROUPED:
        # Told where they went a moment ago: the bot says nothing more.
        _record_while_silent(profile, text, source)
        logger.info("on channel %s: a person asked for in the message that set the group; only recorded",
                    resolve.turn_channel().id)
        return []
    if asking and _assigning():
        return _ask_for_a_person(sender, profile, text, source, image)

    if _person_has_it(profile, sender.key):
        # A person has this conversation. The message is filed so the transcript
        # is whole and so the bot has read it when it gets the conversation back,
        # and then nothing is sent: whoever is typing on the console is the only
        # voice the customer hears until they hand it over.
        _record_while_silent(profile, text, source)
        logger.info("%s is in a person's hands; the bot stays quiet", sender.key)
        return []

    if asking:
        logger.info("%s asked for a person", sender.key)
        handover.begin(profile, reason=text.strip()[:200])
        reply = handover.HANDED_OVER_MESSAGE.pick(profile.language)
        _record_while_silent(profile, text, source, reply=reply)
        return [whatsapp.build_text_message(sender.key, reply)]

    return _reply(sender, profile, text, source, image, base=base, grouped=keywords == GROUPED)


def _ask_for_a_person(sender: Sender, profile, text: str, source: str, image: llm.Image | None) -> list[dict]:
    """The customer asks for a person in words, on a channel that assigns (7.4 steps 3 to 5, CHAT-TASK-068).

    CHAT-TASK-066's two steps. Filed first: the message goes onto the record,
    with this turn's language, identity and transcript, and is saved before
    the first step commits, because the second may ask the model for seconds
    while another message is filed by another thread. After it the record is
    read again, and only what is to be said is added to that one: the
    message is on file once, anything that came meanwhile after it and
    ahead of the line. The judging is given the customer's own latest
    messages on the record, this one among them -- markers and the words a
    tap stands for too, as the record keeps them.

    What is said is section 11's line or the category menu, in place of the
    handover's line; in the queue already, the 仍在排队 line, and the bot
    says nothing more; assigned or held, nothing. A second step that came to
    nothing (void) with the conversation in the queue is answered by the bot,
    the message moved after anything filed meanwhile; one whose round ended
    meanwhile is only recorded. A channel switched off meanwhile is the
    existing handover's, line and all.
    """
    channel = resolve.turn_channel()
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        profile.add_message("user", text)
        audit.record_message("user", text, source)
        user_store.save(profile)
    finally:
        audit.close()
    try:
        engine = tenancy_db.runtime_engine()
    except tenancy_db.InstanceError as error:
        logger.error("on channel %s: no person asked for, no database (%s); only recorded", channel.id,
                     type(error).__name__)
        return []

    customer_ref = identity(sender.key)
    answer = intake.ask(engine, tenant_id=channel.tenant_id, channel_id=channel.id, customer_ref=customer_ref,
                        clock=_now)
    if answer.outcome == intake.HANDOVER:
        return _handed_over(sender, profile, text)
    _remind_later(engine, answer.claims)
    if answer.outcome == intake.STARTED:
        theirs = [said.content for said in profile.history if said.role == "user"][-RECENT_MESSAGES:]
        answer = intake.after_asking(engine, answer, messages=theirs, clock=_now)
        _remind_later(engine, answer.claims)
    logger.info("on channel %s: a person asked for, %s", channel.id, answer.outcome)

    latest = user_store.get(sender.key) or profile
    if answer.outcome == intake.VOID and answer.answers:
        base = copy.deepcopy(latest)
        _said_last(latest, text)
        # Saved in its new place, so the record read again after the model has it there.
        user_store.save(latest)
        return _reply(sender, latest, text, source, image, filed=True, base=base)
    return _tell(sender, latest, answer)


def _handed_over(sender: Sender, profile, text: str) -> list[dict]:
    """Asking for a person on a channel switched off since it was read: the existing handover's, the message on file."""
    if handover.active(profile):
        return []
    handover.begin(profile, reason=text.strip()[:200])
    reply = handover.HANDED_OVER_MESSAGE.pick(profile.language)
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        profile.add_message("assistant", reply)
        audit.record_message("assistant", reply)
        user_store.save(profile)
    finally:
        audit.close()
    return [whatsapp.build_text_message(sender.key, reply)]


def _said_last(profile, text: str) -> None:
    """The customer's `text`, on file already, moved after anything filed since: the turn the model answers."""
    for index in range(len(profile.history) - 1, -1, -1):
        said = profile.history[index]
        if said.role == "user" and said.content == text:
            profile.history.append(profile.history.pop(index))
            return
    profile.add_message("user", text)


def _reply(
    sender: Sender,
    profile,
    text: str,
    source: str,
    image: llm.Image | None,
    *,
    filed: bool = False,
    base: UserProfile | None = None,
    grouped: bool = False,
) -> list[dict]:
    """The bot's answer to `text`; `filed`, the message is on the record and in the audit log already.

    `base` is the record as read before this turn changed it. On a channel that
    assigns, `_reply_assigning`'s; `grouped`, the message just set the group.
    """
    if profile.bot_id is None:
        logger.info("No bot selected yet for %s, showing bot list", sender.key)
        return _menu(sender, "" if filed else text, source)

    bot = _find_bot(profile.bot_id)
    if not bot and _channel_bot() is not None:
        # Its one bot is gone: the tenant services refuse to disable a bot an
        # active channel uses, so something is wrong, and there is no menu to offer.
        logger.error("channel %s: its bot %r is not among its tenant's active bots", resolve.turn_channel().id,
                     profile.bot_id)
        return _canned(sender, llm.FALLBACK_REPLY)
    if not bot:
        # A demo that was retired between one message and the next. Not `menu`:
        # on a channel that assigns, a round in the queue stays there (6.3).
        _start_over(sender)
        return _menu(sender, "" if filed else text, source)

    if _assigning():
        payloads, pushes = _reply_assigning(
            sender, bot, profile, text, source, image, filed=filed, base=base, grouped=grouped
        )
        if pushes:
            notify.dispatch(sender.key)
        return payloads

    # Opened around the whole exchange, not just the writes: the tool calls the
    # model makes in between are recorded off this same turn, and outside one
    # they would have no conversation to belong to.
    #
    # Saved by `_Filing`'s merge: another message from this customer may be
    # answered while the model thinks, and saving the copy in hand whole would
    # take that exchange out of the history.
    filing = _Filing(profile, base if base is not None else copy.deepcopy(profile))
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        if not filed:
            filing.add("user", text)
            # Recorded before the reply is attempted, and kept even if that reply
            # then fails to build. What the customer said is a fact regardless of
            # whether we managed to answer it -- and a turn that produced nothing is
            # precisely the kind a transcript is opened to explain.
            audit.record_message("user", text, source)
        # Whatever file this customer last sent, on every turn until they send
        # another -- `llm` hangs it back on the line it arrived as, and drops it
        # once that line has rolled out of the history window.
        reply = llm.get_reply(
            bot, profile, profile.history, image=image, document=doc_store.get(sender.key)
        )
        # A turn takes seconds and several tool calls, and the moment somebody
        # reaches for the console is the moment the bot is visibly struggling --
        # so a person taking over WHILE this ran is the likely case, not the
        # exotic one. Re-read rather than trusted from the copy loaded before the
        # model was called: this object has been in hand the whole time and knows
        # nothing about it. Found by a cold review of task 20.
        #
        # Unless this turn handed over itself: `request_human_help` is given
        # `profile`, and then the reply is the "passing you to a colleague" line
        # the customer must still get. Task 26's phone run lost exactly that.
        # Both copies read the conversation's one row now (CHAT-TASK-032), so
        # which turn started the round is asked of `handover`, which remembers
        # the record objects this turn's `begin` was given. No round before the
        # model was called: the check above returned if there was one.
        taken = user_store.get(sender.key)
        if _person_has_it(taken, sender.key) and not handover.begun_this_turn(profile):
            logger.info("dropping the bot's answer to %s: a person took over mid-turn", sender.key)
            # What the customer said is kept; the answer nobody sent is not. The
            # colleague picking this up needs to read the question, and the model
            # must not be replayed a reply that never left the building. The one
            # cost is order: a message that arrived while this turn ran is filed
            # ahead of this one. Nothing is lost, which is the part that matters,
            # and the audit log has both in the order they really came.
            filing.save()
            return []
        # Built before it is recorded, deliberately. A reply WhatsApp will not carry
        # must not become part of this customer's history either: the turn is
        # dropped whole and the next message starts from the last good exchange,
        # rather than from one the model cannot be shown again.
        # Anything a tool produced goes out after the words explaining it.
        payloads = [whatsapp.build_text_message(sender.key, reply), *outbox.drain(sender.key)]
        # What the model wrote, without the page footnote rendered under it --
        # see `llm.without_sources`. The audit log below keeps the whole
        # thing, because that is what the customer was sent.
        filing.add("assistant", llm.without_sources(reply))
        # Saved after the reply, so the exchange survives a restart and is still
        # there when they write again days later - this is what "the bot remembers
        # me" is actually made of.
        if filing.save() is None and not (
            handover.begun_this_turn(profile) and _person_has_it(user_store.get(sender.key), sender.key)
        ):
            # `menu` while the model thought: this answer is to a conversation
            # the customer has left, and filing it would undo their `menu`. Sent
            # all the same when this turn asked for a person after the `menu`:
            # the bot is silent from here on, and nothing else would tell the
            # customer why. Before it, the `menu` ended that too.
            logger.info("another conversation with %s by now; the bot's answer not sent", sender.key)
            return []
        audit.record_message("assistant", reply)
    finally:
        audit.close()
    # After the turn, because this is where the recipient is known -- a tool
    # queues a follow-up without ever learning who it is for. The clock starts
    # now; the reply itself goes out a moment later, from the caller.
    notify.dispatch(sender.key)
    logger.info("Sending LLM reply to %s for bot=%s", sender.key, bot.id)
    return payloads


# The fields of a record `_Filing` takes from the turn's copy where the turn
# changed them: all but what it is filed under, the history and the bots'
# memory, which are merged on their own, and the moment `save` writes itself.
_MERGED_FIELDS = tuple(
    each.name
    for each in dataclasses.fields(UserProfile)
    if each.name not in ("key_id", "history", "profile", "last_seen")
)


class _Filing:
    """This turn's record, saved by one merge once the model has been asked (CHAT-TASK-069).

    The record in hand was read before the model was asked; in the seconds
    it thought, other messages were filed by other threads. So every save
    from then on reads the record again and keeps its history, with what
    this turn said and has not saved yet (`add`) put after it in order, each
    once -- the turn keeps count, the words are never compared. Of the rest,
    what this turn changed (`base`, a deep copy of the record as first read,
    says what) is taken from the copy in hand, and what it did not from the
    record read again; the bots' memory key by key. A key another message
    changed meanwhile and this turn too is this turn's, on purpose.

    No record to read again: the copy in hand is saved, as ever. A record
    whose demo or conversation is not the one in hand any more (`menu`
    meanwhile) is another conversation: nothing is saved, and `save` is None.
    """

    def __init__(self, profile: UserProfile, base: UserProfile) -> None:
        self.profile = profile
        self.base = base
        self._unsaved: list[tuple[str, str]] = []
        self._conversation = (base.bot_id, base.conversation_id)

    def add(self, role: str, content: str) -> None:
        """Something this turn said: on the copy in hand now, on the record at the next `save`."""
        self.profile.add_message(role, content)
        self._unsaved.append((role, content))

    def save(self) -> UserProfile | None:
        """The record as saved, merged; None when it is another conversation by now."""
        on_file = user_store.get(self.profile.key_id)
        if on_file is None:
            user_store.save(self.profile)
            self._unsaved.clear()
            return self.profile
        bot_id, conversation_id = self._conversation
        # A conversation the turn found with no id yet may be given one by another message: the same one.
        if on_file.bot_id != bot_id or (conversation_id and on_file.conversation_id != conversation_id):
            return None
        for role, content in self._unsaved:
            on_file.add_message(role, content)
        for name in _MERGED_FIELDS:
            mine = getattr(self.profile, name)
            if mine != getattr(self.base, name):
                setattr(on_file, name, copy.deepcopy(mine))
        _merge_memory(on_file.profile, self.profile.profile, self.base.profile)
        user_store.save(on_file)
        self._unsaved.clear()
        self._conversation = (on_file.bot_id, on_file.conversation_id)
        return on_file


def _merge_memory(on_file: dict, mine: dict, base: dict) -> None:
    """The bots' memory this turn changed (`mine` against `base`) put onto `on_file`, key by key."""
    for bot_id in set(mine) | set(base):
        held, was = mine.get(bot_id), base.get(bot_id)
        if held == was:
            continue
        if bot_id not in mine:
            on_file.pop(bot_id, None)
            continue
        theirs = on_file.get(bot_id)
        if not isinstance(held, dict) or not isinstance(theirs, dict) or not isinstance(was, (dict, type(None))):
            on_file[bot_id] = copy.deepcopy(held)
            continue
        was = was or {}
        for key in set(held) | set(was):
            if key not in held:
                theirs.pop(key, None)
            elif key not in was or held[key] != was[key]:
                theirs[key] = copy.deepcopy(held[key])


def _reply_assigning(
    sender: Sender,
    bot: BotConfig,
    profile,
    text: str,
    source: str,
    image: llm.Image | None,
    *,
    filed: bool,
    base: UserProfile | None,
    grouped: bool,
) -> tuple[list[dict], bool]:
    """The bot's answer to `text` on a channel that assigns (7.4, D-19, D-27, CHAT-TASK-069); and whether the pushes go.

    The model is asked with a `human.Turn` readied, so `request_human_help`
    takes CHAT-TASK-066's first step and leaves its result here. Then:

    - The tool recorded a result: the bot's own words are neither sent nor
      filed; the second step is taken and its line or menu sent and filed
      instead (`_told_instead`). A model that failed after it is the same.
    - The channel turned out not to assign: the existing handover's, as on
      any other channel, the check by `begun_this_turn` and the bot's line sent.
    - Otherwise the check after the model answers is 6.1 read again
      (CHAT-TASK-062): assigned, held or waiting for its group, the answer is
      not sent and only the customer's message kept; no round or in the
      queue, it is sent.

    Every save after the model was asked is `_Filing`'s. Another
    conversation by now (`menu` meanwhile) is sent nothing, and nothing more
    is filed: the audit log has the customer's message already.
    """
    channel = resolve.turn_channel()
    filing = _Filing(profile, base if base is not None else copy.deepcopy(profile))
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        if not filed:
            filing.add("user", text)
            audit.record_message("user", text, source)
        turn = human.Turn(
            tenant_id=channel.tenant_id,
            channel_id=channel.id,
            customer_ref=identity(sender.key),
            clock=_now,
            file=lambda: filing.save() is not None,
        )
        reply = None
        with human.assigning(turn):
            try:
                reply = llm.get_reply(
                    bot, profile, profile.history, image=image, document=doc_store.get(sender.key)
                )
            except Exception as error:
                if turn.answer is None and not turn.gone:
                    raise
                # A person was asked for and committed: the customer still gets the line.
                logger.error("on channel %s: the model failed after the tool was called (%s)",
                             channel.id, type(error).__name__)
        if turn.gone:
            return [], False
        if turn.answer is not None:
            return _told_instead(sender, filing, turn, grouped)
        if turn.handover:
            return _reply_handed_over(sender, filing, reply)

        if _person_has_it(None, sender.key):
            logger.info("on channel %s: the bot's answer dropped, the conversation is not the bot's by now",
                        channel.id)
            filing.save()
            return [], False
        payloads = [whatsapp.build_text_message(sender.key, reply), *outbox.drain(sender.key)]
        filing.add("assistant", llm.without_sources(reply))
        if filing.save() is None:
            logger.info("on channel %s: another conversation by now; the bot's answer not sent", channel.id)
            return [], False
        audit.record_message("assistant", reply)
    finally:
        audit.close()
    logger.info("Sending LLM reply to %s for bot=%s", sender.key, bot.id)
    return payloads, True


def _reply_handed_over(sender: Sender, filing: _Filing, reply: str) -> tuple[list[dict], bool]:
    """The model's answer on a channel switched off since it was read, the tool's handover begun: as on any other.

    The check after the model answers is `begun_this_turn`'s, as on a channel
    that does not assign; the save is still `_Filing`'s merge, so what other
    messages filed meanwhile stays, and another conversation by now (`menu`
    after the first step) is sent nothing.
    """
    profile = filing.profile
    taken = user_store.get(sender.key)
    if handover.active(taken) and not handover.begun_this_turn(profile):
        logger.info("dropping the bot's answer to %s: a person took over mid-turn", sender.key)
        filing.save()
        return [], True
    payloads = [whatsapp.build_text_message(sender.key, reply), *outbox.drain(sender.key)]
    filing.add("assistant", llm.without_sources(reply))
    if filing.save() is None:
        logger.info("another conversation with %s by now; the bot's answer not sent", sender.key)
        return [], False
    audit.record_message("assistant", reply)
    return payloads, True


def _told_instead(sender: Sender, filing: _Filing, turn: human.Turn, grouped: bool) -> tuple[list[dict], bool]:
    """What the customer is told in place of the bot's words, the tool having asked for a person (D-19).

    The message and anything else this turn said are filed by a merge
    first; then the second step, judged from the customer's own latest
    messages on that record -- those that came meanwhile among them -- and
    the tool's reason. Its line or menu is filed onto the record read again
    and sent; a file another tool made this turn goes after it, options and
    forms do not. Nothing to say -- a void second step, the conversation
    already queued and told by the loop, or with a colleague -- is nothing
    sent; nor is anything for a message that told the customer its group a
    moment ago, nor for a conversation that is another by now.
    """
    engine = turn.engine
    _remind_later(engine, turn.answer.claims)
    merged = filing.save()
    told = turn.answer
    if told.outcome == intake.STARTED:
        record = merged if merged is not None else filing.profile
        theirs = [said.content for said in record.history if said.role == "user"][-RECENT_MESSAGES:]
        told = intake.after_asking(engine, told, messages=theirs, clock=_now, reason=turn.reason or None)
        _remind_later(engine, told.claims)
    logger.info("on channel %s: a person asked for by the tool, %s", turn.channel_id, told.outcome)
    if merged is None:
        logger.info("on channel %s: another conversation by now; the line not sent", turn.channel_id)
        return [], False
    if grouped:
        # Told where they went a moment ago: the bot says nothing more.
        return [], True
    spoken = _spoken(sender, told, filing.profile.language)
    if spoken is None:
        return [], True
    payload, said = spoken
    filing.add("assistant", said)
    if filing.save() is None:
        logger.info("on channel %s: another conversation by now; the line not sent", turn.channel_id)
        return [], False
    audit.record_message("assistant", said)
    files = [each for each in outbox.drain(sender.key) if each.get("type") == "document"]
    return [payload, *files], True


def _handle_interactive_reply(sender: Sender, interactive: dict, keywords: str = KEYWORDS) -> list[dict]:
    reply_type = interactive.get("type")
    if reply_type == "nfm_reply":
        return _handle_flow_reply(sender, interactive.get("nfm_reply", {}), keywords)
    if reply_type == "list_reply":
        selected = interactive.get("list_reply", {})
    elif reply_type == "button_reply":
        selected = interactive.get("button_reply", {})
    else:
        return []
    selected_id = selected.get("id")
    if not selected_id:
        return []

    if _assigning() and grouping.category_of_row(selected_id) is not None:
        # A row of the category menu (CHAT-TASK-068), the menu waiting or not:
        # the customer said the category's name. Before `menu`, so a category
        # called that is still a category; never a demo picked, never nothing.
        # The name is ours, and says nothing of their language.
        title = str(selected.get("title") or "") or f"[{reply_type}]"
        return _handle_text_message(
            sender,
            title,
            source=audit.INTERACTIVE,
            their_words="",
            keywords=GROUPED if keywords == GROUPED else NO_KEYWORDS,
        )

    profile = user_store.get_or_create(sender.key)
    _remember_identity(profile, sender)

    if _person_has_it(profile, sender.key):
        # The seventh leak, and the only one that is not an apology: a customer
        # taken over before they had picked a demo taps one off the list, and the
        # bot sends the greeting and the quick-question buttons over the top of
        # whoever is typing. Found by round two of the cold review.
        logger.info("%s tapped a button while a person has the conversation", sender.key)
        return []

    if profile.bot_id is None:
        bot = get_bot(selected_id)
        if not bot:
            return _menu(sender, str(selected.get("title") or selected_id), audit.INTERACTIVE)
        profile.bot_id = bot.id
        # A new run of a demo is a new transcript -- unless one is open already,
        # which with no demo picked can only hold what led up to this pick: the
        # menu, or a colleague who took them before they chose (task 43). `menu`
        # and a retired demo both close the old one, so it is never a past demo's.
        if not profile.conversation_id:
            profile.conversation_id = audit.new_conversation_id()
        # Picking a demo off the menu is deliberate enough to file the record on;
        # the greeting that follows has to still be there on the next message.
        user_store.save(profile)
        logger.info("%s selected bot %s", sender.key, bot.id)
        audit.begin_for(profile, audit.WHATSAPP)
        try:
            # Which demo they chose, and not only the greeting it led to.
            audit.record_message("user", str(selected.get("title") or bot.menu_title), audit.INTERACTIVE)
            return _start_conversation(sender.key, bot)
        finally:
            audit.close()

    said = _resolve_quick_question(profile.bot_id, selected_id) or _resolve_product_choice(
        selected_id, str(selected.get("title") or "")
    )
    if not said:
        return []
    # A button's title is our wording, not theirs: it says nothing about their language.
    return _handle_text_message(sender, said, source=audit.INTERACTIVE, their_words="", keywords=keywords)


def _handle_flow_reply(sender: Sender, nfm_reply: dict, keywords: str = KEYWORDS) -> list[dict]:
    """A native form, filled in and sent back (task 24).

    The booking is written before the model sees anything, and then the model is
    told about it in the same way a tapped list row is told about -- as a line in
    the conversation it is already having. That split is deliberate: the customer
    has already pressed submit, so the record must not depend on the model
    choosing to call something, while the sentence they read back should still
    come out in whatever language they have been writing in.

    Arriving hours later is normal. A form opened before lunch and submitted
    after it is one inbound message with no text, and everything below has to
    cope with a conversation that has moved on -- or with a colleague having
    taken it over in the meantime.
    """
    profile = user_store.get_or_create(sender.key)
    _remember_identity(profile, sender)

    if _person_has_it(profile, sender.key):
        # Same leak the tapped-button path closed: a person is typing, and the
        # bot must not answer over them. The booking is still filed -- it is the
        # customer's, not the bot's -- and the colleague sees it on the screen.
        logger.info("%s submitted a form while a person has the conversation", sender.key)
        said = realestate.book_from_form(nfm_reply, profile.phone or "")
        # What it booked, in place of the form's marker, so the colleague reads
        # it. The audit log only: the history is the model's, and it answers
        # nothing here.
        if said:
            audit.begin_for(profile, audit.WHATSAPP)
            try:
                audit.record_message("user", said, audit.INTERACTIVE)
            finally:
                audit.close()
        return []

    if profile.bot_id is None:
        # A form with no demo behind it should not be reachable: one can only be
        # opened from inside a conversation. Sending the menu is the honest
        # recovery, and the log line is there because this would mean something
        # is wrong upstream.
        logger.warning("%s submitted a form with no demo selected", sender.key)
        return _menu(sender, "[form]", audit.INTERACTIVE)

    # `_handle_text_message` opens the turn this belongs to, which is why the
    # write above it does not open one of its own.
    said = realestate.book_from_form(nfm_reply, profile.phone or "")
    return _handle_text_message(sender, said, source=audit.INTERACTIVE, their_words="", keywords=keywords)


def _resolve_product_choice(row_id: str, title: str) -> str | None:
    """A tapped product, as the sentence the customer would have typed.

    Taking the same path as a typed message is the point: the model reads it in
    the conversation it is already having, so a tap can be answered with "how
    many?" or "what's the address?" like any other way of asking for something.

    The sku_id comes along because it is the one thing the tap knows and the
    words do not -- it saves a second search, and more importantly it names the
    exact row, where two products can easily share the first 24 characters of
    their name. The title is echoed back to us by WhatsApp from the row we sent.
    """
    if not row_id.startswith(erp.PRODUCT_ROW_PREFIX):
        return None
    sku_id = row_id.removeprefix(erp.PRODUCT_ROW_PREFIX)
    named = f" ({title})" if title else ""
    return f"I'd like to order the product with ERP sku_id {sku_id}{named}."


def _resolve_quick_question(bot_id: str, button_id: str) -> str | None:
    if not button_id.startswith("qq:"):
        return None
    try:
        index = int(button_id.removeprefix("qq:"))
    except ValueError:
        return None
    bot = _find_bot(bot_id)
    if not bot or index >= len(bot.quick_questions):
        return None
    return bot.quick_questions[index].en


def _start_conversation(to: str, bot: BotConfig) -> list[dict]:
    greeting = f"{bot.disclaimer.en}\n\n{GREETING_SUFFIX_EN}"
    # The greeting is the first thing the customer reads, so a transcript that
    # skipped it would open mid-conversation. A no-op outside a turn, which is
    # what makes it safe to put here rather than at every call site.
    audit.record_message("assistant", greeting)
    payloads = [whatsapp.build_text_message(to, greeting)]
    if bot.quick_questions:
        buttons = [{"id": f"qq:{i}", "title": q.en} for i, q in enumerate(bot.quick_questions[:3])]
        # Filed once sent (F-5): unlike the greeting, nothing files it here.
        payloads.append(
            outbox.Unfiled(whatsapp.build_quick_reply_buttons(to, "Quick questions to get you started:", buttons))
        )
    return payloads


def _menu(sender: Sender, their_line: str, source: str) -> list[dict]:
    """The demo list, with the exchange that led to it filed for the console.

    Until task 43 nothing on this path was written down, so a customer handed
    back before they had picked a demo lost every line from the hand-back to the
    next pick -- on the console only, since the CRM is told about every message.

    Customers on file only -- which, since every message is filed on arrival
    with a record made for a stranger (Kelvin, 2026-12-25, K-1), is a number
    that has only ever seen the menu too; with no record, where that could not
    be written, nothing is filed. And the audit log only, not the history: the
    model has nothing to learn from the menu, and a demo picked off it should
    not open with it.
    """
    payloads = _send_bot_list(sender.key)
    profile = user_store.get(sender.key)
    if profile is None:
        return payloads
    minted = not profile.conversation_id
    audit.begin_for(profile, audit.WHATSAPP)
    try:
        if their_line:
            audit.record_message("user", their_line, source)
        # The line the CRM's inbox shows for it, so the two read the same.
        audit.record_message("assistant", crm_events.outbound_body(payloads[0]))
        if minted:
            # So the demo picked off this list carries on in the same conversation.
            user_store.save(profile)
    finally:
        audit.close()
    return payloads


def _send_bot_list(to: str) -> list[dict]:
    # Chinese beside English, not instead of it: this goes out before we know a
    # word of what the customer reads. Each piece is inside its own WhatsApp cap
    # (button 20, section title 24, row title 24), so nothing is clipped on the
    # phone -- the row titles come ready-sized from each bot's `menu_title`.
    rows = [whatsapp.list_row(bot.id, bot.menu_title, bot.description.en) for bot in list_bots()]
    return [
        whatsapp.build_interactive_list(
            to,
            body_text="欢迎！想试哪一种 AI 客服？\nWelcome! Which AI assistant would you like to try?",
            button_text="选择 Select",
            sections=[{"title": "演示场景 Demo types", "rows": rows}],
            header_text="AI 客服演示 · AI Chatbot Demo",
        )
    ]
