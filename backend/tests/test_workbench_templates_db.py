"""Registering and disabling a channel's templates, against a database (CHAT-TASK-073).

DESIGN_WORKBENCH.md 0.4 sections 5.12, 9 and 10, D-16 and W-15's template
part. Every test here is marked `integration` and starts from an empty
database migrated to head, with a tenant written straight in: its default
handover the CRM inbox, a WhatsApp channel that does not assign, and a second
one; a second tenant has a channel of its own. The operations are called in a
transaction of the test's, as the command calls them; the commands are run
in-process through `main`. Names, numbers and bodies are plainly examples.

The integration tests run in CI's integration job (see conftest's `mysql_url`).
"""
import io
import json
import sys
import threading
from dataclasses import dataclass

import pymysql
import pytest

from app.tenancy import cli
from app.tenancy import db as tenancy_db
from app.workbench import notices_whatsapp, templates
from tests.test_migrations import channel_row, empty, insert, meta_app_row, migrate, raw, tenant_row

pytestmark = pytest.mark.integration

ACTOR = "kelvin"
OTHER_ACTOR = "wenkai"
REASON = "approved by Meta on 16 December"
NUMBER_ID = "111"
SECOND_ID = "112"
OTHER_ID = "222"
QUEUE_BODY = "「{{1}}」有新的对话在排队，请到工作台查看。请勿回复此消息。"
TIMEOUT_BODY = "「{{1}}」有对话超时未回复，已被系统收回，请到工作台查看。请勿回复此消息。"
AGENT_BODY = "Hello {{1}}, about your order {{2}}: please reply to this message, {{1}}."
# How long a thread is watched to be waiting on a lock before it is let go.
WAIT = 1.0


@pytest.fixture
def database(mysql_url, monkeypatch):
    """The url of an empty database migrated to head; CHATBOT_ENV and MYSQL_URL point at it for the commands."""
    empty(mysql_url)
    migrate(monkeypatch, mysql_url, "demo")
    monkeypatch.setenv("CHATBOT_ENV", "demo")
    monkeypatch.setenv("MYSQL_URL", mysql_url)
    return mysql_url


@pytest.fixture
def engine(database):
    """An engine of the test's own, without the runtime engine's read timeout: a test waits on locks."""
    engine = tenancy_db.engine_from_url(database, feature="the template tests")
    yield engine
    engine.dispose()


def _insert(url, table, values) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, values)
    finally:
        conn.close()


def _execute(url, sql, params=()) -> None:
    conn = raw(url)
    try:
        with conn.cursor() as cursor:
            cursor.execute(sql, params)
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


def _records(url) -> list[dict]:
    rows = _rows(url, "SELECT * FROM config_change ORDER BY id")
    for row in rows:
        row["changes"] = json.loads(row["changes"])
    return rows


def _everything(url) -> dict:
    return {
        table: _rows(url, f"SELECT * FROM {table} ORDER BY id")
        for table in ("tenant", "channel", "channel_template", "config_change")
    }


def _templates(url) -> list[dict]:
    return _rows(
        url,
        "SELECT id, channel_id, purpose, name, language, body, slot_count, status FROM channel_template ORDER BY id",
    )


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    channel: int
    second: int
    other_tenant: int
    other_channel: int


@pytest.fixture
def world(database) -> World:
    url = database
    # Handed over to the CRM inbox, and not assigning: a template is registered all the same.
    tenant = _insert(url, "tenant", tenant_row("first-example"))
    app = _insert(url, "meta_app", meta_app_row())
    channel = _insert(url, "channel", channel_row(tenant, app, NUMBER_ID))
    second = _insert(url, "channel", channel_row(tenant, app, SECOND_ID))
    other_tenant = _insert(url, "tenant", tenant_row("other-example"))
    other_channel = _insert(url, "channel", channel_row(other_tenant, app, OTHER_ID))
    return World(url, tenant, channel, second, other_tenant, other_channel)


def _add(engine, name="queue_waiting", purpose="queue_reminder", body=QUEUE_BODY, *, language="zh_CN",
         phone_number_id=NUMBER_ID, actor=ACTOR):
    with engine.begin() as connection:
        return templates.add(
            connection,
            actor=actor,
            reason=REASON,
            phone_number_id=phone_number_id,
            purpose=purpose,
            name=name,
            language=language,
            body=body,
        )


def _disable(engine, name="queue_waiting", language="zh_CN", phone_number_id=NUMBER_ID):
    with engine.begin() as connection:
        return templates.disable(
            connection, actor=ACTOR, reason=REASON, phone_number_id=phone_number_id, name=name, language=language
        )


def _read_as_the_reminders_do(engine, channel_id, purpose):
    """What CHAT-TASK-060 reads to send a reminder: the channel's active template of the purpose."""
    with engine.connect() as connection:
        return connection.execute(notices_whatsapp._TEMPLATE, {"channel_id": channel_id, "purpose": purpose}).first()


def _what(record: dict) -> dict:
    return {key: record[key] for key in ("tenant_id", "actor", "action", "target_type", "target_id", "changes")}


# -- registering ---------------------------------------------------------------------------


def test_each_purpose_is_registered_and_recorded_once_without_its_body(world, engine):
    queue = _add(engine)
    timeout = _add(engine, "reply_timeout", "timeout_reminder", TIMEOUT_BODY)
    agent = _add(engine, "order_followup", "agent_reply", AGENT_BODY, language="en")

    assert [result.outcome for result in (queue, timeout, agent)] == [templates.CREATED] * 3
    assert [result.slot_count for result in (queue, timeout, agent)] == [1, 1, 2]
    assert _templates(world.url) == [
        {"id": queue.template_id, "channel_id": world.channel, "purpose": "queue_reminder", "name": "queue_waiting",
         "language": "zh_CN", "body": QUEUE_BODY, "slot_count": 1, "status": "active"},
        {"id": timeout.template_id, "channel_id": world.channel, "purpose": "timeout_reminder", "name": "reply_timeout",
         "language": "zh_CN", "body": TIMEOUT_BODY, "slot_count": 1, "status": "active"},
        {"id": agent.template_id, "channel_id": world.channel, "purpose": "agent_reply", "name": "order_followup",
         "language": "en", "body": AGENT_BODY, "slot_count": 2, "status": "active"},
    ]
    records = _records(world.url)
    assert [_what(record) for record in records] == [
        {
            "tenant_id": world.tenant,
            "actor": ACTOR,
            "action": "channel_template.add",
            "target_type": "channel_template",
            "target_id": result.template_id,
            "changes": {
                "channel_id": world.channel,
                "purpose": purpose,
                "name": name,
                "language": language,
                "slot_count": slots,
                "status": {"from": None, "to": "active"},
                "reason": REASON,
            },
        }
        for result, purpose, name, language, slots in (
            (queue, "queue_reminder", "queue_waiting", "zh_CN", 1),
            (timeout, "timeout_reminder", "reply_timeout", "zh_CN", 1),
            (agent, "agent_reply", "order_followup", "en", 2),
        )
    ]
    for record in records:
        assert record["created_at"] is not None
        assert "body" not in record["changes"]
        for body in (QUEUE_BODY, TIMEOUT_BODY, AGENT_BODY):
            assert body not in json.dumps(record["changes"], ensure_ascii=False)


def test_the_reminders_read_what_is_registered_and_not_once_it_is_disabled(world, engine):
    queue = _add(engine)
    timeout = _add(engine, "reply_timeout", "timeout_reminder", TIMEOUT_BODY)

    for purpose, added, name in (("queue_reminder", queue, "queue_waiting"), ("timeout_reminder", timeout, "reply_timeout")):
        found = _read_as_the_reminders_do(engine, world.channel, purpose)
        assert (found.id, found.name, found.language, found.slot_count) == (
            added.template_id, name, "zh_CN", notices_whatsapp.SLOTS
        )
        # Only the channel registered on.
        assert _read_as_the_reminders_do(engine, world.second, purpose) is None

    disabled = _disable(engine)

    assert disabled == templates.Disabled(queue.template_id, world.channel, world.tenant, True, "queue_reminder")
    assert _read_as_the_reminders_do(engine, world.channel, "queue_reminder") is None
    assert _read_as_the_reminders_do(engine, world.channel, "timeout_reminder").id == timeout.template_id
    # The row is kept.
    assert [row["status"] for row in _templates(world.url)] == ["disabled", "active"]


def test_the_body_is_kept_tidied(world, engine):
    _add(engine, body="﻿  " + QUEUE_BODY.replace("。", "。\r\n", 1) + "\r\n\r\n")

    [row] = _templates(world.url)
    assert row["body"] == QUEUE_BODY.replace("。", "。\n", 1)


def test_a_disabled_channel_and_one_not_assigning_take_templates(world, engine):
    _execute(world.url, "UPDATE channel SET status = 'disabled' WHERE id = %s", (world.channel,))

    assert _add(engine).changed


def test_many_agent_replies_and_one_reminder_of_each_per_channel(world, engine):
    for n in range(3):
        _add(engine, f"agent_{n}", "agent_reply", AGENT_BODY, language="en")
    _add(engine)
    # The same name and language on another channel, and another tenant's, are theirs.
    _add(engine, phone_number_id=SECOND_ID)
    _add(engine, phone_number_id=OTHER_ID)

    assert len(_templates(world.url)) == 6


# -- registering again ---------------------------------------------------------------------


def test_registered_again_while_active_and_the_same_changes_nothing(world, engine):
    added = _add(engine)
    before = _everything(world.url)

    again = _add(engine, body=f"\n{QUEUE_BODY}\r\n", actor=OTHER_ACTOR)

    assert again == templates.Added(added.template_id, world.channel, world.tenant, templates.UNCHANGED, 1)
    assert not again.changed
    assert _everything(world.url) == before


def test_registered_again_while_disabled_and_the_same_enables_it(world, engine):
    added = _add(engine)
    _disable(engine)

    again = _add(engine)

    assert again == templates.Added(added.template_id, world.channel, world.tenant, templates.ENABLED, 1)
    assert [row["status"] for row in _templates(world.url)] == ["active"]
    assert _read_as_the_reminders_do(engine, world.channel, "queue_reminder").id == added.template_id
    assert [(record["action"], record["changes"]["status"]) for record in _records(world.url)] == [
        ("channel_template.add", {"from": None, "to": "active"}),
        ("channel_template.disable", {"from": "active", "to": "disabled"}),
        ("channel_template.enable", {"from": "disabled", "to": "active"}),
    ]


@pytest.mark.parametrize("status", ["active", "disabled"])
@pytest.mark.parametrize(
    ("purpose", "body", "differs"),
    [
        ("timeout_reminder", QUEUE_BODY, "purpose"),
        ("agent_reply", QUEUE_BODY, "purpose"),
        ("queue_reminder", QUEUE_BODY.replace("请勿", "不要"), "body"),
    ],
)
def test_registered_again_with_another_purpose_or_body_is_refused(world, engine, status, purpose, body, differs):
    _add(engine)
    if status == "disabled":
        _disable(engine)
    before = _everything(world.url)

    with pytest.raises(templates.TemplateRefused, match=f"another {differs}") as refused:
        _add(engine, purpose=purpose, body=body)

    assert refused.value.kind == templates.REGISTERED_OTHERWISE
    assert "new name" in str(refused.value)
    assert _everything(world.url) == before


@pytest.mark.parametrize(("purpose", "body"), [("queue_reminder", QUEUE_BODY), ("timeout_reminder", TIMEOUT_BODY)])
def test_a_second_active_reminder_is_refused_naming_the_one_there(world, engine, purpose, body):
    _add(engine, "reminder_old", purpose, body)
    before = _everything(world.url)

    for name, language in (("reminder_new", "zh_CN"), ("reminder_old", "en")):
        with pytest.raises(templates.TemplateRefused, match="'reminder_old' in zh_CN") as refused:
            _add(engine, name, purpose, body, language=language)
        assert refused.value.kind == templates.REMINDER_TAKEN
        assert "disable that one first" in str(refused.value)
    assert _everything(world.url) == before

    _disable(engine, "reminder_old")
    new = _add(engine, "reminder_new", purpose, body)

    assert new.outcome == templates.CREATED
    assert _read_as_the_reminders_do(engine, world.channel, purpose).id == new.template_id
    # The old one cannot be enabled again while the new one is active.
    with pytest.raises(templates.TemplateRefused, match="'reminder_new' in zh_CN") as refused:
        _add(engine, "reminder_old", purpose, body)
    assert refused.value.kind == templates.REMINDER_TAKEN


def test_two_registering_the_same_reminder_at_once_leave_one_active_and_tell_the_other(world, engine):
    results, errors = {}, {}

    def run(name):
        try:
            results[name] = _add(engine, name)
        except Exception as error:  # judged by the test
            errors[name] = error

    with engine.connect() as connection:
        transaction = connection.begin()
        connection.exec_driver_sql(f"SELECT id FROM tenant WHERE id = {world.tenant} FOR UPDATE")
        threads = [threading.Thread(target=run, args=(name,)) for name in ("queue_first", "queue_second")]
        for thread in threads:
            thread.start()
        threads[0].join(WAIT)
        # Both wait on the tenant's row, as a channel's write does.
        assert all(thread.is_alive() for thread in threads) and not results and not errors
        transaction.commit()
        for thread in threads:
            thread.join(30)

    assert not any(thread.is_alive() for thread in threads)
    [(won, added)] = results.items()
    [(lost, error)] = errors.items()
    assert added.outcome == templates.CREATED
    assert isinstance(error, templates.TemplateRefused) and error.kind == templates.REMINDER_TAKEN
    assert f"{won!r} in zh_CN" in str(error) and lost != won
    [row] = _templates(world.url)
    assert (row["name"], row["status"]) == (won, "active")
    assert len(_records(world.url)) == 1


# -- refused, with nothing written ---------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "kind"),
    [
        ({"phone_number_id": "3000000009"}, templates.CHANNEL_NOT_FOUND),
        ({"body": "Hello {{2}}"}, templates.INVALID_BODY),
        ({"body": "Hello {{0}}"}, templates.INVALID_BODY),
        ({"body": "Hello {{ 1 }}"}, templates.INVALID_BODY),
        ({"body": "Hello {{name}}"}, templates.INVALID_BODY),
        ({"body": "Hello {{1}} }}"}, templates.INVALID_BODY),
        ({"body": "Hello {{{1}}}"}, templates.INVALID_BODY),
        ({"body": "  \r\n"}, templates.INVALID_BODY),
        ({"body": "排" * 1025}, templates.INVALID_BODY),
        ({"body": "{{1}} {{2}}"}, templates.INVALID_SLOTS),
        ({"body": "No group."}, templates.INVALID_SLOTS),
        ({"name": "Queue-Waiting"}, templates.INVALID_NAME),
        ({"language": "zh-CN"}, templates.INVALID_LANGUAGE),
    ],
)
def test_a_wrong_value_is_refused_with_nothing_written(world, engine, overrides, kind):
    _add(engine, "agent_there", "agent_reply", AGENT_BODY, language="en")
    before = _everything(world.url)

    with pytest.raises(templates.TemplateRefused) as refused:
        _add(engine, **overrides)

    assert refused.value.kind == kind
    assert _everything(world.url) == before


def test_disabling_one_not_there_is_refused_and_one_disabled_already_is_said(world, engine):
    added = _add(engine)
    before = _everything(world.url)

    for name, language, phone_number_id in (
        ("queue_missing", "zh_CN", NUMBER_ID),
        ("queue_waiting", "en", NUMBER_ID),
        ("queue_waiting", "zh_CN", SECOND_ID),
    ):
        with pytest.raises(templates.TemplateRefused) as refused:
            _disable(engine, name, language, phone_number_id)
        assert refused.value.kind == templates.TEMPLATE_NOT_FOUND
    with pytest.raises(templates.TemplateRefused) as refused:
        _disable(engine, phone_number_id="3000000009")
    assert refused.value.kind == templates.CHANNEL_NOT_FOUND
    assert _everything(world.url) == before

    _disable(engine)
    before = _everything(world.url)

    again = _disable(engine)

    assert again == templates.Disabled(added.template_id, world.channel, world.tenant, False, "queue_reminder")
    assert _everything(world.url) == before


# -- the commands --------------------------------------------------------------------------


def _cli(capsys, monkeypatch, *argv):
    capsys.readouterr()
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    assert "Traceback" not in out + err
    return code, out, err


def _body_file(tmp_path, text, name="body.txt", encoding="utf-8"):
    path = tmp_path / name
    path.write_bytes(text.encode(encoding))
    return str(path)


ADD = ("channel-template", "add", "--actor", ACTOR, "--reason", REASON, "--phone-number-id", NUMBER_ID)


def test_the_commands_register_say_and_disable(world, engine, capsys, monkeypatch, tmp_path):
    body = _body_file(tmp_path, "﻿" + QUEUE_BODY + "\r\n")
    add = (*ADD, "--purpose", "queue_reminder", "--name", "queue_waiting", "--language", "zh_CN", "--body-file", body)

    code, out, err = _cli(capsys, monkeypatch, *add)
    assert (code, err) == (cli.OK, ""), err
    assert out.startswith("registered template 'queue_waiting' in zh_CN of channel '111'")
    assert "queue_reminder, 1 parameters; recorded in config_change" in out
    [row] = _templates(world.url)
    assert (row["body"], row["status"]) == (QUEUE_BODY, "active")

    code, out, err = _cli(capsys, monkeypatch, *add)
    assert (code, err) == (cli.OK, "")
    assert out.startswith("nothing changed:") and "nothing recorded" in out

    disable = (
        "channel-template", "disable", "--actor", ACTOR, "--reason", REASON, "--phone-number-id", NUMBER_ID,
        "--name", "queue_waiting", "--language", "zh_CN",
    )
    code, out, err = _cli(capsys, monkeypatch, *disable)
    assert (code, err) == (cli.OK, "")
    assert out.startswith("disabled template 'queue_waiting'")

    code, out, err = _cli(capsys, monkeypatch, *disable)
    assert (code, err) == (cli.OK, "")
    assert "disabled already; nothing recorded" in out

    code, out, err = _cli(capsys, monkeypatch, *add)
    assert (code, err) == (cli.OK, "")
    assert out.startswith("enabled again template 'queue_waiting'")

    assert [(record["actor"], record["action"]) for record in _records(world.url)] == [
        (ACTOR, "channel_template.add"),
        (ACTOR, "channel_template.disable"),
        (ACTOR, "channel_template.enable"),
    ]
    for record in _records(world.url):
        assert record["changes"]["reason"] == REASON
        assert QUEUE_BODY not in json.dumps(record["changes"], ensure_ascii=False)


@pytest.mark.parametrize(
    ("body", "file", "says"),
    [
        (None, "missing.txt", "does not exist"),
        ("排队 {{1}}".encode("gb18030"), "gbk.txt", "not UTF-8"),
        (b"\xef\xbb\xbf \r\n", "empty.txt", "empty"),
        ("「{{2}}」排队".encode(), "skipped.txt", "skip {{1}}"),
        ("「{{01}}」排队".encode(), "zero.txt", "leading 0"),
        ("「{{1}}」{{2}}".encode(), "two.txt", "exactly 1 parameter"),
        (("排" * 1025).encode(), "long.txt", "at most 1024"),
    ],
)
def test_a_refused_command_exits_1_says_why_and_writes_nothing(world, capsys, monkeypatch, tmp_path, body, file, says):
    path = tmp_path / file
    if body is not None:
        path.write_bytes(body)
    before = _everything(world.url)

    code, out, err = _cli(
        capsys, monkeypatch, *ADD, "--purpose", "queue_reminder", "--name", "queue_waiting", "--language", "zh_CN",
        "--body-file", str(path),
    )

    assert (code, out) == (cli.FAILED, "")
    assert says in err
    assert _everything(world.url) == before


def test_a_second_reminder_by_command_names_the_one_there_and_how_to_disable_it(world, engine, capsys, monkeypatch, tmp_path):
    _add(engine)
    before = _everything(world.url)

    code, out, err = _cli(
        capsys, monkeypatch, *ADD, "--purpose", "queue_reminder", "--name", "queue_waiting_v2", "--language", "zh_CN",
        "--body-file", _body_file(tmp_path, QUEUE_BODY),
    )

    assert code == cli.FAILED
    assert "'queue_waiting' in zh_CN" in err and "channel-template disable" in err
    assert _everything(world.url) == before


def test_another_body_by_command_says_to_submit_it_under_a_new_name(world, engine, capsys, monkeypatch, tmp_path):
    _add(engine)
    before = _everything(world.url)

    code, out, err = _cli(
        capsys, monkeypatch, *ADD, "--purpose", "queue_reminder", "--name", "queue_waiting", "--language", "zh_CN",
        "--body-file", _body_file(tmp_path, QUEUE_BODY + "谢谢。"),
    )

    assert code == cli.FAILED
    assert "another body" in err and "new name" in err
    assert _everything(world.url) == before
