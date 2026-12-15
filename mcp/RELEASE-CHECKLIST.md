# Owner verification after PR 13

Start with a disposable demo candidate. Follow the [Unraid guide](README.md). Leave production unchanged until you accept the results. Record each result as passed, failed or unverified. Keep tokens, JWTs, VINs and private records out of the release record.

## Candidate and network

- [ ] Record the commit, immutable fork digest, prior digest and protected full backup location. Disable automatic updates. Confirm a working rollback copy on an isolated network.
- [ ] Start the digest with a fresh directory, demo enabled and port 4000 available. Check the browser and `/healthz` locally. Confirm MCP returns 404 while disabled. Keep the existing web password on any real installation.
- [ ] Configure the single MagicDNS hostname and exact Serve mapping from the guide. Check `tailscale serve status`. With MCP enabled a missing bearer must return 401 on HTTPS `/mcp`. Confirm that `/`, `/healthz`, `/mcp/` and `/mcp/other` expose no Mate UI or data over 443. From outside the tailnet the HTTPS endpoint must be unreachable. Stop on any unexpected exposure.
- [ ] From a known tailnet device send a request without credentials. With no trusted proxies, inspect the latest unauthorized audit row for the connection peer. Verify that only Serve uses that peer before trusting its exact IP. Repeat and check that the source becomes the device's tailnet IP. Repeat with a synthetic `X-Forwarded-For: 192.0.2.1` and verify the actual address still wins. Leave shared or ambiguous peers untrusted. Record the observed forwarding behavior.
- [ ] In the fallback only, verify the approved egress list, rate limit, service token policy, Access logs and exact ingress. Confirm denial with missing Access headers, invalid credentials and unauthorized sources.

Run the audit query locally without printing request headers.

```sh
docker compose -f mcp/deploy/compose.yaml exec -T mate python -c \
  'import sqlite3; print(sqlite3.connect("file:/data/mcp/mcp.db?mode=ro", uri=True).execute("SELECT at,source_ip FROM audit WHERE outcome=? ORDER BY rowid DESC LIMIT 1", ("unauthorized",)).fetchone())'
```

## Owner journeys with the release client

- [ ] Connect Grok Bot with a read-only token. Run `mate_list_vehicles`, select one returned vehicle and read `mate_get_overview` status. Check it against the demo UI. Revoke the token, confirm HTTP 401 and reconnect with a fresh token.
- [ ] Query a month containing sample trips through `mate_get_trips`. Use the first local day of the month through the exclusive first day of the next. Check pagination and totals against Mate. Check file delivery and plain text fallback where supported. The 2 MB export limit remains provisional.
- [ ] Confirm the target is demo. Use a separate `read,control` token with `--elicitation-only`. With control off verify rejection. Enable control and request simulated unlock. Decline once and confirm no action, then accept a fresh request and verify demo success and audit. If the prompt is unavailable record the limitation and stop. Revoke the test token and turn control off.

## Rehearsal and decision

- [ ] Run the [monthly update](README.md#monthly-updates) in a maintenance clone against a real upstream release. Review the inventory and merge the update into `mcp` only with green CI. Record the tag, PR and resulting digest. Retest any changed candidate.
- [ ] Rehearse rollback to the prior digest on matching disposable data with external networking blocked. Check startup and restored state. Never start a second connected copy of the account.
- [ ] Record candidate digest, route, verification date, journey outcomes, outstanding limitations, update and rollback evidence, and the decision. For an approved real installation remove forced demo mode, use the correct existing mount, keep one poller and start with read-only access. Production deployment is a separate owner decision.
