"""Public warning-feed transport: isolated HTTPS-only, bounded and anonymous.

Only the reviewed provider hosts below may be contacted. Redirects are
checked individually, and the socket factory checks the actual destination
after DNS resolution, including cached answers. No cookies, proxy, HA
credentials, or installation-specific headers are carried.
"""

from __future__ import annotations

import ipaddress
import json
import socket
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

import aiohttp
from aiohappyeyeballs import AddrInfoType
from homeassistant.const import EVENT_HOMEASSISTANT_CLOSE
from homeassistant.core import Event, HomeAssistant, callback
from yarl import URL

from ..const import DOMAIN, USER_AGENT

# Exact reviewed hosts. WMO registry additions require a reviewed update;
# a feed or registry cannot expand this list at runtime.
_ECCC = frozenset(
    {
        "rss.alertready.ca",
        "rss.naad-adna.pelmorex.com",
        "cap.alertready.ca",
        "cap.naad-adna.pelmorex.com",
        "capcp2.naad-adna.pelmorex.com",
        "dd.weather.gc.ca",
        "weather.gc.ca",
        "www.weather.gc.ca",
        "meteo.gc.ca",
        "www.naad-adna.pelmorex.com",
    }
)
_WMO = (
    frozenset(
        [
            "severeweather.wmo.int",
            "alert-feed-worldweather-org.s3.amazonaws.com",
            "alert.met.no",
            "alert.metoffice.gov.ag",
            "alert.metservice.gov.jm",
            "alert.samet.gov.ws",
            "alerts.met.gov.to",
            "alerts.metservice.com",
            "alerts.weather.gov.hk",
            "ametvigilance.meteo.dz",
            "api.vedur.is",
            "api.weather.gov",
            "apiprevmet3.inmet.gov.br",
            "archivos.meteochile.gob.cl",
            "axa-primary.capews.com",
            "brb-primary.capews.com",
            "cap-sources.s3.amazonaws.com",
            "cap.meteorology.gov.mv",
            "cap.nve.no",
            "caps.weathersa.co.za",
            "emergencyalert.alberta.ca",
            "feeds-dmh.zamg.ac.at",
            "feeds.meteoalarm.org",
            "hydromet.gov.gy",
            "meteoalert.meteoinfo.ru",
            "meteoinfo.ru",
            "metproducts.gov.tt",
            "ncm.gov.sa",
            "publicalert.pagasa.dost.gov.ph",
            "rss.smg.gov.mo",
            "sachet.ndma.gov.in",
            "signature.bmkg.go.id",
            "smartalert.pngmet.gov.pg",
            "smartalert.vmgd.gov.vu",
            "smn.conagua.gob.mx",
            "ssl.smn.gob.ar",
            "vct-primary.capews.com",
            "www.aemet.es",
            "www.dwd.de",
            "dwd.de",
            "opendata.dwd.de",
            "www.gestiondelriesgo.gov.co",
            "www.inumet.gub.uy",
            "www.met.gov.kw",
            "www.tmd.go.th",
            "www.weather.gov.sg",
            "cap.ungrd.gov.co",
            "www.inam.gov.mz",
            "www.ipma.pt",
        ]
    )
    | _ECCC
)
HOSTS: Mapping[str, frozenset[str]] = {
    "nws": frozenset({"api.weather.gov"}),
    "eccc": _ECCC,
    "wmo": _WMO,
    "meteoalarm": frozenset({"feeds.meteoalarm.org"}),
    "gdacs": frozenset({"www.gdacs.org"}),
    "bbk": frozenset({"warnung.bund.de"}),
    "au": frozenset(
        {
            "www.rfs.nsw.gov.au",
            "publiccontent-gis-psba-qld-gov-au.s3.amazonaws.com",
            "api.emergency.wa.gov.au",
            "alert.tas.gov.au",
        }
    ),
    "geosphere": frozenset({"warnungen.zamg.at"}),
    "twc": frozenset({"www.tsunami.gov"}),
    "dwd": frozenset({"opendata.dwd.de", "maps.dwd.de"}),
    "weather_open_meteo": frozenset({"api.open-meteo.com"}),
    "weather_bright_sky": frozenset({"api.brightsky.dev"}),
}
MAX_BODY_BYTES = 16 * 1024 * 1024
MAX_WFS_BYTES = 512 * 1024
MAX_DWD_ZIP_BYTES = 32 * 1024 * 1024
MAX_REDIRECTS = 3
_REDIRECTS = {301, 302, 303, 307, 308}
_ALLOWED_HEADERS = frozenset(
    {"accept", "accept-encoding", "if-modified-since", "if-none-match", "user-agent"}
)


class TransportError(aiohttp.ClientError):
    """A safe request could not be completed (no sensitive URL in error)."""


def validate_url(value: str | URL, allowed: frozenset[str]) -> URL:
    """Reject credentials, IP literals, unknown hosts, ports and non-HTTPS."""
    try:
        url = URL(value)
        host = url.raw_host
        if (
            url.scheme != "https"
            or host not in allowed
            or url.port != 443
            or url.user is not None
            or url.password is not None
            or url.fragment
        ):
            raise TransportError("Blocked warning-feed destination")
    except (ValueError, TypeError) as err:
        raise TransportError("Invalid warning-feed URL") from err
    return url


def public_address(value: str) -> bool:
    """Reject private, loopback, link-local, reserved, multicast and mapped IPs."""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (
        address.is_global
        and not address.is_multicast
        and not address.is_reserved
        and not address.is_loopback
        and not address.is_link_local
        and not address.is_unspecified
    )


def public_socket(addr_info: AddrInfoType) -> socket.socket:
    """Check the exact sockaddr about to be connected, not a separate DNS lookup."""
    family, kind, proto, _, address = addr_info
    if not public_address(str(address[0])):
        raise OSError("Blocked non-public warning-feed address")
    return socket.socket(family=family, type=kind, proto=proto)


class BoundedResponse:
    """Expose the response methods used by providers with a decoded size cap."""

    def __init__(self, response: aiohttp.ClientResponse, limit: int) -> None:
        """Bind a response to its maximum decoded body size."""
        self._response = response
        self._limit = limit
        self._body: bytes | None = None

    @property
    def status(self) -> int:
        """Expose the upstream HTTP status without copying the response."""
        return self._response.status

    @property
    def headers(self) -> Mapping[str, str]:
        """Expose response headers for status and validator checks."""
        return self._response.headers

    @property
    def content(self) -> BoundedResponse:
        """Provide the streaming interface with enforced byte limits."""
        return self

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        """Yield decoded chunks while enforcing the total response size ceiling."""
        total = 0
        async for chunk in self._response.content.iter_chunked(size):
            total += len(chunk)
            if total > self._limit:
                raise TransportError("Warning-feed response exceeds size limit")
            yield chunk

    async def read(self) -> bytes:
        """Read and cache a response body within the configured byte limit."""
        if self._body is None:
            data = bytearray()
            async for chunk in self.iter_chunked(65536):
                data.extend(chunk)
            self._body = bytes(data)
        return self._body

    async def text(self) -> str:
        """Decode a bounded response using its declared charset or UTF-8."""
        return (await self.read()).decode(self._response.charset or "utf-8")

    async def json(self, *, content_type: str | None = "application/json") -> Any:
        # The provider validates the JSON structure. Some authorities publish
        # GeoJSON or CAP JSON with a non-standard content type.
        """Parse the bounded JSON body for subsequent provider schema validation."""
        return json.loads(await self.read())


class PublicSession:
    """Small request surface used by the provider protocol."""

    def __init__(self, client: aiohttp.ClientSession, allowed: frozenset[str]) -> None:
        """Bind the shared anonymous HTTP client to a reviewed host allowlist."""
        self._client = client
        self._allowed = allowed

    def get(self, url: str, **kwargs: Any) -> Any:
        """Open a guarded GET request context."""
        return self._request("GET", url, **kwargs)

    def head(self, url: str, **kwargs: Any) -> Any:
        """Open a guarded HEAD request context."""
        return self._request("HEAD", url, **kwargs)

    @asynccontextmanager
    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout: aiohttp.ClientTimeout | None = None,
        allow_redirects: bool = True,
    ) -> AsyncIterator[BoundedResponse]:
        """Enforce destination, headers, redirect limits and body limits for a request."""
        target = validate_url(url, self._allowed)
        safe_headers = {
            k: v for k, v in (headers or {}).items() if k.lower() in _ALLOWED_HEADERS
        }
        # Never pass a caller-specific identifier or credentials.
        safe_headers = {
            k: v for k, v in safe_headers.items() if k.lower() != "user-agent"
        }
        safe_headers["User-Agent"] = USER_AGENT
        safe_headers["Accept-Encoding"] = "identity"
        for hop in range(MAX_REDIRECTS + 1):
            # Reject HTTP redirects to a different provider even if the host
            # is otherwise approved; never forward conditional/query data.
            request = self._client.get if method == "GET" else self._client.head
            kwargs: dict[str, Any] = {"headers": safe_headers, "allow_redirects": False}
            if params is not None and hop == 0:
                kwargs["params"] = params
            if timeout is not None:
                kwargs["timeout"] = timeout
            async with request(str(target), **kwargs) as response:
                if response.status in _REDIRECTS and allow_redirects:
                    location = response.headers.get("Location")
                    if not location or hop == MAX_REDIRECTS:
                        raise TransportError(
                            "Invalid or excessive warning-feed redirect"
                        )
                    try:
                        new_target = validate_url(
                            target.join(URL(location)), self._allowed
                        )
                    except (ValueError, TypeError) as err:
                        raise TransportError("Invalid warning-feed redirect") from err
                    if new_target.raw_host != target.raw_host:
                        # Some approved authorities legitimately move a feed;
                        # do not leak the original request's conditional data.
                        safe_headers = {
                            "User-Agent": USER_AGENT,
                            "Accept-Encoding": "identity",
                        }
                    target = new_target
                    continue
                limit = (
                    MAX_WFS_BYTES
                    if target.raw_host == "maps.dwd.de"
                    else MAX_DWD_ZIP_BYTES
                    if target.raw_host == "opendata.dwd.de"
                    else MAX_BODY_BYTES
                )
                announced = response.headers.get("Content-Length", "")
                if (
                    method != "HEAD"
                    and response.status == 200
                    and announced.isdecimal()
                    and int(announced) > limit
                ):
                    raise TransportError("Warning-feed response exceeds size limit")
                yield BoundedResponse(response, limit)
                return
        raise TransportError("Excessive warning-feed redirects")


def _make_client(hass: HomeAssistant) -> aiohttp.ClientSession:
    # Private client: HA's shared client intentionally allows LAN integration
    # targets. The socket guard is specific to public CAP sources.
    """Create the isolated public-feed client and register shutdown cleanup."""
    connector = aiohttp.TCPConnector(
        socket_factory=public_socket, limit=16, limit_per_host=5, ttl_dns_cache=60
    )
    client = aiohttp.ClientSession(
        connector=connector,
        cookie_jar=aiohttp.DummyCookieJar(),
        trust_env=False,
        timeout=aiohttp.ClientTimeout(total=30),
    )

    async def close(_event: Event) -> None:
        """Close the isolated client when Home Assistant shuts down."""
        await client.close()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_CLOSE, close)
    return client


@callback
def async_get_clientsession(
    hass: HomeAssistant, provider: str
) -> aiohttp.ClientSession:
    """Return one isolated session facade per provider (shared across entries)."""
    data = hass.data.setdefault(DOMAIN, {})
    client_key = (
        "weather_public_client" if provider.startswith("weather_") else "public_client"
    )
    if client_key not in data:
        data[client_key] = _make_client(hass)
    sessions = data.setdefault("public_sessions", {})
    if provider not in sessions:
        sessions[provider] = PublicSession(data[client_key], HOSTS[provider])
    return cast(aiohttp.ClientSession, sessions[provider])
