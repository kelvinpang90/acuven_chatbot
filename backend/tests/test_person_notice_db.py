"""Claiming the notice that a customer waits, against a real MySQL (DESIGN_WAITING_NOTICE.md).

One channel answered from the phone app, with two numbers to tell and a
template registered. Rounds are begun and answered through the conversation
store, as the app does. Numbers are plainly examples.

Runs in CI's integration job (see conftest's `mysql_url`).
"""
import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app.config import settings
from app.conversations import rules, store
from app.services import handover, person_notice, whatsapp
from app.services.person_notice import Notice
from app.tenancy import cli, resolve, service
from app.tenancy import db as tenancy_db
from app.tenancy.resolve import ResolvedChannel
from tests.test_audit_tenant_migration import _execute, _select
from tests.test_migrations import _snapshot, at_head, channel_row, insert, meta_app_row, raw, template_row, tenant_row

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 26, 10, 0, 0, 123000)
MINUTE = timedelta(minutes=1)
DAY = 86400.0
FIRST, SECOND, THIRD = "60100001111", "60100002222", "60100003333"
HIDDEN = "MY.4444555566"
TELL = ("60120000001", "60120000002")
NUMBER_ID, OTHER_ID = "100000000000001", "100000000000002"
LOGGER = person_notice.logger.name


@dataclass(frozen=True)
class World:
    url: str
    tenant: int
    app: int
    channel: ResolvedChannel
    engine: sa.engine.Engine

    def set_channel(self, **columns) -> None:
        for column, value in columns.items():
            written = "NULL" if value is None else f"'{value}'"
            _execute(self.url, f"UPDATE channel SET {column} = {written} WHERE id = {self.channel.id}")

    def noticed(self, customer: str) -> datetime | None:
        [(at,)] = _select(
            self.url, "SELECT person_noticed_at FROM customer_conversation WHERE customer_ref = %s", (customer,)
        )
        return at


def _insert(url, table, row) -> int:
    conn = raw(url)
    try:
        return insert(conn, table, row)
    finally:
        conn.close()


def _resolved(channel_id: int, tenant_id: int, phone_number_id: str) -> ResolvedChannel:
    return ResolvedChannel(
        id=channel_id,
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=tenant_id,
        tenant_slug="first-example",
        tenant_status="active",
        app_id="1000000001",
        business_token="not-a-real-token",
        app_secret="not-a-real-secret",
    )


def _waiting_template(channel_id: int, **overrides) -> dict:
    row = {"body": "Number ending in {{1}}. Waiting: {{2}}.", "slot_count": 2, **overrides}
    return template_row(channel_id, "customer_waiting", "person_waiting", **row)


@pytest.fixture
def world(mysql_url, monkeypatch):
    at_head(monkeypatch, mysql_url, "demo")
    tenant = _insert(mysql_url, "tenant", tenant_row("first-example", default_handover="phone_app"))
    app = _insert(mysql_url, "meta_app", meta_app_row())
    channel = _insert(
        mysql_url, "channel", channel_row(tenant, app, NUMBER_ID, admin_numbers=json.dumps(TELL), coexistence=1)
    )
    _insert(mysql_url, "channel_template", _waiting_template(channel))
    with patch.object(settings, "mysql_url", mysql_url):
        yield World(mysql_url, tenant, app, _resolved(channel, tenant, NUMBER_ID), tenancy_db.runtime_engine())


def _ask(world, customer: str, at: datetime, *, idle: float = DAY, channel=None) -> None:
    store.change(
        channel or world.channel, customer, partial(rules.request, via="customer", idle_seconds=idle), at
    )


def _answer(world, customer: str, at: datetime) -> None:
    """A colleague's reply from the phone."""
    store.change(world.channel, customer, partial(rules.act, via="phone_app", idle_seconds=DAY), at)


def _claimed(world, at: datetime) -> list[tuple[str, int]]:
    """What is claimed at `at`: each notice's last four digits and how many it says wait."""
    return [(notice.ending, notice.waiting) for notice in person_notice.claim(world.engine, at)]


# -- one customer -------------------------------------------------------------------------------


def test_a_customer_who_asked_is_told_of_once(world):
    _ask(world, FIRST, NOW)
    [before] = _select(world.url, "SELECT updated_at, state, since, expires_at FROM customer_conversation")

    notices = person_notice.claim(world.engine, NOW + timedelta(seconds=5, microseconds=999))

    assert notices == (Notice(world.channel.id, NUMBER_ID, "customer_waiting", "en", 1, "1111", TELL),)
    # Cut to the millisecond, and nothing else of the row changed.
    assert world.noticed(FIRST) == NOW + timedelta(seconds=5)
    assert _select(world.url, "SELECT updated_at, state, since, expires_at FROM customer_conversation") == [before]
    assert _claimed(world, NOW + timedelta(seconds=10)) == []


def test_once_more_after_half_an_hour_and_then_never(world):
    _ask(world, FIRST, NOW)
    assert _claimed(world, NOW) == [("1111", 1)]
    assert _claimed(world, NOW + 30 * MINUTE - timedelta(milliseconds=1)) == []

    assert _claimed(world, NOW + 30 * MINUTE) == [("1111", 1)]

    for minutes in (36, 61, 300):
        assert _claimed(world, NOW + minutes * MINUTE) == []


def test_one_a_colleague_answered_is_not_told_of(world):
    _ask(world, FIRST, NOW)
    _answer(world, FIRST, NOW + timedelta(seconds=2))
    assert _claimed(world, NOW + timedelta(seconds=5)) == []
    assert world.noticed(FIRST) is None

    _ask(world, SECOND, NOW)
    assert _claimed(world, NOW + timedelta(seconds=5)) == [("2222", 1)]
    _answer(world, SECOND, NOW + 10 * MINUTE)
    assert _claimed(world, NOW + 30 * MINUTE) == []


def test_a_round_that_ended_or_ran_out_is_not_told_of(world):
    _ask(world, FIRST, NOW)
    store.change(world.channel, FIRST, rules.end, NOW + timedelta(seconds=1))
    _ask(world, SECOND, NOW, idle=60.0)

    assert _claimed(world, NOW + MINUTE) == []


def test_a_customer_with_the_ai_again_who_asks_again_is_told_of_again(world):
    _ask(world, FIRST, NOW)
    assert _claimed(world, NOW) == [("1111", 1)]
    store.change(world.channel, FIRST, rules.end, NOW + MINUTE)
    _ask(world, FIRST, NOW + 6 * MINUTE)

    assert _claimed(world, NOW + 6 * MINUTE) == [("1111", 1)]
    # Its second is counted from the new round.
    assert _claimed(world, NOW + 30 * MINUTE) == []
    assert _claimed(world, NOW + 36 * MINUTE) == [("1111", 1)]


def test_a_customer_known_by_a_user_id_has_no_digits_given(world):
    _ask(world, HIDDEN, NOW)

    assert _claimed(world, NOW) == [(person_notice.NO_NUMBER, 1)]


# -- several, and the five minutes -----------------------------------------------------------------


def test_those_who_asked_together_go_in_one_naming_the_latest(world):
    _ask(world, SECOND, NOW + timedelta(seconds=1))
    _ask(world, FIRST, NOW + timedelta(seconds=2))
    _ask(world, THIRD, NOW)

    assert _claimed(world, NOW + timedelta(seconds=5)) == [("1111", 3)]
    assert {world.noticed(customer) for customer in (FIRST, SECOND, THIRD)} == {NOW + timedelta(seconds=5)}


def test_one_who_asks_within_five_minutes_waits_and_counts_those_before(world):
    _ask(world, FIRST, NOW)
    assert _claimed(world, NOW) == [("1111", 1)]
    _ask(world, SECOND, NOW + MINUTE)
    _ask(world, THIRD, NOW + 2 * MINUTE)

    assert _claimed(world, NOW + 5 * MINUTE - timedelta(milliseconds=1)) == []
    assert world.noticed(SECOND) is None

    assert _claimed(world, NOW + 5 * MINUTE) == [("3333", 3)]
    # The first one's own second notice is still to come.
    assert world.noticed(FIRST) == NOW
    assert _claimed(world, NOW + 30 * MINUTE) == [("1111", 3)]


def test_the_five_minutes_count_a_notice_whose_customer_was_answered(world):
    _ask(world, FIRST, NOW)
    assert _claimed(world, NOW) == [("1111", 1)]
    _answer(world, FIRST, NOW + MINUTE)
    _ask(world, SECOND, NOW + 2 * MINUTE)

    assert _claimed(world, NOW + 3 * MINUTE) == []
    assert _claimed(world, NOW + 5 * MINUTE) == [("2222", 1)]


def test_each_channel_has_its_own_notice_and_its_own_five_minutes(world):
    other = _insert(
        world.url,
        "channel",
        channel_row(world.tenant, world.app, OTHER_ID, handover="phone_app", admin_numbers=json.dumps(TELL[:1])),
    )
    _insert(world.url, "channel_template", _waiting_template(other))
    _ask(world, FIRST, NOW)
    assert _claimed(world, NOW) == [("1111", 1)]
    _ask(world, SECOND, NOW + MINUTE, channel=_resolved(other, world.tenant, OTHER_ID))

    [notice] = person_notice.claim(world.engine, NOW + MINUTE)

    assert (notice.channel_id, notice.phone_number_id, notice.numbers) == (other, OTHER_ID, TELL[:1])
    assert (notice.ending, notice.waiting) == ("2222", 1)


# -- the channels this is for --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "columns",
    [{"handover": "workbench"}, {"assignment_enabled": 1}, {"status": "disabled"}],
    ids=lambda columns: next(iter(columns)) + "-" + str(next(iter(columns.values()))),
)
def test_other_channels_are_left_alone(world, columns):
    _ask(world, FIRST, NOW)
    world.set_channel(**columns)

    assert _claimed(world, NOW) == []
    assert world.noticed(FIRST) is None


def test_a_suspended_tenant_is_left_alone(world):
    _ask(world, FIRST, NOW)
    _execute(world.url, "UPDATE tenant SET status = 'suspended'")

    assert _claimed(world, NOW) == []


def test_the_channels_own_handover_wins_over_its_tenants(world):
    _execute(world.url, "UPDATE tenant SET default_handover = 'workbench'")
    _ask(world, FIRST, NOW)
    assert _claimed(world, NOW) == []

    world.set_channel(handover="phone_app")

    assert _claimed(world, NOW) == [("1111", 1)]


# -- nothing to send with ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statement", "says"),
    [
        ("UPDATE channel SET admin_numbers = JSON_ARRAY()", "has no admin numbers to tell"),
        ("UPDATE channel_template SET status = 'disabled'", "has no active template for it"),
        ("UPDATE channel_template SET slot_count = 1", "has 1 parameters, not 2"),
    ],
)
def test_with_no_number_or_template_it_is_said_once_and_the_second_is_the_retry(world, caplog, statement, says):
    _execute(world.url, statement)
    _ask(world, FIRST, NOW)

    with caplog.at_level(logging.INFO, logger=LOGGER):
        for seconds in (0, 5, 10):
            assert _claimed(world, NOW + timedelta(seconds=seconds)) == []

    [line] = [record for record in caplog.records if record.name == LOGGER]
    assert line.levelno == logging.ERROR and says in line.getMessage()
    assert not any(number in caplog.text for number in (FIRST, "1111", *TELL))

    _execute(world.url, "UPDATE channel SET admin_numbers = JSON_ARRAY('60120000001', '60120000002')")
    _execute(world.url, "UPDATE channel_template SET status = 'active', slot_count = 2")
    assert _claimed(world, NOW + 30 * MINUTE) == [("1111", 1)]


# -- side by side, and failing --------------------------------------------------------------------------------


def test_two_processes_at_once_claim_one_notice(world):
    for customer in (FIRST, SECOND, THIRD):
        _ask(world, customer, NOW)
    ready = threading.Barrier(4)
    claimed, errors = [], []

    def run():
        try:
            ready.wait(timeout=10)
            claimed.extend(person_notice.claim(world.engine, NOW + timedelta(seconds=5)))
        except Exception as error:  # noqa: BLE001 - shown by the assert below
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert errors == []
    assert [notice.waiting for notice in claimed] == [3]


def test_one_answered_between_the_read_and_the_write_is_not_named_or_counted(world, monkeypatch):
    _ask(world, FIRST, NOW)
    _ask(world, SECOND, NOW + timedelta(seconds=1))
    take_up = person_notice._take_up

    def answered_first(connection, rounds, now):
        # Straight on the row: the store's own write would wait for the channel's lock, held here.
        _execute(world.url, f"UPDATE customer_conversation SET state = 'human' WHERE customer_ref = '{SECOND}'")
        return take_up(connection, rounds, now)

    monkeypatch.setattr(person_notice, "_take_up", answered_first)

    assert _claimed(world, NOW + timedelta(seconds=5)) == [("1111", 1)]
    assert world.noticed(SECOND) is None


def test_one_who_asked_after_the_pass_began_is_left_to_the_next(world):
    """Written now, the moment would be before the round began, and read as an earlier round's."""
    _ask(world, FIRST, NOW + timedelta(milliseconds=1))

    assert _claimed(world, NOW) == []
    assert world.noticed(FIRST) is None
    assert _claimed(world, NOW + timedelta(seconds=5)) == [("1111", 1)]


def test_one_whose_round_is_another_by_the_write_is_left_to_the_next(world, monkeypatch):
    _ask(world, FIRST, NOW)
    take_up = person_notice._take_up

    def asked_again_first(connection, rounds, now):
        _execute(world.url, "UPDATE customer_conversation SET since = '2026-12-26 10:00:06', round_no = 2")
        return take_up(connection, rounds, now)

    monkeypatch.setattr(person_notice, "_take_up", asked_again_first)

    assert _claimed(world, NOW + timedelta(seconds=5)) == []
    assert world.noticed(FIRST) is None


def test_a_channel_that_fails_is_a_line_and_is_claimed_on_the_next_pass(world, monkeypatch, caplog):
    _ask(world, FIRST, NOW)
    take_up = person_notice._take_up

    def fail(connection, rounds, now):
        take_up(connection, rounds, now)
        raise sa.exc.OperationalError("UPDATE", {}, Exception(f"lost the server about {FIRST}"))

    monkeypatch.setattr(person_notice, "_take_up", fail)
    with caplog.at_level(logging.INFO, logger=LOGGER):
        assert _claimed(world, NOW) == []
    assert "nothing claimed on the channel" in caplog.text and FIRST not in caplog.text
    assert world.noticed(FIRST) is None

    monkeypatch.setattr(person_notice, "_take_up", take_up)
    assert _claimed(world, NOW + timedelta(seconds=5)) == [("1111", 1)]


# -- a pass of the background loop ----------------------------------------------------------------------------


def test_a_pass_sends_after_the_moment_is_committed_and_the_next_sends_nothing(world, monkeypatch):
    monkeypatch.setattr(resolve, "find_channel", {NUMBER_ID: world.channel}.get)
    at = datetime.now().replace(microsecond=0)
    monkeypatch.setattr(handover, "_now", at.timestamp)
    _ask(world, FIRST, at - timedelta(seconds=3))
    sent = []

    def send_raw(payload, channel):
        # Another connection sees it by now, so a process stopped here sends nothing twice.
        assert world.noticed(FIRST) == at
        sent.append((payload["to"], channel.id))

    monkeypatch.setattr(whatsapp, "send_raw", send_raw)

    handover.person_notice_round()
    handover.person_notice_round()

    assert sent == [(number, world.channel.id) for number in TELL]


# -- before a deploy --------------------------------------------------------------------------------------------


def test_a_channel_for_everyone_with_numbers_and_a_template_passes(world):
    world.set_channel(reply_scope="everyone")

    person_notice.check_configuration()


@pytest.mark.parametrize(
    ("statement", "says"),
    [
        ("UPDATE channel SET admin_numbers = JSON_ARRAY()", "no admin numbers"),
        ("UPDATE channel_template SET status = 'disabled'", "no active person_waiting template"),
        ("UPDATE channel_template SET slot_count = 1", "template with 1 parameters, not 2"),
    ],
)
def test_a_channel_for_everyone_lacking_one_is_refused_by_id(world, statement, says):
    world.set_channel(reply_scope="everyone")
    _execute(world.url, statement)

    with pytest.raises(tenancy_db.InstanceError) as refused:
        person_notice.check_configuration()

    assert f"channel {world.channel.id} has " in str(refused.value) and says in str(refused.value)
    assert not any(number in str(refused.value) for number in (*TELL, NUMBER_ID))


@pytest.mark.parametrize(
    "columns",
    [
        {"reply_scope": "listed"},
        {"reply_scope": "nobody"},
        {"handover": "workbench"},
        {"assignment_enabled": 1},
        {"status": "disabled"},
    ],
    ids=lambda columns: "-".join(map(str, next(iter(columns.items())))),
)
def test_other_channels_need_neither(world, columns):
    world.set_channel(**{"reply_scope": "everyone", "admin_numbers": "[]", **columns})

    person_notice.check_configuration()


def test_a_suspended_tenants_channel_needs_neither(world):
    world.set_channel(reply_scope="everyone", admin_numbers="[]")
    _execute(world.url, "UPDATE tenant SET status = 'suspended'")

    person_notice.check_configuration()


# -- setting a channel to answer everyone (CHAT-TASK-173) ------------------------------------------------------

ACTOR = "kelvin"
# As long as the command is given to reach the channel's lock.
WAIT = 1.0


def _scope(world, reply_scope: str, **more) -> service.Outcome:
    with world.engine.begin() as connection:
        return service.set_channel_reply_scope(
            connection, actor=ACTOR, phone_number_id=NUMBER_ID, reply_scope=reply_scope, **more
        )


def _own_handover(world) -> None:
    """The channel answered from the phone app by its own handover, its tenant's default the workbench."""
    _execute(world.url, "UPDATE tenant SET default_handover = 'workbench'")
    world.set_channel(handover="phone_app")


LACKING = [
    ("UPDATE channel SET admin_numbers = JSON_ARRAY()", "has no admin numbers (channel set-admin-numbers)"),
    (
        "UPDATE channel_template SET status = 'disabled'",
        "has no active person_waiting template (channel-template add --purpose person_waiting)",
    ),
    (
        "UPDATE channel_template SET slot_count = 1",
        "has a person_waiting template with 1 parameters, not 2; disable it (channel-template disable) first, "
        "then register one with 2 parameters",
    ),
]


@pytest.mark.parametrize("own", [False, True], ids=["following-the-tenant", "its-own"])
@pytest.mark.parametrize(("statement", "says"), LACKING, ids=["numbers", "template", "parameters"])
def test_a_phone_channel_lacking_one_cannot_answer_everyone(world, own, statement, says):
    if own:
        _own_handover(world)
    _execute(world.url, statement)
    before = _snapshot(world.url)

    with pytest.raises(service.Refused) as refused:
        _scope(world, "everyone")

    said = str(refused.value)
    assert f"the channel with the phone_number_id {NUMBER_ID!r} is answered from the phone app and {says}:" in said
    assert not any(number in said for number in TELL)
    assert _snapshot(world.url) == before


@pytest.mark.parametrize(("statement", "says"), LACKING, ids=["numbers", "template", "parameters"])
def test_a_disabled_channel_lacking_one_cannot_answer_everyone_either(world, statement, says):
    world.set_channel(status="disabled")
    _execute(world.url, statement)
    before = _snapshot(world.url)

    with pytest.raises(service.Refused, match="answered from the phone app"):
        _scope(world, "everyone")

    assert _snapshot(world.url) == before


def test_a_suspended_tenants_channel_lacking_one_cannot_answer_everyone_either(world):
    _execute(world.url, "UPDATE tenant SET status = 'suspended'")
    world.set_channel(admin_numbers="[]")

    with pytest.raises(service.Refused, match="no admin numbers"):
        _scope(world, "everyone")


@pytest.mark.parametrize("own", [False, True], ids=["following-the-tenant", "its-own"])
def test_with_numbers_and_the_template_it_answers_everyone_as_before(world, own):
    if own:
        _own_handover(world)

    assert _scope(world, "everyone") == service.Outcome(world.channel.id, True)

    [(scope,)] = _select(world.url, "SELECT reply_scope FROM channel")
    assert scope == "everyone"
    [(action, target, changes)] = _select(world.url, "SELECT action, target_id, changes FROM config_change")
    assert (action, target) == ("channel.set_reply_scope", world.channel.id)
    assert json.loads(changes) == {"reply_scope": {"from": "nobody", "to": "everyone"}}


def test_a_template_disabled_while_the_command_waits_for_the_channel_is_seen(world):
    outcome = []

    def run():
        try:
            outcome.append(_scope(world, "everyone"))
        except Exception as error:  # judged below
            outcome.append(error)

    with world.engine.connect() as holding:
        transaction = holding.begin()
        holding.exec_driver_sql(f"SELECT id FROM channel WHERE id = {world.channel.id} FOR UPDATE")
        thread = threading.Thread(target=run)
        thread.start()
        thread.join(WAIT)
        assert thread.is_alive() and not outcome
        holding.exec_driver_sql("UPDATE channel_template SET status = 'disabled'")
        transaction.commit()
        thread.join(30)

    assert not thread.is_alive()
    [refused] = outcome
    assert isinstance(refused, service.Refused) and "no active person_waiting template" in str(refused)
    [(scope,)] = _select(world.url, "SELECT reply_scope FROM channel")
    assert scope == "nobody"


@pytest.mark.parametrize(
    ("columns", "reply_scope"),
    [
        ({"handover": "workbench"}, "everyone"),
        ({"assignment_enabled": 1}, "everyone"),
        ({}, "nobody"),
        ({}, "listed"),
    ],
    ids=["workbench", "assigning", "nobody", "listed"],
)
def test_other_changes_need_neither(world, columns, reply_scope):
    world.set_channel(admin_numbers="[]", **columns)
    _execute(world.url, "UPDATE channel_template SET status = 'disabled'")
    if reply_scope == "nobody":
        world.set_channel(reply_scope="listed")

    assert _scope(world, reply_scope, reply_numbers=[FIRST]).changed


def test_one_answering_everyone_already_has_its_list_changed_without_either(world):
    world.set_channel(reply_scope="everyone", admin_numbers="[]")
    _execute(world.url, "UPDATE channel_template SET status = 'disabled'")

    assert _scope(world, "everyone", reply_numbers=[FIRST]).changed

    [(numbers,)] = _select(world.url, "SELECT reply_numbers FROM channel")
    assert json.loads(numbers) == [FIRST]


def test_the_command_refuses_in_one_line_with_no_number(world, monkeypatch, capsys):
    monkeypatch.setenv(tenancy_db.ENV_VAR, "demo")
    monkeypatch.setenv(tenancy_db.URL_VAR, world.url)
    _execute(world.url, "UPDATE channel_template SET status = 'disabled'")
    before = _snapshot(world.url)
    capsys.readouterr()

    code = cli.main(
        ["channel", "set-reply-scope", "--actor", ACTOR, "--phone-number-id", NUMBER_ID, "--reply-scope", "everyone"]
    )

    out, err = capsys.readouterr()
    assert code == cli.FAILED and out == ""
    assert err.count("\n") == 1 and "no active person_waiting template" in err
    assert not any(number in err for number in (*TELL, "60123456789"))
    assert _snapshot(world.url) == before
