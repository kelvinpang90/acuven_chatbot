"""Opening an order link (CHAT-TASK-213, DESIGN_MORE_PACKS.md 12.5).

The shop's web site is an httpx MockTransport handed to `open_link`, so no
network is touched; each test says what the site answers at each address, and
looks at what was asked of it.
"""
import logging
import time

import httpx
import pytest

from app.integrations import acceptance, client, link_check, signing

HOST = "shop.example.com"
HOSTS = (HOST,)
LINK = f"https://{HOST}/cart?c=c_5f0c9b7e2a4d4c1f8e3b6a9d7c2e1f40"
# What the request may carry: nothing of the contract's, no cookie.
ALLOWED_HEADERS = {"host", "accept", "accept-encoding", "connection", "user-agent"}


@pytest.fixture(autouse=True)
def _fresh_pool():
    client.reset()
    yield
    client.reset()


class Site:
    """A web site: `answers` by address, each a response or a function making one; anything else is 404."""

    def __init__(self, answers=None):
        self.answers = dict(answers or {})
        self.requests: list[httpx.Request] = []

    def __call__(self) -> httpx.BaseTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.get(str(request.url), httpx.Response(404))
        return answer() if callable(answer) else answer

    @property
    def asked(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def _never():
    pytest.fail("nothing is sent")


def _to(location, code=302):
    return httpx.Response(code, headers={"Location": location})


def test_a_link_that_answers_200_is_opened_with_nothing_of_the_contract():
    site = Site({LINK: httpx.Response(200, content=b"<html>cart</html>")})

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.OPENED

    (request,) = site.requests
    assert request.method == "GET"
    assert set(request.headers.keys()) <= ALLOWED_HEADERS
    assert request.headers["user-agent"] == "AcuvenSupport-LinkCheck"
    for header in (signing.API_KEY_HEADER, signing.SIGNATURE_HEADER, signing.TIMESTAMP_HEADER,
                   signing.REQUEST_ID_HEADER, "authorization", "cookie"):
        assert header.lower() not in request.headers
    assert request.content == b""


@pytest.mark.parametrize(
    ("url", "hosts"),
    [
        (LINK, ()),
        (LINK, None),
        (LINK, ("pay.example.com",)),
        (LINK, ("example.com",)),
        (f"https://www.{HOST}/cart", HOSTS),
        (f"http://{HOST}/cart", HOSTS),
        (f"https://{HOST}:8443/cart", HOSTS),
        (f"https://user:pw@{HOST}/cart", HOSTS),
        ("not a link", HOSTS),
        (None, HOSTS),
        (42, HOSTS),
    ],
)
def test_a_link_not_on_a_host_registered_or_not_of_its_form_sends_nothing(url, hosts):
    assert link_check.open_link(url, hosts, transport_factory=_never) == acceptance.NOT_OPENED


def test_a_host_registered_is_compared_without_case():
    site = Site({LINK: httpx.Response(204)})

    assert link_check.open_link(LINK, ("Shop.Example.COM",), transport_factory=site) == acceptance.OPENED


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_up_to_three_redirects_on_a_host_registered_are_followed(code):
    pay = f"https://pay.{HOST}/pay"
    site = Site({
        LINK: _to(f"https://{HOST}/one", code),
        f"https://{HOST}/one": _to("/two?x=1", code),
        # Relative: from the address before it.
        f"https://{HOST}/two?x=1": _to(pay, code),
        pay: httpx.Response(200),
    })

    assert link_check.open_link(LINK, (HOST, f"pay.{HOST}"), transport_factory=site) == acceptance.OPENED
    assert site.asked == [LINK, f"https://{HOST}/one", f"https://{HOST}/two?x=1", pay]


def test_a_fourth_redirect_is_not_opened_and_not_followed():
    site = Site({
        LINK: _to(f"https://{HOST}/1"), f"https://{HOST}/1": _to(f"https://{HOST}/2"),
        f"https://{HOST}/2": _to(f"https://{HOST}/3"), f"https://{HOST}/3": _to(f"https://{HOST}/4"),
        f"https://{HOST}/4": httpx.Response(200),
    })

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.NOT_OPENED
    assert len(site.requests) == 4 and f"https://{HOST}/4" not in site.asked


def test_a_redirect_back_to_the_same_address_counts_each_time():
    site = Site({LINK: lambda: _to(LINK)})

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.NOT_OPENED
    assert site.asked == [LINK] * 4


@pytest.mark.parametrize("location", ["https://pay.example.net/cart", f"https://www.{HOST}/cart",
                                      "//pay.example.net/cart"])
def test_a_redirect_to_a_host_not_registered_goes_elsewhere_and_is_not_asked(location):
    site = Site({LINK: _to(location)})

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.ELSEWHERE
    assert site.asked == [LINK]


@pytest.mark.parametrize(
    "answer",
    [
        _to(f"http://{HOST}/cart"),
        _to(f"https://{HOST}:8443/cart"),
        _to(f"https://user@{HOST}/cart"),
        httpx.Response(302),
        _to("   "),
        _to("https://[not an address/"),
        # 3xx that are not redirects.
        _to(f"https://{HOST}/cart", 300),
        _to(f"https://{HOST}/cart", 304),
        httpx.Response(404),
        httpx.Response(410),
        httpx.Response(500),
        httpx.Response(503),
        httpx.Response(101),
    ],
)
def test_a_redirect_not_https_or_unreadable_and_any_status_not_2xx_are_not_opened(answer):
    site = Site({LINK: answer})

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.NOT_OPENED
    assert site.asked == [LINK]


def test_no_cookie_goes_from_one_request_to_the_next():
    site = Site({
        LINK: httpx.Response(302, headers={"Location": f"https://{HOST}/cart", "Set-Cookie": "session=abc; Secure"}),
        f"https://{HOST}/cart": httpx.Response(200),
    })

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.OPENED
    assert len(site.requests) == 2
    assert all("cookie" not in request.headers for request in site.requests)
    assert all(set(request.headers.keys()) <= ALLOWED_HEADERS for request in site.requests)


def test_no_proxy_is_read_from_the_environment_no_redirect_left_to_httpx_and_certificates_are_checked(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    monkeypatch.setenv("ALL_PROXY", "http://proxy.invalid:3128")
    made, transports = [], []
    real_client, real_transport = httpx.Client, httpx.HTTPTransport

    class Client(real_client):
        def __init__(self, *args, **kwargs):
            made.append(kwargs)
            super().__init__(*args, **kwargs)

    def transport(*args, **kwargs):
        transports.append(kwargs)
        return real_transport(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", Client)
    monkeypatch.setattr(httpx, "HTTPTransport", transport)
    site = Site({LINK: _to(f"https://{HOST}/cart"), f"https://{HOST}/cart": httpx.Response(200)})

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.OPENED
    assert len(made) == 2
    assert all(kwargs["trust_env"] is False and kwargs["follow_redirects"] is False for kwargs in made)
    link_check._default_transport()
    assert transports == [{"verify": True}]


def test_a_large_body_is_read_only_to_the_limit_and_opened():
    pulled = []

    def pieces():
        for _ in range(1000):
            pulled.append(1)
            yield b"x" * 1024

    site = Site({LINK: lambda: httpx.Response(200, content=pieces())})

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.OPENED
    assert len(pulled) == link_check.BODY_BYTES // 1024


def test_a_site_that_does_not_answer_in_the_time_is_not_opened(monkeypatch):
    monkeypatch.setattr(link_check, "TOTAL_SECONDS", 0.3)

    def late():
        time.sleep(1.5)
        return httpx.Response(200)

    site = Site({LINK: late})
    started = time.monotonic()

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.NOT_OPENED
    assert time.monotonic() - started < 1.2


def test_a_body_sent_slowly_past_the_time_is_not_opened(monkeypatch):
    monkeypatch.setattr(link_check, "TOTAL_SECONDS", 0.3)

    def slowly():
        for _ in range(40):
            time.sleep(0.05)
            yield b"x" * 10

    site = Site({LINK: lambda: httpx.Response(200, content=slowly())})
    started = time.monotonic()

    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.NOT_OPENED
    assert time.monotonic() - started < 1.2


def test_the_time_is_for_every_redirect_together(monkeypatch):
    monkeypatch.setattr(link_check, "TOTAL_SECONDS", 0.5)

    def slow(location):
        def answer():
            time.sleep(0.2)
            return _to(location)
        return answer

    site = Site({LINK: slow(f"https://{HOST}/1"), f"https://{HOST}/1": slow(f"https://{HOST}/2"),
                 f"https://{HOST}/2": slow(f"https://{HOST}/3"), f"https://{HOST}/3": httpx.Response(200)})

    # Each answers well within the whole time, and all of them together do not.
    assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.NOT_OPENED


def test_a_connection_refused_is_not_opened():
    def refused(request):
        raise httpx.ConnectError("refused")

    assert link_check.open_link(LINK, HOSTS, transport_factory=lambda: httpx.MockTransport(refused)) == \
        acceptance.NOT_OPENED


def test_the_address_is_never_logged(caplog):
    site = Site({LINK: _to(f"https://{HOST}/next?c=secret-cart"), f"https://{HOST}/next?c=secret-cart":
                 httpx.Response(200)})

    with caplog.at_level(logging.DEBUG):
        assert link_check.open_link(LINK, HOSTS, transport_factory=site) == acceptance.OPENED
        assert link_check.open_link(LINK, (), transport_factory=_never) == acceptance.NOT_OPENED

    assert "link check: opened after 1 redirects" in caplog.text
    for private in ("c_5f0c9b7e", "secret-cart", "/cart", "/next", HOST):
        assert private not in caplog.text
