# Finish the Mate MCP implementation

This plan takes the fork from vehicle discovery to the first Grok Bot release on Unraid. It records the 2026-12-12 review of the remote `mcp` branch at `6ec2a79`. Numbers below are [specification work items](DEVELOPMENT-SPEC.md#phases-and-pull-requests). GitHub PR #3 delivered **01**, not 03.

## Implementation update

As of 13 December 2026 the local integration branch has 17 registered tools. The owner still needs to merge the reviewed branches into `mcp`. The table below separates implementation from release readiness.

| Work item | Review | What remains |
| --- | --- | --- |
| C1 | [Dispatch #11](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/11) | Confirm the shared hooks in CI before landing dependent PRs. |
| Passive reads | [Membership #14](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/14) | Review the fork-only observer. A new installation waits for Mate’s next complete native account response. A removed car can remain visible until the next successful snapshot. |
| 02 | [Overview #15](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/15) | Verify display parity. Pictures are unavailable without an attributable local image. |
| 03 | [History #12](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/12) | Review history and pricing parity on the passive foundation. |
| 04 | [Statistics #16](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/16) | Expand chart parameters and event search parity. Compare incomplete periods. Keep unsupported comparisons unavailable. |
| 05 | [Integrations #17](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/17) | Review the four implemented tools and their provider boundaries. The meter is shared. Vehicle comparisons require a verified ID. Climate and Prepare car lists remain unavailable without complete local evidence. |
| 06 | [Confirmation #13](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/13) | Review elicitation, token races and admin audit paging. Real write handlers belong to later phases. |

All Leapmotor reads use existing Mate data. The owner approved retaining complete native membership evidence in MCP storage. The fork makes no additional request to populate it. The catalog reserves refresh and boost outside dispatch, leaving 34 possible tools and 208 eligible operation IDs. Client probe 01b remains a merge prerequisite for 02–05. The owner runs it on an isolated demo installation.

The integrated Linux suite passed 258 tests at `129f813`. Focused native runs passed 55 browser, polling, session and MQTT tests plus 144 statistics, fuel, maintenance and integration tests with two skips. CI, independent review and the client probe remain separate.

## Original baseline audit

| State | Evidence | Consequence |
| --- | --- | --- |
| 01 merged | [Foundation](phases/00-foundation.md), [inventory](../../mcp/INVENTORY.md), [workflow](../../.github/workflows/mcp.yml) and [PR #3](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/3) | Includes the Docker entry, authenticated transport, config, tokens, audit storage, membership, strict VIN read, results, fakes, probe and tests. Verify historical CI and repository settings separately. |
| 01b unverified | [Probe instructions](../../mcp/scripts/probe-grok.md) exist. No tracked `mcp/PROBE-RESULTS.md` on any reviewed branch. | No evidence yet of client limits, human confirmation or a working live route. |
| 03 partial | `feature/03-trips-charges-prices` at `c56f6ad` adds three adapters, five test modules and changes to `web/db_reader.py` and `web/trip_energy.py`. | Its transport fixture installs handlers in `test_pr03_transport.py:25`. Production discovery and dispatch are missing. |
| 06 partial | `feature/06-confirmation` at `d1bfd61` adds confirmation, migration 06, audit reads and four test modules. | `confirm.py:186–187` consumes fields supplied by the branch's wire test (test_pr06_wire.py) through a patched server. Normal sessions and exchanges lack them. Audit discovery is missing. |
| 02, 04, 05, 07–13 outstanding | No corresponding implementation branches or merged adapters found in the fork. | Existing Mate functionality and inventory assignments give the starting points for each PR. |

At the original audit, both partial branches started at `6ec2a79`. Neither had an open GitHub PR at review. Check for newer commits before resuming. Preserve both sets of inventory edits.

The [catalog](../../mcp/src/mate_mcp/catalog.py) matches the [spec table](DEVELOPMENT-SPEC.md#tool-catalog) for all 35 names, owners, base scopes and ordered actions. It generates 210 operation IDs. Only `mate_list_vehicles` is enabled. The other 34 tools cover 209 operations. These counts describe the interface, not engineering effort. The 35 dummy tools in probe mode do not count as features.

## Landing order and responsibilities

| Work | Requires merged | May proceed alongside |
| --- | --- | --- |
| C1, 01b, mirror investigation | 01 | Each other and development of 02–06 |
| 06 | 01 and C1 for real transport | 01b and reads |
| 02, 03, 04, 05 | 01, C1 and the 01b record plus resulting changes | Each other |
| 07 | 03, 04, 06 | 08, 09 |
| 08 | 03, 05, 06 | 07, 09 |
| 09 | 02, 06 | 07, 08 |
| 10 | 09 | 11 |
| 11 | 05, 08, 09 | 10 |
| 12 | 05, 07, 08, 10, 11 | Release preparation |
| 13 | 12 | Resolve mirror before the real update rehearsal |
| Owner release checks | 13 and working upstream mirror | Production remains a separate owner decision |

C1 is a coordinator PR under the [team rules](TEAM-PROMPTS.md). Keep the numbered dependencies intact. Use a separate worktree from current `mcp` per PR. Only the coordinator edits shared infrastructure. Each numbered implementation owns its catalog activation flags, corresponding modules under `mcp/src/mate_mcp/tools/`, tests under `mcp/tests/`, inventory rows and assigned Mate symbols. Check ownership before editing, especially the new history arguments in 03. Assign uncovered symbols through the coordinator.

### C1. Make the next tool reachable

- [ ] In `mcp/src/mate_mcp/server.py` replace the single-tool branches at lines 67–103 with one registry for discovery and invocation. Bind each implemented catalog name to its definition and handler. Reject missing handlers, duplicate names and unknown actions. Keep probes isolated. Check per-operation scopes, switches, schemas and availability on invocation.
- [ ] Keep capability declarations on the admission session and cancellation state on each exchange in `mcp/src/mate_mcp/admission.py`. Let 06 own the confirmation decision and single-use transaction. Coordinate the interface with 06 so C1 runs before `confirm.py` exists. Mate retains data, credentials, sessions and business rules. Keep each vehicle scope in one synchronous worker.
- [ ] Replace the one-tool expectations in `test_pr01_contracts.py:32`, `test_pr01_transport.py:105`, `test_pr01_socket.py:277` and `mcp/scripts/image-check-client.py:148` with exact expected sets for the fixture. Verify disabled tools cannot be called. Keep a separate 35-probe assertion.
- [ ] Exercise a second fixture tool over authenticated HTTP and a real socket. Confirm revocation, bad input, cancellation and an ordinary browser request still work. Require 03 and 06 to repeat this with their real adapters and no replacement server methods.

### 01b. Establish client limits

- [ ] Owner runs the pinned foundation image on disposable demo data at 4001. Check the Tailscale path, sibling denial, outside access denial, phone access to Mate on 4000, forwarded header, bearer failures, demo discovery and restart.
- [ ] Record version, date, transport, protocol, callable count, payload sizes, file delivery, dummy vault input and whether scheduled runs can accept prompts. A successful 2,000,000-byte probe establishes a lower bound. Keep secrets and addresses out of the report.
- [ ] Coordinator lands `mcp/PROBE-RESULTS.md` and any required catalog consolidation or smaller bound before 02–05 merge. Rebase affected work. Document text export fallback and secret handling. Treat autonomous approval as unproven human consent. If the probe route was removed, recreate only the release route at cutover.

### Mirror and workflow readiness

- [ ] Confirm Actions is enabled, inherited publishing and sync workflows are disabled, and both foundation jobs passed. Check the original PR review record.
- [ ] Upstream `main` was `291aab1`. Fork `main` was `5c6bc02`, 11 commits ahead, including MCP planning files and a README change. A fast-forward cannot restore the required mirror. Preserve the fork history and have the owner decide how to restore the mirror under branch protection. Never automate a reset or force-push. Verify equal tips and a clean update rehearsal. Feature work can continue on `mcp`.

## Implementation checklist

Each row gives the acceptance scenario for that PR. Run it through the real entry with synthetic providers, alongside the detailed tests in the linked phase. Record the observed result before closing the row.

### [Phase 1. Read-only parity](phases/01-read-only-parity.md)

- [ ] **02 · 3 tools, 16 operations.** Implement overview, vehicle and battery. Compare BEV and REEV pages while switching the browser picker. A repeated frame stays old, signals use the stored frame for the requested VIN and unverified images remain unavailable.
- [ ] **03 · 3 tools, 16 operations.** Verify production dispatch on the history branch. Compare trips, charges, maps and tariff coverage with native pages. Check tied timestamps, foreign merged records, hidden text and location in filters, totals and cursors. Run native energy and billing regressions with default arguments.
- [ ] **04 · 5 tools, 20 operations.** Implement statistics, reports, events, fuel and maintenance. Compare grouped observations and totals across DST and incomplete months. Reject refresh inputs and preserve sample windows and source labels.
- [x] **05 · 4 tools, 17 operations.** PR #17 implements schedule, navigation, wallbox and settings reads. The Phase 05 tests cover passive snapshots, masked credentials, provider inputs, location denial, partial outages and local history. Independent review and the 01b client probe remain merge requirements.

### [Phase 2. Confirmation and edits](phases/02-application-writes.md)

- [ ] **06 · 1 tool, 1 operation plus confirmation.** Verify the integrated `confirm.py`, migration 06 and admin audit paging with C1. Exercise accept, decline, dismissal, timeout, disconnect and elicitation-only tokens. Race two redemptions for one write. Changed effects, expiry, revocation and rule changes must prevent stale approval. Owner repeats accept and decline after 01b.
- [ ] **07 · 4 tools, 42 operations.** Implement trip, charge, fuel and maintenance edits through shared browser operations. Verify omitted versus cleared values, ownership inside transactions, atomic refuel handling, CSV dry run and changed previews. Inspect rows and audit after an edit and confirmed delete.
- [ ] **08 · 3 tools, 39 operations.** Implement pricing, wallbox profiles and settings. Compare Auto Home repricing with Mate on merged charges. Check ordinary rate changes preserve manual and confirmed costs. Deny edit-only destination changes. Confirm profile loads and scan output and logs for synthetic secrets.

### [Phase 3. Vehicle and integration actions](phases/03-vehicle-and-integration-actions.md)

- [ ] **09 · 1 exposed tool, 1 operation.** Build `commands.py` and command storage. Migrate browser dispatch to explicit VINs and call-local receipts. Test native verification and passive status during picker changes, membership loss and overlapping requests. Verify PIN, motion, cooldown and refusal gates before any provider call.
- [ ] **10 · 3 tools, 25 operations.** Connect the native registry to commands, climate and comfort. Test every available and unavailable action. Repeating A/C on must never toggle it off. Check target, provider count, receipt and readback with and without confirmation.
- [ ] **11 · 4 tools, 11 operations.** Serialize schedule changes across browser, MCP and MQTT. Race the browser and poller in separate processes. Preserve other entries and one-shots. Check DST, partial Prepare car failures, Ready window confirmation, navigation PIN and wallbox entity limits. Saved rules survive token revocation and disabled controls.

### [Phase 4. Administration and release](phases/04-administration-client-operations.md)

- [ ] **12 · 2 tools, 19 operations.** Deliver export, admin and `operations.py`. Verify scoped CSV/GPX, size limits, write-only secrets, account changes, diagnostics, research and backup retention. On disposable isolated standard-mode volumes prove restore, reset and demo restart status across exit 42. Preserve tokens and audit, invalidate pending approvals and membership. Close every inventory disposition with evidence.
- [ ] **13 · release tooling.** Deliver the fork image, `mcp/deploy/`, README, release checklist, `cloudflare.py` and `update-upstream.sh`. Test disabled-by-default fallback, invalid Access assertions, both images, switches, scratch clean merge and seeded conflict. Document backup, pinned digest and rollback.
- [ ] **Owner release.** Back up data, record the old digest, route only the MCP path to port 4000 and start read-only. Run Grok Bot vehicle/status, month history and a simulated confirmed action. Check missing and revoked bearers and off-tailnet denial. Rehearse a real upstream release with green CI and test rollback. Record digest, limitations, journey results and recovery steps before deciding on production.

## Evidence required for each merge

- [ ] Run the [MCP workflow](../../.github/workflows/mcp.yml), documentation checker and affected upstream tests on the latest base. Require both CI jobs, independent review, inventory evidence and the owner's merge commit. Record the design choice and reproducible commands in the PR.
- [ ] For shared changes compare browser, poller and MQTT behavior. Start with `web/main.py:6748,6815,7189`, `web/command_client.py:1031` and `poller/main.py:223,246,314` on this base. Run native picker, receipt, MQTT charge limit/schedule and one-shot regressions. Use no real vehicle, wallbox or cloud account.
- [ ] Record the unit result and run the row's scenario against Docker. For a proposed regression check, time 30 warm loopback calls to vehicle listing on base and head using the same fixture. Investigate p95 above 1.2 times baseline on two runs. For new operations also record response bytes and provider calls. Fail on any extra side effect or response over the agreed cap. The latency threshold is a proposal, not a measured baseline or release requirement.

## Reproduce the baseline audit

Run on the reviewed fork checkout. The checker counts explicit documentation references. The Python check expands the catalog and compares it to the spec.

```sh
git log --merges --oneline origin/mcp
git diff --stat origin/mcp...c56f6ad
git diff --stat origin/mcp...d1bfd61
git rev-list --left-right --count 291aab1...5c6bc02
python3 mcp/scripts/check_docs.py .
PYTHONPATH=mcp/src python3 - <<'PY'
import re
from pathlib import Path
from mate_mcp.catalog import CATALOG, OPERATIONS
spec = {}
for line in Path('docs/mcp/DEVELOPMENT-SPEC.md').read_text().splitlines():
    if not line.startswith('| `mate_') or not re.search(r'\| \d\d \|$', line):
        continue
    _, tool, scope, views, owner, _ = map(str.strip, line.split('|'))
    actions = re.findall(r'`(\w+)`', re.sub(r'\([^)]*\)', '', views.split(';')[0]))
    spec[tool.strip('`')] = (owner, scope.split('`')[1], tuple(actions))
actual = {t.name:(t.owner,t.scope,t.actions) for t in CATALOG.values()}
assert actual == spec, actual.items() ^ spec.items()
print(len(actual), len(OPERATIONS), [t.name for t in CATALOG.values() if t.implemented])
PY
```

The snapshot returned 35 tools, 210 operations and only the vehicle list enabled. This audit checked source, branch history and catalog data. It did not certify CI, replay the full SDK or Docker suites, or exercise the owner's services.
