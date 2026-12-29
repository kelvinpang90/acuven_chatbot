"""A message's original in the workbench: what is shown in place, and the endpoint that gives it (CHAT-TASK-148).

DESIGN_FULL_RECORD.md 4.2. No database: `views.media` is stood in for, so
what is checked is which original is shown in place, the answer's type,
disposition, file name and headers, a range, the 404s and 422s, and that no
operation is counted. The file is written where `message_media.path_of` puts
it, under MEDIA_DIR in the test's temporary directory. Against a database is
tests/test_workbench_media_db.py's. Names and numbers are plainly examples.
"""
import logging
from unittest.mock import patch
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import create_app
from app.routers import workbench_desk
from app.services import message_media
from app.workbench import desk, sessions, views
from tests.test_workbench_api import BASE_URL, COOKIE, TOKEN, FakeSessions, _session

API = "/api/workbench/conversations"
SEEN = 7
CHANNEL = 4
PHONE = "60123450148"
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 4
STORAGE = "2026-12/" + "a" * 32
FILENAME = "receipt-of-60123450148.jpg"
SECURITY = {
    "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'none'; sandbox",
    "cache-control": "private, no-store",
}


def _found(message_id=11, *, kind="image", mime_type="image/jpeg", filename=FILENAME, storage=STORAGE):
    return views.StoredMedia(
        id=900 + message_id,
        message_id=message_id,
        channel_id=CHANNEL,
        kind=kind,
        filename=filename,
        mime_type=mime_type,
        storage_name=storage,
        inline=views.inline(kind, message_media.STORED, mime_type),
    )


class FakeOriginals:
    """`views.media` and `desk.touch`, in memory: every call, and the originals there are, by message id."""

    def __init__(self):
        self.found: dict[int, views.StoredMedia] = {11: _found()}
        self.calls: list[tuple] = []
        self.unavailable = False

    def media(self, viewer, conversation_id, message_id, *, now):
        self.calls.append(("media", conversation_id, message_id))
        if self.unavailable:
            raise views.ViewsUnavailable("cannot read the original (OperationalError, MySQL error 2003)")
        return self.found.get(message_id) if conversation_id == SEEN else None

    def touch(self, viewer, *, now):
        self.calls.append(("touch",))
        return True


@pytest.fixture
def fake(monkeypatch, tmp_path):
    stand_in = FakeSessions()
    for name in ("login", "current_session", "logout", "change_password"):
        monkeypatch.setattr(sessions, name, getattr(stand_in, name))
    stand_in.in_force[TOKEN] = _session()
    originals = FakeOriginals()
    monkeypatch.setattr(views, "media", originals.media)
    monkeypatch.setattr(desk, "touch", originals.touch)
    monkeypatch.setattr(settings, "media_dir", str(tmp_path))
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    _write(STORAGE, JPEG)
    return originals


@pytest.fixture
def client():
    with patch.object(settings, "workbench_enabled", True):
        return TestClient(create_app(), base_url=BASE_URL)


def _write(storage: str, content: bytes) -> None:
    path = message_media.path_of(CHANNEL, storage)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def _get(client, message_id=11, *, conversation=SEEN, token=TOKEN, params=None, headers=None):
    sent = {"Cookie": f"{COOKIE}={token}"} if token else {}
    sent.update(headers or {})
    client.cookies.clear()
    return client.get(f"{API}/{conversation}/messages/{message_id}/media", params=params, headers=sent)


def _secured(response) -> None:
    for name, value in SECURITY.items():
        assert response.headers.get_list(name) == [value], (response.status_code, name)


def _not_found(response) -> None:
    assert (response.status_code, response.json()) == (404, {"detail": "not_found"})
    assert response.headers["cache-control"] == "no-store"


# -- what is shown in place ------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, mime_type, shown",
    [
        ("image", "image/jpeg", True),
        ("image", "image/png", True),
        ("image", "image/webp", True),
        ("image", "application/octet-stream", False),  # a web page the customer said was a photo
        ("image", "audio/ogg", False),
        ("image", "image/gif", False),
        ("sticker", "image/webp", True),
        ("sticker", "video/mp4", False),
        ("audio", "audio/ogg", True),
        ("audio", "audio/mpeg", True),
        ("audio", "audio/aac", True),
        ("audio", "audio/mp4", True),
        ("audio", "video/mp4", False),
        ("audio", "application/octet-stream", False),
        ("video", "video/mp4", True),
        ("video", "audio/mp4", False),
        ("video", "application/octet-stream", False),
        ("document", "image/jpeg", False),  # a photo sent as a file
        ("document", "audio/ogg", False),
        ("document", "video/mp4", False),
        ("document", "application/octet-stream", False),
    ],
)
def test_what_is_shown_in_place_is_by_kind_and_the_type_recognised(kind, mime_type, shown):
    assert views.inline(kind, message_media.STORED, mime_type) is shown


@pytest.mark.parametrize("status", ["pending", "failed", "too_large", "expired"])
def test_only_a_stored_original_is_shown_in_place(status):
    assert views.inline("image", status, "image/jpeg") is False


def test_every_type_recognised_has_a_suffix():
    assert set(workbench_desk.SUFFIXES) == set(message_media.RECOGNISED_TYPES)


def test_no_repr_names_the_file_name_or_where_it_is():
    shown = views.MessageMedia("document", FILENAME, 1024, "stored", False)
    for value in (shown, _found()):
        assert FILENAME not in repr(value) and STORAGE not in repr(value)


# -- the answer -------------------------------------------------------------------------


def test_a_photo_is_given_in_place_as_it_is(client, fake):
    response = _get(client)
    assert response.status_code == 200
    assert response.content == JPEG
    assert response.headers["content-type"] == "image/jpeg"
    assert response.headers["content-disposition"] == f'inline; filename="{FILENAME}"'
    assert response.headers["accept-ranges"] == "bytes"
    _secured(response)
    assert fake.calls == [("media", SEEN, 11)]


def test_download_1_makes_a_photo_an_attachment(client, fake):
    response = _get(client, params={"download": "1"})
    assert response.status_code == 200 and response.content == JPEG
    assert response.headers["content-disposition"] == f'attachment; filename="{FILENAME}"'
    _secured(response)


@pytest.mark.parametrize("download", ["0", "", "true", "yes-QX7", ["1", "1"]])
def test_any_other_download_or_one_given_twice_is_422(client, fake, download):
    response = _get(client, params={"download": download})
    assert (response.status_code, response.json()) == (422, {"detail": "invalid_request"})
    assert response.headers["cache-control"] == "no-store" and "QX7" not in response.text
    assert fake.calls == []


@pytest.mark.parametrize(
    "kind, filename",
    [("image", "page.html"), ("document", "invoice.pdf"), ("document", "photo.jpg")],
    ids=["web-page-said-a-photo", "pdf", "photo-sent-as-a-file"],
)
def test_anything_not_shown_in_place_is_only_downloaded_as_an_octet_stream(client, fake, kind, filename):
    mime_type = "image/jpeg" if filename == "photo.jpg" else message_media.OCTET_STREAM
    fake.found[11] = _found(kind=kind, mime_type=mime_type, filename=filename)
    response = _get(client)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/octet-stream"
    assert response.headers["content-disposition"] == f'attachment; filename="{filename}"'
    _secured(response)


@pytest.mark.parametrize(
    "filename",
    ['say "hi".pdf', "two\nlines.pdf", "收据 十二月.pdf", 'a.pdf"; filename="evil.html', "x.pdf\r\nX-Injected: 1"],
)
def test_a_file_name_is_escaped_in_the_header(client, fake, filename):
    fake.found[11] = _found(kind="document", mime_type=message_media.OCTET_STREAM, filename=filename)
    response = _get(client)
    assert response.status_code == 200
    assert response.headers["content-disposition"] == f"attachment; filename*=utf-8''{quote(filename)}"
    assert "x-injected" not in response.headers


@pytest.mark.parametrize(
    "kind, mime_type, made",
    [
        ("image", "image/jpeg", "image-11.jpg"),
        ("image", "image/png", "image-11.png"),
        ("sticker", "image/webp", "sticker-11.webp"),
        ("audio", "audio/ogg", "audio-11.ogg"),
        ("audio", "audio/mpeg", "audio-11.mp3"),
        ("audio", "audio/aac", "audio-11.aac"),
        ("audio", "audio/mp4", "audio-11.m4a"),
        ("video", "video/mp4", "video-11.mp4"),
        ("document", "image/jpeg", "document-11.jpg"),
        ("document", message_media.OCTET_STREAM, "document-11"),
    ],
)
def test_without_the_customers_name_one_is_made_of_the_kind_the_id_and_the_type(client, fake, kind, mime_type, made):
    fake.found[11] = _found(kind=kind, mime_type=mime_type, filename=None)
    response = _get(client)
    assert response.status_code == 200
    assert response.headers["content-disposition"].endswith(f'; filename="{made}"')


# -- a range ------------------------------------------------------------------------------


def test_a_range_is_206_and_that_part(client, fake):
    response = _get(client, headers={"Range": "bytes=4-99"})
    assert response.status_code == 206
    assert response.content == JPEG[4:100]
    assert response.headers["content-range"] == f"bytes 4-99/{len(JPEG)}"
    _secured(response)


@pytest.mark.parametrize(
    "written, status",
    [(f"bytes={len(JPEG)}-{len(JPEG) + 10}", 416), ("items=0-10", 400)],
    ids=["past-the-end", "written-badly"],
)
def test_a_range_refused_carries_the_headers_too(client, fake, written, status):
    response = _get(client, headers={"Range": written})
    assert response.status_code == status
    assert JPEG[:4] not in response.content
    _secured(response)


# -- not there ------------------------------------------------------------------------------


def test_every_original_not_given_is_one_404(client, fake, caplog):
    fake.found[12] = _found(12, storage="2026-12/" + "b" * 32)  # its file never written
    fake.found[13] = _found(13, storage="../../etc/passwd")
    with caplog.at_level(logging.ERROR, logger=workbench_desk.__name__):
        answers = [
            _get(client, 99),
            _get(client, 11, conversation=8),
            _get(client, 12),
            _get(client, 13),
            _get(client, "0"),
            _get(client, "eleven"),
            _get(client, 11, conversation="9223372036854775808"),
        ]
    for response in answers:
        _not_found(response)
    assert len({(response.content, tuple(response.headers.items())) for response in answers}) == 1
    lines = [record.getMessage() for record in caplog.records if record.name == workbench_desk.__name__]
    assert lines == [
        "workbench: the original 912 is stored but its file is not there",
        "workbench: the original 913 is stored but its file is not there",
    ]
    for line in lines:
        assert PHONE not in line and FILENAME not in line and "bbbb" not in line and "passwd" not in line
    assert ("touch",) not in fake.calls


def test_without_a_session_it_is_401(client, fake):
    response = _get(client, token=None)
    assert (response.status_code, response.json()) == (401, {"detail": "not_authenticated"})
    assert fake.calls == []


def test_a_database_error_is_503(client, fake):
    fake.unavailable = True
    response = _get(client)
    assert (response.status_code, response.json()) == (503, {"detail": "database_unreachable"})


def test_giving_an_original_is_no_operation(client, fake):
    assert _get(client).status_code == 200
    assert _get(client, headers={"Range": "bytes=0-9"}).status_code == 206
    assert ("touch",) not in fake.calls


def test_the_switch_off_does_not_hide_what_was_stored(client, fake, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", False)
    response = _get(client)
    assert response.status_code == 200 and response.content == JPEG
