# Privacy and operational boundaries

CAP Alerts sends only the requests needed for the chosen official sources.
There is no installation identifier, analytics endpoint, beacon, or telemetry
SDK. All HTTP requests use a common contact User-Agent and a separate
cookie-free, proxy-free HTTPS client. Provider destinations are reviewed
in source; unexpected endpoints fail closed. WMO sources that require insecure
HTTP or unreviewed hosts are not available until a secure endpoint is reviewed.
TLS verification is not disabled. NAAD streaming verifies the hostname and
connects only to public addresses. A failed TCP or TLS attempt is bounded
and falls back to remaining validated addresses using the original hostname
and TLS verification; no private address or insecure fallback is attempted.

Home Assistant stores selected source scopes locally. The home-reference mode
stores a reference and, where available for country-dependent feeds, the
confirmed system country, not a second copy of the GPS coordinates. Resolve
the point from HA at runtime; existing providers receive only the point they
need. No additional reverse-geocoding service or mobile device is consulted. Some providers need a
position in the request (DWD WFS, NWS point queries, GeoSphere); use a warning
cell or regional selector where available to avoid sending precise coordinates.
DWD refreshes its official cell resolution at setup and daily. No location is
sent with the national CAP snapshot. IP addresses and the request necessary
for the selected scope are visible to the official endpoint. The location
aggregate itself is local and makes no additional network requests.

Diagnostic downloads redact configured coordinates, zone/region identifiers,
tracker entity IDs, geocode filters and codes. Public CAP alert identifiers
and event timing may still reveal regional relevance; review diagnostics
before sharing. Local HA backups and older logs can contain previously stored
coordinates or legacy identifiers; no historical backup or Recorder database
is silently rewritten. Delete old data only according to the operator's policy.
Use HA's Recorder exclusion/purge policy to control history retention. CAP
Alerts stores a bounded cache and current warning lifecycle records; the
aggregate's large source/alert lists are excluded from Recorder attributes.

Maintenance scripts are not installed with the integration. Use only a
disposable development instance and explicit revocable test credentials;
never provide production administrator credentials to capture or test tools.
Automated public issue publication of untrusted external probe content is
disabled. Security reporting is private. Official warning apps remain the
authoritative independent fallback.

## Optional weather data

Enabling Open-Meteo or Bright Sky weather explicitly shares the configured HA home coordinates rounded to four decimals with those providers. They are disabled by default; no new weather requests occur on warning-only installations. Weather diagnostics omit source entity IDs, raw data, coordinates and private scope binding. See [weather fusion privacy and provider terms](weather-fusion.md#security-privacy-lifecycle).
