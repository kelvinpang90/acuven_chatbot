"""Onboarding a WhatsApp number (CHAT-TASK-030, 036): the services and channel exchange, subscribe, sync and check.

What needs no database is a unit test. Everything else is marked integration
and runs against the migrated database: the services directly, and the
commands through `main` in-process with standard input replaced. Every Graph
request is a stand-in, and each stand-in -- and each line of input read --
first checks that no transaction is open, counted from SQLAlchemy's begin,
commit and rollback events. The key is made from one repeated byte and the
code, tokens and secrets are short example values.
"""
import base64
import inspect
import io
import json
import re
import sys
from unittest.mock import patch

import pymysql
import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import cli, db, service, vault, whatsapp_onboard
from app.tenancy.whatsapp_onboard import GraphFailed
from tests.test_business_systems_migration import MOMENT, integration_row
from tests.test_integrations_capabilities import ON_WHATSAPP, WHATSAPP, stored
from tests.test_migrations import _snapshot, at_head, insert, raw, template_row

KEY = base64.b64encode(bytes([5]) * 32).decode()
CODE = "demo-code"
APP_SECRET = "demo-app-secret"
VERIFY_TOKEN = "demo-verify-token"
TOKEN = "demo-business-token"
OLD_TOKEN = "demo-old-token"
CREDENTIALS = (CODE, APP_SECRET, VERIFY_TOKEN, TOKEN, OLD_TOKEN)
ACTOR = "kelvin"
OTHER_ACTOR = "wenkai"
APP_ID = "1000000001"
OTHER_APP_ID = "1000000002"
WABA = "2000000001"
OTHER_WABA = "2000000002"
PNID = "3000000001"
NUMBER = "+60 12-345 6789"
DIGITS = "60123456789"
LINES = f"{CODE}\n{WABA}\n{PNID}\n"
REQUEST_ID = "demo-request-1"

# Taken before any test wraps it.
ENGINE_FROM_URL = db.engine_from_url


def _config(bot_key="retail") -> dict:
    text = {"zh": "零售助手", "en": "Retail assistant", "ms": "Pembantu runcit"}
    return {
        "id": bot_key,
        "name": text,
        "menu_title": "Retail 零售",
        "description": text,
        "icon": "shop",
        "disclaimer": text,
        "persona_prompt": "You help shoppers.",
    }


# --- without a database


def test_the_reads_take_no_actor_and_the_writes_do():
    for read in (service.check_onboarding, service.channel_access):
        assert "actor" not in inspect.signature(read).parameters
    for write in (service.connect_channel, service.request_channel_subscription, service.request_channel_sync):
        assert {"connection", "actor"} <= set(inspect.signature(write).parameters)


def test_what_the_reads_return_does_not_show_its_credential():
    assert APP_SECRET not in repr(service.Onboarding(APP_SECRET))
    shown = repr(service.ChannelAccess(TOKEN, WABA))
    assert TOKEN not in shown and WABA in shown


@pytest.mark.parametrize("actor", ["", "  ", None])
def test_the_onboarding_writes_need_an_actor(actor):
    with pytest.raises(service.Refused, match="actor"):
        service.request_channel_subscription(None, actor=actor, phone_number_id=PNID)
    with pytest.raises(service.Refused, match="actor"):
        service.request_channel_sync(None, actor=actor, phone_number_id=PNID, sync_type="history")
    with pytest.raises(service.Refused, match="actor"):
        service.connect_channel(
            None, actor=actor, slug="acuven", app_id=APP_ID, phone_number_id=PNID, waba_id=WABA,
            display_number=NUMBER, business_token=TOKEN, bot_selection="single", bot_key="retail",
        )


def test_channel_check_takes_no_actor(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    with patch.object(db, "engine_from_url") as engine:
        code = cli.main(["channel", "check", "--actor", ACTOR, "--phone-number-id", PNID])

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()


def test_channel_sync_takes_one_sync_type_of_meta_s(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    sync = ["channel", "sync", "--actor", ACTOR, "--phone-number-id", PNID, "--sync-type"]
    with patch.object(db, "engine_from_url") as engine:
        for sync_type in (["contacts"], ["history", "smb_app_state_sync"], []):
            assert cli.main(sync + sync_type) == cli.USAGE_ERROR

    assert "invalid choice" in capsys.readouterr().err
    engine.assert_not_called()


# --- the database, the transactions and Graph


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated; MYSQL_URL and CHATBOT_ENV point at it."""
    at_head(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    with patch.multiple(settings, chatbot_secrets_key=KEY, chatbot_secrets_key_previous=""):
        yield mysql_url


@pytest.fixture
def engine(migrated):
    engine = ENGINE_FROM_URL(migrated, feature="the onboarding tests")
    yield engine
    engine.dispose()


class Transactions:
    """Which of an engine's connections have a transaction open, from its begin, commit and rollback events."""

    def __init__(self):
        self.open: set[int] = set()
        self.begun = 0
        self.violations: list[str] = []

    def watch(self, engine):
        def begin(connection):
            self.begun += 1
            self.open.add(id(connection))

        def end(connection):
            self.open.discard(id(connection))

        sa.event.listen(engine, "begin", begin)
        sa.event.listen(engine, "commit", end)
        sa.event.listen(engine, "rollback", end)
        return engine

    def assert_none_open(self, where):
        if self.open:
            self.violations.append(where)
        assert not self.open, f"a transaction is open during {where}"


@pytest.fixture
def transactions(monkeypatch):
    """Every engine the commands build, watched; the test fails if anything waited inside a transaction."""
    watched = Transactions()
    monkeypatch.setattr(db, "engine_from_url", lambda *a, **k: watched.watch(ENGINE_FROM_URL(*a, **k)))
    yield watched
    assert watched.violations == []


class Graph:
    """Stands in for whatsapp_onboard's requests, recording each one's arguments."""

    def __init__(self, transactions):
        self.transactions = transactions
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[str, Exception] = {}
        self.numbers = {(WABA, PNID): NUMBER}
        self.status = dict.fromkeys(whatsapp_onboard.STATUS_FIELDS)
        self.request_id = REQUEST_ID

    def _call(self, name, arguments):
        self.transactions.assert_none_open(name)
        self.calls.append((name, arguments))
        if name in self.fail:
            raise self.fail[name]

    def exchange_code(self, **arguments):
        self._call("exchange_code", arguments)
        return TOKEN

    def display_number(self, **arguments):
        self._call("display_number", arguments)
        return self.numbers.get((arguments["waba_id"], arguments["phone_number_id"]))

    def subscribe(self, **arguments):
        self._call("subscribe", arguments)

    def request_sync(self, **arguments):
        self._call("request_sync", arguments)
        return self.request_id

    def number_status(self, **arguments):
        self._call("number_status", arguments)
        return dict(self.status)

    def names(self):
        return [name for name, _arguments in self.calls]


@pytest.fixture
def graph(monkeypatch, transactions):
    stand_in = Graph(transactions)
    for name in ("exchange_code", "display_number", "subscribe", "request_sync", "number_status"):
        monkeypatch.setattr(whatsapp_onboard, name, getattr(stand_in, name))
    return stand_in


class Input(io.StringIO):
    """Standard input that checks, before each line is read, that no transaction is open."""

    def __init__(self, text, transactions, tty=False, on_line=None):
        super().__init__(text)
        self.transactions = transactions
        self.tty = tty
        self.on_line = on_line
        self.lines = 0

    def isatty(self):
        return self.tty

    def readline(self, *args):
        self.transactions.assert_none_open("reading standard input")
        self.lines += 1
        if self.on_line is not None:
            self.on_line(self.lines)
        return super().readline(*args)


@pytest.fixture
def stdin(transactions):
    return lambda text="", **more: Input(text, transactions, **more)


@pytest.fixture
def terminal(monkeypatch, transactions):
    """At a terminal: getpass gives the code, input() each answer in turn (an exception is raised)."""
    asked: list[str] = []

    def answer_with(*answers):
        queue = list(answers)

        def code(prompt):
            transactions.assert_none_open("the code's prompt")
            asked.append(prompt)
            return CODE

        def line(prompt):
            transactions.assert_none_open("a prompt")
            asked.append(prompt)
            answer = queue.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        monkeypatch.setattr(cli.getpass, "getpass", code)
        monkeypatch.setattr("builtins.input", line)
        return asked

    return answer_with


@pytest.fixture
def run(capsys, monkeypatch, transactions):
    """`main` in-process; every output is kept, and none may carry a credential."""
    outputs: list[str] = []

    def run(*argv, stdin=None):
        capsys.readouterr()
        monkeypatch.setattr(sys, "stdin", stdin if stdin is not None else Input("", transactions))
        code = cli.main(list(argv))
        out, err = capsys.readouterr()
        outputs.extend([out, err])
        return code, out, err

    yield run
    for text in outputs:
        for credential in CREDENTIALS:
            assert credential not in text
        assert "Traceback" not in text


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _execute(url, sql, params=()):
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _write(url, operation, **arguments):
    """One service operation in a transaction of its own, committed."""
    engine = ENGINE_FROM_URL(url, feature="the onboarding tests")
    try:
        with engine.begin() as connection:
            return operation(connection, **arguments)
    finally:
        engine.dispose()


def _app(url, app_id=APP_ID):
    _write(
        url, service.create_meta_app, actor=ACTOR, app_id=app_id, name=f"App {app_id}",
        app_secret=APP_SECRET, verify_token=VERIFY_TOKEN,
    )


def _world(url, slug="acuven", kind="customer", app=True, bots=("retail",)):
    """A tenant with its active bots and, unless `app` is false, the Meta App APP_ID."""
    _write(
        url, service.create_tenant, actor=ACTOR, slug=slug, name=f"Tenant {slug}", kind=kind,
        default_handover="phone_app",
    )
    if app:
        _app(url)
    for bot_key in bots:
        _write(url, service.import_bot, actor=ACTOR, slug=slug, config=_config(bot_key))


def _channel(url, slug="acuven", app_id=APP_ID, waba_id=WABA, token=OLD_TOKEN):
    """The channel PNID, made by `create_channel` so its token is a real ciphertext."""
    return _write(
        url, service.create_channel, actor=ACTOR, slug=slug, app_id=app_id, phone_number_id=PNID,
        waba_id=waba_id, display_number=NUMBER, business_token=token, bot_selection="single", bot_key="retail",
    )


def _channels(url):
    return _rows(url, "SELECT * FROM channel ORDER BY id")


def _answering_everyone(url):
    """The channel PNID, answered from the phone app, given a number to tell and the template, then everyone."""
    _write(url, service.set_channel_admin_numbers, actor=ACTOR, phone_number_id=PNID, admin_numbers=[NUMBER])
    [channel] = _channels(url)
    conn = raw(url)
    try:
        insert(conn, "channel_template", template_row(
            channel["id"], "customer_waiting", "person_waiting", body="Ending in {{1}}. Waiting: {{2}}.", slot_count=2
        ))
    finally:
        conn.close()
    _write(url, service.set_channel_reply_scope, actor=ACTOR, phone_number_id=PNID, reply_scope="everyone")


def _records(url):
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _opened(data) -> str:
    return vault.decrypt(bytes(data), table="channel", column="business_token_enc").plaintext


def _locking(statement: str) -> bool:
    return statement.rstrip().upper().endswith(("FOR UPDATE", "FOR SHARE", "LOCK IN SHARE MODE"))


# --- check_onboarding and channel_access


@pytest.mark.integration
def test_check_onboarding_gives_the_app_secret_without_a_lock(engine, migrated):
    _world(migrated)
    sent = []
    sa.event.listen(engine, "before_cursor_execute", lambda conn, cursor, statement, *rest: sent.append(statement))

    with engine.begin() as connection:
        found = service.check_onboarding(connection, "acuven", APP_ID, "single", "retail")

    assert found.app_secret == APP_SECRET
    assert APP_SECRET not in repr(found)
    assert sent and not any(_locking(statement) for statement in sent)
    assert _records(migrated)[-1]["action"] == "bot.import"


@pytest.mark.integration
def test_check_onboarding_takes_a_menu_for_a_demo_tenant(engine, migrated):
    _world(migrated, kind="demo", bots=())

    with engine.begin() as connection:
        assert service.check_onboarding(connection, "acuven", APP_ID, "menu", None).app_secret == APP_SECRET


@pytest.mark.integration
@pytest.mark.parametrize(
    ("change", "arguments", "says"),
    [
        (None, ("nobody", APP_ID, "single", "retail"), "no tenant"),
        ("UPDATE tenant SET status = 'suspended'", ("acuven", APP_ID, "single", "retail"), "suspended"),
        ("UPDATE tenant SET status = 'closed'", ("acuven", APP_ID, "single", "retail"), "closed"),
        (None, ("acuven", OTHER_APP_ID, "single", "retail"), "no Meta App"),
        (None, ("acuven", APP_ID, "single", "food"), "no bot"),
        ("UPDATE bot SET status = 'disabled'", ("acuven", APP_ID, "single", "retail"), "disabled"),
        (None, ("acuven", APP_ID, "menu", None), "demo"),
        (None, ("acuven", APP_ID, "single", None), "bot_key"),
    ],
)
def test_check_onboarding_refuses_what_create_channel_would(engine, migrated, change, arguments, says):
    _world(migrated)
    if change:
        _execute(migrated, change)

    with engine.begin() as connection, pytest.raises(service.Refused, match=says):
        service.check_onboarding(connection, *arguments)


@pytest.mark.integration
@pytest.mark.parametrize("status", ["active", "disabled"])
def test_check_onboarding_refuses_a_bot_using_capabilities_and_a_menu_beside_one(engine, migrated, status):
    """DESIGN_CAPABILITY_PACKS.md 14.5: one of no business system the tenant has connected keeps the bot off
    WhatsApp, judged before the code is spent."""
    _world(migrated, kind="demo", bots=("retail", "food"))
    capable = {**_config("food"), "capabilities": ["shop_search_products"]}
    _write(migrated, service.import_bot, actor=ACTOR, slug="acuven", config=capable)

    with engine.begin() as connection:
        with pytest.raises(service.Refused, match=r"'food' .*not given on WhatsApp: shop_search_products \(not_connected"):
            service.check_onboarding(connection, "acuven", APP_ID, "single", "food")
    _write(migrated, service.set_bot_status, actor=ACTOR, slug="acuven", bot_key="food", status=status)
    with engine.begin() as connection:
        with pytest.raises(service.Refused, match=r"disabled ones counted.*'food': shop_search_products \(not_connected"):
            service.check_onboarding(connection, "acuven", APP_ID, "menu", None)
        # A bot without them is taken as ever.
        assert service.check_onboarding(connection, "acuven", APP_ID, "single", "retail").app_secret == APP_SECRET

    _write(migrated, service.import_bot, actor=ACTOR, slug="acuven", config=_config("food"))
    with engine.begin() as connection:
        assert service.check_onboarding(connection, "acuven", APP_ID, "menu", None).app_secret == APP_SECRET


@pytest.mark.integration
def test_connect_channel_refuses_a_bot_using_capabilities_and_writes_nothing(engine, migrated):
    _world(migrated)
    capable = {**_config("retail"), "capabilities": ["shop_search_products"]}
    _write(migrated, service.import_bot, actor=ACTOR, slug="acuven", config=capable)
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match=f"not_connected.*; so it cannot answer on the channel with the phone_number_id '{PNID}'"):
        _connect(engine)

    assert _snapshot(migrated) == before


# --- a bot only looking at products (DESIGN_CAPABILITY_PACKS.md 14.5, CHAT-TASK-245)


def _shop(url):
    """The tenant acuven's shop, disabled and none of its capabilities opened, its stored manifest WHATSAPP's."""
    [tenant] = _rows(url, "SELECT id FROM tenant WHERE slug = 'acuven'")
    conn = raw(url)
    try:
        # The manifest and when it came go in together (ck_integration_manifest).
        insert(conn, "integration", integration_row(tenant["id"], manifest=stored(WHATSAPP), manifest_at=MOMENT))
    finally:
        conn.close()


def _lists(url, names, bot_key="retail"):
    _write(url, service.import_bot, actor=ACTOR, slug="acuven", config={**_config(bot_key), "capabilities": names})


@pytest.mark.integration
def test_check_onboarding_takes_a_bot_only_looking_at_products_without_a_lock(engine, migrated):
    _world(migrated)
    _shop(migrated)
    _lists(migrated, ON_WHATSAPP)
    sent = []
    sa.event.listen(engine, "before_cursor_execute", lambda conn, cursor, statement, *rest: sent.append(statement))

    with engine.begin() as connection:
        assert service.check_onboarding(connection, "acuven", APP_ID, "single", "retail").app_secret == APP_SECRET

    assert any(re.search(r"\bFROM\s+`?integration_capability\b", statement) for statement in sent)
    assert sent and not any(_locking(statement) for statement in sent)


@pytest.mark.integration
@pytest.mark.parametrize("name", ["shop_cart", "shop_order", "shop_refund", "shop_gone"])
def test_check_onboarding_refuses_one_not_for_looking_at_products_naming_it(engine, migrated, name):
    _world(migrated)
    _shop(migrated)
    _lists(migrated, [*ON_WHATSAPP, name])

    with engine.begin() as connection, pytest.raises(service.Refused) as refused:
        service.check_onboarding(connection, "acuven", APP_ID, "single", "retail")

    message = str(refused.value)
    assert f"not given on WhatsApp: {name} (" in message
    assert not any(f"{given} (" in message for given in ON_WHATSAPP)


@pytest.mark.integration
def test_channel_access_gives_the_business_token_and_waba(engine, migrated):
    _world(migrated)
    _channel(migrated)

    with engine.begin() as connection:
        access = service.channel_access(connection, PNID)

    assert (access.business_token, access.waba_id) == (OLD_TOKEN, WABA)
    assert OLD_TOKEN not in repr(access)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("change", "phone_number_id", "error", "says"),
    [
        (None, "3000000009", service.NotFound, "no channel"),
        ("UPDATE channel SET status = 'disabled'", PNID, service.Refused, "disabled"),
        ("UPDATE tenant SET status = 'suspended'", PNID, service.Refused, "suspended"),
    ],
)
def test_channel_access_refuses_a_channel_or_tenant_that_is_not_active(
    engine, migrated, change, phone_number_id, error, says
):
    _world(migrated)
    _channel(migrated)
    if change:
        _execute(migrated, change)

    with engine.begin() as connection, pytest.raises(error, match=says) as refused:
        service.channel_access(connection, phone_number_id)

    assert OLD_TOKEN not in str(refused.value)


# --- connect_channel and request_channel_subscription


def _connect(engine, **overrides):
    arguments = {
        "actor": ACTOR, "slug": "acuven", "app_id": APP_ID, "phone_number_id": PNID, "waba_id": WABA,
        "display_number": NUMBER, "business_token": TOKEN, "bot_selection": "single", "bot_key": "retail",
        **overrides,
    }
    with engine.begin() as connection:
        return service.connect_channel(connection, **arguments)


@pytest.mark.integration
def test_connect_channel_creates_a_coexistence_channel_answering_nobody(engine, migrated):
    _world(migrated)

    connected = _connect(engine, handover="workbench")

    [row] = _channels(migrated)
    assert connected == service.Connected(row["id"], True, "active", "nobody")
    assert (row["coexistence"], row["reply_scope"], row["status"], row["handover"]) == (1, "nobody", "active", "workbench")
    assert (row["waba_id"], row["display_number"]) == (WABA, DIGITS)
    assert _opened(row["business_token_enc"]) == TOKEN
    assert _records(migrated)[-1]["action"] == "channel.create"


@pytest.mark.integration
@pytest.mark.parametrize("there", [False, True])
def test_connect_channel_never_hands_a_channel_over_to_the_crm_inbox(engine, migrated, there):
    _world(migrated)
    if there:
        _channel(migrated)
    before = _snapshot(migrated)

    with pytest.raises(service.Refused) as refused:
        _connect(engine, handover="crm_inbox")

    assert str(refused.value) == "the channel handover must be one of phone_app, workbench; got 'crm_inbox'"
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_connect_channel_only_replaces_the_token_of_the_channel_there(engine, migrated):
    _world(migrated, bots=("retail", "food"))
    _channel(migrated)
    _answering_everyone(migrated)
    [before] = _channels(migrated)

    # A different bot, handover and display number: none of them is used.
    connected = _connect(engine, bot_key="food", handover="workbench", display_number="+65 9123 4567")

    [after] = _channels(migrated)
    assert connected == service.Connected(before["id"], False, "active", "everyone")
    assert "business_token_enc" in {key for key in after if after[key] != before[key]}
    assert {key for key in after if after[key] != before[key]} <= {"business_token_enc", "updated_at"}
    assert _opened(after["business_token_enc"]) == TOKEN
    record = _records(migrated)[-1]
    assert (record["action"], record["changes"]) == ("channel.set_business_token", {"business_token_enc": "changed"})


def _elsewhere(url, which):
    """The channel PNID, on another tenant, Meta App or WABA than the one connect_channel is given."""
    if which == "tenant":
        _world(url, slug="beta", app=False)
        _channel(url, slug="beta")
        return "another tenant"
    if which == "meta_app":
        _app(url, OTHER_APP_ID)
        _channel(url, app_id=OTHER_APP_ID)
        return "another Meta App"
    _channel(url, waba_id=OTHER_WABA)
    return f"in the WABA {OTHER_WABA!r}"


@pytest.mark.integration
@pytest.mark.parametrize("which", ["tenant", "meta_app", "waba"])
def test_connect_channel_refuses_a_channel_elsewhere_and_changes_nothing(engine, migrated, which):
    _world(migrated)
    says = _elsewhere(migrated, which)
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match=says):
        _connect(engine)

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_connect_channel_refuses_a_tenant_suspended_since_the_check(engine, migrated):
    _world(migrated)
    _execute(migrated, "UPDATE tenant SET status = 'suspended'")
    before = _snapshot(migrated)

    with pytest.raises(service.Refused, match="suspended"):
        _connect(engine)

    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_request_channel_subscription_only_records_the_request(engine, migrated):
    _world(migrated)
    outcome = _channel(migrated)
    [before] = _channels(migrated)

    with engine.begin() as connection:
        assert service.request_channel_subscription(connection, actor=OTHER_ACTOR, phone_number_id=PNID) == service.Outcome(
            outcome.id, True
        )

    assert _channels(migrated) == [before]
    record = _records(migrated)[-1]
    assert (record["action"], record["actor"], record["target_type"], record["target_id"], record["changes"]) == (
        "channel.request_subscription", OTHER_ACTOR, "channel", outcome.id, {}
    )


def _coexistence_channel(url):
    """The channel PNID, with coexistence on."""
    outcome = _channel(url)
    _write(url, service.set_channel_coexistence, actor=ACTOR, phone_number_id=PNID, coexistence=True)
    return outcome


@pytest.mark.integration
@pytest.mark.parametrize("sync_type", whatsapp_onboard.SYNC_TYPES)
def test_request_channel_sync_only_records_the_sync_type(engine, migrated, sync_type):
    _world(migrated)
    outcome = _coexistence_channel(migrated)
    [before] = _channels(migrated)

    with engine.begin() as connection:
        assert service.request_channel_sync(
            connection, actor=OTHER_ACTOR, phone_number_id=PNID, sync_type=sync_type
        ) == service.Outcome(outcome.id, True)

    assert _channels(migrated) == [before]
    record = _records(migrated)[-1]
    assert (record["action"], record["actor"], record["target_type"], record["target_id"], record["changes"]) == (
        "channel.request_sync", OTHER_ACTOR, "channel", outcome.id, {"sync_type": sync_type}
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("coexistence", "sync_type", "says"),
    [
        (True, "contacts", "sync type"),
        (True, "", "sync type"),
        (False, "history", "channel set-coexistence"),
    ],
)
def test_request_channel_sync_refuses_and_records_nothing(engine, migrated, graph, coexistence, sync_type, says):
    _world(migrated)
    if coexistence:
        _coexistence_channel(migrated)
    else:
        _channel(migrated)
    before = _snapshot(migrated)

    with engine.begin() as connection, pytest.raises(service.Refused, match=says):
        service.request_channel_sync(connection, actor=ACTOR, phone_number_id=PNID, sync_type=sync_type)

    assert _snapshot(migrated) == before
    assert graph.calls == []


# --- channel exchange


def _exchange(*more, actor=ACTOR, bot=("--bot-selection", "single", "--bot-key", "retail")):
    return ("channel", "exchange", "--actor", actor, "--slug", "acuven", "--app-id", APP_ID, *bot, *more)


@pytest.mark.integration
def test_exchange_creates_the_channel(migrated, run, graph, stdin, transactions):
    _world(migrated)

    code, out, err = run(*_exchange("--handover", "phone_app"), stdin=stdin(LINES))

    assert (code, err) == (cli.OK, ""), err
    assert f"created channel {PNID!r} of tenant 'acuven'" in out
    assert "the channel is active, with reply scope nobody" in out
    assert f"channel subscribe --actor ACTOR --phone-number-id {PNID}" in out
    assert "24 hours" in out
    for sync_type in whatsapp_onboard.SYNC_TYPES:
        assert f"channel sync --actor ACTOR --phone-number-id {PNID} --sync-type {sync_type}" in out
    assert graph.calls == [
        ("exchange_code", {"app_id": APP_ID, "app_secret": APP_SECRET, "code": CODE}),
        ("display_number", {"token": TOKEN, "waba_id": WABA, "phone_number_id": PNID}),
    ]
    [row] = _channels(migrated)
    assert (row["waba_id"], row["display_number"], row["coexistence"]) == (WABA, DIGITS, 1)
    assert (row["reply_scope"], row["status"], row["handover"], row["bot_selection"]) == (
        "nobody", "active", "phone_app", "single"
    )
    assert _opened(row["business_token_enc"]) == TOKEN
    record = _records(migrated)[-1]
    assert (record["action"], record["actor"]) == ("channel.create", ACTOR)
    # The instance check, the check before the code, and the write.
    assert transactions.begun >= 3 and not transactions.open


@pytest.mark.integration
def test_exchange_replaces_the_token_of_the_channel_there_and_nothing_else(migrated, run, graph, stdin):
    _world(migrated)
    _channel(migrated)
    _answering_everyone(migrated)
    _write(migrated, service.set_channel_handover, actor=ACTOR, phone_number_id=PNID, handover="workbench")
    [before] = _channels(migrated)

    code, out, err = run(*_exchange("--handover", "phone_app"), stdin=stdin(LINES))

    assert (code, err) == (cli.OK, ""), err
    assert f"replaced the business token of channel {PNID!r}" in out
    assert "the channel is active, with reply scope everyone" in out
    [after] = _channels(migrated)
    assert {key for key in after if after[key] != before[key]} <= {"business_token_enc", "updated_at"}
    assert after["handover"] == "workbench" and after["coexistence"] == 0
    assert _opened(after["business_token_enc"]) == TOKEN
    assert _records(migrated)[-1]["action"] == "channel.set_business_token"


@pytest.mark.integration
def test_exchange_for_a_disabled_channel_says_to_enable_it_first(migrated, run, graph, stdin):
    _world(migrated)
    _channel(migrated)
    _write(migrated, service.set_channel_status, actor=ACTOR, phone_number_id=PNID, status="disabled")

    code, out, err = run(*_exchange(), stdin=stdin(LINES))

    assert (code, err) == (cli.OK, ""), err
    assert "the channel is disabled" in out
    assert f"channel set-status --actor ACTOR --phone-number-id {PNID} --status active, then" in out
    assert _channels(migrated)[0]["status"] == "disabled"


@pytest.mark.integration
@pytest.mark.parametrize("which", ["tenant", "meta_app", "waba"])
def test_exchange_refuses_a_channel_elsewhere_and_changes_nothing(migrated, run, graph, stdin, which):
    _world(migrated)
    says = _elsewhere(migrated, which)
    before = _snapshot(migrated)

    code, out, err = run(*_exchange(), stdin=stdin(LINES))

    assert code == cli.FAILED and out == ""
    assert says in err and "the business token was not saved" in err
    assert _snapshot(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("argv", "change", "says"),
    [
        (_exchange(actor=" "), None, "actor"),
        (_exchange("--handover", "email"), None, "channel handover"),
        (_exchange("--handover", "crm_inbox"), None, "channel handover must be one of phone_app, workbench; got 'crm_inbox'"),
        (_exchange(), "UPDATE tenant SET status = 'suspended'", "suspended"),
        (_exchange(), "UPDATE bot SET status = 'disabled'", "disabled"),
        (_exchange(bot=("--bot-selection", "menu")), None, "demo"),
        (_exchange(bot=("--bot-selection", "single", "--bot-key", "food")), None, "no bot"),
    ],
)
def test_exchange_refuses_before_it_asks_for_the_code(migrated, run, graph, stdin, argv, change, says):
    _world(migrated)
    if change:
        _execute(migrated, change)
    before = _snapshot(migrated)
    lines = stdin(LINES)

    code, out, err = run(*argv, stdin=lines)

    assert code == cli.FAILED
    assert says in err
    assert lines.lines == 0 and graph.calls == []
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_exchange_refuses_a_bot_not_only_looking_at_products_before_it_asks_for_the_code(migrated, run, graph, stdin):
    _world(migrated)
    _shop(migrated)
    _lists(migrated, [*ON_WHATSAPP, "shop_delivery"])
    before = _snapshot(migrated)
    lines = stdin(LINES)

    code, out, err = run(*_exchange(), stdin=lines)

    assert code == cli.FAILED
    assert "shop_delivery (not_catalog: " in err
    assert lines.lines == 0 and graph.calls == []
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_exchange_creates_the_channel_of_a_bot_only_looking_at_products(migrated, run, graph, stdin):
    _world(migrated)
    _shop(migrated)
    _lists(migrated, ON_WHATSAPP)

    code, out, err = run(*_exchange(), stdin=stdin(LINES))

    assert (code, err) == (cli.OK, ""), err
    assert graph.names() == ["exchange_code", "display_number"]
    [row] = _channels(migrated)
    assert row["bot_selection"] == "single" and _records(migrated)[-1]["action"] == "channel.create"


@pytest.mark.integration
def test_exchange_refuses_a_tenant_suspended_while_the_numbers_were_typed(migrated, run, graph, stdin):
    _world(migrated)

    def suspend(line):
        if line == 2:
            _execute(migrated, "UPDATE tenant SET status = 'suspended'")

    code, out, err = run(*_exchange(), stdin=stdin(LINES, on_line=suspend))

    assert code == cli.FAILED
    assert "suspended" in err and "the business token was not saved" in err
    assert graph.names() == ["exchange_code", "display_number"]
    assert _channels(migrated) == []


@pytest.mark.integration
def test_exchange_says_the_code_is_spent_when_it_cannot_be_exchanged(migrated, run, graph, stdin):
    _world(migrated)
    graph.fail["exchange_code"] = GraphFailed("exchange_code failed: HTTP 400 (type=OAuthException)", unknown=False)
    before = _snapshot(migrated)
    lines = stdin(LINES)

    code, out, err = run(*_exchange(), stdin=lines)

    assert code == cli.FAILED
    assert "OAuthException" in err and "30 seconds" in err and "Embedded Signup again" in err
    assert lines.lines == 1
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_exchange_at_a_terminal_asks_again_until_the_channel_is_written(migrated, run, graph, stdin, terminal):
    _world(migrated)
    asked = terminal("abc", PNID, WABA, "3000000009", f" {WABA} ", f"{PNID}\t")

    code, out, err = run(*_exchange(), stdin=stdin(tty=True))

    assert code == cli.OK, err
    assert asked == ["code: "] + ["WABA id: ", "phone_number_id: "] * 3
    assert "waba_id" in err and "has no number with the phone_number_id '3000000009'" in err
    assert err.count("again") == 2
    assert graph.names() == ["exchange_code", "display_number", "display_number"]
    assert f"created channel {PNID!r}" in out
    assert len(_channels(migrated)) == 1


@pytest.mark.integration
@pytest.mark.parametrize(("stop", "says"), [(KeyboardInterrupt(), "interrupted"), (EOFError(), "input ended")])
def test_exchange_at_a_terminal_stopped_says_the_token_was_not_saved(migrated, run, graph, stdin, terminal, stop, says):
    _world(migrated)
    terminal("abc", PNID, stop)
    before = _snapshot(migrated)

    code, out, err = run(*_exchange(), stdin=stdin(tty=True))

    assert code == cli.FAILED
    assert says in err and "the business token was not saved" in err and "Embedded Signup again" in err
    assert _snapshot(migrated) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("lines", "fail", "says", "names"),
    [
        (f"{CODE}\nabc\n{PNID}\n", None, "waba_id", ["exchange_code"]),
        (f"{CODE}\n{WABA}\n3000000009\n", None, "has no number", ["exchange_code", "display_number"]),
        (f"{CODE}\n{WABA}\n", None, "input ended", ["exchange_code"]),
        (LINES, GraphFailed("phone_numbers failed: HTTP 500", unknown=True), "HTTP 500", ["exchange_code", "display_number"]),
    ],
)
def test_exchange_without_a_terminal_stops_at_the_first_failure(migrated, run, graph, stdin, lines, fail, says, names):
    _world(migrated)
    if fail is not None:
        graph.fail["display_number"] = fail
    before = _snapshot(migrated)

    code, out, err = run(*_exchange(), stdin=stdin(lines))

    assert code == cli.FAILED
    assert says in err and "the business token was not saved" in err
    assert graph.names() == names
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_exchange_names_a_failed_write_by_its_type_alone(migrated, run, graph, stdin, monkeypatch):
    _world(migrated)
    def connect_channel(connection, **arguments):
        raise RuntimeError(f"Duplicate entry '{DIGITS}' with {TOKEN}")

    monkeypatch.setattr(service, "connect_channel", connect_channel)

    code, out, err = run(*_exchange(), stdin=stdin(LINES))

    assert code == cli.FAILED
    assert "RuntimeError" in err and "the business token was not saved" in err
    assert "Duplicate" not in err and DIGITS not in err


# --- channel subscribe


@pytest.mark.integration
def test_subscribe_records_the_request_then_subscribes(migrated, run, graph):
    _world(migrated)
    outcome = _channel(migrated)

    code, out, err = run("channel", "subscribe", "--actor", OTHER_ACTOR, "--phone-number-id", PNID)

    assert (code, err) == (cli.OK, ""), err
    assert f"subscribed the Meta App to the WABA {WABA!r}" in out
    assert graph.calls == [("subscribe", {"token": OLD_TOKEN, "waba_id": WABA})]
    record = _records(migrated)[-1]
    assert (record["action"], record["actor"], record["target_id"], record["changes"]) == (
        "channel.request_subscription", OTHER_ACTOR, outcome.id, {}
    )


@pytest.mark.integration
@pytest.mark.parametrize("unknown", [False, True])
def test_a_failed_subscription_exits_1_and_can_be_run_again(migrated, run, graph, unknown):
    _world(migrated)
    _channel(migrated)
    graph.fail["subscribe"] = GraphFailed("subscribe failed: HTTP 500", unknown=unknown)

    code, out, err = run("channel", "subscribe", "--actor", ACTOR, "--phone-number-id", PNID)

    assert code == cli.FAILED and out == ""
    assert "HTTP 500" in err and "can be run again" in err
    assert ("is not known" in err) is unknown
    # The request was committed before it went out.
    assert _records(migrated)[-1]["action"] == "channel.request_subscription"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("change", "phone_number_id", "says"),
    [
        ("UPDATE channel SET status = 'disabled'", PNID, "disabled"),
        ("UPDATE tenant SET status = 'suspended'", PNID, "suspended"),
        (None, "3000000009", "no channel"),
    ],
)
def test_subscribe_refuses_before_the_request_and_records_nothing(migrated, run, graph, change, phone_number_id, says):
    _world(migrated)
    _channel(migrated)
    if change:
        _execute(migrated, change)
    before = _snapshot(migrated)

    code, out, err = run("channel", "subscribe", "--actor", ACTOR, "--phone-number-id", phone_number_id)

    assert code == cli.FAILED
    assert says in err and graph.calls == []
    assert _snapshot(migrated) == before


# --- channel sync


def _sync(sync_type="history", phone_number_id=PNID):
    return ("channel", "sync", "--actor", OTHER_ACTOR, "--phone-number-id", phone_number_id, "--sync-type", sync_type)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("sync_type", "request_id", "shown"),
    [("history", REQUEST_ID, REQUEST_ID), ("smb_app_state_sync", None, "unknown")],
)
def test_sync_records_the_request_then_requests_it(migrated, run, graph, transactions, sync_type, request_id, shown):
    _world(migrated)
    outcome = _coexistence_channel(migrated)
    graph.request_id = request_id

    code, out, err = run(*_sync(sync_type))

    assert (code, err) == (cli.OK, ""), err
    assert f"requested the {sync_type} sync of channel {PNID!r}" in out
    assert f"request_id {shown};" in out
    assert "callbacks" in out and f"/{outcome.id}/{sync_type}-YYYYMMDD.jsonl" in out
    assert graph.calls == [("request_sync", {"token": OLD_TOKEN, "phone_number_id": PNID, "sync_type": sync_type})]
    record = _records(migrated)[-1]
    assert (record["action"], record["actor"], record["target_id"], record["changes"]) == (
        "channel.request_sync", OTHER_ACTOR, outcome.id, {"sync_type": sync_type}
    )
    assert not transactions.open


@pytest.mark.integration
@pytest.mark.parametrize("unknown", [False, True])
def test_a_failed_sync_exits_1_and_says_whether_to_run_it_again(migrated, run, graph, unknown):
    _world(migrated)
    outcome = _coexistence_channel(migrated)
    graph.fail["request_sync"] = GraphFailed("sync failed: HTTP 500", unknown=unknown)

    code, out, err = run(*_sync())

    assert code == cli.FAILED and out == ""
    assert "HTTP 500" in err
    assert ("can be run again" in err) is not unknown
    assert ("is not known" in err) is unknown
    assert ("only once" in err and f"/{outcome.id}/history-YYYYMMDD.jsonl" in err and "logs" in err) is unknown
    # The request was committed before it went out.
    assert _records(migrated)[-1]["action"] == "channel.request_sync"


@pytest.mark.integration
def test_a_sync_interrupted_says_its_result_is_not_known(migrated, run, graph):
    _world(migrated)
    outcome = _coexistence_channel(migrated)
    graph.fail["request_sync"] = KeyboardInterrupt()

    code, out, err = run(*_sync("smb_app_state_sync"))

    assert code == cli.FAILED and out == ""
    assert "interrupted" in err and "is not known" in err and "only once" in err
    assert f"/{outcome.id}/smb_app_state_sync-YYYYMMDD.jsonl" in err and "can be run again" not in err
    assert _records(migrated)[-1]["action"] == "channel.request_sync"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("coexistence", "change", "phone_number_id", "says"),
    [
        (False, None, PNID, "channel set-coexistence"),
        (True, "UPDATE channel SET status = 'disabled'", PNID, "disabled"),
        (True, "UPDATE tenant SET status = 'suspended'", PNID, "suspended"),
        (True, None, "3000000009", "no channel"),
    ],
)
def test_sync_refuses_before_the_request_and_records_nothing(
    migrated, run, graph, coexistence, change, phone_number_id, says
):
    _world(migrated)
    if coexistence:
        _coexistence_channel(migrated)
    else:
        _channel(migrated)
    if change:
        _execute(migrated, change)
    before = _snapshot(migrated)

    code, out, err = run(*_sync(phone_number_id=phone_number_id))

    assert code == cli.FAILED
    assert says in err and graph.calls == []
    assert _snapshot(migrated) == before


# --- channel check


@pytest.mark.integration
def test_check_shows_the_five_fields_and_changes_nothing(migrated, run, graph):
    _world(migrated)
    _channel(migrated)
    graph.status.update(display_phone_number=NUMBER, verified_name="Acuven", is_on_biz_app=True, quality_rating="")
    before = _snapshot(migrated)

    code, out, err = run("channel", "check", "--phone-number-id", PNID)

    assert (code, err) == (cli.OK, ""), err
    assert out.splitlines() == [
        f"display_phone_number: {NUMBER}",
        "verified_name: Acuven",
        "is_on_biz_app: true",
        "platform_type: unknown",
        "quality_rating: unknown",
    ]
    assert graph.calls == [("number_status", {"token": OLD_TOKEN, "phone_number_id": PNID})]
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_a_failed_check_exits_1(migrated, run, graph):
    _world(migrated)
    _channel(migrated)
    graph.fail["number_status"] = GraphFailed("status failed: HTTP 404 (code=100)", unknown=False)

    code, out, err = run("channel", "check", "--phone-number-id", PNID)
    assert code == cli.FAILED and "HTTP 404" in err

    code, out, err = run("channel", "check", "--phone-number-id", "3000000009")
    assert code == cli.FAILED and "no channel" in err


# --- the help


def test_exchange_help_says_what_the_operator_has_to_know(capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))

    code = cli.main(["channel", "exchange", "--help"])

    out = capsys.readouterr().out
    # argparse wraps the text, and may break it after a hyphen.
    text = re.sub(r"-\s+", "-", " ".join(out.split()))
    assert code == cli.OK
    assert "--bot-selection, --bot-key and --handover that pass the checks too" in text
    assert "bot set-status" in text
    # The CRM inbox is no longer a handover that can be given (DESIGN_CRM_LINK.md section 15 rule 15).
    assert "crm_inbox" not in text and "CRM reply and push" not in text
    assert "Mind: a second channel of the industry-demo tenant stops the demo entry" in text
    assert "24 hours" in text and "Meta gives each once" in text
    assert "channel sync --sync-type history and channel sync --sync-type smb_app_state_sync" in text
    assert "not out" not in text and "do not take a number" not in text
