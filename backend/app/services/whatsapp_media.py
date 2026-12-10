from __future__ import annotations

from typing import NamedTuple

import httpx

from app.config import settings
from app.services.whatsapp import GRAPH_API_BASE, send_raw, sending_channel
from app.tenancy.resolve import ChannelUnavailable, ResolvedChannel

# Media transfers move real files, not a few hundred bytes of JSON, so they get
# a longer leash than the 10s the messages endpoint runs on.
MEDIA_TIMEOUT_SECONDS = 30


class Media(NamedTuple):
    content: bytes
    mime_type: str


class MediaError(RuntimeError):
    """Anything that stopped a file moving between us and Meta.

    The same boundary `JsonApiClient` draws in front of the back offices, for the
    same reason: without it every caller has to remember that this module talks
    to the network through httpx, and the first one to forget lets a
    `ConnectError` out of a tool and into the customer's chat as a dead bot.
    """


class MediaTooLargeError(MediaError):
    """Meta accepts attachments far bigger than we can usefully hand to the model."""


# Everything httpx can throw at a caller that reads its response whole. Same list
# `api_client` keeps for the same reason: `InvalidURL` does not derive from
# `HTTPError`, so a malformed phone number id escapes a naive catch.
TRANSPORT_ERRORS = (httpx.HTTPError, httpx.InvalidURL)


def _channel(channel: ResolvedChannel | None) -> ResolvedChannel:
    """`whatsapp.sending_channel`, its ChannelUnavailable as a MediaError for the callers' net.

    The same order as there: `channel`, the turn's channel, the demo number's.
    So a file a tool uploads mid-turn (erp's invoice) goes up on the number the
    message came in on. Resolved before any request, as there: the cause says
    nothing left here.
    """
    try:
        return sending_channel(channel)
    except ChannelUnavailable as exc:
        raise MediaError(f"no channel to move media on: {exc}") from exc


def _auth_headers(channel: ResolvedChannel) -> dict[str, str]:
    return {"Authorization": f"Bearer {channel.business_token}"}


def _media_url(channel: ResolvedChannel) -> str:
    return f"{GRAPH_API_BASE}/{channel.phone_number_id}/media"


def _get(url: str, channel: ResolvedChannel) -> httpx.Response:
    try:
        response = httpx.get(url, headers=_auth_headers(channel), timeout=MEDIA_TIMEOUT_SECONDS)
        response.raise_for_status()
    except TRANSPORT_ERRORS as exc:
        raise MediaError(f"GET {url} failed: {exc}") from exc
    return response


def _json(response: httpx.Response) -> dict:
    """Meta's answer, or a MediaError if something in front of it answered instead."""
    try:
        return response.json()
    except ValueError as exc:
        raise MediaError(f"media endpoint did not answer with JSON: {exc}") from exc


def fetch_media(
    media_id: str, max_bytes: int | None = None, channel: ResolvedChannel | None = None
) -> Media:
    """Download an inbound attachment. Two hops: metadata for the URL, then the bytes.

    `max_bytes` defaults to the cap a photo is held to, because what the model
    will accept differs by kind: five megabytes is Anthropic's limit for one
    image and nowhere near its limit for a PDF, and holding a customer's own
    price list to the picture cap would refuse the very file scene 2b is about.

    Both hops carry `channel`'s token; see `whatsapp.sending_channel` for none.
    """
    channel = _channel(channel)
    limit = settings.whatsapp_media_max_bytes if max_bytes is None else max_bytes
    meta = _json(_get(f"{GRAPH_API_BASE}/{media_id}", channel))
    download_url = meta.get("url")
    if not download_url:
        raise MediaError(f"media {media_id} has no download url")

    file_size = int(meta.get("file_size") or 0)
    if file_size > limit:
        raise MediaTooLargeError(
            f"media {media_id} is {file_size} bytes, over the {limit} byte limit"
        )

    # The lookup URL is short-lived and, unlike a normal CDN link, still wants the token.
    binary_response = _get(download_url, channel)

    mime_type = meta.get("mime_type") or binary_response.headers.get(
        "content-type", "application/octet-stream"
    )
    return Media(content=binary_response.content, mime_type=mime_type)


def upload_media(
    content: bytes, mime_type: str, filename: str, channel: ResolvedChannel | None = None
) -> str:
    """Hand Meta a file and get back the media_id an outbound message attaches by reference.

    Uploaded to `channel`'s number with its token; see `whatsapp.sending_channel` for none.
    """
    channel = _channel(channel)
    try:
        response = httpx.post(
            _media_url(channel),
            headers=_auth_headers(channel),
            data={"messaging_product": "whatsapp", "type": mime_type},
            files={"file": (filename, content, mime_type)},
            timeout=MEDIA_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
    except TRANSPORT_ERRORS as exc:
        raise MediaError(f"uploading {filename} failed: {exc}") from exc

    media_id = _json(response).get("id")
    if not media_id:
        raise MediaError(f"upload of {filename} returned no media id")
    return media_id


def send_message(payload: dict, channel: ResolvedChannel | None = None) -> httpx.Response:
    """Send on our own initiative (pushes, follow-ups).

    Replies to an inbound message keep going through the webhook's synchronous path;
    this is the same endpoint, named for the caller that has no request to reply to.
    ChannelUnavailable is raised as `send_raw` raises it.
    """
    if channel is None:
        return send_raw(payload)
    return send_raw(payload, channel=channel)
