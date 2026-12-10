# LeapMotor Mate MCP development

For every development task on the MCP fork, load and apply `pstack:poteto-mode`, `pstack:architect`, and `pstack:blast-radius`. This applies to planning, implementation, review, and upstream integration, including shared Mate code changed for MCP. In Codex, follow the plugin's Codex tool mapping. Report any unavailable skill and the verification it leaves open.

Start with poteto-mode to choose the workflow. Use architect before editing to identify the contract, state owner, and callers. Use blast-radius to check the upstream behavior before relying on it and to verify affected callers after the change, including the browser routes, the poller, and MQTT. Record the design decision and reproducible evidence in the PR. For a documentation-only change, verify the document and any runtime behavior the document relies on.

Follow the [development specification](docs/mcp/DEVELOPMENT-SPEC.md) and the phase plan for your PR. Its [Roles](docs/mcp/DEVELOPMENT-SPEC.md#phases-and-pull-requests) section says which files you may change: a PR agent changes only its own tools, tests, inventory rows, and assigned Mate symbols, and reports anything else to the coordinator.

After any change under `docs/mcp/` or `AGENTS.md`, run `python3 mcp/scripts/check_docs.py .` and fix what it reports.

Put fork changes on branches from `mcp` and open PRs against `mcp`. Keep `main` an exact mirror of upstream.
