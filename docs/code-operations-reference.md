# Code and operations reference

## Supported release

Version 2026.11.1 was the first fork release on the Home Assistant 2026.11
train. Version 2026.11.2 adds automatic home references. The minimum HA version is defined in `hacs.json`; the exact reference
Core and test Core versions are in `requirements_smoke.txt` and
`requirements_test.txt`. Releases are published only through the gated
[release procedure](fork-release-policy.md), never by a branch hash.

## Implementation map

| Concern | Canonical implementation |
| --- | --- |
| Integration lifecycle, setup, unload, restore | `__init__.py`, `coordinator.py`, `restore.py` |
| CAP data model, classification, timestamps | `model.py`, `normalize.py`, `conventions.py`, `icons.py` |
| Provider scope and configuration | `config_flow.py`, `flows/`, `const.py`, `issues.py`, `repairs.py` |
| Provider selection, acquisition and normalization | `providers/__init__.py`, provider modules and their convention tables |
| Network boundaries and completeness | `providers/transport.py`, `providers/quality.py`, `providers/cap_content_cache.py`, `providers/revalidate.py` |
| Alert reconciliation and persisted incident lifecycle | `store.py`, `restore.py` |
| Local status, scope fingerprint and freshness | `location.py` |
| Authenticated summary projection | `summary.py`, `websocket.py` |
| Sensor/button/stream health | `sensor.py`, `button.py`, `binary_sensor.py` |
| Geometry and ACLs | `geometry_store.py`, `geometry_access.py`, `views.py`, `websocket.py` |
| Automations and activity log | `trigger.py`, `logbook.py`, `triggers.yaml` |
| Diagnostics, bounded attributes | `diagnostics.py`, `payload.py` |

All shipped Python functions, including callbacks, properties and protocol
methods, carry an inline docstring. `tests/test_inline_documentation.py`
enforces this in the normal test suite. Each module has its own source-level
implementation guidance; the [architecture](architecture.md) and
[frontend hints](frontend_hints.md) document behavior, not a second copy of
runtime code. See [events](events.md) for lifecycle and triggers.

## Install, configure, verify

1. Back up the existing HA configuration and installed integration version.
   Add `https://github.com/DanielDietz-de/cap_alerts` as a custom Integration
   repository in the native Marketplace or HACS, choose the named release
   and install it. For manual installation, extract the release ZIP
   into `custom_components/cap_alerts` (the archive root is the integration).
   Do not combine old and new files. Restart HA through its normal controls.
2. In Devices & services, add CAP Alerts twice for Germany: direct DWD and
   BBK. Select **Home Assistant home location (recommended)** for both and
   confirm, or use independently fixed scopes for both. No tracking entity
   is required. Add Location status and explicitly select both entries.
   See [home location](home-location.md) for reconfiguration and relocation. Keep the BBK DWD relay enabled until
   equivalent DWD coverage is established; disable it only by operator choice.
3. Check both source health entities, actual successful poll timestamps and
   the aggregate's coverage. A fresh complete zero is meaningful; unavailable
   or incomplete coverage is not an all-clear. Verify the four DWD levels,
   active/upcoming grouping and stale/expiry behavior using real observations
   when available and controlled synthetic fixtures outside production.
4. Configure a consumer using the exact location-status entity ID or the
   explicit selected count IDs in the [summary contract](summary-contract.md).
   Check admin and ordinary read-only access. Never copy coordinates, tokens,
   raw diagnostics or live warning records into Git.

## Failure handling and rollback

The provider update interval, request timeout and upstream validity bound
freshness. On fetch failure, investigate the source health status, last
successful poll and redacted diagnostics before assuming an upstream outage.
The location aggregate and summary remain separate from the existing warning
count and change timestamps. Partial BBK channels cannot establish absence.
Retain known unexpired alerts with uncertainty explicitly visible. A new
version, changed scope or disabled source must not silently report clear.

To roll back, first disable the consumer or render its warning state unknown,
then reinstall the previous complete named integration release and restart HA;
restore the pre-upgrade backup if configuration semantics changed. This is the
fork's first named release, so a pre-install backup/removal is the initial
rollback target if no previous fork release exists. Revalidate the source and
entity registry after rollback. Never rely on this supplementary display as
an official emergency-warning delivery channel.

## Verification commands

Use the isolated development environment and pinned dependencies:

```sh
python -m pytest tests -q --cov --cov-fail-under=96
coverage report --include='custom_components/cap_alerts/config_flow.py,custom_components/cap_alerts/flows/*' --fail-under=100
ruff format --check custom_components/ tests/ scripts/
ruff check custom_components/ tests/ scripts/
mypy custom_components/cap_alerts
python scripts/check_release_version.py
python scripts/smoke_core.py
```

Run the floor-Core suite separately using the CI matrix pins. The release PR
must retain the actual CI, security scan, independent review and runtime
smoke results for its exact head. Do not treat synthetic fixtures as proof
of real German warning availability or a successful production installation.

## Weather subsystem (optional)

See [Weather fusion](weather-fusion.md) for all runtime interfaces and operation. The independent coordinator is in weather_data/coordinator.py, validated provider adapters in weather_data/providers.py and brightsky.py, pure fusion/nowcast logic in weather_data/model.py, and native HA entities in weather.py and weather_data/sensors.py. The optional weather config flow is flows/weather_fusion.py.
