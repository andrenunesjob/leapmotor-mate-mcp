# Phase 0. Foundation

The owner does a short setup first, then PR 01 is agent-run and lands before any other PR starts. It gives every later PR one contract for tool registration, configuration, results, token checks, vehicle targeting, fakes, and CI. PR 01b is owner-run setup against the live network and Grok Bot. PRs 02–06 start when PR 01 merges and do not wait for 01b. Use the baseline in the [development specification](../DEVELOPMENT-SPEC.md#objective-and-baseline). Record the actual fork base SHA and reconcile it with that baseline.

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 01 | `feature/01-mcp-foundation` | Baseline | Catalog, config schema, errors and outcomes, inventory with symbol owners, fakes, CI, entry point, and token command for PRs 02–06 |
| 01b | Owner-run, no branch | 01 | Live route, Grok Bot connection, and measured client limits for the coordinator |

## Owner setup before PR 01

- [ ] In the fork's GitHub settings, enable Actions, and turn off the inherited release, image publishing, and add-on sync workflows. PR 01's CI workflow needs Actions to run.

## PR 01. Contracts, entry point, and CI

- [ ] Register the [tool catalog](../DEVELOPMENT-SPEC.md#tool-catalog) in `mcp/src/mate_mcp/catalog.py`: the 35 tools, their actions, scopes, annotations, owning PR, operation IDs, and default confirmation rules. Only `mate_list_vehicles` is live. Discovery lists a tool once its owning PR sets the tool's `implemented` flag, the one line of `catalog.py` a PR agent may change.
- [ ] Implement the [errors and outcomes](../DEVELOPMENT-SPEC.md#errors-and-outcomes) as enums in `mcp/src/mate_mcp/results.py`, with one helper that maps a Mate command receipt to an outcome, including the bridge's `unconfirmed` and the vendored `unknown`. A test lists every receipt value `command_client.py`, `api_v2_bridge.py`, and `b10_commands.py` can return and checks each one maps. Every later PR returns results only through these.
- [ ] Implement `MATE_MCP_DIR`, `config.toml` loading with reload on change, validation, and both switches from [MCP configuration](../DEVELOPMENT-SPEC.md#mcp-configuration). Ship `mcp/config.example.toml`. A missing or invalid file keeps `/mcp` closed and Mate running.
- [ ] Write `mcp/INVENTORY.md`: every route, form action, command and MQTT registry entry, feature gate, poller rule, and documented feature, each with an operation ID from the catalog or a disposition, and an owning PR. Group rendering-only routes and aliases. Assign every Mate function that a later PR will change to exactly one owning PR. Add the adapter dependency inventory to the same file.
- [ ] Own the Docker entry, `mcp/requirements.txt` with the pinned SDK, the lifespan, and the MCP test command. Reuse Mate's web process. Keep the standard Docker, desktop, and add-on startup paths working without the MCP SDK. Trace normal startup, demo startup, the exit-code-42 relaunch, health checks, and shutdown through `run.sh` before changing it. Keep MCP dependencies out of `web/requirements.txt`. Run `python -m pip check` inside the image. Add a startup check that `import mcp` resolves to the SDK, not to the `mcp/` directory. [Launcher](../../../run.sh) · [Docker image](../../../Dockerfile) · [Web dependencies](../../../web/requirements.txt)
- [ ] Dispatch the exact `/mcp` path to the MCP app. Authenticate discovery and invocation. Keep browser setup, login, health, and page routes on their normal path. Check Host and supplied Origin against `allowed_hosts`. Apply the `[limits]` rate limit per token. Answer a missing, unknown, expired, or revoked token with HTTP 401, and audit it with the source address taken from `trusted_proxies` as the spec describes. [Web routes](../../../web/main.py) · [Web security](../../../web/security.py)
- [ ] Add `python -m mate_mcp.tokens` with `create`, `list`, `rotate`, and `revoke`, plus an `--elicitation-only` flag. Store digests, scopes, agent name, and optional expiry. Print the secret once on `create` and `rotate`. Check expiry and revocation on every call. Write the audit log table and the helper every later PR uses to add a row. Ship the `mcp.db` migration runner, which applies `mcp/src/mate_mcp/migrations/<NN>_*.sql` in order, and the `auth.py` hook list that PR 13 uses.
- [ ] List only cars on the current account binding. Historical vehicle rows can survive logout, and the web session can reuse its last vehicle list. Record verified membership per account and replace it when a successful refresh omits a VIN. Keep cached reads available during outages for previously verified cars on the same account, with the last verification time. For a fresh cloud read, verify current membership under the session lock. A missing VIN returns `not_found` before any cloud call. [Vehicle storage](../../../web/db_reader.py) · [Cloud session](../../../web/command_client.py) · [Provider vehicle list](../../../poller/mate_api_runtime/api_v2_bridge.py)
- [ ] Ship `mcp/tests/conftest.py`, which applies upstream's guards from `tests/conftest.py` before anything imports Mate (`tests/no_internet.py`, a temporary `DB_PATH`, and the background sweepers marked as started), a two-car demo fixture with a car from a previous account, and the fakes in `mcp/tests/fakes/`: a fake Leapmotor API client with scripted receipts (`confirmed`, `accepted`, `accepted_untracked`, `unconfirmed`, `unknown`, `rejected`, no receipt, raise), a fake Home Assistant client, and a fake geocoder and charger locator. Add an MCP test client helper that calls tools through the real `/mcp` entry with a token, including a mode that answers elicitation requests.
- [ ] Add `.github/workflows/mcp.yml` for pull requests to `mcp` with two jobs: `test` runs `python -m pytest -q mcp/tests` and `python mcp/scripts/check_docs.py .`, and `docker` runs `mcp/scripts/docker-checks.sh`, which builds the untouched upstream image and the fork image and runs the Docker checks below. Later PRs add their Docker cases to that script.
- [ ] Add `mcp/src/mate_mcp/fingerprint.py` with `fingerprint()` as defined in the [tool catalog](../DEVELOPMENT-SPEC.md#tool-catalog), and the strict-VIN read helper in `web/command_client.py` described in [Tool and adapter contracts](../DEVELOPMENT-SPEC.md#tool-and-adapter-contracts). Prove the helper with the strict VIN check below.
- [ ] Implement the [demo mode](../DEVELOPMENT-SPEC.md#domain-details) rule's shared part: demo cars count as verified for `mate_list_vehicles`, and `results.py` has the one helper every PR uses to return demo success (`confirmed` or `done` with `demo: true`) after all checks pass.
- [ ] Implement `probe = true` as defined in [MCP configuration](../DEVELOPMENT-SPEC.md#mcp-configuration): 35 dummy tools, four of which (`probe_size`, `probe_export`, `probe_secret`, `probe_confirm`) do something. Write `mcp/scripts/probe-grok.md`, the owner's step-by-step checklist for PR 01b, including the exact `docker run`, token, `config.toml`, and `tailscale serve` commands.

### Verification

All checks are agent-run.

| Check | Fixture or command | Pass condition |
| --- | --- | --- |
| Shared contract | `python -m pytest -q mcp/tests` with the two-car fixture | Listing shows only current-account cars with opaque IDs. Wrong target, expired, rotated, and revoked tokens, a wrong Host, and an over-limit token fail before any adapter runs. |
| Strict VIN | Run the native climate schedule reader against the fake cloud with Mate's browser on car A and the MCP request for car B. Repeat after B disappears, and during a provider outage. | The fake receives a schedule read only for B. A missing B returns `not_found` and no read against either car. A valid empty schedule stays distinct from an unavailable or refused one. During an outage, local reads for B still work and report the verification time. |
| Config | Start with no file, an invalid file, `enabled = false`, and a valid file, then edit the file while running | `/mcp` is closed in the first three cases and Mate serves its pages. An edit applies without a restart. |
| Catalog and docs | `python mcp/scripts/check_docs.py .` and a test that compares `catalog.py` with the spec's catalog table | Both pass. Removing a tool from either side fails the test. |
| Docker and browser | Build the untouched upstream image and the fork image with separate disposable volumes. Exercise setup incomplete, login, `/healthz`, demo, MCP off and on, MCP on in demo mode with a persistent `MATE_MCP_DIR`, and shutdown. | Both start and keep Mate's browser journeys. The SDK lifespan starts and stops once. Rejected MCP requests make zero provider calls. |

## PR 01b. Live route and Grok Bot (owner-run)

Follow `mcp/scripts/probe-grok.md` from PR 01. The production Mate container on port `4000` stays untouched. Build the image from `mcp` after PR 01 merges and run it as a second container, for example `mate-mcp-probe`, with `MATE_DEMO=1`, host port `4001`, and its own volume, so its `/data/mcp/` keeps the probe `config.toml` (`enabled = true`, `probe = true`, the MagicDNS name in `allowed_hosts`) and the token. Remove the container after the probe.

- [ ] Set up the [Tailscale route](../DEVELOPMENT-SPEC.md#main-route-tailscale) on the free plan: `tailscale serve --bg --https=443 --set-path=/mcp http://127.0.0.1:4001/mcp` for the probe container. PR 13's release moves it to `4000`. Leave the tailnet policy as it is. If the Tailscale route cannot work, stop and decide on the [Cloudflare Tunnel fallback](../DEVELOPMENT-SPEC.md#fallback-route-cloudflare-tunnel).
- [ ] Create a token with `docker exec mate-mcp-probe python -m mate_mcp.tokens create`, add the "Remote HTTPS" connector in Grok Bot, and run discovery. Record which forwarded-address header `tailscale serve` sets, from the audit row of a request with a wrong token.
- [ ] Record how many of the 35 probe tools Grok Bot lists and can call, and the largest result `probe_size` can return to it.
- [ ] Call `probe_confirm`. Record whether the prompt reaches the owner, and whether the bot can answer it alone, for example from a scheduled task.
- [ ] Call `probe_export` and record whether Grok Bot hands the embedded CSV to the owner.
- [ ] Store a dummy secret in Grok Bot's vault or a secure secret card and record whether Grok Bot can pass it to `probe_secret` without the value appearing in the chat.
- [ ] Set `probe = false`, restart the container, and run discovery and `mate_list_vehicles` against the demo data.
- [ ] Give the results to the coordinator, who opens a PR adding them as `mcp/PROBE-RESULTS.md` for the owner to merge. If Grok Bot lists fewer than 35 tools or accepts less than 2 MB, the coordinator updates the catalog or the size bound in the spec before PRs 02–05 merge.

### Verification

| Check | How | Pass condition |
| --- | --- | --- |
| Network | From Grok Bot and from the owner's phone | Grok Bot reaches `https://<unraid MagicDNS name>/mcp`. Another path on 443 returns 404. The phone still reaches Mate on `4000`. A request from outside the tailnet fails. |
| Client | Grok Bot against demo data | Discovery and `mate_list_vehicles` succeed. The record lists Grok Bot version, route, SDK pin, protocol revision, tool-count result, size bound, and elicitation result. |

## Exit gate

PR 01 records the base SHA and lands every shared contract above with CI green. PRs 02–06 can start. PRs 02–05 do not merge until `mcp/PROBE-RESULTS.md` and any catalog or size-bound change it causes have merged.
