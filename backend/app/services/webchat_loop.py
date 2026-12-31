"""Asking the model about a web chat sentence, with the tools a conversation may use (CHAT-TASK-215).

DESIGN_INTEGRATION.md 6 (T-1, T-2, T-3, T-7) and 15.16. The parts are the
earlier tasks': one lookup and what may be used (app.services.webchat_query),
making a card (app.services.webchat_actions), and the web chat's client and
prompt (app.services.llm). This strings them together; nothing calls it yet:
the sentence's flow, which decides when to come here, is the fourteenth step's.

`answer` asks the model at most `MAX_ASKS` times, every request with the same
tools and the same prompt; the business system is asked at most `MAX_CALLS`
times. The last ask, and every ask once the calls are used up, says no tool
may be used. A call counts when it is sent: a lookup as the lookup says, a
card made or refused always (making it cannot say whether the preview went
out), one held back never. Calls in one answer past those left are `no_more`,
nothing sent.

The sentence has `SENTENCE_SECONDS` from the moment its caller took the
conversation's lock (`started`, on `now()`'s clock). Every request waits no
longer than what is left, the model's no longer than 40 seconds either; with
less than `LAST_SECONDS` left the model is not asked again, the first time
included, and the sentence is answered `unfinished`: the model has answered,
as far as a failure's mark goes.

An answer that asks for tools has each of them given a result, those not done
included, or the next request would be refused. One that was refused or cut
off has none of its tools run, and is the apology; any other is the answer,
bold as the window reads it. Each answer's blocks go back as they came,
thinking included.

A write in an answer goes first: the first one named among the tools with its
input in form is the one, those before it out of form `bad_input`, those after
it `one_at_a_time` whatever their input. A member's identity is read again
before it; lapsed, every call in the answer is `signed_out`. A card made, or
held back, ends the sentence with its own words, and what the model wrote
beside it is not sent. A preview refused, or not available, is told to the
model, and the lookups of the same answer are made.

The model failing, at any ask, is the sentence failing once: the apology, and
the error for the caller (DESIGN_AI_INTERFACE.md 4.4). What was looked up is
this sentence's only; the caller keeps the answer alone.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime

from app.bots.registry import BotConfig
from app.integrations import actions, inputs
from app.integrations import manifest as manifests
from app.services import ai_client, llm, webchat_actions, webchat_query
from app.services.user_store import UserProfile
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

logger = logging.getLogger(__name__)

# A sentence's limits (T-1, T-2).
MAX_ASKS = 4
MAX_CALLS = 6
SENTENCE_SECONDS = 50.0
LAST_SECONDS = 10.0

# The model's answer asks for tools; anything else stopped it.
TOOL_USE = "tool_use"

# The sentence's clock, and the wall's for the identity and the database. Tests.
_clock = time.monotonic
_wall = time.time


def now() -> float:
    """The moment on the clock `answer`'s `started` is read from."""
    return _clock()


def _engine():
    return tenancy_db.runtime_engine()


@dataclass(frozen=True)
class Answered:
    """What a sentence came to (15.16): the reply; the model's error if it failed; the card it made; whether
    it was held back. The repr shows no reply."""

    reply: str = field(repr=False)
    failure: BaseException | None = None
    card: actions.Shown | None = None
    held: bool = False


# --- what the prompt is told


def _signed_in(offered: webchat_query.Offer) -> str | None:
    return webchat_query.encoded(list(offered.signed_in_only)) if offered.signed_in_only else None


def _recent(channel: resolve.ResolvedChannel, profile: UserProfile) -> str | None:
    """The last writes (15.13) as JSON for the prompt; None for none, and for none that could be read."""
    who = actions.Who(channel.id, profile.conversation_id or "", profile.web_member)
    try:
        with _engine().connect() as connection:
            recent = actions.recent(connection, who=who, now=datetime.fromtimestamp(_wall()))
    except Exception as error:  # noqa: BLE001 - answered without them; the type alone is logged
        logger.error("web chat channel %s: the last writes could not be read (%s)", channel.id, type(error).__name__)
        return None
    if not recent:
        return None
    return webchat_query.encoded(
        [{"capability": one.capability, "status": one.status, "code": one.error_code, "summary": one.summary}
         for one in recent]
    )


# --- the loop


def answer(
    bot: BotConfig,
    channel: resolve.ResolvedChannel,
    profile: UserProfile,
    offered: webchat_query.Offer,
    *,
    started: float,
) -> Answered:
    """The answer to the visitor's newest sentence, the last of `profile`'s history, with what `offered` gives.

    In a turn on the web chat channel, the conversation held since `started`
    (on `now()`'s clock) and its id given. Raises nothing for the model, the
    business system, the database or Redis.
    """
    deadline = started + SENTENCE_SECONDS
    language = llm.web_language(profile.language, profile.history)
    system = llm.build_web_tools_system_blocks(bot, signed_in=_signed_in(offered), recent=_recent(channel, profile))
    tools = [tool.for_model() for tool in offered.tools]
    messages = llm.web_messages(profile.history)
    sentence = _Sentence(channel, profile, offered, deadline)
    for asked in range(1, MAX_ASKS + 1):
        left = deadline - _clock()
        if left < LAST_SECONDS:
            logger.info("web chat channel %s: out of time before ask %s, after %s calls", channel.id, asked,
                        sentence.calls)
            return Answered(llm.UNFINISHED_REPLY.pick(language))
        try:
            response = llm.ask_web_model(
                bot, system, messages, tools,
                tools_allowed=asked < MAX_ASKS and sentence.calls < MAX_CALLS,
                read_seconds=min(llm.WEB_READ_TIMEOUT_SECONDS, left),
            )
        except ai_client.FAILURES as error:
            logger.exception("Claude API call failed for the web chat, at ask %s", asked)
            return Answered(llm.FALLBACK_REPLY.pick(language), failure=error)
        calls = [block for block in response.content if block.type == TOOL_USE]
        if response.stop_reason != TOOL_USE or not calls or asked == MAX_ASKS:
            return Answered(llm.web_answer(bot, response, language))
        results = sentence.run(calls)
        if isinstance(results, Answered):
            return results
        messages = [*messages, {"role": "assistant", "content": response.content}, {"role": "user", "content": results}]
    raise AssertionError("the last ask always answers")


class _Sentence:
    """The business system's side of one sentence: the calls sent and the bytes given so far."""

    def __init__(self, channel, profile, offered, deadline: float):
        self.channel, self.profile, self.offered, self.deadline = channel, profile, offered, deadline
        self.calls = 0
        self.bytes = 0

    def _left(self) -> float:
        return max(self.deadline - _clock(), 0.0)

    def _is_write(self, name: object) -> bool:
        tool = self.offered.tool(name)
        return tool is not None and tool.usable.effective_risk != manifests.READ

    def run(self, calls: list) -> Answered | list[dict]:
        """A result for every call in one answer, in its order; or what ends the sentence, a card made or held."""
        given: dict[str, str] = {}
        writes = [call for call in calls if self._is_write(call.name)]
        if writes:
            ended = self._write(calls, writes, given)
            if ended is not None:
                return ended
        for call in calls:
            if call.id not in given:
                given[call.id] = self._look_up(call)
        return [{"type": "tool_result", "tool_use_id": call.id, "content": given[call.id]} for call in calls]

    def _look_up(self, call) -> str:
        if self.calls >= MAX_CALLS:
            return webchat_query.said(webchat_query.NO_MORE)
        looked = webchat_query.look_up(
            self.channel, self.profile, self.offered, call.name, call.input,
            tool_use_id=call.id, seconds_left=self._left(), used_bytes=self.bytes,
        )
        self.calls += looked.sent
        self.bytes += looked.bytes
        return looked.text

    def _write(self, calls: list, writes: list, given: dict[str, str]) -> Answered | None:
        """The one write of the answer, as 15.16 picks it; the others' results put in `given`."""
        chosen = None
        for call in writes:
            if chosen is not None:
                given[call.id] = webchat_query.said(webchat_query.ONE_AT_A_TIME)
                continue
            schema = self.offered.tool(call.name).usable.capability.input_schema
            problems = inputs.check_input(schema, call.input)
            if problems:
                given[call.id] = webchat_query.said(webchat_query.BAD_INPUT, errors=problems)
            else:
                chosen = call
        if chosen is None:
            return None
        if self.calls >= MAX_CALLS:
            given[chosen.id] = webchat_query.said(webchat_query.NO_MORE)
            return None
        if self.offered.member:
            member = webchat_query._member_now(self.channel, self.profile, _wall())
            if member == webchat_query.SIGNED_OUT:
                for call in calls:
                    given[call.id] = webchat_query.said(webchat_query.SIGNED_OUT)
                return None
            if member == webchat_query.UNAVAILABLE:
                given[chosen.id] = webchat_query.said(webchat_query.UNAVAILABLE)
                return None
        made = webchat_actions.make_card(
            self.channel, self.profile, chosen.name, chosen.input, seconds_left=self._left(), more=len(writes) > 1
        )
        if made.outcome != webchat_actions.HELD:
            self.calls += 1
        if made.outcome in (webchat_actions.CARD, webchat_actions.HELD):
            return Answered(made.words, card=made.card, held=made.outcome == webchat_actions.HELD)
        given[chosen.id] = self._refused(made) if made.outcome == webchat_actions.REFUSED else (
            webchat_query.said(webchat_query.UNAVAILABLE)
        )
        return None

    def _refused(self, made: webchat_actions.Made) -> str:
        """The other side's code and message, as they came; counted towards the sentence's bytes."""
        told = {"ok": False, "reason": made.error_code}
        if made.message is not None:
            told["message"] = made.message
        words = webchat_query.encoded(told)
        size = len(words.encode("utf-8"))
        if self.bytes + size > webchat_query.SENTENCE_BYTES:
            return webchat_query.said(webchat_query.TOO_MUCH)
        self.bytes += size
        return words
