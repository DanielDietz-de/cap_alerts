"""Public transport security contract."""

from unittest.mock import MagicMock

import pytest

from custom_components.cap_alerts.const import USER_AGENT
from custom_components.cap_alerts.providers import transport as t


@pytest.mark.parametrize(
    "url",
    [
        "http://maps.dwd.de/foo",
        "https://evil.example/",
        "https://127.0.0.1/",
        "https://user:pass@maps.dwd.de/",
        "https://maps.dwd.de:8443/",
        "https://maps.dwd.de/#fragment",
        "https://maps.dwd.de.evil.example/",
        "file:///etc/passwd",
        "https://maps.dwd.de:broken/",
    ],
)
def test_url_blocked(url):
    with pytest.raises(t.TransportError):
        t.validate_url(url, t.HOSTS["dwd"])


@pytest.mark.parametrize(
    "addr",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "::1",
        "::ffff:127.0.0.1",
        "fe80::1",
        "224.1.1.1",
        "invalid",
        "0.0.0.0",
    ],
)
def test_non_public_socket_blocked(addr):
    assert not t.public_address(addr)
    with pytest.raises(OSError):
        t.public_socket((2, 1, 6, "", (addr, 443)))


def test_public_destination():
    assert t.public_address("8.8.8.8")
    assert t.public_address("2606:4700:4700::1111")
    assert (
        str(t.validate_url("https://maps.dwd.de/x", t.HOSTS["dwd"]))
        == "https://maps.dwd.de/x"
    )


class Response:
    def __init__(self, status=200, headers=None, chunks=(b'{"ok":true}',)):
        self.status = status
        self.headers = headers or {}
        self.charset = None
        self.content = self
        self.chunks = chunks

    async def iter_chunked(self, size):
        for chunk in self.chunks:
            yield chunk

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


@pytest.mark.asyncio
async def test_anonymous_headers_and_bounded_body():
    client = MagicMock()
    client.get.return_value = Response()
    session = t.PublicSession(client, t.HOSTS["dwd"])
    async with session.get(
        "https://maps.dwd.de/x",
        headers={
            "Authorization": "secret",
            "Cookie": "id=123",
            "User-Agent": "tracking",
            "If-None-Match": "revision",
        },
        params={"x": "y"},
    ) as resp:
        assert await resp.json() == {"ok": True}
        assert await resp.text() == '{"ok":true}'
    kwargs = client.get.call_args.kwargs
    assert kwargs["headers"] == {
        "User-Agent": USER_AGENT,
        "Accept-Encoding": "identity",
        "If-None-Match": "revision",
    }
    assert kwargs["allow_redirects"] is False
    assert kwargs["params"] == {"x": "y"}


@pytest.mark.asyncio
async def test_redirect_to_untrusted_host_is_blocked():
    client = MagicMock()
    client.get.return_value = Response(302, {"Location": "https://evil.example/"})
    session = t.PublicSession(client, t.HOSTS["dwd"])
    with pytest.raises(t.TransportError):
        async with session.get("https://maps.dwd.de/x"):
            pytest.fail("untrusted redirect was accepted")
    assert client.get.call_count == 1


@pytest.mark.asyncio
async def test_redirect_to_reviewed_host_drops_conditionals():
    client = MagicMock()
    client.get.side_effect = [
        Response(302, {"Location": "https://opendata.dwd.de/x"}),
        Response(),
    ]
    session = t.PublicSession(client, t.HOSTS["dwd"])
    async with session.get(
        "https://maps.dwd.de/x", headers={"If-None-Match": "revision"}
    ) as resp:
        assert resp.status == 200
    assert "If-None-Match" not in client.get.call_args.kwargs["headers"]


@pytest.mark.asyncio
async def test_stream_and_announced_sizes(monkeypatch):
    monkeypatch.setattr(t, "MAX_WFS_BYTES", 8)
    client = MagicMock()
    session = t.PublicSession(client, t.HOSTS["dwd"])
    client.get.return_value = Response(chunks=(b"1234", b"56789"))
    with pytest.raises(t.TransportError):
        async with session.get("https://maps.dwd.de/x") as resp:
            await resp.read()
    client.get.return_value = Response(headers={"Content-Length": "9"})
    with pytest.raises(t.TransportError):
        async with session.get("https://maps.dwd.de/x"):
            pytest.fail("oversized response accepted")


@pytest.mark.asyncio
async def test_session_isolation_and_reuse(hass, monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(t, "_make_client", lambda _: client)
    a = t.async_get_clientsession(hass, "dwd")
    assert t.async_get_clientsession(hass, "dwd") is a
    assert t.async_get_clientsession(hass, "bbk") is not a
