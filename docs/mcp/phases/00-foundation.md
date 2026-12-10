# Phase 0. Foundation

PR 01 is agent-run and lands before any other PR starts. It gives every later PR one contract for tool registration, configuration, results, token checks, vehicle targeting, fakes, and CI. PR 01b is owner-run setup against the live network and Grok Bot. PRs 02–06 start when PR 01 merges and do not wait for 01b. Use the baseline in the [development specification](../DEVELOPMENT-SPEC.md#objective-and-baseline). Record the actual fork base SHA and reconcile it with that baseline.

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 01 | `feature/01-mcp-foundation` | Baseline | Catalog, config schema, errors and outcomes, inventory with symbol owners, fakes, CI, entry point, and token command for PRs 02–06 |
| 01b | Owner-run, no branch | 01 | Live route, Grok Bot connection, and measured client limits for the coordinator |

## PR 01. Contracts, entry point, and CI

- [ ] Register the [tool catalog](../DEVELOPMENT-SPEC.md#tool-catalog) in `mcp/src/mate_mcp/catalog.py`: the 35 tools, their actions, scopes, annotations, owning PR, operation IDs, and default confirmation rules. Only `mate_list_vehicles` is live. Discovery lists a tool once its owning PR marks it implemented.
- [ ] Implement the [errors and outcomes](../DEVELOPMENT-SPEC.md#errors-and-outcomes) as enums in `mcp/src/mate_mcp/results.py`, with one helper that maps a Mate command receipt to an outcome. Every later PR returns results only through these.
- [ ] Implement `MATE_MCP_DIR`, `config.toml` loading with reload on change, validation, and both switches from [MCP configuration](../DEVELOPMENT-SPEC.md#mcp-configuration). Ship `mcp/config.example.toml`. A missing or invalid file keeps `/mcp` closed and Mate running.
- [ ] Write `mcp/INVENTORY.md`: every route, form action, command and MQTT registry entry, feature gate, poller rule, and documented feature, each with an operation ID from the catalog or a disposition, and an owning PR. Group rendering-only routes and aliases. Assign every Mate function that a later PR will change to exactly one owning PR. Add the adapter dependency inventory to the same file.
- [ ] Own the Docker entry, `mcp/requirements.txt` with the pinned SDK, the lifespan, and the MCP test command. Reuse Mate's web process. Keep the standard Docker, desktop, and add-on startup paths working without the MCP SDK. Trace normal startup, demo startup, the exit-code-42 relaunch, health checks, and shutdown through `run.sh` before changing it. Keep MCP dependencies out of `web/requirements.txt`. Run `python -m pip check` inside the image. Add a startup check that `import mcp` resolves to the SDK, not to the `mcp/` directory. [Launcher](../../../run.sh) · [Docker image](../../../Dockerfile) · [Web dependencies](../../../web/requirements.txt)
- [ ] Dispatch the exact `/mcp` path to the MCP app. Authenticate discovery and invocation. Keep browser setup, login, health, and page routes on their normal path. Check Host and supplied Origin against `allowed_hosts`. Apply the `[limits]` rate limits and authentication-failure blocking. [Web routes](../../../web/main.py) · [Web security](../../../web/security.py)
- [ ] Add `python -m mate_mcp.tokens` with `create`, `list`, `rotate`, and `revoke`, plus an `--elicitation-only` flag. Store digests, scopes, agent name, and optional expiry. Print the secret once on `create` and `rotate`. Check expiry and revocation on every call. Write the audit log table and the helper every later PR uses to add a row.
- [ ] List only cars on the current account binding. Historical vehicle rows can survive logout, and the web session can reuse its last vehicle list. Record verified membership per account and replace it when a successful refresh omits a VIN. Keep cached reads available during outages for previously verified cars on the same account, with the last verification time. For a fresh cloud read, verify current membership under the session lock. A missing VIN returns `not_found` before any cloud call. [Vehicle storage](../../../web/db_reader.py) · [Cloud session](../../../web/command_client.py) · [Provider vehicle list](../../../poller/mate_api_runtime/api_v2_bridge.py)
- [ ] Ship `mcp/tests/conftest.py`, which imports `tests/no_internet.py` first, a two-car demo fixture with a car from a previous account, and the fakes in `mcp/tests/fakes/`: a fake Leapmotor API client with scripted receipts (`confirmed`, `accepted`, `accepted_untracked`, `rejected`, no receipt, raise), a fake Home Assistant client, and a fake geocoder and charger locator. Add an MCP test client helper that calls tools through the real `/mcp` entry with a token, including a mode that answers elicitation requests.
- [ ] Add `.github/workflows/mcp.yml` for pull requests to `mcp`, running `python -m pytest -q mcp/tests` and `python mcp/scripts/check_docs.py .`.
- [ ] Write `mcp/scripts/probe-grok.md`, the owner's checklist for PR 01b, and a probe mode in config that registers 35 dummy tools with full schemas one tool that returns a result of a requested size, one that returns an embedded CSV, and one that takes a secret argument and returns only its length.

### Verification

All checks are agent-run.

| Check | Fixture or command | Pass condition |
| --- | --- | --- |
| Shared contract | `python -m pytest -q mcp/tests` with the two-car fixture | Listing shows only current-account cars with opaque IDs. Wrong target, expired, rotated, and revoked tokens, a wrong Host, and an over-limit token fail before any adapter runs. |
| Strict VIN | Run the native climate schedule reader against the fake cloud with Mate's browser on car A and the MCP request for car B. Repeat after B disappears, and during a provider outage. | The fake receives a schedule read only for B. A missing B returns `not_found` and no read against either car. A valid empty schedule stays distinct from an unavailable or refused one. During an outage, local reads for B still work and report the verification time. |
| Config | Start with no file, an invalid file, `enabled = false`, and a valid file, then edit the file while running | `/mcp` is closed in the first three cases and Mate serves its pages. An edit applies without a restart. |
| Catalog and docs | `python mcp/scripts/check_docs.py .` and a test that compares `catalog.py` with the spec's catalog table | Both pass. Removing a tool from either side fails the test. |
| Docker and browser | Build the untouched upstream image and the fork image with separate disposable volumes. Exercise setup incomplete, login, `/healthz`, demo, MCP off and on, and shutdown. | Both start and keep Mate's browser journeys. The SDK lifespan starts and stops once. Rejected MCP requests make zero provider calls. |

## PR 01b. Live route and Grok Bot (owner-run)

Follow `mcp/scripts/probe-grok.md` from PR 01, on the release candidate image with demo data.

- [ ] Export the current tailnet policy. Apply the [Tailscale route](../DEVELOPMENT-SPEC.md#main-route-tailscale): `tailscale serve` publishing only `/mcp`, and the access rule limiting the Grok Bot device to `unraid:443`. Use the `custom:grokbot` posture attribute if the plan has it, otherwise the tag. Record which one was used. If the Tailscale route cannot work, stop and decide on the [Cloudflare Tunnel fallback](../DEVELOPMENT-SPEC.md#fallback-route-cloudflare-tunnel).
- [ ] Enable GitHub Actions on the fork, and turn off the inherited release, image publishing, and add-on sync workflows.
- [ ] Create a token, add the "Remote HTTPS" connector in Grok Bot, and run discovery and `mate_list_vehicles`.
- [ ] In probe mode, record how many of the 35 dummy tools Grok Bot lists and can call, and the largest result size it accepts.
- [ ] Trigger a test elicitation. Record whether the prompt reaches the owner, and whether the bot can answer it alone, for example from a scheduled task.
- [ ] Call the probe export tool and record whether Grok Bot hands the embedded CSV to the owner.
- [ ] Store a dummy secret in Grok Bot's vault or a secure secret card and record whether Grok Bot can pass it to the probe's secret argument without the value appearing in the chat.
- [ ] Give the results to the coordinator. If Grok Bot lists fewer than 35 tools or accepts less than 2 MB, the coordinator updates the catalog or the size bound in the spec before PRs 02–05 merge.

### Verification

| Check | How | Pass condition |
| --- | --- | --- |
| Network | From the Grok Bot device and from the owner's phone | Grok Bot reaches `/mcp` and nothing else: not port `4000`, not another path on 443, not another tailnet host. The phone still reaches Mate on `4000`. A request from outside the tailnet fails. |
| Client | Grok Bot against demo data | Discovery and `mate_list_vehicles` succeed. The record lists Grok Bot version, route, SDK pin, protocol revision, tool-count result, size bound, and elicitation result. |

## Exit gate

PR 01 records the base SHA and lands every shared contract above with CI green. PRs 02–06 can start. PR 01b's results are recorded in the spec before PRs 02–05 merge.
