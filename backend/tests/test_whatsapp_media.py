from pathlib import Path
from unittest.mock import Mock, patch

import httpx
import pytest

from app.config import settings
from app.services import whatsapp, whatsapp_media
from app.tenancy import resolve

MEDIA_ID = "media-abc-123"
DOWNLOAD_URL = "https://lookaside.fbsbx.com/whatsapp_business/attachments/?mid=media-abc-123"


def _json_response(payload: dict, headers: dict | None = None) -> Mock:
    response = Mock(spec=httpx.Response)
    response.json.return_value = payload
    response.headers = headers or {}
    response.raise_for_status.return_value = None
    return response


def _binary_response(content: bytes, content_type: str = "application/octet-stream") -> Mock:
    response = Mock(spec=httpx.Response)
    response.content = content
    response.headers = {"content-type": content_type}
    response.raise_for_status.return_value = None
    return response


def test_fetch_media_looks_up_metadata_then_downloads_with_token():
    meta = _json_response(
        {"url": DOWNLOAD_URL, "mime_type": "image/jpeg", "file_size": 2048}
    )
    binary = _binary_response(b"\xff\xd8\xff-jpeg-bytes")

    with patch.object(whatsapp_media.httpx, "get", side_effect=[meta, binary]) as mock_get:
        media = whatsapp_media.fetch_media(MEDIA_ID)

    lookup_call, download_call = mock_get.call_args_list
    assert lookup_call.args[0] == f"{whatsapp_media.GRAPH_API_BASE}/{MEDIA_ID}"
    assert download_call.args[0] == DOWNLOAD_URL
    # The CDN link is short-lived but still refuses an unauthenticated request.
    for call in (lookup_call, download_call):
        assert call.kwargs["headers"]["Authorization"].startswith("Bearer ")
        assert "Content-Type" not in call.kwargs["headers"]

    assert media.content == b"\xff\xd8\xff-jpeg-bytes"
    assert media.mime_type == "image/jpeg"


def test_fetch_media_falls_back_to_the_download_content_type():
    meta = _json_response({"url": DOWNLOAD_URL, "file_size": 10})
    binary = _binary_response(b"%PDF-1.7", content_type="application/pdf")

    with patch.object(whatsapp_media.httpx, "get", side_effect=[meta, binary]):
        media = whatsapp_media.fetch_media(MEDIA_ID)

    assert media.mime_type == "application/pdf"


def test_fetch_media_refuses_oversized_files_before_downloading():
    oversized = settings.whatsapp_media_max_bytes + 1
    meta = _json_response({"url": DOWNLOAD_URL, "mime_type": "video/mp4", "file_size": oversized})

    with patch.object(whatsapp_media.httpx, "get", side_effect=[meta]) as mock_get:
        with pytest.raises(whatsapp_media.MediaTooLargeError):
            whatsapp_media.fetch_media(MEDIA_ID)

    assert mock_get.call_count == 1  # never reached the download


def test_upload_media_posts_multipart_and_returns_the_id():
    with patch.object(
        whatsapp_media.httpx, "post", return_value=_json_response({"id": "uploaded-42"})
    ) as mock_post:
        media_id = whatsapp_media.upload_media(b"%PDF-1.7", "application/pdf", "invoice.pdf")

    assert media_id == "uploaded-42"
    assert mock_post.call_args.args[0] == (
        f"{whatsapp_media.GRAPH_API_BASE}/{settings.whatsapp_phone_number_id}/media"
    )
    assert mock_post.call_args.kwargs["data"]["messaging_product"] == "whatsapp"
    assert mock_post.call_args.kwargs["files"]["file"] == (
        "invoice.pdf",
        b"%PDF-1.7",
        "application/pdf",
    )
    headers = mock_post.call_args.kwargs["headers"]
    assert headers["Authorization"].startswith("Bearer ")
    # httpx sets the multipart boundary itself; forcing a Content-Type breaks the upload.
    assert "Content-Type" not in headers


def test_send_message_posts_the_payload_to_the_messages_endpoint():
    payload = {"messaging_product": "whatsapp", "to": "+60123456789", "type": "text"}

    # A real response, not a bare mock: send_message delegates to
    # `whatsapp.send_raw`, which now reads the status back and raises on a
    # refusal, and a MagicMock's `.is_error` is truthy.
    with patch.object(whatsapp_media.httpx, "post", return_value=httpx.Response(200)) as mock_post:
        whatsapp_media.send_message(payload)

    assert mock_post.call_args.args[0].endswith(
        f"/{settings.whatsapp_phone_number_id}/messages"
    )
    assert mock_post.call_args.kwargs["json"] == payload
    assert mock_post.call_args.kwargs["headers"]["Authorization"].startswith("Bearer ")


# -- each channel on its own number and token (CHAT-TASK-012) -------------------
#
# The credentials are short example values.


def _channel(phone_number_id: str, token: str) -> resolve.ResolvedChannel:
    return resolve.ResolvedChannel(
        id=int(phone_number_id[-2:]),
        phone_number_id=phone_number_id,
        status="active",
        tenant_id=1,
        tenant_slug="acme",
        tenant_status="active",
        app_id="1000000001",
        business_token=token,
        app_secret="demo-app-secret",
    )


ACME = _channel("3000000011", "demo-token-acme")
BETA = _channel("3000000022", "demo-token-beta")
PAYLOAD = {"messaging_product": "whatsapp", "to": "+60123456789", "type": "text", "text": {"body": "hi"}}


def test_each_channel_fetches_media_with_its_own_token():
    for channel, other in ((ACME, BETA), (BETA, ACME)):
        meta = _json_response({"url": DOWNLOAD_URL, "mime_type": "image/jpeg", "file_size": 10})
        with patch.object(whatsapp_media.httpx, "get", side_effect=[meta, _binary_response(b"jpeg")]) as mock_get:
            whatsapp_media.fetch_media(MEDIA_ID, channel=channel)

        assert len(mock_get.call_args_list) == 2
        for call in mock_get.call_args_list:
            assert call.kwargs["headers"]["Authorization"] == f"Bearer {channel.business_token}"
            assert other.business_token not in str(call)


def test_each_channel_uploads_to_its_own_number_with_its_own_token():
    for channel, other in ((ACME, BETA), (BETA, ACME)):
        with patch.object(
            whatsapp_media.httpx, "post", return_value=_json_response({"id": "uploaded-42"})
        ) as mock_post:
            whatsapp_media.upload_media(b"%PDF-1.7", "application/pdf", "invoice.pdf", channel=channel)

        assert mock_post.call_args.args[0] == f"{whatsapp_media.GRAPH_API_BASE}/{channel.phone_number_id}/media"
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {channel.business_token}"
        assert other.business_token not in str(mock_post.call_args)
        assert other.phone_number_id not in str(mock_post.call_args)


def test_each_channel_sends_a_message_on_its_own_number_with_its_own_token():
    for channel, other in ((ACME, BETA), (BETA, ACME)):
        with patch.object(whatsapp_media.httpx, "post", return_value=httpx.Response(200)) as mock_post:
            whatsapp_media.send_message(PAYLOAD, channel=channel)

        assert mock_post.call_args.args[0] == f"{whatsapp_media.GRAPH_API_BASE}/{channel.phone_number_id}/messages"
        assert mock_post.call_args.kwargs["headers"]["Authorization"] == f"Bearer {channel.business_token}"
        assert other.business_token not in str(mock_post.call_args)


def test_send_message_passes_a_channel_on_only_when_it_has_one():
    """Stand-ins for `send_raw` elsewhere take the payload alone."""
    with patch.object(whatsapp_media, "send_raw") as send_raw:
        whatsapp_media.send_message(PAYLOAD)
        whatsapp_media.send_message(PAYLOAD, channel=ACME)

    without, with_ = send_raw.call_args_list
    assert (without.args, without.kwargs) == ((PAYLOAD,), {})
    assert (with_.args, with_.kwargs) == ((PAYLOAD,), {"channel": ACME})


# -- without a channel and outside a turn on one: nothing (CHAT-TASK-029) --------


@pytest.mark.parametrize(
    "move",
    [
        pytest.param(lambda: whatsapp_media.fetch_media(MEDIA_ID), id="fetch_media"),
        pytest.param(lambda: whatsapp_media.upload_media(b"%PDF-1.7", "application/pdf", "a.pdf"), id="upload_media"),
    ],
)
def test_without_a_channel_or_a_turn_channel_media_is_a_media_error_and_nothing_is_requested(move):
    demo = _channel("3000000033", "demo-token-from-the-database")
    with resolve.serving(None), \
            patch.object(settings, "whatsapp_phone_number_id", demo.phone_number_id), \
            patch.object(resolve, "read_channel", Mock(return_value=demo)) as read, \
            patch.object(whatsapp_media.httpx, "get") as mock_get, \
            patch.object(whatsapp_media.httpx, "post") as mock_post:
        with pytest.raises(whatsapp_media.MediaError) as refused:
            move()

    mock_get.assert_not_called()
    mock_post.assert_not_called()
    read.assert_not_called()
    assert isinstance(refused.value.__cause__, resolve.ChannelUnavailable)
    assert "gave none" in str(refused.value)


def test_without_a_channel_or_a_turn_channel_send_message_raises_it_as_it_is():
    with resolve.serving(None), patch.object(whatsapp_media.httpx, "post") as mock_post:
        with pytest.raises(resolve.ChannelUnavailable) as refused:
            whatsapp_media.send_message(PAYLOAD)

    mock_post.assert_not_called()
    assert not isinstance(refused.value, (whatsapp_media.MediaError, whatsapp.WhatsAppSendError))
    assert "gave none" in str(refused.value)


# -- a web chat channel moves no media (CHAT-TASK-164) ----------------------------


WEB = resolve.ResolvedChannel(
    id=31,
    phone_number_id="",
    status="active",
    tenant_id=1,
    tenant_slug="acme",
    tenant_status="active",
    app_id="",
    business_token="",
    app_secret="",
    kind="webchat",
    site_key="ws_0123456789abcdef01234567",
)

MOVES = {
    "fetch_media": lambda **channel: whatsapp_media.fetch_media(MEDIA_ID, **channel),
    "upload_media": lambda **channel: whatsapp_media.upload_media(b"%PDF-1.7", "application/pdf", "a.pdf", **channel),
}


@pytest.mark.parametrize("given", [True, False], ids=["given", "the turn's"])
@pytest.mark.parametrize("move", list(MOVES.values()), ids=list(MOVES))
def test_a_web_chat_channel_is_a_media_error_and_nothing_is_requested(move, given):
    with resolve.serving(WEB), \
            patch.object(whatsapp_media.httpx, "get") as mock_get, \
            patch.object(whatsapp_media.httpx, "post") as mock_post:
        with pytest.raises(whatsapp_media.MediaError) as refused:
            move(**({"channel": WEB} if given else {}))

    mock_get.assert_not_called()
    mock_post.assert_not_called()
    assert isinstance(refused.value.__cause__, resolve.ChannelUnavailable)


@pytest.mark.parametrize("given", [True, False], ids=["given", "the turn's"])
def test_send_message_on_a_web_chat_channel_raises_and_requests_nothing(given):
    with resolve.serving(WEB), patch.object(whatsapp_media.httpx, "post") as mock_post:
        with pytest.raises(resolve.ChannelUnavailable):
            whatsapp_media.send_message(PAYLOAD, **({"channel": WEB} if given else {}))

    mock_post.assert_not_called()


def test_the_settings_token_is_no_longer_read_here():
    source = Path(whatsapp_media.__file__).read_text(encoding="utf-8")

    assert "whatsapp_access_token" not in source
    assert "whatsapp_phone_number_id" not in source
