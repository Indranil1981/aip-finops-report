"""Writes the chargeback report as a formatted Excel workbook (openpyxl).

Totals are real formulas, each stored with its computed value, so the workbook stays consistent if someone
edits it, and previewers that don't recalculate (for example email previews on phones) still show the numbers.
openpyxl writes formulas without results, so _Book.save() adds each formula's computed value to the saved file,
and the workbook also asks Excel to recalculate when it's opened.

The small adapter below (_Book, _Sheet, _Chart) offers the calls the report layout uses, so the layout reads as a
plain sequence of cells: write(row, col, value, format), write_formula(row, col, formula, format, value), and so on,
with rows and columns counted from 0.
"""

from __future__ import annotations

import io
import re
import zipfile
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.series import SeriesLabel
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

MONEY = "#,##0.00"


def cell(row: int, col: int) -> str:
    """A1-style reference for a 0-based row and column."""
    return f"{get_column_letter(col + 1)}{row + 1}"


class _Style:
    """A cell format, built from the same keys the report uses (font_name, bold, num_format, top, ...)."""

    def __init__(self, spec: dict):
        def hex_(v):
            return "FF" + v.lstrip("#").upper()

        self.font = Font(
            name=spec.get("font_name"),
            size=spec.get("font_size"),
            bold=spec.get("bold", False),
            italic=spec.get("italic", False),
            color=hex_(spec["font_color"]) if "font_color" in spec else None,
        )
        self.fill = (
            PatternFill("solid", fgColor=hex_(spec["bg_color"]))
            if "bg_color" in spec
            else None
        )
        sides = {}
        if spec.get("border") == 1:
            sides = {k: Side(style="thin") for k in ("left", "right", "top", "bottom")}
        if spec.get("top") == 2:
            sides["top"] = Side(style="medium")
        self.border = Border(**sides) if sides else None
        self.alignment = Alignment(
            wrap_text=spec.get("text_wrap") or None,
            vertical=spec.get("valign"),
            indent=spec.get("indent", 0),
        )
        self.number_format = spec.get("num_format")

    def apply(self, c) -> None:
        c.font = self.font
        if self.fill:
            c.fill = self.fill
        if self.border:
            c.border = self.border
        c.alignment = self.alignment
        if self.number_format:
            c.number_format = self.number_format


class _Chart:
    """A stacked column chart, built when it's inserted (only the options the report uses)."""

    def __init__(self):
        self.series, self.title, self.y_format = [], None, None

    def add_series(self, spec: dict) -> None:
        self.series.append(spec)

    def set_title(self, spec: dict) -> None:
        self.title = spec.get("name")

    def set_y_axis(self, spec: dict) -> None:
        self.y_format = spec.get("num_format")

    def set_x_axis(self, spec: dict) -> None:
        pass

    def set_legend(self, spec: dict) -> None:
        pass

    def build(self, ws) -> BarChart:
        chart = BarChart()
        chart.type, chart.grouping, chart.overlap = "col", "stacked", 100
        chart.title = self.title
        chart.legend.position = "b"
        chart.x_axis.delete = False
        chart.y_axis.delete = False
        if self.y_format:
            chart.y_axis.number_format = self.y_format
        for s in self.series:
            _, r1, c1, r2, c2 = s["values"]
            chart.add_data(
                Reference(
                    ws, min_col=c1 + 1, min_row=r1 + 1, max_col=c2 + 1, max_row=r2 + 1
                )
            )
            chart.series[-1].tx = SeriesLabel(v=s["name"])
        _, r1, c1, r2, c2 = self.series[0]["categories"]
        chart.set_categories(
            Reference(
                ws, min_col=c1 + 1, min_row=r1 + 1, max_col=c2 + 1, max_row=r2 + 1
            )
        )
        chart.width, chart.height = 16.5, 6.5  # cm
        return chart


class _Sheet:
    def __init__(self, ws, cached: dict):
        self.ws, self.cached = ws, cached

    @property
    def name(self) -> str:
        return self.ws.title

    def write(self, row: int, col: int, value, fmt: _Style | None = None) -> None:
        c = self.ws.cell(row=row + 1, column=col + 1)
        c.value = None if value == "" else value
        if isinstance(value, str) and value.startswith("="):
            c.data_type = "s"  # text that starts with "=" stays text, never a formula
        if fmt:
            fmt.apply(c)

    write_number = write

    def write_formula(
        self, row: int, col: int, formula: str, fmt: _Style, value
    ) -> None:
        c = self.ws.cell(row=row + 1, column=col + 1)
        c.value = formula
        if fmt:
            fmt.apply(c)
        self.cached[cell(row, col)] = value

    def set_column(self, first: int, last: int, width: float) -> None:
        for col in range(first, last + 1):
            self.ws.column_dimensions[get_column_letter(col + 1)].width = width

    def set_row(self, row: int, height: float) -> None:
        self.ws.row_dimensions[row + 1].height = height

    def freeze_panes(self, row: int, col: int) -> None:
        self.ws.freeze_panes = cell(row, col)

    def autofilter(self, r1: int, c1: int, r2: int, c2: int) -> None:
        self.ws.auto_filter.ref = f"{cell(r1, c1)}:{cell(r2, c2)}"

    def insert_chart(
        self, row: int, col: int, chart: _Chart, options: dict | None = None
    ) -> None:
        self.ws.add_chart(chart.build(self.ws), cell(row, col))

    def set_landscape(self) -> None:
        self.ws.page_setup.orientation = "landscape"

    def set_paper(self, size: int) -> None:
        self.ws.page_setup.paperSize = size

    def fit_to_pages(self, width: int, height: int) -> None:
        self.ws.sheet_properties.pageSetUpPr.fitToPage = True
        self.ws.page_setup.fitToWidth, self.ws.page_setup.fitToHeight = width, height


class _Book:
    def __init__(self):
        self.wb = Workbook()
        self.wb.remove(self.wb.active)
        self.wb.calculation = CalcProperties(
            fullCalcOnLoad=True
        )  # Excel recalculates when the file opens
        self.sheets: list[_Sheet] = []

    def add_format(self, spec: dict) -> _Style:
        return _Style(spec)

    def add_worksheet(self, name: str) -> _Sheet:
        s = _Sheet(self.wb.create_sheet(name), {})
        self.sheets.append(s)
        return s

    def add_chart(self, spec: dict) -> _Chart:
        return _Chart()

    def worksheets(self) -> list[_Sheet]:
        return self.sheets

    def save(self) -> bytes:
        """Saves the workbook, then stores each formula's computed value next to it in the sheet XML."""
        buf = io.BytesIO()
        self.wb.save(buf)
        src = zipfile.ZipFile(io.BytesIO(buf.getvalue()))
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                m = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", item.filename)
                if m and self.sheets[int(m.group(1)) - 1].cached:
                    data = _store_results(
                        data.decode("utf-8"), self.sheets[int(m.group(1)) - 1].cached
                    ).encode("utf-8")
                dst.writestr(item, data)
        return out.getvalue()


def _store_results(xml: str, cached: dict) -> str:
    """Stores each formula cell's computed value in the sheet XML openpyxl wrote.

    openpyxl writes the empty value differently depending on its XML library: <v></v> with lxml, <v /> without it
    (as on Azure and the pipeline's agents). Every form is handled, as is a cell with no value element at all.
    """

    def fill(m):
        ref, attrs, formula = m.group(1), m.group(2), m.group(3)
        value = cached.get(ref)
        if value is None:
            return m.group(0)
        attrs = re.sub(r'\s+t="[^"]*"', "", attrs)  # the type is set below
        if isinstance(value, str):
            return f'<c r="{ref}"{attrs} t="str"><f>{formula}</f><v>{escape(value)}</v></c>'
        return f'<c r="{ref}"{attrs}><f>{formula}</f><v>{repr(float(value))}</v></c>'

    return re.sub(
        r'<c r="([A-Z]+[0-9]+)"([^>]*?)><f>(.*?)</f>(?:<v>\s*</v>|<v\s*/>)?</c>',
        fill,
        xml,
        flags=re.S,
    )


class _Formats:
    def __init__(self, wb):
        base = {"font_name": "Arial", "font_size": 10}

        def add(**kw):
            return wb.add_format({**base, **kw})

        self.text = add()
        self.title = add(bold=True, font_size=14)
        self.subtitle = add(italic=True, font_color="#5B6B7A")
        self.label = add(bold=True)
        self.header = add(
            bold=True, bg_color="#DCE6F0", border=1, text_wrap=True, valign="top"
        )
        self.money = add(num_format=MONEY)
        self.pct = add(num_format="0.00%")
        self.total_label = add(bold=True, top=2)
        self.total_money = add(bold=True, num_format=MONEY, top=2)
        self.total_blank = add(top=2)
        self.sub = add(font_color="#5B6B7A")
        self.sub_money = add(font_color="#5B6B7A", num_format=MONEY)
        self.warn = add(font_color="#8A1F1F")
        self.text_indent = add(indent=1)


def _table(
    ws,
    f,
    top: int,
    headers: list,
    rows: list,
    money_cols: set,
    widths: list,
    total: bool = True,
    indent_cols: set = frozenset(),
) -> int:
    """Writes a table with a header, autofilter and an optional SUM total row. Returns the next free row."""
    for c, (h, w) in enumerate(zip(headers, widths)):
        ws.write(top, c, h, f.header)
        ws.set_column(c, c, w)
    for r, row in enumerate(rows, start=top + 1):
        for c, v in enumerate(row):
            ws.write(
                r,
                c,
                v,
                f.money
                if c in money_cols
                else (f.text_indent if c in indent_cols else f.text),
            )
    last = top + len(rows)
    if rows:
        ws.autofilter(top, 0, last, len(headers) - 1)
    if total:
        tr = last + 1
        ws.write(tr, 0, "Total", f.total_label)
        for c in range(1, len(headers)):
            if c in money_cols:
                value = round(sum((row[c] or 0) for row in rows), 2)
                formula = f"=SUM({cell(top + 1, c)}:{cell(last, c)})" if rows else "=0"
                ws.write_formula(tr, c, formula, f.total_money, value)
            else:
                ws.write(tr, c, "", f.total_blank)
        return tr + 2
    return last + 2


NOT_CHECKED = [
    "Tags on resource groups, and whether they reach the resources: the export carries each resource's own tags only.",
    "Resources with no cost in the period: they aren't in the export.",
    "Tags as they are today: the report uses each day's tags, as the export records them.",
    "Use cases' cost-centre codes against the use-case register: the codes aren't in rules.json.",
    "Who uses a shared resource where usage isn't measured: that cost is split by the agreed rule (see Policy).",
    "Costs outside this subscription's Cost Management export.",
]


def method_text(r: dict) -> str:
    """How a shared resource was split: "rule", or its parts, e.g. "measured 34.6%, shared by design 65.4%"."""
    cost = r.get("cost") or 0.0
    if r.get("method") == "measured" and r.get(
        "methodParts"
    ):  # from exact amounts, adding up to 100.0
        return ", ".join(f"{p['label']} {p['percent']:g}%" for p in r["methodParts"])
    if r.get("method") != "measured" or not cost or "measuredAmount" not in r:
        return r.get("method", "rule")
    parts = [
        ("measured", r["measuredAmount"]),
        ("shared by design", r.get("sharedByDesignAmount", 0.0)),
        ("rule", r.get("ruleAmount", 0.0)),
    ]
    shown = [
        f"{label} {round(100 * amount / cost, 1):g}%"
        for label, amount in parts
        if abs(amount) >= 0.005
    ]
    return ", ".join(shown) or "measured"


def build(rep: dict, period_label: str, partial: bool) -> bytes:
    wb = _Book()
    f = _Formats(wb)
    t = rep["totals"]
    cur = rep.get("currency") or ""

    # ---------------------------------------------------------------- Summary
    ws = wb.add_worksheet("Summary")
    ws.set_column(0, 0, 38)
    ws.set_column(1, 6, 16)
    ws.write(0, 0, "AI Platform chargeback report", f.title)
    ws.write(
        1,
        0,
        period_label + (" (month to date: figures are not final)" if partial else ""),
        f.subtitle,
    )
    meta = [
        ("Generated", rep["generatedAt"].replace("T", " ")[:16] + " UTC"),
        ("Currency", cur),
        (
            "Cost type",
            "Actual (BilledCost)"
            if rep["costColumn"] == "BilledCost"
            else "Amortised (EffectiveCost)",
        ),
        (
            "Shared cost split",
            "Measured usage where available; otherwise "
            + (
                "fixed percentages"
                if rep["sharedCostMethod"] == "fixed"
                else "in proportion to direct cost"
            ),
        ),
    ]
    envs = rep.get("environment")
    if envs:  # row 7, free: nothing refers to rows 3 to 7
        meta.append(
            (
                "Environment",
                f"{envs['environment'].upper()} only (environment tag, else the name's suffix)",
            )
        )
    for i, (k, v) in enumerate(meta, start=3):
        ws.write(i, 0, k, f.label)
        ws.write(i, 1, v, f.text)

    # statement
    top = 15
    headers = [
        "Use case",
        "Cost centre",
        "Direct",
        "of which Foundry project",
        "Share of shared cost",
        "Share %",
        "Total charged",
    ]
    for c, h in enumerate(headers):
        ws.write(top, c, h, f.header)
    ws.set_row(top, 30)
    r = top + 1
    first_uc = r
    pool_cell = "$B$12"  # shared pool value, written below
    for s in rep["statement"]:
        ws.write(r, 0, s["workloadid"], f.text)
        ws.write(r, 1, s["costcenter"], f.text)
        ws.write_number(r, 2, s["direct"], f.money)
        ws.write_number(r, 3, s.get("fromFoundryProject", 0.0), f.money)
        ws.write_number(r, 4, s["sharedShare"], f.money)
        ws.write_formula(
            r,
            5,
            f"=IF({pool_cell}=0,0,{cell(r, 4)}/{pool_cell})",
            f.pct,
            (s["sharedShare"] / t["sharedPool"]) if t["sharedPool"] else 0,
        )
        ws.write_formula(
            r,
            6,
            f"={cell(r, 2)}+{cell(r, 4)}",
            f.money,
            round(s["direct"] + s["sharedShare"], 2),
        )
        r += 1
    last_uc = r - 1
    other = [
        ("Kept by the platform (platform-baseline)", t["platformBaseline"]),
        ("Unattributed (no valid workloadid)", t["unattributed"]),
    ]
    if t["unallocatedShared"]:
        other.append(("Shared cost not allocated", t["unallocatedShared"]))
    if t.get("keptByPlatform"):
        other.append(
            ("Kept by the platform (measured platform usage)", t["keptByPlatform"])
        )
    for name, value in other:
        ws.write(r, 0, name, f.sub)
        ws.write_number(r, 2, value, f.sub_money)
        ws.write_formula(r, 6, f"={cell(r, 2)}", f.sub_money, value)
        r += 1
    total_row = r
    ws.write(total_row, 0, "Total", f.total_label)
    ws.write(total_row, 1, "", f.total_blank)
    for c in (2, 3, 4, 6):
        if c == 2:
            value = round(
                sum(s["direct"] for s in rep["statement"]) + sum(v for _, v in other), 2
            )
        elif c == 3:
            value = round(
                sum(s.get("fromFoundryProject", 0.0) for s in rep["statement"]), 2
            )
        elif c == 4:
            value = round(sum(s["sharedShare"] for s in rep["statement"]), 2)
        else:
            value = round(
                sum(s["direct"] + s["sharedShare"] for s in rep["statement"])
                + sum(v for _, v in other),
                2,
            )
        ws.write_formula(
            total_row,
            c,
            f"=SUM({cell(top + 1, c)}:{cell(total_row - 1, c)})",
            f.total_money,
            value,
        )
    ws.write(total_row, 5, "", f.total_blank)
    check_row = total_row + 2
    ws.write(check_row, 0, "Total cost in the export", f.label)
    ws.write_number(check_row, 6, t["total"], f.money)
    ws.write(check_row + 1, 0, "Statement reconciles to the export", f.label)
    ws.write_formula(
        check_row + 1,
        6,
        f'=IF(ROUND({cell(total_row, 6)}-{cell(check_row, 6)},2)=0,"Yes","No")',
        f.label,
        "Yes" if rep["reconciles"] else "No",
    )
    if envs:  # below every formula: what this environment's report left out
        others = envs["otherEnvironments"]
        ws.write(check_row + 3, 0, "Left out: other environments", f.label)
        ws.write(
            check_row + 3,
            1,
            ", ".join(f"{k.upper()} {v:,.2f}" for k, v in others.items()) or "none",
            f.text,
        )
        ws.write_number(check_row + 3, 6, round(sum(others.values()), 2), f.money)
        ws.write(check_row + 4, 0, "Left out: no environment (see Notes)", f.label)
        ws.write_number(check_row + 4, 6, envs["noEnvironment"], f.money)
        ws.write(check_row + 5, 0, "Export total, all environments", f.label)
        ws.write_number(check_row + 5, 6, envs["exportTotal"], f.money)

    # key figures (rows 9-13), linked to the statement where possible; the shared pool sits in B12 (used by Share %)
    ws.write(8, 0, "Key figures", f.label)
    ws.write(9, 0, "Total cost", f.text)
    ws.write_formula(9, 1, f"={cell(total_row, 6)}", f.money, t["total"])
    ws.write(10, 0, "Charged to use cases", f.text)
    if rep["statement"]:
        ws.write_formula(
            10,
            1,
            f"=SUM({cell(first_uc, 6)}:{cell(last_uc, 6)})",
            f.money,
            t["chargedToUseCases"],
        )
    else:
        ws.write_number(10, 1, 0, f.money)
    ws.write(11, 0, "Shared pool (shared-consumption)", f.text)
    ws.write_number(11, 1, t["sharedPool"], f.money)
    ws.write(13, 0, "Shared cost allocated by measured usage", f.text)
    ws.write_number(
        13,
        1,
        (rep.get("sharedChargeback") or {}).get("measuredPercent", 0.0) / 100.0,
        f.pct,
    )
    ws.write(12, 0, "Unattributed cost", f.text)
    ws.write_formula(
        12,
        1,
        f"={cell(last_uc + 2, 2)}" if rep["statement"] else f"={t['unattributed']}",
        f.money,
        t["unattributed"],
    )
    ws.freeze_panes(top + 1, 0)

    if rep["statement"]:
        chart = wb.add_chart({"type": "column", "subtype": "stacked"})
        for col, name in ((2, "Direct"), (4, "Share of shared cost")):
            chart.add_series(
                {
                    "name": name,
                    "categories": ["Summary", first_uc, 0, last_uc, 0],
                    "values": ["Summary", first_uc, col, last_uc, col],
                }
            )
        chart.set_title(
            {"name": "Charged per use case", "name_font": {"name": "Arial", "size": 11}}
        )
        chart.set_y_axis({"num_format": MONEY, "num_font": {"name": "Arial"}})
        chart.set_x_axis({"num_font": {"name": "Arial"}})
        chart.set_legend({"position": "bottom", "font": {"name": "Arial"}})
        chart_row = check_row + (
            7 if envs else 3
        )  # below the environment lines, never over them
        ws.insert_chart(chart_row, 0, chart, {"x_scale": 1.3, "y_scale": 0.75})

    # ---------------------------------------------------------------- breakdowns
    b = rep["breakdowns"]

    def largest(x):
        return "; ".join(
            f"{r['resource']} {r['cost']:,.2f}" for r in x.get("largest", [])
        )

    sheets = [
        (
            "By service",
            ["Use case", "Service", "Cost"],
            [[x["workloadid"], x["service"], x["cost"]] for x in b["byService"]],
            [14, 26, 16],
            {2},
            "",
        ),
        (
            "By agent",
            ["Use case", "Agent", "Cost"],
            [[x["workloadid"], x["agentid"], x["cost"]] for x in b["byAgent"]],
            [14, 22, 16],
            {2},
            "Agent: the resource's agentid tag. (not agent-specific): the use case's resources without one. "
            "(no agents): none of the use case's resources carries one.",
        ),
        (
            "By environment",
            ["Workload", "Environment", "Cost"],
            [
                [x["workloadid"], x["environment"], x["cost"]]
                for x in b["byEnvironment"]
            ],
            [18, 20, 16],
            {2},
            "",
        ),
        (
            "By cost centre",
            ["Cost centre", "Cost"],
            [[x["costcenter"], x["cost"]] for x in b["byCostCenter"]],
            [22, 16],
            {1},
            "Every cost row, by its costcenter tag, including resources without a valid workloadid.",
        ),
        (
            "Shared platform",
            ["Service", "Chargeback model", "Cost", "Largest resources"],
            [
                [x["service"], x["chargebackmodel"], x["cost"], largest(x)]
                for x in b["sharedByService"]
            ],
            [26, 22, 16, 80],
            {2},
            "Largest resources: the three costliest resources in each line.",
        ),
    ]
    if rep.get(
        "environment"
    ):  # a one-environment report: every row would say the same environment (Summary)
        sheets = [x for x in sheets if x[0] != "By environment"]
    fd = rep.get("foundry", {})
    for name, headers, rows, widths, money, subtitle in sheets:
        s = wb.add_worksheet(name)
        s.write(0, 0, f"{name}: {period_label}", f.title)
        if subtitle:
            s.write(1, 0, subtitle, f.subtitle)
        nxt = _table(s, f, 2, headers, rows, money, widths)
        s.freeze_panes(3, 0)
        if name == "Shared platform" and fd.get("sharedFoundryModelCost"):
            # Evidence for the shared-Foundry decision: how much model cost the project tag attributes to use cases.
            s.write(nxt, 0, "Shared Foundry model cost", f.label)
            s.write(nxt + 1, 0, "Charged to use cases through the project tag", f.text)
            s.write_number(nxt + 1, 2, fd["attributedByProjectTag"], f.money)
            s.write(
                nxt + 2,
                0,
                "Not attributed (no project tag, for example a partner model, or an unmapped project)",
                f.text,
            )
            s.write_number(nxt + 2, 2, fd["notAttributed"], f.money)
            s.write(nxt + 3, 0, "Total model cost on the shared Foundry", f.total_label)
            s.write_formula(
                nxt + 3,
                2,
                f"={cell(nxt + 1, 2)}+{cell(nxt + 2, 2)}",
                f.total_money,
                fd["sharedFoundryModelCost"],
            )
            s.write(nxt + 4, 0, "Share attributed through the project tag", f.label)
            s.write_formula(
                nxt + 4,
                2,
                f"=IF({cell(nxt + 3, 2)}=0,0,{cell(nxt + 1, 2)}/{cell(nxt + 3, 2)})",
                f.pct,
                fd["attributedPercent"] / 100.0,
            )

    # ---------------------------------------------------------------- shared chargeback (per shared resource)
    sc = rep.get("sharedChargeback") or {
        "useCases": [],
        "resources": [],
        "method": rep.get("sharedCostMethod"),
    }
    s = wb.add_worksheet("Shared chargeback")
    s.write(0, 0, f"Shared chargeback: {period_label}", f.title)
    how = (
        "by fixed percentages"
        if sc.get("method") == "fixed"
        else "in proportion to each use case's direct cost"
    )
    s.write(
        1,
        0,
        f"Measured usage allocates {sc.get('measuredPercent', 0.0)}% of the shared cost; the rest is split {how}.",
        f.subtitle,
    )
    s.write(
        2,
        0,
        "Foundry rows show only model usage without a project tag; project-tagged usage is charged directly (Summary).",
        f.subtitle,
    )
    ucs = sc["useCases"]
    kept = any(r.get("keptByPlatform") for r in sc["resources"])
    headers = (
        ["Resource", "Service", "Method", "Signal", "Shared cost"]
        + [f"Charged to {u}" for u in ucs]
        + (["Kept by the platform"] if kept else [])
        + ["Not allocated", "Agent split (measured)"]
    )
    rows = []
    for r in sc["resources"]:
        amounts = {a["workloadid"]: a["amount"] for a in r["allocations"]}
        agents = ", ".join(
            f"{a['agentid']} {a['amount']:,.2f}" for a in r.get("agentAllocations", [])
        )
        rows.append(
            [
                r["resource"],
                r["service"],
                method_text(r),
                r.get("signal", ""),
                r["cost"],
            ]
            + [amounts.get(u, 0.0) for u in ucs]
            + ([r.get("keptByPlatform", 0.0)] if kept else [])
            + [r["unallocated"], agents]
        )
    money = set(range(4, 4 + 1 + len(ucs) + (1 if kept else 0) + 1))
    _table(
        s,
        f,
        3,
        headers,
        rows,
        money,
        [34, 20, 30, 46, 14] + [16] * (len(ucs) + (1 if kept else 0)) + [14, 32],
        indent_cols={len(headers) - 1},
    )
    s.freeze_panes(4, 1)

    # ---------------------------------------------------------------- tag compliance
    c = rep["compliance"]
    s = wb.add_worksheet("Tag compliance")
    s.write(0, 0, f"Tag compliance: {period_label}", f.title)
    s.write(2, 0, "Cost attributed to a workload", f.label)
    s.write_number(2, 1, c["attributedPercent"] / 100.0, f.pct)
    s.write(3, 0, "Cost from resources missing mandatory tags", f.label)
    s.write_number(3, 1, c["costWithMissingTags"], f.money)
    s.write(4, 0, "Mandatory tags checked", f.label)
    s.write(4, 1, ", ".join(c["mandatoryTags"]), f.text)
    rows = [
        [
            x["name"] or x["resource"],
            x["resourceGroup"],
            ", ".join(x["missingTags"]),
            x["cost"],
        ]
        for x in c["resources"]
    ]
    _table(
        s,
        f,
        6,
        ["Resource", "Resource group", "Missing tags", "Cost"],
        rows,
        {3},
        [40, 28, 60, 16],
    )

    # ---------------------------------------------------------------- notes
    s = wb.add_worksheet("Notes")
    s.set_column(0, 0, 34)
    s.set_column(1, 1, 100)
    s.write(0, 0, "Notes", f.title)
    src = rep.get("source", {})
    notes = [
        (
            "Data source",
            f"Cost Management export (FOCUS), run folder {src.get('run', '')}",
        ),
        ("Cost rows used", str(src.get("rows", ""))),
        (
            "Direct cost",
            "Cost of resources tagged with the use case's workloadid, plus model usage on the shared Foundry "
            "resource carrying the use case's project tag.",
        ),
        (
            "Shared pool",
            "Cost of platform-shared resources tagged chargebackmodel = shared-consumption, shared out to use cases.",
        ),
        (
            "Platform baseline",
            "Cost of platform-shared resources tagged chargebackmodel = platform-baseline, kept by the platform.",
        ),
        (
            "Unattributed",
            "Cost of resources without a valid workloadid tag (see Tag compliance).",
        ),
        (
            "Foundry attribution",
            "Foundry tags model usage with project (and agent.name for agent requests, from November "
            "2026) for models sold by Azure, including Azure OpenAI. The project tag is a preview "
            "feature; partner models aren't attributed to projects and stay in the shared pool.",
        ),
        ("Tagging standard", "AI Platform Resource Tagging Standard v1.0 (wiki 8.1)."),
        (
            "Rounding",
            "Amounts are rounded to the cent. Every total is the sum of the amounts shown, and each amount is "
            "within a cent of its exact value (largest-remainder rounding).",
        ),
    ]
    for i, (k, v) in enumerate(notes, start=2):
        s.write(i, 0, k, f.label)
        s.write(i, 1, v, f.text)
    row = len(notes) + 3
    version = rep.get("tagStandardVersion", "")
    decisions = [
        f"{d['decision']} Owner: {d['owner']}." if d.get("owner") else d["decision"]
        for d in rep.get("openDecisions", [])
    ]
    sections = [
        ("Warnings", rep["warnings"], f.warn),
        (
            f"Tag findings (tagging standard {version})".replace(" ()", ""),
            rep.get("tagFindings", []),
            f.warn,
        ),
        ("Policy", rep.get("policy", []), f.text),
        ("Open decisions", decisions, f.text),
        ("Not checked by this report", NOT_CHECKED, f.text),
    ]
    for title, lines, fmt in sections:
        s.write(row, 0, title, f.label)
        for i, line in enumerate(lines or ["None"], start=row):
            s.write(i, 1, line, fmt if lines else f.text)
        row += max(1, len(lines)) + 1

    for sheet in wb.worksheets():
        sheet.set_landscape()
        sheet.set_paper(9)  # A4
        sheet.fit_to_pages(
            1, 1 if sheet.name == "Summary" else 0
        )  # Summary on one page; others one page wide

    return wb.save()
