# Grok Bot connector probe (owner-run, after PR 01 merges)

Use a disposable demo container and volume. Do not mount the running Mate installation or use a real vehicle account. Stop if port 4001 or the demo-only Serve lease is already in use; do not replace the live Mate route.

1. From the merged `mcp` checkout, build the local image: `docker build -f mcp/Dockerfile -t mate-mcp-probe-local .`.
2. Create and run the disposable container:

   ```sh
   docker volume create mate-mcp-probe-data
   docker run -d --name mate-mcp-probe -p 127.0.0.1:4001:4000 \
     -e MATE_DEMO=1 -v mate-mcp-probe-data:/data mate-mcp-probe-local
   ```

3. Save the following as `config.toml` on the owner's machine, replacing the example name with the full MagicDNS name used by the connector. Do not use the running Mate instance's configuration.

   ```toml
   enabled = true
   control_enabled = false
   route = "tailscale"
   allowed_hosts = ["mate.example.ts.net"]
   trusted_proxies = ["127.0.0.1"]
   probe = true

   [limits]
   requests_per_minute = 60
   ```

   ```sh
   docker exec mate-mcp-probe mkdir -p /data/mcp
   docker cp config.toml mate-mcp-probe:/data/mcp/config.toml
   docker exec mate-mcp-probe python -m mate_mcp.tokens create \
     --agent grok-demo --scopes read --elicitation-only
   ```

   The CLI prints the bearer once. Store it privately and enter it in the connector's header field. Never paste it into chat, repo files, screenshots, logs or probe results. Check the actual directly connected proxy address before trusting a forwarded header; Docker's gateway may not be loopback. Do not add proxy ranges or blind trust.

4. If there is no conflicting Serve route, publish only the probe path on the demo host. This step is for the owner, not an engineering sandbox:

   ```sh
   tailscale serve --bg --https=443 --set-path=/mcp http://127.0.0.1:4001/mcp
   ```

   Connect `https://<full MagicDNS name>/mcp` as Remote HTTPS / Streamable HTTP. Set the `Authorization` header to `Bearer <demo-token>`, replacing `<demo-token>` with the CLI output. Verify a sibling path is not routed by Serve and ordinary local Mate remains available through its existing port. Send one intentionally wrong demo bearer and read the audit row in the disposable MCP SQLite file to check which forwarded-address header survives. Record only the header name and whether the result matched, not the address or token.

5. Record the Grok Bot version/date, SDK pin, negotiated protocol and selected transport. Discover the tools and record the number discoverable and callable. Check `probe_dummy_01`, then increase `probe_size` from a small value up to the accepted maximum (server cap 2,000,000 ASCII bytes). Record the attempted sizes, client-visible limits and whether text fallback differs. Check `probe_export` can hand over the embedded CSV. Enter a synthetic value in a vault/secure card for `probe_secret` and check only the length returns. For `probe_confirm`, observe the prompts and record accept/decline and whether a scheduled run can answer without the owner. Never test confirmation with an actual command.
6. Set `probe = false`, replace the demo `config.toml`, and verify discovery returns only `mate_list_vehicles` and that the demo read succeeds. Restart once and verify the same MCP state and token survive. Remove only the new Serve path and disposable container/volume. Send the results to the CTO to record in `mcp/PROBE-RESULTS.md` before applicable merges.
