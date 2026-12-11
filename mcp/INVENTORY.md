# Mate MCP capability inventory

Implementation base `e8cd76f10f65a1a4001458c359f547cea3dbc39b`; upstream `v5.10.5` `291aab10e9b920a8d40c66800ea8f42a02366b71`. The difference before PR 01 is planning documentation and its checker, not runtime code. Individual operations, scopes and confirmation defaults come from `mate_mcp.catalog.OPERATIONS`; a missing `implemented` flag is not an exposed tool.

## PR 01 dispositions

| Source / operation | Disposition | Target / scope | Effects and gates | Owner / evidence |
| --- | --- | --- | --- | --- |
| `web/db_reader.py:get_vehicles`, native `api_v2_bridge.py:NewAPIClient._get_vehicle_list`; `list_vehicles` | `mate_list_vehicles` | Instance / `read` | Refreshes MCP membership only; exact verified binding or isolated demo, no confirmation. No VIN, credentials, or row identifiers in output. | 01; `test_pr01_targeting.py`, `test_pr01_transport.py`, `test_pr01_socket.py` |
| `web/main.py:get_climate_schedule_api`, `LeapmotorSession.get_climate_schedule` | `get_schedules.climate_schedule` (not live) | Vehicle / `read` | Native provider read; validate capability/account and exact VIN; no confirmation. Browser retains its native picker path. | 05; PR 01 proves strict read in `test_pr01_targeting.py` |
| `web/main.py:setup_check`, `/healthz`, `/login`, static assets and picker UI | Existing Mate web behavior | Browser | Exact `/mcp` leaves browser UI, health probe, setup and native authorization unchanged. The MCP path does not use browser authentication. | 01 regression only; upstream vehicle picker and middleware tests |
| `web/main.py:_COMMANDS`: `battery_preheat_off`, `sentry_on`, `sentry_off` | Unavailable | Vehicle / control | Native commands staged but not exposed. | 10; catalog classification |
| `web/main.py:_COMMANDS`: `open_windows`, `close_windows`; `recirc_toggle`; `seat_heat_driver_on`, `seat_heat_driver_off`, `seat_vent_driver_on`, `seat_vent_driver_off` | `set_comfort.windows_open`, `set_comfort.windows_close`; `set_climate.recirculation`; `set_comfort.seat` | Vehicle / control | Dedicated typed adapters only; opening windows needs confirmation by default. | 10; `test_pr01_contracts.py` |
| Other `web/main.py:_COMMANDS` entries | Each name maps to `send_command.<name>` | Vehicle / control | Native capability, motion, PIN, dispatch and confirmation gates; none live in PR 01. | 10; `test_pr01_contracts.py` |
| Vendored `MateClientCompatibility`: charge start/stop | Unavailable | Vehicle / control | No Mate UI operation on the planning baseline. | 10; catalog classification |
| `poller/mqtt.py:_on_message`, `_publish_evcc`; `poller/main.py:_handle_mqtt_command`, `_poll_vehicle` | Existing integration and telemetry | Vehicle | Per VIN; broker credentials, capability and retained-message policy unchanged. `get_overview.status` reads matching telemetry once implemented. | 02/08/11 by operation; `test_mqtt_commands_reach_the_right_car.py`, `test_a_retained_mqtt_command_is_never_executed.py`, `test_poller_loop_drives_each_vehicle.py` |
| `poller/ready_automation.py:maybe_trigger` | Existing automation; `get_schedules.ready_automation`, `update_schedules.ready_automation`, `update_schedules.ready_automation_windows` | Vehicle / read or control | Schedules keep running regardless of MCP policy. Window-opening rules require confirmation when saved. | 05 reads, 11 writes; `test_ready_automation_is_per_car.py` |

## Native symbol ownership opened by PR 01

| Symbol | Exclusive change owner | Contract |
| --- | --- | --- |
| `web/command_client.py:LeapmotorSession.read_verified_vin` | 01 | Holds the existing native session lock across authoritative membership and a call-local read with the exact VIN. Never calls `_target` or mutates `_api`. |
| `run.sh`: fork dispatch immediately after `DEMO_ACTIVE` derivation | 01 | Select the fork supervisor only for the fork image; preserve upstream setup, flags, and unchanged standard launch/supervision. |
| `web/main.py:run_command`; `web/command_client.py:LeapmotorSession.execute`, `_execute_inner` | 09 | Shared cooldown, explicit target and call-local outcome/readback. PR 01 does not change command dispatch. |
| `poller/main.py:_apply_charge_schedule`, `_set_charge_limit_preserving` | 11 | Schedule update paths share the later per-VIN schedule lock with browser and MCP. PR 01 does not change poller commands. |

## Adapter dependencies verified by PR 01

| Source | Input / result | Scope, threading, effects | Contract proof |
| --- | --- | --- | --- |
| `db_reader.get_vehicles`, `vehicle_scope`, `get_setting` | Native row, VIN, and synchronous target scope | `vehicle_scope` is thread-local and must not span `await`; only existing row reads; no picker writes. | `test_pr01_targeting.py` |
| `crypto.is_encrypted`, `crypto._derive_key` | Native encrypted proof format and existing key derivation | Read-only; MCP imports the derivation, never calls key-creating `decrypt` or `load_or_create_key`. | `test_pr01_targeting.py` |
| `NewAPIClient._apply_session`, `_wire`, `MateClientCompatibility.get_climate_schedule`, `_appointments` | Exact saved proof, one complete account list, explicit VIN read, typed native schedule | Serialized under `read_verified_vin`. Read-only opt-in fork bridge; no forced login, renewal, native diagnostics, certificate/device creation or invalidation writes. | `test_pr01_targeting.py` |
| `demo.is_demo` | Fork inherits native demo flag | Only selected demo database rows; isolated membership namespace and no cloud calls. | `test_pr01_socket.py`, upstream `test_demo.py` |
| `web/main.py:app`, `_web_listen_host`, `_KEEP_ALIVE_S`; `run.sh` | Native serving app, host, port and keep-alive settings | One native lifespan; browser middleware receives original browser routes; fork transport has independently authenticated raw ASGI ingress. | `test_pr01_transport.py` |
