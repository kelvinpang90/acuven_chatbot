"""The assignment operator commands, and the supervisors told after an account is disabled (CHAT-TASK-072).

DESIGN_WORKBENCH.md 0.4 sections 9 and 10, R-9.1, R-9.29 and W-15's command
part. What needs no database -- the usage, the required --phone-number-id,
--actor and --reason, what each outcome and refusal prints -- are unit tests,
with the switch's two operations and the account services replaced. The flow,
and every refusal that has to leave the database as it was, are marked
integration and run against the migrated database, calling `main` in-process.
Numbers are plainly examples.
"""
import io
import json
import logging
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pymysql
import pytest

from app.tenancy import cli, db, service
from app.workbench import accounts, followup, switch
from tests.test_migrations import (
    _snapshot,
    account_row,
    channel_row,
    conversation_row,
    empty,
    group_row,
    insert,
    member_row,
    meta_app_row,
    migrate,
    raw,
    settings_row,
    tenant_row,
)

SLUG = "first-example"
ACTOR = "kelvin"
# Surrounding whitespace and all: config_change keeps the operator's words as given.
REASON = "  Ticket 72: the tenant's workbench is ready\n"
COEXISTENCE_ID = "111"
PLAIN_ID = "112"
CRM_ID = "222"
LONELY_ID = "333"
# The number channel_row gives every channel, and a customer's: neither is printed.
DISPLAY_DIGITS = "60123456789"
CUSTOMER = "60311112222"
# Stands in for a connection string; no message may carry it.
URL = "mysql://ops:demo-password@db:3306/acuven_chatbot"

REQUIRED = {"--phone-number-id": COEXISTENCE_ID, "--actor": ACTOR, "--reason": REASON}


def _argv(name, phone_number_id=COEXISTENCE_ID, *, leave_out=None, **replaced) -> list[str]:
    argv = [cli.ASSIGNMENT, name]
    values = {**REQUIRED, "--phone-number-id": phone_number_id, **replaced}
    for flag, value in values.items():
        if flag != leave_out:
            argv += [flag, value]
    return argv


def _cli(capsys, monkeypatch, *argv):
    """`main` run in-process: its exit code, standard output and standard error."""
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


@pytest.fixture
def offline(monkeypatch):
    """No database: the engine a stand-in, the instance taken as checked."""
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", URL)
    engine = MagicMock(name="engine")
    with patch.object(db, "engine_from_url", return_value=engine), patch.object(cli, "_check_instance"):
        yield engine


# --- the usage


def test_the_group_and_its_two_commands_are_there():
    commands = {command.name: command for command in cli.COMMANDS if command.group == cli.ASSIGNMENT}

    assert set(commands) == {"enable", "disable"}
    assert commands["enable"].operation is switch.enable
    assert commands["disable"].operation is switch.disable
    assert all(command.own_transactions for command in commands.values())


@pytest.mark.parametrize("argv", [[cli.ASSIGNMENT, "--help"], *[[cli.ASSIGNMENT, name, "--help"] for name in ("enable", "disable")]])
def test_help_prints_the_usage(capsys, monkeypatch, argv):
    code, out, err = _cli(capsys, monkeypatch, *argv)

    assert code == cli.OK
    assert "usage:" in out
    if len(argv) == 3:
        for flag in REQUIRED:
            assert flag in out


def _flat(text: str) -> str:
    # argparse wraps the description, at a hyphen too.
    return "".join(text.split())


def test_enables_help_says_not_before_the_workbench_and_the_template(capsys, monkeypatch):
    code, out, err = _cli(capsys, monkeypatch, cli.ASSIGNMENT, "enable", "--help")

    assert code == cli.OK
    assert _flat(cli.NOT_BEFORE_THE_WORKBENCH) in _flat(out)
    assert "(W-12,W-13)" in _flat(out)
    assert "channel-template add" in _flat(out)
    assert "switched on all the same" in _flat(out)


@pytest.mark.parametrize("name", ["enable", "disable"])
@pytest.mark.parametrize("flag", REQUIRED)
def test_the_channel_actor_and_reason_are_required_before_the_database(capsys, monkeypatch, name, flag):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(capsys, monkeypatch, *_argv(name, leave_out=flag))

    assert code == cli.USAGE_ERROR
    assert flag in err and out == ""
    engine.assert_not_called()


@pytest.mark.parametrize("name", ["enable", "disable"])
def test_the_channel_is_not_named_with_channel(capsys, monkeypatch, name):
    with patch.object(db, "engine_from_url") as engine:
        code, out, err = _cli(
            capsys, monkeypatch, cli.ASSIGNMENT, name, "--channel", COEXISTENCE_ID, "--actor", ACTOR, "--reason", REASON
        )

    assert code == cli.USAGE_ERROR
    engine.assert_not_called()


# --- what each outcome prints


def _enabled(changed=True, coexistence=False, group=9, created=False) -> switch.Enabled:
    return switch.Enabled(4, 3, changed, coexistence, group, created)


def test_switching_on_says_so_and_not_before_the_workbench(capsys, monkeypatch, offline):
    with patch.object(switch, "enable", return_value=_enabled()) as enable:
        code, out, err = _cli(capsys, monkeypatch, *_argv("enable", PLAIN_ID))

    assert (code, err) == (cli.OK, "")
    assert out.startswith(f"switched assignment on: channel {PLAIN_ID!r} (id 4); recorded in config_change")
    assert cli.NOT_BEFORE_THE_WORKBENCH in out
    assert cli.COEXISTENCE_HINT not in out
    assert "default group" not in out
    [call] = enable.call_args_list
    assert call.args == (offline,)
    assert {key: call.kwargs[key] for key in ("actor", "reason", "phone_number_id")} == {
        "actor": ACTOR, "reason": REASON, "phone_number_id": PLAIN_ID,
    }
    assert isinstance(call.kwargs["now"], datetime) and call.kwargs["now"].tzinfo is None


def test_a_coexistence_number_switched_on_gets_the_hint(capsys, monkeypatch, offline):
    with patch.object(switch, "enable", return_value=_enabled(coexistence=True)):
        code, out, err = _cli(capsys, monkeypatch, *_argv("enable"))

    assert (code, err) == (cli.OK, "")
    assert cli.COEXISTENCE_HINT in out
    for words in ("only in the workbench", "the bot stops", "no longer assigned", "no longer taken back"):
        assert words in cli.COEXISTENCE_HINT
    assert cli.NOT_BEFORE_THE_WORKBENCH in out


def test_a_default_group_made_is_said_with_adding_colleagues(capsys, monkeypatch, offline):
    with patch.object(switch, "enable", return_value=_enabled(group=12, created=True)):
        code, out, err = _cli(capsys, monkeypatch, *_argv("enable", PLAIN_ID))

    assert code == cli.OK
    assert f"created the tenant's default group {switch.DEFAULT_GROUP_NAME!r} (id 12)" in out
    assert "add colleagues to it" in out


@pytest.mark.parametrize("coexistence", [False, True])
def test_a_channel_that_assigns_already_is_said_to(capsys, monkeypatch, offline, coexistence):
    with patch.object(switch, "enable", return_value=_enabled(changed=False, coexistence=coexistence)):
        code, out, err = _cli(capsys, monkeypatch, *_argv("enable"))

    assert (code, err) == (cli.OK, "")
    assert out.startswith(f"nothing changed: channel {COEXISTENCE_ID!r} (id 4) assigns its conversations already")
    assert "nothing recorded" in out and "switched" not in out.splitlines()[0]
    assert (cli.COEXISTENCE_HINT in out) == coexistence


def test_switching_off_says_how_many_conversations_were_handled(capsys, monkeypatch, offline):
    disabled = switch.Disabled(4, 3, True, unassigned=(21, 22), ended=(23,), freed_account_ids=(5,))

    with patch.object(switch, "disable", return_value=disabled):
        code, out, err = _cli(capsys, monkeypatch, *_argv("disable"))

    assert (code, err) == (cli.OK, "")
    assert out.startswith(f"switched assignment off: channel {COEXISTENCE_ID!r} (id 4); 3 conversations handled")
    assert "2 left with the colleagues" in out and "1 whose round was ended" in out
    assert "recorded in config_change" in out


def test_a_channel_that_does_not_assign_is_said_to(capsys, monkeypatch, offline):
    with patch.object(switch, "disable", return_value=switch.Disabled(4, 3, False)):
        code, out, err = _cli(capsys, monkeypatch, *_argv("disable"))

    assert (code, err) == (cli.OK, "")
    assert out == f"nothing changed: channel {COEXISTENCE_ID!r} (id 4) does not assign its conversations already; nothing recorded\n"


def test_every_refusal_of_the_switch_has_a_hint():
    assert set(cli.SWITCH_HINTS) == set(switch.KINDS)
    for hint in cli.SWITCH_HINTS.values():
        assert hint.endswith(cli.NOTHING_WRITTEN)


@pytest.mark.parametrize("name", ["enable", "disable"])
@pytest.mark.parametrize("kind", switch.KINDS)
def test_a_refusal_goes_to_standard_error_with_what_to_do(capsys, monkeypatch, offline, name, kind):
    refused = switch.SwitchRefused(kind, "refused for the test")

    with patch.object(switch, name, side_effect=refused):
        code, out, err = _cli(capsys, monkeypatch, *_argv(name))

    assert (code, out) == (cli.FAILED, "")
    assert err == f"{cli.PROG}: error: refused for the test; {cli.SWITCH_HINTS[kind]}\n"


# --- the supervisors told after an account is disabled


def _disable_argv(username="alice") -> list[str]:
    return [cli.WORKBENCH_ACCOUNT, "disable", "--tenant", SLUG, "--actor", ACTOR, "--reason", REASON, "--username", username]


def test_conversations_taken_back_are_told_of_after_the_commit(capsys, monkeypatch, offline):
    change = accounts.AccountChange(5, True, 1, 2, (7, 8))
    order = []

    with (
        patch.object(accounts, "disable_account", side_effect=lambda *a, **k: order.append("disable") or change),
        patch.object(service, "get_tenant", return_value=SimpleNamespace(id=3)) as get_tenant,
        patch.object(followup, "notify", side_effect=lambda *a, **k: order.append("notify") or ("claim",)) as notify,
        patch.object(followup, "remind", side_effect=lambda *a, **k: order.append("remind") or ()) as remind,
    ):
        code, out, err = _cli(capsys, monkeypatch, *_disable_argv())

    assert (code, err) == (cli.OK, "")
    assert out.startswith("disabled: workbench account 'alice' (id 5)")
    assert order == ["disable", "notify", "remind"]
    assert get_tenant.call_args.args[1] == SLUG
    [call] = notify.call_args_list
    assert call.args == (offline,)
    assert (call.kwargs["tenant_id"], call.kwargs["queued_ids"]) == (3, (7, 8))
    assert isinstance(call.kwargs["now"], datetime)
    remind.assert_called_once_with(offline, ("claim",))


@pytest.mark.parametrize("change", [accounts.AccountChange(5, True, 1, 2), accounts.AccountChange(5, False)])
def test_no_conversation_taken_back_tells_no_one(capsys, monkeypatch, offline, change):
    with (
        patch.object(accounts, "disable_account", return_value=change),
        patch.object(service, "get_tenant") as get_tenant,
        patch.object(followup, "notify") as notify,
        patch.object(followup, "remind") as remind,
    ):
        code, out, err = _cli(capsys, monkeypatch, *_disable_argv())

    assert (code, err) == (cli.OK, "")
    get_tenant.assert_not_called()
    notify.assert_not_called()
    remind.assert_not_called()


@pytest.mark.parametrize("failing", ["get_tenant", "notify", "remind"])
def test_telling_the_supervisors_failing_is_only_logged(capsys, monkeypatch, offline, caplog, failing):
    change = accounts.AccountChange(5, True, 1, 2, (7,))
    leaky = RuntimeError(f"Duplicate entry '{CUSTOMER}' with {URL}")
    with (
        patch.object(accounts, "disable_account", return_value=change),
        patch.object(
            service, "get_tenant", **({"side_effect": leaky} if failing == "get_tenant" else {"return_value": SimpleNamespace(id=3)})
        ),
        patch.object(followup, "notify", **({"side_effect": leaky} if failing == "notify" else {"return_value": ()})),
        patch.object(followup, "remind", **({"side_effect": leaky} if failing == "remind" else {"return_value": ()})),
        caplog.at_level(logging.ERROR, logger=cli.__name__),
    ):
        code, out, err = _cli(capsys, monkeypatch, *_disable_argv())

    assert (code, err) == (cli.OK, "")
    assert out.startswith("disabled: workbench account 'alice' (id 5)")
    [record] = [record for record in caplog.records if record.name == cli.__name__]
    assert "RuntimeError" in record.getMessage()
    for text in (record.getMessage(), out):
        assert CUSTOMER not in text and "demo-password" not in text


# --- against the migrated database


@pytest.fixture
def migrated(mysql_url, monkeypatch):
    """The demo instance's database, migrated, with the tenants below."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    yield mysql_url


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _rows(url, sql, params=()) -> list[dict]:
    conn = raw(url)
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cursor:
            cursor.execute(sql, params)
            return list(cursor.fetchall())
    finally:
        conn.close()


@pytest.fixture
def world(migrated) -> dict:
    """Ids by name.

    The first tenant hands over to the workbench, has a coexistence channel
    and a plain one, neither assigning, a settings row with no default group,
    the sales group of 甲 (`jia`), the agent 乙 (`yiyi`) in no group, and 丁
    (`ding`), the one supervisor. One tenant hands over to the CRM inbox, and
    one has no account at all.
    """
    url = migrated
    tenant = _insert(url, "tenant", tenant_row(SLUG, default_handover="workbench"))
    app = _insert(url, "meta_app", meta_app_row())
    coexistence = _insert(url, "channel", channel_row(tenant, app, COEXISTENCE_ID, coexistence=1))
    plain = _insert(url, "channel", channel_row(tenant, app, PLAIN_ID))
    sales = _insert(url, "agent_group", group_row(tenant, "Sales"))
    _insert(url, "assignment_settings", settings_row(tenant))
    jia = _insert(url, "workbench_account", account_row(tenant, "jia"))
    # A username is at least 3 characters, as the command checks it.
    yi = _insert(url, "workbench_account", account_row(tenant, "yiyi"))
    ding = _insert(url, "workbench_account", account_row(tenant, "ding", role="supervisor"))
    _insert(url, "agent_group_member", member_row(sales, jia))

    crm = _insert(url, "tenant", tenant_row("crm-example", default_handover="crm_inbox"))
    _insert(url, "channel", channel_row(crm, app, CRM_ID))
    _insert(url, "assignment_settings", settings_row(crm))
    _insert(url, "workbench_account", account_row(crm, "boss", role="supervisor"))

    lonely = _insert(url, "tenant", tenant_row("lonely-example", default_handover="workbench"))
    _insert(url, "channel", channel_row(lonely, app, LONELY_ID))
    return {
        "url": url, "tenant": tenant, "coexistence": coexistence, "plain": plain, "sales": sales,
        "jia": jia, "yi": yi, "ding": ding,
    }


@pytest.fixture
def run(capsys, monkeypatch):
    """A command run in-process; every output is kept, to show none carries a number or a traceback."""
    outputs: list[str] = []

    def run(*argv):
        code, out, err = _cli(capsys, monkeypatch, *argv)
        outputs.extend([out, err])
        return code, out, err

    yield run
    for text in outputs:
        assert DISPLAY_DIGITS not in text and CUSTOMER not in text
        assert "Traceback" not in text


def _channel(url, channel_id) -> dict:
    [row] = _rows(url, "SELECT * FROM channel WHERE id = %s", (channel_id,))
    return row


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


@pytest.mark.integration
def test_switching_on_and_off_is_recorded_with_the_actor_and_reason(world, run):
    url = world["url"]

    code, out, err = run(*_argv("enable"))
    assert (code, err) == (cli.OK, ""), err
    assert out.startswith(f"switched assignment on: channel {COEXISTENCE_ID!r} (id {world['coexistence']})")
    assert cli.COEXISTENCE_HINT in out and cli.NOT_BEFORE_THE_WORKBENCH in out
    [group] = _rows(url, "SELECT * FROM agent_group WHERE tenant_id = %s AND name = %s", (world["tenant"], switch.DEFAULT_GROUP_NAME))
    assert f"created the tenant's default group {switch.DEFAULT_GROUP_NAME!r} (id {group['id']})" in out
    assert _channel(url, world["coexistence"])["assignment_enabled"] == 1

    code, out, err = run(*_argv("enable"))
    assert (code, err) == (cli.OK, "")
    assert out.startswith("nothing changed") and "default group" not in out

    # Not a coexistence number: no hint; the default group is there now.
    code, out, err = run(*_argv("enable", PLAIN_ID))
    assert (code, err) == (cli.OK, "")
    assert out.startswith("switched assignment on") and cli.NOT_BEFORE_THE_WORKBENCH in out
    assert cli.COEXISTENCE_HINT not in out and "default group" not in out

    code, out, err = run(*_argv("disable"))
    assert (code, err) == (cli.OK, "")
    assert out.startswith(f"switched assignment off: channel {COEXISTENCE_ID!r} (id {world['coexistence']}); 0 conversations handled")
    assert _channel(url, world["coexistence"])["assignment_enabled"] == 0

    code, out, err = run(*_argv("disable"))
    assert (code, err) == (cli.OK, "")
    assert out.startswith("nothing changed") and "does not assign" in out

    records = _records(url)
    assert [(row["action"], row["target_type"], row["target_id"]) for row in records] == [
        ("channel.assignment_enable", "channel", world["coexistence"]),
        ("channel.assignment_enable", "channel", world["plain"]),
        ("channel.assignment_disable", "channel", world["coexistence"]),
    ]
    for row in records:
        assert (row["actor"], row["tenant_id"]) == (ACTOR, world["tenant"])
        # The reason as given, surrounding whitespace and all.
        assert row["changes"]["reason"] == REASON
    assert records[0]["changes"]["assignment_enabled"] == {"from": False, "to": True}
    assert records[0]["changes"]["default_group_id"] == {"from": None, "to": group["id"]}
    assert records[0]["changes"]["default_group_created"] is True
    assert records[2]["changes"] == {"assignment_enabled": {"from": True, "to": False}, "reason": REASON}


@pytest.mark.integration
@pytest.mark.parametrize("name", ["enable", "disable"])
def test_a_missing_channel_actor_or_reason_changes_nothing(world, run, name):
    before = _snapshot(world["url"])

    for flag in REQUIRED:
        code, out, err = run(*_argv(name, leave_out=flag))
        assert code == cli.USAGE_ERROR, flag
        assert flag in err and out == ""

    assert _snapshot(world["url"]) == before


@pytest.mark.integration
@pytest.mark.parametrize(
    ("argv", "says", "hint"),
    [
        (_argv("enable", "999"), "no channel has the phone_number_id '999'", switch.CHANNEL_NOT_FOUND),
        (_argv("disable", "999"), "no channel has the phone_number_id '999'", switch.CHANNEL_NOT_FOUND),
        (_argv("enable", "not-a-number"), "phone_number_id", switch.INVALID_CHANNEL),
        (_argv("enable", CRM_ID), "handed over to crm_inbox", switch.NOT_WORKBENCH),
        (_argv("enable", LONELY_ID), "no enabled supervisor", switch.NO_SUPERVISOR),
        (_argv("enable", **{"--actor": " "}), "actor", switch.INVALID_ACTOR),
        (_argv("enable", **{"--reason": " "}), "reason", switch.INVALID_REASON),
        (_argv("disable", **{"--reason": " "}), "reason", switch.INVALID_REASON),
    ],
)
def test_a_refusal_is_on_standard_error_with_what_to_do_and_changes_nothing(world, run, argv, says, hint):
    before = _snapshot(world["url"])

    code, out, err = run(*argv)

    assert (code, out) == (cli.FAILED, "")
    assert says in err and cli.SWITCH_HINTS[hint] in err
    assert _snapshot(world["url"]) == before


def _held(world, account) -> int:
    """`account` has it, in the sales group, on the coexistence channel, and has replied in it this round."""
    since = datetime.now().replace(microsecond=0) - timedelta(minutes=5)
    row = conversation_row(
        world["tenant"],
        world["coexistence"],
        CUSTOMER,
        state="human",
        via="customer",
        since=since,
        last_human_at=since,
        expires_at=since + timedelta(hours=24),
        round_no=1,
        round_origin="customer",
        group_id=world["sales"],
        assignee_id=account,
        assigned_at=since,
        round_last_replier_id=account,
        updated_at=since,
    )
    return _insert(world["url"], "customer_conversation", row)


def _queue_notices(url) -> list[tuple]:
    rows = _rows(
        url,
        "SELECT account_id, customer_conversation_id, group_id FROM workbench_notice WHERE kind = 'queue_waiting' ORDER BY id",
    )
    return [(row["account_id"], row["customer_conversation_id"], row["group_id"]) for row in rows]


@pytest.mark.integration
def test_a_disabled_accounts_conversation_in_an_empty_queue_is_told_to_the_supervisor(world, run):
    url = world["url"]
    assert run(*_argv("enable"))[0] == cli.OK
    conversation = _held(world, world["jia"])

    code, out, err = run(*_disable_argv("jia"))

    assert (code, err) == (cli.OK, ""), err
    assert out.startswith("disabled: workbench account 'jia'")
    # No one else in the sales group: it waits in its queue, and 丁 is told.
    [row] = _rows(url, "SELECT assignee_id, queued_at, group_id FROM customer_conversation WHERE id = %s", (conversation,))
    assert row["assignee_id"] is None and row["queued_at"] is not None and row["group_id"] == world["sales"]
    assert _queue_notices(url) == [(world["ding"], conversation, world["sales"])]

    # An account with no conversation in its hands: no one is told of a queue.
    code, out, err = run(*_disable_argv("yiyi"))
    assert (code, err) == (cli.OK, "")
    assert _queue_notices(url) == [(world["ding"], conversation, world["sales"])]


@pytest.mark.integration
def test_telling_the_supervisors_failing_leaves_the_account_disabled_and_the_command_done(world, run):
    url = world["url"]
    assert run(*_argv("enable"))[0] == cli.OK
    conversation = _held(world, world["jia"])

    with patch.object(followup, "notify", side_effect=RuntimeError("the notices failed")):
        code, out, err = run(*_disable_argv("jia"))

    assert (code, err) == (cli.OK, "")
    assert out.startswith("disabled: workbench account 'jia'")
    [account] = _rows(url, "SELECT disabled_at FROM workbench_account WHERE id = %s", (world["jia"],))
    assert account["disabled_at"] is not None
    [row] = _rows(url, "SELECT assignee_id, queued_at FROM customer_conversation WHERE id = %s", (conversation,))
    assert row["assignee_id"] is None and row["queued_at"] is not None
    assert _queue_notices(url) == []
