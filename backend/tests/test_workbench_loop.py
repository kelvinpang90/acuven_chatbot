"""The workbench's part of the background loop, without a database (CHAT-TASK-065).

DESIGN_WORKBENCH.md 0.4 sections 7.3, the end of 7.2 and W-09: the order of
a pass, each step on its own, who is told and when. Every timer, the notices,
the sending and the filling are stand-ins that write down when they are
called; the database's side is test_workbench_loop_db.py's. Numbers are
plainly examples.
"""
import logging
from datetime import datetime
from unittest.mock import MagicMock

import pytest

from app.workbench import assignment, followup, grouping, loop, presence, telling, timers

NOW = datetime(2026, 12, 17, 10, 0, 0, 123456)
NOW_MS = datetime(2026, 12, 17, 10, 0, 0, 123000)
FIRST, SECOND = 1, 2
CHANNEL = 5
CUSTOMERS = {11: "60100000011", 12: "60100000012", 13: "60100000013"}


def _grouped(conversation_id: int, outcome: str, tenant_id: int = FIRST) -> grouping.Result:
    after = {
        "id": conversation_id,
        "tenant_id": tenant_id,
        "channel_id": CHANNEL,
        "customer_ref": CUSTOMERS[conversation_id],
    }
    return grouping.Result(outcome, outcome, conversation_id, round_no=1, after=after)


RECLAIMED = timers.Reclaimed(
    tenant_id=FIRST, channel_id=CHANNEL, conversation_id=14, round_no=1, account_id=7, group_id=3, ended=False
)


class World:
    """The stand-ins, each writing down its call in `calls`, in order."""

    def __init__(self, monkeypatch):
        self.calls: list[tuple] = []
        self.queued_tenants = [FIRST, SECOND]
        self.failing: str | None = None
        self.grouped = (_grouped(11, grouping.ASSIGNED), _grouped(12, grouping.QUEUED), _grouped(13, grouping.QUEUED, SECOND))
        self.engine = MagicMock(name="engine")
        self.engine.connect.side_effect = self._connect

        def timer(name, result):
            def run(engine, *, now):
                assert engine is self.engine and now == NOW_MS
                self.calls.append((name,))
                if self.failing == name:
                    raise RuntimeError(f"{name} broke on {CUSTOMERS[11]}")
                return result

            return run

        monkeypatch.setattr(timers, "group_due", timer(loop.GROUPING, timers.Swept(timers.GROUPING, grouped=self.grouped)))
        monkeypatch.setattr(timers, "reclaim_due", timer(loop.REPLY, timers.Swept(timers.REPLY, reclaimed=(RECLAIMED,))))
        monkeypatch.setattr(timers, "queue_due", timer(loop.QUEUE, timers.Swept(timers.QUEUE, found=1, done=(15,))))
        monkeypatch.setattr(timers, "idle_due", timer(loop.IDLE, timers.Swept(timers.IDLE, found=1, done=(16,))))
        monkeypatch.setattr(presence, "away_when_inactive", timer(loop.INACTIVE, presence.Swept(presence.INACTIVE)))
        monkeypatch.setattr(presence, "away_when_page_gone", timer(loop.PAGE_GONE, presence.Swept(presence.PAGE_GONE)))
        expired = presence.Swept(presence.ACCOUNT_EXPIRY, taken_back=(presence.TakenBack(FIRST, 8, (21, 22)),))
        monkeypatch.setattr(presence, "expire_accounts", timer(loop.ACCOUNT_EXPIRY, expired))
        monkeypatch.setattr(
            presence, "mark_replies_unknown", timer(loop.REPLY_OUTCOME, presence.Swept(presence.REPLY_OUTCOME))
        )
        monkeypatch.setattr(followup, "notify", self._notify)
        monkeypatch.setattr(followup, "remind", self._remind)
        monkeypatch.setattr(assignment, "fill_openings", self._fill)

    def _connect(self):
        self.calls.append(("queued tenants",))
        if self.failing == loop.OPENINGS:
            raise RuntimeError(f"the queue of {CUSTOMERS[11]} broke")
        connection = MagicMock(name="connection")
        connection.__enter__.return_value.execute.return_value.scalars.return_value = list(self.queued_tenants)
        return connection

    def _notify(self, engine, *, tenant_id, now, queued_ids=(), reclaimed=()):
        assert engine is self.engine and now == NOW_MS
        call = ("notify", tenant_id, tuple(queued_ids), tuple(reclaimed))
        self.calls.append(call)
        return (call,)

    def _remind(self, engine, claims, *, send=None):
        self.calls.append(("remind", tuple(claims), send))
        return ()

    def _fill(self, engine, *, tenant_id, now):
        self.calls.append(("fill", tenant_id))
        return [assignment.Selection(30 + tenant_id, assignment.STILL_QUEUED)]

    def tell(self, channel_id, customer_ref, line):
        self.calls.append(("tell", channel_id, customer_ref, line))
        return True

    def names(self) -> list[str]:
        return [call[0] for call in self.calls]


@pytest.fixture
def world(monkeypatch) -> World:
    return World(monkeypatch)


def _run(world: World, **kwargs) -> loop.Pass:
    return loop.run_round(world.engine, now=NOW, tell=world.tell, **kwargs)


def _loop_lines(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == loop.logger.name]


# -- the order ---------------------------------------------------------------------------------------


def test_a_pass_runs_the_nine_steps_in_order_telling_each_after_its_own_and_sending_last(world):
    send = MagicMock(name="send")

    done = _run(world, send=send)

    queued_first = ("notify", FIRST, (12,), ())
    queued_second = ("notify", SECOND, (13,), ())
    reclaimed = ("notify", FIRST, (), (RECLAIMED,))
    taken_back = ("notify", FIRST, (21, 22), ())
    assert world.calls == [
        (loop.GROUPING,),
        # The page notices of those queued first, then each customer told, before anything else is done.
        queued_first,
        queued_second,
        ("tell", CHANNEL, CUSTOMERS[11], telling.ASSIGNED),
        ("tell", CHANNEL, CUSTOMERS[12], telling.QUEUED),
        ("tell", CHANNEL, CUSTOMERS[13], telling.QUEUED),
        (loop.REPLY,),
        reclaimed,
        (loop.QUEUE,),
        (loop.IDLE,),
        (loop.INACTIVE,),
        (loop.PAGE_GONE,),
        (loop.ACCOUNT_EXPIRY,),
        taken_back,
        (loop.REPLY_OUTCOME,),
        ("queued tenants",),
        ("fill", FIRST),
        ("fill", SECOND),
        # The supervisors' WhatsApp, every claim of the pass, once and last.
        ("remind", (queued_first, queued_second, reclaimed, taken_back), send),
    ]
    assert done.done == list(loop.STEPS) and done.failed == []
    assert done.told == [(11, telling.ASSIGNED), (12, telling.QUEUED), (13, telling.QUEUED)]
    assert done.swept[loop.OPENINGS] == {
        FIRST: (assignment.Selection(31, assignment.STILL_QUEUED),),
        SECOND: (assignment.Selection(32, assignment.STILL_QUEUED),),
    }


def test_the_queue_and_idle_expiry_tell_no_one(world, monkeypatch):
    """P-30: their rounds end, and neither the customer nor anyone else is told."""
    world.queued_tenants = []
    monkeypatch.setattr(timers, "group_due", lambda engine, *, now: timers.Swept(timers.GROUPING))
    monkeypatch.setattr(timers, "reclaim_due", lambda engine, *, now: timers.Swept(timers.REPLY))
    monkeypatch.setattr(presence, "expire_accounts", lambda engine, *, now: presence.Swept(presence.ACCOUNT_EXPIRY))

    done = _run(world)

    assert "tell" not in world.names() and "notify" not in world.names() and "remind" not in world.names()
    assert done.swept[loop.QUEUE].done == (15,) and done.swept[loop.IDLE].done == (16,)
    assert done.told == [] and done.claims == []


def test_the_customer_is_told_by_telling_tell_unless_given(world, monkeypatch):
    told = []
    monkeypatch.setattr(telling, "tell", lambda channel_id, ref, line: told.append((channel_id, ref, line)))

    loop.run_round(world.engine, now=NOW)

    assert told == [
        (CHANNEL, CUSTOMERS[11], telling.ASSIGNED),
        (CHANNEL, CUSTOMERS[12], telling.QUEUED),
        (CHANNEL, CUSTOMERS[13], telling.QUEUED),
    ]


def test_a_tenant_with_no_queue_is_not_filled(world):
    world.queued_tenants = [SECOND]

    _run(world)

    assert [call for call in world.calls if call[0] == "fill"] == [("fill", SECOND)]


def test_no_queue_anywhere_fills_nothing(world):
    world.queued_tenants = []

    done = _run(world)

    assert "fill" not in world.names()
    assert done.swept[loop.OPENINGS] == {}


def test_nothing_claimed_nothing_sent(world, monkeypatch):
    monkeypatch.setattr(followup, "notify", lambda engine, **kwargs: ())

    done = _run(world)

    assert "remind" not in world.names() and done.reminders == ()


# -- each step on its own ----------------------------------------------------------------------------


@pytest.mark.parametrize("failing", loop.STEPS)
def test_a_step_that_raises_is_one_line_without_the_customer_and_the_rest_go_on(world, failing, caplog):
    world.failing = failing

    with caplog.at_level(logging.DEBUG, logger=loop.logger.name):
        done = _run(world)

    assert done.failed == [failing]
    assert done.done == [step for step in loop.STEPS if step != failing]
    [line] = _loop_lines(caplog)
    assert line.levelno == logging.ERROR
    assert failing in line.getMessage() and "RuntimeError" in line.getMessage()
    for ref in CUSTOMERS.values():
        assert ref not in caplog.text
    # The reminders claimed by the steps that were done are sent all the same.
    assert world.names()[-1] == "remind"


def test_a_failing_step_tells_no_one_of_it(world):
    world.failing = loop.GROUPING

    done = _run(world)

    assert done.told == []
    assert "tell" not in world.names()
    assert ("notify", FIRST, (12,), ()) not in world.calls


def test_a_customer_who_cannot_be_told_does_not_hold_up_the_others(world, caplog):
    def tell(channel_id, customer_ref, line):
        world.calls.append(("tell", channel_id, customer_ref, line))
        if customer_ref == CUSTOMERS[11]:
            raise RuntimeError(f"cannot send to {customer_ref}")
        return True

    with caplog.at_level(logging.DEBUG, logger=loop.logger.name):
        done = loop.run_round(world.engine, now=NOW, tell=tell)

    assert [call[2] for call in world.calls if call[0] == "tell"] == [CUSTOMERS[11], CUSTOMERS[12], CUSTOMERS[13]]
    assert done.failed == [] and done.done == list(loop.STEPS)
    [line] = _loop_lines(caplog)
    assert "conversation 11" in line.getMessage() and "RuntimeError" in line.getMessage()
    assert CUSTOMERS[11] not in caplog.text


def test_one_tenant_whose_notices_fail_leaves_the_others_noticed_and_every_customer_told(world, caplog, monkeypatch):
    """The step's work is committed before its notices; a tenant's failing costs no one else theirs."""
    notify = world._notify

    def failing_for_the_first(engine, *, tenant_id, now, queued_ids=(), reclaimed=()):
        if tenant_id == FIRST:
            world.calls.append(("notify failed", tenant_id))
            raise RuntimeError(f"deadlock on {CUSTOMERS[12]}")
        return notify(engine, tenant_id=tenant_id, now=now, queued_ids=queued_ids, reclaimed=reclaimed)

    monkeypatch.setattr(followup, "notify", failing_for_the_first)

    with caplog.at_level(logging.DEBUG, logger=loop.logger.name):
        done = _run(world)

    queued_second = ("notify", SECOND, (13,), ())
    assert world.calls[:6] == [
        (loop.GROUPING,),
        ("notify failed", FIRST),
        queued_second,
        ("tell", CHANNEL, CUSTOMERS[11], telling.ASSIGNED),
        ("tell", CHANNEL, CUSTOMERS[12], telling.QUEUED),
        ("tell", CHANNEL, CUSTOMERS[13], telling.QUEUED),
    ]
    assert done.told == [(11, telling.ASSIGNED), (12, telling.QUEUED), (13, telling.QUEUED)]
    # The reclaim and the account expiry fail the same tenant's notices, and are done all the same.
    assert done.failed == [] and done.done == list(loop.STEPS)
    assert done.claims == [queued_second]
    assert world.names()[-1] == "remind"
    lines = _loop_lines(caplog)
    assert len(lines) == 3
    for line in lines:
        assert f"tenant {FIRST}" in line.getMessage() and "RuntimeError" in line.getMessage()
    for ref in CUSTOMERS.values():
        assert ref not in caplog.text


def test_one_tenant_failing_to_fill_leaves_the_others_filled(world, caplog, monkeypatch):
    def fill(engine, *, tenant_id, now):
        world.calls.append(("fill", tenant_id))
        if tenant_id == FIRST:
            raise RuntimeError(f"{CUSTOMERS[12]} broke")
        return []

    monkeypatch.setattr(assignment, "fill_openings", fill)

    with caplog.at_level(logging.DEBUG, logger=loop.logger.name):
        done = _run(world)

    assert [call for call in world.calls if call[0] == "fill"] == [("fill", FIRST), ("fill", SECOND)]
    assert loop.OPENINGS in done.done and done.swept[loop.OPENINGS] == {SECOND: ()}
    [line] = _loop_lines(caplog)
    assert f"tenant {FIRST}" in line.getMessage() and CUSTOMERS[12] not in caplog.text


def test_with_no_engine_to_be_had_nothing_is_done_and_nothing_raised(world, monkeypatch, caplog):
    from app.tenancy import db as tenancy_db

    def no_engine():
        raise tenancy_db.InstanceError("MYSQL_URL must be set to the instance's database")

    monkeypatch.setattr(tenancy_db, "runtime_engine", no_engine)

    with caplog.at_level(logging.DEBUG, logger=loop.logger.name):
        done = loop.run_round(now=NOW, tell=world.tell)

    assert world.calls == []
    assert (done.done, done.failed, done.told) == ([], [], [])
    [line] = _loop_lines(caplog)
    assert "InstanceError" in line.getMessage()


def test_a_moment_with_a_timezone_does_nothing(world):
    from datetime import timezone

    done = loop.run_round(world.engine, now=NOW.replace(tzinfo=timezone.utc), tell=world.tell)

    assert world.calls == [] and done.done == []
