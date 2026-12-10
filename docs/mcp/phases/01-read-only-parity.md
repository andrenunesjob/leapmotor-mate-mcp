# Phase 1. Read-only parity

PRs 02–05 can branch from `mcp` once PR 01 lands. They give agents the data behind Mate's pages and keep local reads separate from explicit provider queries. Use the PR 01 schemas, resolver, and inventory. Each branch owns its adapter, tests, and inventory entries. Change a Mate symbol only if `mcp/INVENTORY.md` assigns it to your PR. To change one assigned elsewhere, ask the coordinator to add a dependency. [Roles](../DEVELOPMENT-SPEC.md#phases-and-pull-requests) · [Shared contracts](../DEVELOPMENT-SPEC.md#tool-and-adapter-contracts)

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 02 | `feature/02-overview-vehicle-battery` | 01 | Status and observation semantics for PR 09 |
| 03 | `feature/03-trips-charges-prices` | 01 | Record ownership, history fields, and price semantics for PRs 07, 08, and 12 |
| 04 | `feature/04-statistics-events-reports` | 01 | Calendar, event grouping, fuel, and maintenance results for PR 07 |
| 05 | `feature/05-integrations-read` | 01 | Schedule snapshots, provider boundaries, and wallbox and settings reads for PRs 08, 11, and 12 |

## PR 02. Overview, vehicle, and battery

- [ ] Own Overview and Vehicle telemetry, current trip and charge, configured pack, tyres and history, V2L, battery health, full charges, parked drain, cloud link status, and polling history. Reuse scoped readers such as `get_latest_status`, `get_tyre_pressure_days`, `get_v2l_status`, `get_battery_health`, `get_vampire_drain`, `data_link`, and `polling_summary`. Keep observation ages, estimate sources, and the difference between unavailable data and a measured zero. [Database readers](../../../web/db_reader.py)
- [ ] Return the car picture through `mate_get_vehicle.picture` as an embedded image, under the size bound. Treat the Vehicle page's fresh signal read as an explicit provider operation, through PR 01's strict-VIN read helper. PR 09 owns refresh and boost. Build local charging status from stored samples. PR 05 owns the live Home Assistant comparison with the wallbox, so PR 02 makes no Home Assistant call. [Vehicle and charging handlers](../../../web/main.py)
- [ ] Replay BEV and REEV data for two cars while the browser switches cars. Check that values keep their vehicle, a repeated frame stays old after a successful poll, and poller silence, account refusal, and a single-car failure are distinguishable. Cached tools make zero cloud or Home Assistant calls.

## PR 03. Trips, charges, and prices

- [ ] Own trip and charge lists, day and month calendars, search, details, routes and similar trips, Map traces and station summaries, charge curves and places, and price configuration and coverage. Preserve merged-group semantics, per-piece billing basis, net and billed kWh, zero cost, and missing price. Keep any Home Assistant history query outside these reads. [History and pricing readers](../../../web/db_reader.py)
- [ ] Check vehicle ownership for every detail, track, and merged segment. Build search from fields the token's scopes can read, and apply the same rule to filters, counts, cursors, and text fallback. Protect place labels, route points, and station coordinates with `location`. Protect notes, purpose, and business partner with `record_text`. PR 12 owns CSV and GPX delivery. [Access scopes](../DEVELOPMENT-SPEC.md#scopes)
- [ ] Seed equal timestamps across pages, a newer record from the other car, hidden text and location markers, merged sessions, unpriced and free charges, and a track with gaps. Check stable pagination, scoped detail IDs, unchanged results when hidden text changes, and track size within the tool's bound. [Vehicle scoping regressions](../../../tests/test_vehicle_scoping.py)

## PR 04. Statistics, Events, Reports, fuel, and Maintenance

- [ ] Own Statistics and chart data, Events, monthly reports and cloud comparison, REEV and fuel, and Maintenance reads. Preserve Mate's calendar boundaries, report coverage, measured versus estimated breakdowns, and model gates. Key cloud caches by account, VIN, and query. Keep cached results local. Query the cloud only when the agent passes `refresh: true`, through PR 01's strict-VIN read helper, as described in the [tool catalog](../DEVELOPMENT-SPEC.md#tool-catalog). Add the `plugin_consumption` view and the fuel `calendar` view. List the cloud-backed views in the inventory. [Report and energy handlers](../../../web/main.py)
- [ ] Keep event observation grouping. Signal rows from the same reading share a timestamp and carry no inferred order. Trips, charges, and commands stay separate. Apply scopes before filters, counts, and pagination. Avoid browser handlers that detect fuel purchases or migrate tyre records while rendering. Some fuel helpers create tables while listing. Read legacy data without creating tables or writing conversions. [Event and fuel readers](../../../web/db_reader.py) · [Event grouping regression](../../../tests/test_the_list_reads_at_a_glance.py)
- [ ] Freeze time at a DST change, a month boundary, and an incomplete month. Assert that MCP returns the same numbers Mate's pages show, including source labels, coverage, and the difference between no fuel reading and zero fuel used. Check that repeated reads leave the database schema and rows unchanged.

## PR 05. Integration and schedule reads

- [ ] Own Navigation lookups, Settings and integration status with secrets masked, wallbox status, history and profiles, the live Home Assistant comparison with the car's charging, charge target and plan, native schedules, and Ready automation. Use the instance target for shared wallbox data and the strict resolver for native reads. Keep a successful empty result distinct from an unavailable provider. Return the full native schedule list with each entry marked as Mate-managed or not, and a `fingerprint` per view from `fingerprint.py`. PR 11 rejects writes whose fingerprint no longer matches. Keep upstream weekday representations where their meaning is unverified. [Navigation and schedule handlers](../../../web/main.py) · [Native readers](../../../web/command_client.py)
- [ ] For nearby chargers, combine the providers enabled in Mate. Require `location` when the lookup uses the car's position or returns a precise location. Document what each lookup sends to its provider. [Charger locator](../../../web/charger_locator.py)
- [ ] With fake providers, test cache misses, disabled providers, partial outage, exact outgoing fields, stale or absent positions, and secret masking. Check schedule reads on two cars while the browser switches, and after the requested VIN disappears. Check that reads leave vehicle and settings state unchanged. [Wallbox profile regressions](../../../tests/test_wallbox_profiles.py) · [Prepare car one-shots](../../../tests/test_prepare_car_oneshots.py)

## Exit gate

All checks in this phase are agent-run. Run `python -m pytest -q mcp/tests` and the affected upstream tests on each PR's current `mcp` base. Compare MCP results with Mate's page values on the same two-car fixture, using the `TestClient` page-parity method in the [verification section](../DEVELOPMENT-SPEC.md#verification-and-release). Each PR implements only its own tools from the [catalog](../DEVELOPMENT-SPEC.md#tool-catalog), returns results through the shared errors and outcomes, and uses the shared fakes. Each delivered inventory entry has a test for its scope and target. [Verification](../DEVELOPMENT-SPEC.md#verification-and-release)
