"""Bounded provider-neutral weather snapshots and deterministic correlation."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

CONDITIONS = frozenset(
    {
        "clear-night",
        "cloudy",
        "exceptional",
        "fog",
        "hail",
        "lightning",
        "lightning-rainy",
        "partlycloudy",
        "pouring",
        "rainy",
        "snowy",
        "snowy-rainy",
        "sunny",
        "windy",
        "windy-variant",
    }
)
# All values have canonical units; no conversion by inference.
LIMITS = {
    "temperature": (-100, 70),
    "apparent_temperature": (-120, 90),
    "dew_point": (-100, 70),
    "humidity": (0, 100),
    "cloud_coverage": (0, 100),
    "pressure": (800, 1150),
    "wind_speed": (0, 400),
    "wind_gust_speed": (0, 500),
    "wind_bearing": (0, 360),
    "visibility": (0, 200),
    "uv_index": (0, 30),
    "precipitation_probability": (0, 100),
    "precipitation_rate": (0, 500),
    "precipitation": (0, 1000),
    "rain_rate": (0, 500),
    "snowfall_rate": (0, 300),
    "solar_radiation": (0, 1600),
}
MOON_PHASES = frozenset(
    {
        "new_moon",
        "waxing_crescent",
        "first_quarter",
        "waxing_gibbous",
        "full_moon",
        "waning_gibbous",
        "last_quarter",
        "waning_crescent",
    }
)
MAX_AGE = timedelta(minutes=90)
MAX_FORECAST_HOURS = 72
MAX_SOURCES = 6


@dataclass(frozen=True)
class Sample:
    """One current or forecast row with explicit valid time and canonical values."""

    time: datetime
    condition: str | None
    values: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Source:
    """One named source; a failed fetch is represented by absence, never zero."""

    name: str
    family: str
    current: Sample
    hourly: tuple[Sample, ...] = ()
    daily: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class Snapshot:
    """Fused data and small diagnostic surface, with no geographic coordinates."""

    condition: str | None = None
    values: dict[str, float] = field(default_factory=dict)
    hourly: tuple[Sample, ...] = ()
    daily: tuple[dict[str, Any], ...] = ()
    sources: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    provenance: dict[str, str] = field(default_factory=dict)
    spread: dict[str, float] = field(default_factory=dict)
    agreement: str = "unknown"
    moon_phase: str | None = None
    precipitation_type: str | None = None
    observed_at: datetime | None = None
    radar_rate: float | None = None
    radar_observed_at: datetime | None = None
    radar_start: datetime | None = None
    radar_end: datetime | None = None
    radar_valid_until: datetime | None = None
    source_times: dict[str, str] = field(default_factory=dict)


def number(key: str, value: Any) -> float | None:
    """Reject missing, nonfinite, boolean, malformed and implausible measurements."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    low, high = LIMITS[key]
    if not math.isfinite(value) or not low <= value <= high:
        return None
    return float(value)


def valid_time(value: Any, *, naive_utc: bool = False) -> datetime | None:
    """Parse ISO timestamps; only an explicitly UTC provider may omit its offset."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        if not naive_utc:
            return None
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def fresh(sample: Sample, now: datetime) -> bool:
    """Allow a bounded current-data age; never use future forecasts as observations."""
    return now - MAX_AGE <= sample.time <= now + timedelta(minutes=5)


def _select(
    samples: list[tuple[str, Sample]],
) -> tuple[str | None, dict[str, float], dict[str, str], dict[str, float]]:
    """Select by declared priority per field and report cross-source disagreement.

    Priority preserves precipitation semantics and avoids false independence of
    model relays. Values are not arithmetically averaged across unknown ancestry.
    """
    condition = next(
        (s.condition for _, s in samples if s.condition in CONDITIONS), None
    )
    values: dict[str, float] = {}
    provenance: dict[str, str] = {}
    spread: dict[str, float] = {}
    for key in LIMITS:
        candidates = [
            (name, value)
            for name, s in samples
            if (value := number(key, s.values.get(key))) is not None
        ]
        if not candidates:
            continue
        provenance[key], values[key] = candidates[0]
        if len(candidates) > 1 and key not in {
            "wind_bearing",
            "precipitation",
            "rain_rate",
            "snowfall_rate",
            "precipitation_rate",
        }:
            raw = [v for _, v in candidates]
            spread[key] = round(max(raw) - min(raw), 2)
    if condition is not None:
        provenance["condition"] = next(
            name for name, s in samples if s.condition == condition
        )
    return condition, values, provenance, spread


def fuse(
    sources: list[Source],
    expected: tuple[str, ...],
    now: datetime,
    *,
    moon: str | None = None,
    radar: Sample | None = None,
    radar_type: str | None = None,
    local: Sample | None = None,
    radar_observation: Sample | None = None,
    radar_forecast: tuple[Sample, ...] = (),
    local_tz: str = "UTC",
) -> Snapshot:
    """Fuse comparable fresh values, forecast by exact UTC slot, optional local observations.

    Radar/local samples are never forecast rows or official CAP warning inputs.
    A radar dry reading suppresses no warning and cannot invent clear skies.
    """
    usable = [
        s
        for s in sources
        if fresh(s.current, now)
        and (s.current.condition in CONDITIONS or s.current.values)
    ]
    samples = [(s.name, s.current) for s in usable]
    if radar is not None and fresh(radar, now):
        samples.insert(0, ("radar", radar))
    else:
        radar_type = None
    if local is not None and fresh(local, now):
        samples.insert(0, ("local", local))
    condition, values, provenance, spread = _select(samples)
    # Condition agreement is not a calibrated probability. Never claim
    # independence from multiple relays of the same (or unknown) model.
    condition_rows = [s for s in usable if s.current.condition in CONDITIONS]
    counts = Counter(s.current.condition for s in condition_rows)
    families = {s.family for s in condition_rows if s.family != "unknown"}
    agreement = "unknown"
    if len(condition_rows) >= 2:
        agreement = (
            "disagree"
            if len(counts) > 1
            else (
                "agree"
                if len(families) >= 2
                and all(s.family != "unknown" for s in condition_rows)
                else "consistent"
            )
        )
    slots: dict[datetime, list[tuple[str, Sample]]] = {}
    for s in usable:
        for row in s.hourly:
            if now <= row.time <= now + timedelta(hours=MAX_FORECAST_HOURS):
                slots.setdefault(row.time, []).append((s.name, row))
    hourly = []
    for stamp, rows in sorted(slots.items())[:MAX_FORECAST_HOURS]:
        c, v, _, _ = _select(rows)
        if c is not None or v:
            hourly.append(Sample(stamp, c, v))
    daily = next((s.daily for s in usable if s.daily), ()) or aggregate_daily(
        tuple(hourly), local_tz
    )
    radar_rate, radar_stamp, start, end, until = nowcast(
        radar_observation, radar_forecast, now
    )
    names = tuple(name for name, _ in samples) + (
        ("bright_sky_radar",) if radar_stamp else ()
    )
    return Snapshot(
        condition,
        values,
        tuple(hourly),
        daily,
        names,
        tuple(n for n in expected if n not in names),
        provenance,
        spread,
        agreement,
        moon if moon in MOON_PHASES else None,
        radar_type,
        now,
        radar_rate,
        radar_stamp,
        start,
        end,
        until,
        {name: sample.time.isoformat() for name, sample in samples}
        | ({"bright_sky_radar": radar_stamp.isoformat()} if radar_stamp else {}),
    )


def aggregate_daily(
    rows: tuple[Sample, ...], local_tz: str
) -> tuple[dict[str, Any], ...]:
    """Build daily values only from complete local calendar days, including DST."""
    tz = ZoneInfo(local_tz)
    days: dict[Any, list[Sample]] = {}
    for row in rows:
        days.setdefault(row.time.astimezone(tz).date(), []).append(row)
    result = []
    for day, samples in sorted(days.items()):
        start = datetime.combine(day, datetime.min.time(), tzinfo=tz).astimezone(
            timezone.utc
        )
        end = datetime.combine(
            day + timedelta(days=1), datetime.min.time(), tzinfo=tz
        ).astimezone(timezone.utc)
        expected = [
            start + timedelta(hours=i)
            for i in range(int((end - start).total_seconds() // 3600))
        ]
        if [r.time for r in samples] != expected:
            continue
        temperatures = [
            r.values["temperature"] for r in samples if "temperature" in r.values
        ]
        if len(temperatures) != len(samples):
            continue
        daylight = [
            r.condition
            for r in samples
            if 8 <= r.time.astimezone(tz).hour < 20 and r.condition
        ]
        counts = Counter(daylight)
        item: dict[str, Any] = {
            "datetime": start.isoformat(),
            "temperature": max(temperatures),
            "templow": min(temperatures),
        }
        if counts:
            item["condition"] = counts.most_common(1)[0][0]
        if all("precipitation" in r.values for r in samples):
            item["precipitation"] = round(
                sum(r.values["precipitation"] for r in samples), 2
            )
        result.append(item)
    return tuple(result)


def nowcast(
    observation: Sample | None, forecasts: tuple[Sample, ...], now: datetime
) -> tuple[
    float | None, datetime | None, datetime | None, datetime | None, datetime | None
]:
    """Identify the first wet interval and subsequent dry interval, never invent a missing boundary."""
    if (
        observation is None
        or not now - timedelta(minutes=15) <= observation.time <= now
    ):
        return None, None, None, None, None
    rate = number("precipitation_rate", observation.values.get("precipitation_rate"))
    if rate is None:
        return None, None, None, None, None
    start = end = None
    wet = rate > 0
    until = observation.time
    for point in forecasts[:24]:
        if point.time != until + timedelta(minutes=5):
            break
        value = number("precipitation_rate", point.values.get("precipitation_rate"))
        if value is None:
            break
        until = point.time
        if point.time <= now:
            wet = value > 0
            continue
        if end is not None:
            continue
        if not wet and value > 0:
            start = max(now, point.time - timedelta(minutes=5))
            wet = True
        elif wet and value == 0:
            end = max(now, point.time - timedelta(minutes=5))
    return rate, observation.time, start, end, until
