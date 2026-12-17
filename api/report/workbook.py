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
from datetime import date
from xml.sax.saxutils import escape

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.marker import DataPoint
from openpyxl.chart.series import SeriesLabel
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.properties import CalcProperties

from .mailer import COLOURS, cost_split, share_text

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
            horizontal=spec.get("align"),
            indent=spec.get("indent", 0),
        )  # indent needs a side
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
        self.series, self.title, self.y_format, self.legend = [], None, None, {}

    def add_series(self, spec: dict) -> None:
        self.series.append(spec)

    def set_title(self, spec: dict) -> None:
        self.title = spec.get("name")

    def set_y_axis(self, spec: dict) -> None:
        self.y_format = spec.get("num_format")

    def set_x_axis(self, spec: dict) -> None:
        pass

    def set_legend(self, spec: dict) -> None:
        self.legend = spec

    def build(self, ws) -> BarChart:
        chart = BarChart()
        chart.type, chart.grouping, chart.overlap = "col", "stacked", 100
        chart.title = self.title
        if self.legend.get("none"):
            chart.legend = None
        else:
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
            if s.get("labels"):  # the amount on each bar: small parts stay readable
                chart.series[-1].dLbls = DataLabelList()
                chart.series[-1].dLbls.showVal = True
                chart.series[-1].dLbls.numFmt = self.y_format or "General"
                for flag in (
                    "showSerName",
                    "showCatName",
                    "showLegendKey",
                    "showPercent",
                ):
                    setattr(chart.series[-1].dLbls, flag, False)
            for i, colour in enumerate(
                s.get("colours", [])
            ):  # one colour per bar, as in the email
                point = DataPoint(idx=i)
                point.graphicalProperties.solidFill = colour.lstrip("#")
                chart.series[-1].dPt.append(point)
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
        self.text_indent = add(indent=1, align="left")
        self.text_wrap = add(
            indent=1, align="left", text_wrap=True, valign="top"
        )  # long text that wraps, not overflows
        self.text_top = add(
            valign="top"
        )  # beside wrapping text: lined up with its first line
        self.money_top = add(num_format=MONEY, valign="top")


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
    wrap_cols: set = frozenset(),
    align_top: bool = False,
) -> int:
    """Writes a table with a header, autofilter and an optional SUM total row. Returns the next free row.
    align_top: every cell lines up with the first line of the text that wraps beside it."""
    money, text = (f.money_top, f.text_top) if align_top else (f.money, f.text)
    for c, (h, w) in enumerate(zip(headers, widths)):
        ws.write(top, c, h, f.header)
        ws.set_column(c, c, w)
    for r, row in enumerate(rows, start=top + 1):
        for c, v in enumerate(row):
            ws.write(
                r,
                c,
                v,
                money
                if c in money_cols
                else f.text_wrap
                if c in wrap_cols
                else f.text_indent
                if c in indent_cols
                else text,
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


def method_text(r: dict) -> str:
    """How a shared resource was attributed: its parts when measured, e.g. "charged by usage 63.9%, kept by the platform
    36.1%" (from exact amounts, adding up to 100.0), otherwise the method: "follows <resource>", "kept by the platform"."""
    if r.get("method") == "measured" and len(r.get("methodParts") or []) > 1:
        return ", ".join(f"{p['label']} {p['percent']:g}%" for p in r["methodParts"])
    return r.get("method", "")


def dates_covered(rep: dict, partial: bool) -> str:
    """ "dates covered: 1 Dec 2026 to 15 Dec 2026", from the export's own days, so the report can be compared with Cost
    analysis for exactly the same dates. Month to date, the last day may still be incomplete: Cost Management takes up to
    a day to complete it. "" when the export gives no days."""
    days = sorted(d["day"] for d in rep.get("daily") or [] if d.get("day"))
    if not days:
        return ""

    def text(iso):
        d = date.fromisoformat(iso)
        return f"{d.day} {d:%b %Y}"

    return f"dates covered: {text(days[0])} to {text(days[-1])}" + (
        " (the last day may still be incomplete)" if partial else ""
    )


def export_check_text(rep: dict) -> str:
    """One line: whether the report read the whole export run (against its manifest), and the files' total in both cost
    columns with how it splits, so anyone adding up the export can see exactly what matches what."""
    c = rep.get("exportCheck")
    if not c:
        return ""
    m = c.get("manifest")
    if c.get("complete") is True:
        head = f"Complete: all {m['files']} file(s) and {c['rowsRead']:,} rows listed in the export run's manifest were read."
    elif c.get("complete") is False:
        head = (
            f"Incomplete: {c['rowsRead']:,} rows read, the manifest lists {m.get('rows') or 0:,}"
            + (
                f"; file(s) not found: {', '.join(m['missingFiles'])}"
                if m.get("missingFiles")
                else ""
            )
            + "."
        )
    else:
        head = f"Not verified: the export run has no manifest; {c['rowsRead']:,} rows read."
    parts = [
        f"{label} {c[key]['cost']:,.2f}"
        for key, label in (
            ("otherMonths", "other months"),
            ("otherSubscriptions", "other subscriptions"),
            ("noPeriod", "no charge period"),
        )
        if c[key]["rows"]
    ]
    return (
        f"{head} The files' total: {c['costColumn']} {c['fileTotal']:,.2f} (used here), BilledCost "
        f"{c['fileTotalBilled']:,.2f}"
        + (f"; of which left out: {', '.join(parts)}" if parts else "")
        + "."
    )


def _reconciliation(ws, f, rep: dict, top: int, total_row: int, envs) -> None:
    """Beside the statement (columns I and J): the export file's total, step by step, down to this report and its parts,
    each step a formula, with two checks. Every line adds up to the cent: any rounding cent is carried by the parts left
    out, so the report's own figures stay exactly as shown elsewhere."""
    t, check = rep["totals"], rep.get("exportCheck")
    month = envs["exportTotal"] if envs else t["total"]
    col, row = 8, top
    ws.set_column(col, col, 50)
    ws.set_column(col + 1, col + 1, 14)
    ws.write(row, col, "Reconciliation: the export file to this report", f.header)
    ws.write(row, col + 1, "Amount", f.header)
    row += 1
    ref = {}

    def line(key, label, value, label_fmt, money_fmt, formula=None):
        nonlocal row
        ws.write(row, col, label, label_fmt)
        if formula:
            ws.write_formula(row, col + 1, formula, money_fmt, value)
        else:
            ws.write_number(row, col + 1, value, money_fmt)
        ref[key] = cell(row, col + 1)
        row += 1

    file_total = None
    if check:
        left = [
            check["otherMonths"]["cost"],
            check["otherSubscriptions"]["cost"],
            check["noPeriod"]["cost"],
        ]
        file_total = check["fileTotal"]
        if any(left):  # a rounding cent goes to the largest part left out
            i = max(range(3), key=lambda k: abs(left[k]))
            left[i] = round(left[i] + round(file_total - month - sum(left), 2), 2)
        else:
            file_total = month  # the same rows: no cent can differ
        line(
            "file",
            f"Export file total (every row, {check['costColumn']})",
            file_total,
            f.label,
            f.money,
        )
        line("months", "less: rows of other months", left[0], f.text_indent, f.money)
        line(
            "subs", "less: rows of other subscriptions", left[1], f.text_indent, f.money
        )
        line(
            "noperiod",
            "less: rows with no charge period",
            left[2],
            f.text_indent,
            f.money,
        )
        line(
            "month",
            "The month in the export",
            month,
            f.total_label,
            f.total_money,
            f"={ref['file']}-{ref['months']}-{ref['subs']}-{ref['noperiod']}",
        )
    else:
        line("month", "The month in the export", month, f.total_label, f.total_money)
    if envs:  # one line per column of the Export check sheet's days
        others, this = envs["otherEnvironments"], envs["environment"]
        keys = []
        for key, label in ENV_COLUMNS:
            if key != this:
                line(
                    f"env-{key}",
                    f"less: {label}",
                    others.get(key, 0.0),
                    f.text_indent,
                    f.money,
                )
                keys.append(f"env-{key}")
        unknown = {k: v for k, v in others.items() if k not in dict(ENV_COLUMNS)}
        what = ", ".join([k.upper() for k in unknown] + ["no environment"])
        line(
            "env-other",
            f"less: other or none ({what}; see Notes)",
            round(envs["noEnvironment"] + sum(unknown.values()), 2),
            f.text_indent,
            f.money,
        )
        keys.append("env-other")
        line(
            "report",
            f"This report: {this.upper()}",
            t["total"],
            f.total_label,
            f.total_money,
            f"={ref['month']}-" + "-".join(ref[k] for k in keys),
        )
    else:
        line(
            "report",
            "This report: every environment",
            t["total"],
            f.total_label,
            f.total_money,
            f"={ref['month']}",
        )
    first = row
    line(
        "charged",
        "Charged to use cases",
        t["chargedToUseCases"],
        f.text_indent,
        f.money,
    )
    line(
        "baseline",
        "Kept by the platform: platform cost (platform-baseline)",
        t["platformBaseline"],
        f.text_indent,
        f.money,
    )
    line(
        "kept",
        "Kept by the platform: shared cost not measured",
        t["keptByPlatform"],
        f.text_indent,
        f.money,
    )
    line(
        "awaiting",
        "Awaiting mapping (charged to no one yet)",
        t["awaitingMapping"],
        f.text_indent,
        f.money,
    )
    line(
        "unattributed",
        "Unattributed (no workloadid tag)",
        t["unattributed"],
        f.text_indent,
        f.money,
    )
    parts = f"SUM({cell(first, col + 1)}:{cell(row - 1, col + 1)})"
    total_parts = round(
        t["chargedToUseCases"]
        + t["platformBaseline"]
        + t["keptByPlatform"]
        + t["awaitingMapping"]
        + t["unattributed"],
        2,
    )
    ws.write(row, col, "Check: the parts add up to this report", f.label)
    ws.write_formula(
        row,
        col + 1,
        f'=IF(ROUND({parts}-{ref["report"]},2)=0,"Yes","No")',
        f.label,
        "Yes" if round(total_parts - t["total"], 2) == 0 else "No",
    )
    row += 1
    ws.write(row, col, "Check: this report equals the statement's total", f.label)
    ws.write_formula(
        row,
        col + 1,
        f'=IF(ROUND({ref["report"]}-{cell(total_row, 6)},2)=0,"Yes","No")',
        f.label,
        "Yes" if rep["reconciles"] else "No",
    )
    shown = {
        "month": month,
        "report": t["total"],
        "file": file_total if check else None,
        "otherSubscriptions": left[1] if check else 0.0,
    }
    return {"ref": ref, "shown": shown}


def _resources_sheet(wb, f, rep: dict, period_label: str, recon: dict) -> None:
    """Every resource of the report, from the export: what it is (its readable resource type and service), where its
    cost went, and its resource ID. Each column adds up by formula to the Summary's figure, and the total to this
    report's total."""
    envs, ref = rep.get("environment"), recon["ref"]
    scope = envs["environment"].upper() if envs else "every environment"
    s = wb.add_worksheet("Resources")
    s.write(0, 0, f"Resources: {period_label}", f.title)
    s.write(
        1,
        0,
        f"Every resource in this report ({scope}), from the Cost Management export, and where its cost went. "
        "Each column adds up to the Summary; the resource ID finds the resource in the Azure portal. First and "
        "last day with cost: the first and last day the export has a cost row for the resource, never assumed; "
        "a highlighted last day is before the report's last day, so the resource stopped costing then (for "
        "example, it was deleted or stopped).",
        f.subtitle,
    )
    found = rep.get("resources") or []
    if not found:
        s.write(3, 0, "No resource cost in this report.", f.text)
        return
    headers = [
        "Resource",
        "Part",
        "Resource type",
        "Service",
        "Resource group",
        "Subscription",
        "workloadid tag",
        "Charged to",
        "Also on",
        "Charged to use cases",
        "Kept by the platform",
        "Awaiting mapping",
        "Unattributed",
        "Total",
        "First day with cost",
        "Last day with cost",
        "Resource ID",
    ]
    rows = [
        [
            r["resource"],
            r["part"],
            r["type"],
            r["service"],
            r["resourceGroup"],
            r["subscription"],
            r["workloadid"] or "(none)",
            r["chargedTo"],
            r["alsoOn"],
            r["charged"],
            r["kept"],
            r["awaiting"],
            r["unattributed"],
            r["total"],
            r.get("firstDay", ""),
            r.get("lastDay", ""),
            r["resourceId"],
        ]
        for r in found
    ]
    top = 3
    _table(
        s,
        f,
        top,
        headers,
        rows,
        {9, 10, 11, 12, 13},
        [32, 30, 24, 20, 24, 20, 14, 26, 24, 14, 14, 14, 13, 13, 14, 14, 60],
        total=True,
        wrap_cols={1, 7, 8},
        align_top=True,
    )
    report_last = max((r.get("lastDay") or "" for r in found), default="")
    for i in range(len(rows)):  # each row's total = its parts, by formula
        r = top + 1 + i
        s.write_formula(
            r, 13, f"=SUM({cell(r, 9)}:{cell(r, 12)})", f.money_top, rows[i][13]
        )
        if (
            rows[i][15] and rows[i][15] < report_last
        ):  # stopped costing before the report's last day
            s.write(r, 15, rows[i][15], f.warn)
    total_row = top + 1 + len(rows)
    t = rep["totals"]
    s.write(total_row + 2, 0, "Check: each column is the Summary's figure", f.label)
    s.write_formula(
        total_row + 2,
        9,
        f"=IF(AND(ROUND({cell(total_row, 9)}-Summary!{ref['charged']},2)=0,"
        f"ROUND({cell(total_row, 10)}-Summary!{ref['baseline']}-Summary!{ref['kept']},2)=0,"
        f"ROUND({cell(total_row, 11)}-Summary!{ref['awaiting']},2)=0,"
        f'ROUND({cell(total_row, 12)}-Summary!{ref["unattributed"]},2)=0),"Yes","No")',
        f.label,
        "Yes"
        if (
            round(sum(r[9] for r in rows) - t["chargedToUseCases"], 2) == 0
            and round(
                sum(r[10] for r in rows) - t["platformBaseline"] - t["keptByPlatform"],
                2,
            )
            == 0
            and round(sum(r[11] for r in rows) - t["awaitingMapping"], 2) == 0
            and round(sum(r[12] for r in rows) - t["unattributed"], 2) == 0
        )
        else "No",
    )
    rep.setdefault("_xref", {})["resources"] = (
        s,
        top + 1,
        total_row - 1,
        total_row + 4,
    )
    s.write(
        total_row + 3, 0, "Check: the total is this report's total (Summary)", f.label
    )
    s.write_formula(
        total_row + 3,
        9,
        f'=IF(ROUND({cell(total_row, 13)}-Summary!{ref["report"]},2)=0,"Yes","No")',
        f.label,
        "Yes" if round(sum(r[13] for r in rows) - t["total"], 2) == 0 else "No",
    )
    s.freeze_panes(top + 1, 1)
    s.ws.print_area = f"A1:{cell(total_row + 5, 15)}"  # printed one page wide: the resource IDs stay on screen only


def _resources_cross_checks(f, rep: dict) -> None:
    """On the Resources sheet: the rows marked 'Shared chargeback' add up to that sheet's total, and the rows marked
    'Foundry' to the Foundry sheet's, by formula (each sheet shows the same money from another angle)."""
    xref = rep.pop("_xref", {})
    if "resources" not in xref:
        return
    s, first, last, row = xref["resources"]
    marks, totals = (
        f"{cell(first, 8)}:{cell(last, 8)}",
        f"{cell(first, 13)}:{cell(last, 13)}",
    )
    found = {r["alsoOn"] for r in rep.get("resources") or []}
    for key, mark, label in (
        (
            "shared",
            "Shared chargeback",
            "the rows marked Shared chargeback are that sheet's total",
        ),
        ("foundry", "Foundry", "the rows marked Foundry are the Foundry sheet's total"),
    ):
        here = round(
            sum(r["total"] for r in rep.get("resources") or [] if mark in r["alsoOn"]),
            2,
        )
        if key in xref:
            ref, there = xref[key]
            s.write(row, 0, f"Check: {label}", f.label)
            s.write_formula(
                row,
                9,
                f'=IF(ROUND(SUMPRODUCT(--ISNUMBER(SEARCH("{mark}",{marks})),{totals})-{ref},2)=0,'
                '"Yes","No")',
                f.label,
                "Yes" if round(here - there, 2) == 0 else "No",
            )
            row += 1
        elif any(mark in x for x in found):
            s.write(row, 0, f"Check: {label}", f.label)
            s.write(row, 9, "No", f.label)
            row += 1


def _cents(values: list, target: float) -> list:
    """The values rounded to cents that add up exactly to target (the largest remainders take the odd cents)."""
    if not values:
        return []
    rounded = [round(v, 2) for v in values]
    residual = round((target - sum(rounded)) * 100)
    step = 0.01 if residual > 0 else -0.01
    order = sorted(range(len(values)), key=lambda i: -(values[i] - rounded[i]) / step)
    for k in range(abs(residual)):
        i = order[k % len(order)]
        rounded[i] = round(rounded[i] + step, 2)
    return rounded


ENV_COLUMNS = (("dev", "DEV"), ("qa", "QA"), ("prod", "PROD"))


def _export_check_sheet(wb, f, rep: dict, period_label: str, recon: dict) -> None:
    """The evidence for the export total: the run read, each of its files (rows read, rows in the manifest, totals), and
    each day of the month by environment, every table adding up to the Summary's reconciliation by formula, with how to
    check the figures against the files or Cost analysis."""
    check, envs, t = rep.get("exportCheck"), rep.get("environment"), rep["totals"]
    s = wb.add_worksheet("Export check")
    s.write(0, 0, f"Export check: {period_label}", f.title)
    s.write(
        1,
        0,
        "The export run this report read and its totals, so anyone can check them against the files, or against "
        "Cost analysis (amortised cost, daily, the same subscription and dates). See docs/verify-export-total.md.",
        f.subtitle,
    )
    if not check:
        s.write(
            3,
            0,
            "No export check: this report wasn't built from an export run.",
            f.text,
        )
        return
    ref, shown = recon["ref"], recon["shown"]
    s.write(3, 0, "Run folder", f.label)
    s.write(3, 1, (rep.get("source") or {}).get("run", ""), f.text)
    s.write(4, 0, "Read", f.label)
    s.write(
        4,
        1,
        export_check_text(rep),
        f.warn if rep.get("exportComplete") is False else f.text,
    )

    # each file of the run: its rows (and the manifest's) and totals, adding up to the reconciliation's first line
    files = check.get("fileDetail") or []
    s.write(6, 0, "Files of the run", f.label)
    costs = _cents(
        [x["cost"] for x in files],
        shown["file"] if shown["file"] is not None else check["fileTotal"],
    )
    billed = _cents([x["billed"] for x in files], check["fileTotalBilled"])
    rows = [
        [
            x["file"],
            x["written"],
            x["rows"],
            "" if x["manifestRows"] is None else x["manifestRows"],
            c,
            b,
        ]
        for x, c, b in zip(files, costs, billed)
    ]
    nxt = _table(
        s,
        f,
        7,
        [
            "File",
            "Written",
            "Rows read",
            "Rows in the manifest",
            check["costColumn"],
            "BilledCost",
        ],
        rows,
        {4, 5},
        [34, 22, 14, 20, 16, 16],
        total=True,
    )
    files_total = cell(7 + len(rows) + 1, 4)
    s.write(
        nxt - 1,
        0,
        "Check: the files' total is the Summary's export file total",
        f.label,
    )
    if shown["file"] is not None and "file" in ref:
        s.write_formula(
            nxt - 1,
            5,
            f'=IF(ROUND({files_total}-Summary!{ref["file"]},2)=0,"Yes","No")',
            f.label,
            "Yes" if round(sum(costs) - shown["file"], 2) == 0 else "No",
        )

    # the month's cost by subscription: in this report (AIP_SUBSCRIPTION_IDS) or left out
    subs = check.get("subscriptions") or []
    s.write(nxt + 1, 0, "Subscriptions in the export (the month)", f.label)
    chosen = check.get("subscriptionFilter") or []
    s.write(
        nxt + 1,
        1,
        ("AIP_SUBSCRIPTION_IDS keeps " + ", ".join(chosen))
        if chosen
        else "AIP_SUBSCRIPTION_IDS isn't set: every subscription in the export is in this report",
        f.text,
    )
    inside = [x for x in subs if x["included"]]
    outside = [x for x in subs if not x["included"]]
    sub_rows = [
        [x["name"] or "(no name)", x["id"], x["rows"], c, "Yes"]
        for x, c in zip(inside, _cents([x["cost"] for x in inside], shown["month"]))
    ] + [
        [x["name"] or "(no name)", x["id"], x["rows"], c, "No"]
        for x, c in zip(
            outside, _cents([x["cost"] for x in outside], shown["otherSubscriptions"])
        )
    ]
    sub_top = nxt + 2
    nxt = _table(
        s,
        f,
        sub_top,
        [
            "Subscription",
            "Subscription ID",
            "Rows",
            check["costColumn"],
            "In this report",
        ],
        sub_rows,
        {3},
        [34, 40, 14, 20, 16],
        total=True,
    )
    if sub_rows:
        first_sub, last_sub = sub_top + 1, sub_top + len(sub_rows)
        flags, money = (
            f"{cell(first_sub, 4)}:{cell(last_sub, 4)}",
            f"{cell(first_sub, 3)}:{cell(last_sub, 3)}",
        )
        s.write(
            nxt - 1,
            0,
            "Check: the subscriptions in this report are the month in the export (Summary)",
            f.label,
        )
        s.write_formula(
            nxt - 1,
            5,
            f'=IF(ROUND(SUMIF({flags},"Yes",{money})-Summary!{ref["month"]},2)=0,"Yes","No")',
            f.label,
            "Yes"
            if round(sum(r[3] for r in sub_rows if r[4] == "Yes") - shown["month"], 2)
            == 0
            else "No",
        )
        nxt += 1

    # each day of the month, by environment (the report's own rule: the resource group first)
    top = nxt + 1
    days = check.get("dailyByEnvironment") or []
    this = envs["environment"].upper() if envs else ""
    s.write(
        top,
        0,
        "Each day of the month, by environment"
        + (f" (this report: {this})" if this else ""),
        f.label,
    )
    columns = [*ENV_COLUMNS, ("", "Other or none")]
    exact = {
        key: [
            sum(
                v
                for e, v in d["environments"].items()
                if (e == key if key else e not in dict(ENV_COLUMNS))
            )
            for d in days
        ]
        for key, _ in columns
    }
    if envs:  # the environment summary's figures, as the Summary shows them
        others = envs["otherEnvironments"]
        targets = {
            key: (
                envs["included"] if key == envs["environment"] else others.get(key, 0.0)
            )
            for key, _ in ENV_COLUMNS
        }
        targets[""] = round(
            envs["noEnvironment"]
            + sum(v for k, v in others.items() if k not in dict(ENV_COLUMNS)),
            2,
        )
    else:
        targets = {key: round(sum(exact[key]), 2) for key, _ in columns}
        biggest = max(targets, key=lambda k: abs(targets[k]))
        targets[biggest] = round(
            targets[biggest] + shown["month"] - sum(targets.values()), 2
        )
    split = {key: _cents(exact[key], targets[key]) for key, _ in columns}
    first = top + 2
    table_rows = [
        [
            d["day"],
            round(sum(split[k][i] for k, _ in columns), 2),
            *[split[k][i] for k, _ in columns],
        ]
        for i, d in enumerate(days)
    ]
    _table(
        s,
        f,
        top + 1,
        ["Day", "Every environment", *[label for _, label in columns]],
        table_rows,
        {1, 2, 3, 4, 5},
        [34, 22, 14, 20, 16, 16],
        total=True,
    )
    for i in range(
        len(table_rows)
    ):  # every environment = the environments, by formula, each day
        r = first + i
        s.write_formula(
            r, 1, f"=SUM({cell(r, 2)}:{cell(r, 5)})", f.money, table_rows[i][1]
        )
    total_row = first + len(table_rows)
    row = total_row + 2
    s.write(
        row, 0, "Check: every environment is the month in the export (Summary)", f.label
    )
    s.write_formula(
        row,
        5,
        f'=IF(ROUND({cell(total_row, 1)}-Summary!{ref["month"]},2)=0,"Yes","No")',
        f.label,
        "Yes"
        if round(sum(r[1] for r in table_rows) - shown["month"], 2) == 0
        else "No",
    )
    if envs:
        col = (
            2 + [k for k, _ in ENV_COLUMNS].index(envs["environment"])
            if envs["environment"] in dict(ENV_COLUMNS)
            else 5
        )
        row += 1
        s.write(row, 0, f"Check: {this} is this report (Summary)", f.label)
        s.write_formula(
            row,
            5,
            f'=IF(ROUND({cell(total_row, col)}-Summary!{ref["report"]},2)=0,"Yes","No")',
            f.label,
            "Yes"
            if round(sum(r[col] for r in table_rows) - t["total"], 2) == 0
            else "No",
        )

    row += 2
    s.write(row, 0, "How to check these figures", f.label)
    steps = [
        "1. The files: download the run folder's files and manifest.json from the exports container, and add up the "
        f"{check['costColumn']} column (the PowerShell check in docs/verify-export-total.md): it equals the files' total.",
        "2. Cost analysis: the subscription, Amortized cost, granularity Daily, the same dates: each day equals Every "
        "environment. To check one environment, filter Resource group name by its suffix (-dev, -qa, -prod).",
        "3. A small difference on the last day is the export running before Cost Management completed that day: compare a "
        "report and a download of the same run.",
    ]
    for i, line in enumerate(steps, start=row + 1):
        s.write(i, 0, line, f.text)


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
    covered = dates_covered(rep, partial)
    ws.write(
        1,
        0,
        period_label
        + (" (month to date: figures are not final)" if partial else "")
        + (f" · {covered}" if covered else ""),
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
            "By measured usage only. What can't be measured is kept by the platform; usage that "
            "can't be attributed awaits mapping and is charged to no one",
        ),
    ]
    envs = rep.get("environment")
    if envs:  # row 7, free: nothing refers to rows 3 to 7
        meta.append(
            (
                "Environment",
                f"{envs['environment'].upper()} only (by resource group; else the environment tag, "
                "else the name's suffix)",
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
    if t.get("keptByPlatform"):
        other.append(
            (
                "Kept by the platform (shared, usage per consumer not recorded)",
                t["keptByPlatform"],
            )
        )
    if t.get("awaitingMapping"):
        other.append(
            ("Awaiting mapping (see the Awaiting mapping sheet)", t["awaitingMapping"])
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

    recon = _reconciliation(ws, f, rep, top, total_row, envs)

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
    ws.write(13, 0, "Shared cost charged to use cases by usage", f.text)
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

    _resources_sheet(wb, f, rep, period_label, recon)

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
            "Agent: the resource's agentid tag; for model cost, the Foundry project's agentid tag, or Foundry's agent.name "
            "tag on agent calls. (not agent-specific): the use case's resources without one. "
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
                "Not attributed (no project tag, for example a partner model, or a project without a use "
                "case's workloadid)",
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
    sc = rep.get("sharedChargeback") or {"useCases": [], "resources": []}
    # ---------------------------------------------------------------- Foundry: every Foundry resource and project
    found = rep.get("foundryResources") or []
    s = wb.add_worksheet("Foundry")
    s.write(0, 0, f"Foundry: {period_label}", f.title)
    s.write(
        1,
        0,
        "Every Foundry resource and project: who pays for its cost, and how. A project's cost carries Foundry's "
        "project tag, or the project in its resource name (resource@project).",
        f.subtitle,
    )
    if found:
        _table(
            s,
            f,
            3,
            ["Foundry resource", "Project", "Charged to", "Agent", "How", "Cost"],
            [
                [
                    x["resource"],
                    x["project"] or "(the resource itself)",
                    x["chargedTo"],
                    x["agent"],
                    x["how"],
                    x["cost"],
                ]
                for x in found
            ],
            {5},
            [26, 30, 18, 14, 58, 14],
            total=True,
            wrap_cols={4},
            align_top=True,
        )
        rep.setdefault("_xref", {})["foundry"] = (
            f"Foundry!{cell(3 + len(found) + 1, 5)}",
            round(sum(x["cost"] for x in found), 2),
        )
    else:
        s.write(3, 0, "No Foundry cost this period.", f.text)

    s = wb.add_worksheet("Shared chargeback")
    s.write(0, 0, f"Shared chargeback: {period_label}", f.title)
    s.write(
        1,
        0,
        f"Charged to use cases by measured usage: {sc.get('measuredPercent', 0.0)}% of the shared cost. Kept by "
        f"the platform: {sc.get('keptTotal', 0.0):,.2f}, each reason in the Basis column."
        + (
            f" A further {sc.get('awaitingTotal', 0.0):,.2f} awaits mapping and isn't charged: see Awaiting "
            "mapping."
            if sc.get("awaitingTotal")
            else ""
        ),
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
        ["Resource", "Service", "Method", "Basis", "Shared cost"]
        + [f"Charged to {u}" for u in ucs]
        + (["Kept by the platform"] if kept else [])
        + ["Agent split (measured)"]
    )
    rows = []
    for r in sc["resources"]:
        amounts = {a["workloadid"]: a["amount"] for a in r["allocations"]}
        agents = ", ".join(
            f"{a['agentid']} {a['amount']:,.2f}" for a in r.get("agentAllocations", [])
        )
        basis = r.get("signal", "")
        if r.get("keptReason") and r["keptReason"] != basis:
            basis = f"{basis}. Kept: {r['keptReason'].removeprefix('kept by the platform: ')}"
        rows.append(
            [r["resource"], r["service"], method_text(r), basis, r["cost"]]
            + [amounts.get(u, 0.0) for u in ucs]
            + ([r.get("keptByPlatform", 0.0)] if kept else [])
            + [agents]
        )
    money = set(range(4, 4 + 1 + len(ucs) + (1 if kept else 0)))
    _table(
        s,
        f,
        3,
        headers,
        rows,
        money,
        [34, 20, 30, 60, 14] + [16] * (len(ucs) + (1 if kept else 0)) + [32],
        indent_cols={len(headers) - 1},
    )
    if rows:
        rep.setdefault("_xref", {})["shared"] = (
            f"'Shared chargeback'!{cell(3 + len(rows) + 1, 4)}",
            round(sum(r[4] for r in rows), 2),
        )
    s.freeze_panes(4, 1)

    # ---------------------------------------------------------------- awaiting mapping (its own sheet)
    aw = rep.get("awaitingMapping") or {"total": 0.0, "resources": []}
    s = wb.add_worksheet("Awaiting mapping")
    s.write(0, 0, f"Awaiting mapping: {period_label}", f.title)
    s.write(
        1,
        0,
        "Usage that exists but can't be attributed to a use case yet, because its names don't follow the tagging "
        "standard (section 5.2) or aren't mapped in rules.json. It's charged to no one until it is.",
        f.subtitle,
    )
    if aw["resources"]:
        rows = [
            [
                x["resource"],
                x["service"],
                x["amount"],
                "; ".join(f"{i['item']} {i['percent']:g}%" for i in x["items"]),
                x["reason"][:1].upper() + x["reason"][1:],
                x["fix"],
            ]
            for x in aw["resources"]
        ]
        _table(
            s,
            f,
            3,
            [
                "Resource",
                "Service",
                "Amount",
                "Usage items (share of the resource's usage)",
                "Reason",
                "Fix",
            ],
            rows,
            {2},
            [34, 20, 14, 44, 44, 54],
            wrap_cols={3, 4, 5},
        )
        s.freeze_panes(4, 1)
    else:
        s.write(3, 0, "Nothing awaits mapping this month.", f.text)

    # ---------------------------------------------------------------- tag compliance: the findings by type; then the
    # sheet Tag findings, one row per resource and finding. Called out, never fixed.
    c = rep["compliance"]
    table = rep.get("tagFindingTable") or []
    version = rep.get("tagStandardVersion", "")
    detail = sorted(
        (
            [
                r["resource"],
                r["resourceGroup"],
                x["finding"],
                x["tag"],
                r.get("found", x["found"]),
                r.get("expected", x["expected"]),
                x["section"],
                r["cost"],
            ]
            for x in table
            for r in x["resources"]
        ),
        key=lambda row: (-abs(row[7]), row[0], row[2]),
    )
    s = wb.add_worksheet("Tag compliance")
    s.write(0, 0, f"Tag compliance: {period_label}", f.title)
    s.write(
        1,
        0,
        f"Findings against the tagging standard {version}, largest cost first. The report calls them out; it "
        "never changes tags. Each resource is listed on the sheet Tag findings.",
        f.subtitle,
    )
    s.write(2, 0, "Cost attributed to a workload", f.label)
    s.write_number(2, 1, c["attributedPercent"] / 100.0, f.pct)
    s.write(3, 0, "Cost from resources missing mandatory tags", f.label)
    s.write_number(3, 1, c["costWithMissingTags"], f.money)
    s.write(4, 0, "Mandatory tags checked", f.label)
    s.write(4, 1, ", ".join(c["mandatoryTags"]), f.text)
    s.write(5, 0, "Findings", f.label)
    s.write_number(5, 1, len(table), f.text)
    s.write(6, 0, "Resources with a finding", f.label)
    s.write_number(6, 1, len({row[0] for row in detail}), f.text)
    s.write(8, 0, "Findings by type", f.label)
    if table:
        rows = [
            [
                x["finding"],
                x["tag"],
                x["found"],
                x["expected"],
                x["fix"],
                x["section"],
                len(x["resources"]),
                x["cost"],
            ]
            for x in table
        ]
        _table(
            s,
            f,
            9,
            [
                "Finding",
                "Tag",
                "Found",
                "The standard expects",
                "What to do",
                "Section",
                "Resources",
                "Cost affected",
            ],
            rows,
            {7},
            [44, 18, 18, 32, 44, 9, 11, 14],
            total=False,
            wrap_cols={0, 1, 2, 3, 4},
            align_top=True,
        )
    else:
        s.write(9, 0, "None: the tags follow the standard.", f.text)
    s.set_landscape()
    s.fit_to_pages(1, 0)

    s = wb.add_worksheet("Tag findings")
    s.write(0, 0, f"Tag findings by resource: {period_label}", f.title)
    s.write(
        1,
        0,
        "One row per resource and finding, largest cost first. Use the filters to show one finding, tag or "
        "resource group.",
        f.subtitle,
    )
    if detail:
        _table(
            s,
            f,
            3,
            [
                "Resource",
                "Resource group",
                "Finding",
                "Tag",
                "Found",
                "The standard expects",
                "Section",
                "Cost affected",
            ],
            detail,
            {7},
            [34, 26, 40, 18, 22, 34, 9, 14],
            total=False,
            wrap_cols={0, 1, 2, 3, 4, 5},
            align_top=True,
        )
        s.freeze_panes(4, 1)
    else:
        s.write(3, 0, "No resource has a finding against the tagging standard.", f.text)
    s.set_landscape()
    s.fit_to_pages(1, 0)

    # ---------------------------------------------------------------- notes: where the cost went (a table and a chart),
    # then only the lines that need reading. Definitions and what the report doesn't check are in the README.
    s = wb.add_worksheet("Notes")
    s.write(0, 0, "Notes", f.title)
    src = rep.get("source", {})
    s.write(2, 0, "Data source", f.label)
    s.write(
        2, 1, f"Cost Management export (FOCUS), run folder {src.get('run', '')}", f.text
    )
    s.write(3, 0, "Cost rows used", f.label)
    s.write(3, 1, str(src.get("rows", "")), f.text)
    s.write(4, 0, "Export check", f.label)
    s.write(
        4,
        1,
        export_check_text(rep),
        f.warn if rep.get("exportComplete") is False else f.text,
    )
    s.write(5, 0, "Where the cost went", f.label)
    where = {
        "Charged to use cases": "Summary; By service; Shared chargeback",
        "Kept by the platform": "Shared platform; Shared chargeback (each reason)",
        "Awaiting mapping": "Awaiting mapping",
        "Unattributed": "Tag compliance",
    }
    split = cost_split(rep)
    whole = t["total"] or 0.0
    nxt = _table(
        s,
        f,
        6,
        ["Category", "Amount", "Share of total cost", "Where to look"],
        [
            [label, amount, share_text(amount, whole), where.get(label, "")]
            for label, amount in split
        ],
        {1},
        [34, 16, 14, 46],
        indent_cols={2, 3},
    )
    if split:
        chart = wb.add_chart({"type": "column", "subtype": "stacked"})
        chart.add_series(
            {
                "name": "Amount",
                "categories": ["Notes", 7, 0, 6 + len(split), 0],
                "values": ["Notes", 7, 1, 6 + len(split), 1],
                "colours": [COLOURS.get(label, "#BFBFBF") for label, _ in split],
                "labels": True,
            }
        )
        chart.set_title({"name": "Where the cost went"})
        chart.set_y_axis({"num_format": MONEY})
        chart.set_legend({"none": True})
        s.insert_chart(5, 5, chart, {})
    row = max(nxt, 20)  # below the chart, never under it
    for title, lines, fmt in (
        ("Warnings", rep["warnings"], f.warn),
        ("Policy", rep.get("policy", []), f.text),
    ):
        s.write(row, 0, title, f.label)
        for i, line in enumerate(lines or ["None"], start=row):
            s.write(i, 1, line, fmt if lines else f.text)
        row += max(1, len(lines)) + 1

    _export_check_sheet(wb, f, rep, period_label, recon)
    _resources_cross_checks(f, rep)

    for sheet in wb.worksheets():
        sheet.set_landscape()
        sheet.set_paper(9)  # A4
        sheet.fit_to_pages(
            1, 1 if sheet.name == "Summary" else 0
        )  # Summary on one page; others one page wide

    return wb.save()
