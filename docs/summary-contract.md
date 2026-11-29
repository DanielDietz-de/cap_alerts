# Scoped warning summary API (schema 1)

The existing [location-status sensor](location-status.md) is the preferred
subscription surface for a configured location. The additive authenticated
WebSocket command provides a fresh, read-only projection of the **same**
location/coordinator logic for clients that need selected source snapshots.
It neither contacts an upstream provider nor changes entity state. There is
no separate cache, polling service or warning classification engine.

## Request and access control

Send over the existing authenticated Home Assistant WebSocket:

```json
{"type":"cap_alerts/summary","entity_ids":["sensor.example_dwd_count","sensor.example_bbk_count"]}
```

Supply 1–12 distinct, explicitly configured count-sensor entity IDs. Resolve
through the registry rather than by naming convention; renames are supported
when the configuration is updated. Only fixed CAP provider entries are valid.
The caller needs read access to the count entity and every contributing
incident, unless HA grants read access to all entities. A missing, forbidden,
disabled, unloaded or unsupported selector returns the same unknown response,
without revealing provider information. Request schema errors are rejected by
HA. No raw coordinates, source configuration, URLs, credentials or polygons
are returned. The separately configured location-status entity uses HA's own
entity access policy; an operator who grants read access to that aggregate
also grants access to its summarized alert details.

## Response

The complete synthetic reference fixture is
[`tests/fixtures/cap-summary-v1.json`](../tests/fixtures/cap-summary-v1.json).
Producer tests compare the real response to this exact fixture. Consumers must
check `schema == 1`, explicitly requested selectors, and every source's data
coverage. `observed_at` and the timestamps are ISO-8601 UTC strings.

| Field | Semantics |
| --- | --- |
| `coverage` | `complete`, `partial`, `stale`, `unavailable`, or `unknown`. |
| `last_success` | Last complete successful provider poll, not last change in warnings. |
| `valid_until` | Freshness deadline, additionally capped by any provider snapshot expiry. |
| `next_transition_at` | Earliest future onset or expiry; null if no known transition. |
| `active`, `upcoming` | Separate groups, never use a future advisory as a current warning. |
| Group `count` | Observed positive count; zero only when coverage is complete; null for an unverified empty result. |
| Group `severity` | CAP `minor`, `moderate`, `severe`, `extreme`, `unknown`, or `none` on verified absence. |
| Group `top` | Highest severity record, independently selected before list truncation; null if no observed warning. |

The top record contains a stable incident ID, bounded event/headline, nullable
start and expiry, explicit advisory flag, confirmation flag, stale flag and
timing-unknown flag. `CAP Future` remains an advance advisory even if the
published onset passes. For other alerts use onset, then effective, then sent;
malformed supplied times are flagged, not fabricated. Expired and cancelled
records and Test/Exercise messages never become actual warnings. Unknown
severity and timing degrade coverage without suppressing a known higher
severity. At most the two selected top records per source are returned. The
full individual CAP alert entities retain instructions and original details.

A client can show positive observations under partial coverage, but **must
never infer an all-clear** without complete coverage, an unexpired
`valid_until`, a supported schema and no active or upcoming warning. Re-read
at relevant state updates and no later than the freshness or next transition
boundary; on transport, session or permission failure invalidate the cache.
Do not issue a request on every UI render. Use the existing authenticated HA
connection. Clear cached data on user, role or configured source changes.

Direct DWD levels 1–4 map to `minor`, `moderate`, `severe`, `extreme`; the
renderer can group the last two visually as critical while retaining the
actual level. BBK remains a separate civil-protection source. If an operator
chooses to disable the BBK DWD relay, verify identical geographical coverage
first. The source health contract reports a failed or partial fetch separately
from warning severity; direct DWD's cached archive remains bounded by its
Last-Modified validity even after a successful HTTP 304.

## Verification

`tests/test_summary_contract.py` covers the shared fixture, four severity
levels, active/upcoming transitions, malformed times, bounded top selection,
partial coverage, DWD source validity and renamed selectors. It exercises the
actual authenticated WebSocket with a HA read-only user and tests the denied
restricted-entity path without contacting real providers. See the release PR
for the final full-suite, CI and runtime acceptance evidence. These are
supplementary displays, not a substitute for official warning channels.
