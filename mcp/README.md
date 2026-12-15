# LeapMotor Mate MCP on Unraid

Use this candidate with the [owner checklist](RELEASE-CHECKLIST.md). MCP starts disabled. The fork uses the existing Mate UI, password and persistent data on port 4000. Keep that port private. Anyone with UI access can operate Mate outside MCP policy. Run only one instance against an account or data directory.

## Build and pin the fork

From a clean checkout of the tested `mcp` commit, choose a private registry you control. The example uses a separate image name. Publishing requires registry access.

```sh
export MATE_IMAGE_REPOSITORY=registry.example.com/private/leapmotor-mate-mcp
docker buildx build --platform linux/amd64 --push -f mcp/Dockerfile \
  -t "$MATE_IMAGE_REPOSITORY:$(git rev-parse HEAD)" .
docker buildx imagetools inspect "$MATE_IMAGE_REPOSITORY:$(git rev-parse HEAD)"
```

Choose the host architecture and record the manifest digest. On Unraid set the repository and the 64 hex digits after `sha256:` in `MATE_IMAGE_SHA256`. Set `TZ` to the current Mate timezone and `MATE_DATA` to an existing absolute directory. Use [compose.yaml](deploy/compose.yaml) with automatic updates disabled. Preserve existing password overrides and other required runtime settings through the host's private configuration. Keep secrets outside Git, build contexts and logs.

For the first run use an empty private directory, `MATE_DEMO=1` and no credentials. Stop anything already using port 4000. For a real upgrade follow the backup procedure first. On an existing installation preserve the current policy and token database.

```sh
umask 077
mkdir -p "$MATE_DATA/mcp"
test -e "$MATE_DATA/mcp/config.toml" || cp mcp/config.example.toml "$MATE_DATA/mcp/config.toml"
docker compose -f mcp/deploy/compose.yaml config --quiet
docker compose -f mcp/deploy/compose.yaml up -d
curl -fsS http://127.0.0.1:4000/healthz
```

## Private HTTPS route

Inspect existing [Tailscale Serve](https://tailscale.com/docs/reference/tailscale-cli/serve) handlers first. Reserve port 443 for this path alone. Never enable Funnel. Use the full MagicDNS name in both the connector and the single `allowed_hosts` entry in [config.toml](config.example.toml). Keep `route = "tailscale"`, `probe = false` and `control_enabled = false`. Leave `trusted_proxies` empty until the direct peer has been verified.

```sh
tailscale serve status
tailscale serve --bg --https=443 --set-path=/mcp http://127.0.0.1:4000/mcp
tailscale serve status
```

Enable MCP by setting `enabled = true` in the mounted file. Save configuration changes by atomic rename. Invalid configuration disables MCP. Verify the exact path and source address using the checklist before adding a token.

## Connector and rotation

In a private terminal run these commands from the checkout. Creation and rotation print a secret once. Store it in the connector's secret field. Listing shows IDs and policy only.

```sh
mate_tokens() {
  docker compose -f mcp/deploy/compose.yaml exec -T mate python -m mate_mcp.tokens "$@"
}
mate_tokens create --agent grok-read --scopes read
mate_tokens list
mate_tokens rotate "$TOKEN_ID"
mate_tokens revoke "$OLD_TOKEN_ID"
```

Run the commands individually. Rotation invalidates the previous secret immediately and preserves expiry and scopes. Replace the connector secret and reconnect. To change scopes or renew expiry, create a replacement, verify it and revoke the old ID. Keep separate tokens per agent.

| Grok Bot field | Value |
| --- | --- |
| Connection | Remote HTTPS over Connect Tailscale, with private network approval |
| URL | `https://unraid.tail1234.ts.net/mcp` using your actual MagicDNS name |
| Custom header | `Authorization` with value `Bearer <secret>` |

If unreachable check the integration's “Bot computers can reach” setting. Verify the selected vehicle before granting `edit` or `control`. Grant `location`, `record_text` and `admin` separately only when needed. Both control and admin require `control_enabled = true`. Disabling it leaves reads and edits available. Disabling MCP or revoking a token leaves saved schedules and Ready rules running. Remove those separately in Mate or through an authorized control session.

## Optional Cloudflare fallback

Leave this route off unless explicitly selected. It exposes a public hostname and Cloudflare can read decrypted traffic including credentials and locations. Disable MCP, remove the Serve mapping with `tailscale serve --https=443 --set-path=/mcp off` and verify removal before switching. Never operate both routes together.

1. Create a dedicated hostname with a self-hosted Access application covering the entire hostname. Use Service Auth restricted to one service token, with no bypass. Retain Access logs. Set a WAF block rule for that host when the source is outside the verified Grok Bot egress IP list. If the list is unavailable leave the tunnel off. Recheck monthly. Rate limit requests per source at the edge, including failed authentication, and keep the per-token MCP limit under `[limits]`.
2. Run cloudflared on the host with the [example ingress](deploy/cloudflared.example.yml). Substitute the UUID, credentials path and hostname. Protect the credentials. Validate with `cloudflared tunnel ingress validate` after installing the config. Only exact `/mcp` reaches Mate. Open no inbound port.
3. Set `route = "cloudflare"`, allow only the dedicated hostname, and set `[cloudflare]` fields `team_domain` (such as `team.cloudflareaccess.com`) and `audience` (the application's AUD). Verify the direct proxy IP. Mate checks the [Access assertion](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/) on each request against team signing keys, issuer, audience and expiry. Allow outbound HTTPS to the team key endpoint. Keys expire from cache after five minutes. A new key may take 30 seconds to refresh.
4. Mate requires elicitation-only tokens with at most 90 days remaining on this route. Choose a future UTC expiry within 90 days. Run `mate_tokens create --agent grok-access --scopes read --elicitation-only --expires-at "$EXPIRY"`. Rotate both credentials at least every 90 days. Use the dedicated HTTPS URL and add `CF-Access-Client-Id` and `CF-Access-Client-Secret` as protected headers alongside Authorization. Keep admin off. Re-enable MCP and repeat the negative checks before use.

## Backup and rollback

Record the current digest, environment and mount path. Stop the old container cleanly and take a protected snapshot of the **entire** data directory including keys, certificates, SQLite sidecars and `mcp/`. Verify the copy and store it outside the mount. A database-only MCP backup omits policy and keys. Test restores on a separate copy with `--network none`, no published ports and no live providers.

To roll back, disable the proxy and stop the candidate. Keep a separate copy of the failed state and audit. Restore the matching full snapshot into a fresh directory before starting the previous digest if a migration ran or compatibility is uncertain. Restore the old environment and pin. Reconcile revocations and rotate restored tokens before reconnecting. Verify health, browser login, the vehicle list and policy.

## Monthly updates

Use a clean maintenance clone with local `main` and current `mcp`, the original Mate repository as `upstream`, and the fork as `origin`. Prepare the test environment from [MCP CI](../.github/workflows/mcp.yml) and Docker. Run `mcp/scripts/update-upstream.sh <tag>` for a verified release tag. The script fast-forwards local main, branches from local mcp, merges the tag and runs both suites, documentation checks and the fork build. It never pushes. On conflicts inspect the listed files, resolve and commit or use `git merge --abort`. Rerun the script's test and build commands after resolution. Check changed Mate dependencies, routes and commands against [the inventory](INVENTORY.md), run `bash mcp/scripts/docker-checks.sh` and open the update PR against `mcp`. Keep main an upstream mirror.
