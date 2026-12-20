import asyncio
import json
from unittest.mock import patch

import pytest
from app.config import settings
from app.console import cost, events
from app.main import app
from app.routers import console
from fastapi.testclient import TestClient

TOKEN = "console-token-for-tests"


@pytest.fixture(autouse=True)
def clean_buffer():
    events.clear()
    yield
    events.clear()


@pytest.fixture(autouse=True)
def console_token():
    """Every test here talks to a console that has a token configured.

    Without this the router refuses before it reaches anything worth testing,
    which is the point of the two tests below that opt out of it explicitly.
    """
    with patch.object(settings, "console_token", TOKEN):
        yield


def _emit_call(tool: str = "erp_search_sku", tool_use_id: str = "tu_1") -> None:
    events.emit(
        type=events.TOOL_START, tool=tool, tool_use_id=tool_use_id, input={"keyword": "earbuds"}
    )
    events.emit(
        type=events.TOOL_END,
        tool=tool,
        tool_use_id=tool_use_id,
        output="12 units",
        duration_ms=42,
        status="ok",
    )


def test_events_are_numbered_in_order():
    first = events.emit(type=events.TOOL_START, tool="a", tool_use_id="1")
    second = events.emit(type=events.TOOL_END, tool="a", tool_use_id="1", status="ok")

    assert second.seq > first.seq
    assert [e.seq for e in events.since(0)] == [first.seq, second.seq]


def test_since_returns_only_newer_events():
    first = events.emit(type=events.TOOL_START, tool="a", tool_use_id="1")
    second = events.emit(type=events.TOOL_END, tool="a", tool_use_id="1", status="ok")

    assert [e.seq for e in events.since(first.seq)] == [second.seq]
    assert events.since(second.seq) == []


def test_buffer_drops_the_oldest_instead_of_growing():
    for i in range(events.MAX_EVENTS + 10):
        events.emit(type=events.TOOL_START, tool="a", tool_use_id=str(i))

    kept = events.since(0)
    assert len(kept) == events.MAX_EVENTS
    assert kept[0].tool_use_id == "10"  # the first ten fell off the back


def test_the_endpoint_answers_as_an_event_stream():
    """Called directly, because the response body here never ends.

    The token check moved into a dependency when task 37.1 put the transcript
    endpoints behind the same gate, so this call skips it -- which is fine for
    what this test is about, and the two below drive the gate over HTTP where a
    refused request returns instead of opening an endless stream.
    """
    response = asyncio.run(console.stream(replay=True))

    assert response.media_type == "text/event-stream"
    # A set, not an exact string: `no-transform` joined it on 2026-09-14 -- see
    # test_the_stream_tells_every_proxy_on_the_way_not_to_touch_it.
    assert "no-cache" in {d.strip() for d in response.headers["cache-control"].split(",")}
    assert response.headers["x-accel-buffering"] == "no"  # or nginx sits on the chunks


def test_the_stream_opens_by_naming_the_process_behind_it():
    """Two jobs for one frame.

    The headers have to leave at once or a buffering proxy sits on them -
    measured on the deployed site, without a first byte the page showed
    "connecting..." until the first keepalive, up to fifteen seconds into a demo.
    And the boot id is how a console tells a replayed event from a new one after
    a redeploy, since sequence numbers start over with the process.
    """
    frames = asyncio.run(_take(console._event_stream(replay=True), count=1))

    assert frames[0].startswith("event: hello\n")
    assert json.loads(frames[0].splitlines()[1].removeprefix("data: ")) == {
        "boot_id": events.BOOT_ID
    }


def test_replay_sends_the_buffered_calls_in_sse_frames():
    _emit_call()

    _hello, *frames = asyncio.run(_take(console._event_stream(replay=True), count=3))

    assert frames[0].startswith("event: tool_start\n")
    assert frames[1].startswith("event: tool_end\n")
    payloads = [json.loads(frame.splitlines()[1].removeprefix("data: ")) for frame in frames]
    assert payloads[0]["input"] == {"keyword": "earbuds"}
    assert payloads[1]["duration_ms"] == 42
    assert payloads[1]["status"] == "ok"


def test_every_batch_is_followed_straight_away_by_something_that_pushes_it_out():
    """Found on the deployed site on 2026-09-14, after `no-transform` had fixed
    the live feed: a refreshed console still showed a replay that stopped
    part-way and filled in on the next keepalive, up to fifteen seconds later.
    Something on the way held the tail of the burst until another write came.

    So a write comes at once: a comment frame, which EventSource ignores, right
    after the last event of every batch. Whatever is holding "the last bytes"
    is then holding the comment, not a tool call.
    """
    _emit_call()

    _hello, start, end, after = asyncio.run(_take(console._event_stream(replay=True), count=4))

    assert start.startswith("event: tool_start\n")
    assert end.startswith("event: tool_end\n")
    # A comment in SSE is a line starting with a colon. It must arrive now, not
    # after KEEPALIVE_SECONDS -- `_take` gives up after five.
    assert after.startswith(":")


async def _take(stream, count: int) -> list[str]:
    frames = []
    try:
        for _ in range(count):
            frames.append(await asyncio.wait_for(stream.__anext__(), timeout=5))
    finally:
        await stream.aclose()
    return frames


def test_a_fresh_subscriber_gets_what_happens_next_not_the_backlog():
    _emit_call(tool="stale_tool", tool_use_id="old")

    chunk = asyncio.run(_first_chunk_after_a_new_event())

    assert "stale_tool" not in chunk
    assert "fresh_tool" in chunk


def test_the_stream_tells_every_proxy_on_the_way_not_to_touch_it():
    """Found on the deployed site on 2026-09-14: a tool call made on a phone
    reached the console screen ten-odd seconds late, and a refresh showed a feed
    that stopped part-way and filled itself in later. The rest had been sent; a
    hop between here and the browser held it until the next keepalive pushed it
    out. Both nginx hops already had buffering off, which points past them at
    the edge proxy -- and `no-transform` is the directive that tells a proxy not
    to compress or rewrite a response, which is what holds an event stream back.

    Read off the response object rather than through a client: the stream never
    ends, so reading it would never return.
    """
    response = asyncio.run(console.stream(replay=False))
    try:
        directives = {part.strip() for part in response.headers["cache-control"].split(",")}
        assert "no-transform" in directives
    finally:
        asyncio.run(response.body_iterator.aclose())


@pytest.mark.parametrize("query", ["", "?token=", "?token=not-the-token"])
def test_the_stream_refuses_without_the_right_token(query):
    with patch.object(settings, "console_token", TOKEN):
        with TestClient(app) as http:
            assert http.get(f"/console/stream{query}").status_code == 401


def test_an_unconfigured_token_closes_the_stream_rather_than_opening_it():
    """The feed carries live orders and customer records, and nginx forwards it.

    A missing secret must not read as "no gate needed" -- that is exactly how
    this endpoint spent task 3 to task 12 unprotected.
    """
    with patch.object(settings, "console_token", ""):
        with TestClient(app) as http:
            assert http.get("/console/stream?token=anything").status_code == 503


def test_a_usage_event_carries_the_ringgit_it_cost():
    tokens = {"input": 1000, "output": 500, "cache_write": 0, "cache_read": 0}
    events.emit(
        type=events.USAGE,
        model="claude-opus-5",
        tokens=tokens,
        cost_myr=cost.cost_myr("claude-opus-5", tokens),
    )

    (event,) = events.since(0)
    assert event.tool == ""  # a usage event belongs to the turn, not to a tool
    # 1000 in at $5/MTok + 500 out at $25/MTok = $0.0175.
    assert event.cost_myr == pytest.approx(0.0175 * cost.USD_TO_MYR)


def test_cached_tokens_are_billed_at_their_own_rates():
    plain = cost.cost_myr("claude-sonnet-5", _tokens(input=1000))
    written = cost.cost_myr("claude-sonnet-5", _tokens(cache_write=1000))
    read = cost.cost_myr("claude-sonnet-5", _tokens(cache_read=1000))

    assert written == pytest.approx(plain * cost.CACHE_WRITE_MULTIPLIER)
    assert read == pytest.approx(plain * cost.CACHE_READ_MULTIPLIER)


def test_the_default_model_is_priced_at_its_own_rate():
    """Left out of the table it would be quoted as Opus, fifty times too high."""
    quoted = cost.cost_myr("claude-haiku-5-5", _tokens(input=10_000, output=1_000))

    # 10,000 in at $0.10/MTok + 1,000 out at $0.50/MTok = $0.0015.
    assert quoted == pytest.approx(0.0015 * cost.USD_TO_MYR)


def test_haiku_5_5_costs_more_once_the_prompt_passes_100k_tokens():
    """Cached tokens count towards the length, and the whole call moves to the dearer rates."""
    at_the_line = cost.cost_myr("claude-haiku-5-5", _tokens(input=1_000, cache_read=99_000, output=100))
    past_it = cost.cost_myr("claude-haiku-5-5", _tokens(input=1_001, cache_read=99_000, output=100))

    # $0.10 / $0.01 / $0.50 per MTok, then $0.50 / $0.05 / $2.50.
    assert at_the_line == pytest.approx((1_000 * 0.10 + 99_000 * 0.01 + 100 * 0.50) / 1e6 * cost.USD_TO_MYR)
    assert past_it == pytest.approx((1_001 * 0.50 + 99_000 * 0.05 + 100 * 2.50) / 1e6 * cost.USD_TO_MYR)

    # A customer's PDF is written to the cache on the turn it arrives.
    written = cost.cost_myr("claude-haiku-5-5", _tokens(cache_write=100_001))
    assert written == pytest.approx(100_001 * 0.50 * cost.CACHE_WRITE_MULTIPLIER / 1e6 * cost.USD_TO_MYR)


def test_an_unpriced_model_is_quoted_at_the_dearest_rate_we_know():
    """Quoting low would be a promise we cannot keep once the bill arrives."""
    unknown = cost.cost_myr("claude-something-new", _tokens(input=1000, output=1000))
    dearest = cost.cost_myr("claude-opus-5", _tokens(input=1000, output=1000))

    assert unknown == dearest


def _tokens(**counts: int) -> dict[str, int]:
    return {"input": 0, "output": 0, "cache_write": 0, "cache_read": 0, **counts}


async def _first_chunk_after_a_new_event() -> str:
    stream = console._event_stream(replay=False)
    await stream.__anext__()  # the hello frame that flushes the headers
    pending = asyncio.create_task(stream.__anext__())
    try:
        # Let the generator take its cursor before anything new is emitted --
        # that ordering is exactly what a real subscriber experiences.
        await asyncio.sleep(0.05)
        events.emit(type=events.TOOL_START, tool="fresh_tool", tool_use_id="new")
        return await asyncio.wait_for(pending, timeout=5)
    finally:
        await stream.aclose()
