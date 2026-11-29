"""Bounded public HTTPS for maintenance-only probes (no proxy or credentials)."""

from __future__ import annotations

import asyncio
import http.client
import ipaddress
import socket
import urllib.request
from urllib.parse import urlsplit

MAX_BODY = 32 * 1024 * 1024


def _is_public(host: str) -> bool:
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not addr.is_multicast and not addr.is_reserved


def _validate(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (443, None)
    ):
        raise ValueError("Public HTTPS endpoint required")


def _connect(address, timeout=None, source_address=None):
    host, port = address
    for family, kind, proto, _, addr in socket.getaddrinfo(
        host, port, type=socket.SOCK_STREAM
    ):
        if not _is_public(addr[0]):
            continue
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            return sock
        except OSError:
            sock.close()
    raise OSError("No reachable public feed address")


class PublicConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _connect


class PublicHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        _validate(request.full_url)
        return self.do_open(PublicConnection, request, context=self._context)


class BlockHTTP(urllib.request.HTTPHandler):
    def http_open(self, request):
        raise ValueError("Insecure feed URL")


class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, follow: bool):
        self.follow = follow

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.follow:
            return None
        _validate(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class BoundedResponse:
    def __init__(self, response):
        self.response = response
        self.remaining = MAX_BODY

    def __getattr__(self, key):
        return getattr(self.response, key)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.response.close()

    def read(self, size=-1):
        wanted = self.remaining + 1 if size < 0 else min(size, self.remaining + 1)
        data = self.response.read(wanted)
        self.remaining -= len(data)
        if self.remaining < 0:
            raise ValueError("Feed response exceeds maintenance probe limit")
        return data


def public_urlopen(request, *, timeout=30, follow_redirects=True):
    url = request if isinstance(request, str) else request.full_url
    _validate(url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        PublicHTTPSHandler(),
        BlockHTTP(),
        PublicRedirect(follow_redirects),
    )
    return BoundedResponse(opener.open(request, timeout=timeout))


async def public_stream(host, port, context):
    loop = asyncio.get_running_loop()
    addresses = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for _, _, _, _, address in addresses:
        if _is_public(address[0]):
            return await asyncio.open_connection(
                address[0], port, ssl=context, server_hostname=host
            )
    raise OSError("No public stream endpoint")
