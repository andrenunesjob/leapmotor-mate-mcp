# LeapMotor Mate MCP development specification

## Objective and baseline

Give the owner's AI agents authenticated access to everything LeapMotor Mate can show and do, so the owner never needs to open or log in to Mate. Agents read structured data and call typed operations. Mate continues to own its database, vehicle sessions, integration credentials, validation, and communication with the car. When an operation needs confirmation, the agent asks the owner in its own conversation. Mate never asks for an approval in its own UI. The deployment target is the existing standalone Docker installation on Unraid.

The first release supports one agent client: Grok Bot. Hermes Agent and Clawdbot/OpenClaw follow after release, using the same server.

Grok Bot connects to a custom MCP server as a "Remote HTTPS" connector: Streamable HTTP by default, with a static bearer token in a custom header. It calls the server from xAI's cloud, from published static egress IPs, not from the owner's machine. It reads `structuredContent`, `outputSchema`, and tool annotations, and supports elicitation (`elicitation/create`, including confirm mode). It does not expose MCP prompts and does not support sampling, so the server relies on neither. Its documentation names no protocol revision, tool-count limit, tool-name format, timeout, or result size limit. PR 01b measures these. [Grok Bot MCP](https://docs.grok.com/grok-bot/mcp) · [Grok Bot private networks](https://docs.grok.com/grok-bot/private-networks) · [Grok Bot security](https://docs.grok.com/grok-bot/security)

This specification uses upstream v5.10.5 at commit `291aab10e9b920a8d40c66800ea8f42a02366b71` as the planning baseline. PR 01 records the implementation base and any differences from that baseline. [Upstream repository](https://github.com/ProtossBlaster/leapmotor-mate) · [Mate user manual](../USER-MANUAL-EN.md) · [Vehicle capabilities](../CAPABILITY-PROFILE.md)

### Out of scope

- An approval page or any other owner workflow inside Mate.
- OAuth. Agents authenticate with static bearer tokens.
- CI checks that compare the inventory with the route and command registries.
- Automated upstream release detection and update PRs. Upstream updates are a manual monthly procedure.
- Changes to Mate's own calculations, including pricing. The MCP reports what Mate computes.
- Testing more than one agent client before the first release.
- Tailnet access rules and paid Tailscale features. The free plan is used, and Grok Bot keeps the tailnet access it already has.

## Architecture

Use the existing Mate web process for MCP. Provide a Docker-specific ASGI entry point under `mcp/` that dispatches the exact `/mcp` transport path to an authenticated MCP application. Send all other paths through the existing FastAPI app and middleware. Run the SDK and web lifecycles in the same process, with one web worker. Keep the standard Mate image and launcher entry available. With MCP disabled or unconfigured, Mate continues to start and the MCP route stays closed.

Package the implementation as `mate_mcp` under `mcp/src/`. Leave `mcp/__init__.py` absent so `import mcp` resolves to the installed SDK. Without the SDK installed, `import mcp` resolves to the directory as a namespace package instead of failing, so PR 01 adds an import check. Keep the transport, tool definitions, policy, confirmation, audit, inventory, tests, and Unraid assets in `mcp/`. Where a browser handler owns validation or a side effect, extract a shared Mate operation and leave rendering in the handler. Keep MCP state in its own directory, `MATE_MCP_DIR`, which defaults to `/data/mcp/`. It holds `config.toml` (see [MCP configuration](#mcp-configuration)) and `mcp.db`, a SQLite database for tokens, pending confirmations, and the audit log. Tests set `MATE_MCP_DIR` to a temporary directory. Demo mode uses the same default as normal mode, so a demo container keeps its `config.toml` and tokens. The Mate database keeps its existing schema. Put the SDK pin and any other MCP-only dependency in `mcp/requirements.txt`, never in `web/requirements.txt`, because the desktop-shell compatibility job in upstream CI checks every import `web/` declares.

An HTTP sidecar would need web cookies or a new privileged internal API, and a second process would own its own command state. The in-process entry shares command policy, cooldown, and sessions with Mate. The isolated ASGI dispatch also avoids the login and setup redirects that the existing `setup_check` middleware applies to browser paths. Mate currently starts `web/main.py` as a script, which then calls `uvicorn.run("main:app")` and imports the module a second time. Initialize the SDK once in the serving app's lifespan. [Web middleware and routes](../../web/main.py) · [Web launcher](../../run.sh) · [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)

```mermaid
flowchart LR
    Agent[Grok Bot in xAI cloud] -->|Tailnet HTTPS and bearer token| Proxy[Tailscale Serve, /mcp only]
    Proxy --> ASGI[Mate web process]
    ASGI --> MCP[MCP transport and tool policy]
    ASGI --> Web[Mate web routes]
    MCP --> State[(MCP tokens, confirmations, audit)]
    MCP --> Services[Shared Mate operations]
    Web --> Services
    Services --> DB[(Mate database)]
    Services --> Session[Existing Mate vehicle and integration clients]
    Poller[Existing Mate poller] --> DB
    Session --> Car[Leapmotor cloud and vehicle]
```

### Tool and adapter contracts

- Register exactly the tools in the [tool catalog](#tool-catalog), each with an explicit input schema, output schema, scope, target type, side-effect class, and availability check. A tool that covers several operations takes an `action` (or `view`) enum, and each enum value is one inventory operation with its own operation ID, scope, and confirmation rule. Validate enumerated vehicle actions against Mate's own command metadata. Enforce every permission again on invocation. Set MCP annotations per tool: `readOnlyHint` on `mate_get_*` tools, `destructiveHint` on a tool if any of its actions deletes or replaces data, and `openWorldHint` on a tool that calls a provider.
- Give each call a context with `request_id`, `agent_id`, scopes, and optional `vehicle_id`. Return a stable opaque ID from `mate_list_vehicles`. Require `vehicle_id` for every vehicle operation, even on a single-car install. Use a distinct instance target for shared configuration, wallbox mappings, and other install-wide state.
- Resolve the vehicle against current account membership. Pin `db_reader.vehicle_scope()` inside one synchronous worker until the operation returns. Its thread-local scope cannot span an `await`. Never change the global sidebar selection to service MCP. Verify ownership for every ID-based read and write, including both records in a merge. Existing direct lookups such as `get_charge(id)` need explicit ownership guards. [Vehicle scoping and data access](../../web/db_reader.py)
- Resolve only the intersection of current local rows and the latest complete membership for the locally proven account. Keep opaque IDs stable per account and VIN. Missing evidence, logout, reset, invalidation, rejection or mismatched identity fails closed. Natural expiry alone permits previously verified local reads. An explicitly empty snapshot clears membership. Demo has a separate namespace.
- Leapmotor reads are passive. Never initiate login, renewal, membership checks, polling, boost, enrichment, cloud requests or readback. The fork may save a complete validated list from an existing successful native response in MCP storage. Replace both owned and shared sets atomically, retaining the previous snapshot on failure or incomplete input. Never infer membership from picker, permission or history rows. A removal becomes visible only after Mate observes it. Report verification time separately from observation and reply times. Keep account, local ID and VIN pinned across work.
- Project fields into structured results. Include `as_of`, data source, freshness, and the units relevant to the result. Use UTC ISO 8601 timestamps and include the IANA time zone for calendar periods and schedules. Use half-open date ranges. Keep missing and stale readings distinct from `0` and `false`. Preserve Mate's measurement and cost semantics, including logged versus estimated values, net versus billed kWh, and price coverage. Include currency wherever money is returned.
- Use cursor paging for history with stable time-and-ID ordering. Default to 50 and cap at 200 list items. Return a continuation or an explicit limit error. Add structured output and a short text fallback that respects the same permissions.
- Use only the errors and outcomes in [Errors and outcomes](#errors-and-outcomes). Exclude raw cloud replies, stack traces, and provider exception text from results. An unavailable vehicle capability must never become an invitation to dispatch a raw command.
- Read tools call domain functions directly. Avoid the page `_ctx()` builder, which prices default Home charges and starts charger-locator, EC, and elevation sweeps while rendering.

### Tool catalog

The catalog is fixed at 35 tools in the registry. Reserve `mate_refresh_vehicle` permanently outside discovery and dispatch, leaving at most 34 exposed tools. Keep these slots stable so parallel PRs cannot pick different granularities. Names follow `mate_<verb>_<noun>`. Reads are `mate_get_*` (or `mate_list_*`), Mate record and settings changes are `mate_update_*`, and everything else names its action. PR 01 registers the catalog in `mcp/src/mate_mcp/catalog.py` with each tool's owning PR, and a tool is listed in discovery only once its owning PR lands. Adding, renaming, or splitting a tool needs a spec change. If PR 01b finds that Grok Bot lists fewer than 35 tools, the coordinator merges tools within the same area and updates this table. PRs 02–05 may start before PR 01b finishes, but none of them merges until the PR 01b results and any catalog or size-bound change they cause have merged. A PR whose tools that change touches rebases onto it first.

| Tool | Scope | `action` or `view` values | PR |
| --- | --- | --- | --- |
| `mate_list_vehicles` | `read` | none | 01 |
| `mate_get_overview` | `read` | `status`, `live_trip`, `live_charge`, `v2l`, `tyres`, `link`, `polling` | 02 |
| `mate_get_vehicle` | `read` | `info`, `pack`, `capabilities`, `tyre_history`, `fresh_signals`, `picture` | 02 |
| `mate_get_battery` | `read` | `health`, `parked_drain`, `full_charges` | 02 |
| `mate_get_trips` | `read` | `list`, `calendar`, `search`, `detail`, `route`, `similar`, `map` | 03 |
| `mate_get_charges` | `read` | `list`, `calendar`, `search`, `detail`, `curve`, `places`, `import_template` | 03 |
| `mate_get_prices` | `read` | `config`, `coverage` | 03 |
| `mate_get_statistics` | `read` | `summary`, `consumption`, `energy`, `monthly`, `chart`, `since_charge`, `period`, `cumulative`, `rank`, `plugin_consumption` | 04 |
| `mate_get_report` | `read` | `month`, `driving` | 04 |
| `mate_get_events` | `read` | `search` | 04 |
| `mate_get_fuel` | `read` | `summary`, `purchases`, `detected`, `calendar` | 04 |
| `mate_get_maintenance` | `read` | `due`, `history`, `tyres` | 04 |
| `mate_get_schedules` | `read` | `charge_plan`, `charge_schedule`, `climate_schedule`, `prepare_car`, `ready_automation` | 05 |
| `mate_get_navigation` | `read` | `geocode`, `reverse_geocode`, `current_address`, `nearby_chargers` | 05 |
| `mate_get_wallbox` | `read` | `status`, `live`, `sessions`, `compare`, `profiles`, `entities` | 05 |
| `mate_get_settings` | `read` | `all`, `integrations` | 05 |
| `mate_get_audit_log` | `admin` | none | 06 |
| `mate_update_trips` | `edit` | `metadata`, `merge_preview`, `merge`, `unmerge`, `use_official_energy`, `revert_official_energy`, `calc_elevation`, `lookup_places`, `delete` | 07 |
| `mate_update_charges` | `edit` | `metadata`, `add_manual`, `edit_manual`, `fix_times`, `set_type`, `set_cost`, `set_free`, `set_gross_kwh`, `set_solar_kwh`, `set_place`, `relocate`, `relocate_confirm`, `relocate_cancel`, `set_station_name`, `lookup_address`, `merge_preview`, `merge`, `unmerge`, `delete`, `import_csv` | 07 |
| `mate_update_fuel` | `edit` | `add`, `edit`, `delete`, `confirm_detected`, `dismiss_detected`, `auto_note` | 07 |
| `mate_update_maintenance` | `edit` | `log`, `unlog`, `add_event`, `delete_event`, `add_visit`, `set_tyre_prior_km`, `set_baseline` | 07 |
| `mate_update_prices` | `edit` | `set_flat`, `set_mode`, `set_tou_bands`, `set_dynamic_sensor`, `set_custom_kwh_sensor`, `save_charging_place`, `set_home_default`, `set_auto_home` | 08 |
| `mate_update_wallbox` | `edit`, `admin` for `set_connection` and `load_profile` | `set_connection` (Home Assistant URL and token), `set_entities`, `set_keywords`, `save_profile`, `load_profile`, `delete_profile`, `test_connection`, `set_enabled` (the Wallbox feature switch) | 08 |
| `mate_update_settings` | `edit`, `admin` for `integration_destination` | `language`, `currency`, `units`, `timezone`, `poll_cadence`, `trip_defaults`, `outside_temp`, `elevation`, `cloud_import`, `charge_detect`, `capacity`, `retention`, `advanced`, `map_display`, `abrp`, `ntfy`, `ntfy_test`, `mqtt`, `mqtt_test`, `geocoder`, `charger_locator`, `charger_locator_test`, `integration_destination` (`mqtt_broker` and its port, `ntfy_server`); secret fields are write-only | 08 |
| `mate_refresh_vehicle` | `read` | `refresh`, `boost` (reserved, unavailable) | 09 |
| `mate_get_command_status` | `read` | none; input `vehicle_id` and optional `command_id` | 09 |
| `mate_send_command` | `control` | `lock`, `unlock`, `open_trunk`, `close_trunk`, `find_car`, `ac_on`, `ac_off`, `quick_cool`, `quick_heat`, `quick_vent`, `windshield_defrost`, `battery_preheat`, `open_sunshade`, `close_sunshade`, `unlock_charger`, `steering_heat_on`, `steering_heat_off`, `mirror_heat_on`, `mirror_heat_off` | 10 |
| `mate_set_climate` | `control` | `temperature`, `fan`, `recirculation` | 10 |
| `mate_set_comfort` | `control` | `seat`, `windows_open`, `windows_close` | 10 |
| `mate_update_schedules` | `control` | `charge_limit`, `charge_schedule`, `climate_schedule`, `prepare_car_schedule_add`, `prepare_car_schedule_delete`, `ready_automation`, `ready_automation_windows` | 11 |
| `mate_prepare_car` | `control` | `now`, `off` | 11 |
| `mate_send_destination` | `control` | none | 11 |
| `mate_set_wallbox_current` | `control` | none | 11 |
| `mate_export` | `read` | `trips_csv`, `charges_csv`, `trip_gpx` | 12 |
| `mate_admin` | `admin` | `account_link`, `logout`, `set_pin`, `set_web_password` (`null` clears it), `backup`, `list_backups`, `restore`, `factory_reset`, `demo_mode`, `missed_charges`, `charger_locator_backfill`, `diagnostics`, `operation_status`, `research_consent`, `research_logbook`, `research_bundle` | 12 |

Operation IDs are `<tool without the mate_ prefix>.<action>`, for example `send_command.unlock` or `update_charges.delete`. A tool with no action has one operation ID, its name without the prefix. MCP picks the operation ID from the request: `windows_open` and `windows_close` are separate actions, and a Ready rule with `windows_pct` above zero is `ready_automation_windows`. Each effect has exactly one operation ID, so a `[confirm]` override is never conditional.

`mate_send_command` takes the entries of `_COMMANDS` except the window, recirculation, and seat entries, which go only through `mate_set_comfort` and `mate_set_climate`. Its enum lists every command supported at the baseline. A command the target car does not support returns `unsupported_capability`. The catalog test in PR 01 fails if a new `_COMMANDS` entry is in neither tool and not marked unavailable in the inventory.

Every vehicle command MCP handles, including one stopped before dispatch, gets a row in the `commands` table of `mcp.db` (PR 09): `command_id`, time, agent, vehicle, operation ID, outcome, `not_sent` reason, the cloud's refusal code, and Mate's `command_log` row ID when Mate wrote one. Mate's schema does not change. Every command outcome carries `command_id`. `mate_get_command_status` returns the vehicle's commands newest first, 20 entries, or one entry when `command_id` is given. It merges MCP's rows with Mate's `command_log` rows that have no MCP row, which are browser commands, and takes the current outcome from Mate's row when one exists, because readback updates it there. Mate's `command_log` values map like this:

| `command_log` outcome | MCP outcome |
| --- | --- |
| `confirmed`, `car_state_confirmed` | `confirmed` |
| `accepted_unconfirmed`, `timeout_car`, `car_state_not_seen` | `accepted_unconfirmed` |
| `rejected` | `refused` |
| `cloud_unreachable`, any other value | `unknown` |

Statistics and reports accept no refresh option. Use only attributable persisted data such as trip EC and per-car energy counter samples. Return measured windows, gaps and coverage. Never extrapolate rank, plugin results or arbitrary period comparisons from partial samples. Browser cache keys alone do not prove account ownership.

`mate_get_schedules` returns a `fingerprint` only for a complete attributable snapshot. Partial observations never authorize replacement. The fingerprint is the SHA-256 of the view's normalized JSON with sorted keys, computed by `fingerprint()` in `mcp/src/mate_mcp/fingerprint.py` (PR 01). Every `mate_update_schedules` call except `charge_limit` takes the `fingerprint` of the view it changes. The inventory, the confirmation rules in `config.toml`, and the audit log all use these IDs. Fields that need `location` or `record_text` are removed from any result whose token lacks those scopes, whatever the tool's own scope.

### Errors and outcomes

A tool **error** means nothing was attempted. It returns `isError: true` with one `code`:

| Code | Meaning |
| --- | --- |
| `invalid_argument` | The input failed validation, or a result would exceed the size bound. |
| `forbidden` | The token lacks the scope, or a switch in `config.toml` is off. A missing, unknown, expired, or revoked token never reaches a tool: MCP answers HTTP 401. |
| `not_found` | The ID does not exist or belongs to another vehicle. |
| `not_ready` | Mate setup is incomplete, or the vehicle has no data yet. |
| `unsupported_capability` | The vehicle or build does not support the operation. |
| `integration_unavailable` | A provider or integration the operation needs is off or not reachable. |
| `conflict` | A schedule or record changed since the agent read it. The result carries the current snapshot. |
| `rate_limited` | The token exceeded its MCP rate limit. The result carries `retry_in`. |

A successful call returns one **outcome**:

| Outcome | Meaning | Mate source |
| --- | --- | --- |
| `done` | A read or a Mate record or settings change finished. | Local write committed |
| `confirmed` | The car reported that it carried out the command. | Receipt outcome `confirmed` |
| `accepted_unconfirmed` | The cloud accepted the command and the car has not confirmed it. | Receipt outcome `accepted`, `accepted_untracked`, or `unconfirmed` (the bridge's readback timed out, `api_v2_bridge.py`) |
| `refused` | The cloud refused the command. The result carries the cloud's code. | Receipt outcome `rejected` |
| `not_sent` | Mate stopped the command before dispatch. The result carries a reason: `cooldown` (with `retry_in`), `driving` (Mate's `_blocked_while_driving`), `no_pin`, or `contract` (Mate's "Command not sent" refusal, including the bridge's own operating decision). | `run_command` guards, `_execute_inner` early returns |
| `unknown` | Mate cannot tell whether the command left. No receipt came back, the receipt itself says `unknown`, or dispatch raised after the call started. | Receipt outcome `unknown` (`b10_commands.py`), `_execute_inner` "no receipt" and exception paths |
| `confirmation_required` | The operation needs the owner's yes and the client has no elicitation. The result carries the token. | MCP |
| `cancelled` | The owner declined or dismissed the elicitation prompt. Nothing was sent. | MCP |

Prepare car Off returns a list of steps, each with its own command outcome. Receipt outcomes come from `LeapmotorSession._execute_inner` in [command_client.py](../../web/command_client.py), the provider bridge in [api_v2_bridge.py](../../poller/mate_api_runtime/api_v2_bridge.py), and the vendored [B10 commands](../../poller/vendor/leapmotor_cloud/b10_commands.py). A receipt outcome not in this table maps to `unknown`, and PR 01's mapping test lists every value these files can return.

### MCP configuration

`MATE_MCP_DIR/config.toml` holds every MCP setting. MCP rereads it when its modification time changes, so an edit applies without a restart. A missing file means MCP is off. A file that fails validation keeps MCP off and logs which key failed. PR 01 defines the schema and ships `mcp/config.example.toml`:

```toml
enabled = false            # off: /mcp returns 404 and Mate starts normally
control_enabled = false    # off: control and admin tools return forbidden
route = "tailscale"        # "tailscale" or "cloudflare"
allowed_hosts = ["unraid.tail1234.ts.net"]
trusted_proxies = ["127.0.0.1", "172.17.0.1"]   # peers whose forwarded-address header is believed
probe = false              # true: replace the catalog with the PR 01b probe tools

[limits]
requests_per_minute = 60

[cloudflare]               # read only when route = "cloudflare"
team_domain = "example.cloudflareaccess.com"
audience = ""

[confirm]                  # operation ID = true needs the owner's yes; omitted IDs use the defaults
"send_command.unlock" = true
```

The defaults for `[confirm]` live in `catalog.py` next to each operation, and `config.toml` only overrides them.

With `probe = true`, discovery lists 35 dummy tools with full input and output schemas instead of the catalog. Four of the 35 do something: `probe_size` returns a result of the requested size, `probe_export` returns an embedded CSV, `probe_secret` takes a secret argument and returns only its length, and `probe_confirm` sends an elicitation request. The rest return a fixed text. PR 01b uses this mode.

### Shared operation boundaries

Use shared Mate operations with an explicit vehicle or instance target. Browser handlers resolve their own target and pass it in. MCP resolves its target from the vehicle ID. A trip patch carries only supplied fields and represents a clear with an explicit null. A schedule write carries the target and the `fingerprint` of the view it was based on.

| Owner | Contract |
| --- | --- |
| MCP under `mcp/src/mate_mcp/` | Authenticate the token, resolve the target, apply scopes and confirmation rules, project results. |
| Mate database operations in `web/db_reader.py` or the domain module | Run local reads in a scoped worker. Apply typed changes with ownership checks in the write transaction. |
| Mate vehicle session in `web/command_client.py` | Accept an explicit VIN for cloud reads and dispatch. Return a call-local result with the vehicle and source, or a typed failure. |

## Access and confirmation

### Network and tokens

Start with MCP disabled. Validate Host and any supplied Origin against exact allowlists. Port `4000` and Mate's web password stay as the owner has them today. [Current Compose networking](../../docker-compose.yml) · [Mate web security](../../web/security.py)

Because Grok Bot calls from xAI's cloud, a LAN-only address is out of reach. There are two routes. Tailscale is the main one. The Cloudflare Tunnel is a fallback that is used only if the owner decides to.

#### Main route: Tailscale

The owner's Unraid host is already on their tailnet, and Grok Bot is already connected to it through Grok Bot's **Connect Tailscale** integration. Everything runs on Tailscale's free plan. The owner's phone keeps its current access to Mate on port `4000`.

1. `tailscale serve` on the Unraid host publishes only the `/mcp` path over HTTPS on port 443 and forwards it to Mate on `127.0.0.1:4000`, for example `tailscale serve --bg --https=443 --set-path=/mcp http://127.0.0.1:4000/mcp`. No other Mate path is served on 443. Tailscale issues a publicly trusted certificate for the host's MagicDNS name, so Grok Bot needs no private certificate authority.
2. The tailnet policy stays as it is. Grok Bot can already reach the Unraid host, and the owner accepts that, including Mate's web UI on port `4000`. Agents are expected to use `/mcp`, where scopes, confirmations, and the audit log apply. A request on port `4000` bypasses all of them.
3. The Grok Bot connector is a "Remote HTTPS" connector pointing at the host's full MagicDNS name, for example `https://unraid.tail1234.ts.net/mcp`, with the bearer token in a custom header. Grok Bot cannot reach the tailnet by short name, by Tailscale IP, or by `localhost`.
4. Grok Bot asks the owner to approve adding a server on a private network. If the connector cannot reach the host, check that "Bot computers can reach" is on in Grok Bot's Tailscale integration.

Mate's Host allowlist contains only the MagicDNS name. Tailnet traffic is already encrypted by WireGuard. HTTPS is still used because the connector type expects it and Tailscale provides the certificate.

#### Fallback route: Cloudflare Tunnel

Use this only if the Tailscale route cannot work and the owner chooses it. It puts the endpoint on the internet and lets Cloudflare see decrypted traffic, including the bearer token, vehicle location, and trip data. Apply every layer below:

1. **Tunnel scope.** `cloudflared` runs on the Unraid host with no inbound port open. Its ingress rules forward only the exact path `/mcp` on one dedicated hostname to `127.0.0.1:4000`. Every other path and hostname returns 404 from the tunnel and never reaches Mate.
2. **Cloudflare Access.** Put the hostname behind a Cloudflare Access application with a service-token policy only. Grok Bot sends `CF-Access-Client-Id` and `CF-Access-Client-Secret` as custom connector headers, alongside the bearer token. Mate validates the `Cf-Access-Jwt-Assertion` header's signature, issuer, audience, and expiry on every MCP request, so a request that bypasses Access fails at Mate as well.
3. **Source IPs.** A Cloudflare WAF rule allows the hostname only from Grok Bot's published egress IPs and blocks everything else. Recheck the list during each monthly update.
4. **Rate limits.** A Cloudflare rate-limiting rule on the hostname, plus MCP's own limits from `[limits]` in `config.toml`, which apply on both routes.
5. **Tokens.** The bearer token for this route has an expiry and is rotated at least every 90 days. Give it the elicitation-only setting, so a confirmation always needs the owner's tap in Grok Bot. Consider leaving `admin` off this token.
6. **Mate checks.** Host and Origin allowlists contain only the tunnel hostname. MCP refuses requests that arrive without the Access header when the fallback route is configured.
7. **Logging.** Audit every failed authentication with the source address and time, and keep Cloudflare's Access logs.

The Tailscale route and the Cloudflare route are never enabled at the same time.

Authenticate every MCP request, including tool discovery, with a bearer token. Give each agent deployment its own token. Store only token digests. Provision tokens with a command run in the container (`docker exec … python -m mate_mcp.tokens create --agent <name> --scopes …`), which prints the secret once. The same command lists, rotates, and revokes tokens. Tokens never appear in tool inputs, outputs, errors, or logs. Pass no agent token to Mate's cloud or any other service.

MCP applies `[limits]` on both routes: each token gets `requests_per_minute`, and over the limit a tool call returns `rate_limited` with `retry_in`. Tokens are 32 random bytes, so MCP does not block by address. Behind `tailscale serve` or `cloudflared`, every request reaches Mate from the proxy, and a block by address would lock out Grok Bot too. A missing, unknown, expired, or revoked token gets HTTP 401 and an audit row with the time and the source address. The source address comes from `CF-Connecting-IP` or `X-Forwarded-For` when the connection comes from an address in `trusted_proxies`, and from the connection otherwise. PR 01b records which header `tailscale serve` sets. On the Cloudflare route, Cloudflare's own rate limits handle repeated failures.

### Scopes

| Scope | Grants |
| --- | --- |
| `read` | Vehicle status and history summaries, statistics, reports, events, battery health, maintenance, schedules, settings with secrets masked. Coordinates, addresses, place names, routes, and free text are omitted. |
| `location` | Coordinates, addresses, named places, tracks, maps, GPX, and lookups that send the car's position to a provider. |
| `record_text` | Notes, trip purpose, and business partner text wherever they appear, including search and CSV. |
| `edit` | Changes to Mate's records and settings: trips, charges, prices, places, fuel, maintenance, preferences, integrations. |
| `control` | Vehicle commands, charge limit, schedules, Prepare car, Ready automation, destinations, wallbox current. |
| `admin` | Account, credentials, PIN, backups and restore, demo mode, logout, factory reset, research mode, diagnostics bundle. |

`location` and `record_text` exist because a cloud-hosted agent such as Grok Bot sends results to its provider. Grant them only to agents that should see that data.

### Confirmation through the agent

Some operations need the owner's explicit yes before they run. The yes is given to the agent, never in Mate.

A confirmation covers the effect, not only the inputs. Before asking, MCP resolves what the operation would change: the action Mate would send, or the records a delete, merge, or import would touch, with a digest of those records as they are now. Both flows show the same preview. At execution, MCP resolves the effect again and writes while holding the effect lock. If it differs from what the owner saw, nothing is written and MCP asks again with the new preview.

PR 06 ships this as an interface in `confirm.py`. An operation that needs confirmation provides a resolver that returns a `Preview` (summary, values, target, and effect digest) and an executor. `confirm.py` calls the resolver, asks, then holds the effect lock while it calls the resolver again, compares digests, and runs the executor. For Mate record and settings operations, the effect lock is one process-wide lock in `confirm.py`, so MCP writes are serialized. A browser write can still land between the recheck and the write, in a window of milliseconds, and that is accepted. For vehicle commands, the effect lock is PR 09's dispatch path, and for schedules it is PR 11's schedule lock. PR 06 tests the interface with a test-only operation. Each later PR writes the resolver for its own operations.

When the client supports elicitation, as Grok Bot does, use it. During the tool call, MCP sends an `elicitation/create` confirm request with the one-line summary, the preview, and the target. MCP waits up to five minutes for an answer. The client shows the owner its own confirmation prompt. MCP runs the operation only on an accept, and returns `cancelled` on a decline, a dismiss, or a dropped connection. Grok Bot's documentation says it supports confirm-mode elicitation. It does not say whether the bot can answer the prompt without the owner, for example during a scheduled task. PR 01b tests this. Until it passes, treat elicitation as no stronger than the token flow.

For a client without elicitation, use a two-call token instead:

1. The agent calls the tool without a `confirmation_token`. MCP validates and normalizes the request, sends nothing, and returns `confirmation_required` with a one-line summary, the preview, the target, and a token that expires in five minutes.
2. The agent shows the summary to the owner and waits for a yes.
3. The agent calls the same tool again with the token. MCP checks that the token matches the same agent, target, normalized values, and effect digest, then runs the operation. A changed value or a changed effect returns `conflict` with a new preview and a new token. Each token works once: MCP marks it used in the same database transaction that checks it, so two calls racing with one token produce at most one write.

The token flow makes the agent stop and show the exact action before running it, but Mate cannot verify that a person said yes. Under the token flow, the owner trusts the agent with any bearer token that has `control` or `admin`. A bearer token can be limited to elicitation only, so a client that loses elicitation support cannot fall back to the token flow.

Each operation's default rule lives in `catalog.py`, and the `[confirm]` table in `config.toml` overrides it by operation ID, so the owner can change a rule without a code change. Defaults:

| Confirmation | Operation IDs |
| --- | --- |
| Required | `send_command.unlock`, `send_command.open_trunk`, `send_command.unlock_charger`, `set_comfort.windows_open`, `update_schedules.ready_automation_windows`, `update_settings.integration_destination`, `update_wallbox.set_connection`, `update_wallbox.load_profile`, `update_trips.merge`, `update_trips.delete`, `update_charges.merge`, `update_charges.delete`, `update_charges.import_csv`, `update_settings.cloud_import`, `update_fuel.delete`, `update_maintenance.delete_event`, `update_wallbox.delete_profile`, and every `mate_admin` action except `backup`, `list_backups`, `diagnostics`, `operation_status`, and `research_logbook` |
| Not required | Every other operation, including climate, seats, steering wheel and mirror heat, lock, closing windows and trunk, sunshade, find car, battery preheat, charge limit, schedules, Prepare car, destinations, wallbox current, record and settings edits |

Confirmation follows the effect, not the tool. A rule, schedule, or Prepare car entry that will later carry out an operation that needs confirmation needs the same confirmation when it is saved, because nothing asks when it fires. At the baseline this is `update_schedules.ready_automation_windows`, a Ready rule with `windows_pct` above zero, which `poller/ready_automation.py` uses to open the windows when Ready turns on.

Changing where Mate sends data needs `admin` and confirmation. Mate keeps the saved credential when only the address changes and tests the connection at once, so a new Home Assistant URL or MQTT broker would receive the saved token, or the car's data, immediately. This covers `update_wallbox.set_connection` (Home Assistant URL and token), `update_wallbox.load_profile`, which can replace the URL and token together, and `update_settings.integration_destination` (`mqtt_broker` and its port, `ntfy_server`). The preview names the new host and says which saved credential will be sent to it.

### Secrets through the agent

Agents can set the Leapmotor account, the operation PIN, integration secrets, and the Mate web password, so the owner never needs Mate's UI. Secret fields are write-only. Tools report whether a secret is configured and never return its value.

A secret arrives as a tool argument. In Grok Bot that means the owner types it in the chat, and it passes through xAI and the model. Grok Bot's vault and secure forms keep values from the model, but its documentation covers only browser sign-in and checkout, not arguments to a custom MCP tool. PR 01b tests this with a dummy secret. If it works, that becomes the documented path. If not, the chat path stands, and the owner decides which agent gets `admin`. No Mate page collects secrets, because that would need a route other than `/mcp`.

The confirmation preview for a secret names the field and says `value hidden`, and never shows the value or its length. The token binds a digest of the value, so a different value needs a new confirmation.

### Audit log

Write one audit row per write, command, and confirmation: server time, agent, target, tool, safe summary of the change, outcome, and Mate's command log ID where available. Keep addresses, coordinates, free text, secrets, and raw payloads out of the summary. Expose the log through `mate_get_audit_log` with `admin`.

## Vehicle behavior

Extract or reuse an explicit-target command operation that the browser route can also call. Keep Mate's model, capability, refusal, motion, operation PIN, cooldown, demo, and readback behavior. `run_command` owns several of these checks today. The seat, window, climate, charging, navigation, and Prepare car handlers have their own validation and need separate adapters. `LeapmotorSession.execute` keeps mutable receipt state, so return a call-local receipt and scope background verification to the same vehicle and command log row. Preserve serialization with concurrent browser calls. Trace the MQTT, poller, and Ready automation paths and preserve their lock and cooldown behavior. [Web operations](../../web/main.py) · [Vehicle session](../../web/command_client.py) · [Capability and refusal logic](../../poller/mate_api_runtime/ui_command_access.py) · [Ready automation](../../poller/ready_automation.py)

MCP adds no safety rule of its own on top of Mate's. A command is refused for motion only where Mate refuses it: `_blocked_while_driving` for the commands in `_DRIVE_LOCKED`, when Mate's status says the car is driving, and the provider bridge's own operating decision, which runs with `allow_stale_parked=True`. A parked or sleeping car with old state therefore still takes lock, unlock, trunk, and every other remote command, exactly as in Mate's browser. The slider tools (`mate_set_climate` and `mate_set_comfort`) match their browser routes, which apply neither the cooldown nor the motion check.

Mate's command cooldown is one timer for the whole web process (`_last_command_at`), not one per car. MCP shares that timer, so a browser command and an MCP command to any car wait for each other. A per-car cooldown would change Mate's behavior and is out of scope.

Mate's browser tiles toggle: pressing `ac_on`, `quick_cool`, `quick_heat`, or another lit climate tile turns the A/C off (`run_command` in `web/main.py`). MCP never uses that toggle. Each action names the state it asks for, and MCP sends that command function, applying only Mate's model mapping such as the T03 climate switch. `ac_on` always asks for A/C auto, and only `ac_off` turns the A/C off. `mate_set_climate.recirculation` takes `on` or `off` and sends `recirc_toggle` only when Mate's current status shows the other state. A confirmation token is bound to the resolved action.

Browser refresh and boost and MQTT behavior remain native. MCP exposes neither action. Command status only rereads recorded outcomes tied to the exact account, local vehicle, VIN and log ID. Native dispatch owns verification. Never repeat dispatch, add readback or infer confirmation from optimistic state, unrelated frames or a human-readable message. Ambiguous delivery stays `unknown`.

For schedule changes, read the current schedule, apply the change, and write it back under the schedule lock, preserving unrelated entries and Mate's handling of spent one-shots. An unavailable read sends nothing. If the view's fingerprint differs from the one the agent sent, return `conflict` with the new view and fingerprint. The schedule lock is a per-VIN file lock, `process_lock.exclusive` on `<data dir>/locks/schedule-<vin>.lock`, which PR 11 adds. The web schedule handlers, MCP, and the poller's MQTT writers `_apply_charge_schedule` and `_set_charge_limit_preserving` all take it, always before `LeapmotorSession._lock` or the poller's `_API_LOCK`, so the two processes cannot deadlock. The official app can still change a plan between read and write, so verify by readback and report uncertainty. [Schedule handlers](../../web/main.py) · [Vehicle scheduler](../../web/command_client.py) · [MQTT charge controls](../../poller/main.py)

Prepare car Off runs several independent commands. Report each step with its own outcome from [Errors and outcomes](#errors-and-outcomes). Never retry a step automatically.

The tool catalog provides no generic HTTP, SQL, shell, MQTT topic, cloud call, Home Assistant service, or arbitrary URL operation.

A command is **supported** when all three hold. It is in `_COMMANDS` or has a dedicated handler in `web/main.py`. Mate shows it in the UI. `capability_profile.command_shown` and the remembered cloud refusals allow it for the car and account. `mate_send_command` lists and accepts only supported commands for the target car. Commands Mate keeps wired but hidden are unavailable. At the baseline these are `battery_preheat_off`, `sentry_on`, and `sentry_off` (`web/main.py`, the "Staged but NOT surfaced in any UI" block of `_COMMANDS`), because the B10 accepts them without carrying them out. They become supported only when an upstream release shows them in the UI. Charge start and stop exist only in the vendored compatibility layer and are unavailable for the same reason.

## Capability inventory

PR 01 lands an action-level inventory as a checklist in `mcp/INVENTORY.md`: menu entries, routes, form actions, the command and MQTT registries, poller rules, feature flags, and documented features. Each operation gets a stable ID, its upstream source and symbol, target, scope, side effects, confirmation rule, availability gates, owning PR, and test. Record one disposition per operation:

| Disposition | Required evidence |
| --- | --- |
| MCP tool | Tool name, schemas, documented errors, and a test through the authenticated MCP entry point |
| Existing integration | The MQTT, EVCC, or notification behavior that already covers it, and the matching structured read |
| Rendering only | The route only renders a page fragment for data another tool already returns |
| Unavailable | The upstream gate on the model, build, or provider, and a test that discovery and invocation respect it |

Every operation in Mate becomes an MCP tool unless it is rendering only, covered by an existing integration, or unavailable. There is no "owner workflow" disposition. Update the inventory by hand in each PR and during each monthly upstream update.

| Area | Reads and outputs | Writes and actions | Main integration points and owner |
| --- | --- | --- | --- |
| Overview, vehicle, and vehicle picker | Vehicle list, model, capabilities, status and freshness, odometer, range, live trip, last poll and position, charge state, V2L, tyre pressure and history, configured battery pack, car picture (`mate_get_vehicle.picture`) | Configured poll cadence only. Signals require stored observations and pictures require an attributable local image | `db_reader.get_vehicles`, `get_latest_status`, `get_tyre_pressure_days`, `get_v2l_status`, Overview and Vehicle routes. PRs 02, 09. |
| Cloud link and polling history | Mate → cloud → car status, observation age, failure category, next retry, the last 24 hours in five-minute windows, seven days of counts | Native browser only | `db_reader.data_link`, `polling_summary`, `/api/link-pill`, `/api/polling-card`. PRs 02, 09. |
| Trips and Map | List, filters, calendars, search, details, energy breakdown, speed and elevation, similar trips, route points, map tracks, station summaries, notes and metadata, CSV and GPX | Notes, drive mode and One-Pedal tags, drivers log, address lookup, elevation enrichment, merge preview and merge, unmerge, convert or revert EC estimates, delete | `db_reader.get_trips`, `get_trip_detail`, `save_trip_note`, `get_trip_route`, `get_trip_track`, `get_similar_trips`, `search_trips`, `get_all_track`. PRs 03, 07, 12. |
| Charges | Live and historical sessions, calendar, filters, details, power and SoC curves, temperature, energy and price basis, place labels, station lookup, import template, CSV | Notes, manual add and edit, odometer, type and tariff overrides, cost and free flags, gross and solar kWh, reconstructed times, locations, merge, unmerge, delete, CSV import, missed-charge reconstruction | `db_reader.get_charges`, `get_charge`, `get_charge_power_curve`, `charge_energy_view`, `web/charge_import.py`, charge and diagnostics handlers. PRs 03, 07, 12. |
| Charge Prices and charging places | Flat, time-of-use, dynamic and custom meter modes, tariff bands, cost basis, currency, Home Assistant entities used for pricing | Rates, bands, and mode, sensors, named places and defaults, Auto Home | `db_reader.get_charge_prices`, `get_cost_config`, `compute_cost`, `price_coverage`, Costs and charging-place handlers. PRs 03, 08. |
| Statistics, Events, and Reports | Totals, consumption, energy, efficiency, monthly series, chart data, energy since charge or by period, event timeline and observation groups, monthly reports and cloud comparison | No agent-triggered collection | `db_reader.get_stats_summary`, `get_monthly_stats`, `stats_chart`, `get_events_grouped`, `get_monthly_report`, `_report_month_bounds` in `web/main.py`, energy routes. PR 04. |
| Battery health and REEV | Usable capacity, samples, SoH, parked drain, battery temperatures, full charges, REEV range and fuel, fuel purchases, detected refuels | Battery pack and estimation settings, fuel purchases, confirm or dismiss detected refuels | `db_reader.get_battery_health`, `get_vampire_drain`, `list_fuel_purchases`, `list_fuel_detected`, REEV and fuel handlers. PRs 02, 04, 07, 08. |
| Maintenance | Due and overdue service, baselines, visits and events, tyre seasons, wear, odometer history | Log or remove service and events, record a visit, baseline, prior tyre mileage | `web/maintenance.py` including `compute`, `add_visit`, `events_view`, `tyre_seasons`. PRs 04, 07. |
| Navigation | Last and current address, forward and reverse geocoding, nearby chargers | Send a destination to the car | `web/geocode.py`, `web/charger_locator.py`, `/api/nav/*`, `command_client.send_destination`. PRs 05, 11. |
| Commands | Supported commands, safety prerequisites, command history, outcomes, readback | Every entry in `_COMMANDS` and the parameterized endpoints the car supports: lock, unlock, trunk, find car, windows, sunshade, climate modes, temperature, fan, recirculation, defrost, seat heat and ventilation, steering and mirror heat, battery preheat on, charge cable release. Sentry and battery preheat off are unavailable, see [Vehicle behavior](#vehicle-behavior). | `run_command` and dedicated handlers in `web/main.py`, `web/command_client.py`, `ui_command_access.py`, `command_contracts.py`. PRs 09, 10. |
| Scheduling and Prepare car | Stored VIN-specific target and window observations, local Ready rules. Withhold unavailable complete plans, climate and Prepare car lists | Charge limit, schedules, Prepare car now and off, Ready automation | `/api/charge-limit`, `/api/charge-schedule`, `/api/climate-schedule`, `/api/prepare-car/*`, `web/command_client.py`, `poller/ready_automation.py`. PRs 05, 11. |
| Wallbox and Home Assistant | Connection status, entity mapping, live meter, sessions and comparisons, profiles | Max current, entity mapping, keywords, Auto Home, profiles (save, load, delete), connection test | `/wallbox`, `/api/wallbox/*`, `/api/settings/wallbox*`, `web/ha_client.py`. PRs 05, 08, 11. |
| EVCC | SoC, plug, charging and climate state, range, odometer through vehicle reads | MQTT and EVCC settings through Settings writes | `poller/mqtt.py` `_publish_evcc`. [EVCC setup](../EVCC.md). PRs 02, 08. |
| Settings and integrations | Units, language, currency, time zone, maps, polling, retention, capacity, charge detection, trip defaults, elevation and weather, advanced settings, ABRP, MQTT, ntfy, geocoder, charger locator, Home Assistant | Typed settings updates, resets, connection tests, backfills, secrets (write-only) | Settings routes, `db_reader`, `web/ha_client.py`, `web/mqtt_check.py`, `poller/abrp.py`, `poller/ntfy_push.py`. PRs 05, 08, 12. |
| Diagnostics, exports, setup, and administration | Diagnostics, log and health summaries, exports, update status, setup readiness, account and certificate status | Missed-charge reconstruction, database backup and restore, account link and logout, PIN and password, factory reset, demo mode | `web/diagnostics.py`, `/api/export/*`, `/api/import/database`, `/api/setup/*`, `/api/account/*`, demo routes. PR 12. |
| BetaTester research | Research status and logbook | Logbook entries, consent, encrypted research bundle | `web/research.py`, `/reev`, `/api/research/*`, `/research/consent`. PR 12. |

Honor upstream BEV/REEV, model, account, beta, demo, and provider gates. [Vehicle compatibility layer](../../poller/vendor/leapmotor_cloud/mate_compat.py)

### Domain details

- **Trip metadata and merging.** Omission preserves a field. An explicit null clears it. A Boolean `false` stores One-Pedal off. Validate the existing drive-mode and classification enums and the 200-character limit on purpose and business partner. Apply patches to the owned trip, including the parent of a merged trip. MCP trip merge stays local. Cloud energy conversion is a separate operation. [Trip form and CSV](../../web/main.py) · [Trip metadata storage](../../web/db_reader.py)
- **Pricing.** Rates and bands apply when a charge is first priced. Confirmed costs stay frozen, with one baseline exception that MCP keeps. When Auto Home or the default Home price prices a pending piece of a merged charge, Mate's cascade in `update_charge_type` reprices the group's other pieces too, including confirmed ones. MCP calls the same functions, so the result lists every charge whose cost changed, with the old and new cost. A per-charge correction uses the existing correction rules. Turning on Auto Home can price pending wallbox-measured charges immediately. The tool returns how many charges it priced and the total.
- **CSV import.** Use Mate's parser and matching rules. The CSV text is a tool argument, capped at 1 MB. `import_csv` with `dry_run: true` returns the preview (rows to add, odometers to update, unchanged, rejected) and changes nothing. Without `dry_run`, the same preview is the confirmation summary. Reject rows that match two existing charges equally, or that compete to update the same charge. Commit the valid rows together. [CSV parser](../../web/charge_import.py) · [Charge imports and matching](../../web/db_reader.py)
- **Exports.** `mate_export` returns the file inside the tool result as an embedded resource (`text/csv` or `application/gpx+xml`). There are no download links, so no path other than `/mcp` is ever served. A result larger than the bound PR 01b measures for Grok Bot (2 MB until then) returns `invalid_argument` and asks for a shorter date range. PR 01b checks that Grok Bot can hand an embedded file to the owner. If it cannot, `mate_export` returns the same text as plain text content, under the same bound.
- **Backups.** `mate_admin.backup` writes a gzip database backup to `MATE_MCP_DIR/backups/` on the server and returns its name, size, and time. `list_backups` lists them, and `restore` takes a name from that list. The backup holds Mate's encrypted credentials, so it never leaves the server through MCP. Keep the newest 10 and delete older ones. There is no upload: to restore a file made elsewhere, the owner copies it into `MATE_MCP_DIR/backups/` on the Unraid share.
- **Restart operations.** `restore`, `factory_reset`, and `demo_mode` restart Mate through exit code 42, and Mate's poller performs the factory wipe on its next start. MCP records the operation in `mcp.db` and returns `done` with `restart: true`, the operation ID, and `check_after_seconds`. It sends the result before the restart starts. Afterwards, `mate_admin.operation_status` returns `pending`, `complete`, or `failed`. At every start, MCP records a boot row with its start time in `mcp.db`. An operation is `pending` until a boot newer than the operation exists, so a status answer always comes from the restarted process. Then a reset is `complete` when `factory_reset_pending` is `0` again, and `pending` while the poller has not wiped yet. A restore is `complete` at the first newer boot, and `failed` if `restore_database` raised, which MCP records before any restart. A `demo_mode` switch is `complete` when the new boot's demo state matches the requested one. Both operations delete every pending confirmation and every verified account-membership record, and keep bearer tokens and the audit log. After a reset, `mate_list_vehicles` returns no cars until `account_link` runs.
- **Demo mode.** Demo mode has no cloud and no poller, but every tool works so the owner can test agents against it. Demo cars count as verified for `mate_list_vehicles`. MCP runs every check a real call runs: token, scope, switches, confirmation, input validation, Mate's capability gates, and Mate's own guards. Then, where a real call would reach the car, the cloud, or an account, it applies Mate's demo behavior (the optimistic overlay `run_command` uses in demo) and returns success: `confirmed` for a command, `done` for an admin action, each with `demo: true`. The agent treats that as completed. Record and settings writes really change the demo database. `demo_mode` itself is real, so an agent can leave demo mode. A check that fails in demo fails exactly as it would for real.
- **Cloud-history import.** This is not an operation in Mate. It is two settings, `KEY` and `FROM_KEY` in `cloud_import_policy.py`, which `/api/settings/cloud-import` saves, and the poller's history worker imports on its own. MCP sets them through `update_settings.cloud_import`, which needs confirmation, and reports their values through `mate_get_settings`. [Cloud import policy](../../poller/mate_api_runtime/cloud_import_policy.py) · [History worker](../../poller/mate_api_runtime/history_worker.py)
- **Events.** Return an observation group and common timestamp for changes from the same reading. Keep trip, charge, and command rows separate. Support group, kind, text, and date filters under the scopes. [Events release notes](../releases/v5.10.5.md)

## Phases and pull requests

Target `mcp` and use `feature/<pr-number>-<short-name>`. Land PR 01 before the others. After that, PRs whose dependencies have landed can proceed in parallel.

**Roles.** One **coordinator** agent dispatches the PR agents, gets each PR reviewed, tells the owner when a PR is ready to merge, and is the only one that changes the shared MCP files after PR 01: the catalog entries themselves, the config schema, `mcp/tests/conftest.py` and `mcp/tests/fakes/`, `.github/workflows/`, and the Docker entry. A **PR agent** changes only the files its PR owns in the table below and the Mate symbols assigned to its PR. A PR agent that needs a change anywhere else stops and reports it to the coordinator. The **owner** does the owner setup before PR 01, runs PR 01b, runs the checks marked owner-run, and merges every PR into `mcp` with a merge commit, in the order the coordinator gives. The team, its prompts, and where each record lives are in [TEAM-PROMPTS.md](TEAM-PROMPTS.md). The coordinator opens the PR that adds the owner's PR 01b results as `mcp/PROBE-RESULTS.md`. Its own shared-file changes also go through PRs the owner merges.

| PR | Files it owns besides Mate symbols |
| --- | --- |
| Every PR | Its tool modules `mcp/src/mate_mcp/tools/<tool>.py`, its tests `mcp/tests/test_pr<NN>_*.py`, its rows in `mcp/INVENTORY.md`, the `implemented` flag of its own tools in `catalog.py`, and its own `mcp.db` migrations `mcp/src/mate_mcp/migrations/<NN>_*.sql` |
| 01 | Every shared MCP file, as it creates them, including `auth.py` with a hook list for extra request checks, the migration runner, `results.py`, `fingerprint.py`, `audit.py`, `tokens.py`, `mcp/scripts/check_docs.py`, `mcp/scripts/docker-checks.sh`, and the passive list observer in the native API bridge |
| 06 | `mcp/src/mate_mcp/confirm.py` |
| 09 | `mcp/src/mate_mcp/commands.py` and the `commands` table |
| 11 | The schedule lock and the poller symbols `_apply_charge_schedule` and `_set_charge_limit_preserving` |
| 12 | `mcp/src/mate_mcp/operations.py` |
| 13 | `mcp/src/mate_mcp/cloudflare.py`, registered through the `auth.py` hook list, plus `mcp/README.md`, `mcp/RELEASE-CHECKLIST.md`, `mcp/deploy/`, and `mcp/scripts/update-upstream.sh` |

**Shared Mate symbols.** PR 01's inventory assigns every Mate function or constant under `web/`, `poller/`, and `run.sh` that any PR will change to exactly one owning PR. Read-only use and calls need no assignment. If a PR needs to change a symbol another PR owns, it depends on that PR, and the coordinator updates both dependency tables.

**Open decisions.** When the code and this spec leave a decision open, the PR agent makes the choice that keeps Mate's existing behavior, records it in the PR description, and continues. It stops only for a choice that changes what the owner sees or can do, and reports it to the coordinator, who asks the owner.

### Phase 0. Foundation

[Phase 0 development plan](phases/00-foundation.md)

| PR and branch | Depends on | Work and acceptance |
| --- | --- | --- |
| **01** `feature/01-mcp-foundation` | Baseline | Agent-run, after the owner setup in the [Phase 0 plan](phases/00-foundation.md). Inventory with symbol owners, the tool catalog, `config.toml` schema and both switches, errors and outcomes, fakes and fixtures, `mcp/requirements.txt`, the MCP CI workflow, and the docs checker. Disabled-by-default entry point, Host and Origin checks, rate limits, token command, audit log, and `mate_list_vehicles`. Passive membership and strict local targeting with the browser on another car. Keep the standard launch path working. |
| **01b** Owner-run, no branch | 01 | The owner runs PR 01's image as a separate demo container, points `tailscale serve` at it, connects Grok Bot, and runs `mcp/scripts/probe-grok.md`: discovery, a demo read, the 35-tool listing, the largest result Grok Bot accepts, an embedded file, a dummy secret from Grok Bot's vault, and an elicitation prompt, including whether the bot can answer it alone. PRs 02–06 do not wait for 01b. A 01b result that changes the catalog or the size bound goes to the coordinator before PRs 02–05 merge. |

### Phase 1. Read-only parity

[Phase 1 development plan](phases/01-read-only-parity.md)

| PR and branch | Depends on | Work and acceptance |
| --- | --- | --- |
| **02** `feature/02-overview-vehicle-battery` | 01 | Overview, Vehicle, Cloud link, polling history, live charge and trip, V2L, tyres, battery health, parked drain. Test BEV and REEV, sparse and stale readings, and the browser switching cars during a call. |
| **03** `feature/03-trips-charges-prices` | 01 | Trips, routes, Map, charges, curves, places, and price reads. Preserve merged-record semantics and the difference between unpriced and free. Test IDs from the other car, search with and without `location` and `record_text`, and cursor boundaries. |
| **04** `feature/04-statistics-events-reports` | 01 | Statistics, chart data, Events, Reports, REEV and fuel, Maintenance. Match Mate's numbers at DST and month boundaries and for an incomplete month. |
| **05** `feature/05-integrations-read` | 01 | Navigation lookups, wallbox including the live Home Assistant comparison with the car's charging, schedules, Ready automation, settings and integration status with secrets masked. Test unavailable providers and schedule reads on two cars. |

### Phase 2. Application writes

[Phase 2 development plan](phases/02-application-writes.md)

| PR and branch | Depends on | Work and acceptance |
| --- | --- | --- |
| **06** `feature/06-confirmation` | 01 | Elicitation confirmation, the token fallback, the `[confirm]` overrides, and `mate_get_audit_log`. Test accept, decline, dismiss, and a dropped connection with a fake MCP client, and for tokens: expiry, single use, a changed value, another agent's token, and a revoked agent token. |
| **07** `feature/07-history-maintenance-writes` | 03, 04, 06 | Trip, charge, fuel, and maintenance writes. Test explicit clears, wrong-car IDs, CSV preview and import, and merges and deletes behind confirmation. |
| **08** `feature/08-pricing-configuration` | 03, 05, 06 | Charge prices, charging places, wallbox settings and profiles, and all Settings writes, with secrets write-only. Test that confirmed and manual costs stay unchanged and that secrets never come back. |

### Phase 3. Vehicle and integration actions

[Phase 3 development plan](phases/03-vehicle-and-integration-actions.md)

| PR and branch | Depends on | Work and acceptance |
| --- | --- | --- |
| **09** `feature/09-shared-command-service` | 02, 06 | Explicit-VIN command dispatch, call-local receipts and passive command status. Route the browser handlers through it. Test a VIN that vanishes, the browser switching cars during dispatch, and readback. Use a fake cloud. |
| **10** `feature/10-vehicle-commands` | 09 | Every supported `_COMMANDS` entry and slider action, discovered from the command registry. Test each against model gates, motion, PIN, cooldown, confirmation, demo, and accepted versus confirmed outcomes. |
| **11** `feature/11-schedules-navigation-wallbox` | 05, 08, 09 | Charge limit and schedules, climate schedules, Prepare car, Ready automation, destinations, wallbox current. Test a failed read, a competing MQTT change, overnight and recurring times, and per-step Prepare car Off results. |

### Phase 4. Administration and release

[Phase 4 development plan](phases/04-administration-client-operations.md)

| PR and branch | Depends on | Work and acceptance |
| --- | --- | --- |
| **12** `feature/12-admin-exports-parity` | 05, 07, 08, 10, 11 | Diagnostics, embedded exports, backfills, account, PIN and password, server-side backup and restore, factory reset, demo mode, research. Close every inventory entry. |
| **13** `feature/13-unraid-release` | 12 | Unraid Compose, Tailscale Serve example, image pinning, token procedure, the Cloudflare fallback including Access JWT validation in MCP (shipped off), backup and rollback, and `update-upstream.sh`. Agent-run parts end in a release candidate. The owner runs the three Grok Bot journeys and the update rehearsal. |

Every PR names the inventory entries it closes, the Mate functions it relies on, the behavior it changes, and the commands that reproduce its tests. Every tool needs tests through the authenticated entry point for result shape, behavior, invalid input, scopes, wrong targets, and each side effect.

## Verification and release

- Upstream CI (`.github/workflows/ci.yml`) already runs on every pull request. PR 01 adds `.github/workflows/mcp.yml`, which runs on pull requests to `mcp`: it installs `web/`, `poller/`, and `mcp/` requirements, runs `python -m pytest -q mcp/tests` and `python mcp/scripts/check_docs.py .`, and fails the PR on either. The default pytest collection points at `tests/`, so the explicit MCP invocation is required. [Upstream CI](../../.github/workflows/ci.yml) · [Pytest configuration](../../pytest.ini)
- Use seeded demo data, a temporary database, and a second vehicle fixture. `mcp/tests/conftest.py` imports upstream's `tests/no_internet.py` first, so no test can look up an outside host. PR 01 ships the shared fakes in `mcp/tests/fakes/`: a fake Leapmotor session that replaces `LeapmotorSession`'s API client and returns scripted receipts, a fake Home Assistant client, and a fake geocoder and charger locator. PR agents add scripted cases to these fakes through the coordinator and never write their own. Fake the cloud and integration clients at their boundaries while running real Mate validation and persistence. Cover accepted, confirmed, refused, and timed-out vehicle outcomes. A test against the real car needs the owner's explicit agreement for that car and action. [Vehicle scoping regression](../../tests/test_vehicle_scoping.py) · [Vehicle command attribution](../../tests/test_a_command_goes_to_the_car_you_picked.py) · [Readback regression](../../tests/test_a_command_is_settled_by_the_cars_state.py) · [Prepare car one-shots](../../tests/test_prepare_car_oneshots.py)
- Check the fork image and the untouched upstream startup with disposable volumes: MCP on and off, setup incomplete, demo mode, `/healthz`, missing and revoked tokens, Host and Origin checks, a record edit, and a simulated command.
- Check page parity without a browser. For each read tool, a test first requests the matching Mate page with Starlette's `TestClient`, patching `templates.TemplateResponse` to capture the context the handler passes, and then calls the tool and compares. The page goes first because rendering runs `_ctx()`, which can write (for example `price_default_home_charges`), so both reads see the same rows.
- `mcp/tests/conftest.py` applies upstream's guards from `tests/conftest.py` before anything imports Mate: `tests/no_internet.py`, a temporary `DB_PATH`, and the background sweepers marked as started (see `tests/test_the_suite_runs_no_background_sweeper.py`).
- Docker checks run in CI. `.github/workflows/mcp.yml` has a `docker` job that runs `mcp/scripts/docker-checks.sh`, which PR 01 creates and later PRs extend with their own cases. GitHub-hosted runners have Docker, so these checks are agent-run.
- Owner-run: three journeys with Grok Bot. List vehicles and read status, query a month of history, and run a simulated command that needs confirmation through its elicitation prompt. Record the Grok Bot version and date, the SDK and protocol revision, and the route.

Every acceptance check in the phase plans is agent-run unless it says owner-run. PR 01 records the MCP protocol revision the pinned SDK advertises, and PR 01b records the transport behavior Grok Bot actually uses. The spec does not assume a revision in advance. Grok Bot's developer mode shows MCP logs, which helps when a call fails.

### Unraid deployment

Ship an example configuration for the existing `/data` mount, the MCP state under `/data/mcp/`, the Tailscale Serve configuration that publishes only `/mcp`, and a disabled example `cloudflared` configuration for the fallback route. Keep tokens out of the image and repository. The two switches are `enabled` and `control_enabled` in `config.toml`, defined in PR 01. With control off, `control` and `admin` tools return `forbidden` and reads and edits keep working. Saved vehicle schedules and Ready rules keep running when either switch is off or an agent token is revoked. Agents can list locally available rules and remove them once control is on again.

Before deploying a new image, take a backup of `/data` and record the running image digest. Pin the fork image by digest in Unraid and turn off automatic updates for the container. Start with a read-only token, confirm the private route and vehicle targeting, then issue tokens with `edit` and `control`. To roll back, start the previous digest. If an upstream schema migration ran, restore the matching backup first.

## Upstream maintenance

| Branch | Purpose |
| --- | --- |
| `main` | Exact mirror of upstream `main`. Only fast-forwarded from upstream. |
| `mcp` | The fork. Feature and update branches merge here. |
| `feature/*` | Development branches from `mcp`. |
| `upstream/<version>` | Monthly update branches from `mcp`. |

Turn off the inherited release, image publishing, and add-on sync workflows in the fork's repository settings. Publish the fork image under its own name. [Inherited image workflow](../../.github/workflows/docker-publish.yml)

### Monthly update

Run `mcp/scripts/update-upstream.sh <tag>` once a month. It:

1. Fetches upstream, fast-forwards `main`, and stops if `main` diverged.
2. Creates `upstream/<tag>` from `mcp` and merges the release tag with a merge commit.
3. Stops on a conflict and prints the conflicting paths.
4. Runs upstream pytest, `python -m pytest -q mcp/tests`, and the Docker build.

The maintainer resolves any conflicts, reviews the Mate functions listed in the adapter dependency inventory for changed signatures or behavior, updates `mcp/INVENTORY.md` for new routes and commands, and merges the branch into `mcp`. Deploy with the Unraid procedure above.

### Adapter dependency inventory

For each Mate internal function MCP uses, record in `mcp/INVENTORY.md` the module and symbol, expected input and result, target scoping, threading assumptions, whether it writes or calls a provider, and the test that proves the contract. For example, `db_reader.get_trip_track` needs explicit row ownership, `db_reader.vehicle_scope` requires synchronous scoping, and command dispatch must keep the original VIN through verification.

## Release completion

The release is complete when every inventory operation has a tested disposition, the three journeys pass with the first client through the real Docker entry, and the monthly update script has run once against a real upstream release. Production deployment is the owner's decision after those checks.
