# Phase 4. Administration and release

PR 12 closes the inventory and puts every remaining Mate operation within the agent's reach. PR 13 prepares the Unraid release with the first client and the monthly update procedure. Use the current `mcp` base for each PR and the [branch rules in the main spec](../DEVELOPMENT-SPEC.md#upstream-maintenance).

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 12 | `feature/12-admin-exports-parity` | 05, 07, 08, 10, 11 | Complete inventory and admin tools for PR 13 |
| 13 | `feature/13-unraid-release` | 12 | Release image, first-client evidence, update script, and recovery procedure |

## PR 12. Administration, exports, and parity

- [ ] Own diagnostics, exports, cloud-history import, integration backfills, and the admin tools: Leapmotor account link and logout, operation PIN, Mate web password, database backup and restore, factory reset, demo mode, research consent, logbook, and bundle. Every admin tool needs the `admin` scope. Logout, restore, factory reset, account changes, and demo mode switches need confirmation. Secrets are write-only. Update status reads the cached result without starting a GitHub lookup. [Diagnostics](../../../web/diagnostics.py) · [Update status](../../../web/update_check.py) · [Account and setup handlers](../../../web/main.py)
- [ ] Return exports as a short-lived authenticated download link bound to the token, target, filters, and scopes. A revoked token or expired link returns no data. Without `location`, CSV omits location columns. GPX needs `location`. Notes and purpose need `record_text`. Keep spreadsheet-safe escaping. The database backup includes Mate's encrypted credentials, so it needs `admin`. [Upstream export handlers](../../../web/main.py)
- [ ] Restore and factory reset restart Mate through the existing exit-code-42 relaunch. Return the operation's outcome before the restart, and make sure the MCP state under `/data/mcp/` survives a factory reset so the agent's token still works afterwards.
- [ ] Cloud-history import uses the poller's time zone for the preview and the run, and hands the run to the existing history worker. Report its progress and failures. [Cloud import policy](../../../poller/mate_api_runtime/cloud_import_policy.py) · [History worker](../../../poller/mate_api_runtime/history_worker.py)
- [ ] Test exports with and without `location` and `record_text`, a revoked token, an expired link, foreign record IDs, and synthetic secrets. Test account link and logout, restore, and factory reset against demo data with a fake cloud. Close every remaining inventory entry. [CSV regressions](../../../tests/test_export_csv.py) · [Research mode tests](../../../tests/test_research_mode.py)

## PR 13. Unraid release

- [ ] Own the fork image, example Compose and private TLS configuration, `/data/mcp/` layout, token procedure, the MCP and control switches, and backup and rollback. Record the Unraid architecture, image registry and digest, private DNS and certificate trust, and the first client's build and runtime.
- [ ] Verify the switches. With control off, `control` and `admin` tools return `forbidden` and reads and edits still work. Saved schedules and Ready rules keep running after a switch change or token revocation.
- [ ] Add `mcp/scripts/update-upstream.sh` as described in the [main spec](../DEVELOPMENT-SPEC.md#monthly-update). Rehearse it once against a real upstream release on a scratch branch.
- [ ] Restore a backup into a disposable environment with live providers blocked, so it cannot start a second Leapmotor session. Test reverting to the previous image, and restoring a matching backup when a schema migration ran.
- [ ] Run the three journeys with Grok Bot on each advertised architecture: list vehicles and read status, query a month of history, and run a simulated command that needs confirmation through Grok Bot's elicitation prompt. Include a missing and a revoked token, a request from outside the tailnet, and a request that tries to reach port `4000` directly.
- [ ] Document the Grok Bot setup in `mcp/README.md`: the Tailscale Serve command, the tailnet access policy, the connector fields, and how to rotate the bearer token. Document the Cloudflare Tunnel fallback with its example `cloudflared` ingress rules, Access application, WAF and rate-limit rules, and the Mate settings that enable Access JWT validation. Ship the fallback disabled.
- [ ] Test the fallback route's checks in CI without Cloudflare: a request without the Access header, with an invalid or expired Access JWT, with a wrong audience, and with a wrong Host all fail before any adapter runs.

## Exit gate

Run `python -m pytest -q mcp/tests`, upstream CI, the Docker journeys, and the update rehearsal. Every inventory operation has a tested disposition. The release record names the image digest, the first client, known limitations, and the rollback path. Production deployment is the owner's decision. [Release completion](../DEVELOPMENT-SPEC.md#release-completion)
