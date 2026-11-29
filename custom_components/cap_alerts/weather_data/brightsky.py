"""Optional DWD station and radar observations through the Bright Sky public API."""

from __future__ import annotations

import base64
import binascii
import struct
import zlib
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant

from ..providers.transport import async_get_clientsession
from .model import Sample, Source, number, valid_time

BASE = "https://api.brightsky.dev"
ICONS = {
    "clear-day": "sunny",
    "clear-night": "clear-night",
    "partly-cloudy-day": "partlycloudy",
    "partly-cloudy-night": "partlycloudy",
    "cloudy": "cloudy",
    "fog": "fog",
    "rain": "rainy",
    "snow": "snowy",
    "sleet": "snowy-rainy",
    "hail": "hail",
    "thunderstorm": "lightning-rainy",
    "wind": "windy",
}


async def _get(
    hass: HomeAssistant, path: str, point: str, params: dict[str, str]
) -> dict[str, Any]:
    """Use a fixed HTTPS endpoint and the isolated bounded weather transport."""
    lat, lon = point.split(",")
    session = async_get_clientsession(hass, "weather_bright_sky")
    async with session.get(
        BASE + path,
        params={"lat": f"{float(lat):.4f}", "lon": f"{float(lon):.4f}", **params},
        allow_redirects=False,
        timeout=aiohttp.ClientTimeout(total=15),
    ) as response:
        if response.status != 200:
            raise ValueError("Bright Sky unavailable")
        body = await response.json()
    if not isinstance(body, dict):
        raise TypeError("Invalid Bright Sky response")
    return body


def parse_station(body: Mapping[str, Any]) -> Source:
    """Normalize documented station observation fields; never turn sums into rates."""
    raw = body["weather"]
    stamp = valid_time(raw["timestamp"])
    if stamp is None:
        raise ValueError("Invalid station time")
    values = {}
    for key, target in {
        "temperature": "temperature",
        "dew_point": "dew_point",
        "relative_humidity": "humidity",
        "cloud_cover": "cloud_coverage",
        "pressure_msl": "pressure",
        "wind_speed_10": "wind_speed",
        "wind_gust_speed_10": "wind_gust_speed",
        "wind_direction_10": "wind_bearing",
    }.items():
        if (value := number(target, raw.get(key))) is not None:
            values[target] = value
    vis = raw.get("visibility")
    if (
        isinstance(vis, (int, float))
        and not isinstance(vis, bool)
        and (value := number("visibility", vis / 1000)) is not None
    ):
        values["visibility"] = value
    return Source(
        "bright_sky",
        "dwd_observation",
        Sample(stamp, ICONS.get(raw.get("icon")), values),
    )


async def fetch_station(hass: HomeAssistant, point: str) -> Source:
    """Fetch DWD station observations from within 25 km of the configured home."""
    return parse_station(
        await _get(hass, "/current_weather", point, {"max_dist": "25000", "tz": "UTC"})
    )


def _decode(value: Any, size: int, index: int) -> float | None:
    """Decode only the selected small radar cell; reject missing or malformed pixels."""
    if not isinstance(value, str) or len(value) > 1024:
        return None
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(base64.b64decode(value, validate=True), size * 2 + 1)
        if (
            len(raw) != size * 2
            or not decoder.eof
            or decoder.unused_data
            or decoder.unconsumed_tail
        ):
            return None
        pixel = struct.unpack_from("<h", raw, index * 2)[0]
    except (ValueError, binascii.Error, zlib.error, struct.error):
        return None
    return number("precipitation_rate", pixel * 0.12)


def parse_radar(
    body: Mapping[str, Any], now: datetime
) -> tuple[Sample | None, tuple[Sample, ...]]:
    """Read the latest observed RV pixel and contiguous forecast from its own run."""
    bbox = body.get("bbox")
    pos = body.get("latlon_position")
    rows = body.get("radar")
    if (
        not isinstance(bbox, list)
        or len(bbox) != 4
        or not all(type(v) is int for v in bbox)
        or not isinstance(pos, dict)
        or not isinstance(rows, list)
        or len(rows) > 40
    ):
        return None, ()
    top, left, bottom, right = bbox
    width, height = right - left + 1, bottom - top + 1
    if not (1 <= width <= 3 and 1 <= height <= 3):
        return None, ()
    try:
        x, y = round(pos["x"]), round(pos["y"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, ()
    if not (0 <= x < width and 0 <= y < height):
        return None, ()
    observed: dict[datetime, Sample] = {}
    predicted: dict[datetime, dict[datetime, Sample]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        source = row.get("source")
        if not isinstance(source, str) or not source.startswith(
            ("RADOLAN::RV::", "RADARCOMP::RV::")
        ):
            continue
        run = valid_time(source.split("::", 2)[-1])
        stamp = valid_time(row.get("timestamp"))
        rate = _decode(row.get("precipitation_5"), width * height, y * width + x)
        if run is None or stamp is None or rate is None:
            continue
        if not now - timedelta(minutes=15) <= run <= now:
            continue
        sample = Sample(stamp, None, {"precipitation_rate": rate})
        if stamp == run:
            observed[run] = sample
        elif run < stamp <= run + timedelta(hours=2):
            predicted.setdefault(run, {})[stamp] = sample
    if not observed:
        return None, ()
    run = max(observed)
    points = []
    for i in range(1, 25):
        stamp = run + timedelta(minutes=5 * i)
        point = predicted.get(run, {}).get(stamp)
        if point is None:
            break
        points.append(point)
    return observed[run], tuple(points)


async def fetch_radar(
    hass: HomeAssistant, point: str, now: datetime
) -> tuple[Sample | None, tuple[Sample, ...]]:
    """Fetch a maximum nine-pixel DWD RV raster; keep observation and forecast separate."""
    body = await _get(
        hass,
        "/radar",
        point,
        {
            "distance": "1000",
            "format": "compressed",
            "date": (now - timedelta(minutes=20)).isoformat(),
            "last_date": (now + timedelta(hours=2)).isoformat(),
            "tz": "UTC",
        },
    )
    return parse_radar(body, now)
