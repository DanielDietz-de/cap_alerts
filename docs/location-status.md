# Location status, schema 1

Configure provider entries for the **same fixed location**, then create a CAP
Alerts **Location status** entry and choose every required entry. For Germany
select both the direct DWD and BBK entries. Coordinates or warning-cell/district
selection remain the source configuration; the aggregate never follows a
device tracker. Selecting a source is an explicit operator assertion that its
scope covers this location. Reconfiguration invalidates the stored scope
fingerprint until the operator reselects the changed source.
From 2026.11.2, all selected sources may explicitly follow the HA home.
Do not mix home-following and independently fixed scopes in one aggregate:
that group could otherwise cover different places after a relocation. An
existing group whose source is explicitly reconfigured must be reselected
because its stored scope fingerprint changed. An all-home group's membership
remains stable on an ordinary home move. Until new coverage is verified,
old-scope records and deadlines are excluded from the aggregate and summary.
See [home location](home-location.md).

One sensor is registered under the location device (translation key
`location_status`). Its entity ID is assigned by Home Assistant and may be
renamed. Consumers should configure that entity explicitly, not discover a
random matching sensor. Each source also exposes `source_health` and
`last_successful_poll`.

| State | Meaning |
| --- | --- |
| `clear` | All configured required sources are healthy and fresh; no live actual warning is known. |
| `warning` | At least one active or upcoming actual warning is known; read severity and coverage separately. |
| `degraded` | No warning known, but some required data is incomplete, stale or unavailable. |
| `unknown` | No verified result yet, or expected sources are missing/uninitialized. |

Read `schema_version` (currently 1), `coverage` (complete/degraded/unknown),
`all_clear`, `severity`, `active_severity`, `upcoming_severity`,
`active_count`, `upcoming_count`, `unconfirmed_count`, `required_sources`,
`healthy_sources`, `last_successful_poll`, `fresh_until`, `sources`,
`alerts` and `alerts_truncated`, plus `top_active`, `top_upcoming`,
`next_transition_at` and `uncertain_count`. Timestamps use ISO-8601 UTC. `last_successful_poll`
and `fresh_until` are the oldest deadline across required sources, null when
not all sources have an observation. A partial fetch never advances the
successful-poll timestamp. The deadline is at most two configured polling
intervals plus request timeout after the last complete poll, capped by any
provider snapshot deadline. The sensor
reconciles immediately on source updates and checks deadlines every 15 seconds.

**Overlay invariant:** display all-clear only when the sensor is available,
schema is supported, state is clear, `all_clear` is true, coverage is complete
and the current time precedes `fresh_until`. Treat any missing field, unknown
schema, missing/unavailable entity, expired deadline, or malformed payload as
unknown. Keep a known warning visible even when coverage is degraded. Use
severity and active/upcoming classification to render the warning layer; never
turn a zero count into green on its own.

Every source row lists its status, completeness, last attempt, last complete
poll, last partial poll, last failure, deadline and machine-readable issues.
Missing sources are retained as required; a disabled source does not disappear
from the contract. Examples of BBK degradation include `index:mowas`,
`index:katwarn`, `document_missing`, `document_invalid`, and
`geometry_missing` for GPS filtering. Known warnings absent from a partial
snapshot are retained as unconfirmed, not inferred to be cancelled. A
published expiry still ends the incident on the first reconciliation at or
after that boundary, even during incomplete coverage.
A valid official BBK archive withdrawal is not a failed request.

When a grouped DWD source fails and BBK's weather relay was disabled, BBK
temporarily queries its DWD channel on its next poll. This is supplementary
coverage only, never a substitute for complete direct DWD coverage. Explicit
shared CAP revision identifiers can be deduplicated; unrelated warnings are
not merged by headline. Test/exercise messages do not contribute to the overlay.
The list is a compact preview (up to 12 items); counts reflect the entire set.
Use the individual alert entities for full details and geometry.

See the [shared summary API](summary-contract.md) for a read-only projection of
selected count sensors, permission checks, exact top records and the versioned
fixture. Native aggregate counts are observed counts; an incomplete zero must
never be used as evidence of absence.
