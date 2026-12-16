# Instructions for GitHub Copilot

This repository produces the AI Platform chargeback report as an Excel workbook, emailed on a schedule or on demand.

## Design: keep code to a minimum
- **Configuration, not code:** schedules, periods, recipients, sender and the mail server are app settings
  (`REPORT_*`, `SMTP_*`). Never hard-code any of them.
- **One Function App** (`api/`): timer, send-now and download functions. Their logic lives in `report/endpoints.py`
  (no Azure dependency, fully tested); `function_app.py` only connects it to triggers. Email is `report/mailer.py`.
- **The `chargeback` package is shared with the dashboard repository** (aip-finops-chargeback). Change it there
  first and copy it here unchanged, or move both to a shared package. Don't fork it.

## Non-negotiable rules
1. Tags follow the AI Platform Resource Tagging Standard v1.0 (wiki 8.1); `sharedresource` and `chargebackmodel`
   rules are unchanged from the standard.
2. Chargeback rules change only in `api/rules.json` (Foundry project and agent mapping, usage mapping, the tagging
   standard's allowed values), through a pull request.
3. Recipients outside `REPORT_ALLOWED_DOMAIN` are always dropped (`mailer.filter_recipients`); never remove the filter.
4. Logs carry counts and status only: never recipient addresses, never cost figures.
5. No secrets in files or settings: SMTP credentials are Key Vault references; the function key is never committed.
6. Workbook totals are formulas stored with their values (`write_formula(..., value)` in `report/workbook.py`, which
   uses openpyxl: xlsxwriter is refused by the company proxy); the statement must reconcile to the export total.
7. Run the tests and code checks before proposing a change: `uv run pytest` and `uv run pre-commit run --all-files`.
