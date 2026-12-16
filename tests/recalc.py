"""Recalculates a workbook with LibreOffice, as Excel does when it opens the file, for the tests that check formulas.

LibreOffice normally keeps the values stored in an .xlsx file. Here it runs with a temporary profile set to
recalculate every formula on load, so the copy it writes holds LibreOffice's own results, not the stored ones.
The tests that use this skip where LibreOffice isn't installed (AVAILABLE is False).
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

import openpyxl

SOFFICE = shutil.which("soffice") or shutil.which("libreoffice")
AVAILABLE = SOFFICE is not None
ERRORS = ("#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A")

# LibreOffice setting: recalculate Excel (OOXML) and OpenDocument files on load, always (0).
_PROFILE = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse">
<value>0</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="ODFRecalcMode" oor:op="fuse">
<value>0</value></prop></item>
</oor:items>
"""


def recalculate(
    path: Path, out_dir: Path, timeout: int = 180
) -> tuple[Path, list[str]]:
    """Writes LibreOffice's recalculated copy of `path` into `out_dir`.

    Returns the copy's path and the formula cells whose result is an error, as "Sheet!A1: #DIV/0!".
    """
    path, out_dir = Path(path), Path(out_dir)
    if out_dir.resolve() == path.parent.resolve():
        raise ValueError(
            "out_dir must differ from the workbook's folder: the copy has the same file name"
        )
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as profile:
        user = Path(profile, "user")
        user.mkdir()
        (user / "registrymodifications.xcu").write_text(_PROFILE, encoding="utf-8")
        subprocess.run(
            [
                SOFFICE,
                f"-env:UserInstallation={Path(profile).as_uri()}",
                "--headless",
                "--norestore",
                "--calc",
                "--convert-to",
                "xlsx",
                "--outdir",
                str(out_dir),
                str(path),
            ],
            check=True,
            capture_output=True,
            timeout=timeout,
        )
    copy = out_dir / (path.stem + ".xlsx")
    if not copy.is_file():
        raise RuntimeError(f"LibreOffice wrote no recalculated copy of {path.name}")
    formulas = openpyxl.load_workbook(path)
    values = openpyxl.load_workbook(copy, data_only=True)
    errors = []
    for ws in formulas.worksheets:
        for row in ws.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    result = values[ws.title][c.coordinate].value
                    if isinstance(result, str) and result in ERRORS:
                        errors.append(f"{ws.title}!{c.coordinate}: {result}")
    return copy, errors
