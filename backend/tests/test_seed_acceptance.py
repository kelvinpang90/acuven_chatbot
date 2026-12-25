"""The Demo's workbench acceptance tenant (CHAT-TASK-091): `seed_acceptance` and `demo seed-acceptance`.

What needs no database -- the command's usage, the fake values, what is
refused before anything is read -- are unit tests. Everything that writes is
marked integration and runs against the migrated database, the rows it starts
from written with the migration tests' own helpers or the tenant services. The
key is made from one repeated byte and the credentials are short example
values, so no file carries anything that looks like a real one. Nothing here
reaches Meta: the fake channel's token is only ever encrypted and read back.
"""
import base64
import io
import json
import logging
import re
import sys
import uuid
from datetime import datetime, timedelta
from unittest.mock import patch

import pymysql
import pytest

from app.config import settings
from app.tenancy import cli, db, resolve, seed_acceptance, seed_demo, service, vault
from app.workbench import views
from tests.test_migrations import (
    _snapshot,
    account_row,
    at_head,
    channel_row,
    conversation_row,
    insert,
    meta_app_row,
    raw,
    tenant_row,
)

KEY = base64.b64encode(bytes([6]) * 32).decode()
APP_SECRET = "demo-app-secret"
VERIFY_TOKEN = "demo-verify-token"
TOKEN = "demo-business-token"
ACTOR = "kelvin"
APP_ID = "1000000001"
OTHER_APP_ID = "1000000002"
APP_NAME = "Acuven Connect"
# The industry demo's number, for the tests that have one.
DEMO_PNID = "3000000001"
DEMO_WABA_ID = "2000000001"
DEMO_NUMBER = "+60 12-345 6789"

NOW = datetime(2026, 12, 18, 10, 0, 0, 123456)
# NOW as DATETIME(3) keeps it.
NOW_MS = datetime(2026, 12, 18, 10, 0, 0, 123000)
LATER = NOW + timedelta(hours=5)
LATER_MS = LATER.replace(microsecond=123000)
EARLIER = NOW - timedelta(hours=5)
THREE_DAYS = timedelta(days=3)

SLUG = seed_acceptance.SLUG
PNID = seed_acceptance.PHONE_NUMBER_ID
FIRST, SECOND = seed_acceptance.CONVERSATIONS
CONTENTS = [line.content for fake in seed_acceptance.CONVERSATIONS for line in fake.lines]
# What no output, error or log may carry.
SECRETS = (seed_acceptance.BUSINESS_TOKEN, APP_SECRET, VERIFY_TOKEN, TOKEN, *CONTENTS)

SEED = ("demo", "seed-acceptance", "--actor", ACTOR, "--app-id", APP_ID)


def _cli(capsys, monkeypatch, *argv):
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- without a database


def test_the_fake_values_are_plainly_fake_and_pass_the_services_checks():
    for value, what in ((PNID, "phone_number_id"), (seed_acceptance.WABA_ID, "waba_id")):
        assert value.startswith("0")
        assert service.check_meta_id(value, what) == value
    assert seed_acceptance.DISPLAY_NUMBER.startswith("999")
    assert service.check_number(seed_acceptance.DISPLAY_NUMBER, "display number") == seed_acceptance.DISPLAY_NUMBER
    token = seed_acceptance.BUSINESS_TOKEN
    assert re.fullmatch(r"[A-Za-z0-9-]+", token) and "PLACEHOLDER" in token
    assert service.check_credential(token, "business token") == token
    assert (seed_acceptance.SLUG, seed_acceptance.NAME, seed_acceptance.HANDOVER) == (
        "workbench-acceptance", "工作台验收", "workbench"
    )


def test_the_fake_customers_are_no_country_and_not_the_nightly_seeds():
    assert [fake.customer_ref for fake in seed_acceptance.CONVERSATIONS] == ["ZZ.ACCEPT0001", "ZZ.ACCEPT0002"]
    for fake in seed_acceptance.CONVERSATIONS:
        assert not fake.customer_ref.startswith("ZZ.SEED")
        assert str(uuid.UUID(fake.conversation_id)) == fake.conversation_id


@pytest.mark.parametrize("fake", seed_acceptance.CONVERSATIONS, ids=lambda fake: fake.customer_ref)
def test_each_conversation_takes_turns_from_the_customer_and_ends_its_customer_lines_at_the_moment(fake):
    roles = [line.role for line in fake.lines]
    offsets = [line.offset for line in fake.lines]

    assert 5 <= len(fake.lines) <= 7
    assert roles == [("user", "assistant")[i % 2] for i in range(len(roles))]
    assert offsets == sorted(offsets) and len(set(offsets)) == len(offsets)
    assert max(line.offset for line in fake.lines if line.role == "user") == 0
    # A few minutes, all of them.
    assert offsets[-1] - offsets[0] <= 15 * 60


def test_the_messages_carry_no_number_address_or_link():
    for content in CONTENTS:
        assert not re.search(r"[0-9０-９]", content)
        assert "@" not in content and "http" not in content and "www" not in content


def test_one_conversation_is_chinese_and_the_other_english():
    assert all(re.search(r"[一-鿿]", line.content) for line in FIRST.lines)
    assert all(re.fullmatch(r"[ -~]+", line.content) for line in SECOND.lines)


def test_the_command_is_not_a_service_operation():
    [command] = [command for command in cli.COMMANDS if (command.group, command.name) == ("demo", "seed-acceptance")]
    assert command.operation is None
    assert command.credentials == ()
    assert not command.own_transactions


@pytest.mark.parametrize("missing", ["--actor", "--app-id"])
def test_without_the_actor_or_the_app_id_it_is_a_usage_error_and_no_database_is_touched(capsys, monkeypatch, missing):
    argv = list(SEED)
    at = argv.index(missing)
    del argv[at:at + 2]

    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.USAGE_ERROR
    assert missing in err
    engine.assert_not_called()


def test_any_other_argument_is_a_usage_error(capsys, monkeypatch):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *SEED, "--business-token", "x")

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()


def test_the_help_says_what_comes_next(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, "demo", "seed-acceptance", "--help")

    assert code == cli.OK
    text = " ".join(out.split())
    for said in ("--actor", "--app-id", "workbench-account create", SLUG, "never set that account online (B-4)"):
        assert said in text
    for accepted in ("console's summary", "console's customer list", "daily cleanup"):
        assert accepted in text
    assert seed_acceptance.BUSINESS_TOKEN not in out


@pytest.mark.parametrize(("actor", "app_id", "says"), [(" ", APP_ID, "actor"), (ACTOR, "app", "app_id")])
def test_a_bad_actor_or_app_id_is_refused_before_the_database(actor, app_id, says):
    # No connection at all: nothing may be asked of one.
    with pytest.raises(service.Refused, match=says):
        seed_acceptance.seed(None, actor=actor, app_id=app_id, now=NOW)


# --- against the migrated database


def _configured(**overrides):
    values = {
        "chatbot_secrets_key": KEY,
        "chatbot_secrets_key_previous": "",
        "whatsapp_app_secret": APP_SECRET,
        "whatsapp_verify_token": VERIFY_TOKEN,
        "whatsapp_access_token": TOKEN,
        "whatsapp_phone_number_id": DEMO_PNID,
        "whatsapp_daily_msg_limit": 40,
    }
    return patch.multiple(settings, **{**values, **overrides})


def _database(mysql_url, monkeypatch, env):
    at_head(monkeypatch, mysql_url, env)
    monkeypatch.setenv("CHATBOT_ENV", env)
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    db.drop_runtime_engine()
    resolve.clear_cache()
    with _configured(), patch.object(settings, "mysql_url", mysql_url):
        yield mysql_url
    db.drop_runtime_engine()
    resolve.clear_cache()


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated and empty; MYSQL_URL, CHATBOT_ENV and the runtime engine name it."""
    yield from _database(mysql_url, monkeypatch, "demo")


@pytest.fixture
def engine(migrated):
    engine = db.engine_from_url(migrated, feature="the acceptance seed tests")
    yield engine
    engine.dispose()


@pytest.fixture
def app(engine):
    """The Demo's Meta App, made as an operator makes it; its row's id."""
    with engine.begin() as connection:
        return service.create_meta_app(
            connection, actor=ACTOR, app_id=APP_ID, name=APP_NAME, app_secret=APP_SECRET, verify_token=VERIFY_TOKEN
        ).id


def _seed(engine, now=NOW, **overrides) -> seed_acceptance.Seeded:
    """`seed` in a transaction of its own, committed even when it is refused.

    So a test that finds nothing written after a refusal shows it came before any
    write, not that a rollback hid one. Any other error rolls back.
    """
    arguments = {"actor": ACTOR, "app_id": APP_ID, "now": now, **overrides}
    with engine.begin() as connection:
        try:
            return seed_acceptance.seed(connection, **arguments)
        except service.Refused as error:
            refused = error
    raise refused


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
    finally:
        conn.close()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _conversations(url) -> list[dict]:
    return _rows(url, "SELECT * FROM customer_conversation ORDER BY id")


def _conversation(url, customer_ref) -> dict:
    [row] = _rows(url, "SELECT * FROM customer_conversation WHERE customer_ref = %s", (customer_ref,))
    return row


def _messages(url, customer_ref=None) -> list[dict]:
    if customer_ref is None:
        return _rows(url, "SELECT * FROM chat_messages ORDER BY id")
    return _rows(url, "SELECT * FROM chat_messages WHERE customer_ref = %s ORDER BY id", (customer_ref,))


def _acceptance_tables(url) -> dict:
    """Every row the seed writes or looks at, besides the conversations."""
    return {
        table: _rows(url, f"SELECT * FROM `{table}` ORDER BY id")
        for table in ("tenant", "meta_app", "channel", "config_change", "chat_messages")
    }


def _opened(data) -> str:
    return vault.decrypt(data, table="channel", column="business_token_enc").plaintext


@pytest.mark.integration
def test_seeding_an_empty_demo_database(engine, migrated, app):
    seeded = _seed(engine)

    [tenant] = _rows(migrated, "SELECT * FROM tenant")
    assert {column: tenant[column] for column in ("slug", "name", "kind", "status", "default_handover")} == {
        "slug": SLUG, "name": "工作台验收", "kind": "demo", "status": "active", "default_handover": "workbench"
    }
    assert tenant["retention_months"] == service.DEFAULT_RETENTION_MONTHS

    [channel] = _rows(migrated, "SELECT * FROM channel")
    expected = {
        "tenant_id": tenant["id"],
        "kind": "whatsapp",
        "meta_app_id": app,
        "phone_number_id": PNID,
        "waba_id": seed_acceptance.WABA_ID,
        "display_number": seed_acceptance.DISPLAY_NUMBER,
        "coexistence": 0,
        "reply_scope": "nobody",
        "daily_limit": service.DEFAULT_DAILY_LIMIT,
        "handover": "workbench",
        "verification": None,
        "bot_selection": "menu",
        "bot_id": None,
        "status": "active",
        "assignment_enabled": 0,
    }
    assert {column: channel[column] for column in expected} == expected
    assert (json.loads(channel["reply_numbers"]), json.loads(channel["admin_numbers"])) == ([], [])
    assert _opened(channel["business_token_enc"]) == seed_acceptance.BUSINESS_TOKEN

    changes = _rows(migrated, "SELECT * FROM config_change ORDER BY id")
    assert [(row["action"], row["actor"], row["tenant_id"], row["target_id"]) for row in changes] == [
        ("meta_app.create", ACTOR, None, app),
        ("tenant.create", ACTOR, tenant["id"], tenant["id"]),
        ("channel.create", ACTOR, tenant["id"], channel["id"]),
    ]

    conversations = _conversations(migrated)
    assert [row["customer_ref"] for row in conversations] == ["ZZ.ACCEPT0001", "ZZ.ACCEPT0002"]
    for row in conversations:
        assert (row["tenant_id"], row["channel_id"], row["state"], row["round_no"], row["hold"]) == (
            tenant["id"], channel["id"], "ai", 0, 0
        )
        for column in (
            "via", "since", "last_human_at", "expires_at", "round_origin", "group_id", "grouping_due_at",
            "menu_options", "queued_at", "assignee_id", "assigned_at", "reply_due_at", "round_last_replier_id",
            "last_agent_id",
        ):
            assert row[column] is None, column
        assert row["phone_touched"] == 0
        assert (row["last_message_at"], row["updated_at"]) == (NOW_MS, NOW_MS)
        assert row["last_customer_message_at"] == NOW_MS - THREE_DAYS

    for fake in seed_acceptance.CONVERSATIONS:
        messages = _messages(migrated, fake.customer_ref)
        assert [(m["role"], m["content"]) for m in messages] == [(line.role, line.content) for line in fake.lines]
        for message in messages:
            assert (
                message["conversation_id"], message["key_id"], message["channel"], message["bot_id"],
                message["source"], message["tenant_id"], message["channel_id"], message["customer_ref"],
                message["agent_account_id"],
            ) == (
                fake.conversation_id, fake.customer_ref, "whatsapp", "", "text", tenant["id"], channel["id"],
                fake.customer_ref, None,
            )
        moments = [m["created_at"] for m in messages]
        assert moments == sorted(moments) and len(set(moments)) == len(moments)
        assert moments == [NOW_MS - THREE_DAYS + timedelta(seconds=line.offset) for line in fake.lines]
        last_wrote = max(m["created_at"] for m in messages if m["role"] == "user")
        assert last_wrote == _conversation(migrated, fake.customer_ref)["last_customer_message_at"]
    assert len(_messages(migrated)) == sum(len(fake.lines) for fake in seed_acceptance.CONVERSATIONS)

    for table in ("bot", "workbench_account", "agent_group", "channel_template", "assignment_settings"):
        assert _rows(migrated, f"SELECT * FROM `{table}`") == [], table

    assert (seeded.tenant.state, seeded.channel.state) == (seed_acceptance.CREATED, seed_acceptance.CREATED)
    assert (seeded.tenant.id, seeded.channel.id) == (tenant["id"], channel["id"])
    assert [(done.state, done.id) for done in seeded.conversations] == [
        (seed_acceptance.CREATED, row["id"]) for row in conversations
    ]


# --- what the workbench shows


def _viewer(url, tenant_id, username="tester") -> views.Viewer:
    account = _insert(url, "workbench_account", account_row(tenant_id, username))
    return views.Viewer(tenant_id, account, "agent")


def _industry_demo(url, app_id) -> tuple[int, int]:
    """The industry demo tenant and its channel, as the demo seed left them before CHAT-TASK-152: the CRM inbox's."""
    tenant = _insert(url, "tenant", tenant_row(seed_demo.SLUG, kind="demo", default_handover="crm_inbox"))
    channel = _insert(url, "channel", channel_row(tenant, app_id, DEMO_PNID, bot_selection="menu"))
    return tenant, channel


@pytest.mark.integration
def test_a_colleague_of_the_tenant_sees_exactly_the_two_conversations_with_their_window_closed(engine, migrated, app):
    _seed(engine)
    tenant = _rows(migrated, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))[0]["id"]
    viewer = _viewer(migrated, tenant)
    rows = {row["customer_ref"]: row for row in _conversations(migrated)}

    listed = views.conversations(viewer, now=NOW)

    assert sorted(summary.id for summary in listed.conversations) == sorted(row["id"] for row in rows.values())
    assert {summary.state for summary in listed.conversations} == {"ai"}
    assert not any(summary.assigning for summary in listed.conversations)
    [channel] = listed.channels
    assert (channel.display_number, channel.assignment_enabled) == (seed_acceptance.DISPLAY_NUMBER, False)
    for fake in seed_acceptance.CONVERSATIONS:
        detail = views.conversation(viewer, rows[fake.customer_ref]["id"], now=NOW)
        assert [(m.role, m.body) for m in detail.messages] == [(line.role, line.content) for line in fake.lines]
        assert not detail.has_older
        assert detail.window_closes_at == NOW_MS - THREE_DAYS + views.WINDOW
        assert detail.window_closes_at < NOW
        assert detail.events == () and detail.unsent == ()


@pytest.mark.integration
def test_the_industry_demos_colleagues_and_the_acceptance_tenants_see_none_of_each_others(engine, migrated, app):
    industry, industry_channel = _industry_demo(migrated, app)
    # Handed over to the CRM inbox, the industry demo's list is empty whatever it holds: so it is moved.
    _execute(migrated, "UPDATE channel SET handover = 'workbench' WHERE id = %s", (industry_channel,))
    theirs = _insert(
        migrated, "customer_conversation", conversation_row(industry, industry_channel, "60123456789", last_message_at=NOW)
    )
    _seed(engine)
    acceptance = _rows(migrated, "SELECT id FROM tenant WHERE slug = %s", (SLUG,))[0]["id"]
    ours = [row["id"] for row in _conversations(migrated) if row["tenant_id"] == acceptance]
    our_viewer = _viewer(migrated, acceptance)
    their_viewer = _viewer(migrated, industry)

    assert sorted(s.id for s in views.conversations(our_viewer, now=NOW).conversations) == sorted(ours)
    assert [s.id for s in views.conversations(their_viewer, now=NOW).conversations] == [theirs]
    assert views.conversation(our_viewer, theirs, now=NOW) is None
    for conversation_id in ours:
        assert views.conversation(their_viewer, conversation_id, now=NOW) is None
        assert views.one(their_viewer, conversation_id, now=NOW) is None


# --- run again


@pytest.mark.integration
def test_seeding_again_only_moves_the_conversations_latest_message_time_forward(engine, migrated, app):
    _seed(engine)
    before = _acceptance_tables(migrated)
    rows_before = _conversations(migrated)

    seeded = _seed(engine, now=LATER)

    assert _acceptance_tables(migrated) == before
    rows_after = _conversations(migrated)
    assert [row["id"] for row in rows_after] == [row["id"] for row in rows_before]
    for row, was in zip(rows_after, rows_before):
        assert (row["last_message_at"], row["updated_at"]) == (LATER_MS, LATER_MS)
        moved = {"last_message_at", "updated_at"}
        assert {k: v for k, v in row.items() if k not in moved} == {k: v for k, v in was.items() if k not in moved}
    assert (seeded.tenant.state, seeded.channel.state) == (seed_acceptance.KEPT, seed_acceptance.KEPT)
    assert [done.state for done in seeded.conversations] == [seed_acceptance.REFRESHED] * 2


@pytest.mark.integration
def test_seeding_at_an_earlier_moment_moves_nothing_back(engine, migrated, app):
    _seed(engine)
    before = _snapshot(migrated)

    seeded = _seed(engine, now=EARLIER)

    assert _snapshot(migrated) == before
    assert [done.state for done in seeded.conversations] == [seed_acceptance.KEPT] * 2


@pytest.mark.integration
def test_a_round_in_progress_is_left_as_it_is(engine, migrated, app):
    _seed(engine)
    since = NOW + timedelta(minutes=10)
    _execute(
        migrated,
        "UPDATE customer_conversation SET state = 'human', via = 'console', since = %s, last_human_at = %s,"
        " expires_at = %s, round_no = 1 WHERE customer_ref = %s",
        (since, since, since + timedelta(hours=24), FIRST.customer_ref),
    )
    before = _acceptance_tables(migrated)
    was = _conversation(migrated, FIRST.customer_ref)

    _seed(engine, now=LATER)

    assert _acceptance_tables(migrated) == before
    row = _conversation(migrated, FIRST.customer_ref)
    assert (row["last_message_at"], row["updated_at"]) == (LATER_MS, LATER_MS)
    moved = {"last_message_at", "updated_at"}
    assert {k: v for k, v in row.items() if k not in moved} == {k: v for k, v in was.items() if k not in moved}
    assert (row["state"], row["via"], row["round_no"]) == ("human", "console", 1)


@pytest.mark.integration
def test_a_conversation_row_deleted_is_made_again_without_writing_its_messages_again(engine, migrated, app):
    _seed(engine)
    before = _acceptance_tables(migrated)
    was = _conversation(migrated, FIRST.customer_ref)
    _execute(migrated, "DELETE FROM customer_conversation WHERE customer_ref = %s", (FIRST.customer_ref,))

    seeded = _seed(engine, now=LATER)

    assert _acceptance_tables(migrated) == before
    row = _conversation(migrated, FIRST.customer_ref)
    assert row["id"] != was["id"]
    assert (row["tenant_id"], row["channel_id"], row["state"], row["round_no"]) == (
        was["tenant_id"], was["channel_id"], "ai", 0
    )
    assert (row["last_message_at"], row["updated_at"]) == (LATER_MS, LATER_MS)
    # The newest of the customer's own messages there, not three days before this run.
    assert row["last_customer_message_at"] == NOW_MS - THREE_DAYS
    assert [done.state for done in seeded.conversations] == [seed_acceptance.RECREATED, seed_acceptance.REFRESHED]
    assert seeded.conversations[0].id == row["id"]


@pytest.mark.integration
def test_messages_deleted_are_written_again_and_only_then_is_the_customers_last_message_time_changed(
    engine, migrated, app
):
    _seed(engine)
    _execute(migrated, "DELETE FROM chat_messages WHERE customer_ref = %s", (FIRST.customer_ref,))
    others = _messages(migrated, SECOND.customer_ref)
    was = _conversation(migrated, FIRST.customer_ref)

    seeded = _seed(engine, now=LATER)

    messages = _messages(migrated, FIRST.customer_ref)
    assert [(m["role"], m["content"]) for m in messages] == [(line.role, line.content) for line in FIRST.lines]
    assert [m["created_at"] for m in messages] == [
        LATER_MS - THREE_DAYS + timedelta(seconds=line.offset) for line in FIRST.lines
    ]
    assert _messages(migrated, SECOND.customer_ref) == others
    row = _conversation(migrated, FIRST.customer_ref)
    assert row["id"] == was["id"]
    assert row["last_customer_message_at"] == LATER_MS - THREE_DAYS
    assert (row["last_message_at"], row["updated_at"]) == (LATER_MS, LATER_MS)
    assert [done.state for done in seeded.conversations] == [seed_acceptance.REFILLED, seed_acceptance.REFRESHED]


@pytest.mark.integration
def test_a_tenant_or_channel_not_active_is_neither_refused_nor_changed_and_said(engine, migrated, app):
    _seed(engine)
    _execute(migrated, "UPDATE tenant SET status = 'suspended' WHERE slug = %s", (SLUG,))
    _execute(migrated, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (PNID,))
    before = {table: rows for table, rows in _acceptance_tables(migrated).items()}

    seeded = _seed(engine, now=LATER)

    assert _acceptance_tables(migrated) == before
    assert seeded.tenant.note == "the tenant is suspended, and is left so"
    assert seeded.channel.note == "the channel is disabled, and is left so"


# --- refused, and nothing written


def _refused(engine, url, says, **overrides) -> None:
    before = _snapshot(url)

    with pytest.raises(service.Refused, match=says) as refused:
        _seed(engine, **overrides)

    assert _snapshot(url) == before
    for secret in SECRETS:
        assert secret not in str(refused.value)


@pytest.fixture
def production(mysql_url, monkeypatch):
    yield from _database(mysql_url, monkeypatch, "production")


@pytest.mark.integration
def test_the_production_database_is_refused(production):
    _insert(production, "meta_app", meta_app_row(APP_ID))
    engine = db.engine_from_url(production, feature="the acceptance seed tests")
    try:
        _refused(engine, production, "only made in the demo instance; this database is the production instance's")
    finally:
        engine.dispose()


@pytest.mark.integration
def test_without_the_meta_app_it_is_refused(engine, migrated):
    _refused(engine, migrated, f"no Meta App has the app_id '{APP_ID}'")
    _insert(migrated, "meta_app", meta_app_row(OTHER_APP_ID))
    _refused(engine, migrated, f"no Meta App has the app_id '{APP_ID}'")


@pytest.mark.integration
@pytest.mark.parametrize("kind", ["customer", "internal"])
def test_the_slug_taken_by_another_kind_of_tenant_is_refused(engine, migrated, app, kind):
    _insert(migrated, "tenant", tenant_row(SLUG, kind=kind, default_handover="workbench"))

    _refused(engine, migrated, f"is {kind}, not demo")


@pytest.mark.integration
def test_the_tenant_whose_default_handover_was_changed_is_refused_without_its_channel(engine, migrated, app):
    _insert(migrated, "tenant", tenant_row(SLUG, kind="demo", default_handover="crm_inbox"))

    _refused(engine, migrated, "hands over to crm_inbox by default")


@pytest.mark.integration
def test_the_tenant_whose_default_handover_was_changed_is_refused_with_its_channel(engine, migrated, app):
    _seed(engine)
    with engine.begin() as connection:
        service.set_tenant_default_handover(connection, actor=ACTOR, slug=SLUG, default_handover="phone_app")

    _refused(engine, migrated, "hands over to phone_app by default", now=LATER)


@pytest.mark.integration
def test_the_fake_number_on_another_tenants_channel_is_refused(engine, migrated, app):
    other = _insert(migrated, "tenant", tenant_row("acuven"))
    _insert(migrated, "channel", channel_row(other, app, PNID))

    _refused(engine, migrated, "belongs to the tenant 'acuven'")


@pytest.mark.integration
def test_the_fake_number_on_another_meta_app_is_refused(engine, migrated, app):
    _seed(engine)
    _insert(migrated, "meta_app", meta_app_row(OTHER_APP_ID))

    _refused(engine, migrated, f"Meta App '{APP_ID}', not '{OTHER_APP_ID}'", app_id=OTHER_APP_ID, now=LATER)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("change", "says"),
    [
        ("handover = 'phone_app'", "handed over to phone_app"),
        ("handover = 'crm_inbox'", "handed over to crm_inbox"),
        ("assignment_enabled = 1", "assigns its conversations"),
        ("reply_scope = 'everyone'", "answers everyone"),
        ("reply_scope = 'listed'", "answers listed"),
    ],
)
def test_a_channel_someone_used_for_something_else_is_refused(engine, migrated, app, change, says):
    _seed(engine)
    _execute(migrated, f"UPDATE channel SET {change} WHERE phone_number_id = %s", (PNID,))

    _refused(engine, migrated, says, now=LATER)


# --- the industry demo


def _industry_rows(url) -> dict:
    tenant = _rows(url, "SELECT * FROM tenant WHERE slug = %s", (seed_demo.SLUG,))
    return {
        "tenant": tenant,
        "channel": _rows(url, "SELECT * FROM channel WHERE tenant_id = %s ORDER BY id", (tenant[0]["id"],)),
        "bot": _rows(url, "SELECT * FROM bot WHERE tenant_id = %s ORDER BY id", (tenant[0]["id"],)),
    }


@pytest.mark.integration
def test_the_industry_demos_channel_is_still_the_one_found(engine, migrated):
    with engine.begin() as connection:
        seed_demo.seed(
            connection, actor=ACTOR, app_id=APP_ID, app_name=APP_NAME, waba_id=DEMO_WABA_ID, display_number=DEMO_NUMBER
        )
    # The demo seed's default is the workbench now (CHAT-TASK-152); one seeded before hands over to crm_inbox.
    _execute(migrated, "UPDATE tenant SET default_handover = 'crm_inbox' WHERE slug = %s", (seed_demo.SLUG,))
    industry = _industry_rows(migrated)

    _seed(engine)

    assert _industry_rows(migrated) == industry
    assert resolve.read_demo_channel().phone_number_id == DEMO_PNID
    assert resolve.read_inbox_channel().phone_number_id == DEMO_PNID

    # No longer given through the services: written as one stored before would be.
    _execute(migrated, "UPDATE tenant SET default_handover = 'crm_inbox' WHERE slug = %s", (SLUG,))

    assert _industry_rows(migrated) == industry
    assert resolve.read_demo_channel().phone_number_id == DEMO_PNID
    assert resolve.read_inbox_channel().phone_number_id == DEMO_PNID


# --- the command


@pytest.fixture
def run(capsys, monkeypatch, caplog):
    """`main` in-process, keeping every output and log so none can be shown to carry a secret or a message."""
    outputs: list[str] = []
    # The app's own logs, every level; not SQLAlchemy's statement echo, which no one switches on.
    caplog.set_level(logging.DEBUG, logger="app")

    def run(*argv):
        code, out, err = _cli(capsys, monkeypatch, *argv)
        outputs.extend([out, err])
        return code, out, err

    yield run
    for text in [*outputs, caplog.text]:
        for secret in SECRETS:
            assert secret not in text
        assert "Traceback" not in text


@pytest.mark.integration
def test_the_command_seeds_and_says_what_it_did(migrated, app, run):
    code, out, err = run(*SEED)

    assert (code, err) == (cli.OK, ""), err
    tenant, channel, first, second = out.splitlines()
    [tenant_row_] = _rows(migrated, "SELECT * FROM tenant")
    [channel_row_] = _rows(migrated, "SELECT * FROM channel")
    conversations = _conversations(migrated)
    assert tenant.startswith(f"created tenant '{SLUG}'") and f"(id {tenant_row_['id']})" in tenant
    assert tenant.endswith("recorded in config_change")
    assert channel.startswith(f"created channel '{PNID}'") and f"(id {channel_row_['id']})" in channel
    assert channel.endswith("recorded in config_change")
    for line, row in ((first, conversations[0]), (second, conversations[1])):
        assert line.startswith(f"created conversation of '{row['customer_ref']}'") and f"(id {row['id']})" in line
        assert line.endswith("nothing recorded")
    before = _acceptance_tables(migrated)

    code, out, err = run(*SEED)

    assert (code, err) == (cli.OK, ""), err
    lines = out.splitlines()
    assert len(lines) == 4
    assert all(line.startswith("already there, left as it was: ") for line in lines[:2])
    assert all(line.startswith("already there") and "conversation of" in line for line in lines[2:])
    assert _acceptance_tables(migrated) == before


@pytest.mark.integration
def test_the_command_says_a_disabled_channel_is_left_so(migrated, app, run):
    run(*SEED)
    _execute(migrated, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (PNID,))

    code, out, err = run(*SEED)

    assert code == cli.OK
    assert out.splitlines()[1].endswith("; the channel is disabled, and is left so")


@pytest.mark.integration
def test_the_command_refuses_saying_why_and_writes_nothing(migrated, app, run):
    run(*SEED)
    _execute(migrated, "UPDATE channel SET reply_scope = 'everyone' WHERE phone_number_id = %s", (PNID,))
    before = _snapshot(migrated)

    code, out, err = run(*SEED)

    assert code == cli.FAILED
    assert out == ""
    assert err.startswith(f"{cli.PROG}: error: the channel with the phone_number_id '{PNID}' answers everyone")
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_command_refuses_a_missing_meta_app(migrated, run):
    before = _snapshot(migrated)

    code, out, err = run(*SEED)

    assert code == cli.FAILED
    assert out == "" and f"no Meta App has the app_id '{APP_ID}'" in err
    assert _snapshot(migrated) == before


@pytest.mark.integration
def test_the_command_refuses_the_production_instance(production, run):
    _insert(production, "meta_app", meta_app_row(APP_ID))
    before = _snapshot(production)

    code, out, err = run(*SEED)

    assert code == cli.FAILED
    assert out == ""
    assert err == (
        f"{cli.PROG}: error: the workbench acceptance tenant is only made in the demo instance; "
        "this database is the production instance's\n"
    )
    assert _snapshot(production) == before
