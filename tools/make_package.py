"""Builds the ready-to-publish code package for the Function App: dist/func-azeu-aip-finops-dev-package.zip.

The package holds the api/ folder without local files (.funcignore patterns). Infra publishes it with remote build,
which installs requirements.txt in Azure:
  az functionapp deployment source config-zip -g RG-AZEU-AIP-FINOPS-DEV -n func-azeu-aip-finops-dev \
    --src dist/func-azeu-aip-finops-dev-package.zip --build-remote true
"""

from __future__ import annotations

import argparse
import fnmatch
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = ROOT / "api"


def ignored(rel: Path, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(part, p) for part in rel.parts for p in patterns)


def build(out: Path) -> tuple[Path, int]:
    lines = (API / ".funcignore").read_text().splitlines()
    patterns = [
        line.strip() for line in lines if line.strip() and not line.startswith("#")
    ]
    patterns += ["local.settings*.json", "*.xlsx"]
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(API.rglob("*")):
            rel = f.relative_to(API)
            if f.is_file() and not ignored(rel, patterns):
                z.write(f, rel.as_posix())
                count += 1
    return out, count


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument(
        "--out", default=str(ROOT / "dist" / "func-azeu-aip-finops-dev-package.zip")
    )
    a = p.parse_args()
    path, n = build(Path(a.out))
    print(f"wrote {path} ({n} files, {path.stat().st_size:,} bytes)")
