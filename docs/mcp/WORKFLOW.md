# MCP implementation checklist

Use the [development specification](DEVELOPMENT-SPEC.md#phases-and-pull-requests) and [repository instructions](../../AGENTS.md). One implementer works through the plan without delegating.

## For each PR

1. Check the merge history on `mcp` and the phase dependencies. Branch from the current `mcp`. Keep `main` untouched and never force-push.
2. Check the tool catalog and `mcp/INVENTORY.md`. Record any new Mate symbol assignments and dependencies. Keep validation and persistence in Mate and extend the shared fakes at external service boundaries.
3. Run the phase's automated acceptance checks, `python -m pytest -q mcp/tests`, affected upstream tests and `python3 mcp/scripts/check_docs.py .`. Keep tests offline. Use fixtures for car and provider actions.
4. Open the PR against `mcp`. List the inventory entries covered, Mate functions used or changed, design decisions, commands and results, verification gaps and outstanding owner checks.
5. Check the latest commit against the target branch. Wait for green CI, including MCP tests and Docker checks. Merge with a merge commit when authorized. If the branch changes, verify the new commit.

## After implementation

Record the starting revision and final revision for the entire implementation, including earlier merged PRs. Run these reviews yourself on that range before release.

1. Use `pstack:blast-radius` to trace shared changes through browser routes, the poller, MQTT and startup. Exercise affected callers with real Mate code and offline fixtures.
2. Use `pstack:thermo-nuclear-review` to check behavior against the phase plans, including vehicle isolation, credential handling, scopes, confirmation, audit redaction, error paths and disabled features.
3. Use `pstack:thermo-nuclear-code-quality-review` to check module boundaries, duplication, unnecessary complexity and test coverage.

Record findings with file locations and reproducible evidence in the final PR. Fix confirmed issues, rerun affected tests and review the fixes. Report unresolved risks and any unavailable checks. Keep owner-run results separate.

## Owner checkpoints

Ask before changing settled product decisions, using real vehicles or owner services, changing account settings or deploying. The 2 MB export limit remains provisional pending release evidence.

| When | Owner does | Where it is described |
| --- | --- | --- |
| Before PR 01 | Owner setup before PR 01: in the fork's GitHub settings, enable Actions and turn off the inherited release, image publishing, and add-on sync workflows | [Phase 0](phases/00-foundation.md) |
| Waived | PR 01b live client probe | [Phase 0](phases/00-foundation.md) |
| During release verification after PR 06 | Accept and decline one confirmation prompt in Grok Bot | [Phase 2](phases/02-application-writes.md) |
| After PR 13 merges | Follow `mcp/RELEASE-CHECKLIST.md`: deploy, run the three Grok Bot journeys, rehearse the monthly update, test a rollback | [Phase 4](phases/04-administration-client-operations.md) |
