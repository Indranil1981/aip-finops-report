"""Makes the app (api/) and the test helpers (tests/) importable, whichever runner runs the tests."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for sub in ("api", "tests"):
    p = str(ROOT / sub)
    if p not in sys.path:
        sys.path.insert(0, p)
