"""Deleting coexistence sync files past their tenant's retention (CHAT-TASK-022).

`python -m app.tasks.cleanup_coexistence`, under a temporary COEXISTENCE_DIR on
a fixed day. The unit tests stand in for the database's channels; the ones
marked integration read them, and check the instance record, on the migrated
database with the demo seed run in it.
"""
import os
import re
from datetime import date
from unittest.mock import Mock, patch

import pytest

from app.config import settings
from app.tasks import cleanup_coexistence as cleanup
from app.tenancy import db
from tests import test_tenancy_resolve
from tests.test_seed_demo import PNID
from tests.test_tenancy_resolve import OTHER_PNID, _copy_channel, _execute, _row

# The demo seed's database, as the resolve tests build it.
seeded = test_tenancy_resolve.seeded

TODAY = date(2026, 12, 11)


@pytest.fixture
def root(tmp_path):
    """COEXISTENCE_DIR on TODAY, as the demo instance, whose channels 7 and 8 keep a month."""
    read = Mock(return_value={"7": 1, "8": 1})
    with patch.object(settings, "coexistence_dir", str(tmp_path)), \
            patch.object(settings, "chatbot_env", "demo"), \
            patch.object(cleanup, "_read_retention", read), \
            patch.object(cleanup, "_today", lambda: TODAY):
        yield tmp_path


def _put(root, *parts):
    path = root.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'{"change": {}}\n')
    return path


def _run(capsys) -> tuple[int, str, str]:
    code = cleanup.main()
    out, err = capsys.readouterr()
    return code, out, err


def _report(out: str) -> dict[str, int]:
    """The report's counts by name; failed only when it says so."""
    counts = {
        "deleted": int(re.search(r"deleted (\d+) file", out).group(1)),
        "kept": int(re.search(r"kept (\d+) file", out).group(1)),
        "untouched": int(re.search(r"left (\d+) untouched", out).group(1)),
    }
    failed = re.search(r"failed to delete (\d+)", out)
    counts["failed"] = int(failed.group(1)) if failed else 0
    return counts


def _names(directory) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


# --- the cutoff and the names


@pytest.mark.parametrize(
    "today, months, expected",
    [
        (date(2026, 12, 11), 0, date(2026, 12, 11)),
        (date(2026, 12, 11), 1, date(2026, 11, 11)),
        (date(2026, 1, 15), 1, date(2025, 12, 15)),
        (date(2026, 12, 11), 12, date(2025, 12, 11)),
        (date(2026, 3, 31), 1, date(2026, 2, 28)),
        (date(2028, 3, 31), 1, date(2028, 2, 29)),
        (date(2026, 5, 31), 1, date(2026, 4, 30)),
        (date(2026, 3, 30), 13, date(2025, 2, 28)),
        (date(1, 2, 1), 1, date(1, 1, 1)),
        (date(1, 1, 1), 0, date(1, 1, 1)),
        (date(1, 1, 1), 1, None),
        (date(2026, 12, 11), 65535, None),
    ],
)
def test_the_cutoff_is_today_so_many_calendar_months_back(today, months, expected):
    assert cleanup.cutoff(today, months) == expected


@pytest.mark.parametrize(
    "name, expected",
    [
        ("history-20261211.jsonl", date(2026, 12, 11)),
        ("smb_app_state_sync-20240229.jsonl", date(2024, 2, 29)),
        ("history-20260229.jsonl", None),
        ("history-20261301.jsonl", None),
        ("history-20261200.jsonl", None),
        ("history-00001211.jsonl", None),
        ("history-2026121.jsonl", None),
        ("history-202612110.jsonl", None),
        ("history-20261211.jsonl.bak", None),
        ("history-20261211.json", None),
        ("History-20261211.jsonl", None),
        ("messages-20261211.jsonl", None),
        ("history_20261211.jsonl", None),
        ("xhistory-20261211.jsonl", None),
        ("history-２０２６１２１１.jsonl", None),
        ("history-20261211.jsonl\n", None),
    ],
)
def test_only_a_sync_file_with_a_real_date_has_a_date(name, expected):
    assert cleanup.file_date(name) == expected


# --- what is deleted and what is kept


def test_a_file_before_the_cutoff_day_is_deleted_and_the_cutoff_day_is_kept(root, capsys):
    # A month back from 11 December is 11 November.
    channel = root / "demo" / "7"
    _put(channel, "history-20261110.jsonl")
    _put(channel, "history-20261111.jsonl")
    _put(channel, "smb_app_state_sync-20261112.jsonl")
    _put(channel, "smb_app_state_sync-20261210.jsonl")
    _put(channel, "history-20261211.jsonl")

    code, out, err = _run(capsys)

    assert code == 0, err
    assert _names(channel) == [
        "history-20261111.jsonl",
        "history-20261211.jsonl",
        "smb_app_state_sync-20261112.jsonl",
        "smb_app_state_sync-20261210.jsonl",
    ]
    assert _report(out) == {"deleted": 1, "kept": 4, "untouched": 0, "failed": 0}


def test_with_no_retention_only_today_is_kept(root, capsys):
    cleanup._read_retention.return_value = {"7": 0}
    channel = root / "demo" / "7"
    _put(channel, "history-20261210.jsonl")
    _put(channel, "history-20261211.jsonl")

    assert _run(capsys)[0] == 0

    assert _names(channel) == ["history-20261211.jsonl"]


@pytest.mark.parametrize(
    "today, deleted, kept",
    [
        (date(2026, 3, 31), "20260227", ["20260228", "20260301"]),
        (date(2028, 3, 31), "20280228", ["20280229", "20280301"]),
    ],
    ids=["february", "a leap february"],
)
def test_at_the_end_of_a_month_the_cutoff_is_the_last_day_of_the_shorter_one(root, capsys, today, deleted, kept):
    channel = root / "demo" / "7"
    for day in [deleted, *kept]:
        _put(channel, f"history-{day}.jsonl")

    with patch.object(cleanup, "_today", lambda: today):
        code, out, _ = _run(capsys)

    assert code == 0
    assert _names(channel) == [f"history-{day}.jsonl" for day in kept]
    assert _report(out)["deleted"] == 1


def test_each_channel_keeps_its_own_tenants_months(root, capsys):
    cleanup._read_retention.return_value = {"7": 1, "8": 24}
    _put(root, "demo", "7", "history-20250101.jsonl")
    _put(root, "demo", "8", "history-20250101.jsonl")

    code, out, _ = _run(capsys)

    assert code == 0
    assert _names(root / "demo" / "7") == []
    assert _names(root / "demo" / "8") == ["history-20250101.jsonl"]
    assert _report(out) == {"deleted": 1, "kept": 1, "untouched": 0, "failed": 0}


def test_a_retention_reaching_back_before_the_year_1_deletes_nothing_of_that_channel(root, capsys):
    cleanup._read_retention.return_value = {"7": 65535, "8": 1}
    _put(root, "demo", "7", "history-00010101.jsonl")
    _put(root, "demo", "7", "history-20000101.jsonl")
    _put(root, "demo", "8", "history-20000101.jsonl")

    code, out, err = _run(capsys)

    assert code == 0, err
    assert _names(root / "demo" / "7") == ["history-00010101.jsonl", "history-20000101.jsonl"]
    assert _names(root / "demo" / "8") == []
    assert _report(out) == {"deleted": 1, "kept": 2, "untouched": 0, "failed": 0}


def test_the_other_instances_files_are_neither_touched_nor_counted(root, capsys):
    other = _put(root, "production", "7", "history-20000101.jsonl")
    _put(root, "demo", "7", "history-20000101.jsonl")

    code, out, _ = _run(capsys)

    assert code == 0
    assert other.exists()
    assert _report(out) == {"deleted": 1, "kept": 0, "untouched": 0, "failed": 0}


def test_the_production_instance_cleans_its_own_directory(root, capsys):
    _put(root, "demo", "7", "history-20000101.jsonl")
    _put(root, "production", "7", "history-20000101.jsonl")

    with patch.object(settings, "chatbot_env", "production"):
        code, out, _ = _run(capsys)

    assert code == 0
    assert _names(root / "production" / "7") == []
    assert _names(root / "demo" / "7") == ["history-20000101.jsonl"]
    cleanup._read_retention.assert_called_once_with(settings.mysql_url, "production")


# --- what is left untouched


def test_what_it_does_not_recognise_is_left_and_counted_without_going_deeper(root, capsys):
    instance = root / "demo"
    channel = instance / "7"
    old = "history-20000101.jsonl"
    left = [
        _put(channel, "history-20001301.jsonl"),
        _put(channel, "history-2000101.jsonl"),
        _put(channel, "messages-20000101.jsonl"),
        _put(channel, "HISTORY-20000102.jsonl"),
        _put(channel, f"{old}.bak"),
        _put(channel, "notes.txt"),
        # A directory with a sync file's name, and a sync file inside it.
        _put(channel, old, old),
        # A channel the database does not have, counted once for its two files.
        _put(instance, "99", old),
        _put(instance, "99", "history-20000102.jsonl"),
        # Not a channel id as it is written.
        _put(instance, "007", old),
        # A file where a channel's directory would be.
        _put(instance, old),
    ]
    (instance / "8").write_text("a file named as a channel", encoding="utf-8")

    code, out, err = _run(capsys)

    assert code == 0, err
    assert all(path.exists() for path in left)
    assert _report(out) == {"deleted": 0, "kept": 0, "untouched": 11, "failed": 0}


def _symlink(link, target, *, directory=False):
    try:
        os.symlink(target, link, target_is_directory=directory)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"symbolic links cannot be made here ({type(error).__name__})")


def test_symbolic_links_are_left_and_counted_and_not_followed(root, tmp_path_factory, capsys):
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    target_file = _put(elsewhere, "history-20000101.jsonl")
    target_dir = elsewhere / "channel"
    target_inside = _put(target_dir, "history-20000101.jsonl")
    channel = root / "demo" / "7"
    channel.mkdir(parents=True)
    _symlink(channel / "history-20000102.jsonl", target_file)
    # A link where channel 8's directory would be.
    _symlink(root / "demo" / "8", target_dir, directory=True)

    code, out, err = _run(capsys)

    assert code == 0, err
    assert (channel / "history-20000102.jsonl").is_symlink()
    assert target_file.exists() and target_inside.exists()
    assert (root / "demo" / "8").is_symlink()
    assert _report(out) == {"deleted": 0, "kept": 0, "untouched": 2, "failed": 0}


@pytest.mark.parametrize("missing", ["instance", "root"])
def test_no_directory_is_no_files(root, capsys, missing):
    if missing == "root":
        root.rmdir()
    else:
        _put(root, "production", "7", "history-20000101.jsonl")

    code, out, err = _run(capsys)

    assert code == 0, err
    assert _report(out) == {"deleted": 0, "kept": 0, "untouched": 0, "failed": 0}


def test_a_file_that_cannot_be_deleted_is_reported_and_the_rest_still_go(root, capsys):
    stuck = _put(root, "demo", "7", "history-20000101.jsonl")
    others = [
        _put(root, "demo", "7", "history-20000102.jsonl"),
        _put(root, "demo", "8", "smb_app_state_sync-20000101.jsonl"),
    ]
    real_unlink = os.unlink

    def unlink(path, *args, **kwargs):
        if os.fspath(path) == str(stuck):
            raise PermissionError(13, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    with patch.object(os, "unlink", unlink):
        code, out, err = _run(capsys)

    assert code != 0
    assert stuck.exists()
    assert not any(path.exists() for path in others)
    assert _report(out) == {"deleted": 2, "kept": 0, "untouched": 0, "failed": 1}
    assert "7/history-20000101.jsonl" in err and "PermissionError" in err


def test_a_channels_directory_that_cannot_be_read_stops_it(root, capsys):
    # Unlike the daily cleanup, which goes on to the next channel (CHAT-TASK-136).
    unreadable = root / "demo" / "7"
    kept = _put(unreadable, "history-20000101.jsonl")
    _put(root, "demo", "8", "history-20000101.jsonl")
    real_scandir = os.scandir

    def scandir(path=".", *args, **kwargs):
        if os.fspath(path) == str(unreadable):
            raise PermissionError(13, "Permission denied")
        return real_scandir(path, *args, **kwargs)

    with patch.object(os, "scandir", scandir):
        code, out, err = _run(capsys)

    assert code == 1
    assert kept.exists()
    assert out == ""
    assert err == f"{cleanup.PROG}: error: stopped by PermissionError; run it again to finish\n"


# --- refusals: nothing is deleted


def _nothing_deleted(root, capsys) -> str:
    old = _put(root, "demo", "7", "history-20000101.jsonl")

    code, out, err = _run(capsys)

    assert code != 0
    assert old.exists()
    assert out == ""
    assert "nothing was deleted" in err
    return err


def test_a_database_recorded_as_another_instance_is_refused(root, capsys):
    cleanup._read_retention.side_effect = db.InstanceError(
        f"this database belongs to the production instance but {db.ENV_VAR}=demo; refusing to use it"
    )

    err = _nothing_deleted(root, capsys)

    assert "production instance" in err


@pytest.mark.parametrize("error", [ConnectionError("lost"), RuntimeError("anything")])
def test_a_read_that_fails_deletes_nothing(root, capsys, error):
    cleanup._read_retention.side_effect = error

    err = _nothing_deleted(root, capsys)

    assert type(error).__name__ in err


@pytest.mark.parametrize("env", ["", "staging"])
def test_an_instance_that_is_not_named_is_refused_before_anything_is_read(root, capsys, env):
    with patch.object(settings, "chatbot_env", env):
        err = _nothing_deleted(root, capsys)

    cleanup._read_retention.assert_not_called()
    assert db.ENV_VAR in err


def test_the_channels_are_read_from_the_settings_database(root, capsys):
    with patch.object(settings, "mysql_url", "mysql://app:pw@db:3306/chatbot"):
        assert _run(capsys)[0] == 0

    cleanup._read_retention.assert_called_once_with("mysql://app:pw@db:3306/chatbot", "demo")


def test_a_database_that_cannot_be_reached_deletes_nothing_and_its_url_is_not_shown(tmp_path, capsys):
    url = "mysql://app:pw-not-real@127.0.0.1:1/chatbot"
    old = _put(tmp_path, "demo", "7", "history-20000101.jsonl")
    with patch.object(settings, "coexistence_dir", str(tmp_path)), \
            patch.object(settings, "chatbot_env", "demo"), \
            patch.object(settings, "mysql_url", url):
        code, out, err = _run(capsys)

    assert code != 0
    assert old.exists()
    assert "nothing was deleted" in err
    assert "pw-not-real" not in out + err


# --- against the migrated database


@pytest.fixture
def seeded_root(seeded, tmp_path):
    with patch.object(settings, "coexistence_dir", str(tmp_path)), \
            patch.object(cleanup, "_today", lambda: TODAY):
        yield seeded, tmp_path


@pytest.mark.integration
def test_on_the_seeded_database_every_channel_keeps_its_tenants_months(seeded_root, capsys):
    url, root = seeded_root
    _copy_channel(url, OTHER_PNID)
    first = _row(url, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))["id"]
    second = _row(url, "SELECT id FROM channel WHERE phone_number_id = %s", (OTHER_PNID,))["id"]
    # Read whatever the channel's and the tenant's status.
    _execute(url, "UPDATE channel SET status = 'disabled' WHERE phone_number_id = %s", (OTHER_PNID,))
    _execute(url, "UPDATE tenant SET status = 'suspended', retention_months = 2")
    # Two months back from 11 December is 11 October.
    for channel in (first, second):
        _put(root, "demo", str(channel), "history-20261010.jsonl")
        _put(root, "demo", str(channel), "history-20261011.jsonl")
    _put(root, "demo", str(second + 1000), "history-20000101.jsonl")

    code, out, err = _run(capsys)

    assert code == 0, err
    for channel in (first, second):
        assert _names(root / "demo" / str(channel)) == ["history-20261011.jsonl"]
    assert _report(out) == {"deleted": 2, "kept": 2, "untouched": 1, "failed": 0}


@pytest.mark.integration
def test_on_the_seeded_demo_database_the_production_instance_is_refused(seeded_root, capsys):
    url, root = seeded_root
    channel = _row(url, "SELECT id FROM channel WHERE phone_number_id = %s", (PNID,))["id"]
    old = _put(root, "production", str(channel), "history-20000101.jsonl")

    with patch.object(settings, "chatbot_env", "production"):
        code, out, err = _run(capsys)

    assert code != 0
    assert old.exists()
    assert "demo instance" in err and "nothing was deleted" in err
