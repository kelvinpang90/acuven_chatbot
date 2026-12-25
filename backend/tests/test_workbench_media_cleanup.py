"""The originals' part of the daily cleanup, without a database (CHAT-TASK-149, DESIGN_FULL_RECORD.md 4.4).

The files nobody claims (14) on disk under MEDIA_DIR in the test's temporary
directory, the demo's instance; the database that says which rows keep a file
is a stand-in that answers with the names a test gives and records what was
asked. Then how retention.py runs 12 to 14: after every kind before them, which
on which instance, what the log line says -- the kinds before them stand-ins
too. The database's half is test_workbench_media_cleanup_db.py. Numbers are
plainly examples.
"""
import logging
import os
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from app.config import settings
from app.tenancy import db as tenancy_db
from app.workbench import media_cleanup, retention

NOW = datetime(2026, 12, 26, 4, 0, 0)
OLD = NOW - timedelta(days=1, seconds=1)
YOUNG = NOW - timedelta(days=1) + timedelta(seconds=1)
REF = "60100000149"


def _hex(index: int) -> str:
    return f"{index:032x}"


class Rows:
    """The database as `sweep_files` asks it: the (channel id, storage name) it gives keep their file."""

    def __init__(self, claimed=(), fail=()):
        self.claimed = set(claimed)
        self.fail = set(fail)
        self.asked: list[list[str]] = []

    def connect(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, params):
        names = list(params["names"])
        self.asked.append(names)
        if len(self.asked) in self.fail:
            raise sa.exc.OperationalError("SELECT", {}, Exception(f"the rows of {REF} broke"))
        rows = [(channel, name) for channel, name in self.claimed if name in names]
        return SimpleNamespace(all=lambda: rows)


@pytest.fixture
def media(monkeypatch, tmp_path):
    """MEDIA_DIR, made, in the test's temporary directory; the demo's instance; its directory, not made."""
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr(settings, "media_dir", str(root))
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    return root / "demo"


def _put(root, *parts, at=OLD):
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff\xd8\xff an original")
    os.utime(path, (at.timestamp(), at.timestamp()))
    return path


def _sweep(engine, *, out_of_time=lambda: False, now=NOW) -> media_cleanup.Tally:
    tally = media_cleanup.Tally()
    media_cleanup.sweep_files(engine, now, tally, out_of_time=out_of_time)
    return tally


def _lines(caplog) -> list[tuple[int, str]]:
    return [(record.levelno, record.getMessage()) for record in caplog.records if record.name == media_cleanup.__name__]


# -- 14: which files go ------------------------------------------------------------------------------


def test_old_files_no_row_keeps_go_and_the_young_the_kept_and_the_names_not_ours_stay(media, caplog):
    unclaimed = _put(media, "7", "2026-11", _hex(1))
    claimed = _put(media, "7", "2026-11", _hex(2))
    young = _put(media, "7", "2026-12", _hex(3), at=YOUNG)
    # Channel 7's row of the same name keeps no file of channel 8's.
    elsewhere = _put(media, "8", "2026-11", _hex(2))
    # A download's temporary file: a day old goes, row or none; younger stays.
    old_part = _put(media, "7", "2026-11", f"{_hex(2)}.0badc0de.part")
    young_part = _put(media, "7", "2026-12", f"{_hex(4)}.0badc0de.part", at=YOUNG)
    untouched = [
        _put(media, "7", "2026-11", "notes.txt"),
        _put(media, "7", "2026-11", _hex(0xABCDEF).upper()),
        _put(media, "7", "2026-11", f"{_hex(6)}.part"),
        _put(media, "7", "2026-13", _hex(7)),
        _put(media, "7", "2026-11", "inside", _hex(8)),
        _put(media, "007", "2026-11", _hex(9)),
        _put(media, "0", "2026-11", _hex(10)),
        _put(media, "seven", "2026-11", _hex(11)),
        _put(media, _hex(12)),
        _put(media, "7", _hex(13)),
    ]
    other_instance = _put(media.parent, "production", "7", "2026-11", _hex(14))
    engine = Rows(claimed=[(7, f"2026-11/{_hex(2)}")])

    with caplog.at_level(logging.INFO, logger=media_cleanup.__name__):
        tally = _sweep(engine)

    assert not unclaimed.exists() and not elsewhere.exists() and not old_part.exists()
    assert claimed.exists() and young.exists() and young_part.exists() and other_instance.exists()
    assert all(path.exists() for path in untouched)
    assert (tally.done, tally.not_deleted, tally.error, tally.unfinished) == (3, 0, None, False)
    # Only the old files of ours are asked, in one batch, each name once: not the young, the temporary or the others.
    assert engine.asked == [[f"2026-11/{_hex(1)}", f"2026-11/{_hex(2)}"]]
    # notes.txt, the upper case, the `.part` without its digits, `inside`; 2026-13, 007, 0, seven; two files out of place.
    assert _lines(caplog) == [(
        logging.WARNING,
        "the daily cleanup left 10 entries under the originals' directory untouched:"
        " symbolic links and names that are not the originals'",
    )]


def _symlink(link, target, *, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symbolic links cannot be made here ({type(error).__name__})")


def test_symbolic_links_are_left_counted_and_not_followed(media, tmp_path_factory, caplog):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    target = _put(elsewhere, _hex(1))
    inside = _put(elsewhere, "2026-11", _hex(2))
    (media / "7" / "2026-11").mkdir(parents=True)
    _symlink(media / "7" / "2026-11" / _hex(3), target)
    # Where a month's directory, and where a channel's, would be.
    _symlink(media / "7" / "2026-10", elsewhere / "2026-11", directory=True)
    _symlink(media / "8", elsewhere, directory=True)

    with caplog.at_level(logging.INFO, logger=media_cleanup.__name__):
        tally = _sweep(Rows())

    assert target.exists() and inside.exists()
    assert (media / "7" / "2026-11" / _hex(3)).is_symlink() and (media / "8").is_symlink()
    assert tally.done == 0 and tally.error is None
    [(level, message)] = _lines(caplog)
    assert level == logging.WARNING and message.startswith("the daily cleanup left 3 entries")


def test_the_rows_asked_every_500_names_and_a_batch_not_asked_has_none_deleted(media, monkeypatch, caplog):
    monkeypatch.setattr(media_cleanup, "NAMES", 2)
    files = [_put(media, "7", "2026-11", _hex(index)) for index in range(1, 6)]
    part = _put(media, "7", "2026-11", f"{_hex(1)}.0badc0de.part")
    engine = Rows(fail={1})

    with caplog.at_level(logging.INFO, logger=media_cleanup.__name__):
        tally = _sweep(engine)

    assert [len(names) for names in engine.asked] == [2, 2, 1]
    assert [path.exists() for path in files] == [True, True, False, False, False]
    assert not part.exists()
    assert (tally.done, tally.error) == (4, "OperationalError")
    [(level, message)] = _lines(caplog)
    assert level == logging.ERROR and "2 originals' files (OperationalError)" in message
    assert REF not in message and _hex(1) not in message


@pytest.mark.parametrize("missing", ["root", "instance"])
def test_no_directory_is_no_files_and_no_failure(media, monkeypatch, tmp_path, missing):
    if missing == "root":
        monkeypatch.setattr(settings, "media_dir", str(tmp_path / "not-mounted"))
        # Not even the instance's name is asked for.
        monkeypatch.setattr(settings, "chatbot_env", "")
    else:
        _put(media.parent, "production", "7", "2026-11", _hex(1))

    tally = _sweep(Rows(fail={1}))

    assert (tally.done, tally.not_deleted, tally.error, tally.unfinished) == (0, 0, None, False)


def test_a_file_not_deleted_is_counted_one_already_gone_is_deleted_and_the_rest_go(media, monkeypatch, caplog):
    stuck = _put(media, "7", "2026-11", _hex(1))
    gone = _put(media, "7", "2026-11", _hex(2))
    other = _put(media, "9", "2026-11", _hex(3))
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if os.fspath(path) == str(stuck):
            raise PermissionError(13, "Permission denied")
        if os.fspath(path) == str(gone):
            # Deleted by someone else between the walk and now.
            real_unlink(path)
            raise FileNotFoundError(2, "No such file or directory")
        return real_unlink(path, *args, **kwargs)

    with caplog.at_level(logging.INFO, logger=media_cleanup.__name__), monkeypatch.context() as patched:
        patched.setattr(os, "unlink", unlink)
        tally = _sweep(Rows())

    assert stuck.exists() and not gone.exists() and not other.exists()
    assert (tally.done, tally.not_deleted) == (2, 1)
    [(level, message)] = _lines(caplog)
    assert level == logging.ERROR and "channel 7 (PermissionError)" in message
    assert _hex(1) not in message and str(media) not in message


def test_at_30_seconds_the_files_stop_and_the_rest_go_the_next_time(media):
    files = [_put(media, "7", "2026-11", _hex(index)) for index in range(1, 4)]
    # Before the batch's read, then before each file: past the time before the second.
    looks = iter([False, False])

    tally = _sweep(Rows(), out_of_time=lambda: next(looks, True))

    assert tally.unfinished and tally.done == 1
    assert [path.exists() for path in files] == [False, True, True]

    tally = _sweep(Rows())

    assert not tally.unfinished and not any(path.exists() for path in files)


# -- how retention.py runs them ---------------------------------------------------------------------


class Untouchable:
    """An engine a test says is never used: any attribute fails it."""

    def __getattr__(self, name):
        raise AssertionError(f"the engine was used ({name})")


@pytest.fixture
def kinds(monkeypatch):
    """Every kind before 12 a stand-in; 12 to 14 recorded by name, each one row or file done."""
    names = []
    monkeypatch.setattr(retention, "_instance", lambda engine: retention.DEMO)
    monkeypatch.setattr(retention, "_retention", lambda engine, today: {1: datetime(2025, 12, 26)})
    monkeypatch.setattr(retention, "_sweep", lambda engine, kind, report, out_of_time: names.append(kind.name))
    monkeypatch.setattr(retention, "_conversations", lambda *args: names.append(retention.CONVERSATIONS))
    monkeypatch.setattr(retention, "_pushed_left", lambda *args: names.append("pushed"))
    monkeypatch.setattr(retention, "_coexistence_files", lambda *args: names.append(retention.COEXISTENCE_FILES))

    def kind(name):
        def work(engine, now, tally, **kwargs):
            assert now == NOW and engine is not None
            names.append(name)
            tally.done += 1

        return work

    monkeypatch.setattr(media_cleanup, "expire", kind(retention.MEDIA_EXPIRED))
    monkeypatch.setattr(media_cleanup, "give_up", kind(retention.MEDIA_GIVEN_UP))
    monkeypatch.setattr(media_cleanup, "sweep_files", kind(retention.MEDIA_FILES))
    return names


def test_on_the_demo_the_three_follow_the_seven_in_order(kinds):
    report = retention.clean(Untouchable(), now=NOW)

    assert kinds == [*retention.KINDS, retention.MEDIA_EXPIRED, retention.MEDIA_GIVEN_UP, retention.MEDIA_FILES]
    assert report.deleted[retention.MEDIA_EXPIRED] == 1 and report.deleted[retention.MEDIA_FILES] == 1
    assert (
        "conversations 0, media_expired 1, media_given_up 1, media_files 1, and 0 records with the conversations;"
        in report.line()
    )
    assert "originals with the messages" not in report.line()


def test_on_production_two_follow_everything_and_12_is_not_done_nor_named(kinds, monkeypatch):
    monkeypatch.setattr(retention, "_instance", lambda engine: retention.PRODUCTION)
    monkeypatch.setenv(tenancy_db.ENV_VAR, "demo")

    report = retention.clean(Untouchable(), now=NOW)

    assert kinds[-3:] == [retention.CONFIG_CHANGES, retention.MEDIA_GIVEN_UP, retention.MEDIA_FILES]
    assert retention.MEDIA_EXPIRED not in kinds and retention.MEDIA_EXPIRED not in report.deleted
    assert (
        "config_changes 0, media_given_up 1, media_files 1, and 0 records with the conversations"
        " and 0 originals with the messages;"
        in report.line()
    )


@pytest.mark.parametrize("recorded", [None, "Demo", " demo", "production"])
def test_only_an_instance_record_of_the_demo_does_12(kinds, monkeypatch, recorded):
    monkeypatch.setattr(retention, "_instance", lambda engine: recorded)
    monkeypatch.setenv(tenancy_db.ENV_VAR, "demo")

    report = retention.clean(Untouchable(), now=NOW)

    assert retention.MEDIA_EXPIRED not in kinds and retention.MEDIA_EXPIRED not in report.failed
    assert kinds[-2:] == list(retention.EVERY_INSTANCE)


def test_the_instance_record_not_read_fails_12_and_does_13_and_14(kinds, monkeypatch, caplog):
    def broken(engine):
        raise RuntimeError(f"instance of {REF} broke")

    monkeypatch.setattr(retention, "_instance", broken)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert kinds[-2:] == list(retention.EVERY_INSTANCE) and retention.MEDIA_EXPIRED not in kinds
    assert report.failed[retention.MEDIA_EXPIRED] == "RuntimeError"
    assert retention.MEDIA_EXPIRED not in report.deleted
    [record] = [record for record in caplog.records if record.name == retention.__name__]
    assert "config_changes are left for tomorrow, and media_expired" in record.getMessage()


def test_one_failing_or_leaving_files_is_a_failure_with_the_count_and_the_others_are_done(kinds, monkeypatch, caplog):
    def expire(engine, now, tally, **kwargs):
        tally.done += 2
        tally.not_deleted += 3

    def give_up(engine, now, tally, **kwargs):
        raise RuntimeError(f"pending of {REF} broke")

    def sweep_files(engine, now, tally, **kwargs):
        tally.done += 1
        tally.error = "PermissionError"

    monkeypatch.setattr(media_cleanup, "expire", expire)
    monkeypatch.setattr(media_cleanup, "give_up", give_up)
    monkeypatch.setattr(media_cleanup, "sweep_files", sweep_files)

    with caplog.at_level(logging.INFO, logger=retention.__name__):
        report = retention.clean(Untouchable(), now=NOW)

    assert report.deleted[retention.MEDIA_EXPIRED] == 2 and report.deleted[retention.MEDIA_FILES] == 1
    assert report.failed == {
        retention.MEDIA_EXPIRED: "3 originals not deleted",
        retention.MEDIA_GIVEN_UP: "RuntimeError",
        retention.MEDIA_FILES: "PermissionError",
    }
    assert (
        "failed: media_expired (3 originals not deleted), media_given_up (RuntimeError), media_files (PermissionError)"
        in report.line()
    )
    assert all(REF not in record.getMessage() for record in caplog.records)


def test_a_kind_out_of_time_says_so_and_those_after_it_are_left_too(kinds, monkeypatch):
    spent = []

    def give_up(engine, now, tally, *, out_of_time, **kwargs):
        spent.append(True)
        tally.unfinished = out_of_time()

    monkeypatch.setattr(media_cleanup, "give_up", give_up)

    report = retention.clean(Untouchable(), now=NOW, monotonic=lambda: retention.SECONDS if spent else 0.0)

    assert report.out_of_time
    assert report.unfinished == [retention.MEDIA_GIVEN_UP, retention.MEDIA_FILES]
    assert retention.MEDIA_FILES not in kinds
    assert "left for tomorrow: media_given_up, media_files (stopped at 30 seconds)" in report.line()


def test_on_the_demo_and_production_the_switch_is_not_asked(kinds, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", False)

    retention.clean(Untouchable(), now=NOW)

    assert kinds[-3:] == [retention.MEDIA_EXPIRED, retention.MEDIA_GIVEN_UP, retention.MEDIA_FILES]
