# Instructions for GitHub Copilot

This repository produces the AI Platform chargeback report as an Excel workbook, emailed on a schedule or on demand.

## Design: keep code to a minimum
- **Configuration, not code:** schedules, periods, recipients, sender and sending route live in the Logic App
  (`logicapp/`, one parameter file per report). Never add scheduling, recipient handling or email sending to Python.
- **The only code** is `api/`: the Function App builds the workbook for a period and returns it.
- **The `chargeback` package is shared with the dashboard repository** (aip-finops-chargeback). Change it there
  first and copy it here unchanged, or move both to a shared package. Don't fork it.

## Non-negotiable rules
1. Tags follow the AI Platform Resource Tagging Standard v1.0 (wiki 8.1); `sharedresource` and `chargebackmodel`
   rules are unchanged from the standard.
2. Chargeback rules change only in `api/rules.json` (shared-cost method, Foundry project mapping), through a pull request.
3. Recipients outside `allowedDomain` are always dropped by the Logic App; never remove the filter.
4. Sensitive Logic App steps keep `secureData` on inputs and outputs (the workbook and the function key must not
   appear in run history).
5. No secrets in files: the function key is passed during set-up; production email uses managed identity.
6. Workbook totals are formulas stored with their values (xlsxwriter `write_formula(..., value)`); the statement must
   reconcile to the export total.
7. Run the tests before proposing a change: `python -m unittest discover -s tests -v`.
