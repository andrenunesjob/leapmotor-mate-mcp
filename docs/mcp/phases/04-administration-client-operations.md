# Phase 4. Administration and release

PR 12 closes the inventory and puts every remaining Mate operation within the agent's reach. PR 13 prepares the Unraid release candidate, the Cloudflare fallback, and the monthly update script. The owner then runs the Grok Bot journeys and the update rehearsal. Use the current `mcp` base for each PR and the [branch rules in the main spec](../DEVELOPMENT-SPEC.md#upstream-maintenance).

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 12 | `feature/12-admin-exports-parity` | 05, 07, 08, 10, 11 | Complete inventory, `mate_export`, and `mate_admin` for PR 13 |
| 13 | `feature/13-unraid-release` | 12 | Release candidate image, deployment examples, update script, and the owner's release checklist |

## PR 12. Administration, exports, and parity

- [ ] Implement `mate_admin` with the actions in the [tool catalog](../DEVELOPMENT-SPEC.md#tool-catalog): Leapmotor account link and logout, operation PIN, Mate web password, server-side backup, list and restore, factory reset, demo mode, cloud-history import, missed-charge reconstruction, the charger-locator backfill, diagnostics, research consent, logbook, and bundle. Secrets are write-only. Update status reads the cached result without starting a GitHub lookup. [Diagnostics](../../../web/diagnostics.py) · [Update status](../../../web/update_check.py) · [Account and setup handlers](../../../web/main.py)
- [ ] Implement `mate_export` as described in [Exports](../DEVELOPMENT-SPEC.md#domain-details): the file is an embedded resource in the result, with no download link and no route other than `/mcp`. Without `location`, CSV omits location columns and GPX returns `forbidden`. Without `record_text`, notes and purpose are omitted. Keep spreadsheet-safe escaping. Over the size bound, return `invalid_argument`. [Upstream export handlers](../../../web/main.py)
- [ ] Implement backups as described in [Backups](../DEVELOPMENT-SPEC.md#domain-details): written to `MATE_MCP_DIR/backups/`, the newest 10 kept, and restore by name. Nothing from a backup is returned through MCP.
- [ ] Implement the [restart operations](../DEVELOPMENT-SPEC.md#domain-details) contract for `restore` and `factory_reset`: record the operation in `mcp.db`, send the result before the exit-code-42 restart, and implement `operation_status`. Both operations delete pending confirmations and verified account-membership records and keep bearer tokens and the audit log. Keep `MATE_MCP_DIR` out of the factory reset.
- [ ] Cloud-history import uses the poller's time zone for the preview and the run, and hands the run to the existing history worker. Report its progress and failures. [Cloud import policy](../../../poller/mate_api_runtime/cloud_import_policy.py) · [History worker](../../../poller/mate_api_runtime/history_worker.py)
- [ ] Test exports with and without `location` and `record_text`, a revoked token, foreign record IDs, an oversized range, and synthetic secrets. Test account link, logout, and backup against demo data with the fake cloud. Demo mode runs without the poller, so it cannot prove a factory reset. Test restore and factory reset on a disposable standard-mode Docker volume seeded with demo data and no Leapmotor credentials, run with `--network none`. Check that `operation_status` moves from `pending` to `complete`, the data is gone or restored, pending confirmations are gone, and the same bearer token still works. Close every remaining inventory entry. [CSV regressions](../../../tests/test_export_csv.py) · [Research mode tests](../../../tests/test_research_mode.py)

## PR 13. Unraid release candidate

- [ ] Own the fork image and its own image name, the example Compose file, the example `config.toml`, the `tailscale serve` command, and the backup and rollback procedure. Write them in `mcp/README.md` together with the Grok Bot connector fields and token rotation.
- [ ] Implement the [Cloudflare Tunnel fallback](../DEVELOPMENT-SPEC.md#fallback-route-cloudflare-tunnel) checks in `mcp/src/mate_mcp/cloudflare.py`, registered through PR 01's `auth.py` hook list: with `route = "cloudflare"`, validate the `Cf-Access-Jwt-Assertion` signature against the team's published keys, issuer, audience, and expiry on every request. Ship an example `cloudflared` ingress file and document the Access application, WAF, and rate-limit rules. The fallback stays off by default.
- [ ] Add `mcp/scripts/update-upstream.sh` as described in the [main spec](../DEVELOPMENT-SPEC.md#monthly-update), and test it against a local scratch repository with a clean merge and a seeded conflict.
- [ ] Write `mcp/RELEASE-CHECKLIST.md`, the owner's steps after this PR merges: deploy the candidate on port `4000`, move `tailscale serve` from the probe container to `4000`, remove the probe container, run the three journeys, rehearse `update-upstream.sh` once against a real upstream release, and test a rollback.

### Verification

| Check | Who | Pass condition |
| --- | --- | --- |
| Switches | Agent | With `control_enabled = false`, `control` and `admin` tools return `forbidden` and reads and edits still work. Saved schedules and Ready rules keep running after a switch change or token revocation. |
| Cloudflare checks | Agent | With `route = "cloudflare"`, a request without the Access header, with an invalid or expired Access JWT, with a wrong audience, or with a wrong Host fails before any adapter runs. No test contacts Cloudflare. |
| Update script | Agent | On a scratch repository, a clean release produces an `upstream/<tag>` branch with a merge commit, and a seeded conflict stops with the conflicting paths printed. |
| Docker | Agent | The fork image and the untouched upstream image both start on disposable volumes with MCP off and on. A restore into a disposable environment runs with live providers blocked, so it cannot open a second Leapmotor session. |
| Journeys | Owner | Grok Bot lists vehicles and reads status, queries a month of history, and runs a simulated command through its elicitation prompt. A missing token, a revoked token, and a request from outside the tailnet all fail. |
| Update rehearsal | Owner | `update-upstream.sh` runs once against a real upstream release, and the result merges into `mcp` with CI green. |

## Exit gate

PR 13 merges with CI green and every agent-run check passing. Every inventory operation has a tested disposition. The owner completes `mcp/RELEASE-CHECKLIST.md`, and the release record names the image digest, the Grok Bot results, known limitations, and the rollback path. Production deployment is the owner's decision. [Release completion](../DEVELOPMENT-SPEC.md#release-completion)
