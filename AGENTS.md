# LeapMotor Mate MCP development

Work solo. Do not spawn subagents for implementation or review, even when a skill recommends delegation. Use the plugin's Codex tool mapping.

Follow the [development specification](docs/mcp/DEVELOPMENT-SPEC.md#phases-and-pull-requests), the relevant phase plan and the [implementation checklist](docs/mcp/WORKFLOW.md). Start with `pstack:poteto-mode` and use `pstack:architect` before editing to identify the contract, state owner and callers. Check upstream assumptions and run affected tests as you build. For documentation changes, verify the document and any runtime claims.

At the end of the implementation, run `pstack:blast-radius`, `pstack:thermo-nuclear-review` and `pstack:thermo-nuclear-code-quality-review` on the combined changes. Report any unavailable skill and the verification it leaves open.

After any change under `docs/mcp/` or `AGENTS.md`, run `python3 mcp/scripts/check_docs.py .` and fix what it reports.

Put fork changes on branches from `mcp` and open PRs against `mcp`. Keep `main` an exact mirror of upstream.
