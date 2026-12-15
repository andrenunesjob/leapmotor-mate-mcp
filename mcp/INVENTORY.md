# Mate MCP capability inventory

Implementation base `e8cd76f10f65a1a4001458c359f547cea3dbc39b`; upstream `v5.10.5` `291aab10e9b920a8d40c66800ea8f42a02366b71`. The difference before PR 01 is planning documentation and its checker, not runtime code. Individual operations, scopes and confirmation defaults come from `mate_mcp.catalog.OPERATIONS`; a missing `implemented` flag is not an exposed tool.

## PR 01 dispositions

| Source / operation | Disposition | Target / scope | Effects and gates | Owner / evidence |
| --- | --- | --- | --- | --- |
| `web/db_reader.py:get_vehicles`, native `api_v2_bridge.py:NewAPIClient._get_vehicle_list`; `list_vehicles` | `mate_list_vehicles` | Instance / `read` | Reads the last complete local membership snapshot only, exact verified binding or isolated demo, no confirmation. No VIN, credentials, or row identifiers in output. | 01; `test_pr01_targeting.py`, `test_pr01_transport.py`, `test_pr01_socket.py` |
| `web/main.py:get_climate_schedule_api`, `LeapmotorSession.get_climate_schedule` | `get_schedules.climate_schedule` (not live) | Vehicle / `read` | Unavailable without a complete local list. Browser behavior stays native. | 05 `test_pr05_schedules.py` |
| `web/main.py:setup_check`, `/healthz`, `/login`, static assets and picker UI | Existing Mate web behavior | Browser | Exact `/mcp` leaves browser UI, health probe, setup and native authorization unchanged. The MCP path does not use browser authentication. | 01 regression only; upstream vehicle picker and middleware tests |

## Browser action reconciliation

Identifiers in the second column are the exact `web/main.py` handler names; lookup uses the HTTP method as well as the symbol. Menus are in `web/templates/base.html`. The template's form `action`, `hx-*` attribute or fetch call does not constitute a second operation when it submits to the same handler. `V` is a vehicle, `I` is installation state. Scope and default confirmation are inherited from the exact operation ID in `catalog.OPERATIONS` unless a row specifies a projection scope; `R` is rendering only and `U` is unavailable through MCP. No browser cookie, picker, or generic request is a tool. `test_prNN_*` in the evidence column denotes the owning PR's pending authenticated test, not passing evidence.

| Method / source | Handler | Exact disposition / target | Native effect and gate | Owner / evidence |
| --- | --- | --- | --- | --- |
| GET `/healthz` | `healthz` | R / I | Public liveness; does not expose a generic diagnostic endpoint. | 01 `test_pr01_launcher.py` |
| GET `/login` | `login_page` | R / I | Standalone password form, redirects when already authenticated or disabled. | 01 `test_phase1_security_release.py` |
| POST `/login` | `login_submit` | U / I | Browser-only cookie issuance; login gate and throttling; bearer administration is via token CLI. | 01 image browser journey |
| GET `/logout` | `logout` | U / I | Clears browser cookie, not account logout. | 01 `test_phase1_security_release.py` |
| GET `/setup` | `setup_page` | R / I | Renders wizard, capability pack choices and demo banner. | 12 image browser journey |
| POST `/setup` | `setup_submit` | `admin.account_link` / I | Persists credentials, PIN and initial setup choices; poller may restart. Secret fields write-only. | 12 `test_pr12_*` |
| POST `/api/setup/application-bundle` | `setup_application_bundle` | U / I | Browser install-time application certificate/key upload, not an arbitrary upload tool. | 12 `test_pr12_*` |
| GET `/api/setup/cert-status` | `cert_status_api` | `get_settings.integrations` / I | Setup status only, no certificate bytes. | 05 `test_pr05_*` |
| POST `/api/setup/detect-vehicle` | `detect_vehicle_api` | `admin.account_link` / I | Probes submitted account and renders pack/model options without completing setup; no standalone arbitrary probe. | 12 `test_pr12_*` |
| POST `/api/account/logout` | `account_logout` | `admin.logout` / I | Clears account/session, retains history; cached membership fails closed. | 12 `test_account_logout.py` |
| POST `/api/account/factory-reset` | `account_factory_reset` | `admin.factory_reset` / I | Persists pending reset, triggers code 42; poller owns wipe. | 12 `test_pr12_*` |
| POST `/api/settings/pin` | `set_operation_pin` | `admin.set_pin` / V | Writes selected vehicle PIN, write-only. | 12 `test_pr12_*` |
| POST `/api/settings/password` | `set_ui_password` | `admin.set_web_password` / I | Sets native password; cannot override environment-owned password. | 12 `test_phase1_security_release.py` |
| POST `/api/settings/password/clear` | `clear_ui_password` | `admin.set_web_password` with null / I | Clears stored password, not environment override. | 12 `test_pr12_*` |
| POST `/api/demo/enable` | `demo_enable` | `admin.demo_mode` on / I | Writes demo flag followed by hard 42, then seeds dedicated demo DB. | 12 `test_demo.py`, image browser journey |
| POST `/api/demo/disable` | `demo_disable` | `admin.demo_mode` off / I | Removes demo flag and exits 42, returning to native DB if not forced by env. | 12 `test_demo.py` |
| GET `/api/demo/status` | `demo_status` | `admin.operation_status` / I | Reads native mode for restart status; no restart. | 12 `test_pr01_launcher.py` |
| POST `/api/select-vehicle` | `select_vehicle` | U browser state / I | Changes native picker; MCP uses `list_vehicles` and explicit IDs instead. | 01 `test_vehicle_switcher.py` |
| GET `/`, `/api/overview-hero`, `/api/status-card`, `/api/vehicle-status` | `overview`, `overview_hero`, `status_card`, `vehicle_status_api` | R around `get_overview.status` / V | Shared status is scoped; page builds/presents other fragments, MCP never calls `_ctx`. | 02 `test_the_overview_says_whether_its_data_can_be_trusted.py` |
| GET `/api/charging-live`, `/api/charging-chart` | `charging_live`, `charging_chart` | `get_overview.live_charge` / V | Active charge and its series; render chart as UI only. | 02 `test_pr02_*` |
| GET `/api/trip-live-chart` | `trip_live_chart` | `get_overview.live_trip` / V | Current trip with latest observation; no synthetic zeroes. | 02 `test_pr02_*` |
| GET `/api/polling-card` | `polling_card` | `get_overview.polling` / V | Poll history, freshness and next retry. | 02 `test_pr02_*` |
| GET `/api/link-pill` | `link_pill` | `get_overview.link` / V | Separate account link from latest car fetch. | 02 `test_the_overview_says_whether_its_data_can_be_trusted.py` |
| GET `/api/last-position` | `last_position` | `get_overview.status` / V + `location` | Reads latest position or track, no position fields without location scope. | 02 `test_vehicle_scoping.py` |
| GET `/api/v2l-card` | `v2l_card` | `get_overview.v2l` / V | V2L signals and delivered energy, model/measurement gates. | 02 `test_pr02_*` |
| GET `/vehicle` | `vehicle_page` | R around `get_vehicle.info`, `get_vehicle.pack`, `get_vehicle.capabilities`, `get_vehicle.fresh_signals`, `get_overview.tyres` / V | Stored observations only, including signal age. | 02 `test_vehicle_page_tyre_history.py` |
| GET `/api/tyre-history` | `tyre_history_api` | `get_vehicle.tyre_history` / V | Pressure and observation history; model availability. | 02 `test_vehicle_page_tyre_history.py` |
| GET `/api/car-picture` | `car_picture` | `get_vehicle.picture` / V | Unavailable without a bounded, attributable local image. | 02 `test_car_picture_guard.py` |
| GET `/battery`, `/api/battery-card` | `battery_page`, `battery_card` | R around `get_battery.health`, `get_battery.full_charges` / V | Page and status renderer use the same car and pack semantics. | 02 `test_battery_soh_refinements.py` |
| GET `/api/battery-health` | `battery_health_section` | `get_battery.health` / V | Samples, usable capacity and SoH; REEV and data gates. | 02 `test_battery_soh_refinements.py` |
| GET `/api/measured-capacity` | `measured_capacity` | `get_vehicle.pack` / V | Shows measured capacity distinct from nominal pack. | 02 `test_pr02_*` |
| GET `/api/battery-vampire` | `battery_vampire_section` | `get_battery.parked_drain` / V | Observed parking drain; missing evidence is not zero. | 02 `test_pr02_*` |
| GET `/trips` | `trips_page` | `get_trips.list` / V | Owned groups, driving durations and stored energy. Notes require `record_text`, places require `location`. | 03 `test_pr03_trips.py` |
| GET `/api/trips/calendar`, `/api/trips/calendar/day` | `trips_calendar`, `trips_calendar_day` | `get_trips.calendar` / V | Local month, day or inclusive day range. Each range page includes complete day and range totals, including charging between days. | 03 `test_pr03_parity.py` |
| GET `/api/trips/search` | `trips_search` | `get_trips.search` / V | Search visible fields only. Compute totals before paging. | 03 `test_pr03_transport.py` |
| GET `/trips/{trip_id}` | `trip_detail` | `get_trips.detail` / V | Owned trip, speed, energy and cost. Only `location` permits the destination-charge lookup and markers. | 03 `test_pr03_trips.py`, `test_pr03_bounds.py` |
| GET `/trips/{trip_id}/route.svg` | `trip_route_svg` | R around `get_trips.route` / V + `location` | Stored segments with gaps, endpoints and sample counts. | 03 `test_pr03_parity.py` |
| GET `/trips/{trip_id}/similar` | `trip_similar` | `get_trips.similar` / V | Check ownership first. Without `location`, give a reason and do not compare routes. | 03 `test_pr03_trips.py`, `test_similar_trips.py` |
| GET `/map` | `map_page` | `get_trips.map` / V + `location` | Saved tracks and station summaries use the saved map settings, never the live car. | 03 `test_pr03_bounds.py` |
| GET `/charges` | `charges_page` | `get_charges.list`, `get_charges.detail` / V | Owned sessions include elapsed pauses, per-piece billing bases and group overrides. Undated rows sort last. | 03 `test_pr03_bounds.py` |
| GET `/api/charges/calendar`, `/api/charges/calendar/day` | `charges_calendar`, `charges_calendar_day` | `get_charges.calendar` / V | Local month, day or inclusive day range. Full day and range totals distinguish billed from battery kWh and free from unpriced. | 03 `test_pr03_parity.py` |
| GET `/api/charges/search` | `charges_search` | `get_charges.search` / V | Search visible fields and billed kWh. Station filters require `location`. Totals cover all matches. | 03 `test_pr03_transport.py`, `test_pr03_bounds.py` |
| GET `/charges/{charge_id}/curve.svg`, `/api/charge/{charge_id}/power-chart` | `charge_curve_svg`, `charge_power_chart` | R around `get_charges.curve` / V | Stored series only, aligned channels and break indices. Parent spans the group, child selects its own window. | 03 `test_pr03_parity.py` |
| GET `/api/charges/{charge_id}/place` | `charge_place_picker` | `get_charges.places` / V + `location` | Saved options for the same car only. Keep the charge's stored attribution separate from current names and rates. | 03 `test_pr03_history.py` |
| GET `/api/charges/import-template.csv` | `charges_import_template` | `get_charges.import_template` / I | Static CSV template only. | 03 `test_pr03_parity.py` |
| GET `/costs` | `costs_page` | `get_prices.config`, `get_prices.coverage` / I,V | Instance tariffs exclude places. Vehicle coverage divides spend by priced sessions' billed kWh, including free sessions. | 03 `test_pr03_history.py` |
| POST `/api/trips/{trip_id}/note` | `set_trip_note` | `update_trips.metadata` / V | Note, classification, drive mode and One-Pedal fields; only owned trip. | 07 `test_user_notes.py` |
| POST `/api/trips/{trip_id}/places` | `trip_look_up_places` | `update_trips.lookup_places` / V + `location` | Provider lookup and owned address enrichment. | 07 `test_pr07_writes.py` |
| POST `/api/trips/{trip_id}/convert-ec` | `trip_convert_ec` | `update_trips.use_official_energy` / V | Browser may fetch energy. MCP applies only a stable stored sample for this trip. | 07 `test_pr07_writes.py` |
| POST `/api/trips/{trip_id}/revert-ec` | `trip_revert_ec` | `update_trips.revert_official_energy` / V | Reverts owned trip to Mate estimates. | 07 `test_pr07_writes.py` |
| POST `/api/trips/{trip_id}/calc-elevation` | `trip_calc_elevation` | `update_trips.calc_elevation` / V | Requires location and the native elevation gate. | 07 `test_elevation_enrich.py` |
| GET `/api/trips/merge-preview` | `trips_merge_preview` | `update_trips.merge_preview` / V | Verifies both records; no merge. | 07 `test_trip_merge.py` |
| GET `/api/trips/merge-route.svg` | `trips_merge_route_svg` | R around `update_trips.merge_preview` / V + `location` | Geometry for same pair, no merge. | 07 `test_trip_merge.py` |
| POST `/api/trips/merge` | `trips_merge` | `update_trips.merge` / V | Merges compatible same-car records, default confirmation. | 07 `test_trip_merge.py` |
| POST `/api/trips/unmerge` | `trips_unmerge` | `update_trips.unmerge` / V | Restores children of owned merged trip. | 07 `test_trip_merge.py` |
| DELETE `/trips/{trip_id}` | `delete_trip` | `update_trips.delete` / V | Owned deletion, default confirmation. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/note` | `set_charge_note` | `update_charges.metadata` / V | Stores notes for owned charge. | 07 `test_pr07_writes.py` |
| POST `/api/charges/manual` | `add_manual_charge_api` | `update_charges.add_manual` / V | Creates validated manual record. | 07 `test_charge_manual_edit.py` |
| POST `/api/charges/{charge_id}/edit` | `edit_manual_charge_api` | `update_charges.edit_manual` / V | Validates and edits owned manual charge. | 07 `test_charge_manual_edit.py` |
| POST `/api/charges/{charge_id}/times` | `reconstructed_charge_times_api` | `update_charges.fix_times` / V | Adjusts inferred start/end with native duration bounds. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/place` | `set_charge_place` | `update_charges.set_place` / V | Requires location and preserves native price rules. | 07 `test_charge_location_manual_name_gate.py` |
| POST `/api/charges/{charge_id}/type` | `set_charge_type` | `update_charges.set_type` / V | Applies classification and native pricing cascade. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/cost` | `set_charge_cost` | `update_charges.set_cost` / V | Overrides or restores automatic charge cost. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/gross-kwh` | `set_charge_gross_kwh` | `update_charges.set_gross_kwh` / V | Overrides billed energy, not measured net energy. | 07 `test_billed_energy.py` |
| POST `/api/charges/{charge_id}/solar-kwh` | `set_charge_solar_kwh` | `update_charges.set_solar_kwh` / V | Changes solar split on owned record. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/free` | `set_charge_free` | `update_charges.set_free` / V | Explicit free status remains distinct from unpriced. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/address` | `charge_look_up_address` | `update_charges.lookup_address` / V + `location` | Looks up location and enriches owned charge. | 07 `test_pr07_writes.py` |
| POST `/api/charges/{charge_id}/locate` | `relocate_charge` | `update_charges.relocate` / V + `location` | Looks up candidate locations before application. | 07 `test_charge_relocate.py` |
| POST `/api/charges/{charge_id}/locate/confirm` | `confirm_charge_location` | `update_charges.relocate_confirm` / V + `location` | Applies selected candidate to owned charge. | 07 `test_charge_relocate.py` |
| GET `/api/charges/{charge_id}/locate/cancel` | `cancel_charge_location` | `update_charges.relocate_cancel` / V | Leaves saved location unchanged. | 07 `test_charge_relocate.py` |
| POST `/api/charges/{charge_id}/locate/manual` | `set_manual_charge_location` | `update_charges.set_station_name` / V + `location` | Owned station label, manual precedence. | 07 `test_charge_relocate.py` |
| GET `/api/charges/merge-preview` | `charges_merge_preview` | `update_charges.merge_preview` / V | Calculates the effect for both owned records. | 07 `test_charge_merge_guards.py` |
| POST `/api/charges/merge` | `charges_merge` | `update_charges.merge` / V | Applies same-car merge with confirmation. | 07 `test_charge_merge_guards.py` |
| POST `/api/charges/unmerge` | `charges_unmerge` | `update_charges.unmerge` / V | Restores merged charge parts. | 07 `test_charge_merge_guards.py` |
| DELETE `/api/charges/{charge_id}` | `delete_charge` | `update_charges.delete` / V | Owned deletion with confirmation. | 07 `test_pr07_writes.py` |
| POST `/api/charges/import` | `charges_import_api` | `update_charges.import_csv` / V | Preview, disambiguation, atomic application; confirmation on real import. | 07 `test_charge_import.py` |

| GET `/statistics` | `statistics` | `get_statistics.summary` / V | Native period totals. | 04 `test_pr04_*` |
| GET `/statistics/consumption` | `statistics_consumption` | `get_statistics.consumption` / V | Consumption and coverage, battery/REEV gates. | 04 `test_pr04_*` |
| GET `/statistics/energy`, `/api/energy-breakdown` | `statistics_energy`, `energy_breakdown` | `get_statistics.energy` / V | Stored data only with proven account, VIN and window. Withhold missing equivalents. | 04 `test_pr04_*` |
| GET `/statistics/months` | `statistics_months` | `get_statistics.monthly` / V | Calendar and DST-aware totals. | 04 `test_statistics_months_add_up_to_energy_used.py` |
| GET `/statistics/charts`, `/api/stats-chart` | `statistics_charts`, `stats_chart_api` | `get_statistics.chart` / V | Chart UI and matching series, with the same window and sampling. | 04 `test_pr04_*` |
| GET `/api/consumption-rank` | `consumption_rank` | `get_statistics.rank` / V | Stored data only with proven account, VIN and window. Withhold missing equivalents. | 04 `test_pr04_*` |
| GET `/api/cumulative-summary` | `cumulative_summary` | `get_statistics.cumulative` / V | Stored data only with proven account, VIN and window. Withhold missing equivalents. | 04 `test_pr04_*` |
| GET `/api/plugin-consumption` | `plugin_consumption` | `get_statistics.plugin_consumption` / V | Stored data only with proven account, VIN and window. Withhold missing equivalents. | 04 `test_pr04_*` |
| GET `/api/energy-period` | `energy_period` | `get_statistics.period` / V | Date-bounded energy, preserves native coverage. | 04 `test_pr04_*` |
| GET `/api/energy-since-charge` | `energy_since_charge` | `get_statistics.since_charge` / V | Last qualifying charge anchors the period. | 04 `test_pr04_*` |
| GET `/report` | `report` | `get_report.month` / V | Native month boundaries, incomplete-month behavior. | 04 `test_report_month_bounds.py` |
| GET `/api/report-driving` | `report_driving` | `get_report.driving` / V | Stored data only with proven account, VIN and window. Withhold missing equivalents. | 04 `test_pr04_*` |
| GET `/events`, `/api/events/search` | `events_page`, `events_search` | `get_events.search` / V | Same grouped observation search; read scopes govern location/text. | 04 `test_the_events_search_filters_by_word_group_and_kind.py` |
| GET `/fuel` | `fuel_page` | `get_fuel.summary`, `get_fuel.purchases`, `get_fuel.detected` / V | REEV-only fuel rollup, manual and detected rows separate. | 04 `test_refuels_belong_to_one_car.py` |
| GET `/api/fuel/calendar`, `/api/fuel/calendar/day` | `fuel_calendar`, `fuel_calendar_day` | `get_fuel.calendar` / V | Fuel calendar and its day fragment share period/vehicle. | 04 `test_pr04_*` |
| GET `/api/fuel/{purchase_id}/row`, `/api/fuel/{purchase_id}/edit-form` | `fuel_row`, `fuel_edit_form` | R around `get_fuel.purchases` / V | Rendering uses owned purchase; submission is separate. | 04 `test_refuels_belong_to_one_car.py` |
| POST `/api/fuel/add` | `fuel_add` | `update_fuel.add` / V | Validated fuel purchase on eligible car. | 07 `test_fuel_edit.py` |
| POST `/api/fuel/edit` | `fuel_edit` | `update_fuel.edit` / V | Edits owned purchase. | 07 `test_fuel_edit.py` |
| POST `/api/fuel/delete` | `fuel_delete` | `update_fuel.delete` / V | Deletes owned purchase with confirmation. | 07 `test_refuels_belong_to_one_car.py` |
| POST `/api/fuel/detected/confirm` | `fuel_detected_confirm` | `update_fuel.confirm_detected` / V | Converts owned observation to purchase using native validation. | 07 `test_refuels_belong_to_one_car.py` |
| POST `/api/fuel/detected/dismiss` | `fuel_detected_dismiss` | `update_fuel.dismiss_detected` / V | Marks owned observation dismissed. | 07 `test_refuels_belong_to_one_car.py` |
| POST `/api/fuel/{purchase_id}/auto-note` | `fuel_generate_auto_note` | `update_fuel.auto_note` / V | Requires location to generate a note for the owned purchase. Returns no text. | 07 `test_pr07_writes.py` |
| GET `/maintenance` | `maintenance_page` | `get_maintenance.due`, `get_maintenance.history`, `get_maintenance.tyres` / V | Computes service and tyre records for the selected vehicle. | 04 `test_the_maintenance_baseline_is_the_picked_cars.py` |
| POST `/api/maintenance/log` | `maintenance_log` | `update_maintenance.log` / V | Adds service log to owned vehicle. | 07 `test_pr07_writes.py` |
| POST `/api/maintenance/unlog` | `maintenance_unlog` | `update_maintenance.unlog` / V | Removes matching service log for owned vehicle. | 07 `test_pr07_writes.py` |
| POST `/api/maintenance/event` | `maintenance_event` | `update_maintenance.add_event` / V | Adds maintenance or tyre event. | 07 `test_pr07_writes.py` |
| POST `/api/maintenance/event/delete` | `maintenance_event_delete` | `update_maintenance.delete_event` / V | Deletes owned event with confirmation. | 07 `test_pr07_writes.py` |
| POST `/api/maintenance/visit` | `maintenance_visit` | `update_maintenance.add_visit` / V | Groups service items in one visit. | 07 `test_a_service_visit_logs_many_items_at_once.py` |
| POST `/api/maintenance/tyre-prior` | `maintenance_tyre_prior` | `update_maintenance.set_tyre_prior_km` / V | Stores pre-Mate season wear. | 07 `test_pr07_writes.py` |
| POST `/api/maintenance/baseline` | `maintenance_baseline` | `update_maintenance.set_baseline` / V | Writes vehicle-specific baseline. | 07 `test_the_maintenance_baseline_is_the_picked_cars.py` |
| GET `/scheduling` | `scheduling_page` | R around `get_schedules.charge_plan`, `charge_schedule`, `climate_schedule` / V | Only VIN-specific stored observations. No complete list or fingerprint from partial data. | 05 `test_pr05_*` |
| GET `/api/charge-plan` | `get_charge_plan` | `get_schedules.charge_plan` / V | Only VIN-specific stored observations. No complete list or fingerprint from partial data. | 05 `test_a_t03_reads_its_charge_plan_back.py` |
| GET `/api/charge-schedule` | `get_charge_schedule_api` | `get_schedules.charge_schedule` / V | Only VIN-specific stored observations. No complete list or fingerprint from partial data. | 05 `test_pr05_*` |
| GET `/api/climate-schedule` | `get_climate_schedule_api` | `get_schedules.climate_schedule` / V | Only VIN-specific stored observations. No complete list or fingerprint from partial data. | 05 `test_pr01_targeting.py` |
| GET `/prepare-car` | `prepare_car_page` | `get_schedules.ready_automation` / V | Page renders rules alongside upcoming preparation; no dispatch. | 05 `test_ready_automation_is_per_car.py` |
| GET `/api/prepare-car/schedules` | `prepare_car_schedules_api` | `get_schedules.prepare_car` / V | Only VIN-specific stored observations. No complete list or fingerprint from partial data. | 05 `test_prepare_car_oneshots.py` |
| POST `/api/charge-limit` | `set_charge_limit` | `update_schedules.charge_limit` / V | Read/modify/write charge plan, exact VIN; preserve unrelated plan fields. | 11 `test_mqtt_charge_schedule.py` |
| POST `/api/charge-schedule` | `save_charge_schedule_api` | `update_schedules.charge_schedule` / V | Replace charge window only after fresh fingerprint; serialize with MQTT. | 11 `test_mqtt_charge_schedule.py` |
| POST `/api/climate-schedule` | `save_climate_schedule_api` | `update_schedules.climate_schedule` / V | Preserve unrelated entries, no write on unavailable or conflict. | 11 `test_pr11_*` |
| POST `/api/prepare-car/schedule` | `save_prepare_car_schedule_api` | `update_schedules.prepare_car_schedule_add` / V | Adds schedule while preserving other remote entries. | 11 `test_prepare_car_oneshots.py` |
| POST `/api/prepare-car/schedule/delete` | `delete_prepare_car_schedule_api` | `update_schedules.prepare_car_schedule_delete` / V | Removes selected schedule, keeps other entries. | 11 `test_prepare_car_oneshots.py` |
| POST `/api/prepare-car/ready-automation`, no opening | `save_ready_automation_api` | `update_schedules.ready_automation` / V | Stores rule for future poller edge, no confirmation by default. | 11 `test_ready_automation_is_per_car.py` |
| POST `/api/prepare-car/ready-automation`, positive window opening | `save_ready_automation_api` | `update_schedules.ready_automation_windows` / V | Same form, distinct future opening effect and confirmation. | 11 `test_pr11_*` |
| POST `/api/prepare-car/now` | `prepare_car_now_api` | `prepare_car.now` / V | Validates and sends native preparation bundle. | 11 `test_pr11_*` |
| POST `/api/prepare-car/off` | `prepare_car_off_api` | `prepare_car.off` / V | Independent off steps, no blind retries. | 11 `test_pr11_*` |
| GET `/navigation` | `navigation_page` | R around `get_navigation` / V | Renders inputs and location checks; no command. | 05 `test_charger_locator.py` |
| GET `/api/nav/geocode` | `nav_geocode` | `get_navigation.geocode` / I + `location` | Provider lookup by typed address. | 05 `test_pr05_*` |
| GET `/api/nav/current-address` | `nav_current_address` | `get_navigation.current_address`, `get_navigation.reverse_geocode` / V + `location` | Latest owned position, then native reverse lookup. | 05 `test_pr05_*` |
| GET `/api/nav/chargers` | `nav_chargers` | `get_navigation.nearby_chargers` / V + `location` | Bounded lookup when charger locator is available. | 05 `test_charger_locator.py` |
| POST `/api/nav/send` | `nav_send` | `send_destination` / V + `location` | Sends validated destination, no raw URL/provider call. | 11 `test_pr11_*` |
| GET `/wallbox`, `/api/wallbox/sessions`, `/api/wallbox/calendar`, `/api/wallbox/calendar/day` | `wallbox_page`, `wallbox_sessions`, `wallbox_calendar`, `wallbox_calendar_day` | `get_wallbox.sessions` / I | Page and calendar render same metered wallbox sessions. | 05 `test_pr05_*` |
| GET `/api/wallbox/status`, `/api/wallbox/control` | `wallbox_status`, `wallbox_control` | `get_wallbox.status` / I | Shows status and available controls; no setting or amperage write. | 05 `test_pr05_*` |
| GET `/api/wallbox/live` | `wallbox_live` | `get_wallbox.live` / I | Live readings only with configured provider. | 05 `test_pr05_*` |
| GET `/api/wallbox/compare-chart`, `/api/wallbox/summary` | `wallbox_compare_chart`, `wallbox_summary` | `get_wallbox.compare` / V | Metered comparison/rollups and explicit car attribution. | 05 `test_pr05_*` |
| GET `/api/wallbox/entities` | `wallbox_entities` | `get_wallbox.entities` / I | Typed sensor candidates from configured HA. | 05 `test_pr05_*` |
| GET `/api/settings/wallbox-profiles` | `wallbox_profiles_list` | `get_wallbox.profiles` / I | Returns profile metadata, never unmasked URLs/credentials beyond approved projection. | 05 `test_wallbox_profiles.py` |
| POST `/api/wallbox/max-current` | `wallbox_set_max_current` | `set_wallbox_current` / I | HA service write for configured entity and its limits. | 11 `test_pr11_*` |
| POST `/api/settings/wallbox` | `save_wallbox` | `update_wallbox.set_enabled` / I | Enables/disables native feature, not HA connectivity. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/ha` | `save_ha` | `update_wallbox.set_connection` / I | Destination may reuse stored credential; admin and confirmation. | 08 `test_the_home_assistant_token_goes_only_over_a_verified_connection.py` |
| GET `/api/wallbox/test` | `wallbox_test` | `update_wallbox.test_connection` / I | Actively contacts configured HA endpoint; do not treat as pure rendering. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/wallbox-entities` | `save_wallbox_entities` | `update_wallbox.set_entities` / I | Persists validated entity mapping. | 08 `test_wallbox_profiles.py` |
| POST `/api/settings/wallbox-keywords` | `save_wallbox_keywords` | `update_wallbox.set_keywords` / I | Updates keywords used by discovery. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/wallbox-profiles/save` | `wallbox_profile_save` | `update_wallbox.save_profile` / I | Stores current configuration; never reads back plaintext. | 08 `test_wallbox_profiles.py` |
| POST `/api/settings/wallbox-profiles/{profile_id}/load` | `wallbox_profile_load` | `update_wallbox.load_profile` / I | Replaces HA destination/credential as a tuple; admin and confirmation. | 08 `test_wallbox_profiles.py` |
| POST `/api/settings/wallbox-profiles/{profile_id}/delete` | `wallbox_profile_delete` | `update_wallbox.delete_profile` / I | Deletes named backup profile with confirmation. | 08 `test_wallbox_profiles.py` |
| POST `/api/settings/charging-places` | `save_charging_place` | `update_prices.save_charging_place` / V + `location` | Writes named place and pricing policy. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/home-charges-default` | `save_home_charges_default` | `update_prices.set_home_default` / I | May price pending owned Home charges under native cascade. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/wallbox-auto-home` | `save_wallbox_auto_home` | `update_prices.set_auto_home` / I | May price pending wallbox-measured charges immediately. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/prices` | `save_prices` | `update_prices.set_flat` / I | Writes flat tariffs; does not reprice arbitrarily. | 08 `test_pr08_configuration.py` |
| POST `/api/costs/mode` | `save_cost_mode` | `update_prices.set_mode` / I | Selects effective tariff mode. | 08 `test_dynamic_price_cost.py` |
| POST `/api/costs/tou` | `save_cost_tou` | `update_prices.set_tou_bands` / I | Writes time-of-use bands with native validation. | 08 `test_pr08_configuration.py` |
| GET `/api/costs/dynamic-entities`, `/api/costs/custom-kwh-entities` | `dynamic_price_entities`, `custom_kwh_entities` | `get_prices.config` / I for saved references, `get_wallbox.entities` / I for live choices | 03 reads configured HOME sensor IDs offline. 05 uses `ha_client.list_price_entities` and the energy filter in `ha_client.entities_for_role` for the two live pickers. | 03 `test_pr03_transport.py`, 05 `test_pr05_*` |
| POST `/api/costs/dynamic` | `save_cost_dynamic` | `update_prices.set_dynamic_sensor` / I | Sets HA price sensor. | 08 `test_dynamic_price_cost.py` |
| POST `/api/costs/custom-kwh` | `save_cost_custom_kwh` | `update_prices.set_custom_kwh_sensor` / I | Sets meter for billed energy. | 08 `test_billed_energy.py` |
| GET `/settings` | `settings_page` | `get_settings.all` / I,V | Shows effective policy and capabilities; integration secrets write-only. | 05 `test_pr05_*` |
| GET `/api/settings/abrp/status` | `abrp_status` | `get_settings.integrations` ABRP / V | Reports per-car telemetry status without token. | 05 `test_integrations_are_per_car.py` |
| GET `/api/settings/ntfy/status` | `ntfy_status` | `get_settings.integrations` ntfy / I | Reports notifications status without password. | 05 `test_pr05_*` |
| GET `/api/settings/mqtt/status` | `mqtt_status` | `get_settings.integrations` MQTT / I | Reports broker/bridge status, no secrets. | 05 `test_pr05_*` |
| POST `/api/settings/language` | `set_language` | `update_settings.language` / I | Writes supported locale. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/currency` | `set_currency` | `update_settings.currency` / I | Changes unit label/format, not historical costs. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/units` | `set_units` | `update_settings.units` / I | Writes presentation units, not stored readings. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/timezone` | `set_timezone` | `update_settings.timezone` / I | Changes calendar interpretation using valid zone. | 08 `test_pr08_configuration.py` |
| POST `/api/poll-settings` | `poll_settings` | `update_settings.poll_cadence` / I | Native startup configuration applied live by poller, with cadence bounds. | 08 `test_poll_cadence.py` |
| POST `/api/settings/trip-defaults` | `save_trip_defaults` | `update_settings.trip_defaults` / I | Persists defaults for trip metadata. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/outside-temp` | `save_outside_temp` | `update_settings.outside_temp` / I | Enables/configures native per-car temperature sampling. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/elevation` | `save_elevation` | `update_settings.elevation` / I | Changes enrichment gate. | 08 `test_elevation_enrich.py` |
| POST `/api/settings/cloud-import` | `save_cloud_import` | `update_settings.cloud_import` / I | Writes policy/year-month; history worker owns import. Confirmation required. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/charge-detect` | `charge_detect_settings` | `update_settings.charge_detect` / I | Writes detection/reconstruction thresholds. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/advanced` | `advanced_settings` | `update_settings.advanced` / I | Native guard on advanced features. | 08 `test_advanced_settings_are_guarded.py` |
| POST `/api/settings/capacity` | `capacity_settings` | `update_settings.capacity` / V | Selects known pack or bounded custom capacity for the car. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/retention` | `save_retention` | `update_settings.retention` / I | Stores pruning policy; poller owns deletion. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/charger-locator/map-threshold` | `save_map_station_threshold` | `update_settings.map_display` station threshold / I | Sets map zoom/density policy. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/map-station-count` | `save_map_station_count` | `update_settings.map_display` station count / I | Caps number of plotted charge stations. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/map-trip-count` | `save_map_trip_count` | `update_settings.map_display` trip count / I | Caps number of drawn trips. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/abrp` | `save_abrp` | `update_settings.abrp` / V | Stores per-car token and native gate, no plaintext result. | 08 `test_integrations_are_per_car.py` |
| POST `/api/settings/ntfy`, excluding endpoint | `save_ntfy` | `update_settings.ntfy` / I | Sets topic, event preferences and write-only credentials. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/ntfy`, server | `save_ntfy` | `update_settings.integration_destination` ntfy / I | Destination write with admin and confirmation. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/ntfy/test` | `test_ntfy` | `update_settings.ntfy_test` / I | Sends native test notification; requires configured provider. | 08 `test_ntfy_notifies_the_events_mate_already_detects.py` |
| POST `/api/settings/mqtt`, excluding destination | `save_mqtt` | `update_settings.mqtt` / I | Stores credentials, prefix, discovery/TLS and enable flags. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/mqtt`, broker/port | `save_mqtt` | `update_settings.integration_destination` MQTT / I | Changes live telemetry destination; admin and confirmation. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/mqtt/test` | `test_mqtt` | `update_settings.mqtt_test` / I | Tests configured broker, no arbitrary MQTT publisher. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/geocoder` | `save_geocoder` | `update_settings.geocoder` / I | Selects supported provider; API keys write-only. | 08 `test_pr08_configuration.py` |
| POST `/api/settings/charger-locator` | `save_charger_locator` | `update_settings.charger_locator` / I | Selects native locator and stores keys/flags. | 08 `test_charger_locator.py` |
| POST `/api/settings/charger-locator/test` | `test_charger_locator_keys` | `update_settings.charger_locator_test` / I | Tests configured provider, no arbitrary URL. | 08 `test_charger_locator.py` |
| POST `/api/settings/charger-locator/backfill` | `backfill_charger_links` | `admin.charger_locator_backfill` / V | Starts native persisted record enrichment with location permission and confirmation. | 12 `test_pr12_*` |
| POST `/api/settings/ui-state` | `save_ui_state` | U browser state / I | Stores expansion/display state only; no generic setting write. | 01 `test_pr01_transport.py` |
| POST `/api/settings/dismiss-auth-warning` | `dismiss_auth_warning` | U browser state / I | Persists warning dismissal, no auth policy change. | 01 `test_phase1_security_release.py` |
| POST `/api/settings/dismiss-desktop-notice` | `dismiss_desktop_notice` | U browser state / I | Dismisses desktop reminder, no host action. | 01 `test_desktop_payload_contract.py` |
| POST `/api/settings/dismiss-beta-notice` | `dismiss_beta_notice` | U browser state / I | Dismisses informational beta reminder, no consent or research change. | 01 `test_pr01_transport.py` |
| POST `/api/settings/desktop-autostart` | `save_desktop_autostart` | U / I | Host desktop shell action, unavailable in Docker. | 12 `test_desktop_payload_contract.py` |
| POST `/api/settings/desktop-remove` | `desktop_remove_everything` | U / I | Desktop-only host removal; not Docker factory reset. | 12 `test_desktop_payload_contract.py` |
| POST `/api/refresh` | `refresh_now` | `refresh_vehicle.refresh` / V | Reserved and unavailable through MCP. Native handler unchanged. | 09 `test_pr09_commands.py` |
| GET or POST `/api/boost` | `boost` | `refresh_vehicle.boost` / V | Reserved and unavailable through MCP. Native handler unchanged. | 09 `test_a_boost_from_the_web_reaches_the_poller.py` |
| GET `/commands`, `/api/cmd-grid` | `commands`, `cmd_grid` | R around `get_vehicle.capabilities` / V | Same capabilities/refusals gate visible commands; no dispatch. | 10 `test_ability_gated_commands.py` |
| POST `/api/command/{name}` | `run_command` | Command registry below / V | Shared motion/cooldown and target guards; demo does not contact cloud. | 10 `test_command_json_api.py` |
| POST `/api/seat/{func}/{position}` | `set_seat` | `set_comfort.seat` / V | Typed seat and function/level, capability and PIN gates. | 10 `test_pr10_*` |
| POST `/api/windows`, positive opening | `set_windows_api` | `set_comfort.windows_open` / V | Convert slider to model scale; requires confirmation. | 10 `test_pr10_*` |
| POST `/api/windows`, zero | `set_windows_api` | `set_comfort.windows_close` / V | Close using model-specific scale; no default confirmation. | 10 `test_pr10_*` |
| POST `/api/climate-temp` | `set_climate_temp_api` | `set_climate.temperature` / V | Native temperature bounds, preserves other climate values. | 10 `test_pr10_*` |
| POST `/api/climate-fan` | `set_fan_level_api` | `set_climate.fan` / V | Model-specific speed range. | 10 `test_pr10_*` |
| POST `/api/climate-recirc` | `set_recirc_api` | `set_climate.recirculation` / V | State-based intention rather than exposing blind toggle via MCP. | 10 `test_pr10_*` |
| GET `/api/export/trips.csv` | `export_trips_csv` | `export.trips_csv` / V | Embedded scoped CSV; location/text projected separately. | 12 `test_export_csv.py` |
| GET `/api/export/charges.csv` | `export_charges_csv` | `export.charges_csv` / V | Embedded scoped CSV with cost basis and units. | 12 `test_export_csv.py` |
| GET `/trips/{trip_id}/route.gpx` | `export_trip_gpx` | `export.trip_gpx` / V + `location` | Embedded owned track; no download URL. | 12 `test_pr12_*` |
| GET `/api/export/database` | `export_database` | `admin.backup`, `admin.list_backups` / I | Browser download becomes server-side backup and safe metadata, never DB bytes. | 12 `test_pr12_*` |
| POST `/api/import/database` | `import_database` | `admin.restore` / I | Restores an existing named backup and restarts; MCP has no upload. | 12 `test_restore_database.py` |
| GET `/api/debug/signals` | `debug_signals` | `admin.diagnostics` / V | Debug readings projected and private fields filtered. | 12 `test_diagnostics.py` |
| GET `/api/diagnostics/logs` | `diagnostics_logs` | `admin.diagnostics` logs / I | Redacted installed log summary. | 12 `test_diagnostics.py` |
| GET `/api/diagnostics/signals` | `diagnostics_signals_fragment` | R around `admin.diagnostics` / V | Renderer for scoped signal data. | 12 `test_diagnostics.py` |
| GET `/api/diagnostics/bundle` | `diagnostics_bundle` | `admin.diagnostics` bundle / I | Builds sanitized support artifact; does not send it. | 12 `test_diagnostics.py` |
| GET `/api/diagnostics/missed-charges` | `missed_charges_preview` | `admin.missed_charges` preview / V | Reconstructs candidates without persisting. | 12 `test_pr12_*` |
| POST `/api/diagnostics/missed-charges` | `missed_charges_apply` | `admin.missed_charges` apply / V | Writes approved owned reconstruction. | 12 `test_pr12_*` |
| GET `/reev` | `reev_page` | R around `get_fuel.summary`, `admin.research_logbook` / V | REEV or research presentation; consent/build gates remain. | 04/12 by operation, `test_pr04_*`, `test_pr12_*` |
| POST `/api/research/logbook` | `research_logbook_add` | `admin.research_logbook` / V | Native protected entry writing; text needs scope. | 12 `test_pr12_*` |
| GET `/api/research/export` | `research_export` | `admin.research_bundle` / V | Build/consent-gated encrypted bundle; no dispatch outside server. | 12 `test_pr12_*` |
| GET `/research/consent` | `research_consent_page` | R / I | Renders consent page, no write. | 12 `test_pr12_*` |
| POST `/research/consent` | `research_consent_accept` | `admin.research_consent` / I | Writes explicit consent only on eligible build. | 12 `test_pr12_*` |

## Native command registry

Each row is a `web/main.py:_COMMANDS` key and calls the same-named `web/command_client.py` function. All rows target V and scope `control`, owner 10. Native gates include model, reported abilities and remembered provider refusals (`ui_command_access.command_shown`), PIN, native motion checks, web cooldown for `run_command`, and demo isolation. Dedicated slider handlers above do not inherit `run_command`'s cooldown or motion rule. Table evidence: `test_pr01_contracts.py` (registry classification), `test_ability_gated_commands.py`, `test_command_json_api.py` and the later `test_pr10_*` authenticated matrix. A confirmation in the table applies to MCP, not baseline browser or MQTT.

| Registry key | Disposition | Effect / additional gate | Default confirm |
| --- | --- | --- | --- |
| `lock` | `send_command.lock` | Lock doors. | No |
| `unlock` | `send_command.unlock` | Unlock doors. | Yes |
| `open_trunk` | `send_command.open_trunk` | Open hatch; motion gate and native readback. | Yes |
| `close_trunk` | `send_command.close_trunk` | Close hatch; same movement/readback behavior. | No |
| `find_car` | `send_command.find_car` | Native locator; no invented readback. | No |
| `ac_on` | `send_command.ac_on` | Starts air conditioning with native model mapping, not a toggle. | No |
| `ac_off` | `send_command.ac_off` | Turns climate off; keep T03-specific behavior. | No |
| `quick_cool` | `send_command.quick_cool` | Requests quick cooling, not tile toggle. | No |
| `quick_heat` | `send_command.quick_heat` | Requests quick heating, not tile toggle. | No |
| `quick_vent` | `send_command.quick_vent` | Requests quick ventilation, not tile toggle. | No |
| `windshield_defrost` | `send_command.windshield_defrost` | Requests front defrost, not tile toggle. | No |
| `recirc_toggle` | `set_climate.recirculation` | Convert explicit intent to a toggle only if needed. | No |
| `open_windows` | `set_comfort.windows_open` | Positive opening, per-model scaling. | Yes |
| `close_windows` | `set_comfort.windows_close` | Close to zero, per-model scaling. | No |
| `battery_preheat` | `send_command.battery_preheat` | Starts battery heating where native ability permits. | No |
| `open_sunshade` | `send_command.open_sunshade` | Opens roof shade, motion and model gates. | No |
| `close_sunshade` | `send_command.close_sunshade` | Closes roof shade, motion and model gates. | No |
| `unlock_charger` | `send_command.unlock_charger` | Releases charge cable on supported cars. | Yes |
| `steering_heat_on` | `send_command.steering_heat_on` | Turns supported steering heat on. | No |
| `steering_heat_off` | `send_command.steering_heat_off` | Turns supported steering heat off. | No |
| `mirror_heat_on` | `send_command.mirror_heat_on` | Turns supported mirror heat on. | No |
| `mirror_heat_off` | `send_command.mirror_heat_off` | Turns supported mirror heat off. | No |
| `seat_heat_driver_on` | `set_comfort.seat` | Driver heat on; validate side/level. | No |
| `seat_heat_driver_off` | `set_comfort.seat` | Driver heat off. | No |
| `seat_vent_driver_on` | `set_comfort.seat` | Driver ventilation on; native ability. | No |
| `seat_vent_driver_off` | `set_comfort.seat` | Driver ventilation off. | No |
| `battery_preheat_off` | U | Staged but not surfaced; provider accepted without actuation. | Not applicable |
| `sentry_on` | U | Staged but not surfaced; no supported action. | Not applicable |
| `sentry_off` | U | Staged but not surfaced; no supported action. | Not applicable |
| `leapmotor_cloud.mate_compat._ACTIONS` `charge_start`, alias `start_charging` | U | No native Mate UI command. | Not applicable |
| `leapmotor_cloud.mate_compat._ACTIONS` `charge_stop`, alias `stop_charging` | U | No native Mate UI command. | Not applicable |

## Existing MQTT, EVCC and poller operations

`MqttService._on_connect` in `poller/mqtt.py` subscribes to three families. `+/command` uses the payload as the command selector; `+/+/set` uses the entity and its value; `+/mate_instance` routes only to collision detection. `_on_message` rejects retained commands and foreign VINs. All command effects below run in `poller/main.py:_handle_mqtt_command` under `_API_LOCK` with that VIN's PIN. They stay existing integration operations, not callable as raw MQTT through MCP. The operation IDs in this table describe the matching typed MCP effect, not MCP authorization of the MQTT caller. Existing command authorization is the enabled/configured broker, account VIN, native device capability/provider and recognized value. The retained replay and attribution regressions are `test_a_retained_mqtt_command_is_never_executed.py` and `test_mqtt_commands_reach_the_right_car.py`.

| Selector or source | Existing effect | Matching typed operation or structured read | Owner / additional evidence |
| --- | --- | --- | --- |
| `lock` | Locks doors. | `send_command.lock` | 10 |
| `unlock` | Unlocks doors. | `send_command.unlock` | 10 |
| `door_lock` | `LOCK` or `UNLOCK`, aliases of the exact above effects. | `send_command.lock` / `send_command.unlock` | 10 |
| `lock_toggle` | `ON` locks, `OFF` unlocks, aliases of the two effects. | `send_command.lock` / `send_command.unlock` | 10 |
| `open_trunk` | Opens hatch. | `send_command.open_trunk` | 10 |
| `close_trunk` | Closes hatch. | `send_command.close_trunk` | 10 |
| `trunk` | Native switch `ON` opens and `OFF` closes. | `send_command.open_trunk` / `send_command.close_trunk` | 10 |
| `open_windows` | Requests a percentage with native target scale. | `set_comfort.windows_open` | 10 |
| `close_windows` | Closes windows. | `set_comfort.windows_close` | 10 |
| `open_sunshade` | Opens roof shade. | `send_command.open_sunshade` | 10 |
| `close_sunshade` | Closes roof shade. | `send_command.close_sunshade` | 10 |
| `find_car` | Calls provider locator for the topic VIN. | `send_command.find_car` | 10; image companion fake call count |
| `battery_preheat` | Starts battery preheat where supported. | `send_command.battery_preheat` | 10 |
| `unlock_charger` | Requests cable release. | `send_command.unlock_charger` | 10 |
| `charge_limit` | Validates numeric SoC 50–100; `_set_charge_limit_preserving` preserves window. | `update_schedules.charge_limit`; `get_schedules.charge_plan` | 11 `test_mqtt_charge_schedule.py` |
| `charge_schedule` | Validates schedule object; `_apply_charge_schedule` writes and repoints echoed state. | `update_schedules.charge_schedule`; `get_schedules.charge_schedule` | 11 `test_mqtt_charge_schedule.py` |
| `climate_auto` | Starts native auto setting, T03 uses supported fallback. | `send_command.ac_on` | 10 |
| `climate_cool` | Starts quick cooling. | `send_command.quick_cool` | 10 |
| `climate_heat` | Starts quick heating. | `send_command.quick_heat` | 10 |
| `climate_defrost` | Starts windscreen defrost. | `send_command.windshield_defrost` | 10 |
| `climate_off` | Turns AC off, distinct native T03 body and already-off gate otherwise. | `send_command.ac_off` | 10 `test_t03_climate_off_full_payload.py` |
| `climate_vent` | Starts quick ventilation. | `send_command.quick_vent` | 10 |
| `fan_level` | Bounded speed with car's current climate context. | `set_climate.fan` | 10 |
| `climate_temp` | Bounded temperature with car model context. | `set_climate.temperature` | 10 |
| `recirculation` | Sets air intake to inside or outside. | `set_climate.recirculation` | 10 |
| `steering_heat_on` | Enables steering heat. | `send_command.steering_heat_on` | 10 |
| `steering_heat_off` | Disables steering heat. | `send_command.steering_heat_off` | 10 |
| `mirror_heat_on` | Enables mirror heat. | `send_command.mirror_heat_on` | 10 |
| `mirror_heat_off` | Disables mirror heat. | `send_command.mirror_heat_off` | 10 |
| `_SEAT_MQTT` `seat_heat_driver_on` | Driver heat at native on level. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_heat_driver_off` | Driver heat at zero. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_heat_passenger_on` | Passenger heat at native on level. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_heat_passenger_off` | Passenger heat at zero. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_vent_driver_on` | Driver ventilation at native on level. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_vent_driver_off` | Driver ventilation at zero. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_vent_passenger_on` | Passenger ventilation at native on level. | `set_comfort.seat` | 10 |
| `_SEAT_MQTT` `seat_vent_passenger_off` | Passenger ventilation at zero. | `set_comfort.seat` | 10 |
| `MqttService._handle_beacon`; `_handle_mqtt_collision` | Detects another instance and records collision; research variant may move to a separate prefix. | `get_settings.integrations` MQTT; not a new command. | 05 `test_pr05_*` |
| `_mqtt_connect`, `_mqtt_config_sig` | Connects/reconnects on enable, destination or credentials; disabled disconnects. | `get_settings.integrations`, `update_settings.mqtt`, `update_settings.integration_destination` | 05/08 `test_pr05_*`, `test_pr08_*` |
| `MqttService.publish_status`, `_publish_sensors`, `publish_discovery` | Per-VIN retained HA state/discovery gated by abilities, REEV and available measurements. | `get_overview.status`, `get_vehicle.capabilities`, `get_fuel.summary` | 02/04 by read; image companion |
| `MqttService._publish_evcc` plug state | Retained socket-present boolean, independent of charging. | `get_overview.status` | 02 image companion / `docs/EVCC.md` |
| `MqttService._publish_evcc` charging state | Retained charging boolean. | `get_overview.live_charge` | 02 image companion / `docs/EVCC.md` |
| `MqttService._publish_evcc` climate state | Retained HVAC-running boolean. | `get_overview.status` | 02 image companion / `docs/EVCC.md` |
| `MqttService.publish_link`, `publish_trend` | Per-car link freshness/status and computed temperature trend. | `get_overview.link`, `get_statistics.consumption` | 02/04 `test_pr02_*`, `test_pr04_*` |
| `poller/main.py:_poll_vehicle`, `Recorder.process` | Records native per-VIN frames, state, trip/charge/energy and heartbeats; cadence and stale states remain native. | `get_overview.polling`, `get_trips.list`, `get_charges.list` | 02/03 `test_poller_loop_drives_each_vehicle.py` |
| `poller/main.py:_write_comfort_state`, `_persist_charge_limit` | Records comfort values and reported charge limit from observed frames. | `get_overview.status`, `get_schedules.charge_plan` | 02/05 `test_pr02_*`, `test_pr05_*` |
| `poller/main.py:_prune_daily` | Prunes stored observations under configured retention, not on request. | `get_settings.all`, `update_settings.retention` | 05/08 `test_a_locked_database_does_not_turn_the_daily_prune_into_a_loop.py` |
| `poller/ready_automation.py:maybe_trigger` | Fires once per eligible per-VIN Ready edge; optional temperature, debounce, separate window effect. | `get_schedules.ready_automation`; two typed rule-save effects above | 05/11 `test_ready_automation_is_per_car.py`, image companion |
| `poller/mate_api_runtime/history_worker.py:sync_once` | Background history import using native scope/policy; no MCP action to run arbitrary import. | `get_settings.integrations`, `update_settings.cloud_import` | 05/08 `test_history_account_scope.py` |
| `poller/abrp.py:send` | Opt-in per-VIN outbound telemetry with a per-car token. | `get_overview.status`, `get_settings.integrations`, `update_settings.abrp` | 02/05/08 `test_integrations_are_per_car.py` |
| `poller/ntfy_push.py:notify` | Opt-in outbound notifications from derived event groups. | `get_events.search`, `get_settings.integrations`, `update_settings.ntfy` | 04/05/08 `test_ntfy_notifies_the_events_mate_already_detects.py` |

## Non-route features and documented gates

The overview, history, stats, vehicle, schedule, settings, and integration journeys in `README.md` and `docs/USER-MANUAL-EN.md` map to their menu targets and action dispositions above. Browser fragment variants, htmx popovers and navigation menus remain rendering. These additional sources are not independent routes or forms:

| Symbol / documentation | Disposition | Scope, effect and availability | Owner / test |
| --- | --- | --- | --- |
| `mate_mcp.audit`, `mate_mcp.tools.mate_get_audit_log` | `get_audit_log` | I admin + control enabled on every page. Filtered MCP events only, not auth failures or native logs. Refuse a required confirmation rule. | 06 `test_pr06_audit.py`, `test_pr06_migration.py` |
| `web/db_reader.py:log_command`, `settle_command`; spec Command status | `get_command_status` | V read. List 20 recent commands or one opaque ID. Require the account, vehicle, native VIN, row ID, timestamp and action to match before using a native update. | 09 `test_pr09_commands.py`, `test_a_command_is_settled_by_the_cars_state.py` |
| `web/capability_profile.py:command_shown`, `charge_schedule_advanced`; `ui_command_access.command_allowed`; `docs/CAPABILITY-PROFILE.md` | `get_vehicle.capabilities` plus command/schedule gates | V read/specific control per operation. Authority is build/model, provider ability, remembered refusal and evidence; unsupported entries unavailable. | 02/05/10 `test_ability_gated_commands.py`, `test_pr02_*` |
| `web/demo.py:is_demo`, `poller/seed_demo.py` | `list_vehicles`, `admin.demo_mode` | I read/admin, independent demo DB, no cloud or poller; simulated controls require the same applicable gates. | 01/12 `test_demo.py`, `test_pr01_launcher.py` |
| `web/research.py:research_enabled`, `web/main.py:setup_check`, `poller/main.py:_research_enabled` | `admin.research_consent`, `admin.research_logbook`, `admin.research_bundle` | I/V admin. Research build and consent gate pages and logs; no capture for ordinary installations. | 12 `test_research_mode.py` |
| `web/update_check.py`; version badge in `web/templates/base.html` | `admin.diagnostics` status | I admin, cached build/update status; no update/install or outbound lookup from this tool. | 12 `test_pr12_*` |
| `web/main.py:_ctx` and menu rendering | R | Rendering may trigger enrichment/price sweepers; do not call it from MCP. | 02/03/04/05 page-parity tests owned by each read PR |
| `web/geocode.py:reverse_place`, `web/charger_locator.py:find_nearby` | `get_navigation.reverse_geocode`, `get_navigation.nearby_chargers` | V `read` plus `location`. Provider choice and key availability native; no arbitrary URL. | 05 `test_charger_locator.py` |
| `data_link`/`polling_summary` in `web/db_reader.py`; `poller/energy_snapshots.py:maybe_sample` | `get_overview.link`, `get_overview.polling`, `get_statistics.energy` | V read. Local link cache and per-car counters; collector stays native. | 02/04 `test_the_overview_says_whether_its_data_can_be_trusted.py`, `test_pr04_*` |
| `poller/outside_temp.py:OutsideTempSampler.sample`; `web/elevation_enrich.py`; `web/place_lookup.py` | Existing enrichment with `get_overview.status`, `get_trips.detail`, `update_trips.calc_elevation`, `update_trips.lookup_places` and the distinct settings above | Per-VIN scoped records; opt-in/provider preference, explicit lookups get location scope, no new collection. | 02/03/07/08 `test_elevation_enrich.py`, `test_pr08_*` |
| `web/research.py`, `poller/main.py:_poll_vehicle` REEV branch; official and research manuals | `get_fuel.summary`, `get_fuel.detected`; research admin effects above | V read/admin; observed fuel is distinct from absent. Raw capture and encrypted delivery follow research build gates. | 04/12 `test_refuels_belong_to_one_car.py`, `test_research_mode.py` |
| `run.sh`, `/healthz`, HA wrapper and desktop packaging | Existing integrations only | I; launch, ingress and bootstrap remain native, no settings/deploy/host execution via tools. | 01 `test_desktop_payload_contract.py`, `test_pr01_launcher.py` |

## Native symbol ownership opened by PR 01

| Symbol | Exclusive change owner | Contract |
| --- | --- | --- |
| `poller/mate_api_runtime/api_v2_bridge.py:NewAPIClient._wire` | Shared | Fork web and poller entry points register the optional observer. Desktop has no MCP dependency. Observe only after native acceptance of a complete vehicle list. No change to scheduling or requests. |
| `web/command_client.py:LeapmotorSession.refresh_membership`, `read_verified_vin` | 01 | Historical helpers excluded from MCP reads. |
| `web/db_reader.py:polling_summary` | 02 | Optional vehicle filter for MCP. Preserve all-vehicle default for browser diagnostics and shared login counts. |
| `run.sh`: fork dispatch immediately after `DEMO_ACTIVE` derivation | 01 | Select the fork supervisor only for the fork image; preserve upstream setup, flags, and unchanged standard launch/supervision. |
| `web/command_client.py:LeapmotorSession.get_car_picture`, `get_car_picture_package` | 02 | Browser only. MCP reads never invoke these helpers. |
| `web/db_reader.py:history_snapshot`, `get_trips`, `get_trip_detail`, `get_similar_trips`, `get_trip_track`, `get_trip_route`, `get_charge`, `get_charge_power_curve`, `search_trips`, `search_charges`, place, billing and calendar reducers; `web/trip_energy.py` cached measurements; `web/main.py:_trips_search_ctx` | 03 | One read-only snapshot per request. Pass verified inputs to native reducers without changing browser defaults. Later write/export PRs reuse the read contract. `test_pr03_transport.py` checks every view through production SDK dispatch. |
| `web/command_client.py:LeapmotorSession.get_energy_breakdown`, `get_energy_breakdown_range`, `get_consumption_rank`, `get_cumulative_summary`, `get_plugin_consumption` | 04 | Browser only. MCP reads never invoke these helpers. |
| `web/main.py:_report_month_bounds`; `web/db_reader.py:list_fuel_purchases`, `list_fuel_detected`, `get_fuel_calendar_month`, `get_fuel_calendar_day`; `web/maintenance.py:compute`, `events_view`, `tyre_seasons` | 04 | Calendar/cost/report readers and non-mutating fuel/tyre observations. PR 07 exclusively owns write functions. |
| `web/command_client.py:LeapmotorSession.get_charge_plan`, `get_charge_schedule`, `get_climate_schedule`, `get_prepare_car_schedule` | 05 | Browser only. MCP reads never invoke these helpers. |
| `web/ha_client.py:_fetch_states`, `list_entities` and `web/charger_locator.py:find_nearby` | 05 | PR 05 owns optional failure reporting. No new dependency. Keep the existing defaults for native callers. |
| `web/main.py:_wallbox_sessions_grouped`, `_wallbox_totals`; `web/db_reader.py:get_ready_automation_config`; `web/ha_client.py:get_history`, `get_live` | 05 | Scoped snapshot/integration read boundaries. Do not edit provider-setting or schedule-write primitives here. |
| `web/db_reader.py:_conn_rw`, `_RecordWriter`, `record_transaction`, `record_group`, `patch_trip_metadata`, `confirm_fuel_detected`, `apply_ec_trip_energy` | 07 | Check vehicle ownership and group membership inside the same writer as the mutation. Release the writer before explicit place lookups update the shared cache. Browser and MCP patches preserve omitted fields. See `test_pr07_writes.py`. |
| `web/charge_import.py:parse_charge_csv`, `web/db_reader.py:charge_import_plan`, `apply_charge_import`, `import_charge_row` | 07 | Browser and MCP share parsing and matching. MCP binds confirmation to the planned changes, skips ambiguous matches and returns counts without CSV content. See `test_pr07_writes.py`. |
| `web/db_reader.py:save_trip_note`, `save_charge_note`, `add_manual_charge`, `update_manual_charge`, `delete_trip`, `delete_charge`, `merge_trips`, `unmerge_trip`, `merge_charges`, `unmerge_charges`, `set_charge_cost`, `set_charge_free`, `set_charge_gross_kwh`, `set_charge_solar_kwh`, `set_charge_location_name`, `set_charge_location_url`, `update_fuel_purchase`, `delete_fuel_purchase` | 07 | Record writes including ownership, full merge effects, and typed clear-vs-omit. Pricing computation is read/reused, not changed. |
| `web/maintenance.py:add_log`, `delete_log`, `add_event`, `delete_event`, `add_visit`, `set_tyre_prior_km`, `set_baseline` | 07 | Per-vehicle maintenance mutation with explicit target and existing validation. |
| `web/db_reader.py:save_cost_modes`, `save_cost_config`, `update_charge_price`, `save_dynamic_price_entity_for`, `save_custom_kwh_entity_for`, `save_charging_place`, `save_ha_connection`, `save_integration_settings`, `pending_home_charges`, `auto_confirm_home_charges`, `price_default_home_charges`; `web/main.py:_get_wallbox_profiles`, `_set_wallbox_profiles`, `_save_wallbox_profile`, `_load_wallbox_profile`, `_delete_wallbox_profile`, `_save_prices`, `_save_capacity` | 08 | Typed price and integration configuration boundaries, preserving Mate's computation and validated destinations. |
| `web/main.py:run_command`, `_blocked_while_driving`, `_DRIVE_LOCKED`, `_last_command_at`, `_post_command_refresh`; `web/command_client.py:LeapmotorSession.execute`, `_execute_inner` | 09 | Owns dispatch, cooldown, call-local outcome/readback and exact target. Browser route formatting stays unchanged. |
| `web/command_client.py:LeapmotorSession.get_fresh_signals`, `get_fresh_signals`, `LeapmotorSession._target`, `_session_car_type`, `dispatch` | 09 | Browser verification carries the dispatch account and VIN. Existing callers may omit the account. MCP status never calls the provider. |
| `poller/mate_api_runtime/api_v2_bridge.py:NewAPIClient._remote_control_raw`, `_the_cars_word`; `web/db_reader.py:log_command`, `settle_command` | 09 | Receipt/readback ownership follows exact VIN and log ID; poller MQTT and Ready callers retain the same locking and outcome contract. |
| `web/main.py:_COMMANDS`, `set_seat`, `set_windows_api`, `set_climate_temp_api`, `set_fan_level_api`, `set_recirc_api`; `web/command_client.py:set_windows`, `set_climate_temp`, `set_fan_level`, `set_recirc` | 10 | Owns typed entries and slider adapters over PR 09. Preserve native validations and no added slider cooldown/motion gates. |
| `web/main.py:set_charge_limit`, `save_charge_schedule_api`, `save_climate_schedule_api`, `save_prepare_car_schedule_api`, `delete_prepare_car_schedule_api`, `prepare_car_now_api`, `prepare_car_off_api`, `save_ready_automation_api`, `nav_send`, `wallbox_set_max_current` | 11 | Schedule and integration writes use typed operations while retaining native rendering and gate behavior. |
| `web/command_client.py:set_charge_limit`, `save_charge_schedule`, `save_climate_schedule`, `set_prepare_car_schedule`, `prepare_car_now`, `prepare_car_off`, `send_destination`; `web/db_reader.py:save_ready_automation_config`, `set_charge_schedule_window`; `web/ha_client.py:set_max_current` | 11 | Writes preserve unrelated schedules, per-step outcomes, and existing bounds; requires separate write checks and command receipts. |
| `poller/main.py:_handle_mqtt_command`, `_apply_charge_schedule`, `_set_charge_limit_preserving`, `poller/mate_api_runtime/process_lock.py:schedule` | 11 | Both MQTT writers acquire the VIN lock at their shared entry before the API lock. |
| `web/main.py:_schedule_write`, `web/command_client.py:build_climate_entry`, `prepare_off_steps`, `web/ha_client.py:_request`, `call_service` | 11 | Browser schedule targeting, shared appointment and preparation adapters, and an optional Home Assistant base URL check. |
| `web/main.py:setup_submit`, `account_logout`, `account_factory_reset`, `_restart_container`, `demo_enable`, `demo_disable`, `import_database`, `export_database`, `diagnostics_bundle`, `missed_charges_apply`, `backfill_charger_links`, `_csv_response`, `research_logbook_add`, `_build_research_export`, `research_consent_accept` | 12 | Owns needed native administration and export boundaries while preserving secret handling and hard restart semantics. |
| `web/main.py` remaining state-changing handlers listed above | Owner in its action row | Assignment is by exact handler. Where one form splits multiple effects, all effects' owner is the same. Rendering and unchanged compatibility branches do not confer permission to edit shared symbols. |

If later inspection finds a needed extraction not assigned here, the implementer assigns one owner and records any dependency before that PR edits it. Calls alone do not confer ownership.

## Adapter dependencies verified by PR 01

| Source | Input / result | Scope, threading, effects | Contract proof |
| --- | --- | --- | --- |
| `db_reader.get_vehicles`, `vehicle_scope`, `get_setting` | Native row, VIN, and synchronous target scope | `vehicle_scope` is thread-local and must not span `await`; only existing row reads; no picker writes. | `test_pr01_targeting.py` |
| `crypto.is_encrypted`, `crypto._derive_key` | Native encrypted proof format and existing key derivation | Read-only; MCP imports the derivation, never calls key-creating `decrypt` or `load_or_create_key`. | `test_pr01_targeting.py` |
| `NewAPIClient._wire`, `membership.observe_list` | Successful native list, account and receipt time | Under native session lock, atomically replace MCP membership only for two valid buckets. Older observations cannot overwrite newer ones. No provider calls. | `test_pr01_targeting.py` |
| `demo.is_demo` | Fork inherits native demo flag | Only selected demo database rows; isolated membership namespace and no cloud calls. | `test_pr01_socket.py`, upstream `test_demo.py` |
| `web/main.py:app`, `_web_listen_host`, `_KEEP_ALIVE_S`; `run.sh` | Native serving app, host, port and keep-alive settings | One native lifespan; browser middleware receives original browser routes; fork transport has independently authenticated raw ASGI ingress. | `test_pr01_transport.py` |

## Adapter dependencies for PR 02

| Symbols | Contract and side effects | Evidence |
| --- | --- | --- |
| `db_reader.get_latest_status`, `data_link`, `polling_summary`, `open_trip`, `open_charge`, `open_charge_session_energy`, `get_tyre_pressure_days`, `get_v2l_status` | Read on one vehicle-scoped worker. Pass the local ID to polling explicitly. Project sensor values and omit location without its scope. | `test_pr02_reads.py` |
| `db_reader.get_vehicle`, `is_reev_car`, `get_battery_capacity_kwh`, `get_soh_reference_kwh`, `get_battery_health`, `get_vampire_drain`, `get_last_full_charge`, `capability_profile.is_shown` | Local measurements and configured settings in the same scope. Never return the settings dictionary or VIN. | `test_pr02_reads.py` |

## PR 03 history adapter dependencies

All calls below run in the same synchronous worker inside a read-only SQLite snapshot. They never invoke a provider. Vehicle views use the verified local ID and VIN, including a membership recheck after the read. Price configuration is instance-wide. The CSV import template is static.

| Source | Input and result | Contract proof |
| --- | --- | --- |
| `db_reader.history_snapshot`, `display_tz_name`, `get_currency_code`, `_local_dt`, `_local_iso` | Request budget, local date boundaries and timestamps give one bounded read with local calendar totals and UTC output. | `test_pr03_bounds.py`, `test_pr03_transport.py` |
| `db_reader.get_trips`, `get_trip_detail`, `_localized_trips`, `search_results_total_trips`, `trips_day_totals` | Verified trip groups and charge IDs produce cards, details and totals for the scoped population. | `test_pr03_trips.py`, `test_pr03_parity.py` |
| `trip_energy.select_energy`, `cloud_fuel_by_trip`, `db_reader._compose_priced`, `_wac_blend`, `_fuel_wac_blend`, `_stock_from_history`, `reev_tank_l`, `get_battery_capacity_kwh` | VIN-filtered cached mileage, owned trip segments, purchases and charges yield per-trip energy, fuel and cost. | `test_pr03_bounds.py`, `test_pr03_trips.py` |
| `db_reader.trip_places`, `charge_places`, `has_gps_fix`, `geohash.encode`, `_filter_by_station` | With location permission, stored coordinates, cached addresses and owned places yield labels and station matches. | `test_pr03_transport.py`, `test_pr03_history.py` |
| `db_reader._split_track_gaps`, `get_similar_trips`, `_learned_wallbox_location`, `_station_clusters` | Owned tracks and charge groups produce gap-separated routes, comparable drives and stations under location permission. | `test_pr03_bounds.py`, `test_pr03_parity.py` |
| `db_reader.get_charge_power_curve`, `_charge_group_stats`, `_gross_figures`, `_metered_at_home`, `_billed_kwh`, `billed_basis`, `is_manual_charge`, `charges_totals`, `price_coverage` | A checked charge ID and sample window give aligned channels. Checked groups preserve per-piece billing, free and unpriced totals. | `test_pr03_history.py`, `test_pr03_parity.py` |
| `db_reader.get_setting`, `PRICE_KEYS`, `get_cost_config`, `get_dynamic_price_entity_for`, `get_custom_kwh_entity_for` | Saved settings yield per-type tariffs, bands and HOME sensor references. | `test_pr03_transport.py` |

## PR 04 passive read contracts

All readers run synchronously inside the verified vehicle scope. No browser handlers, provider cache loaders, conversion or detection jobs run. Reproduce with `python -m pytest mcp/tests/test_pr04_statistics.py`.

| Reader | Input and output | Boundary |
| --- | --- | --- |
| `db_reader.get_stats_summary`, `get_stats_grouped`, `get_efficiency_vs_temp`, `stats_chart` | Native totals, local months, temperature series and bounded charts via `chart_available` and `chart_params.picked` | Explicit local ID for chart, no integration series. Fuel gated by REEV. |
| `db_reader._get`, `get_last_charge_end`, `energy_counter_snapshots` | VIN and optional window, latest counters or actual sampled intervals | Read-only connection. Empty and missed samples differ. No ranking or plugin reconstruction. |
| `db_reader.get_monthly_report`, `display_tz_name`, `get_currency_code` | Local month, totals, coverage, daily figures | Refuse browser month fallback. Driving cloud comparison unavailable. |
| `db_reader._signal_moments`, `_trip_moments`, `_charge_moments`, `_command_moments` | Bounded events grouped by observation time using `events_live` and `_present_event` | Project before search and paging. Keep sessions and commands separate. |
| `db_reader.reev_total_consumption`, `reev_fuel_summary`, `_fill_is_capped`, `_local_dt` | REEV totals and stored purchase or detection rows | Query only existing tables with exact vehicle ID. Keep pending detections out of purchase totals. |
| `maintenance.compute`, `events`, `tyre_seasons`, `db_reader.get_vehicle`, `get_latest_status` | Service intervals, logbook and recorded tyre seasons | Optional `preview_legacy` reads fixed days only when no tyre events exist. Browser conversion stays unchanged. Withhold potentially location-bearing notes unless both scopes are granted. |

## PR 05 schedules, settings and integration reads

Reproduce with `python -m pytest mcp/tests/test_pr05_schedules.py`. Reads use one synchronous worker and no provider calls.

| Reader | Input and output | Boundary |
| --- | --- | --- |
| `db_reader.get_setting`, `get_ready_automation_config`, `display_tz_name` | Verified VIN, partial charge settings and normalized Ready rules | Ignore shared charge defaults. Saved times have no observation timestamp. Only complete Ready rules yield a fingerprint. |
| `db_reader.get_vehicles`, `get_battery_capacity_kwh`, `is_reev_car` | Vehicle capability and ABRP token presence | Single-car fallback only. Never return credentials. |
| `main._ADVANCED_DEFAULTS`, `db_reader.DRIVE_MODES`, `db_reader.get_language`, `get_currency_code`, `units.get_unit_system`, `cloud_import_policy.trips_enabled`, `import_from` | Instance preferences and import configuration | Read-only settings and flags. No broker tests, connectivity claims or secret decryption. |
| `geocode.geocode` | Instance address and optional city | Mate sends the query to the configured Geoapify, LocationIQ or TomTom service with its key when available. Photon can receive the query when the keyed lookup fails or has no match. |
| `db_reader.get_latest_status`, `geocode.reverse_place`, `geocode.reverse_geocode` | Verified vehicle latitude and longitude from a recent local fix | Structured reverse lookup uses one configured provider or Nominatim. Current address can fall back to Nominatim after a keyed lookup. |
| `charger_locator.find_nearby` | Vehicle coordinates and search radius | Overpass receives a query for up to 1,000 results. Open Charge Map and TomTom receive searches with their configured keys. In Italy, PUN can also receive matching operator codes. Mate filters locally. Only an unfiltered empty search widens, up to 10 km. Each round reports how many applicable providers answered. |
| `ha_client.get_live`, `list_entities`, `_fetch_states`, `get_mapping`, `auto_map`, `filter_device_entities`, `entities_for_role` | Instance meter, vehicle comparison without a charge ID or entity discovery | Only an enabled wallbox can issue an authenticated GET to Home Assistant at `/api/states`. No vehicle identifiers or coordinates leave Mate. The meter total stays separate from the car's `db_reader.open_charge_session_energy`. Entity IDs require `location`. Other readers receive counts. |
| `main._get_wallbox_profiles` | Local profile IDs and flags | Profile names require both `record_text` and `location`. Omit URLs, tokens and mapping values. |
| `db_reader._wallbox_home_charges_raw`, `wallbox_ac_dc_totals`, `wallbox_session_energy` | Instance history for verified cars only | Filter by local calendar date before computing totals. Page by start time and charge ID. Each session identifies its car by opaque ID. |
| `db_reader.get_charge_power_curve`, `wallbox_power_samples`, `main._wallbox_overlay`, `ha_client.step_hold` | Verified car and home charge ID | Compare stored power samples on the car's timeline without contacting Home Assistant. |

All navigation views require `read` and `location`. Vehicle lookups reject missing or stale positions before contacting providers. Demo navigation is unavailable. The adapter tests in `test_pr05_integrations.py` and `test_pr05_schedules.py` use synthetic data and fake services.

## PR 08 pricing and configuration writes

Run `python -m pytest -q mcp/tests/test_pr08_configuration.py tests/test_auto_home.py tests/test_wallbox_profiles.py`. The three adapters use the catalog scopes and confirmation rules. Shared settings use the instance target. Vehicle changes bind the account, VIN and local row to the preview and recheck them before writing.

| Adapter | Native contract | Boundary |
| --- | --- | --- |
| `mate_update_prices` | `main._save_prices`, `db_reader.pending_home_charges`, `_merged_piece_ids`, `_update_charge_type`, `save_charging_place` | Flat rates update the active profile. Enabling a Home toggle checks every affected piece on verified vehicles in one transaction. The result lists old and new costs, including confirmed pieces repriced by Mate. Charging places require a vehicle and location permission. |
| `mate_update_wallbox` | `main._save_wallbox_profile`, `_load_wallbox_profile`, `_delete_wallbox_profile`, `db_reader.save_ha_connection`, `ha_client.test_connection` | Connection changes and profile loads require admin and confirmation. Profile snapshots keep encrypted credentials. Mapping and keyword changes clear the active marker. |
| `mate_update_settings` | `settings_contracts.ADVANCED_DEFAULTS`, `settings_contracts.ntfy_push`, `db_reader.set_setting`, `save_integration_settings`, `main._save_capacity`, `mqtt_check.check_connection`, `ntfy_push.post`, charger locator key tests | Capacity and ABRP tokens use the verified car. ABRP enablement remains shared. The poller consumes saved settings. Destination changes require admin and confirmation. Provider tests use saved configuration. Cloud import only updates the two native policy keys. |

## PR 09 command receipts

| Boundary | Contract | Evidence |
| --- | --- | --- |
| `main.reserve_command`, `main.send_to_vehicle`, `command_client.dispatch` | Browser and MCP use one cooldown and synchronous vehicle scope. A call retains its own PIN selection, receipt, refusal and log ID even if the picker changes. | `test_pr09_commands.py`, `test_a_command_goes_to_the_car_you_picked.py` |
| `mate_mcp.commands.dispatch`, `confirm.CommandResult`, `NewAPIClient._remote_control_raw` | Recheck the target and authority before submission. Link each command outcome to its audit entry. Only the native client performs verification. | `test_pr09_commands.py`, `test_a_setting_waits_for_the_cars_word.py` |
| `mate_mcp.serve`, `commands.observe_browser`, `commands.history` | The fork records native rows with account evidence. Exclude historical rows without that evidence and ignore log IDs reused after restore. A status read never polls, boosts or sends. | `test_pr09_commands.py`, `test_pr06_migration.py` |

## PR 10 on-demand controls

The catalog supplies the command enum. The capabilities view filters it per vehicle through the same gate used by the command resolver. The T03 maps A/C on to its last active mode. A/C off retains the native full payload.

| Tool | Native mapping |
| --- | --- |
| `mate_send_command` | Direct `_COMMANDS` entry. Exclude seat, window and recirculation aliases. Reject hidden preheat off, sentry and charge start/stop actions. |
| `mate_set_climate` | `set_climate_temp`, `set_fan_level` and the explicit direction of `recirc_toggle` via `set_recirc`. Skip delivery when already at the requested state. |
| `mate_set_comfort` | `seat_comfort` maps passenger to copilot and off to zero. `set_windows` maps close to zero and open to a positive model stop. |

Run `python -m pytest -q mcp/tests/test_pr10_controls.py tests/test_ability_gated_commands.py tests/test_t03_climate_off_full_payload.py`.

## PR 11 schedules and integration actions

| Adapter | Native boundary and test evidence |
| --- | --- |
| `mate_update_schedules` | Browser and MQTT writers share the VIN lock with MCP. Read the full live plan under the lock. A stale fingerprint returns a new version and a projected snapshot. If the passive view lacks a complete version, use 64 zeroes for the initial fingerprint. No write can match that placeholder. Charge limit reads and preserves the remaining fields. Appointment times use the native TZ clock. Ready rules use the local configuration fingerprint. Positive window positions require confirmation. |
| `mate_prepare_car` | Native preparation bundle and individual off steps. Preserve each receipt and report mixed results as unknown. |
| `mate_send_destination` | Use the selected vehicle's native PIN and navigation permission. |
| `mate_set_wallbox_current` | Bind the configured Home Assistant base, number entity and amp limits. Recheck before calling the number service. |

Run `python -m pytest -q mcp/tests/test_pr11_actions.py tests/test_mqtt_charge_schedule.py tests/test_mqtt_charge_limit.py tests/test_prepare_car_oneshots.py`. Run `bash mcp/scripts/docker-checks.sh` for the network-isolated demo command checks.

## PR 12 administration and exports

The PR 12 rows above are covered by `mcp/tests/test_pr12_admin.py`, the native CSV, research, diagnostics and account tests, and `bash mcp/scripts/docker-checks.sh`. Browser-only presentation, certificate upload and desktop host actions retain their listed exclusions.

| Adapter | Native ownership and verification |
| --- | --- |
| `mate_export` | Read the scoped history snapshot and project the trip and charge cards. Reuse `main._csv_safe`. Require location for the selected trip's GPX. Limit both embedded and plain text to 2 MB. |
| Account and access | `command_client.detect_vehicle`, `main.apply_setup_vehicles`, `main.logout_account`, native PIN and auth setters. Browser logout shares the cleanup function. Test with synthetic secrets and fake detection. |
| Backup and restart | Mate owns the SQLite snapshot, restore, `main.mark_factory_reset`, demo flag, poller wipe and `main._restart_container`. MCP owns private backup retention, operation status and invalidation. Exercise both exit-42 restarts with disposable data and no network. |
| Diagnostics and maintenance | Count log levels, project stored signals and read cached update metadata. Confirm `scan_missed_charges` and `charger_locator.backfill_urls_now` against current candidates. |
| Research | Mate stores notes and encrypts the archive. MCP binds notes to vehicles and passes selected entries to `main._build_research_export` with live probes disabled. Exclude unassigned notes on multi-car installations. |

## PR 13 release boundary

The fork's HTTP entry checks Host and Origin before the optional Access hook. Only the Cloudflare route retrieves the configured team's public signing keys. The asynchronous refresh publishes a key set for synchronous admission and dispatch checks. The browser, MQTT and poller continue to use their native entry points. No new vehicle operation is registered.

Run `python -m pytest -q mcp/tests/test_pr13_access.py mcp/tests/test_pr13_update.py` for offline key rotation, fallback token policy, switch behavior, schedule persistence and the local Git rehearsal. See the [owner checklist](RELEASE-CHECKLIST.md) for deployment evidence.
