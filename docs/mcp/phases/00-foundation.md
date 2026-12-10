# Phase 0. Foundation

Land PR 01 before any other PR starts. The foundation gives every later PR one contract for tool registration, token checks, vehicle targeting, and testing through the Docker entry point. Use the baseline in the [development specification](../DEVELOPMENT-SPEC.md#objective-and-baseline). Record the actual fork base SHA and reconcile it with that baseline.

| Landing order | Branch | Start from | Handoff |
| --- | --- | --- | --- |
| 01 | `feature/01-mcp-foundation` | `mcp` at the recorded base | Inventory checklist, tool and adapter contracts, fixtures, the private entry point, and the token command for PRs 02–06 |

## PR 01. Private entry point and shared contracts

- [ ] Own the tool registry, request context, field projection by scope, strict vehicle resolver, audit log, and demo fixtures under `mcp/`. Keep the live tool catalog to `mate_list_vehicles`. Freeze the representative schemas in the main spec. Record the module and signature of each shared operation so later PRs import the same interface.
- [ ] Write `mcp/INVENTORY.md`: every route, form action, command and MQTT registry entry, feature gate, poller rule, and documented feature, each with a disposition and owning PR. Group rendering-only routes and aliases. Add the adapter dependency inventory to the same file.
- [ ] Own the Docker entry, dependencies, lifespan, and MCP test command. Reuse Mate's web process. Keep the standard Docker, desktop, and add-on startup paths working without the MCP SDK. Trace normal startup, demo startup, the exit-code-42 relaunch, health checks, and shutdown through `run.sh` before changing it. Keep MCP dependency choices in the fork image if the SDK conflicts with an upstream pin (FastAPI 0.162.2, Starlette 1.x). Run `python -m pip check` inside the image. Add a startup check that `import mcp` resolves to the SDK, not to the `mcp/` directory. [Launcher](../../../run.sh) · [Docker image](../../../Dockerfile) · [Web dependencies](../../../web/requirements.txt)
- [ ] Dispatch the exact `/mcp` path to the MCP app. Authenticate discovery and invocation. Keep browser setup, login, health, and page routes on their normal path. With MCP off or unconfigured, close `/mcp` and still start Mate. Verify Host, supplied Origin, and the trusted proxy boundary. [Web routes](../../../web/main.py) · [Web security](../../../web/security.py)
- [ ] Add `python -m mate_mcp.tokens` with `create`, `list`, `rotate`, and `revoke`. Store digests, scopes, agent name, and optional expiry. Print the secret once on `create` and `rotate`. Check expiry and revocation on every call.
- [ ] List only cars on the current account binding. Historical vehicle rows can survive logout, and the web session can reuse its last vehicle list. Record verified membership per account and replace it when a successful refresh omits a VIN. Keep cached reads available during outages for previously verified cars on the same account, with the last verification time. For a fresh cloud read, verify current membership under the session lock. A missing VIN returns a typed error before any cloud call. [Vehicle storage](../../../web/db_reader.py) · [Cloud session](../../../web/command_client.py) · [Provider vehicle list](../../../poller/mate_api_runtime/api_v2_bridge.py)
- [ ] Set up the Grok Bot route from the [main spec](../DEVELOPMENT-SPEC.md#network-and-tokens): Unraid on the tailnet, `tailscale serve` publishing only `/mcp`, the Grok Bot device allowed by a tailnet access rule, and a "Remote HTTPS" connector with the bearer token in a custom header. First confirm that the owner's Tailscale plan supports custom node attributes. If it does not, stop and ask the owner about the public egress-IP fallback.
- [ ] Run discovery and a demo read from Grok Bot. Record the Grok Bot version and date, the SDK pin, and the protocol revision the SDK advertises. Register a catalog of about 15 dummy tools with full schemas and check that Grok Bot lists and calls all of them, to find any tool-count, name, or size limit before later PRs depend on it. Check that the pinned SDK can send `elicitation/create` during a tool call over Streamable HTTP and that Grok Bot shows the prompt.

### Verification

| Check | Fixture or command | Pass condition |
| --- | --- | --- |
| Shared contract | `python -m pytest -q mcp/tests` with demo and two-car fixtures, including a car from a previous account | Listing shows only current-account cars with opaque IDs. Wrong target, expired, rotated, and revoked tokens, and requests from outside the private ingress, fail before any adapter runs. |
| Strict VIN | Run the native climate schedule reader against a fake cloud with Mate's browser on car A and the MCP request for car B. Repeat after B disappears, and during a provider outage. | The fake receives a schedule read only for B. A missing B returns a typed error and no read against either car. A valid empty schedule stays distinct from an unavailable or refused one. During an outage, local reads for B still work and report the verification time. |
| Docker and browser | Build the untouched upstream image and the fork image with separate disposable volumes. Exercise setup incomplete, login, `/healthz`, demo, MCP off and on, private TLS, and shutdown. | Both start and keep Mate's browser journeys. The SDK lifespan starts and stops once. Rejected MCP requests make zero provider calls. No test contacts live services. |
| Grok Bot | Grok Bot over the Tailscale route, against demo data | Discovery and `mate_list_vehicles` succeed. A request from outside the tailnet and a request to port `4000` over the tailnet both fail. The dummy catalog is fully listed and callable. A test elicitation prompt reaches the owner. The record lists Grok Bot version, route, SDK pin, and protocol revision. |

## Exit gate

PR 01 records the base SHA, shared contracts, inventory, fixtures, and the first client's connection. Later PRs can run the common suite and use the strict resolver.
