"""Makes the api/ and agent/ packages importable from the tests (no install step needed)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for sub in ("api", "agent", "tools"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)
