"""The originals' module without a database (CHAT-TASK-146, DESIGN_FULL_RECORD.md 4.1 M-1 to M-6).

What a message carries, what the first bytes say, where a file goes, the
download from Meta -- through httpx.MockTransport, into the test's temporary
directory -- the guards before anything is claimed, the thread and the check
before switching on. The rows are tests/test_message_media_db.py's. The clock,
the five minutes and the free space are stand-ins: nothing here waits for them.
Numbers, names and tokens are plainly examples.
"""
import logging
import os
import stat
import threading
import time
from datetime import datetime, timedelta

import httpx
import pytest

from app.config import Settings, settings
from app.services import message_media
from app.tenancy import db as tenancy_db
from app.tenancy import resolve

NOW = datetime(2026, 12, 25, 10, 0, 0)
PHONE = "60123450146"
TOKEN = "EAAG-token-for-the-tests"
FILENAME = "Passport of Tan Ah Kow.pdf"
DOWNLOAD = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=146&ext=1&hash=secretish"
ELSEWHERE = "https://elsewhere.example/steal"
STORAGE = "2026-12/" + "a1" * 16
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(range(256)) * 40

CHANNEL = resolve.ResolvedChannel(
    id=7,
    phone_number_id="111000146",
    status="active",
    tenant_id=3,
    tenant_slug="acuven",
    tenant_status="active",
    app_id="1000000001",
    business_token=TOKEN,
    app_secret="not-a-real-secret",
)


@pytest.fixture(autouse=True)
def media_dir(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    monkeypatch.setattr(settings, "media_dir", str(root))
    monkeypatch.setattr(settings, "chatbot_env", "demo")
    monkeypatch.setattr(message_media, "clock", lambda: NOW)
    monkeypatch.setattr(message_media, "free_bytes", lambda path: 50 * 1024**3)
    monkeypatch.setattr(message_media, "_last_said", {})
    monkeypatch.setattr(message_media, "transport", None)
    return root


class Meta:
    """Meta's two hops: the media id's answer, then the file; every request kept."""

    def __init__(self, content=JPEG, meta=None, download=None):
        self.requests: list[httpx.Request] = []
        self.content = content
        self.meta = {"url": DOWNLOAD, "mime_type": "image/jpeg", "file_size": len(content)} if meta is None else meta
        self.download = download

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "graph.facebook.com":
            if isinstance(self.meta, httpx.Response):
                return self.meta
            return httpx.Response(200, json=self.meta)
        if request.url.host == "lookaside.fbsbx.com":
            if self.download is not None:
                return self.download(request)
            return httpx.Response(200, content=self.content)
        return httpx.Response(200, content=b"elsewhere")

    def hosts(self) -> list[str]:
        return [request.url.host for request in self.requests]


@pytest.fixture
def meta(monkeypatch):
    def install(**kwargs) -> Meta:
        fake = Meta(**kwargs)
        monkeypatch.setattr(message_media, "transport", httpx.MockTransport(fake))
        return fake

    return install


class Chunks(httpx.SyncByteStream):
    """A body given chunk by chunk; `then` is raised after the last, `seen` called before each."""

    def __init__(self, chunks, then=None, seen=None):
        self.chunks, self.then, self.seen = chunks, then, seen

    def __iter__(self):
        for index, chunk in enumerate(self.chunks):
            if self.seen is not None:
                self.seen(index)
            yield chunk
        if self.then is not None:
            raise self.then


def _files(root) -> list[str]:
    return sorted(str(path.relative_to(root)).replace(os.sep, "/") for path in root.rglob("*") if path.is_file())


def _final():
    return message_media.path_of(CHANNEL.id, STORAGE)


def _download(room=None, kind="image"):
    return message_media._download(CHANNEL, "1234567890", kind, _final(), room=room)


# --- what a message carries -----------------------------------------------------------------


def _inbound(kind, block):
    return {"from": PHONE, "id": "wamid.in", "timestamp": "1766628000", "type": kind, kind: block}


def _echo(kind, block):
    return {"from": "60111000146", "to": PHONE, "id": "wamid.echo", "type": kind, kind: block}


def _sent(kind, block):
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": PHONE, "type": kind, kind: block}


@pytest.mark.parametrize("kind", message_media.KINDS)
@pytest.mark.parametrize("shape", [_inbound, _echo, _sent])
def test_every_kind_of_original_is_read_from_each_kind_of_message(kind, shape):
    block = {"id": "1234567890", "mime_type": "image/webp", "sha256": "abc"}
    if kind == "document":
        block["filename"] = FILENAME

    media = message_media.media_of(shape(kind, block))

    filename = FILENAME if kind == "document" else None
    assert media == message_media.Media(kind, "1234567890", "image/webp", filename)


def test_what_we_send_carries_no_type_and_is_read_without_one():
    assert message_media.media_of(_sent("document", {"id": "998877", "filename": FILENAME})) == message_media.Media(
        "document", "998877", None, FILENAME
    )


@pytest.mark.parametrize(
    "message",
    [
        None,
        "image",
        [],
        _inbound("text", {"body": "hi"}),
        _inbound("location", {"latitude": 3.1, "longitude": 101.6, "id": "1"}),
        _inbound("contacts", {"id": "1"}),
        _inbound("reaction", {"id": "1", "emoji": "x"}),
        {"type": "image"},
        _inbound("image", "1234567890"),
        _inbound("image", {"mime_type": "image/jpeg"}),
        _inbound("image", {"id": 1234567890}),
        _inbound("image", {"id": ""}),
        _inbound("image", {"id": "../../me"}),
        _inbound("image", {"id": "1" * 256}),
        {"type": ["image"], "image": {"id": "1"}},
    ],
)
def test_anything_else_carries_none(message):
    assert message_media.media_of(message) is None


def test_a_long_file_name_is_cut_to_255_characters_and_a_blank_one_is_none():
    long = message_media.media_of(_inbound("document", {"id": "1", "filename": "名" * 300}))
    blank = message_media.media_of(_inbound("document", {"id": "1", "filename": "  ", "mime_type": 5}))

    assert long.filename == "名" * 255
    assert (blank.filename, blank.mime_type) == (None, None)


# --- what the first bytes say ---------------------------------------------------------------


def _ftyp(brand: bytes) -> bytes:
    return b"\x00\x00\x00\x20ftyp" + brand + b"\x00\x00\x02\x00isomiso2"


@pytest.mark.parametrize(
    ("head", "kind", "expected"),
    [
        (JPEG, "image", "image/jpeg"),
        (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", "image", "image/png"),
        (b"RIFF\x24\x00\x00\x00WEBPVP8 ", "sticker", "image/webp"),
        (b"OggS\x00\x02\x00\x00\x00\x00\x00\x00", "audio", "audio/ogg"),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00", "audio", "audio/mpeg"),
        (b"\xff\xfb\x90\x64\x00\x00\x00\x00", "audio", "audio/mpeg"),
        (b"\xff\xf1\x50\x80\x02\x1f\xfc", "audio", "audio/aac"),
        (_ftyp(b"M4A "), "audio", "audio/mp4"),
        (_ftyp(b"isom"), "video", "video/mp4"),
        (_ftyp(b"mp42"), "document", "video/mp4"),
    ],
)
def test_each_recognised_type(head, kind, expected):
    assert message_media.sniff(head[:16], kind) == expected


@pytest.mark.parametrize(
    "head",
    [
        b"<!DOCTYPE html><script>alert(1)</script>",
        _ftyp(b"qt  "),
        _ftyp(b"3gp4"),
        b"#!AMR\n\x3c\x91\x17\x16",
        b"%PDF-1.7\n",
        b"",
        b"\xff",
    ],
)
def test_anything_else_is_an_octet_stream(head):
    assert message_media.sniff(head[:16], "video") == message_media.OCTET_STREAM


def test_the_recognised_types_are_the_list_the_page_shows():
    assert message_media.RECOGNISED_TYPES == (
        "image/jpeg",
        "image/png",
        "image/webp",
        "audio/ogg",
        "audio/mpeg",
        "audio/aac",
        "audio/mp4",
        "video/mp4",
    )


def test_a_web_page_sent_as_a_photo_is_kept_as_an_octet_stream(meta, media_dir):
    page = b"<html><body><script>document.cookie</script></body></html>"
    meta(content=page, meta={"url": DOWNLOAD, "mime_type": "image/png", "file_size": len(page)})

    fetched = _download()

    assert fetched == message_media.Fetched(len(page), message_media.OCTET_STREAM)


# --- where the files are --------------------------------------------------------------------


def test_a_file_is_under_the_instance_the_channel_and_the_month(media_dir):
    assert message_media.instance_dir() == media_dir / "demo"
    assert _final() == media_dir / "demo" / "7" / "2026-12" / ("a1" * 16)


@pytest.mark.parametrize(
    "name",
    [
        "2026-13/" + "a" * 32,
        "2026-12/" + "A" * 32,
        "2026-12/" + "a" * 31,
        "2026-12\\" + "a" * 32,
        "../2026-12/" + "a" * 32,
        "2026-12/" + "a" * 32 + ".1234abcd.part",
        "a" * 32,
        None,
    ],
)
def test_a_name_not_of_ours_is_refused(name):
    assert not message_media.is_stored_name(name)
    with pytest.raises(ValueError):
        message_media.path_of(CHANNEL.id, name)


def test_the_two_kinds_of_name():
    assert message_media.is_stored_name(STORAGE)
    assert not message_media.is_partial_name(STORAGE)
    assert message_media.is_partial_name(STORAGE + ".0f1e2d3c.part")
    assert not message_media.is_partial_name(STORAGE + ".0f1e2d3.part")
    assert not message_media.is_partial_name(STORAGE + ".0f1e2d3c")


@pytest.mark.parametrize("channel_id", [0, -1, True, "7"])
def test_a_channel_that_is_not_an_id_is_refused(channel_id):
    with pytest.raises(ValueError):
        message_media.path_of(channel_id, STORAGE)


def test_no_instance_is_no_directory(monkeypatch):
    monkeypatch.setattr(settings, "chatbot_env", "")

    with pytest.raises(tenancy_db.InstanceError):
        message_media.instance_dir()


# --- downloading ----------------------------------------------------------------------------


def test_the_original_is_written_whole_with_nothing_left_beside_it(meta, media_dir):
    fake = meta()

    fetched = _download()

    assert fetched == message_media.Fetched(len(JPEG), "image/jpeg")
    assert _final().read_bytes() == JPEG
    assert _files(media_dir) == ["demo/7/2026-12/" + "a1" * 16]
    assert [request.headers["authorization"] for request in fake.requests] == [f"Bearer {TOKEN}"] * 2
    assert str(fake.requests[0].url) == "https://graph.facebook.com/v20.0/1234567890"
    assert str(fake.requests[1].url) == DOWNLOAD


@pytest.mark.skipif(os.name != "posix", reason="the modes are POSIX's")
def test_the_directories_and_the_file_are_the_process_owners_alone(meta, media_dir):
    meta()

    _download()

    final = _final()
    for directory in (final.parent.parent.parent, final.parent.parent, final.parent):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(final.stat().st_mode) == 0o600


def test_no_media_dir_is_not_made_and_nothing_is_written(meta, media_dir):
    meta()
    media_dir.rmdir()

    with pytest.raises(FileNotFoundError):
        _download()

    assert not media_dir.exists()


def _not_fetched(media_dir) -> str:
    with pytest.raises(message_media._NotFetched) as refused:
        _download()
    assert _files(media_dir) == []
    return refused.value.reason


def test_an_address_that_is_not_https_is_not_asked(meta, media_dir):
    fake = meta(meta={"url": "http://lookaside.fbsbx.com/x", "file_size": 10})

    assert _not_fetched(media_dir) == "no https address"
    assert fake.hosts() == ["graph.facebook.com"]


def test_a_redirect_from_meta_is_not_followed(meta, media_dir):
    fake = meta(meta=httpx.Response(302, headers={"location": ELSEWHERE}))

    assert _not_fetched(media_dir) == "status 302"
    assert fake.hosts() == ["graph.facebook.com"]


def test_a_redirect_from_the_file_is_not_followed_and_the_token_goes_nowhere_else(meta, media_dir):
    fake = meta(download=lambda request: httpx.Response(307, headers={"location": ELSEWHERE}))

    assert _not_fetched(media_dir) == "status 307"
    assert fake.hosts() == ["graph.facebook.com", "lookaside.fbsbx.com"]


@pytest.mark.parametrize("status", [400, 401, 404, 500])
def test_an_error_status_is_not_fetched(meta, media_dir, status):
    meta(download=lambda request: httpx.Response(status, content=b"no"))

    assert _not_fetched(media_dir) == f"status {status}"


def test_an_error_status_from_meta_is_not_fetched(meta, media_dir):
    meta(meta=httpx.Response(401, json={"error": {"message": "token expired"}}))

    assert _not_fetched(media_dir) == "status 401"


def test_meta_not_answering_json_is_not_fetched(meta, media_dir):
    meta(meta=httpx.Response(200, content=b"<html>"))

    assert _not_fetched(media_dir) == "not JSON"


def test_no_connection_is_not_fetched(monkeypatch, media_dir):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(message_media, "transport", httpx.MockTransport(refuse))

    assert _not_fetched(media_dir) == "ConnectError"


def test_a_download_broken_off_half_way_leaves_nothing(meta, media_dir):
    meta(download=lambda request: httpx.Response(200, stream=Chunks([JPEG[:1000]], then=httpx.ReadError("reset"))))

    assert _not_fetched(media_dir) == "ReadError"


def test_a_download_shorter_than_it_said_leaves_nothing(meta, media_dir):
    meta(
        download=lambda request: httpx.Response(
            200, headers={"content-length": str(len(JPEG))}, stream=Chunks([JPEG[:1000]])
        )
    )

    assert _not_fetched(media_dir) == "cut short"


def test_a_download_past_five_minutes_is_not_fetched(meta, media_dir, monkeypatch):
    moments = iter([0.0, 1.0, 2.0, 301.0])
    monkeypatch.setattr(message_media, "monotonic", lambda: next(moments))
    meta(download=lambda request: httpx.Response(200, stream=Chunks([JPEG[:1000], JPEG[1000:]])))

    assert _not_fetched(media_dir) == "timed out"


def test_meta_saying_more_than_100_mb_is_not_downloaded(meta, media_dir):
    fake = meta(meta={"url": DOWNLOAD, "file_size": message_media.MAX_BYTES + 1})

    with pytest.raises(message_media._TooLarge) as large:
        _download()

    assert large.value.reported == message_media.MAX_BYTES + 1
    assert fake.hosts() == ["graph.facebook.com"]
    assert _files(media_dir) == []


def test_more_than_meta_said_stops_at_the_limit(meta, media_dir, monkeypatch):
    monkeypatch.setattr(message_media, "MAX_BYTES", 5000)
    asked = []
    chunks = Chunks([JPEG[:3000], JPEG[3000:6000], JPEG[6000:9000]], seen=asked.append)
    meta(meta={"url": DOWNLOAD, "file_size": 100}, download=lambda request: httpx.Response(200, stream=chunks))

    with pytest.raises(message_media._TooLarge) as large:
        _download()

    assert large.value.reported is None
    assert asked == [0, 1]
    assert _files(media_dir) == []


def test_the_body_is_read_chunk_by_chunk_onto_the_disk(meta, media_dir):
    on_disk = []

    def seen(index):
        partial = [path for path in media_dir.rglob("*.part")]
        on_disk.append(partial[0].stat().st_size if partial else None)

    pieces = [JPEG[:4000], JPEG[4000:8000], JPEG[8000:]]
    meta(download=lambda request: httpx.Response(200, stream=Chunks(pieces, seen=seen)))

    _download()

    # Before each chunk, the ones before it are already in the temporary file.
    assert on_disk == [0, 4000, 8000]
    assert _final().read_bytes() == JPEG


def test_past_what_today_allows_stops_and_leaves_nothing(meta, media_dir):
    meta(meta={"url": DOWNLOAD}, download=lambda request: httpx.Response(200, stream=Chunks([JPEG[:3000]] * 3)))

    with pytest.raises(message_media._OverToday):
        _download(room=5000)

    assert _files(media_dir) == []


def test_meta_saying_more_than_today_allows_is_not_downloaded(meta, media_dir):
    fake = meta()

    with pytest.raises(message_media._OverToday):
        _download(room=len(JPEG) - 1)

    assert fake.hosts() == ["graph.facebook.com"]


def test_a_stop_asked_ends_after_the_chunk_and_leaves_nothing(meta, media_dir, monkeypatch):
    asked = []
    meta(download=lambda request: httpx.Response(200, stream=Chunks([JPEG[:3000]] * 3, seen=asked.append)))
    stopping = threading.Event()
    stopping.set()
    monkeypatch.setattr(message_media._local, "stopping", stopping, raising=False)

    with pytest.raises(message_media._Stopped):
        _download()

    assert asked == [0]
    assert _files(media_dir) == []


# --- what is logged -------------------------------------------------------------------------


def test_httpx_says_nothing_while_this_module_fetches_and_everything_elsewhere(meta, media_dir, caplog):
    meta()
    with caplog.at_level(logging.DEBUG):
        _download()
        quiet = caplog.text
        httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200))).get(ELSEWHERE)

    for secret in (DOWNLOAD, "lookaside", "secretish", TOKEN, "1234567890"):
        assert secret not in quiet
    assert ELSEWHERE in caplog.text


def test_the_filter_is_on_the_loggers_that_write_the_records():
    for name in message_media.HTTP_LOGGERS:
        assert message_media._QUIET in logging.getLogger(name).filters


# --- the retries ----------------------------------------------------------------------------


def test_the_retries_come_after_1_5_15_and_60_minutes_then_every_6_hours():
    delays = [message_media.retry_delay(attempts) for attempts in range(1, 8)]

    minutes = [delay / timedelta(minutes=1) for delay in delays]
    assert minutes == [1, 5, 15, 60, 360, 360, 360]


# --- the guards -----------------------------------------------------------------------------


@pytest.fixture
def no_database(monkeypatch):
    def refuse():
        raise AssertionError("the database was asked")

    monkeypatch.setattr(tenancy_db, "runtime_engine", refuse)


def test_less_than_5_gb_left_claims_nothing_and_says_so_once_in_10_minutes(monkeypatch, no_database, caplog):
    monkeypatch.setattr(message_media, "free_bytes", lambda path: 5 * 1024**3 - 1)

    with caplog.at_level(logging.INFO):
        first = message_media.fetch_due(NOW)
        message_media.fetch_due(NOW)
        monkeypatch.setattr(message_media, "clock", lambda: NOW + timedelta(minutes=9, seconds=59))
        message_media.fetch_due(NOW)
        monkeypatch.setattr(message_media, "clock", lambda: NOW + timedelta(minutes=10))
        message_media.fetch_due(NOW)

    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert first is None
    assert len(errors) == 2
    assert all("5 GB" in record.getMessage() for record in errors)


def test_no_media_dir_claims_nothing_makes_nothing_and_says_so(media_dir, no_database, caplog):
    media_dir.rmdir()

    with caplog.at_level(logging.INFO):
        assert message_media.fetch_due(NOW) is None
        assert message_media.fetch_due(NOW) is None

    assert not media_dir.exists()
    errors = [record.getMessage() for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1 and "MEDIA_DIR" in errors[0]


def test_registering_without_a_database_logs_and_does_not_raise(monkeypatch, caplog):
    monkeypatch.setattr(settings, "mysql_url", "")
    media = message_media.Media("document", "1234567890", "application/pdf", FILENAME)

    with caplog.at_level(logging.INFO):
        assert message_media.register(146, CHANNEL, media, NOW) is False

    assert "InstanceError" in caplog.text
    assert FILENAME not in caplog.text and PHONE not in caplog.text


# --- the thread -----------------------------------------------------------------------------


@pytest.fixture
def stopped():
    yield
    message_media.stop()


def test_switched_off_no_thread_is_started(monkeypatch, stopped):
    monkeypatch.setattr(settings, "media_store_enabled", False)

    assert message_media.start() is None
    assert not [thread for thread in threading.enumerate() if thread.name == "message-media"]


def _until(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "it did not happen"
        time.sleep(0.01)


def test_switched_on_a_thread_fetches_until_it_is_stopped(monkeypatch, stopped):
    monkeypatch.setattr(settings, "media_store_enabled", True)
    rounds = []
    monkeypatch.setattr(message_media, "fetch_due", lambda now: rounds.append(now))

    thread = message_media.start()

    assert thread.daemon and thread.is_alive()
    assert message_media.start() is thread
    _until(lambda: rounds)
    message_media.stop()
    assert not thread.is_alive()
    assert rounds[0] == NOW


def test_registering_wakes_the_thread(monkeypatch, stopped):
    monkeypatch.setattr(settings, "media_store_enabled", True)
    monkeypatch.setattr(message_media, "IDLE_SECONDS", 60.0)
    monkeypatch.setattr(message_media.operations, "transaction", lambda engine, work: None)
    monkeypatch.setattr(tenancy_db, "runtime_engine", lambda: None)
    rounds = []
    monkeypatch.setattr(message_media, "fetch_due", lambda now: rounds.append(now))
    message_media.start()
    _until(lambda: len(rounds) == 1)

    assert message_media.register(146, CHANNEL, message_media.Media("image", "1"), NOW)

    _until(lambda: len(rounds) == 2)


def test_an_error_is_logged_and_the_thread_lives_on(monkeypatch, stopped, caplog):
    monkeypatch.setattr(settings, "media_store_enabled", True)
    monkeypatch.setattr(message_media, "IDLE_SECONDS", 0.01)
    rounds = []

    def fail(now):
        rounds.append(now)
        raise RuntimeError(f"a customer {PHONE} in the words")

    monkeypatch.setattr(message_media, "fetch_due", fail)
    with caplog.at_level(logging.INFO):
        thread = message_media.start()
        _until(lambda: len(rounds) >= 3)

    assert thread.is_alive()
    assert "RuntimeError" in caplog.text and PHONE not in caplog.text


def test_no_media_dir_the_thread_says_so_once_makes_nothing_and_lives_on(media_dir, monkeypatch, stopped, caplog):
    monkeypatch.setattr(settings, "media_store_enabled", True)
    monkeypatch.setattr(message_media, "IDLE_SECONDS", 0.01)
    media_dir.rmdir()
    rounds = []
    disk_ready = message_media._disk_ready

    def counted():
        rounds.append(1)
        return disk_ready()

    monkeypatch.setattr(message_media, "_disk_ready", counted)
    with caplog.at_level(logging.INFO):
        thread = message_media.start()
        _until(lambda: len(rounds) >= 3)

    assert thread.is_alive()
    assert not media_dir.exists()
    errors = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert len(errors) == 1


# --- the check before switching on ----------------------------------------------------------


def test_the_switch_is_off_and_the_directory_is_data_media_by_default():
    assert Settings.model_fields["media_store_enabled"].default is False
    assert Settings.model_fields["media_dir"].default == "/data/media"


def test_switched_off_the_check_passes_whatever_media_dir_is(media_dir, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", False)
    media_dir.rmdir()

    message_media.check_configuration()


def test_switched_on_with_a_writable_media_dir_the_check_passes_and_leaves_nothing(media_dir, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", True)

    message_media.check_configuration()

    assert list(media_dir.iterdir()) == []


def test_switched_on_without_media_dir_the_check_fails_and_makes_nothing(media_dir, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", True)
    media_dir.rmdir()

    with pytest.raises(tenancy_db.InstanceError, match="MEDIA_DIR"):
        message_media.check_configuration()

    assert not media_dir.exists()


def test_switched_on_with_a_file_for_media_dir_the_check_fails(media_dir, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", True)
    media_dir.rmdir()
    media_dir.write_bytes(b"")

    with pytest.raises(tenancy_db.InstanceError):
        message_media.check_configuration()


def test_switched_on_with_media_dir_not_writable_the_check_fails(media_dir, monkeypatch):
    monkeypatch.setattr(settings, "media_store_enabled", True)

    def refuse(**kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(message_media, "mkstemp", refuse)

    with pytest.raises(tenancy_db.InstanceError, match="PermissionError"):
        message_media.check_configuration()
