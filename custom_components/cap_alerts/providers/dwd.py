"""Direct DWD CAP status snapshots, independent of BBK's severity relay.

The EVENT status product is a complete snapshot, not a delta. A failed
download or malformed archive must fail the poll, not clear the warning set.
The official WFS resolves fixed coordinates to municipal warning cells.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import re
import zipfile
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from weakref import WeakKeyDictionary

import aiohttp
from defusedxml import DefusedXmlException
from defusedxml import ElementTree as ET

from ..const import CONF_GPS_LOC, CONF_ZONE_ID, DWD_CAP_URL, DWD_WFS_URL
from ..conventions import SourceConventions
from ..model import CAPAlert, geocodes_from
from . import ProviderError, wants_test_messages
from .cap import (
    CAPDoc,
    CAPInfoDoc,
    admits_status,
    cap_doc_from_element,
    parse_cap_polygon_text,
    resolve_chain_leaves,
    select_info,
)
from .cap_content_cache import CAPContentCache
from .dwd_conventions import CONVENTIONS
from .geometry import normalize_ring
from .gps import parse_gps

_MAX_DOWNLOAD = 32 * 1024 * 1024
_MAX_UNPACKED = 128 * 1024 * 1024
_MAX_MEMBERS = 10000
_MAX_AGE = timedelta(hours=2)
_SCOPE_TTL = timedelta(hours=24)
_CAP_TAG = "{urn:oasis:names:tc:emergency:cap:1.2}alert"
_LEVELS = {"Minor": 1, "Moderate": 2, "Severe": 3, "Extreme": 4}
_LAYERS = {
    "1": "Warngebiete_Kreise",
    "2": "Warngebiete_Binnenseen",
    "5": "Warngebiete_Kueste",
    "7": "Warngebiete_Gemeinden",
    "8": "Warngebiete_Gemeinden",
}


def valid_cell(value: str) -> bool:
    """Accept nine-digit cell IDs in the supported DWD WFS layers."""
    return re.fullmatch(r"[12578][0-9]{8}", value) is not None


def _scope(config: Mapping[str, Any]) -> tuple[str, str]:
    """Translate a validated fixed GPS or cell selection into its DWD WFS query."""
    cell = str(config.get(CONF_ZONE_ID) or "").strip()
    if cell:
        if not valid_cell(cell):
            raise ProviderError("DWD: invalid warning cell")
        return _LAYERS[cell[0]], f"WARNCELLID={cell}"
    value = str(config.get(CONF_GPS_LOC) or "")
    gps = parse_gps(value)
    if gps is None or len(value.split(",")) != 2:
        raise ProviderError("DWD: invalid coordinates")
    lat, lon = gps
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ProviderError("DWD: invalid coordinates")
    # DWD WFS's native EPSG:4326 CQL axis order is latitude, longitude.
    # Verified against the municipal layer; only numeric inputs reach CQL.
    return "Warngebiete_Gemeinden", f"INTERSECTS(SHAPE, POINT({lat} {lon}))"


async def _resolve_cells(
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    user_agent: str | None,
) -> frozenset[str]:
    """Resolve the configured scope to official warning-cell identifiers."""
    layer, expression = _scope(config)
    params = {
        "service": "WFS",
        "version": "2.0.0",
        "request": "GetFeature",
        "typeNames": f"dwd:{layer}",
        "outputFormat": "application/json",
        "propertyName": "WARNCELLID",
        "count": "16",
        "CQL_FILTER": expression,
    }
    try:
        async with session.get(
            DWD_WFS_URL,
            params=params,
            headers={"User-Agent": user_agent} if user_agent else None,
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                raise ProviderError(f"DWD WFS: HTTP {response.status}")
            data = await response.json(content_type=None)
    except (aiohttp.ClientError, ValueError) as err:
        raise ProviderError("DWD: warning cell lookup failed") from err
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise ProviderError("DWD: invalid warning cell response")
    features = data.get("features")
    if not isinstance(features, list):
        raise ProviderError("DWD: missing warning cells")
    if len(features) > 16 or (
        isinstance(data.get("numberMatched"), int)
        and data["numberMatched"] > len(features)
    ):
        raise ProviderError("DWD: incomplete warning cell response")
    cells: set[str] = set()
    for feature in features:
        try:
            cell = str(feature["properties"]["WARNCELLID"])
        except (KeyError, TypeError) as err:
            raise ProviderError("DWD: malformed warning cell") from err
        if not valid_cell(cell):
            raise ProviderError("DWD: malformed warning cell")
        cells.add(cell)
    requested = str(config.get(CONF_ZONE_ID) or "").strip()
    if requested and cells and cells != {requested}:
        raise ProviderError("DWD: warning cell lookup mismatch")
    if not requested and any(cell[0] not in "78" for cell in cells):
        raise ProviderError("DWD: invalid municipal warning cell")
    return frozenset(cells)


def _geometry(info: CAPInfoDoc) -> dict[str, Any] | None:
    """DWD encodes holes as EXCLUDE_POLYGON geocodes on their own area."""
    polygons = []
    for area in info.areas:
        holes = []
        for value in area.geocodes.get("EXCLUDE_POLYGON", []):
            ring = parse_cap_polygon_text(value)
            if ring is None or (normalized := normalize_ring(ring)) is None:
                raise ProviderError("DWD: invalid exclusion polygon")
            holes.append(normalized)
        if holes and len(area.polygons) != 1:
            raise ProviderError("DWD: ambiguous exclusion polygons")
        for raw in area.polygons:
            outer = normalize_ring(raw)
            if outer is None:
                raise ProviderError("DWD: invalid polygon")
            polygons.append([outer, *holes])
    if not polygons:
        return None
    if len(polygons) == 1:
        return {"type": "Polygon", "coordinates": polygons[0]}
    return {"type": "MultiPolygon", "coordinates": polygons}


def parse_snapshot(body: bytes) -> list[CAPDoc]:
    """Bound ZIP expansion; parse every member before accepting the snapshot."""
    if len(body) > _MAX_DOWNLOAD:
        raise ProviderError("DWD: oversized snapshot")
    docs: dict[str, CAPDoc] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            members = archive.infolist()
            if (
                len(members) > _MAX_MEMBERS
                or sum(member.file_size for member in members) > _MAX_UNPACKED
            ):
                raise ProviderError("DWD: oversized archive")
            for member in members:
                if member.is_dir():
                    continue
                if not member.filename.lower().endswith(".xml"):
                    raise ProviderError("DWD: unexpected archive member")
                root = ET.fromstring(archive.read(member))
                if root.tag != _CAP_TAG:
                    raise ProviderError("DWD: unexpected CAP document")
                doc = cap_doc_from_element(root)
                if (
                    not doc.identifier
                    or not doc.sender
                    or not doc.status
                    or not doc.msg_type
                    or not doc.scope
                    or not doc.sent
                ):
                    raise ProviderError("DWD: incomplete CAP document")
                if not doc.infos and doc.msg_type not in {"Cancel", "Ack", "Error"}:
                    raise ProviderError("DWD: missing CAP info")
                if doc.identifier in docs:
                    raise ProviderError("DWD: duplicate CAP identifier")
                docs[doc.identifier] = doc
    except (
        zipfile.BadZipFile,
        ET.ParseError,
        DefusedXmlException,
        RuntimeError,
        NotImplementedError,
        OSError,
        ValueError,
    ) as err:
        raise ProviderError("DWD: malformed CAP archive") from err
    return list(docs.values())


def alerts_for_cells(
    docs: list[CAPDoc], cells: frozenset[str], *, include_tests: bool = False
) -> list[CAPAlert]:
    """Scope the complete snapshot before publishing; retain CAP references.

    Resolve supersession before local filtering: a revision may remove the
    selected cell. A complete snapshot's absence is authoritative only after
    every document was read successfully.
    """
    admitted = [
        doc
        for doc in docs
        if doc.scope == "Public"
        and admits_status(doc.status, include_tests=include_tests)
        and doc.msg_type in {"Alert", "Update", "Cancel"}
    ]
    alerts = []
    for doc in resolve_chain_leaves(admitted):
        info = select_info(doc, "de")
        codes = info.geocodes.get("WARNCELLID", [])
        if not codes and doc.msg_type != "Cancel":
            raise ProviderError("DWD: active warning has no warning cell")
        if not cells.intersection(codes):
            continue
        geocodes = {k: v for k, v in info.geocodes.items() if k != "EXCLUDE_POLYGON"}
        parameters: dict[str, Any] = dict(info.parameters)
        parameters.update(info.event_codes)
        parameters["dwd_level"] = _LEVELS.get(info.severity)
        parameters["dwd_advisory"] = info.urgency == "Future"
        alerts.append(
            CAPAlert(
                id=hashlib.sha256(doc.identifier.encode()).hexdigest()[:12],
                identifier=doc.identifier,
                url=info.web or "https://www.dwd.de/warnungen",
                sender=doc.sender,
                sender_name=info.sender_name,
                status=doc.status,
                scope=doc.scope,
                msg_type=doc.msg_type,
                event=info.event,
                category=info.category,
                urgency=info.urgency,
                severity=info.severity,
                certainty=info.certainty,
                response_type=",".join(info.response_type),
                sent=doc.sent,
                effective=info.effective,
                onset=info.onset,
                expires=info.expires,
                headline=info.headline,
                description=info.description,
                instruction=info.instruction or None,
                web=info.web,
                area_desc=info.area_desc,
                geocodes=geocodes_from(geocodes),
                geometry=_geometry(info),
                references=tuple(ref for _, ref, _ in doc.references),
                parameters=parameters,
                language=info.language,
                provider="dwd",
            )
        )
    return alerts


def _check_freshness(value: str | None) -> datetime:
    """Reject a stale status feed rather than reporting a false all-clear."""
    if not value:
        raise ProviderError("DWD: snapshot lacks Last-Modified")
    try:
        modified = parsedate_to_datetime(value)
        if modified.tzinfo is None:
            modified = modified.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError) as err:
        raise ProviderError("DWD: invalid snapshot timestamp") from err
    age = datetime.now(timezone.utc) - modified
    if age < -timedelta(minutes=5):
        raise ProviderError("DWD: future status timestamp")
    if age > _MAX_AGE:
        raise ProviderError("DWD: stale status snapshot")
    return modified + _MAX_AGE


class _SnapshotState:
    """One conditional snapshot per product and HA instance."""

    def __init__(self) -> None:
        """Initialize the per-product conditional archive state and concurrency lock."""
        self.lock = asyncio.Lock()
        self.generation = 0
        self.modified: str | None = None
        self.docs: list[CAPDoc] | None = None

    async def fetch(
        self, session: aiohttp.ClientSession, url: str, user_agent: str | None
    ) -> tuple[list[CAPDoc], datetime]:
        """Share overlapping refreshes while revalidating the archive for sequential polls."""
        generation = self.generation
        async with self.lock:
            # Only overlapping polls share the newly verified snapshot.
            # Sequential polls always revalidate with DWD.
            if self.generation != generation and self.docs is not None:
                return self.docs, _check_freshness(self.modified)
            headers = {"User-Agent": user_agent} if user_agent else {}
            if self.modified:
                headers["If-Modified-Since"] = self.modified
            try:
                async with session.get(
                    url, headers=headers, allow_redirects=False
                ) as response:
                    if response.status == 304:
                        if self.docs is None:
                            raise ProviderError("DWD: 304 without a cached snapshot")
                        modified, docs = self.modified, self.docs
                        deadline = _check_freshness(modified)
                    elif response.status == 200:
                        modified = response.headers.get("Last-Modified")
                        deadline = _check_freshness(modified)
                        body = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            body.extend(chunk)
                            if len(body) > _MAX_DOWNLOAD:
                                raise ProviderError("DWD: oversized snapshot")
                        docs = await asyncio.to_thread(parse_snapshot, bytes(body))
                    else:
                        raise ProviderError(f"DWD: HTTP {response.status}")
            except aiohttp.ClientError as err:
                raise ProviderError("DWD: download failed") from err
            self.modified, self.docs = modified, docs
            self.generation += 1
            return docs, deadline


# The shared CAP cache is allocated once per HA instance and owned by HA.
# Weak keys release the product snapshots when that instance is torn down.
_SHARED_SNAPSHOTS: WeakKeyDictionary[CAPContentCache, dict[str, _SnapshotState]] = (
    WeakKeyDictionary()
)


class DWDProvider:
    """Fixed-location direct DWD provider."""

    def __init__(self) -> None:
        """Initialize the cached scope, snapshot validator and parsed status archive."""
        self._scope_key: tuple[str, str] | None = None
        self._scope_checked: datetime | None = None
        self._cells: frozenset[str] = frozenset()
        self._snapshots: dict[str, _SnapshotState] = {}
        self.snapshot_valid_until: datetime | None = None

    @property
    def name(self) -> str:
        """Return the stable provider ID used for direct German weather alerts."""
        return "dwd"

    @property
    def conventions(self) -> Mapping[str, SourceConventions]:
        """Return the registered normalization conventions for direct German weather alerts."""
        return CONVENTIONS

    async def async_validate_config(
        self,
        session: aiohttp.ClientSession,
        config: Mapping[str, Any],
        *,
        user_agent: str | None = None,
    ) -> str | None:
        """Check whether the requested static scope resolves to a supported warning cell."""
        try:
            cells = await _resolve_cells(session, config, user_agent)
        except ProviderError:
            return "cannot_connect"
        return None if cells else "dwd_unknown_location"

    async def async_fetch(
        self,
        session: aiohttp.ClientSession,
        config: Mapping[str, Any],
        options: Mapping[str, Any],
        *,
        cap_content_cache: CAPContentCache | None = None,
        user_agent: str | None = None,
    ) -> list[CAPAlert]:
        """Refresh the authoritative DWD archive and return warnings for the fixed cells."""
        key = _scope(config)
        now = datetime.now(timezone.utc)
        if (
            key != self._scope_key
            or self._scope_checked is None
            or now - self._scope_checked >= _SCOPE_TTL
        ):
            cells = await _resolve_cells(session, config, user_agent)
            if not cells:
                raise ProviderError("DWD: location has no warning cell")
            self._cells = cells
            self._scope_key = key
            self._scope_checked = now
        product = "DISTRICT" if key[0] == "Warngebiete_Kreise" else "COMMUNEUNION"
        url = DWD_CAP_URL.format(product=product)
        snapshots = (
            _SHARED_SNAPSHOTS.setdefault(cap_content_cache, {})
            if cap_content_cache is not None
            else self._snapshots
        )
        snapshot = snapshots.setdefault(url, _SnapshotState())
        docs, deadline = await snapshot.fetch(session, url, user_agent)
        alerts = await asyncio.to_thread(
            alerts_for_cells,
            docs,
            self._cells,
            include_tests=wants_test_messages(options),
        )
        self.snapshot_valid_until = deadline
        return alerts
