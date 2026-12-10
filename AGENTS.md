# LeapMotor Mate MCP development

Follow the [development specification](docs/mcp/DEVELOPMENT-SPEC.md) and the phase plan for the PR you are working on.

Before editing shared Mate code, identify the contract you are changing, who owns the state, and every caller. Read the upstream behavior you rely on instead of assuming it, and after the change verify the affected callers, including the browser routes, the poller, and MQTT. Record the design decision and the commands that reproduce your tests in the PR. For a documentation-only change, verify the document and any runtime behavior it relies on.

Put fork changes on branches from `mcp` and open PRs against `mcp`. Keep `main` an exact mirror of upstream.
