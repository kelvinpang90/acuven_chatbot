"""AI usage reported to ai_billing_hub (app/services/usage_report.py, DESIGN_BILLING_USAGE.md).

The real billing client throughout. The network is `FakeHub`, the outbox is in
a temporary folder, and the client's clock and the module's are one
`FakeClock`, moved by hand; the writer looks at the clock every hundredth of a
second here instead of every second. What the stand-in answers, the outbox's
table and the retry timings are the design's appendix, "给测试用".
"""
import json
import logging
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest
from acuven_billing_client import BillingClient, BillingClientConfig, Response, TransportError

from app.config import Settings, settings
from app.services import audit, usage_report
from app.tenancy import resolve
from app.tenancy.db import InstanceError
from tests.test_migrations import at_head, insert, raw, tenant_row

# Plain words, not the shape of a real key: the secret scan before a push goes by shape.
API_KEY = "plain-words-standing-in-for-the-billing-api-key"
SECRET = "plain-words-standing-in-for-the-billing-signing-secret"

# The package's own formats decide which of these its `from_env` takes; the
# first it does is used, and the hub answers its reconciliation with the same.
_ID_SHAPES = (
    ("1", "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"),
    ("1", "1", "2"),
    ("v1", "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"),
    ("v1", "1", "2"),
)

TOKENS = {"input": 120, "output": 45, "cache_write": 300, "cache_read": 2000}
MODEL = "claude-haiku-5-5"
# What a turn knows that the hub must never be told (4.1).
CUSTOMER = "60123456789"
BOT = "retail"
CONVERSATION = "6f0d9a52-3c1e-4d8b-9a77-0c2b5e1f4a10"


def _typed(value: str):
    return int(value) if value.isdigit() else value


class FakeClock:
    """Unix seconds, from now, moved only by `advance`."""

    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeHub:
    """ai_billing_hub as the client's transport sees it: `ok`, `down` (no answer) or `auth` (a wrong secret)."""

    def __init__(self, tenant_id, project_id) -> None:
        self.tenant_id = tenant_id
        self.project_id = project_id
        self.mode = "ok"
        self.requests: list[str] = []
        self.accepted: list[str] = []

    def send(self, method, url, headers, body, timeout):
        self.requests.append(method)
        if self.mode == "down":
            raise TransportError("connection refused")
        if self.mode == "auth":
            answer = {"error": {"code": "INTEGRATION_AUTH_FAILED"}, "retryable": True}
            return Response(status=401, body=json.dumps(answer).encode())
        if method == "GET":
            return Response(status=200, body=json.dumps({"data": self._status()}).encode())
        events = json.loads(body)["events"]
        results = [
            {"index": index, "event_id": event["event_id"], "status": "accepted"}
            for index, event in enumerate(events)
        ]
        self.accepted.extend(event["event_id"] for event in events)
        return Response(status=200, body=json.dumps({"data": {"results": results}}).encode())

    def _status(self) -> dict:
        return {
            "tenant_id": self.tenant_id,
            "project_id": self.project_id,
            "billing_mode": "INTERNAL",
            "billing_status": "ACTIVE",
            "account_status": "ACTIVE",
            "project_integration_status": "ACTIVE",
            "effective_status": "ALLOW_AI",
            "status_version": 1,
            "reason_code": None,
            "effective_at": "2026-12-25T00:00:00Z",
        }


class Built:
    """Every client the module built, and the thread each was built on."""

    def __init__(self) -> None:
        self.clients: list[BillingClient] = []
        self.threads: list[threading.Thread] = []


def wait_for(condition, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail("waited too long")
        time.sleep(0.01)


def rows(outbox) -> list[dict]:
    """The outbox's rows, oldest first: every status, since a delivered row stays."""
    conn = sqlite3.connect(outbox)
    try:
        found = conn.execute("SELECT event_id, payload, status FROM usage_outbox ORDER BY rowid").fetchall()
    finally:
        conn.close()
    return [{"event_id": event_id, "raw": bytes(payload), "status": status} for event_id, payload, status in found]


def flat(payload: dict) -> dict:
    """A payload's fields, wherever the client nests them."""
    found = {}
    for key, value in payload.items():
        if isinstance(value, dict):
            found.update(flat(value))
        else:
            found[key] = value
    return found


def moment(value) -> datetime:
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def record(request_id: str, kind: str = "reply", tokens: dict = TOKENS) -> None:
    usage_report.record_model_call(kind=kind, model=MODEL, request_id=request_id, tokens=tokens)


def errors(caplog, words: str) -> list[logging.LogRecord]:
    return [
        entry
        for entry in caplog.records
        if entry.name == usage_report.logger.name and entry.levelno >= logging.ERROR and words in entry.getMessage()
    ]


def a_channel(tenant_slug: str) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=7,
        phone_number_id="3000000007",
        status="active",
        tenant_id=7,
        tenant_slug=tenant_slug,
        tenant_status="active",
        app_id="1000000007",
        business_token="unused",
        app_secret="unused",
    )


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, caplog):
    """No run left from the test before, and none left behind; and no secret in any line of log."""
    monkeypatch.setattr(usage_report, "POLL_SECONDS", 0.01)
    caplog.set_level(logging.INFO)
    usage_report.reset()
    yield
    usage_report.stop()
    run = usage_report._run
    if run is not None and run.thread is not None:
        run.thread.join(30)
    usage_report.reset()
    for secret in (API_KEY, SECRET):
        assert secret not in caplog.text


@pytest.fixture
def billing(monkeypatch, tmp_path):
    """The client's seven variables, the outbox in an empty folder of its own; the hub that answers it."""
    folder = tmp_path / "billing"
    folder.mkdir()
    outbox = folder / "outbox.sqlite3"
    base = {
        "BASE_URL": "http://billing-hub.test:8000",
        "API_KEY": API_KEY,
        "API_SECRET": SECRET,
        "OUTBOX_PATH": str(outbox),
    }
    for version, tenant_id, project_id in _ID_SHAPES:
        for name, value in {**base, "KEY_VERSION": version, "TENANT_ID": tenant_id, "PROJECT_ID": project_id}.items():
            monkeypatch.setenv(f"ACUVEN_BILLING_{name}", value)
        try:
            BillingClientConfig.from_env()
        except ValueError:
            continue
        hub = FakeHub(_typed(tenant_id), _typed(project_id))
        return type("Billing", (), {"folder": folder, "outbox": outbox, "hub": hub})
    pytest.fail("the billing client takes none of _ID_SHAPES")


@pytest.fixture
def clock(monkeypatch):
    fake = FakeClock()
    monkeypatch.setattr(usage_report, "_now", fake)
    return fake


@pytest.fixture
def built(monkeypatch, billing, clock):
    """The real client, on the fake hub and the fake clock, each one kept."""
    made = Built()

    def factory(config):
        made.threads.append(threading.current_thread())
        client = BillingClient(config, transport=billing.hub, clock=clock)
        made.clients.append(client)
        return client

    monkeypatch.setattr(usage_report, "_client_factory", factory)
    return made


@pytest.fixture
def on(monkeypatch, built):
    monkeypatch.setattr(settings, "billing_report_enabled", "true")
    monkeypatch.setattr(settings, "billing_tenant_slug", "")
    return built


@pytest.fixture
def production(monkeypatch, on):
    monkeypatch.setattr(settings, "chatbot_env", "production")
    monkeypatch.setattr(settings, "billing_tenant_slug", "acuven")
    return on


@pytest.fixture
def checks(monkeypatch):
    """How many health checks the writer has finished, its log lines included."""
    done = []
    original = usage_report._Health.check

    def counted(self, client):
        original(self, client)
        done.append(self.level)

    monkeypatch.setattr(usage_report._Health, "check", counted)
    return done


def started(built) -> None:
    usage_report.start()
    wait_for(lambda: built.clients)


# -- the two settings ------------------------------------------------------------


def test_both_settings_are_text_and_empty_by_default(monkeypatch):
    monkeypatch.delenv("BILLING_REPORT_ENABLED", raising=False)
    monkeypatch.delenv("BILLING_TENANT_SLUG", raising=False)
    built = Settings(_env_file=None)

    assert built.billing_report_enabled == ""
    assert built.billing_tenant_slug == ""


@pytest.mark.parametrize("written", ["ture", "TRUE", "1", "yes"])
def test_a_mistyped_switch_still_builds_the_settings(monkeypatch, written):
    monkeypatch.setenv("BILLING_REPORT_ENABLED", written)

    assert Settings(_env_file=None).billing_report_enabled == written


def test_the_bounds_are_the_designs():
    assert (usage_report.QUEUE_SIZE, usage_report.STOP_SECONDS, usage_report.CLOSE_SECONDS) == (1000, 8.0, 3.0)
    assert (usage_report.HEALTH_EVERY_SECONDS, usage_report.ALERT_EVERY_SECONDS) == (60.0, 600.0)


# -- switched off, or set wrongly ------------------------------------------------


@pytest.mark.parametrize("switch", ["", "false", "  false ", " "])
def test_switched_off_starts_no_thread_makes_no_file_and_records_nothing(monkeypatch, built, billing, caplog, switch):
    monkeypatch.setattr(settings, "billing_report_enabled", switch)
    before = set(threading.enumerate())

    usage_report.start()
    record("msg_off")
    usage_report.stop()

    assert set(threading.enumerate()) <= before
    assert list(billing.folder.iterdir()) == []
    assert built.clients == [] and usage_report._run is None
    assert "usage report off" in caplog.text
    usage_report.check_configuration("demo")


@pytest.mark.parametrize("switch", ["ture", "TRUE", "True", "1", "on"])
def test_a_mistyped_switch_is_off_logged_and_refused_by_the_check(monkeypatch, built, billing, caplog, switch):
    monkeypatch.setattr(settings, "billing_report_enabled", switch)
    before = set(threading.enumerate())

    usage_report.start()
    record("msg_mistyped")

    assert set(threading.enumerate()) <= before
    assert list(billing.folder.iterdir()) == []
    assert built.clients == []
    assert errors(caplog, "BILLING_REPORT_ENABLED")
    with pytest.raises(InstanceError, match="BILLING_REPORT_ENABLED"):
        usage_report.check_configuration("demo")


def _unset_secret(monkeypatch, billing):
    monkeypatch.delenv("ACUVEN_BILLING_API_SECRET")


def _mistyped_url(monkeypatch, billing):
    monkeypatch.setenv("ACUVEN_BILLING_BASE_URL", "not a url")


def _no_folder(monkeypatch, billing):
    monkeypatch.setenv("ACUVEN_BILLING_OUTBOX_PATH", str(billing.folder / "missing" / "outbox.sqlite3"))


def _no_slug_on_production(monkeypatch, billing):
    monkeypatch.setattr(settings, "chatbot_env", "production")
    monkeypatch.setattr(settings, "billing_tenant_slug", "  ")


# What each wrong configuration is called in the line of log and the refusal.
WRONG = [
    (_unset_secret, "API_SECRET"),
    (_mistyped_url, "BASE_URL"),
    (_no_folder, "ACUVEN_BILLING_OUTBOX_PATH"),
    (_no_slug_on_production, "BILLING_TENANT_SLUG"),
]


@pytest.mark.parametrize("wrong, named", WRONG)
def test_switched_on_but_configured_wrongly_starts_nothing_and_says_which(monkeypatch, on, billing, caplog, wrong, named):
    wrong(monkeypatch, billing)
    before = set(threading.enumerate())

    usage_report.start()
    record("msg_wrong")
    usage_report.stop()

    assert set(threading.enumerate()) <= before
    assert on.clients == []
    assert list(billing.folder.iterdir()) == []
    assert errors(caplog, named)


# -- the AI hub switched on (CHAT-TASK-175) -----------------------------------------


@pytest.mark.parametrize("hub", ["true", "  true ", "ture", "TRUE", "1"])
def test_the_ai_hub_not_off_starts_nothing_and_says_why(monkeypatch, on, billing, caplog, hub):
    monkeypatch.setattr(settings, "ai_hub_enabled", hub)
    before = set(threading.enumerate())

    usage_report.start()
    record("msg_hub")
    usage_report.stop()

    assert set(threading.enumerate()) <= before
    assert on.clients == [] and usage_report._run is None
    assert list(billing.folder.iterdir()) == []
    assert len(errors(caplog, "AI_HUB_ENABLED is not off")) == 1


@pytest.mark.parametrize("hub", ["", "false", "  false "])
def test_the_ai_hub_off_leaves_the_report_to_start(monkeypatch, on, billing, hub):
    monkeypatch.setattr(settings, "ai_hub_enabled", hub)

    started(on)
    record("msg_direct")
    usage_report.stop()

    assert [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)] == ["msg_direct"]


# -- switched on -----------------------------------------------------------------


def test_three_hundred_calls_are_three_hundred_rows_as_the_design_lists_them(monkeypatch, on, billing, clock, checks):
    seen = []
    for name in ("start", "record_llm_usage", "health", "close"):
        original = getattr(BillingClient, name)

        def spy(self, *args, _name=name, _original=original, **kwargs):
            seen.append((_name, threading.current_thread()))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(BillingClient, name, spy)
    before = set(threading.enumerate())
    audit.begin(conversation_id=CONVERSATION, key_id=CUSTOMER, channel=audit.WHATSAPP, bot_id=BOT)

    started(on)
    first = datetime.now(timezone.utc)
    for number in range(300):
        record(f"msg_{number:03d}", kind="reply" if number % 2 else "classify")
    last = datetime.now(timezone.utc)
    clock.advance(60)
    wait_for(lambda: checks)
    usage_report.stop()
    audit.close()

    found = rows(billing.outbox)
    assert len(found) == 300
    assert len({row["event_id"] for row in found}) == 300
    for number, row in enumerate(found):
        payload = flat(json.loads(row["raw"]))
        assert payload["provider"] == "anthropic"
        assert payload["usage_type"] == "LLM_TOKEN"
        assert payload["model"] == MODEL
        assert payload["input_tokens"] == 120
        assert payload["output_tokens"] == 45
        assert payload["cache_creation_input_tokens"] == 300
        assert payload["cache_read_input_tokens"] == 2000
        assert payload["request_id"] == f"msg_{number:03d}"
        assert payload["conversation_id"] == CONVERSATION
        assert payload["feature"] == ("industry_demo.reply" if number % 2 else "industry_demo.classify")
        assert payload["event_id"] == row["event_id"]
        occurred = moment(payload["occurred_at"])
        assert occurred.tzinfo is not None
        assert first - timedelta(seconds=1) <= occurred <= last + timedelta(seconds=1)
        for never in (CUSTOMER.encode(), BOT.encode(), b"industry-demo"):
            assert never not in row["raw"]

    writer = on.threads[0]
    assert writer is not threading.main_thread()
    assert {name for name, _ in seen} == {"start", "record_llm_usage", "health", "close"}
    assert {thread for _, thread in seen} == {writer}
    wait_for(lambda: set(threading.enumerate()) <= before, seconds=5)


def test_a_start_while_running_does_nothing_and_a_stopped_run_starts_again(on, billing):
    started(on)
    usage_report.start()
    record("msg_first")
    usage_report.stop()

    usage_report.start()
    wait_for(lambda: len(on.clients) == 2)
    record("msg_second")
    usage_report.stop()

    assert len(on.clients) == 2
    assert [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)] == ["msg_first", "msg_second"]


def test_a_call_outside_any_turn_has_no_conversation(on, billing):
    started(on)
    record("msg_lonely")
    usage_report.stop()

    (row,) = rows(billing.outbox)
    assert flat(json.loads(row["raw"])).get("conversation_id") is None


def test_a_call_of_no_known_kind_is_dropped_and_logged(on, billing, caplog):
    started(on)
    record("msg_odd", kind="transcribe")
    record("msg_fine")
    usage_report.stop()

    assert [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)] == ["msg_fine"]
    assert errors(caplog, "no known kind")


# -- a disk that hangs, a full queue, a stop that runs out of time -------------------


def test_a_stuck_disk_keeps_no_caller_waiting_and_never_makes_a_second_client(monkeypatch, on, billing, caplog):
    entered, release = threading.Event(), threading.Event()
    original = BillingClient.record_llm_usage

    def stuck(self, **call):
        entered.set()
        release.wait(60)
        return original(self, **call)

    monkeypatch.setattr(BillingClient, "record_llm_usage", stuck)
    monkeypatch.setattr(usage_report, "STOP_SECONDS", 0.5)
    started(on)
    old = usage_report._run.thread
    try:
        record("msg_0000")
        assert entered.wait(10)
        slowest = 0.0
        for number in range(1, 1001):
            began = time.perf_counter()
            record(f"msg_{number:04d}")
            slowest = max(slowest, time.perf_counter() - began)
        assert slowest < 0.5
        assert not errors(caplog, "waiting to be written")

        record("msg_dropped")
        assert errors(caplog, "1000 calls are waiting to be written already")

        began = time.perf_counter()
        usage_report.stop()
        assert time.perf_counter() - began < 3
        assert errors(caplog, "did not finish")

        usage_report.start()
        record("msg_after")
        assert len(on.clients) == 1
        assert errors(caplog, "has not finished stopping")
    finally:
        release.set()
        old.join(60)

    assert not old.is_alive()
    written = [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)]
    assert written == [f"msg_{number:04d}" for number in range(1001)]


# -- the hub unreachable, the secret wrong, the outbox unopenable ---------------------


def test_calls_the_hub_never_got_are_sent_by_the_next_start_with_their_event_ids(on, billing, clock):
    billing.hub.mode = "down"
    started(on)
    for number in range(3):
        record(f"msg_{number}")
    usage_report.stop()
    kept = rows(billing.outbox)
    assert len(kept) == 3
    assert all(row["status"] != "DELIVERED" for row in kept)

    billing.hub.mode = "ok"
    # Past the longest backoff an unreachable hub earns.
    clock.advance(7200)
    usage_report.start()
    wait_for(lambda: len(on.clients) == 2)
    ids = {row["event_id"] for row in kept}
    wait_for(lambda: ids <= set(billing.hub.accepted), seconds=20)
    usage_report.stop()

    assert {row["event_id"] for row in rows(billing.outbox)} == ids


def test_a_wrong_secret_keeps_the_calls_and_turns_the_health_bad(on, billing, clock, checks, caplog):
    billing.hub.mode = "auth"
    started(on)
    record("msg_refused")
    clock.advance(60)
    wait_for(lambda: checks)
    usage_report.stop()

    assert checks[0] != "OK"
    assert errors(caplog, "health is P")
    (row,) = rows(billing.outbox)
    assert row["status"] != "DELIVERED"


def test_an_outbox_that_cannot_be_opened_raises_nothing(monkeypatch, on, billing):
    taken = billing.folder / "a-folder-not-a-file"
    taken.mkdir()
    monkeypatch.setenv("ACUVEN_BILLING_OUTBOX_PATH", str(taken))
    before = set(threading.enumerate())

    usage_report.start()
    record("msg_nowhere")
    usage_report.stop()

    wait_for(lambda: set(threading.enumerate()) <= before, seconds=5)


# -- nothing raises ----------------------------------------------------------------


def test_a_client_that_cannot_be_built_raises_nothing_and_takes_no_more_calls(monkeypatch, on, caplog):
    def refuse(config):
        raise RuntimeError("cannot build")

    monkeypatch.setattr(usage_report, "_client_factory", refuse)

    usage_report.start()
    wait_for(lambda: not usage_report._run.accepting)
    record("msg_unbuilt")
    usage_report.stop()

    assert errors(caplog, "could not be started (RuntimeError)")
    assert usage_report._run.queue.qsize() == 0


def test_a_call_the_client_refuses_is_logged_and_the_next_is_written(on, billing, caplog):
    started(on)
    record("msg_negative", tokens={**TOKENS, "input": -1})
    record("msg_after")
    usage_report.stop()

    assert [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)] == ["msg_after"]
    assert errors(caplog, "refused a industry_demo.reply call")


def test_a_close_that_fails_raises_nothing_and_the_next_run_writes(monkeypatch, on, billing, caplog):
    original = BillingClient.close

    def failing(self, *args, **kwargs):
        original(self, *args, **kwargs)
        raise RuntimeError("cannot close")

    monkeypatch.setattr(BillingClient, "close", failing)
    started(on)
    record("msg_first")
    usage_report.stop()
    assert errors(caplog, "did not close cleanly (RuntimeError)")

    usage_report.start()
    wait_for(lambda: len(on.clients) == 2)
    record("msg_second")
    usage_report.stop()

    assert [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)] == ["msg_first", "msg_second"]


def test_stop_without_start_does_nothing():
    usage_report.stop()

    assert usage_report._run is None


# -- production: only the one tenant -------------------------------------------------


def test_production_reports_only_its_tenants_channel(production, billing, caplog):
    started(production)
    with resolve.serving(a_channel("acuven")):
        audit.begin(conversation_id=CONVERSATION, key_id=CUSTOMER, channel=audit.WHATSAPP, bot_id=BOT)
        record("msg_in_a_turn")
        audit.close()
        record("msg_no_turn", kind="classify")
    with resolve.serving(a_channel("someone-else")):
        record("msg_other_tenant")
    with resolve.serving(a_channel("Acuven")):
        record("msg_other_case")
    with resolve.serving(None):
        record("msg_no_channel")
    usage_report.stop()

    found = [flat(json.loads(row["raw"])) for row in rows(billing.outbox)]
    assert [payload["request_id"] for payload in found] == ["msg_in_a_turn", "msg_no_turn"]
    assert found[0]["conversation_id"] == CONVERSATION
    assert found[0]["feature"] == "customer_service.reply"
    assert found[1].get("conversation_id") is None
    assert found[1]["feature"] == "customer_service.classify"
    assert len(errors(caplog, "not on a channel of the BILLING_TENANT_SLUG tenant")) == 3


def test_the_demo_reports_every_channel_whatever_the_slug_says(monkeypatch, on, billing):
    monkeypatch.setattr(settings, "billing_tenant_slug", "acuven")
    started(on)
    with resolve.serving(a_channel("someone-else")):
        record("msg_any")
    with resolve.serving(None):
        record("msg_none")
    usage_report.stop()

    assert [flat(json.loads(row["raw"]))["request_id"] for row in rows(billing.outbox)] == ["msg_any", "msg_none"]
    usage_report.check_configuration("demo")


# -- health ------------------------------------------------------------------------


@pytest.fixture
def levels(monkeypatch):
    """The client's health as a test says it, and the queue's length at each reading."""
    script = type("Script", (), {"level": "OK", "queued": []})

    def health(self):
        script.queued.append(usage_report._run.queue.qsize())
        return {"level": script.level, "outbox_pending": 0}

    monkeypatch.setattr(BillingClient, "health", health)
    return script


def _checked(clock, checks, seconds):
    done = len(checks)
    clock.advance(seconds)
    wait_for(lambda: len(checks) > done)


def test_the_health_alarm_fires_at_once_reminds_every_ten_minutes_and_clears(on, clock, checks, levels, caplog):
    started(on)
    clock.advance(59)
    time.sleep(0.1)
    assert checks == []

    _checked(clock, checks, 1)
    assert errors(caplog, "health is") == []

    levels.level = "P2"
    _checked(clock, checks, 60)
    assert len(errors(caplog, "health is P2")) == 1
    _checked(clock, checks, 60)
    _checked(clock, checks, 480)
    assert len(errors(caplog, "health is P2")) == 1
    _checked(clock, checks, 60)
    assert len(errors(caplog, "health is P2")) == 2

    levels.level = "P1"
    _checked(clock, checks, 60)
    assert len(errors(caplog, "health is P1")) == 1
    levels.level = "P2"
    _checked(clock, checks, 60)
    assert len(errors(caplog, "health is")) == 3

    levels.level = "OK"
    _checked(clock, checks, 60)
    assert len(errors(caplog, "health is")) == 3
    assert "the billing client is healthy again" in caplog.text


def test_a_p2_at_the_first_check_is_alarmed_too(on, clock, checks, levels, caplog):
    levels.level = "P2"
    started(on)

    _checked(clock, checks, 60)

    assert len(errors(caplog, "health is P2")) == 1


def test_the_health_is_read_on_time_while_the_queue_is_never_empty(monkeypatch, on, clock, checks, levels):
    original = BillingClient.record_llm_usage

    def slow(self, **call):
        time.sleep(0.01)
        return original(self, **call)

    monkeypatch.setattr(BillingClient, "record_llm_usage", slow)
    started(on)
    for number in range(200):
        record(f"msg_{number}")

    _checked(clock, checks, 60)

    assert levels.queued[0] > 0


# -- the switch check --------------------------------------------------------------


def test_the_check_passes_switched_on_and_makes_no_file(on, billing):
    assert usage_report.check_configuration("demo") is None

    assert list(billing.folder.iterdir()) == []
    assert on.clients == []


@pytest.mark.parametrize("wrong, named", WRONG)
def test_the_check_refuses_each_wrong_configuration_by_name(monkeypatch, on, billing, wrong, named):
    wrong(monkeypatch, billing)

    with pytest.raises(InstanceError, match=named) as refused:
        usage_report.check_configuration("production" if wrong is _no_slug_on_production else "demo")

    for secret in (API_KEY, SECRET):
        assert secret not in str(refused.value)
    assert list(billing.folder.iterdir()) == []


def test_the_check_refuses_a_database_it_cannot_read_without_its_password(monkeypatch, production, billing):
    monkeypatch.setattr(settings, "mysql_url", "mysql://app:s3cret%21@127.0.0.1:1/chatbot")

    with pytest.raises(InstanceError, match="MYSQL_URL") as refused:
        usage_report.check_configuration("production")

    assert "s3cret" not in str(refused.value)
    assert list(billing.folder.iterdir()) == []


@pytest.fixture
def tenants(mysql_url, monkeypatch):
    """A production database at head with an active tenant and a closed one."""
    at_head(monkeypatch, mysql_url, "production")
    conn = raw(mysql_url)
    try:
        insert(conn, "tenant", tenant_row("billing-tenant", kind="internal"))
        insert(conn, "tenant", tenant_row("billing-closed", status="closed"))
    finally:
        conn.close()
    monkeypatch.setattr(settings, "mysql_url", mysql_url)
    return mysql_url


@pytest.mark.integration
@pytest.mark.parametrize("slug", ["billing-tenant", "billing-closed"])
def test_the_check_passes_a_tenant_in_the_database_closed_or_not(monkeypatch, tenants, on, billing, slug):
    monkeypatch.setattr(settings, "billing_tenant_slug", slug)

    assert usage_report.check_configuration("production") is None
    assert list(billing.folder.iterdir()) == []


@pytest.mark.integration
@pytest.mark.parametrize("slug", ["Billing-Tenant", "billing-tenant ", "billing-nobody"])
def test_the_check_refuses_a_slug_only_sql_would_match(monkeypatch, tenants, on, billing, slug):
    monkeypatch.setattr(settings, "billing_tenant_slug", slug)

    with pytest.raises(InstanceError, match="BILLING_TENANT_SLUG"):
        usage_report.check_configuration("production")
