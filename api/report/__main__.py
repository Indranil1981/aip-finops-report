"""Local run: python -m report --exports ../sample-export --period 2026-11 --out report.xlsx  (from api/)."""

import argparse
import json
from pathlib import Path

from chargeback.config import Rules, Settings
from chargeback.store import LocalStore

from . import service

p = argparse.ArgumentParser(
    description="Build the chargeback Excel report from a local copy of a FOCUS export."
)
p.add_argument("--exports", required=True)
p.add_argument(
    "--period",
    default="previous-month",
    help="previous-month, month-to-date or YYYY-MM",
)
p.add_argument("--out", default=None)
p.add_argument(
    "--rules", default=Settings.rules_path, help="rules file (default: api/rules.json)"
)
p.add_argument(
    "--usage",
    default=None,
    help="JSON file of measured usage per shared resource (optional)",
)
a = p.parse_args()
usage = json.loads(Path(a.usage).read_text()) if a.usage else None
r = service.generate(
    LocalStore(a.exports), Settings(), Rules.load(a.rules), a.period, usage=usage
)
out = Path(a.out or r.file_name)
out.write_bytes(r.content)
print(
    f"wrote {out} ({len(r.content):,} bytes) for {r.period_label}; reconciles: {r.report['reconciles']}; "
    f"warnings: {len(r.report['warnings'])}"
)
