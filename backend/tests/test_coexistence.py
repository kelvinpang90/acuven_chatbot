"""A coexistence number's sync, kept as Meta sent it (CHAT-TASK-022): `app.channels.coexistence.record`.

Written under a temporary COEXISTENCE_DIR, at a fixed moment in Kuala Lumpur's
offset. The channel is a stand-in with only what `record` reads.
"""
import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.channels import coexistence
from app.config import Settings, settings
from app.main import create_app
from app.tenancy import db

KL = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 11, 9, 30, tzinfo=KL)
CHANNEL = SimpleNamespace(id=7, phone_number_id="3000000007")
OTHER_CHANNEL = SimpleNamespace(id=8, phone_number_id="3000000008")
CUSTOMER = "60123450001"


def _history(*, value=None) -> dict:
    """One item of a callback entry's `changes`, shaped as Meta sends a history push."""
    if value is None:
        value = {
            "messaging_product": "whatsapp",
            "history": [
                {
                    "metadata": {"phase": 0, "chunk_order": 1, "progress": 100},
                    "threads": [{"id": CUSTOMER, "messages": [{"from": CUSTOMER, "text": {"body": "陈先生，明天见"}}]}],
                }
            ],
        }
    return {"field": "history", "value": value}


def _contacts() -> dict:
    return {
        "field": "smb_app_state_sync",
        "value": {"state_sync": [{"type": "contact", "contact": {"full_name": "Tan", "phone_number": CUSTOMER}}]},
    }


@pytest.fixture
def root(tmp_path):
    with patch.object(settings, "coexistence_dir", str(tmp_path)), \
            patch.object(settings, "chatbot_env", "demo"), \
            patch.object(coexistence, "_now", lambda: NOW):
        yield tmp_path


def _lines(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_the_directory_is_aichats_by_default():
    assert Settings.model_fields["coexistence_dir"].default == "/data/coexistence"


def test_starting_the_app_makes_no_directory(tmp_path):
    absent = tmp_path / "absent"
    with patch.object(settings, "coexistence_dir", str(absent)), patch.object(settings, "chatbot_env", "demo"):
        with TestClient(create_app()) as http:
            assert http.get("/health").status_code == 200

    assert not absent.exists()


def test_a_change_is_appended_whole_under_the_instance_and_channel(root):
    change = _history()

    path = coexistence.record("history", change, CHANNEL)

    assert path == root / "demo" / "7" / "history-20261211.jsonl"
    assert _lines(path) == [
        {"received_at": "2026-12-11T09:30:00+08:00", "phone_number_id": "3000000007", "change": change}
    ]
    assert datetime.fromisoformat(_lines(path)[0]["received_at"]).utcoffset() == timedelta(hours=8)


def test_the_line_keeps_its_non_ascii_characters_as_they_are(root):
    path = coexistence.record("history", _history(), CHANNEL)

    raw = path.read_bytes()
    assert "陈先生，明天见".encode("utf-8") in raw
    assert b"\\u" not in raw
    assert raw.endswith(b"\n") and raw.count(b"\n") == 1


def test_the_file_is_named_after_the_field_given_not_the_changes_own(root):
    path = coexistence.record("smb_app_state_sync", _history(), CHANNEL)

    assert path.name == "smb_app_state_sync-20261211.jsonl"
    assert _lines(path)[0]["change"]["field"] == "history"


def test_the_same_change_twice_is_two_lines(root):
    coexistence.record("smb_app_state_sync", _contacts(), CHANNEL)
    path = coexistence.record("smb_app_state_sync", _contacts(), CHANNEL)

    assert [line["change"] for line in _lines(path)] == [_contacts(), _contacts()]


def test_the_day_is_the_containers_local_one(root):
    # Ten past midnight in Kuala Lumpur is still the day before in UTC.
    with patch.object(coexistence, "_now", lambda: datetime(2026, 12, 12, 0, 10, tzinfo=KL)):
        path = coexistence.record("history", _history(), CHANNEL)

    assert path.name == "history-20261212.jsonl"


def test_the_moment_is_the_local_one_with_its_offset():
    moment = coexistence._now()

    assert moment.utcoffset() == datetime.now().astimezone().utcoffset()
    assert abs(moment - datetime.now(timezone.utc)) < timedelta(minutes=1)


@pytest.mark.parametrize("field", ["messages", "smb_message_echoes", "History", ""])
def test_a_field_that_is_not_a_sync_field_is_refused_and_nothing_is_written(root, field):
    with pytest.raises(ValueError):
        coexistence.record(field, _history(), CHANNEL)

    assert list(root.iterdir()) == []


def test_an_instance_that_is_not_named_writes_nothing(root):
    with patch.object(settings, "chatbot_env", ""):
        with pytest.raises(db.InstanceError):
            coexistence.record("history", _history(), CHANNEL)

    assert list(root.iterdir()) == []


def test_two_channels_and_two_instances_keep_their_own_files(root):
    first = coexistence.record("history", _history(), CHANNEL)
    second = coexistence.record("history", _contacts(), OTHER_CHANNEL)
    with patch.object(settings, "chatbot_env", "production"):
        third = coexistence.record("history", _history(value={"n": 3}), CHANNEL)

    assert (first, second, third) == (
        root / "demo" / "7" / "history-20261211.jsonl",
        root / "demo" / "8" / "history-20261211.jsonl",
        root / "production" / "7" / "history-20261211.jsonl",
    )
    assert [line["change"] for line in _lines(first)] == [_history()]
    assert [(line["phone_number_id"], line["change"]) for line in _lines(second)] == [("3000000008", _contacts())]
    assert [line["change"] for line in _lines(third)] == [_history(value={"n": 3})]


def test_many_threads_at_once_write_every_line_whole(root):
    threads, each = 8, 25
    # Bigger than one buffer, so a line is more than one write underneath.
    filler = "x" * 10_000

    def write(number):
        for index in range(each):
            coexistence.record("history", _history(value={"thread": number, "index": index, "filler": filler}), CHANNEL)

    workers = [threading.Thread(target=write, args=(number,)) for number in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()

    lines = _lines(root / "demo" / "7" / "history-20261211.jsonl")
    assert len(lines) == threads * each
    assert sorted((line["change"]["value"]["thread"], line["change"]["value"]["index"]) for line in lines) == [
        (number, index) for number in range(threads) for index in range(each)
    ]
    assert all(line["change"]["value"]["filler"] == filler for line in lines)


def test_half_a_line_left_by_a_failed_write_is_ended_before_the_next_one(root):
    path = root / "demo" / "7" / "history-20261211.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{"received_at": "2026-12-11T09:29:59+08:00", "change": {"fi')

    coexistence.record("history", _history(), CHANNEL)

    raw = path.read_bytes()
    assert raw.startswith(b'{"received_at": "2026-12-11T09:29:59+08:00", "change": {"fi\n{')
    assert json.loads(raw.splitlines()[1])["change"] == _history()
    assert raw.count(b"\n") == 2


def test_a_file_that_ends_in_a_whole_line_gets_no_empty_one(root):
    coexistence.record("history", _history(), CHANNEL)
    path = coexistence.record("history", _history(), CHANNEL)

    assert b"\n\n" not in path.read_bytes()
    assert len(_lines(path)) == 2


def test_the_line_is_synced_to_the_disk_before_it_returns(root):
    with patch.object(os, "fsync", wraps=os.fsync) as fsync:
        path = coexistence.record("history", _history(), CHANNEL)

    fsync.assert_called_once()
    assert len(_lines(path)) == 1


def test_a_sync_that_fails_is_raised(root):
    with patch.object(os, "fsync", side_effect=OSError(5, "Input/output error")):
        with pytest.raises(OSError):
            coexistence.record("history", _history(), CHANNEL)


def test_a_write_that_fails_is_raised(root):
    class Full:
        def __init__(self, real):
            self.real = real

        def __enter__(self):
            self.real.__enter__()
            return self

        def __exit__(self, *exc):
            return self.real.__exit__(*exc)

        def __getattr__(self, name):
            return getattr(self.real, name)

        def write(self, data):
            raise OSError(28, "No space left on device")

    # The module's own name for open, so nothing else in the process is affected.
    with patch.object(coexistence, "open", lambda *args, **kwargs: Full(open(*args, **kwargs)), create=True):
        with pytest.raises(OSError) as raised:
            coexistence.record("history", _history(), CHANNEL)

    assert raised.value.errno == 28


def test_a_directory_that_cannot_be_made_is_raised(root):
    (root / "demo").write_text("not a directory", encoding="utf-8")

    with pytest.raises(OSError):
        coexistence.record("history", _history(), CHANNEL)


def test_the_log_names_the_field_number_file_and_size_and_none_of_the_content(root, caplog):
    caplog.set_level(logging.DEBUG, logger=coexistence.__name__)

    path = coexistence.record("smb_app_state_sync", _contacts(), CHANNEL)

    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "smb_app_state_sync" in text
    assert "3000000007" in text
    assert path.name in text
    assert f"{len(path.read_bytes())} bytes" in text
    assert CUSTOMER not in text and "Tan" not in text
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def _sharing_off():
    return {"code": coexistence.HISTORY_SHARING_OFF, "title": "History sharing is turned off"}


@pytest.mark.parametrize(
    "value",
    [
        {"messaging_product": "whatsapp", "errors": [_sharing_off()]},
        {"messaging_product": "whatsapp", "history": [{"metadata": {"phase": 0}, "errors": [_sharing_off()]}]},
    ],
    ids=["value.errors", "value.history[].errors"],
)
def test_history_sharing_turned_off_is_kept_and_reported_as_an_error(root, caplog, value):
    caplog.set_level(logging.DEBUG, logger=coexistence.__name__)
    change = _history(value=value)

    path = coexistence.record("history", change, CHANNEL)

    assert _lines(path)[0]["change"] == change
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "2593109" in errors[0] and "24 hours" in errors[0] and "3000000007" in errors[0]


@pytest.mark.parametrize(
    "change",
    [
        "not a change",
        ["history"],
        {"field": "history"},
        {"field": "history", "value": ["errors"]},
        {"field": "history", "value": {"errors": "2593109"}},
        {"field": "history", "value": {"errors": {"code": 2593109}}},
        {"field": "history", "value": {"errors": [2593109, None, "x"]}},
        {"field": "history", "value": {"errors": [{"code": "2593109"}]}},
        {"field": "history", "value": {"errors": [{"code": 131000}]}},
        {"field": "history", "value": {"history": {"errors": [{"code": 2593109}]}}},
        {"field": "history", "value": {"history": [None, 3, {"errors": None}, {"errors": [{}]}]}},
    ],
)
def test_anything_else_is_no_error_code_and_is_kept(root, caplog, change):
    caplog.set_level(logging.DEBUG, logger=coexistence.__name__)

    path = coexistence.record("history", change, CHANNEL)

    assert _lines(path)[0]["change"] == change
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
