from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.bots.registry import BotConfig, LocalizedText, get_bot, list_bots
from app.console import events
from app.models import (
    BotDetail,
    BotSummary,
    ChatTurn,
    IdentifyRequest,
    IdentifyResponse,
    ResetResponse,
    SelectBotRequest,
    SelectBotResponse,
    SendMessageRequest,
    SendMessageResponse,
)
from app.routers.console import demo_channel_or_503, require_console_write
from app.services import audit, language, llm, phone
from app.services.user_store import UserProfile, identity, user_store
from app.session_store import ToolCall
from app.tenancy import resolve

router = APIRouter(prefix="/api")

# Task 29.1: the chat routes take the console token, header only. From 09-05 they
# were open, and a phone number is not a secret -- typing a stranger's showed
# their conversation and let the retail bot look them up in the ERP and CRM. The
# web chat is the operator's screen, so it carries the operator's key. The list
# of demos below stays open: it names made-up businesses, nobody's data.
#
# The four that read or write a customer run in a turn on the industry demo
# channel (CHAT-TASK-015), whose customers the web chat's are: entered in the
# function's body, after the checks that read no record, and not as a
# dependency -- a sync dependency runs in the thread pool, and a context
# variable set there never reaches the endpoint. Each endpoint only enters the
# channel; the work is in the `_` function beside it, which the automatic demo
# calls already inside one.
OPERATOR_ONLY = [Depends(require_console_write)]

GREETING_SUFFIX = {
    "zh": "有什么可以帮你的吗？",
    "en": "How can I help you today?",
    "ms": "Bagaimana saya boleh bantu anda hari ini?",
}


def _localize(text: LocalizedText, lang: str) -> str:
    return getattr(text, lang, None) or text.en


def _detail(bot: BotConfig, lang: str) -> BotDetail:
    return BotDetail(
        id=bot.id,
        name=_localize(bot.name, lang),
        description=_localize(bot.description, lang),
        icon=bot.icon,
    )


def _identity_or_400(key: str) -> str:
    """The key this request is about, refusing anything unfilable.

    The key comes back to us from /identify, which already normalised it, but it
    arrives in a URL and so is checked again rather than trusted: a key nothing
    can be filed under is the one case that would put two visitors in one record.
    """
    try:
        return identity(key)
    except ValueError:
        raise HTTPException(status_code=400, detail="Not a usable phone number") from None


@router.get("/bots", response_model=list[BotSummary])
def list_bots_endpoint(lang: str = "en") -> list[BotSummary]:
    return [
        BotSummary(
            id=bot.id,
            name=_localize(bot.name, lang),
            description=_localize(bot.description, lang),
            icon=bot.icon,
        )
        for bot in list_bots()
    ]


@router.get("/bots/{bot_id}", response_model=BotDetail)
def get_bot_endpoint(bot_id: str, lang: str = "en") -> BotDetail:
    bot = get_bot(bot_id)
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")
    return _detail(bot, lang)


@router.post("/chat/identify", response_model=IdentifyResponse, dependencies=OPERATOR_ONLY)
def identify(body: IdentifyRequest) -> IdentifyResponse:
    """Open the web chat as a phone number, the way WhatsApp opens as one.

    This is the whole of task 33: the visitor types the number their customer
    uses on WhatsApp and lands in that customer's record -- same key, same
    Redis, same conversation -- rather than in an anonymous session that knows
    nobody.

    Nothing is written here. Typing a number to look it up must not be the thing
    that creates a customer; only saying something is.
    """
    if not phone.is_bsuid(body.phone) and not phone.looks_like_a_phone(body.phone):
        # `identity` alone would take "call me at 7" and file someone under "7".
        # A number short enough to be a house number is a typo, not a customer.
        raise HTTPException(status_code=400, detail="Not a usable phone number")
    key = identity(body.phone)
    with resolve.serving(demo_channel_or_503()):
        return _identify(key, body)


def _identify(key: str, body: IdentifyRequest) -> IdentifyResponse:
    """`identify`, in a turn on the channel being served."""
    profile = user_store.get(key)
    if profile is None or profile.bot_id is None:
        return IdentifyResponse(key=key)

    bot = get_bot(profile.bot_id)
    if not bot:
        # A demo retired since they last wrote in. Same as WhatsApp: back to the
        # menu, rather than resuming a conversation nothing can answer.
        _start_over(profile)
        return IdentifyResponse(key=key)

    return IdentifyResponse(
        key=key,
        bot=_detail(bot, body.lang),
        history=[ChatTurn(role=m.role, content=m.content) for m in profile.history],
    )


@router.post("/chat/{key}/select", response_model=SelectBotResponse, dependencies=OPERATOR_ONLY)
def select_bot(key: str, body: SelectBotRequest) -> SelectBotResponse:
    if not get_bot(body.bot_id):
        raise HTTPException(status_code=404, detail="Bot not found")
    _identity_or_400(key)
    with resolve.serving(demo_channel_or_503()):
        return _select_bot(key, body)


def _select_bot(key: str, body: SelectBotRequest) -> SelectBotResponse:
    """`select_bot`, in a turn on the channel being served."""
    bot = get_bot(body.bot_id)
    if not bot:
        raise HTTPException(status_code=404, detail="Bot not found")

    profile = user_store.get_or_create(_identity_or_400(key))
    # Picking a demo starts that demo's conversation, exactly as choosing one off
    # the WhatsApp list does. The customer stays on file; only the talk is new.
    profile.bot_id = bot.id
    profile.history.clear()
    # A new run of a demo is a new transcript. Without this every industry this
    # visitor ever tried would read back as one conversation.
    profile.conversation_id = audit.new_conversation_id()
    user_store.save(profile)

    disclaimer = _localize(bot.disclaimer, body.lang)
    suffix = GREETING_SUFFIX.get(body.lang, GREETING_SUFFIX["en"])
    greeting = f"{disclaimer}\n\n{suffix}"
    # The greeting is the first thing the customer reads, so a transcript that
    # skipped it would open mid-conversation.
    audit.begin_for(profile, audit.WEB)
    try:
        audit.record_message("assistant", greeting)
    finally:
        audit.close()
    quick_questions = [_localize(q, body.lang) for q in bot.quick_questions]
    return SelectBotResponse(greeting=greeting, quick_questions=quick_questions)


@router.post("/chat/{key}/message", response_model=SendMessageResponse, dependencies=OPERATOR_ONLY)
def send_message(key: str, body: SendMessageRequest) -> SendMessageResponse:
    _identity_or_400(key)
    with resolve.serving(demo_channel_or_503()):
        return _send_message(key, body)


def _send_message(key: str, body: SendMessageRequest) -> SendMessageResponse:
    """`send_message`, in a turn on the channel being served."""
    profile = user_store.get_or_create(_identity_or_400(key))
    if not profile.bot_id:
        raise HTTPException(status_code=409, detail="No bot selected yet")

    bot = get_bot(profile.bot_id)
    if not bot:
        raise HTTPException(status_code=409, detail="This demo no longer exists")

    # The same customer on the console as on the phone: the tool calls this turn
    # makes are filed under the same key WhatsApp would file them under.
    events.set_customer(profile.key_id)

    # Opened around the whole exchange, not just the writes: the tool calls the
    # model makes in between are recorded off this same turn, and outside one
    # they would have no conversation to belong to.
    audit.begin_for(profile, audit.WEB)
    try:
        # The same record as the phone, so the same rule: what they write here
        # decides the language of the lines the model does not write (task 38.1).
        language.remember(profile, body.message)
        profile.add_message("user", body.message)
        audit.record_message("user", body.message)
        # The customer record goes to the model, which is what makes this the same
        # path as WhatsApp rather than a parallel one: the real phone number is in
        # the system prompt, so the retail bot looks the caller up in the CRM
        # instead of asking whoever is sitting at the laptop who they are.
        used: list[ToolCall] = []
        reply = llm.get_reply(bot, profile, profile.history, used=used)
        profile.add_message("assistant", reply, used)
        audit.record_message("assistant", reply)
        # Saved after the turn is complete, so the conversation is on file for the
        # phone to pick up next -- the same trade in the other direction.
        user_store.save(profile)
    finally:
        audit.close()

    return SendMessageResponse(reply=reply)


@router.post("/chat/{key}/reset", response_model=ResetResponse, dependencies=OPERATOR_ONLY)
def reset_session(key: str) -> ResetResponse:
    """Back to the demo menu, without forgetting who this is -- WhatsApp "menu"."""
    key_id = _identity_or_400(key)
    with resolve.serving(demo_channel_or_503()):
        profile = user_store.get(key_id)
        if profile is not None:
            _start_over(profile)
    return ResetResponse(status="ok")


def _start_over(profile: UserProfile) -> None:
    profile.bot_id = None
    profile.history.clear()
    # Whatever they pick next is a new transcript, the same as on WhatsApp.
    profile.conversation_id = None
    user_store.save(profile)
