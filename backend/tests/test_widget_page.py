"""The web chat's page and files (CHAT-TASK-170): `app.routers.widget_page`.

DESIGN_WEB_CHAT.md W-2, W-3, 5.3 and section 13's four names. The app is the
demo instance's; the channel is read from a dictionary in place of the
database, as in test_widget_api.py.
"""
import dataclasses
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import create_app
from app.routers import widget_page
from app.tenancy import resolve
from tests.test_widget_api import CHANNEL, SITE_KEY

PREFIX = widget_page.PREFIX
LOADER = f"{PREFIX}/loader.js"
FRAME = f"{PREFIX}/frame"
CHAT_JS = f"{PREFIX}/chat.js"
CHAT_CSS = f"{PREFIX}/chat.css"
NAMES = (LOADER, FRAME, CHAT_JS, CHAT_CSS)
COMMIT = "0123456789abcdef0123456789abcdef01234567"
ORIGINS = ("https://www.example.com", "https://shop.example.com:8443")

FRAME_POLICY = {
    "default-src": ["'none'"],
    "script-src": ["'self'"],
    "style-src": ["'self'"],
    "connect-src": ["'self'"],
    "base-uri": ["'none'"],
    "form-action": ["'none'"],
}


@pytest.fixture
def channels():
    """The channels by site_key, in place of the database; one that raises stands for one that cannot be read."""
    found = {SITE_KEY: dataclasses.replace(CHANNEL, allowed_origins=ORIGINS)}
    reads = []

    def read_web_channel(site_key):
        reads.append(site_key)
        value = found.get(site_key)
        if isinstance(value, Exception):
            raise value
        return value

    with patch.object(resolve, "read_web_channel", read_web_channel):
        yield found, reads


def _client(enabled: bool) -> TestClient:
    with patch.object(settings, "web_chat_enabled", enabled):
        app = create_app()
    return TestClient(app)


@pytest.fixture
def http(channels):
    with patch.object(settings, "git_sha", COMMIT):
        with _client(True) as client:
            yield client


def _policy(response) -> dict[str, list[str]]:
    policy = {}
    for directive in response.headers["content-security-policy"].split(";"):
        name, *values = directive.split()
        assert name not in policy, name
        policy[name] = values
    return policy


def _frame(http, **query):
    return http.get(FRAME, params={"site_key": SITE_KEY, "lang": "en", **query})


# --- the switch and the four names


def test_switched_off_every_name_is_a_404(channels):
    with _client(False) as client:
        for path in NAMES:
            assert client.get(path, params={"site_key": SITE_KEY}).status_code == 404, path
    assert channels[1] == []


def test_switched_on_each_name_has_its_type_and_nosniff(http):
    types = {
        LOADER: "text/javascript; charset=utf-8",
        FRAME: "text/html; charset=utf-8",
        CHAT_JS: "text/javascript; charset=utf-8",
        CHAT_CSS: "text/css; charset=utf-8",
    }
    for path, media_type in types.items():
        response = http.get(path, params={"site_key": SITE_KEY})
        assert response.status_code == 200, path
        assert response.headers["content-type"] == media_type, path
        assert response.headers["x-content-type-options"] == "nosniff", path


def test_the_files_are_the_ones_on_disk(http):
    for name in ("loader.js", "chat.js", "chat.css"):
        on_disk = (widget_page.FILES / name).read_text(encoding="utf-8")
        assert http.get(f"{PREFIX}/{name}").text == on_disk


@pytest.mark.parametrize(
    "path",
    [
        f"{PREFIX}/frame.html",
        f"{PREFIX}/loader",
        f"{PREFIX}/LOADER.JS",
        f"{PREFIX}/loader.js.map",
        f"{PREFIX}/",
        f"{PREFIX}/index.html",
        f"{PREFIX}/%2e%2e/routers/widget_page.py",
        f"{PREFIX}/..%2f..%2fconfig.py",
        f"{PREFIX}/%2e%2e%2f%2e%2e%2fmain.py",
        f"{PREFIX}/chat.js%00",
        f"{PREFIX}/sub/loader.js",
        "/widget/v2/loader.js",
        "/widget/loader.js",
    ],
)
def test_no_other_name_and_no_way_up_is_served(http, path):
    assert http.get(path).status_code == 404


def test_the_loader_is_cached_five_minutes(http):
    response = http.get(LOADER)
    assert response.headers["cache-control"] == "public, max-age=300"


@pytest.mark.parametrize("path", [CHAT_JS, CHAT_CSS])
def test_the_windows_files_are_cached_for_good_only_at_the_commit_running(http, path):
    assert http.get(path, params={"v": COMMIT}).headers["cache-control"] == "public, max-age=31536000, immutable"
    for query in ({}, {"v": "0" * 40}, {"v": COMMIT[:7]}, {"v": ""}, {"v": "unknown"}):
        response = http.get(path, params=query)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store", query


@pytest.mark.parametrize("commit", ["", "unknown", "  "])
@pytest.mark.parametrize("path", [CHAT_JS, CHAT_CSS])
def test_a_build_without_a_commit_is_never_cached_for_good(channels, path, commit):
    with patch.object(settings, "git_sha", commit), _client(True) as client:
        for v in ("", "unknown", commit):
            assert client.get(path, params={"v": v}).headers["cache-control"] == "no-store", v
        assert client.get(path).headers["cache-control"] == "no-store"
        page = client.get(FRAME, params={"site_key": SITE_KEY})
    assert "?v=unknown" in page.text


# --- the frame


def test_the_frames_policy_is_the_designs_with_the_channels_websites(http):
    response = _frame(http)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    policy = _policy(response)
    assert policy.pop("frame-ancestors") == list(ORIGINS)
    assert policy == FRAME_POLICY


def test_the_frame_names_the_commit_in_its_two_files(http):
    page = _frame(http).text
    assert f'href="chat.css?v={COMMIT}"' in page
    assert f'src="chat.js?v={COMMIT}"' in page
    assert widget_page.COMMIT not in page
    assert widget_page.COMMIT in (widget_page.FILES / "frame.html").read_text(encoding="utf-8")


def test_nothing_of_the_query_is_written_into_the_frame(http, channels):
    found, _ = channels
    marked = "ws_" + "a" * 24
    found[marked] = dataclasses.replace(CHANNEL, site_key=marked)
    marker = '"><script>alert(1)</script>'
    for query in ({"site_key": marked, "lang": f"zh{marker}"}, {"site_key": marked, "lang": "ms", "x": marker}):
        page = http.get(FRAME, params=query).text
        assert page == _frame(http).text
        assert "alert" not in page and "aaaa" not in page and "zh" not in page


def test_a_commit_with_markup_is_escaped_in_the_frame(channels):
    with patch.object(settings, "git_sha", '"><b>x'), _client(True) as client:
        page = client.get(FRAME, params={"site_key": SITE_KEY}).text
    assert "<b>" not in page
    assert "?v=%22%3E%3Cb%3Ex" in page


def _refused_with_no_ancestors(response, status):
    assert response.status_code == status
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    policy = _policy(response)
    assert policy.pop("frame-ancestors") == ["'none'"]
    assert policy == FRAME_POLICY
    assert "chat.js" not in response.text


def test_no_such_channel_is_a_404_embeddable_nowhere(http, channels):
    _refused_with_no_ancestors(_frame(http, site_key="ws_" + "f" * 24), 404)


@pytest.mark.parametrize("site_key", [None, "", "ws_short", "WS_0123456789ABCDEF01234567", SITE_KEY + "0", "<x>"])
def test_a_site_key_not_in_form_is_a_404_and_not_looked_up(http, channels, site_key):
    query = {} if site_key is None else {"site_key": site_key}
    _refused_with_no_ancestors(http.get(FRAME, params=query), 404)
    assert channels[1] == []


@pytest.mark.parametrize("change", [{"status": "disabled"}, {"tenant_status": "suspended"}])
def test_a_channel_or_tenant_not_active_is_a_404_embeddable_nowhere(http, channels, change):
    found, _ = channels
    found[SITE_KEY] = dataclasses.replace(found[SITE_KEY], **change)
    _refused_with_no_ancestors(_frame(http), 404)


def test_a_database_that_cannot_be_read_is_a_503_embeddable_nowhere(http, channels):
    found, _ = channels
    found[SITE_KEY] = resolve.ChannelUnavailable("cannot read the web chat channel (OperationalError)")
    _refused_with_no_ancestors(_frame(http), 503)


def test_a_channel_with_no_website_in_form_is_embeddable_nowhere(http, channels):
    found, _ = channels
    found[SITE_KEY] = dataclasses.replace(found[SITE_KEY], allowed_origins=("https://a.example; script-src *",))
    response = _frame(http)
    assert response.status_code == 200
    assert _policy(response)["frame-ancestors"] == ["'none'"]


def test_the_frame_policy_spells_each_directive_once():
    policy = widget_page.frame_policy("https://www.example.com")
    names = [directive.split()[0] for directive in policy.split("; ")]
    assert len(names) == len(set(names))
    assert names[0] == "default-src"
