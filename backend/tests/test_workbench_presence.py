"""Presence, accounts expiring and replies of unknown outcome: the rules and a pass's failures, without a database.

DESIGN_WORKBENCH.md 0.4 section 7.3's last four rows (CHAT-TASK-057); the
database's part is in test_workbench_presence_db.py. Numbers are plainly
examples.
"""
import ast
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import sqlalchemy as sa

from app.workbench import accounts, operations, presence

NOW = datetime(2026, 12, 16, 10, 0, 0)
MS = timedelta(milliseconds=1)
REF = "60123987654"

SWEEPS = [
    presence.away_when_inactive,
    presence.away_when_page_gone,
    presence.expire_accounts,
    presence.mark_replies_unknown,
]


def _account(**values) -> dict:
    row = {"presence": "online", "idle_due_at": None, "last_seen_at": None}
    return {**row, **values}


# -- which rows are due ----------------------------------------------------------------------------


def test_no_operation_is_due_from_idle_due_at_on():
    assert presence._inactive(_account(idle_due_at=NOW), NOW)
    assert presence._inactive(_account(idle_due_at=NOW - timedelta(hours=1)), NOW)
    assert not presence._inactive(_account(idle_due_at=NOW + MS), NOW)
    assert not presence._inactive(_account(), NOW)
    # Already away: nothing to do.
    assert not presence._inactive(_account(presence="away", idle_due_at=NOW - timedelta(hours=1)), NOW)


def test_the_page_is_gone_70_seconds_after_it_was_last_seen_and_not_before():
    assert presence._page_gone(_account(last_seen_at=NOW - timedelta(seconds=70)), NOW)
    assert presence._page_gone(_account(last_seen_at=NOW - timedelta(minutes=5)), NOW)
    # R-9.24: less than 70 seconds -- a minute, or a millisecond short -- is not gone.
    assert not presence._page_gone(_account(last_seen_at=NOW - timedelta(seconds=70) + MS), NOW)
    assert not presence._page_gone(_account(last_seen_at=NOW - timedelta(seconds=60)), NOW)
    assert not presence._page_gone(_account(), NOW)
    assert not presence._page_gone(_account(presence="away", last_seen_at=NOW - timedelta(minutes=5)), NOW)


def test_a_reply_is_cut_off_more_than_60_seconds_after_it_was_kept():
    def reply(status, created_at):
        return {"status": status, "created_at": created_at}

    assert presence._cut_off(reply("pending", NOW - timedelta(seconds=60) - MS), NOW)
    assert not presence._cut_off(reply("pending", NOW - timedelta(seconds=60)), NOW)
    assert not presence._cut_off(reply("pending", NOW - timedelta(seconds=10)), NOW)
    for status in ("sent", "failed", "unknown"):
        assert not presence._cut_off(reply(status, NOW - timedelta(hours=1)), NOW)


# -- the moment and the limit --------------------------------------------------------------------


@pytest.mark.parametrize("sweep", SWEEPS)
def test_the_moment_and_the_limit_are_checked_before_anything_is_read(sweep):
    with pytest.raises(ValueError):
        sweep(None, now=NOW.replace(tzinfo=timezone.utc))
    with pytest.raises(TypeError):
        sweep(None, now="2026-12-16 10:00:00")
    for limit in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            sweep(None, now=NOW, limit=limit)


@pytest.mark.parametrize(
    "sweep, cutoff",
    [
        (presence.away_when_inactive, {"now": NOW}),
        (presence.away_when_page_gone, {"cutoff": NOW - timedelta(seconds=70)}),
        (presence.expire_accounts, {"now": NOW}),
        (presence.mark_replies_unknown, {"cutoff": NOW - timedelta(seconds=60)}),
    ],
)
def test_each_looks_for_its_rows_at_the_moment_cut_to_the_millisecond(monkeypatch, sweep, cutoff):
    seen = []
    monkeypatch.setattr(presence, "_find", lambda engine, timer, statement, params: seen.append(params) or [])
    swept = sweep(object(), now=NOW + timedelta(microseconds=999), limit=7)
    [params] = seen
    assert {key: params[key] for key in cutoff} == cutoff and params["limit"] == 7
    assert (swept.found, swept.done, swept.failed, swept.expired) == (0, (), (), ())
    assert swept.timer in presence.TIMERS


def test_the_module_reads_no_clock():
    tree = ast.parse(Path(presence.__file__).read_text(encoding="utf-8"))
    called = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not called & {"now", "utcnow", "today", "time", "monotonic"}


# -- accounts expiring: CHAT-TASK-052's function, and nothing else -------------------------------------


def _found(*ids):
    return [presence._Due(id_, 1) for id_ in ids]


def test_accounts_expiring_go_through_expire_account_only(monkeypatch):
    monkeypatch.setattr(presence, "_find", lambda engine, timer, statement, params: _found(31, 32))
    calls = []
    changes = {
        31: accounts.AccountChange(31, True, sessions_revoked=2, reclaimed=(501,)),
        # Disabled, or done by another process, after the plain read: not changed.
        32: accounts.AccountChange(32, False),
    }

    def expire_account(engine, *, account_id, now):
        calls.append((engine, account_id, now))
        return changes[account_id]

    def no_transaction(engine, work):
        raise AssertionError("expiring an account is expire_account's transaction, not one of its own")

    monkeypatch.setattr(accounts, "expire_account", expire_account)
    monkeypatch.setattr(operations, "transaction", no_transaction)
    engine = object()

    swept = presence.expire_accounts(engine, now=NOW + timedelta(microseconds=1500))

    assert calls == [(engine, 31, NOW + MS), (engine, 32, NOW + MS)]
    assert (swept.timer, swept.found, swept.done, swept.failed) == (presence.ACCOUNT_EXPIRY, 2, (31,), ())
    assert swept.expired == (changes[31],)


def test_accounts_expiring_a_second_time_do_nothing(monkeypatch):
    """Done once, the plain read no longer finds it; found all the same, expire_account says unchanged."""
    monkeypatch.setattr(presence, "_find", lambda engine, timer, statement, params: [])
    monkeypatch.setattr(accounts, "expire_account", lambda *a, **k: pytest.fail("nothing is due"))
    assert presence.expire_accounts(object(), now=NOW) == presence.Swept(presence.ACCOUNT_EXPIRY)

    monkeypatch.setattr(presence, "_find", lambda engine, timer, statement, params: _found(31))
    monkeypatch.setattr(
        accounts, "expire_account", lambda engine, *, account_id, now: accounts.AccountChange(account_id, False)
    )
    swept = presence.expire_accounts(object(), now=NOW)
    assert (swept.found, swept.done, swept.expired) == (1, (), ())


# -- failures, and what is never quoted ----------------------------------------------------------


class _Broken:
    """An engine whose every connection fails, MySQL's words quoting a customer's number."""

    def connect(self):
        raise sa.exc.OperationalError("SELECT ...", {}, Exception(2013, f"Lost connection while reading {REF}"))


@pytest.mark.parametrize("sweep", SWEEPS)
def test_a_read_that_fails_names_its_type_and_number_only(sweep):
    with pytest.raises(presence.PresenceUnavailable) as raised:
        sweep(_Broken(), now=NOW)
    assert "2013" in str(raised.value) and "OperationalError" in str(raised.value)
    assert REF not in str(raised.value) and raised.value.__cause__ is None


@pytest.mark.parametrize(
    "sweep, what",
    [
        (presence.away_when_inactive, "account"),
        (presence.away_when_page_gone, "account"),
        (presence.mark_replies_unknown, "reply"),
    ],
)
def test_a_transaction_that_fails_is_listed_and_logged_by_its_type(monkeypatch, caplog, sweep, what):
    monkeypatch.setattr(presence, "_find", lambda engine, timer, statement, params: _found(201, 202, 203))
    calls = []

    def transaction(engine, work):
        calls.append(engine)
        if len(calls) == 2:
            return True
        raise sa.exc.OperationalError("UPDATE ...", {}, Exception(1205, f"Lock wait timeout for {REF}"))

    monkeypatch.setattr(operations, "transaction", transaction)
    with caplog.at_level(logging.DEBUG, logger="app.workbench.presence"):
        swept = sweep(object(), now=NOW)

    assert (swept.found, swept.done, swept.failed) == (3, (202,), (201, 203))
    assert f"{what} 201" in caplog.text and "OperationalError" in caplog.text
    assert REF not in caplog.text and REF not in repr(swept)


def test_an_account_whose_expiry_fails_does_not_hold_up_the_rest(monkeypatch, caplog):
    monkeypatch.setattr(presence, "_find", lambda engine, timer, statement, params: _found(41, 42))

    def expire_account(engine, *, account_id, now):
        if account_id == 41:
            raise RuntimeError(f"the customer {REF} said 我要退货")
        return accounts.AccountChange(account_id, True)

    monkeypatch.setattr(accounts, "expire_account", expire_account)
    with caplog.at_level(logging.DEBUG, logger="app.workbench.presence"):
        swept = presence.expire_accounts(object(), now=NOW)

    assert (swept.found, swept.done, swept.failed) == (2, (42,), (41,))
    assert "account 41" in caplog.text and "RuntimeError" in caplog.text
    assert REF not in caplog.text and "退货" not in caplog.text
