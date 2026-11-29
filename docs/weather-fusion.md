# Optional weather fusion (2026.11.3)

CAP Alerts now also provides a native Home Assistant weather device for the configured
home. This is a separate **optional config entry** under the existing integration.
It is not a new warning provider, and existing warning entries need no migration.

## Setup

1. Keep all existing DWD, BBK and location-status entries enabled.
2. In Settings → Devices & services → Add integration → CAP Alerts, choose **Weather
   data and forecasts** (formerly Weather fusion). Home Assistant must have a valid home location. There is one weather
   fusion entry per HA instance, following that home.
3. Enable Open-Meteo (public non-commercial endpoint; see terms) and choose a model.
   Best Match is the default selection. ICON Seamless, ICON D2, ICON EU and ECMWF IFS
   0.25° are explicit alternatives; missing model fields or coverage stay unknown.
4. For Germany (configured HA country DE), optionally enable Bright Sky station
   observations and DWD radar via Bright Sky. No key is required. Each external
   option is off initially and independently selected.
5. Optionally select up to four existing native weather entities for the same home,
   for example `weather.home` from MET Norway. Order determines their fallback
   priority. Known fixed coordinates inconsistent with the HA home are rejected;
   verify the location manually where the source does not expose a scope.
6. Optional entity selectors appear only when compatible, enabled entities
   exist. DWD Precipitation type now (HymecNG) supplies the observed precipitation
   type; CAP selects only that sensor, not the other DWD precipitation
   metrics. Moon phase is calculated locally with Astral by default, so
   the native Moon integration is not required. Choose an outdoor temperature
   sensor only if one is available for the same home.
7. Save. The device is named **CAP Weather Home**. In the entity registry find its
   native `weather.*` entity (normally `weather.cap_weather_home`), its metric
   sensors and diagnostic sensors. The actual entity ID depends on HA registration
   and user renames; use the registry or a selector rather than assuming it.

## Add or change sources after installation

The existing weather hub does not need to be removed or created again.

1. For DWD precipitation type, install
   [DWD Precipitation](https://github.com/Hoffmann77/ha-dwd-precipitation)
   via HACS and add that integration for the same Home Assistant home.
2. In the DWD Precipitation Home entry's options, open **Advanced → Add
   technical details to the sensors** (formerly Extra state attributes).
   Ensure its **Precipitation type now** sensor is enabled and
   publishes a valid `source_timestamp`. This is independent of the CAP DWD
   warning feed and of Bright Sky radar precipitation rates.
3. Open **Settings → Devices & services → CAP Alerts → CAP Weather Home →
   three-dot menu → Reconfigure**. Do not select **Add hub** again.
   The same form now offers the compatible sensor; the existing compatible
   sources and settings are prefilled. Select the new precipitation type
   sensor, retain the other settings, then save.
4. To remove an optional source, clear its selection and save. Deleted,
   disabled or no-longer-compatible entities are not offered and saving drops
   those assignments. An unavailable but still registered and compatible
   source remains selectable; runtime freshness checks still apply.

The weather options dialog also points to this reconfiguration path. Reconfigure
updates the same entry and retains its entity identity; warning entries are not
changed.

Recommended for Heimat: keep the current MET weather entity; add Open-Meteo Best
Match (or ICON Seamless), Bright Sky observations/radar, and use MET as a fallback.
Do not install an additional MET/HA weather entry solely for CAP. Reconfigure the
weather entry to change sources; the warning entries and their options remain intact.

## Data flow and coexistence

```text
DWD/BBK/other warning feeds --> existing CAP alert coordinator(s)
                             --> location status + cap_alerts/summary v1
Open-Meteo/Bright Sky/native HA/local observations --> WeatherCoordinator
                             --> native WeatherEntity + metric sensors
Heimat/Jarvis/automations --> explicitly selected weather + warning entities
```

The two subsystems share the integration domain and configured home, but not a
coordinator, alert store, warning lifecycle, polling schedule or HTTP connection
pool. Weather is never converted into a CAP incident. Neither a dry radar pixel
nor a weather provider's status can dismiss a warning or synthesize an all-clear.
The existing summary command remains schema 1 with unchanged ACLs and semantics.
Weather entry IDs are excluded from warning-location source selection and geometry
access; removing/reconfiguring the optional entry must not modify alert entries.

Consumers needing both data sets read the native weather entity and their existing
CAP location-status sensor or authenticated `cap_alerts/summary` request for the
same explicitly selected home scope. Do not mix a weather entry with a warning
group for a different location. No second CAP summary protocol is required.

## Fusion and quality

- Canonical units: °C, %, hPa, km/h, degrees, km visibility, mm/hour liquid
  precipitation equivalent, cm/hour snowfall depth, W/m² solar radiation.
  Values with absent/unrecognized units, invalid timestamps or implausible
  ranges are discarded. Unknown is never replaced with zero.
- Current selection is field-by-field: explicit local outdoor temperature first,
  optional radar precipitation-type observation for condition, DWD station
  observation, Open-Meteo, then selected native weather sources in their order.
  Missing fields fall through independently. A station observation may be up to
  25 km away; do not represent it as a sensor at the house.
- Model current fields have an explicit valid time; native source freshness is
  based on HA's `last_reported`, not a guaranteed provider observation timestamp.
  Current model/station/native records expire after 90 minutes (future tolerance
  five minutes); local temperature uses 30 minutes, native radar type 15 minutes.
- Direct radar amount is a separate observation, not an arithmetic average with
  model rainfall. DWD RV is a 1-km, five-minute estimate via Bright Sky. The
  selected pixel is decoded from at most a 3×3 cell raster. Forecast intervals
  come from the same observation run, only contiguous valid five-minute points,
  at most two hours. Negative/missing pixels or unavailable coverage stay unknown.
  Radar does not distinguish precipitation phase; the optional DWD type sensor
  is separate. Snowfall depth and liquid-water equivalent are different units.
- Start/end are estimates of the first wet/dry transition after now, at
  five-minute granularity, only when supported by contiguous forecast data.
  Null means no supported boundary, **not** a guarantee that it will stay dry.
- Hourly forecasts join exact UTC valid-time slots, at most 72 hours; preceding
  hour Open-Meteo accumulation/probability is aligned to the interval start.
  Daily forecasts use a selected native daily series, otherwise full local
  calendar days aggregated from complete hourly rows, including DST. Partial
  days and incomplete precipitation sums are not invented. For fractional-hour
  UTC offsets, Open-Meteo supplies a separate daily series with explicit local
  calendar dates and validated units/temperature extrema. A failed daily request
  does not invalidate current/hourly weather. Daily condition in
  the derived series is the most common supplied daytime condition.
- No averaging across unknown/overlapping model families. Provenance identifies
  the selected source per current field; spread measures numeric max-minus-min
  for comparable fields; categorical agreement is unknown, consistent, agree,
  or disagree. These are diagnostics, not calibrated confidence probabilities.
  Multiple relays of the same model cannot create independent confirmation.
- Poll every five minutes; successful Open-Meteo results are reused for 15 minutes
  within their freshness boundary. Requests are bounded and exceptions isolated.
  No stale cached weather is reported as current after source failure.

## Consumer contract (weather schema 1)

Use Home Assistant's standard state and native weather attributes for temperature,
humidity, pressure, wind speed/gust/direction, cloud coverage, visibility, dew
point, apparent temperature and UV index. Use the standard
`weather.get_forecasts` service with `type: hourly` or `daily`; normal forecast
subscriptions also work. Home Assistant converts native standard values to the
user's configured units. Custom rates and radiation below retain canonical units.

Additional attributes:
| Attribute | Meaning |
| --- | --- |
| `weather_schema` | 1; weather contract independent of CAP warning summary |
| `weather_sources`, `weather_missing_sources` | Available and configured missing sources |
| `weather_provenance`, `weather_spread` | Per-field selected source and numeric discrepancy |
| `weather_agreement` | Categorical consistency, not a probability |
| `weather_updated_at`, `weather_source_times` | Snapshot creation and individual valid/report times, UTC ISO8601 |
| `precipitation_rate`, `rain_rate` | Model liquid equivalent and total rain rate in mm/h (rain + convective showers only when both are supplied) |
| `snowfall_rate` | Model snow depth rate in cm/h |
| `radar_precipitation_rate`, `radar_observed_at` | Radar estimate and observation time (mm/h) |
| `radar_nowcast_start`, `radar_nowcast_end`, `radar_valid_until` | Nullable UTC timestamps, forecast transitions/horizon |
| `precipitation_type` | Optional DWD type observation, not inferred from rainfall |
| `solar_radiation` | Model W/m² |
| `moon_phase` | One of eight HA-compatible lunar phases |

Native metric sensors expose precipitation/radar rates, lunar phase, precipitation
type, solar radiation, radar timestamps and source diagnostics. Standard weather
attributes are not duplicated as separate sensors. A missing current condition
makes the weather entity unavailable; independently valid metric sensors can still
be used. Consumers must handle unknown/unavailable and missing fields. Use
`sun.sun` for current solar elevation/azimuth and sun above horizon. Keep warning
severity from the existing CAP summary as a separate layer.

## Security, privacy, lifecycle

Direct opt-in APIs receive rounded home coordinates (four decimals, still
location-sensitive), not credentials, address or an installation identifier.
Fixed host allowlists, public-IP socket guard, no redirects, no cookies/proxy,
bounded responses/timeouts and separate weather connection pool apply. Native
providers use their existing HA integration; CAP does not send their credentials
or poll their external APIs directly. Diagnostics omit coordinates, scope hashes,
entity IDs, raw payloads and endpoint query strings. The source binding stores a
private salted fingerprint of the confirmed home, not its coordinates. It is not
a secret/encryption mechanism. Direct providers follow HA home; selected
stationary sources are suppressed after relocation until reconfigured, even
after restart. Existing CAP home/country checks continue independently.
Bright Sky external options are disabled outside configured country DE.

Removal unloads only the weather device/sensors; no warning changes. Roll back
by removing the optional weather entry before reverting to a previous CAP version
and restoring the prior package. No automatic changes to dashboards, automations
or existing weather source entities.

## Source documentation

- [Open-Meteo Forecast API and model/field definitions](https://open-meteo.com/en/docs)
  ([terms and attribution](https://open-meteo.com/en/terms), CC BY 4.0 data;
  free public API intended for non-commercial usage).
- [Bright Sky API](https://brightsky.dev/docs/) — DWD station and radar data;
  give attribution to DWD and Bright Sky. Radar is an estimate, not an alert.
- [Home Assistant weather integration](https://www.home-assistant.io/integrations/weather/)
  and [native weather entity](https://developers.home-assistant.io/docs/core/entity/weather/).
- [CAP warning summary v1](summary-contract.md), [home location](home-location.md).
