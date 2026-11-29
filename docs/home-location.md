# Home Assistant home location

## Setup

Starting with 2026.11.2, choose the first option **Home Assistant home location
(recommended)** in any GPS-capable provider's location menu, then confirm.
No coordinate field or tracker is required. This is available for BBK, DWD,
NWS, ECCC, GeoSphere, GDACS, MeteoAlarm and WMO. For MeteoAlarm and WMO, choose
the country or authority feed first. AU and TWC have regional rather than GPS
filters and keep their original choices. Home Assistant's menu has no default
radio selection; the recommended option is listed first.

The home location must be set in the HA system configuration. Unset/onboarding
sentinels, out-of-range and non-finite coordinates are rejected. The existing
provider scope validation is run on the point before the entry is created.
The provider checks what its own service supports: DWD, for example, verifies
an official warning cell. A provider whose public feed has no geographic
validation endpoint cannot independently prove coverage from an empty feed.
Check that the chosen country/authority actually serves the configured home.

Where HA has a country configured, known national/country feed mismatches are
rejected, and a country-dependent home reference records the confirmed country.
Changing that country requires explicit reconfiguration of the appropriate
source rather than an automatic change of warning authority. GDACS has global
coverage. No country is guessed from coordinates and no new external geocoder
is introduced. Keep HA's configured country accurate.

## Existing installations

Manual GPS fields, district and warning-cell scopes, other regional filters
and moving trackers retain their old behavior. To change an existing entry,
use Reconfigure and explicitly choose the home-location option. The config
entry ID and options are preserved. A home reference has a stable scope key
independent of the current GPS point; duplicate references to the same
provider and selected feed are rejected. A manual point is still independent
because it does not follow future home moves.

For the Location status aggregate, select sources that all follow the home or
all use independently fixed scopes, not a mixture. Reconfirm group membership
after changing a source's scope mode; this preserves the existing source
fingerprint safety contract. For Germany, select home mode on both BBK and DWD
and choose both in Location status. Keep BBK's relay until equivalent DWD
coverage has been established.

## Relocation and runtime

The new entry stores `use_home_location: true` and the confirmed country when
applicable, not another copy of `gps_loc`. At setup, the coordinator captures
the current HA home and validates the scope with the provider. A
`core_config_updated` event affecting coordinates or country immediately
invalidates that coordinator, notifies entities, and schedules a standard HA
entry reload. Unrelated core settings do not cause reloads. New coordinates
are validated before polling the new scope; in-flight old-scope responses are
rejected. The original source identity remains stable. Invalid or unavailable
home settings fail closed; restore and partial-poll retention cannot carry
old-scope alerts into the new location after a move.

The existing schema-1 location aggregate and summary API are unchanged in
shape. Pending home relocation produces unknown coverage (no old alerts,
no successful-poll timestamp or validity deadline for that scope); diagnostics
report `scope_changed`. Confirmed new-scope warnings remain visible under
partial coverage without claiming all-clear. A frontend must continue to
invalidate its cached summary on source state changes and freshness/transition
boundaries. See [summary contract](summary-contract.md).

## Privacy and rollback

The coordinates are taken directly from HA and never put into the entry title
or unique ID. Provider network use is the same as the existing manual GPS
mode; some official services need the coordinates to resolve a region. The
resolved data and error messages use the established diagnostics redaction.
The core configuration event does not transmit a location to a new service.

Before rolling back to a version older than 2026.11.2, reconfigure home-mode
entries to a supported manual scope using the current release, or restore a
pre-upgrade HA backup. Older versions do not recognize the new reference; do
not run them with these new entries. Normal updates do not silently migrate
manual GPS entries.

## Tests

`tests/test_home_location.py` covers all sixteen setup/reconfiguration paths,
invalid and changing home, known country mismatches, duplicates, preserved
options, provider validation, reload signaling, restored/partial scope
transitions and the existing summary/aggregate contract. The reference Core
smoke test additionally exercises a real core configuration move with
synthetic points and mock provider feeds. Real upstream coverage remains a
live-installation acceptance step.
