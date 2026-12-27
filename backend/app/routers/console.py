from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.config import settings
from app.console import autoplay, events, summary
from app.models import (
    AutoplayState,
    AutoplaySwitch,
    ConversationDetail,
    ConversationSummary,
    CustomerPage,
    CustomerSummary,
    DemoSummaryRequest,
    DemoSummaryResult,
    FaultDrill,
    HandoverCustomer,
    HandoverList,
    HandoverReplyRequest,
    HandoverReplyResult,
    HandoverRequest,
    HistoryPage,
    ToolCallRecord,
    ToolSwitch,
    TranscriptMessage,
)
from app.services import audit, erp_client, handover, notify
from app.services.audit import audit_store
from app.services.user_store import identity, user_store
from app.tenancy import resolve
from app.tools import registry as tool_registry

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/console")

# A quarter second is invisible to someone watching a screen and costs one cheap
# list scan per subscriber.
POLL_INTERVAL_SECONDS = 0.25
# Proxies drop a stream that says nothing for long enough; say something.
KEEPALIVE_SECONDS = 15.0

# A page of conversations. The whole point of the list is to find one, so it is
# ordered by recency and paged rather than counted.
DEFAULT_LIMIT = 50
MAX_LIMIT = 200

# The window on a tenant's website is left out of everything this console reads
# back (DESIGN_INTEGRATION.md K-3, 15.5): members ask it about their own orders,
# and this screen is put up in front of a room. The operator's own chat page,
# `web`, is not that window and stays. Written into the SQL rather than passed
# as a parameter: it is our own constant, not anybody's input. In the SQL, not
# skipped once read, or a page would come back short and the offsets drift.
NOT_WEBCHAT = f"channel <> '{audit.WEBCHAT}'"


def require_console_token(
    request: Request,
    # EventSource cannot set request headers, so the live stream has no way to
    # send one and the token has to be able to travel in the query string for
    # that one caller. See `require_console_write` for why nothing that writes
    # accepts it that way.
    token: str | None = Query(default=None),
) -> None:
    """Let the caller through only with the configured token.

    Unset means closed. `/console/stream` used to be protected by nothing but the
    fact that the frontend nginx did not proxy `/console/`, and both task 12 and
    task 37.1 needed that proxy rule -- so the accident had to become a gate.

    A token in a query string is weaker than one in a header: it lands in browser
    history and in the proxy's access log. It is still the right trade for
    reading, because EventSource cannot set headers and the alternative is a live
    feed of orders and customer names open to anyone with the link.
    """
    _check(request, token)


def require_console_write(request: Request) -> None:
    """The same token, and only in the header.

    This note used to say "everything under here is read-only". It stopped being
    true the moment the console could close a demo off (task 19.1) and stopped
    being defensible when it could silence the bot and type on a customer's phone
    (task 20): a token that by design sits in the nginx access log and in browser
    history is not the right key for "send arbitrary text to any customer this
    demo has seen this week". A cold review demonstrated `POST /console/reply?token=…`
    with no header at all.

    Nothing loses a feature by this. Only `/console/stream` cannot send a header,
    and it does not write; the frontend has sent the header on every other call
    since task 12.
    """
    _check(request, None)


def _check(request: Request, token: str | None) -> None:
    expected = settings.console_token
    if not expected:
        raise HTTPException(status_code=503, detail="The console is not configured")
    supplied = request.headers.get("X-Console-Token") or token or ""
    # Constant time, so a wrong token cannot be improved one character at a time.
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Bad or missing console token")


def demo_channel_or_503() -> resolve.ResolvedChannel:
    """The industry demo channel, whose customers the console and the web chat read and write (CHAT-TASK-015).

    Looked for once a request, in the endpoint's body: a sync dependency runs in
    the thread pool, and the turn a context variable sets there never reaches
    the endpoint. Not finding it is a 503 saying why; only the lookup is caught,
    so a ChannelUnavailable from further in is not mistaken for it.
    """
    try:
        return resolve.demo_channel()
    except resolve.ChannelUnavailable as error:
        raise HTTPException(status_code=503, detail=f"No industry demo channel: {error}") from None


def _format(event: events.ConsoleEvent) -> str:
    return f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"


async def _event_stream(replay: bool) -> AsyncIterator[str]:
    cursor = 0 if replay else events.latest_seq()
    silent_for = 0.0

    # Say something before there is anything to say, for two reasons. It flushes
    # the response headers: measured on the deployed site, without a first byte
    # the page sat on "connecting..." until the first keepalive, because a proxy
    # between here and the browser holds the response until something flushes it.
    # And it names this run of the process, so a console can tell a replayed
    # event from a brand-new one whose sequence number happens to be low.
    yield f'event: hello\ndata: {{"boot_id": "{events.BOOT_ID}"}}\n\n'

    while True:
        batch = events.since(cursor)
        if batch:
            cursor = batch[-1].seq
            silent_for = 0.0
            for event in batch:
                yield _format(event)
            # A comment, straight after the batch. On the deployed site a replay
            # burst stopped part-way and filled in on the next keepalive: a hop
            # between here and the browser held the tail until something else was
            # written. `no-transform` fixed that for single live events but not
            # for the burst. Now the something else comes at once, and whatever
            # is held is this line, which EventSource ignores.
            yield ": flush\n\n"
        else:
            silent_for += POLL_INTERVAL_SECONDS
            if silent_for >= KEEPALIVE_SECONDS:
                silent_for = 0.0
                yield ": keepalive\n\n"

        await asyncio.sleep(POLL_INTERVAL_SECONDS)


@router.get("/stream", dependencies=[Depends(require_console_token)])
async def stream(replay: bool = False) -> StreamingResponse:
    """Live tool-call feed for the director's console.

    Subscribing shows what happens from now on; `?replay=true` replays the buffer
    first, for a screen that connects after the conversation has already started.
    """
    return StreamingResponse(
        _event_stream(replay),
        media_type="text/event-stream",
        headers={
            # `no-transform` is for the proxies past nginx. On 2026-09-14 a tool
            # call reached the console ten-odd seconds late on the deployed site,
            # and a refreshed feed stopped part-way and filled in later: sent, but
            # held by a hop between here and the browser until the next keepalive
            # pushed it out. Both nginx hops already had buffering off; a proxy
            # that compresses a response has to hold it to do so, and this is the
            # directive that tells it not to.
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",  # nginx must not sit on the chunks
        },
    )


@router.get("/tools", response_model=ToolSwitch, dependencies=[Depends(require_console_token)])
def read_tool_switch() -> ToolSwitch:
    return ToolSwitch(enabled=tool_registry.tools_enabled())


@router.post("/tools", response_model=ToolSwitch, dependencies=[Depends(require_console_write)])
def flip_tool_switch(switch: ToolSwitch) -> ToolSwitch:
    """Turn every bot's tools off, or back on, for everyone at once.

    The one endpoint under here that writes something. What it writes is a flag
    in this process, not data: the same question asked twice, once with the back
    offices attached and once without, is the demo's own argument put to the
    customer as an experiment rather than a claim.

    The event is emitted only when the answer actually changes, so a second
    screen re-asserting the position it already holds does not put a line on the
    feed that reads as the operator having done something.
    """
    changed = switch.enabled != tool_registry.tools_enabled()
    enabled = tool_registry.set_tools_enabled(switch.enabled)
    if changed:
        events.emit(type=events.TOOLS_SWITCHED, status="on" if enabled else "off")
    return ToolSwitch(enabled=enabled)


@router.get(
    "/fault-drill", response_model=FaultDrill, dependencies=[Depends(require_console_token)]
)
def read_fault_drill() -> FaultDrill:
    return FaultDrill(armed=erp_client.fault_drill_armed())


@router.post(
    "/fault-drill", response_model=FaultDrill, dependencies=[Depends(require_console_write)]
)
def set_fault_drill(drill: FaultDrill) -> FaultDrill:
    """Arm the failure drill (task 27.1), or call it off before it fires.

    Armed, the next ERP call anybody's conversation makes fails as an
    unreachable ERP would, and the drill disarms itself. The console learns it
    fired from the feed. Evented only on a real change, like the tools switch.
    """
    changed = drill.armed != erp_client.fault_drill_armed()
    armed = erp_client.set_fault_drill(drill.armed)
    if changed:
        events.emit(type=events.FAULT_DRILL, status="armed" if armed else "disarmed")
    return FaultDrill(armed=armed)


@router.get(
    "/autoplay", response_model=AutoplayState, dependencies=[Depends(require_console_token)]
)
def read_autoplay() -> AutoplayState:
    return autoplay.state()


@router.post(
    "/autoplay", response_model=AutoplayState, dependencies=[Depends(require_console_write)]
)
def set_autoplay(switch: AutoplaySwitch) -> AutoplayState:
    """Play scene 1 with nobody typing (task 29), or stop it before its next line.

    It writes real orders to the real ERP and a card to the CRM, through the
    same web chat path a visitor uses -- which is why it is behind the write key
    and why a second run cannot start over the first.
    """
    if not switch.playing:
        autoplay.stop()
    elif autoplay.is_running() or not autoplay.start():
        raise HTTPException(status_code=409, detail="Autoplay is already running")
    return autoplay.state()


def _at(value) -> str:
    return value.isoformat(sep=" ", timespec="milliseconds") if value else ""


def _known_name(key_id: str) -> str | None:
    """The name this customer gave us, if their profile has not expired yet.

    A transcript from two months ago will only have a number, which is the honest
    answer: the name is in the profile, and profiles last seven days. Worth the
    lookup anyway -- a list of names is searchable by a human in a way a list of
    phone numbers is not. Read in the turn's channel.
    """
    try:
        profile = user_store.get(key_id)
    except ValueError:
        return None
    return profile.display_name if profile else None


def _known_names(key_ids) -> dict[str, str | None]:
    """Each customer's `_known_name`, read in a turn on the industry demo channel (CHAT-TASK-015).

    The channel is looked for once a request, not once a row. Without it the
    names are left out and the log says why -- not a 503: these lists only read
    a customer for their name, and the console polls two of them and takes
    their 503 for a missing token, which would clear the operator's.
    """
    try:
        channel = resolve.demo_channel()
    except resolve.ChannelUnavailable as error:
        logger.warning("console: no industry demo channel, so the names are left out (%s)", error)
        return {}
    with resolve.serving(channel):
        return {key_id: _known_name(key_id) for key_id in key_ids}


def _loads(value) -> dict | None:
    """A JSON column comes back as text on some drivers and parsed on others."""
    if value is None or isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else {"value": parsed}


@router.get(
    "/history", response_model=HistoryPage, dependencies=[Depends(require_console_token)]
)
def list_conversations(
    key: str | None = None,
    bot_id: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> HistoryPage:
    """Every demo that has been run, most recent first, but none from the website's window (`NOT_WEBCHAT`).

    `key` is a phone number in any of the ways one gets written -- it goes
    through the same normalisation the profiles are filed under, so the number a
    salesperson has in their phone finds the conversation the customer had.
    """
    limit = max(1, min(limit, MAX_LIMIT))
    offset = max(0, offset)

    where, params = [f"m.{NOT_WEBCHAT}"], []
    if key:
        try:
            where.append("m.key_id = %s")
            params.append(identity(key))
        except ValueError:
            # Not a number anything could be filed under, so nothing matches it.
            return HistoryPage(conversations=[], limit=limit, offset=offset)
    if bot_id:
        where.append("m.bot_id = %s")
        params.append(bot_id)
    clause = f" WHERE {' AND '.join(where)}"

    rows = audit_store.query(
        "SELECT m.conversation_id, MAX(m.key_id) AS key_id, MAX(m.channel) AS channel,"
        " MAX(m.bot_id) AS bot_id, COUNT(*) AS messages,"
        " MIN(m.created_at) AS started_at, MAX(m.created_at) AS last_at"
        f" FROM chat_messages m{clause}"
        " GROUP BY m.conversation_id ORDER BY last_at DESC LIMIT %s OFFSET %s",
        (*params, limit, offset),
    )
    if not rows:
        return HistoryPage(conversations=[], limit=limit, offset=offset)

    # Counted separately rather than joined in: a join against two one-to-many
    # tables multiplies the rows out, and COUNT(*) on the product is wrong in a
    # way that looks plausible.
    ids = [row["conversation_id"] for row in rows]
    placeholders = ", ".join(["%s"] * len(ids))
    tools = {
        row["conversation_id"]: row["n"]
        for row in audit_store.query(
            f"SELECT conversation_id, COUNT(*) AS n FROM tool_calls"
            f" WHERE conversation_id IN ({placeholders}) GROUP BY conversation_id",
            tuple(ids),
        )
    }
    usage = {
        row["conversation_id"]: row
        for row in audit_store.query(
            "SELECT conversation_id, COALESCE(SUM(input_tokens), 0) AS input_tokens,"
            " COALESCE(SUM(output_tokens), 0) AS output_tokens,"
            " COALESCE(SUM(cost_myr), 0) AS cost_myr,"
            # One row per API call, so the number of round trips is the row count.
            " COUNT(*) AS api_turns FROM model_usage"
            f" WHERE conversation_id IN ({placeholders}) GROUP BY conversation_id",
            tuple(ids),
        )
    }
    names = _known_names({row["key_id"] for row in rows})

    return HistoryPage(
        limit=limit,
        offset=offset,
        conversations=[
            ConversationSummary(
                conversation_id=row["conversation_id"],
                key_id=row["key_id"],
                display_name=names.get(row["key_id"]),
                channel=row["channel"],
                bot_id=row["bot_id"],
                messages=row["messages"],
                tool_calls=tools.get(row["conversation_id"], 0),
                input_tokens=int(usage.get(row["conversation_id"], {}).get("input_tokens", 0)),
                output_tokens=int(usage.get(row["conversation_id"], {}).get("output_tokens", 0)),
                api_turns=int(usage.get(row["conversation_id"], {}).get("api_turns", 0)),
                cost_myr=float(usage.get(row["conversation_id"], {}).get("cost_myr", 0)),
                started_at=_at(row["started_at"]),
                last_at=_at(row["last_at"]),
            )
            for row in rows
        ],
    )


# Declared before `/history/{conversation_id}`, and it has to be: routes match in
# the order they are declared, and that one would otherwise take "customers" for a
# conversation id and answer 404. Under /history/ at all so that the prefix rules
# nginx.conf and vite.config.ts already carry cover it -- see test_console_routing.
@router.get(
    "/history/customers",
    response_model=CustomerPage,
    dependencies=[Depends(require_console_token)],
)
def list_customers(
    key: str | None = None,
    limit: int = DEFAULT_LIMIT,
    offset: int = 0,
) -> CustomerPage:
    """Everybody who has run a demo, one row each, most recently active first.

    Counted off their conversations outside the website's window (`NOT_WEBCHAT`):
    somebody who has only talked to it is not listed.
    `key` narrows it to one number, normalised the way /history normalises it.
    """
    limit = max(1, min(limit, MAX_LIMIT))
    offset = max(0, offset)

    where, params = [f"m.{NOT_WEBCHAT}"], []
    if key:
        try:
            where.append("m.key_id = %s")
            params.append(identity(key))
        except ValueError:
            return CustomerPage(customers=[], limit=limit, offset=offset)
    clause = f" WHERE {' AND '.join(where)}"

    rows = audit_store.query(
        "SELECT m.key_id, COUNT(DISTINCT m.conversation_id) AS conversations,"
        " COUNT(*) AS messages, MAX(m.created_at) AS last_at,"
        " GROUP_CONCAT(DISTINCT m.bot_id ORDER BY m.bot_id) AS bots,"
        " GROUP_CONCAT(DISTINCT m.channel ORDER BY m.channel) AS channels"
        f" FROM chat_messages m{clause}"
        " GROUP BY m.key_id ORDER BY last_at DESC LIMIT %s OFFSET %s",
        (*params, limit, offset),
    )
    if not rows:
        return CustomerPage(customers=[], limit=limit, offset=offset)

    # Counted separately, for the reason list_conversations gives: a join against
    # two one-to-many tables multiplies the rows and COUNT(*) comes out wrong in a
    # way that looks plausible. By key_id, which both tables carry. Neither has an
    # index on it, which at demo volume is a scan of a few thousand rows.
    keys = [row["key_id"] for row in rows]
    placeholders = ", ".join(["%s"] * len(keys))
    tools = {
        row["key_id"]: row["n"]
        for row in audit_store.query(
            f"SELECT key_id, COUNT(*) AS n FROM tool_calls"
            f" WHERE key_id IN ({placeholders}) GROUP BY key_id",
            tuple(keys),
        )
    }
    costs = {
        row["key_id"]: row["cost_myr"]
        for row in audit_store.query(
            "SELECT key_id, COALESCE(SUM(cost_myr), 0) AS cost_myr FROM model_usage"
            f" WHERE key_id IN ({placeholders}) GROUP BY key_id",
            tuple(keys),
        )
    }
    names = _known_names(keys)

    return CustomerPage(
        limit=limit,
        offset=offset,
        customers=[
            CustomerSummary(
                key_id=row["key_id"],
                display_name=names.get(row["key_id"]),
                conversations=row["conversations"],
                messages=row["messages"],
                tool_calls=tools.get(row["key_id"], 0),
                cost_myr=float(costs.get(row["key_id"], 0)),
                bots=_listed(row["bots"]),
                channels=_listed(row["channels"]),
                last_at=_at(row["last_at"]),
            )
            for row in rows
        ],
    )


def _listed(concatenated) -> list[str]:
    """A GROUP_CONCAT column back into the list it was built from."""
    if not concatenated:
        return []
    if isinstance(concatenated, bytes):
        concatenated = concatenated.decode("utf-8")
    return [part for part in str(concatenated).split(",") if part]


@router.get(
    "/history/{conversation_id}",
    response_model=ConversationDetail,
    dependencies=[Depends(require_console_token)],
)
def read_conversation(conversation_id: str) -> ConversationDetail:
    """One conversation in full: what was said, and what was called in between.

    One from the website's window (`NOT_WEBCHAT`) is answered as one that does
    not exist, word for word, and nothing more about it is read.
    """
    messages = audit_store.query(
        "SELECT id, key_id, channel, bot_id, role, content, source, created_at"
        " FROM chat_messages WHERE conversation_id = %s ORDER BY id",
        (conversation_id,),
    )
    if not messages or any(row["channel"] == audit.WEBCHAT for row in messages):
        raise HTTPException(status_code=404, detail="No such conversation")

    calls = audit_store.query(
        "SELECT message_id, tool, tool_use_id, input, output, duration_ms, status, created_at"
        " FROM tool_calls WHERE conversation_id = %s ORDER BY id",
        (conversation_id,),
    )
    by_message: dict[int | None, list[ToolCallRecord]] = {}
    for call in calls:
        by_message.setdefault(call["message_id"], []).append(
            ToolCallRecord(
                tool=call["tool"],
                tool_use_id=call["tool_use_id"],
                input=_loads(call["input"]),
                output=call["output"],
                duration_ms=call["duration_ms"],
                status=call["status"],
                at=_at(call["created_at"]),
            )
        )

    totals = audit_store.query(
        "SELECT COALESCE(SUM(input_tokens), 0) AS input_tokens,"
        " COALESCE(SUM(output_tokens), 0) AS output_tokens,"
        " COALESCE(SUM(cache_write_tokens), 0) AS cache_write_tokens,"
        " COALESCE(SUM(cache_read_tokens), 0) AS cache_read_tokens,"
        " COALESCE(SUM(cost_myr), 0) AS cost_myr,"
        " COUNT(*) AS api_turns"
        " FROM model_usage WHERE conversation_id = %s",
        (conversation_id,),
    )
    total = totals[0] if totals else {}

    return ConversationDetail(
        conversation_id=conversation_id,
        key_id=messages[0]["key_id"],
        display_name=_known_names([messages[0]["key_id"]]).get(messages[0]["key_id"]),
        channel=messages[0]["channel"],
        bot_id=messages[0]["bot_id"],
        messages=[
            TranscriptMessage(
                id=row["id"],
                role=row["role"],
                content=row["content"],
                source=row["source"],
                at=_at(row["created_at"]),
                tool_calls=by_message.get(row["id"], []),
            )
            for row in messages
        ],
        input_tokens=int(total.get("input_tokens", 0)),
        output_tokens=int(total.get("output_tokens", 0)),
        cache_write_tokens=int(total.get("cache_write_tokens", 0)),
        cache_read_tokens=int(total.get("cache_read_tokens", 0)),
        api_turns=int(total.get("api_turns", 0)),
        cost_myr=float(total.get("cost_myr", 0)),
    )


@router.post(
    "/demo-summary",
    response_model=DemoSummaryResult,
    dependencies=[Depends(require_console_write)],
)
def send_demo_summary(request: DemoSummaryRequest) -> DemoSummaryResult:
    """Close the demo off: count what really happened and send it to the customer.

    The second endpoint under here that writes something, and the first that
    writes something a customer reads. Worth saying plainly, because the note on
    `require_console_token` was written when everything below it was read-only:
    the console token can now put a message on somebody's phone. It is still the
    right gate -- the person holding it is the person running the demo, standing
    next to the phone -- but it is no longer only a viewing key.

    Which conversation is deliberately answered from the audit log rather than
    from the live feed. The feed carries no customer on it (see
    `events.ConsoleEvent`), so the console screen genuinely does not know who is
    being served; the log does.

    The customer is read, and the summary sent, in a turn on the industry demo
    channel (CHAT-TASK-015).
    """
    key_id, conversation_id = _conversation_to_close(request.key_id)
    counted = summary.tally(conversation_id)
    if counted is None:
        raise HTTPException(status_code=404, detail="Nothing recorded for that conversation")

    with resolve.serving(demo_channel_or_503()):
        return _send_demo_summary(key_id, conversation_id, counted)


def _send_demo_summary(key_id: str, conversation_id: str, counted) -> DemoSummaryResult:
    """`send_demo_summary` once the conversation is counted, in a turn on the industry demo channel."""
    profile = user_store.get(key_id)
    if profile is None or not profile.phone:
        # A record that has expired, or a customer who reached us behind a
        # username. Neither is a number Meta will deliver to.
        raise HTTPException(
            status_code=409, detail="No phone number on file for that customer any more"
        )

    text = summary.compose(counted, profile.language)
    notify.send_now(profile.phone, text)
    return DemoSummaryResult(
        key_id=key_id,
        display_name=profile.display_name,
        conversation_id=conversation_id,
        minutes=counted.minutes,
        tool_calls=counted.counted,
        text=text,
    )


def _conversation_to_close(key: str | None) -> tuple[str, str]:
    """The customer and the conversation the summary is about.

    Named explicitly where the operator names them, and otherwise the most recent
    conversation on file -- which is the one that just happened, because the demo
    that just happened is the one being closed. Either way none from the
    website's window (`NOT_WEBCHAT`): somebody who has just written in it is not
    the customer standing in the room.
    """
    where, params = f"WHERE {NOT_WEBCHAT}", ()
    if key:
        try:
            where, params = f"WHERE {NOT_WEBCHAT} AND key_id = %s", (identity(key),)
        except ValueError:
            raise HTTPException(status_code=400, detail="Not a phone number") from None

    rows = audit_store.query(
        f"SELECT key_id, conversation_id FROM chat_messages {where} ORDER BY id DESC LIMIT 1",
        params,
    )
    if not rows:
        raise HTTPException(status_code=404, detail="No conversation to summarise")
    return rows[0]["key_id"], rows[0]["conversation_id"]


@router.get(
    "/handover", response_model=HandoverList, dependencies=[Depends(require_console_token)]
)
def list_handovers() -> HandoverList:
    """Whose conversations a person is holding right now.

    Polled rather than pushed. The feed carries the transitions as spans, which
    is what makes the moment visible in the room, but a banner driven off the
    feed alone would go out whenever the ring buffer rolled or the backend
    restarted -- and a console that says nothing is happening while the bot sits
    silent is the one failure this feature cannot have.
    """
    with resolve.serving(demo_channel_or_503()):
        return _handovers()


def _handovers() -> HandoverList:
    """Whose conversations a person is holding, in the turn's channel; looks for no channel itself."""
    return HandoverList(
        customers=[
            HandoverCustomer(
                key_id=row["key_id"],
                display_name=row["display_name"],
                bot_id=row["bot_id"],
                since=row["since"],
            )
            for row in handover.waiting()
        ]
    )


@router.post(
    "/handover", response_model=HandoverList, dependencies=[Depends(require_console_write)]
)
def set_handover(request: HandoverRequest) -> HandoverList:
    """Take a conversation off the bot, or give it back.

    Giving it back sends the customer nothing, which is the whole acceptance
    criterion: they were never told a machine had them, and "the robot is back
    now" is the one sentence that would make the join visible.

    The channel is looked for once, for the switch and the list it answers
    with: looked for again, a second miss would be a 503 for a takeover
    already written.
    """
    key_id = _known_key(request.key_id)
    channel = _not_assigning(demo_channel_or_503())
    with resolve.serving(channel):
        return _set_handover(key_id, request.active)


def _set_handover(key_id: str, active: bool) -> HandoverList:
    """`set_handover`, in a turn on the industry demo channel."""
    profile = user_store.get(key_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="Nobody on file under that number")
    if active:
        # A colleague's own action (CHAT-TASK-021): the round starts with them,
        # not waiting for one, and pressing it again on a round already theirs
        # renews it as a reply would.
        handover.hold(profile, reason="taken over from the console", via=handover.VIA_CONSOLE)
    else:
        handover.end(profile)
    return _handovers()


@router.post(
    "/reply", response_model=HandoverReplyResult, dependencies=[Depends(require_console_write)]
)
def reply_as_human(request: HandoverReplyRequest) -> HandoverReplyResult:
    """Send what the person at the console just typed, as the business.

    Only while they actually hold the conversation. A reply typed into a chat the
    bot is still answering would arrive beside the bot's own next message, and
    the customer would be talking to two people who cannot see each other.

    It goes out with no mark on it and is filed as an assistant turn, because to
    the customer it is simply the answer. The audit log knows better: the row
    carries `source = human`, which is the only place the difference is kept.

    Read and sent in a turn on the industry demo channel (CHAT-TASK-015).
    """
    key_id = _known_key(request.key_id)
    channel = _not_assigning(demo_channel_or_503())
    with resolve.serving(channel):
        return _reply_as_human(key_id, request.text)


def _reply_as_human(key_id: str, typed: str) -> HandoverReplyResult:
    """`reply_as_human`, in a turn on the industry demo channel."""
    profile = user_store.get(key_id)
    if not handover.active(profile):
        raise HTTPException(status_code=409, detail="That conversation is not in your hands")

    text = typed.strip()
    if not text:
        raise HTTPException(status_code=400, detail="Nothing to send")

    # The number where there is one, the BSUID otherwise -- `whatsapp._recipient`
    # addresses both, and the rest of this service has keyed on `key_id` since
    # task 32. Requiring a phone here was a hole a cold review walked through: a
    # customer who hides their number could be silenced by the keyword path and
    # then never answered by anybody, bot or human.
    notify.send_now(
        profile.phone or profile.key_id, text, label=notify.HUMAN_TOOL, source=audit.HUMAN
    )
    # They are still here, so the takeover does not lapse under them. Only this
    # counts: a customer typing into the silence is not evidence anybody is
    # reading it.
    handover.touch(user_store.get(key_id))
    return HandoverReplyResult(key_id=key_id, display_name=profile.display_name, text=text)


def _not_assigning(channel: resolve.ResolvedChannel) -> resolve.ResolvedChannel:
    """`channel`, unless it assigns its conversations: then a 409, with nothing written or sent (R-9.16).

    The workbench has those conversations (CHAT-TASK-070, DESIGN_WORKBENCH.md
    0.4 7.4): taking one over, giving it back or replying here would go round
    its assignment. As the cached channel says, so for a few seconds after the
    switch goes off this still refuses, which is accepted. The lists stay
    readable.
    """
    if channel.assignment_enabled:
        raise HTTPException(
            status_code=409, detail="This channel's conversations are handled in the workbench"
        )
    return channel


def _known_key(key: str) -> str:
    """The identity a customer is filed under, from whatever the console sent."""
    try:
        return identity(key)
    except ValueError:
        raise HTTPException(status_code=400, detail="Not a phone number") from None
