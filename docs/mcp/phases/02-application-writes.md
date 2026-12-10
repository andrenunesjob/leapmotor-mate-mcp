# Phase 2. Application writes

Land the confirmation flow in PR 06 first. PRs 07 and 08 can proceed in parallel once their dependencies land. PR 07 owns charge-record changes. PR 08 owns prices and configuration. Agree on the shared charge-type and pricing interfaces before either edits overlapping functions in `web/main.py` or `web/db_reader.py`. [Shared operation boundaries](../DEVELOPMENT-SPEC.md#shared-operation-boundaries)

| Landing order | Branch | Depends on | Handoff |
| --- | --- | --- | --- |
| 06 | `feature/06-confirmation` | 01 | Confirmation tokens and config for PRs 07–12 |
| 07 | `feature/07-history-maintenance-writes` | 03, 04, 06 | Typed record updates and import outcomes for PR 12 |
| 08 | `feature/08-pricing-configuration` | 03, 05, 06 | Price, wallbox, and settings writes for PRs 11 and 12 |

## PR 06. Confirmation through the agent

- [ ] Implement both flows in the [main spec](../DEVELOPMENT-SPEC.md#confirmation-through-the-agent). Use elicitation when the client declares the capability: send a confirm request with the summary, normalized values, and target during the tool call, run the operation only on accept, and return `cancelled` on decline or dismiss. Treat a lost connection while waiting as a decline. Refuse the token flow for a bearer token created with `--elicitation-only`.
- [ ] For clients without elicitation, a call without a token to an operation that needs confirmation validates and normalizes the request, sends nothing, and returns `confirmation_required` with a one-line summary, the normalized values, the target, and a token. The token is bound to the agent, tool, target, and a hash of the normalized values, expires after five minutes, and works once.
- [ ] Read each operation's default rule from `catalog.py` and apply the `[confirm]` overrides from `config.toml` by operation ID. A config change takes effect without a restart. Record each confirmation request, accept, decline, and token use in the audit log.
- [ ] Implement `mate_get_audit_log` with paging, filters by agent, tool, outcome, and time, and the `admin` scope.
- [ ] Test elicitation accept, decline, dismiss, and a dropped connection with the fake MCP client from PR 01. Owner-run: repeat accept and decline once with Grok Bot after PR 01b. Test a bearer token limited to elicitation calling from a client without it. Test an expired token, a reused token, a token with a changed value, a token from another agent, a token after the agent's bearer token is revoked, and an operation whose rule changes from required to not required.

## PR 07. History and maintenance writes

- [ ] Own validated trip, charge, fuel, and maintenance writes, and route the browser handlers through the same domain logic. For trip notes and metadata, resolve the owned merged parent and apply the patch in one transaction. Omission keeps a value, null clears it, and `false` stores One-Pedal off. Keep Mate's accepted values and length limits. MCP trip merge stays local. The cloud energy conversion is a separate tool. [Trip handlers](../../../web/main.py) · [Trip and charge storage](../../../web/db_reader.py)
- [ ] Check every merged member's ownership in the write transaction. Confirm a detected refuel by inserting the purchase and consuming the detection in one transaction. Keep dismissal tombstones and the maintenance visit transaction. [Fuel storage](../../../web/db_reader.py) · [Maintenance operations](../../../web/maintenance.py)
- [ ] CSV import: the call without a token returns the preview from Mate's parser and matching rules (rows to add, odometers to update, unchanged, rejected) and the token. Reject rows that match two charges equally and rows that compete for the same charge. Import the remaining valid rows together. A matched row may replace an odometer and keeps cost, type, and SoC. [Charge parser](../../../web/charge_import.py)
- [ ] Test on two cars with the browser on the other car: omitted and cleared fields, mixed valid and ambiguous CSV rows, concurrent edits, a refuel failure between insert and consume, and merges and deletes with and without a token. Match the outcomes of the [trip log tests](../../../tests/test_a_trip_carries_its_drivers_log_fields.py) and [charge import tests](../../../tests/test_charge_import.py).

## PR 08. Prices and configuration

- [ ] Own typed writes for rates, bands, cost modes, dynamic and custom-kWh sensors, charging places, wallbox settings, entity mapping, keywords, Auto Home, wallbox profiles (save, load, delete), and every Settings card. Scope named places and battery capacity to the vehicle. Keep the active-profile rate snapshot and marker behavior when mappings change. Do not change Mate's price calculations. [Costs and Settings handlers](../../../web/main.py) · [Pricing and charge-type logic](../../../web/db_reader.py)
- [ ] Make secret fields (MQTT, ABRP, ntfy, geocoder and charger-locator keys, Home Assistant token) write-only. Tools report configured or not configured and never return a value.
- [ ] When Auto Home or the default Home price is turned on, report how many charges were priced and the total. Protect confirmed, manual, and free costs, including confirmed siblings of a pending merged charge.
- [ ] Test that confirmed and manual costs stay unchanged after rate changes, that profiles load and delete through MCP, that a provider outage on a connection test returns `integration_unavailable`, and that no response or log contains a synthetic secret. Run the [Auto Home regressions](../../../tests/test_auto_home.py) and [wallbox profile regressions](../../../tests/test_wallbox_profiles.py).

## Exit gate

Run `python -m pytest -q mcp/tests` and the upstream regressions for each domain. Through the real Docker entry on disposable data, run one record edit, one confirmed delete, and one settings change, and check the before and after rows and the audit log. Each delivered inventory entry has a test for its scope, target, and confirmation rule. [Verification](../DEVELOPMENT-SPEC.md#verification-and-release)
