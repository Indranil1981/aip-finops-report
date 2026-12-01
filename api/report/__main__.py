"""Local run: python -m report --exports ../sample-export --period 2026-11 --out report.xlsx  (from api/)."""
import argparse
from pathlib import Path

from chargeback.config import Rules, Settings
from chargeback.store import LocalStore

from . import service

p = argparse.ArgumentParser(description="Build the chargeback Excel report from a local copy of a FOCUS export.")
p.add_argument("--exports", required=True)
p.add_argument("--period", default="previous-month", help="previous-month, month-to-date or YYYY-MM")
p.add_argument("--out", default=None)
a = p.parse_args()
r = service.generate(LocalStore(a.exports), Settings(), Rules.load(Settings.rules_path), a.period)
out = Path(a.out or r.file_name)
out.write_bytes(r.content)
print(f"wrote {out} ({len(r.content):,} bytes) for {r.period_label}; reconciles: {r.report['reconciles']}; "
      f"warnings: {len(r.report['warnings'])}")
