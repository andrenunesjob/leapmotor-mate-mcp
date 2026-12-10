# Phase 3. Vehicle and integration actions

PR 09 creates one command boundary. PR 10 uses it for on-demand vehicle commands. PR 11 uses it for schedules, navigation, and wallbox current. After PR 09 lands, PRs 10 and 11 can proceed in parallel with separate edits. Agree on changes to the shared `web/main.py` and `web/command_client.py` handlers before either branch changes them. [Vehicle behavior](../DEVELOPMENT-SPEC.md#vehicle-behavior)

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 09 | `feature/09-shared-command-service` | 02, 06 | Shared dispatch, receipts, readback, refresh, and boost for PRs 10 and 11 |
| 10 | `feature/10-vehicle-commands` | 09 | Command inventory and gates for PR 12 |
| 11 | `feature/11-schedules-navigation-wallbox` | 05, 08, 09 | Schedule, navigation, and wallbox actions for PRs 12 and 13 |

## PR 09. Shared vehicle command service

- [ ] Own the dispatch boundary in `web/command_client.py`, the migrated browser callers, and outcome attribution in the provider bridge and command log. Carry one account, local vehicle ID, and exact VIN from resolution through PIN selection, parameters, dispatch, audit, and readback. Recheck cloud membership at dispatch. [Vehicle session](../../../web/command_client.py) · [Provider bridge](../../../poller/mate_api_runtime/api_v2_bridge.py)
- [ ] Return a call-local receipt with target, action, outcome, and command log ID, using the outcome mapping in PR 01's `results.py`: `confirmed`, `accepted_unconfirmed`, `refused`, `not_sent` with its reason, or `unknown` when Mate cannot tell whether the command left. Readback follows the exact VIN and log row and never infers success from a missing signal. Keep the browser routes' response formats.
- [ ] Recheck the control switch, token scopes, setup, refusal and capability rules, operation PIN, motion, and cooldown. For motion-sensitive actions, use the bridge's 60-second state freshness threshold and refuse when evidence is missing or stale. Keep Mate's single process-wide cooldown and share it between browser and MCP calls. Add refresh and per-car boost as separate tools. The `/api/boost` route still boosts every car. [Web actions](../../../web/main.py) · [Per-car boost](../../../web/db_reader.py)
- [ ] Run the [command attribution regression](../../../tests/test_a_command_goes_to_the_car_you_picked.py), [readback regression](../../../tests/test_a_command_is_settled_by_the_cars_state.py), and [boost regression](../../../tests/test_a_boost_from_the_web_reaches_the_poller.py). Add a two-car fake cloud run with different PINs. Switch the browser's car during dispatch and remove the VIN after a confirmation was issued. Assert correct attribution and no dispatch when the target disappears, the account changes, or motion evidence is stale.

## PR 10. On-demand vehicle commands

- [ ] Own the typed command registry and adapters for `_COMMANDS` and the separate seat, window, temperature, fan, and recirculation handlers. Use one registry for discovery and invocation. Record aliases and unsupported actions in the inventory. List and accept only [supported](../DEVELOPMENT-SPEC.md#vehicle-behavior) commands. `battery_preheat_off`, `sentry_on`, `sentry_off`, and charge start and stop are unavailable and return `unsupported_capability`. [Command handlers](../../../web/main.py) · [Capabilities and refusals](../../../poller/mate_api_runtime/ui_command_access.py)
- [ ] Take explicit desired states and map them to the action Mate would send. Bind a confirmation token to the resolved action. If the car's state changes so the same request would do the opposite, reject the token. Keep model-specific inputs, including T03 climate Off, supported window stops, per-car fan maximum, front seat side and level, and remembered refusals. Keep demo mode isolated.
- [ ] Parameterize tests for every supported action and every unavailable one: missing scope, revoked token, capability refusal, missing PIN, control switch off, cooldown, confirmation required and given, the browser switching cars, provider refusal, and acceptance awaiting confirmation. Run the [ability gate tests](../../../tests/test_ability_gated_commands.py) and [T03 climate regression](../../../tests/test_t03_climate_off_full_payload.py).

## PR 11. Schedules, navigation, and wallbox

- [ ] Own charge limit and schedule writes, climate schedules, Prepare car, Ready automation, destinations, and wallbox current. Coordinate browser, MCP, and MQTT writers to the same charge plan, including the poller process. Under the per-vehicle lock, read the current schedule, check it matches the snapshot the agent saw, apply the change, and keep unrelated entries. A failed read sends nothing. A changed snapshot returns `conflict` with the new one. Confirm by readback where available. [Vehicle schedulers](../../../web/command_client.py) · [MQTT charge writers](../../../poller/main.py)
- [ ] Treat climate and Prepare car as full-list writes. Agents can edit any entry, and the write keeps every entry it did not change. Keep spent one-shot handling. Use the schedule clock from the upstream appointment contract and return its IANA time zone. [Appointment validation](../../../poller/mate_api_runtime/command_contracts.py)
- [ ] Report each Prepare car Off step separately and never retry automatically. Keep the Ready rule's per-vehicle edge detection, rearm, and temperature checks. Saved rules keep running when the control switch is off or the agent's token is revoked. [Ready automation](../../../poller/ready_automation.py)
- [ ] Send destinations through Mate's navigation operation and PIN gate. Bind wallbox current to the configured entity and its advertised limits, and recheck the mapping before sending. [Navigation and wallbox handlers](../../../web/main.py) · [Home Assistant client](../../../web/ha_client.py)
- [ ] Race a browser change and a poller MQTT change against one charge plan. Test an unavailable schedule read, overnight and recurring times, DST gaps and folds, and mixed Prepare car Off outcomes. Check that unrelated entries and other cars stay intact. Run the [MQTT scheduling tests](../../../tests/test_mqtt_charge_schedule.py) and [one-shot tests](../../../tests/test_prepare_car_oneshots.py).

## Exit gate

All checks in this phase are agent-run and use the shared fake cloud. Run `python -m pytest -q mcp/tests` and upstream CI on each PR's current base. Through the real Docker entry, run a simulated command that needs confirmation and one that does not, and record provider call counts, target, outcome, and readback. No test actuates a real car or wallbox. [Verification](../DEVELOPMENT-SPEC.md#verification-and-release)
