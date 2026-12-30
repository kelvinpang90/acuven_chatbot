"""Fixtures shared by the back-office test modules.

The one thing that had to be shared: nothing under `backend/` sets ERP_EMAIL or
CRM_EMAIL, so `settings.*_email` is "" and both clients refuse at `_login`
before a byte reaches httpx. A test that patches httpx without one of these
fixtures is asserting against the missing-credentials path instead -- which is
how three ERP and three CRM transport cases sat green while covering nothing,
including the one standing guard over task 8's P1. Reviewed rounds 1 and 2 of
task 9.1.

Opt-in rather than autouse on purpose: a fixture that quietly handed every test
a logged-in client would only move the problem, and a test that wants the
no-credentials path (there is one) has to be able to ask for it.
"""
import functools
import json
import os
from unittest.mock import patch
from urllib.parse import urlparse

import pytest

# The suite runs as the demo instance (CHAT-TASK-005), and this is the only place
# that says so. Set before `app.config` is first imported, because `settings` is
# read once at import and `app.main` decides its routes from it.
os.environ["CHATBOT_ENV"] = "demo"

from app.bots import registry as bots_registry  # noqa: E402
from app.config import settings  # noqa: E402
from app.console import events  # noqa: E402
from app.conversations import rules as conversation_rules  # noqa: E402
from app.conversations import store as conversation_store  # noqa: E402
from app.services import audit, crm_client, doc_store, erp_client, handover, notify, outbox  # noqa: E402
from app.services import mysql_url as mysql_url_parser  # noqa: E402
from app.services.user_store import user_store  # noqa: E402
from app.session_store import session_store  # noqa: E402
from app.tenancy import db as tenancy_db  # noqa: E402
from app.tenancy import resolve as tenancy_resolve  # noqa: E402
from app.verticals import db as verticals_db  # noqa: E402
from app.verticals.hotel import models as hotel_models  # noqa: E402
from app.verticals.saas import models as saas_models  # noqa: E402

# The bots registry reads the database (CHAT-TASK-028), and a unit test has none.
# Swapped here, at import, rather than in a fixture: several test modules call
# `get_bot` at their top level, which runs while the files are being collected,
# before any fixture. The tests that have a database put the real one back
# (`_bots_from_the_database`).
_READ_BOTS_FROM_THE_DATABASE = bots_registry.read_bots


def _read_bots_from_the_files(slug=None, *, env=None):
    """`read_bots` as if the demo seed had imported `bots/data/*.json` and nothing else.

    The industry demo tenant has those bots, and no other tenant has any; read
    for every tenant, only the demo instance has it, so production starts with
    no bots at all.
    """
    if (slug is None) == (env is None):
        raise TypeError("read_bots takes a tenant's slug or an instance, not both or neither")
    bots = sorted(
        (
            bots_registry.BotConfig(**json.loads(path.read_text(encoding="utf-8")))
            for path in bots_registry.DATA_DIR.glob("*.json")
        ),
        key=lambda bot: bot.id,
    )
    demo = bots_registry.demo_tenant()
    if slug is not None:
        return bots if slug == demo else []
    return {demo: bots} if env == "demo" else {}


bots_registry.read_bots = _read_bots_from_the_files


def _forget_bots():
    bots_registry.clear_cache()
    tenancy_db.drop_runtime_engine()


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "integration: needs a real MySQL; runs in CI's integration job, not in unit",
    )
    config.addinivalue_line(
        "markers",
        "database_check: runs the app's real instance-record check (see _no_instance_database)",
    )


@pytest.fixture(autouse=True)
def _no_instance_database(request):
    """The app starts without a database, except in the tests that are about that check.

    Since CHAT-007 the lifespan refuses to start unless MYSQL_URL's database
    carries this instance's record, and MYSQL_URL is unset under pytest: every
    test that starts the app would be asserting against that refusal instead of
    what it is about. Autouse, unlike the credentials fixtures above, because
    here the default is the one thing a unit test cannot have; the tests of the
    check ask for the real one with `database_check`, and the integration tests
    get it because they have a database to check.
    """
    if request.node.get_closest_marker("database_check") or request.node.get_closest_marker("integration"):
        yield
        return
    with patch.object(tenancy_db, "check_database"):
        yield


@pytest.fixture(autouse=True)
def _bots_from_the_database(request):
    """The real `read_bots` in the tests that have a database, the files' everywhere else.

    The same markers as `_no_instance_database`. On the way in and out the
    registry's cache is emptied, since collection filled it from the files, and
    the runtime engine is dropped, since it was built for whichever MYSQL_URL
    the test before had.
    """
    if not (request.node.get_closest_marker("database_check") or request.node.get_closest_marker("integration")):
        yield
        return
    _forget_bots()
    try:
        with patch.object(bots_registry, "read_bots", _READ_BOTS_FROM_THE_DATABASE):
            yield
    finally:
        _forget_bots()


# The demo number's phone_number_id when the settings have none, as under CI:
# short, and plainly an example.
EXAMPLE_PHONE_NUMBER_ID = "3000000001"


def _demo_channel_from_the_settings(phone_number_id):
    """`resolve.read_channel` as if the demo seed had run with the settings as they are now.

    The one channel is the demo number's, its token WHATSAPP_ACCESS_TOKEN: what
    the senders used before CHAT-TASK-012, so a test that patches either setting
    still sees its value go out. It hands over to the workbench and is linked
    to the CRM, as the demo number online is (CHAT-TASK-158), so its
    conversations are pushed to the CRM. It does not assign. It has no daily
    limit of its own, so
    `session_store` counts against its constructor's (CHAT-TASK-014). It
    answers everyone, as the demo seed's does (CHAT-TASK-018).
    """
    if phone_number_id != settings.whatsapp_phone_number_id:
        return None
    return tenancy_resolve.ResolvedChannel(
        id=1,
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=1,
        tenant_slug=bots_registry.demo_tenant(),
        tenant_status="active",
        app_id="1000000001",
        business_token=settings.whatsapp_access_token,
        app_secret=settings.whatsapp_app_secret,
        handover="workbench",
        daily_limit=None,
        reply_scope="everyone",
        crm_linked=True,
    )


def _demo_channel_of_the_industry_demo():
    """`resolve.read_demo_channel` as if the demo seed's channel were the industry demo tenant's one: the demo number's."""
    channel = _demo_channel_from_the_settings(settings.whatsapp_phone_number_id)
    if channel is None:
        raise tenancy_resolve.ChannelUnavailable("the industry demo tenant has no active WhatsApp channel")
    return channel


def _verify_token_from_the_settings():
    """`resolve.read_verify_tokens` as if the demo seed's one Meta App were all there is.

    Its verify token is WHATSAPP_VERIFY_TOKEN as the settings have it now.
    """
    return (settings.whatsapp_verify_token,)


@pytest.fixture(autouse=True)
def _channels_from_the_settings(request):
    """The demo number's channel from the settings in a unit test; the database's elsewhere.

    The senders and the webhook resolve their channel, and the webhook its
    verify tokens, through `app.tenancy.resolve`, which reads the database
    (CHAT-TASK-012, CHAT-TASK-013), and a unit test has none; so does the
    industry demo channel the web chat, the console, the automatic demo and the
    demo data run in (CHAT-TASK-014, CHAT-TASK-015). The same markers as `_no_instance_database`
    keep the real reads. The caches -- the industry demo channel's included --
    are emptied on the way in and out for every test, or a channel read under
    one test's settings would be answered to the next for up to five seconds.
    """
    tenancy_resolve.clear_cache()
    try:
        if request.node.get_closest_marker("database_check") or request.node.get_closest_marker("integration"):
            yield
            return
        number = settings.whatsapp_phone_number_id or EXAMPLE_PHONE_NUMBER_ID
        with patch.object(settings, "whatsapp_phone_number_id", number), \
                patch.object(tenancy_resolve, "read_channel", _demo_channel_from_the_settings), \
                patch.object(tenancy_resolve, "read_demo_channel", _demo_channel_of_the_industry_demo), \
                patch.object(tenancy_resolve, "read_verify_tokens", _verify_token_from_the_settings):
            yield
    finally:
        tenancy_resolve.clear_cache()


# The turn channel of a unit test that has entered no `resolve.serving(...)`:
# the demo number's, built from the settings when it is asked for.
_DEMO_TURN = object()


def _turn_channel_or_the_demo_one():
    """`resolve.turn_channel`, with the demo number's channel where no turn has been served.

    The demo channel is built from the settings as they are at the call, so a
    test that patches WHATSAPP_PHONE_NUMBER_ID or WHATSAPP_ACCESS_TOKEN -- in
    its body, by a decorator or by a fixture -- still sees its value go out.
    An empty number is no channel, as it was for the fallback this replaces.
    Whatever a `resolve.serving(...)` in the test set, None included, is
    answered as it is.
    """
    channel = tenancy_resolve._turn_channel.get()
    if channel is not _DEMO_TURN:
        return channel
    number = settings.whatsapp_phone_number_id
    return _demo_channel_from_the_settings(number) if number else None


@pytest.fixture(autouse=True)
def _served_on_the_demo_channel(request, _channels_from_the_settings):
    """Every unit test runs as a turn on the demo number's channel, as the sends before CHAT-TASK-029 assumed.

    Since then a send given no channel, outside a turn on one, is
    ChannelUnavailable; before, it fell back to the demo number. The channel
    follows the settings at each send (`_turn_channel_or_the_demo_one`). A test
    about having no turn channel takes it away with `resolve.serving(None)` --
    as the tests of the entries that enter one themselves must, or this one
    would hide an entry that does not (CHAT-TASK-015).
    Not in the tests with a database, which read their channels for real.
    """
    if request.node.get_closest_marker("database_check") or request.node.get_closest_marker("integration"):
        yield
        return
    token = tenancy_resolve._turn_channel.set(_DEMO_TURN)
    try:
        with patch.object(tenancy_resolve, "turn_channel", _turn_channel_or_the_demo_one):
            yield
    finally:
        tenancy_resolve._turn_channel.reset(token)


class FakeConversationStore:
    """`app.conversations.store` in this process's memory (CHAT-TASK-032).

    The handover state is a database row since CHAT-TASK-032, and a unit test
    has no database. The same rules are applied the same way: `change` hands
    the rule the row as it is -- one with the AI where there is none yet -- and
    the caller's moment, both cut to the millisecond as DATETIME(3) keeps them,
    and keeps what the rule returns cut the same way. So a test reads back what
    the database would have kept. Rows are keyed by channel id and customer, and
    the order they were first written in stands in for their ids.

    `fail_reads` makes `get` and `in_progress` raise ConversationUnavailable,
    as the real ones do when the database cannot be reached; `fail_writes` does
    the same for `change`, `end_expired`, `insert_if_absent` and `mark_pushed`.

    `mark_pushed` (CHAT-TASK-098) answers `pushed_id`, None -- no conversation
    -- unless a test sets one, and keeps each call in `pushed` as (channel id,
    customer refs, what `new_ref` gave or None), `new_ref` asked only when
    `pushed_id` is set.

    `set_crm_owner` (CHAT-TASK-100) answers `owner_written`, False unless a
    test sets it, and keeps each call in `owners` as (identifiers, owner_ref,
    set_at); `fail_writes` makes it raise too.
    """

    def __init__(self):
        self.rows: dict[tuple[int, str], conversation_rules.Handover] = {}
        self.fail_reads = False
        self.fail_writes = False
        self.pushed_id = None
        self.pushed: list[tuple[int, list[str], str | None]] = []
        self.owner_written = False
        self.owners: list[tuple[list, str | None, object]] = []

    def _refuse(self, failing: bool, what: str) -> None:
        if failing:
            raise conversation_store.ConversationUnavailable(f"cannot {what} (OperationalError, MySQL error 2003)")

    def row(self, channel_id: int, customer_ref: str):
        """The row as stored, whatever `fail_reads` says. For a test to look at."""
        return self.rows.get((channel_id, customer_ref))

    def get(self, channel, customer_ref):
        self._refuse(self.fail_reads, "read the conversation")
        return self.rows.get((channel.id, customer_ref))

    def change(self, channel, customer_ref, rule, now):
        self._refuse(self.fail_writes, "change the conversation")
        now = conversation_store._moment(now)
        key = (channel.id, customer_ref)
        before = self.rows.get(key, conversation_rules.NO_ROW)
        after = conversation_store._stored(rule(before, now))
        self.rows[key] = after
        return before, after

    def in_progress(self, channel, now, limit):
        self._refuse(self.fail_reads, "list the conversations in progress")
        now = conversation_store._moment(now)
        limit = conversation_store._limit(limit)
        # Latest filed first, then a stable sort on the start: latest started
        # first, and of two started together the later filed, as `id DESC` has it.
        found = [
            (customer_ref, row)
            for (channel_id, customer_ref), row in reversed(self.rows.items())
            if channel_id == channel.id and conversation_rules.in_progress(row, now)
        ]
        found.sort(key=lambda item: item[1].since, reverse=True)
        return found[:limit]

    def end_expired(self, now, limit):
        self._refuse(self.fail_writes, "end an expired conversation")
        now = conversation_store._moment(now)
        limit = conversation_store._limit(limit)
        expired = [
            key
            for key, row in sorted(self.rows.items(), key=lambda item: item[1].expires_at or now)
            if conversation_rules.held(row) and not conversation_rules.in_progress(row, now)
        ][:limit]
        for key in expired:
            self.rows[key] = conversation_rules.end(self.rows[key], now)
        return len(expired)

    def insert_if_absent(self, tenant_id, channel_id, customer_ref, row, now):
        self._refuse(self.fail_writes, "insert the conversation")
        conversation_store._moment(now)
        key = (channel_id, customer_ref)
        if key in self.rows:
            return False
        self.rows[key] = conversation_store._stored(row)
        return True

    def mark_pushed(self, channel, customer_refs, now, new_ref=None):
        self._refuse(self.fail_writes, "mark the conversation as pushed")
        conversation_store._moment(now)
        made_as = new_ref() if new_ref is not None and self.pushed_id is not None else None
        self.pushed.append((channel.id, list(customer_refs), made_as))
        return self.pushed_id

    def set_crm_owner(self, identifiers, owner_ref, set_at, now):
        self._refuse(self.fail_writes, "write the conversation's CRM owner")
        conversation_store._crm_moment(set_at)
        conversation_store._moment(now)
        self.owners.append((list(identifiers), owner_ref, set_at))
        return self.owner_written


@pytest.fixture(autouse=True)
def conversations(request):
    """The conversation store in memory in a unit test, emptied for each; the real one with `integration`.

    Autouse: every inbound message reads its conversation's row since
    CHAT-TASK-032, and a unit test has no database. Asked for by name, it is
    the stand-in itself, to look at the rows or make them fail.
    """
    if request.node.get_closest_marker("integration"):
        yield None
        return
    fake = FakeConversationStore()
    with patch.object(conversation_store, "get", fake.get), \
            patch.object(conversation_store, "change", fake.change), \
            patch.object(conversation_store, "in_progress", fake.in_progress), \
            patch.object(conversation_store, "end_expired", fake.end_expired), \
            patch.object(conversation_store, "insert_if_absent", fake.insert_if_absent), \
            patch.object(conversation_store, "mark_pushed", fake.mark_pushed), \
            patch.object(conversation_store, "set_crm_owner", fake.set_crm_owner):
        yield fake


@pytest.fixture(autouse=True)
def _no_runtime_engine_left_behind(request):
    """Every unit test starts and ends with no runtime engine built (CHAT-TASK-068).

    The webhook asks for it on a channel that assigns, before the menu's answer,
    and a unit test means "no database" by its not being there: one left
    behind by a test before, built from a URL that test patched in, would be
    used instead. Not in the tests with a database, which have their own.
    """
    if request.node.get_closest_marker("database_check") or request.node.get_closest_marker("integration"):
        yield
        return
    tenancy_db.drop_runtime_engine()
    try:
        yield
    finally:
        tenancy_db.drop_runtime_engine()


@pytest.fixture(autouse=True)
def _no_expiry_loop():
    """The app's lifespan starts no background loop ending lapsed takeovers (CHAT-TASK-034).

    It starts one whenever MYSQL_URL is set, as `test_instance.py` sets it, and
    a daemon thread outlives the test that started it: it would go on ending
    rows in every test after. Every test, the integration ones included; the
    tests of the loop call `handover.end_expired_round` themselves, and take
    the real `start_expiry_loop` before this replaces it.
    """
    with patch.object(handover, "start_expiry_loop", return_value=None):
        yield


@pytest.fixture(autouse=True)
def _no_usage_reported():
    """The usage report is off in every test, whatever the machine's .env says (CHAT-TASK-140).

    On, every app the tests start would build a billing client and an outbox
    from this machine's variables, and every model call they fake would be
    queued for ai_billing_hub. A test about it being on turns it on itself,
    after this has run.
    """
    with patch.object(settings, "billing_report_enabled", ""):
        yield


@pytest.fixture(autouse=True)
def _no_ai_hub():
    """The model is never called through ai_billing_hub's interface in any test, whatever the machine's .env says (CHAT-TASK-175).

    On, every client the tests build would point at the interface with this
    machine's key, and every app they start would run its check. A test about
    it being on turns it on itself, after this has run.
    """
    with patch.object(settings, "ai_hub_enabled", ""):
        yield


@pytest.fixture(autouse=True)
def _no_originals_kept():
    """The originals are neither registered nor fetched in any test, whatever the machine's .env says (CHAT-TASK-147).

    On, every photo a test sends would be registered, and every app a test
    starts would run a thread fetching from Meta. A test about it being on
    turns it on itself, after this has run.
    """
    with patch.object(settings, "media_store_enabled", False):
        yield


@pytest.fixture(autouse=True)
def _no_business_systems():
    """The business systems are off in every test, whatever the machine's .env says (CHAT-TASK-191).

    On, every app a test starts would check three more settings and run a
    thread fetching manifests. A test about it being on turns it on itself,
    after this has run.
    """
    with patch.object(settings, "business_systems_enabled", False):
        yield


@functools.cache
def _database_of(url, worker):
    """The URL of this process's own database, created the first time."""
    kwargs = mysql_url_parser.dsn(url, feature="the integration tests")
    name = f"{kwargs['database']}_{worker}"
    conn = mysql_url_parser.connect(kwargs)
    try:
        with conn.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE IF NOT EXISTS `{name}`")
    finally:
        conn.close()
    return urlparse(url)._replace(path=f"/{name}").geturl()


@pytest.fixture
def mysql_url(monkeypatch):
    """The throwaway MySQL the integration tests write to.

    Skipped on a laptop without one, so the full suite still runs there. Under CI
    a missing URL fails instead: the integration job exists to run these, and a
    job where every test skipped would show green having checked nothing.

    Run in parallel (pytest-xdist), each process has a database of its own, named
    after the URL's: these tests empty the one they are given.

    Without TLS: the server is on this machine, and PyMySQL otherwise reads every
    CA certificate and shakes hands at each of the suite's many thousand
    connections, which was about 10 ms each and a quarter of the job. The app's own
    way of connecting, TLS where the server has it, is held by the deploy rehearsal.
    """
    url = os.environ.get("CHATBOT_TEST_MYSQL_URL", "")
    if url:
        monkeypatch.setattr("pymysql.connections.SSL_ENABLED", False)
        worker = os.environ.get("PYTEST_XDIST_WORKER")
        return _database_of(url, worker) if worker else url
    if os.environ.get("CI"):
        pytest.fail("CHATBOT_TEST_MYSQL_URL is not set; the integration job must set it")
    pytest.skip("CHATBOT_TEST_MYSQL_URL is not set; this test needs a real MySQL")


def _with_credentials(name, module):
    module.reset()
    with patch.object(settings, f"{name}_email", f"demo@{name}.test"):
        with patch.object(settings, f"{name}_password", "not-a-real-password"):
            yield
    module.reset()


@pytest.fixture
def erp_credentials():
    """An ERP client that will actually attempt a login."""
    yield from _with_credentials("erp", erp_client)


@pytest.fixture
def crm_credentials():
    """A CRM client that will actually attempt a login."""
    yield from _with_credentials("crm", crm_client)


@pytest.fixture(autouse=True)
def _no_outbox_left_open():
    """Every test starts with no channel for files, whatever the last one did.

    The outbox is a ContextVar, and production gets its isolation from the fact
    that each inbound message is handled in its own context. A test suite runs in
    one, so without this an outbox opened by any earlier test stays open, and the
    test that checks a channel with nowhere to put a PDF passes or fails
    depending on the file it happens to run after.
    """
    outbox.close()
    yield
    outbox.close()


@pytest.fixture(autouse=True)
def _no_audit_turn_left_open():
    """Every test starts outside a turn, whatever the last one did.

    The same ContextVar hazard the outbox has, and for the same reason: in
    production each inbound message is handled in its own context, while a test
    suite runs in one. Without this, a turn opened by any earlier test stays
    open, and a test asserting that something is *not* recorded passes or fails
    depending on which file it happens to run after.
    """
    audit.close()
    audit.audit_store.reset()
    yield
    audit.close()
    audit.audit_store.reset()


@pytest.fixture(autouse=True)
def _no_verticals_connection_left_open():
    """The shared verticals store starts every test cold.

    It holds a connection and an open-or-closed circuit across calls, so a test
    that knocked it offline would otherwise decide what the next file sees --
    and that store raises, so the symptom is an unrelated test erroring rather
    than quietly reading nothing.
    """
    verticals_db.store.reset()
    yield
    verticals_db.store.reset()


@pytest.fixture(autouse=True)
def _no_customers_on_file():
    """Every test starts against a store that has never met anyone.

    REDIS_URL is unset under pytest, so the shared `user_store` keeps its
    profiles in a process-wide dictionary that would otherwise outlive the test
    that wrote them. Since task 32 that dictionary decides which demo a number
    is already in, so a stale entry is the difference between "shown the menu"
    and "answered by the retail bot" in a test that never mentioned either.
    """
    user_store.reset()
    yield
    user_store.reset()


@pytest.fixture(autouse=True)
def _no_documents_on_file():
    """Every test starts with nobody having sent a file.

    `doc_store` lives in the process rather than in Redis -- which is the whole
    point of it -- so a PDF filed by one test is still attached to that customer
    in the next one. Distinct phone numbers per test hide this until the day two
    tests share one.
    """
    doc_store.clear()
    yield
    doc_store.clear()


@pytest.fixture(autouse=True)
def _no_message_already_seen():
    """Every test starts with no WhatsApp message id handled and nothing counted.

    Found 2026-09-14 when a new test file made an old test fail only in the full
    run: both sent `wamid.60129996002.1`, the first one got there first, and the
    old test's second message was skipped as a duplicate -- so the model never saw
    the question the test was about. Any two tests reusing a message id interfered
    that way, and which one lost depended on the order the files ran in. The
    per-number daily count had the same shape, just further from the cap.
    """
    session_store.reset()
    yield
    session_store.reset()


@pytest.fixture(autouse=True)
def _no_customer_left_on_the_console():
    """Every test starts emitting console events on behalf of nobody.

    The same ContextVar hazard as the outbox: in production each inbound message
    is handled in its own context, while a test suite runs in one. Without this,
    the last WhatsApp message any earlier test dispatched would decide whose name
    goes on the events of a test that never mentioned a customer.
    """
    events.clear_customer()
    yield
    events.clear_customer()


@pytest.fixture(autouse=True)
def _no_push_queue_left_open():
    """Every test starts in a conversation that cannot be followed up.

    The same ContextVar hazard the outbox has: a queue opened by any earlier test
    stays open for the rest of the suite, and a tool that checks
    `notify.available()` to decide whether it is on WhatsApp would then believe
    it always is -- including in the web chat tests, which is exactly the case
    that check exists to catch.
    """
    notify.close()
    yield
    notify.close()


class FakeHotelStore:
    """Enough of MySQL for the statements `verticals/hotel/models.py` writes.

    Shared rather than kept in one module, unlike the food and property stand-ins,
    because two modules drive it: the tools that book (`test_local_tools.py`) and
    the back office that lists (`test_verticals_hotel.py`). Rows are held in the
    types PyMySQL hands back -- `date`, `Decimal`, `datetime` -- so the reading
    side is exercised on what it will really get.
    """

    def __init__(self, fails: bool = False):
        self.rows: list[dict] = []
        self.fails = fails

    def execute(self, sql: str, params: tuple = ()) -> int:
        if self.fails:
            raise verticals_db.StoreUnavailable("the verticals database is unreachable")
        if sql.startswith("INSERT INTO hotel_bookings"):
            row = self._typed(dict(zip(hotel_models._INSERT_COLUMNS, params)))
            row["updated_at"] = None
            row["id"] = len(self.rows) + 1
            self.rows.append(row)
            return row["id"]
        if sql.startswith("UPDATE hotel_bookings"):
            *stay, updated_at, row_id, customer_key = params
            for row in self.rows:
                if row["id"] == row_id and row["customer_key"] == customer_key:
                    row.update(self._typed(dict(zip(hotel_models._STAY_COLUMNS, stay))))
                    row["updated_at"] = _moment(updated_at)
            return 0
        raise AssertionError(f"unexpected statement: {sql}")

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        if self.fails:
            raise verticals_db.StoreUnavailable("the verticals database is unreachable")
        rows = sorted(self.rows, key=lambda row: (row["booked_at"], row["id"]), reverse=True)
        if "WHERE customer_key = %s AND id = %s" in sql:
            rows = [row for row in rows if (row["customer_key"], row["id"]) == params[:2]]
        elif "WHERE customer_key = %s" in sql:
            rows = [row for row in rows if row["customer_key"] == params[0]]
        return [dict(row) for row in rows[: params[-1]]]

    @staticmethod
    def _typed(row: dict) -> dict:
        from datetime import date
        from decimal import Decimal

        for column in ("check_in", "check_out"):
            if column in row:
                row[column] = date.fromisoformat(row[column])
        for column in ("rate_per_night_rm", "total_rm"):
            if column in row:
                row[column] = Decimal(row[column])
        if "booked_at" in row:
            row["booked_at"] = _moment(row["booked_at"])
        return row


def _moment(text: str):
    from datetime import datetime

    return datetime.strptime(text, "%Y-%m-%d %H:%M:%S.%f")


@pytest.fixture
def hotel_store():
    """The resort's bookings table, in memory."""
    store = FakeHotelStore()
    with patch.object(hotel_models, "store", store):
        yield store


class FakeSaasStore:
    """Enough of MySQL for the statements `verticals/saas/models.py` writes."""

    def __init__(self, fails: bool = False):
        self.rows: list[dict] = []
        self.fails = fails

    def execute(self, sql: str, params: tuple = ()) -> int:
        if self.fails:
            raise verticals_db.StoreUnavailable("the verticals database is unreachable")
        if not sql.startswith("INSERT INTO saas_tickets"):
            raise AssertionError(f"unexpected statement: {sql}")
        row = dict(zip(saas_models.INSERT_COLUMNS, params))
        row["opened_at"] = _moment(row["opened_at"])
        row["id"] = len(self.rows) + 1
        self.rows.append(row)
        return row["id"]

    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        if self.fails:
            raise verticals_db.StoreUnavailable("the verticals database is unreachable")
        rows = sorted(self.rows, key=lambda row: (row["opened_at"], row["id"]), reverse=True)
        if "WHERE customer_key = %s AND id = %s" in sql:
            rows = [row for row in rows if (row["customer_key"], row["id"]) == params[:2]]
        elif "WHERE customer_key = %s" in sql:
            rows = [row for row in rows if row["customer_key"] == params[0]]
        return [dict(row) for row in rows[: params[-1]]]


@pytest.fixture
def saas_store():
    """The support desk's tickets table, in memory."""
    store = FakeSaasStore()
    with patch.object(saas_models, "store", store):
        yield store
