# Build the remaining MCP stages

For new implementation, start with the prompts for 07 through 13 below. Use the work item numbers in the [development specification](DEVELOPMENT-SPEC.md#phases-and-pull-requests). GitHub assigns different PR numbers. Copy one fenced prompt per agent. Each prompt delegates the full acceptance checklist to its phase plan. The examples below highlight cases that cross stage boundaries.

## Dispatch from the current state

The 13 December 2026 snapshot covers the integration checkout at 371e0333 and the open branches. Only foundation 01 had landed on mcp at 6ec2a79. The integration catalog marked 17 tools implemented. Refresh the branch and PR status before assigning work. A local integration merge or an enabled tool does not prove acceptance.

1. Continue the existing branches below. Keep one writer per worktree. Run the owner probe 01b in parallel.
2. Land dispatch [#11](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/11) before real confirmation transport and the passive membership changes in [#14](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/14). Land those membership changes before the read PRs that use them. The owner runs [01b](phases/00-foundation.md) on an isolated demo. The coordinator records the sanitized results in mcp/PROBE-RESULTS.md and lands any catalog or size changes before 02 through 05 merge.
3. Start each new branch from current mcp as soon as its own prerequisites merge. For example, 07 and 09 can overlap with finishing 05. Once 09 lands, 10 can start even if 08 is still open. Only the owner merges.

| Work item | Merged prerequisites | Can overlap with |
| --- | --- | --- |
| 05 | 01 for implementation | Existing reads and confirmation |
| 07 | 03, 04, 06 | 05, 08, 09, 10, 11 |
| 08 | 03, 05, 06 | 07, 09, 10 |
| 09 | 02, 06 | 05, 07, 08 |
| 10 | 09 | 07, 08, 11 |
| 11 | 05, 08, 09 | 07, 10 |
| 12 | 05, 07, 08, 10, 11 | Release preparation |
| 13 | 12 | Owner planning for release checks |

The prompts assume the passive-read changes from [#14](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/14). Earlier copies of the spec include MCP refresh and boost. If the merged contract differs when you start, ask the coordinator to resolve the discrepancy before implementing those actions.

## Finish existing branches

Use the [PR agent instructions](TEAM-PROMPTS.md#2-pr-agent) for fixes and the [independent review prompt](TEAM-PROMPTS.md#3-reviewer) for review. Keep the existing branches. For each row, give the agent this prompt and its row.

```text
Resume the existing PR in the supplied row. Follow AGENTS.md and section 2 of docs/mcp/TEAM-PROMPTS.md. Inspect the worktree, PR diff, CI and review threads first. Compare implementation and tests with the linked phase and inventory. Preserve local changes. Reproduce gaps before fixing them within the assigned scope. Report missing evidence, remaining owner checks and the exact revision tested. Request independent review. Do not merge.
```

| Existing work | Verification focus |
| --- | --- |
| [C1 #11](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/11) | Coordinator checks discovery and invocation against the same registry, including disabled tools, revocation and cancellation over a real socket. |
| [Passive reads #14](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/14) | Coordinator verifies membership comes from complete native account responses. Test missing evidence, account changes and vehicle removal without extra provider requests. |
| [02 #15](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/15) | [Read parity](phases/01-read-only-parity.md) for overview, vehicle and battery. Compare timestamps and missing local pictures while the browser switches vehicles. |
| [03 #12](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/12) | [History](phases/01-read-only-parity.md) across calendar boundaries, merged records, location filtering and price coverage. Exercise real authenticated transport. |
| [04 #16](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/16) | [Statistics](phases/01-read-only-parity.md) for incomplete periods, chart parameters, events, fuel and maintenance. Verify unavailable comparisons stay unavailable. |
| [06 #13](https://github.com/andrenunesjob/leapmotor-mate-mcp/pull/13) | [Confirmation](phases/02-application-writes.md) with C1. Race two token redemptions, change the preview, disconnect during elicitation and test audit paging and scope. |

## 05. Verify integration reads

```text
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/01-read-only-parity.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Verify the existing implementation of work item 05 on feature/05-integrations-read, GitHub #17. Foundation 01 is the start dependency. Inspect git worktree list, status, untracked files and the existing PR before editing. Coordinate with the current writer. All four adapters were present at 24daa811. Preserve subsequent edits. Fix only demonstrated gaps.

Check mate_get_navigation and mate_get_wallbox alongside mate_get_schedules and mate_get_settings. Use only attributable persisted vehicle observations. Never authorize a write from a partial list. Require location permission for precise results and car position. Document fields sent to each enabled lookup provider. Preserve credential masking.

Use shared fakes to verify cache behavior, disabled providers, stale positions, partial failures, live Home Assistant comparisons and entity mapping. Switch vehicles and remove the selected VIN. Prove reads leave settings and vehicle state unchanged. Tell 08 and 11 which settings and schedule snapshots are authoritative. Record the 01b merge gate.

Complete the phase checklist for 05. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 07. History and maintenance writes

```text
Build work item 07 on feature/07-history-maintenance-writes in a separate worktree from current mcp. Verify 03, 04, 06 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/02-application-writes.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Implement mate_update_trips, mate_update_charges, mate_update_fuel and mate_update_maintenance. Share validation and transactions with the browser. Own record changes. Leave rate configuration to 08. Reuse Mate pricing logic. Bind confirmations to the normalized effect through 06.

Test omitted fields versus explicit clears. Switch the browser to another car and reject foreign members inside the merge transaction. Inject failure between inserting a purchase and consuming its detection. Verify both roll back. Compare CSV dry run with the confirmed import, including ambiguous rows. Reject a changed preview. Show database and audit evidence for an edit and a confirmed delete. Hand the record and import outcomes to 12.

Complete the phase checklist for 07. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 08. Pricing and configuration

```text
Build work item 08 on feature/08-pricing-configuration in a separate worktree from current mcp. Verify 03, 05, 06 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/02-application-writes.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Implement mate_update_prices, mate_update_wallbox and mate_update_settings. Cover every catalog action including charging places, profiles, poll cadence, cloud import and feature switches. Reuse Mate pricing. Keep record mutations assigned to 07 separate. Return per-charge old and new costs and the total for Auto Home.

Compare browser and MCP repricing on identical merged-charge fixtures, including manual and confirmed costs. Require admin and confirmation for destination changes, connection changes and profile loads. Verify an edit-only token cannot redirect credentials. Use synthetic secrets and check results, errors, logs and audit for disclosure. Hand the entity mapping and configuration rules to 11 and 12.

Complete the phase checklist for 08. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 09. Shared vehicle command service

```text
Build work item 09 on feature/09-shared-command-service in a separate worktree from current mcp. Verify 02, 06 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/03-vehicle-and-integration-actions.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Build commands.py, command storage and mate_get_command_status. Follow the passive-read contract from #14. Keep mate_refresh_vehicle and boost outside MCP discovery and dispatch. Preserve native browser and MQTT behavior. Carry one account, local vehicle ID and exact VIN through the shared browser and MCP command path. Use a call-local receipt tied to its command log row.

Exercise simultaneous browser and MCP requests, target changes, membership loss and delayed verification. Check PIN, motion, capability, refusal, cooldown, control switch and token decisions before dispatch. Prove blocked calls make zero provider calls. Verify status reads only recorded outcomes and never trigger polling. Run the phase attribution, readback and boost regressions. Give 10 and 11 the dispatch signature, receipt fields and locking rules.

Complete the phase checklist for 09. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 10. On-demand vehicle commands

```text
Build work item 10 on feature/10-vehicle-commands in a separate worktree from current mcp. Verify 09 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/03-vehicle-and-integration-actions.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Implement mate_send_command, mate_set_climate and mate_set_comfort through the service from 09. Use one typed registry for discovery and invocation. Cover dedicated slider, window and seat handlers. Preserve explicit requested states, including repeated AC on and recirculation requests. Do not reuse a browser tile toggle for an explicit on request.

Parameterize supported and unavailable actions. Check scope, target, state, capability, demo behavior, provider call count, receipt and readback. Test a confirmed action and one without confirmation through the Docker entry on isolated fixtures. Give 12 the action coverage and reasons for each unavailable action.

Complete the phase checklist for 10. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 11. Schedules, navigation and wallbox

```text
Build work item 11 on feature/11-schedules-navigation-wallbox in a separate worktree from current mcp. Verify 05, 08, 09 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/03-vehicle-and-integration-actions.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Implement mate_update_schedules, mate_prepare_car, mate_send_destination and mate_set_wallbox_current through 09. Use 05 snapshot semantics and 08 entity configuration. Serialize browser, MCP and poller MQTT schedule writers per VIN across processes. Preserve unrelated entries and spent one-shots. Reject unsafe edits when the required schedule cannot be established.

Race browser and poller changes in two processes. Cover overnight schedules, DST gaps and folds, partial Prepare car Off results without retries, Ready window confirmation, navigation PIN and changed wallbox mappings and limits. Verify saved automation survives token revocation and switch changes. Give 12 the schedule and integration evidence.

Complete the phase checklist for 11. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 12. Administration, exports and parity

```text
Build work item 12 on feature/12-admin-exports-parity in a separate worktree from current mcp. Verify 05, 07, 08, 10, 11 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/04-administration-client-operations.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Implement mate_admin, mate_export and operations.py. Cover all admin actions, including diagnostics, account changes, research and backfills. Embed bounded CSV and GPX results. Test location and record text permissions, foreign IDs, revocation and oversized exports. Keep secrets write-only and server backups private. Verify retention of the newest ten backups.

Use disposable volumes with live providers blocked. Verify demo behavior separately from isolated standard-mode restore, reset and demo transitions. Prove the result precedes exit 42 and operation status survives restart. Check token and audit retention, pending approval invalidation and membership state. Reconcile all inventory dispositions against tests. Send gaps in other owners' rows to the coordinator. Give 13 the parity report and recovery evidence.

Complete the phase checklist for 12. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```

## 13. Unraid release candidate

```text
Build work item 13 on feature/13-unraid-release in a separate worktree from current mcp. Verify 12 merged into mcp before editing. If blocked, report the missing dependencies.
Follow AGENTS.md, docs/mcp/DEVELOPMENT-SPEC.md, docs/mcp/TEAM-PROMPTS.md section 2, docs/mcp/phases/04-administration-client-operations.md and mcp/INVENTORY.md. Trace callers and ownership before editing. Escalate shared changes to the coordinator. Use offline fixtures only.

Prepare the fork image, mcp/deploy examples, mcp/README.md, mcp/RELEASE-CHECKLIST.md, cloudflare.py and mcp/scripts/update-upstream.sh. Coordinate shared Docker and workflow changes with the coordinator. Document image pinning, backup, rollback and the owner transition from demo port 4001 to the MCP path on 4000.

Test both images on disposable volumes. Check disabled controls and saved automation. Keep Cloudflare fallback opt-in. Reject missing, expired, wrong-audience or invalid assertions and wrong hosts before dispatch using local fixtures. Test clean and conflicting updates in a scratch repository. Report mirror readiness, image digest when available, limitations and rollback evidence. Leave live routing, Grok Bot journeys, upstream rehearsal and production deployment to the owner.

Complete the phase checklist for 13. Run python -m pytest -q mcp/tests, affected upstream tests and python3 mcp/scripts/check_docs.py . Record design decisions, inventory rows, commands, results and open owner checks in the PR against mcp. Request independent review. Do not merge.
```
