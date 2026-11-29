"""DWD status snapshots and hazard group icons."""

from types import MappingProxyType

from ..conventions import ABSENCE_ENDS, SourceConventions
from ..model import CAPAlert

# DWD ``GROUP`` eventCode → mdi, for the BBK provider's DWD channel (issue
# #66). The code is the DWD CAP profile's hazard group — language-independent
# and on every DWD document, where ``event`` is German prose ("SCHWERE
# STURMBÖEN") and even the English block says "storm-force gusts", which no
# weather table carries a needle for. Groups not listed fall through to the
# text tables rather than to the fallback icon.
_DWD_GROUP_ICONS: dict[str, str] = {
    "WIND": "mdi:weather-windy",
    "TORNADO": "mdi:weather-tornado",
    "THUNDERSTORM": "mdi:weather-lightning",
    "RAIN": "mdi:weather-pouring",
    "HAIL": "mdi:weather-hail",
    "SNOWFALL": "mdi:snowflake",
    "ICE": "mdi:snowflake-melt",
    "GLAZE": "mdi:snowflake-melt",
    # A "MARKANTE GLÄTTE" warning carries both of these and neither ICE nor
    # GLAZE, and its English event ("significant icy surfaces") matches no
    # needle (#415). The parser keeps the last GROUP of a document, so both
    # are mapped.
    "SLIPPERINESS": "mdi:snowflake-melt",
    "BLACK_ICE": "mdi:snowflake-melt",
    "FROST": "mdi:snowflake-thermometer",
    "THAW": "mdi:snowflake-melt",
    "FOG": "mdi:weather-fog",
    "HEAT": "mdi:weather-sunny-alert",
    "UV": "mdi:weather-sunny-alert",
}


def dwd_icon(alert: CAPAlert, event: str) -> str | None:
    """Classify the DWD CAP GROUP regardless of text language."""
    if not event:
        return None
    group = (alert.parameters or {}).get("GROUP", "")
    return _DWD_GROUP_ICONS.get(str(group).strip().upper())


CONVENTIONS = MappingProxyType(
    {"dwd": SourceConventions(absence_policy=ABSENCE_ENDS, icon=dwd_icon)}
)
