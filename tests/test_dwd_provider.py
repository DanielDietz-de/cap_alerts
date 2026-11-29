"""Direct DWD CAP status provider: scope, severity, lifecycle and failures."""

from __future__ import annotations

import asyncio
import io
import zipfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import aiohttp
import pytest

from custom_components.cap_alerts.const import (
    CONF_GPS_LOC,
    CONF_ZONE_ID,
    DWD_CAP_URL,
    DWD_WFS_URL,
)
from custom_components.cap_alerts.normalize import normalize_alerts
from custom_components.cap_alerts.providers import ProviderError, dwd
from custom_components.cap_alerts.providers.cap_content_cache import CAPContentCache

_CELL = "705111001"
_OTHER = "705111002"
_URL = DWD_CAP_URL.format(product="COMMUNEUNION")
_DISTRICT = DWD_CAP_URL.format(product="DISTRICT")
_WFS = {
    "type": "FeatureCollection",
    "features": [{"properties": {"WARNCELLID": int(_CELL)}}],
}


def _xml(
    identifier="a",
    *,
    severity="Minor",
    cell=_CELL,
    urgency="Immediate",
    status="Actual",
    msg_type="Alert",
    references="",
    hole=False,
    geometry=True,
):
    polygon = "<polygon>51,6 51,7 52,7 52,6 51,6</polygon>" if geometry else ""
    exclude = (
        "<geocode><valueName>EXCLUDE_POLYGON</valueName>"
        "<value>51.1,6.1 51.1,6.2 51.2,6.2 51.2,6.1 51.1,6.1</value></geocode>"
        if hole
        else ""
    )
    return f"""<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
    <identifier>{identifier}</identifier><sender>opendata@dwd.de</sender>
    <sent>2026-11-29T01:00:00+01:00</sent><status>{status}</status>
    <msgType>{msg_type}</msgType><scope>Public</scope><references>{references}</references>
    <info><language>de-DE</language><category>Met</category><event>FROST</event>
    <urgency>{urgency}</urgency><severity>{severity}</severity><certainty>Likely</certainty>
    <onset>2099-01-01T04:00:00+01:00</onset><expires>2099-01-02T04:00:00+01:00</expires>
    <headline>Amtliche Warnung vor Frost</headline><description>Temperatur unter null.</description>
    <instruction>Schützen Sie empfindliche Pflanzen.</instruction>
    <eventCode><valueName>GROUP</valueName><value>FROST</value></eventCode>
    <parameter><valueName>minimum temperature</valueName><value>-3 °C</value></parameter>
    <area><areaDesc>Testgebiet</areaDesc>{polygon}{exclude}
    <geocode><valueName>WARNCELLID</valueName><value>{cell}</value></geocode></area></info></alert>"""


def _zip(*documents):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for i, body in enumerate(documents):
            archive.writestr(f"{i}.xml", body)
    return stream.getvalue()


def _modified(delta=timedelta()):
    return format_datetime(datetime.now(timezone.utc) - delta, usegmt=True)


class Response:
    def __init__(self, *, status=200, data=None, body=b"", modified=None):
        self.status = status
        self.data = data
        self.body = body
        self.headers = {"Last-Modified": modified or _modified()}
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def json(self, **_):
        if isinstance(self.data, Exception):
            raise self.data
        return self.data

    async def iter_chunked(self, _):
        yield self.body


class Session:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        result = next(self.responses)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.mark.parametrize(
    "severity,level", [("Minor", 1), ("Moderate", 2), ("Severe", 3), ("Extreme", 4)]
)
def test_levels_and_complete_payload(severity, level):
    doc = dwd.parse_snapshot(_zip(_xml(severity=severity, hole=True, urgency="Future")))
    alert = normalize_alerts(dwd.alerts_for_cells(doc, frozenset({_CELL})))[0]
    assert alert.severity_normalized == severity.lower()
    assert alert.parameters["dwd_level"] == level
    assert alert.parameters["dwd_advisory"] is True
    assert alert.parameters["minimum temperature"] == "-3 °C"
    assert alert.geocodes == {"WARNCELLID": (_CELL,)}
    assert alert.geometry["type"] == "Polygon"
    assert len(alert.geometry["coordinates"]) == 2
    assert alert.icon == "mdi:snowflake-thermometer"
    assert alert.instruction and alert.description and alert.headline
    assert alert.onset and alert.expires and alert.sent
    assert alert.provider == "dwd"


def test_scope_and_geometry_free_warnings():
    docs = dwd.parse_snapshot(
        _zip(_xml("one", geometry=False), _xml("two", cell=_OTHER))
    )
    alerts = dwd.alerts_for_cells(docs, frozenset({_CELL}))
    assert [a.identifier for a in alerts] == ["one"]
    assert alerts[0].geometry is None
    assert dwd.alerts_for_cells(docs, frozenset()) == []


def test_revisions_resolved_before_scope_and_tests_cannot_hide_actual():
    ref = "opendata@dwd.de,a,2026-11-29T01:00:00+01:00"
    docs = dwd.parse_snapshot(
        _zip(_xml(), _xml("b", cell=_OTHER, msg_type="Update", references=ref))
    )
    assert not dwd.alerts_for_cells(docs, frozenset({_CELL}))
    docs = dwd.parse_snapshot(
        _zip(_xml(), _xml("b", status="Test", msg_type="Update", references=ref))
    )
    assert [a.identifier for a in dwd.alerts_for_cells(docs, frozenset({_CELL}))] == [
        "a"
    ]
    [alert] = dwd.alerts_for_cells(docs, frozenset({_CELL}), include_tests=True)
    assert alert.identifier == "b" and alert.references == ("a",)


def test_empty_snapshot_and_malformed_archive():
    assert dwd.parse_snapshot(_zip()) == []
    for value in (b"not zip", _zip("<not-cap/>"), _zip("<bad"), _zip(_xml(), _xml())):
        with pytest.raises(ProviderError):
            dwd.parse_snapshot(value)


def test_archive_limits(monkeypatch):
    body = _zip(_xml())
    monkeypatch.setattr(dwd, "_MAX_DOWNLOAD", len(body) - 1)
    with pytest.raises(ProviderError, match="oversized"):
        dwd.parse_snapshot(body)
    monkeypatch.setattr(dwd, "_MAX_DOWNLOAD", len(body))
    monkeypatch.setattr(dwd, "_MAX_UNPACKED", 1)
    with pytest.raises(ProviderError, match="oversized"):
        dwd.parse_snapshot(body)


@pytest.mark.parametrize(
    "config",
    [
        {CONF_ZONE_ID: "not-a-cell"},
        {CONF_GPS_LOC: "91,6"},
        {CONF_GPS_LOC: "51"},
        {CONF_GPS_LOC: "51,6,7"},
        {},
    ],
)
def test_invalid_scope(config):
    with pytest.raises(ProviderError):
        dwd._scope(config)


async def test_fixed_gps_and_conditional_poll():
    response = Response(body=_zip(_xml()))
    session = Session(
        Response(data=_WFS), response, Response(status=304), Response(body=_zip())
    )
    provider = dwd.DWDProvider()
    config = {CONF_GPS_LOC: "51.23,6.78"}
    assert provider.name == "dwd"
    assert provider.conventions["dwd"].absence_policy == "ends"
    assert len(await provider.async_fetch(session, config, {}, user_agent="test")) == 1
    assert len(await provider.async_fetch(session, config, {})) == 1
    assert not await provider.async_fetch(session, config, {})
    assert [url for url, _ in session.calls] == [DWD_WFS_URL, _URL, _URL, _URL]
    assert (
        session.calls[0][1]["params"]["CQL_FILTER"]
        == "INTERSECTS(SHAPE, POINT(51.23 6.78))"
    )
    assert (
        session.calls[2][1]["headers"]["If-Modified-Since"]
        == response.headers["Last-Modified"]
    )


async def test_district_uses_district_snapshot():
    cell = "105111000"
    session = Session(
        Response(
            data={
                "type": "FeatureCollection",
                "features": [{"properties": {"WARNCELLID": int(cell)}}],
            }
        ),
        Response(body=_zip(_xml(cell=cell))),
    )
    alerts = await dwd.DWDProvider().async_fetch(session, {CONF_ZONE_ID: cell}, {})
    assert len(alerts) == 1
    assert session.calls[1][0] == _DISTRICT
    assert session.calls[0][1]["params"]["typeNames"] == "dwd:Warngebiete_Kreise"


@pytest.mark.parametrize(
    "data,expected",
    [
        (_WFS, None),
        ({"type": "FeatureCollection", "features": []}, "dwd_unknown_location"),
        ({"type": "bad"}, "cannot_connect"),
        ({"type": "FeatureCollection"}, "cannot_connect"),
        ({"type": "FeatureCollection", "features": [{}]}, "cannot_connect"),
        (
            {
                "type": "FeatureCollection",
                "features": [{"properties": {"WARNCELLID": "x"}}],
            },
            "cannot_connect",
        ),
        (ValueError("not JSON"), "cannot_connect"),
    ],
)
async def test_validate_scope(data, expected):
    provider = dwd.DWDProvider()
    assert (
        await provider.async_validate_config(
            Session(Response(data=data)), {CONF_ZONE_ID: _CELL}
        )
        == expected
    )


async def test_invalid_location_never_clears():
    provider = dwd.DWDProvider()
    with pytest.raises(ProviderError, match="no warning cell"):
        await provider.async_fetch(
            Session(Response(data={"type": "FeatureCollection", "features": []})),
            {CONF_ZONE_ID: _CELL},
            {},
        )


@pytest.mark.parametrize(
    "response",
    [
        Response(status=503),
        Response(status=304),
        Response(body=b"broken"),
        Response(body=_zip(), modified=_modified(timedelta(hours=3))),
        Response(body=_zip(), modified="bad-date"),
        aiohttp.ClientConnectionError(),
    ],
)
async def test_fetch_failures_are_not_clear(response):
    with pytest.raises(ProviderError):
        await dwd.DWDProvider().async_fetch(
            Session(Response(data=_WFS), response), {CONF_ZONE_ID: _CELL}, {}
        )


async def test_304_does_not_hide_stale_data(monkeypatch):
    provider = dwd.DWDProvider()
    session = Session(
        Response(data=_WFS), Response(body=_zip(_xml())), Response(status=304)
    )
    assert await provider.async_fetch(session, {CONF_ZONE_ID: _CELL}, {})
    monkeypatch.setattr(dwd, "_MAX_AGE", timedelta(seconds=-1))
    with pytest.raises(ProviderError, match="stale"):
        await provider.async_fetch(session, {CONF_ZONE_ID: _CELL}, {})


def test_missing_cell_is_a_failed_poll():
    doc = _xml().replace("WARNCELLID", "not-a-cell-scheme")
    with pytest.raises(ProviderError, match="no warning cell"):
        dwd.alerts_for_cells(dwd.parse_snapshot(_zip(doc)), frozenset({_CELL}))


async def test_mismatched_or_truncated_wfs_is_rejected():
    other = {
        "type": "FeatureCollection",
        "features": [{"properties": {"WARNCELLID": int(_OTHER)}}],
    }
    truncated = {**_WFS, "numberMatched": 17}
    for data in (other, truncated):
        assert (
            await dwd.DWDProvider().async_validate_config(
                Session(Response(data=data)), {CONF_ZONE_ID: _CELL}
            )
            == "cannot_connect"
        )


async def test_overlapping_dwd_entries_share_one_verified_product():
    class YieldingResponse(Response):
        async def iter_chunked(self, _):
            await asyncio.sleep(0)
            yield self.body

    class SharedSession(Session):
        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            if url == DWD_WFS_URL:
                cell = _OTHER if _OTHER in kwargs["params"]["CQL_FILTER"] else _CELL
                return Response(
                    data={
                        "type": "FeatureCollection",
                        "features": [{"properties": {"WARNCELLID": int(cell)}}],
                    }
                )
            return YieldingResponse(body=_zip(_xml("one"), _xml("two", cell=_OTHER)))

    session = SharedSession()
    cache = CAPContentCache()
    first, second = dwd.DWDProvider(), dwd.DWDProvider()
    a, b = await asyncio.gather(
        first.async_fetch(session, {CONF_ZONE_ID: _CELL}, {}, cap_content_cache=cache),
        second.async_fetch(
            session, {CONF_ZONE_ID: _OTHER}, {}, cap_content_cache=cache
        ),
    )
    assert [alert.identifier for alert in a] == ["one"]
    assert [alert.identifier for alert in b] == ["two"]
    assert sum(url == _URL for url, _ in session.calls) == 1
    assert first.snapshot_valid_until == second.snapshot_valid_until
    await first.async_fetch(session, {CONF_ZONE_ID: _CELL}, {}, cap_content_cache=cache)
    assert sum(url == _URL for url, _ in session.calls) == 2
