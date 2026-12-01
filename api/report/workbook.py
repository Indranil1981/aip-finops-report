"""Writes the chargeback report as a formatted Excel workbook (xlsxwriter).

Totals are real formulas, each stored with its computed value, so the workbook stays consistent if someone
edits it, and previewers that don't recalculate (for example email previews on phones) still show the numbers.
"""
from __future__ import annotations

import io

import xlsxwriter
from xlsxwriter.utility import xl_rowcol_to_cell as cell

MONEY = "#,##0.00"


class _Formats:
    def __init__(self, wb):
        base = {"font_name": "Arial", "font_size": 10}
        add = lambda **kw: wb.add_format({**base, **kw})  # noqa: E731
        self.text = add()
        self.title = add(bold=True, font_size=14)
        self.subtitle = add(italic=True, font_color="#5B6B7A")
        self.label = add(bold=True)
        self.header = add(bold=True, bg_color="#DCE6F0", border=1, text_wrap=True, valign="top")
        self.money = add(num_format=MONEY)
        self.pct = add(num_format="0.00%")
        self.total_label = add(bold=True, top=2)
        self.total_money = add(bold=True, num_format=MONEY, top=2)
        self.total_blank = add(top=2)
        self.sub = add(font_color="#5B6B7A")
        self.sub_money = add(font_color="#5B6B7A", num_format=MONEY)
        self.warn = add(font_color="#8A1F1F")
        self.text_indent = add(indent=1)


def _table(ws, f, top: int, headers: list, rows: list, money_cols: set, widths: list, total: bool = True,
           indent_cols: set = frozenset()) -> int:
    """Writes a table with a header, autofilter and an optional SUM total row. Returns the next free row."""
    for c, (h, w) in enumerate(zip(headers, widths)):
        ws.write(top, c, h, f.header)
        ws.set_column(c, c, w)
    for r, row in enumerate(rows, start=top + 1):
        for c, v in enumerate(row):
            ws.write(r, c, v, f.money if c in money_cols else (f.text_indent if c in indent_cols else f.text))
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


def build(rep: dict, period_label: str, partial: bool) -> bytes:
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True})
    f = _Formats(wb)
    t = rep["totals"]
    cur = rep.get("currency") or ""

    # ---------------------------------------------------------------- Summary
    ws = wb.add_worksheet("Summary")
    ws.set_column(0, 0, 38)
    ws.set_column(1, 6, 16)
    ws.write(0, 0, "AI Platform chargeback report", f.title)
    ws.write(1, 0, period_label + (" (month to date: figures are not final)" if partial else ""), f.subtitle)
    meta = [
        ("Generated", rep["generatedAt"].replace("T", " ")[:16] + " UTC"),
        ("Currency", cur),
        ("Cost type", "Actual (BilledCost)" if rep["costColumn"] == "BilledCost" else "Amortised (EffectiveCost)"),
        ("Shared cost split", "Measured usage where available; otherwise "
         + ("fixed percentages" if rep["sharedCostMethod"] == "fixed" else "in proportion to direct cost")),
    ]
    for i, (k, v) in enumerate(meta, start=3):
        ws.write(i, 0, k, f.label)
        ws.write(i, 1, v, f.text)

    # statement
    top = 15
    headers = ["Use case", "Cost centre", "Direct", "of which Foundry project", "Share of shared cost", "Share %",
               "Total charged"]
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
        ws.write_formula(r, 5, f"=IF({pool_cell}=0,0,{cell(r, 4)}/{pool_cell})", f.pct,
                         (s["sharedShare"] / t["sharedPool"]) if t["sharedPool"] else 0)
        ws.write_formula(r, 6, f"={cell(r, 2)}+{cell(r, 4)}", f.money, round(s["direct"] + s["sharedShare"], 2))
        r += 1
    last_uc = r - 1
    other = [("Kept by the platform (platform-baseline)", t["platformBaseline"]),
             ("Unattributed (no valid workloadid)", t["unattributed"])]
    if t["unallocatedShared"]:
        other.append(("Shared cost not allocated", t["unallocatedShared"]))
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
            value = round(sum(s["direct"] for s in rep["statement"]) + sum(v for _, v in other), 2)
        elif c == 3:
            value = round(sum(s.get("fromFoundryProject", 0.0) for s in rep["statement"]), 2)
        elif c == 4:
            value = round(sum(s["sharedShare"] for s in rep["statement"]), 2)
        else:
            value = round(sum(s["direct"] + s["sharedShare"] for s in rep["statement"]) + sum(v for _, v in other), 2)
        ws.write_formula(total_row, c, f"=SUM({cell(top + 1, c)}:{cell(total_row - 1, c)})", f.total_money, value)
    ws.write(total_row, 5, "", f.total_blank)
    check_row = total_row + 2
    ws.write(check_row, 0, "Total cost in the export", f.label)
    ws.write_number(check_row, 6, t["total"], f.money)
    ws.write(check_row + 1, 0, "Statement reconciles to the export", f.label)
    ws.write_formula(check_row + 1, 6, f'=IF(ROUND({cell(total_row, 6)}-{cell(check_row, 6)},2)=0,"Yes","No")',
                     f.label, "Yes" if rep["reconciles"] else "No")

    # key figures (rows 9-13), linked to the statement where possible; the shared pool sits in B12 (used by Share %)
    ws.write(8, 0, "Key figures", f.label)
    ws.write(9, 0, "Total cost", f.text)
    ws.write_formula(9, 1, f"={cell(total_row, 6)}", f.money, t["total"])
    ws.write(10, 0, "Charged to use cases", f.text)
    if rep["statement"]:
        ws.write_formula(10, 1, f"=SUM({cell(first_uc, 6)}:{cell(last_uc, 6)})", f.money, t["chargedToUseCases"])
    else:
        ws.write_number(10, 1, 0, f.money)
    ws.write(11, 0, "Shared pool (shared-consumption)", f.text)
    ws.write_number(11, 1, t["sharedPool"], f.money)
    ws.write(13, 0, "Shared cost allocated by measured usage", f.text)
    ws.write_number(13, 1, (rep.get("sharedChargeback") or {}).get("measuredPercent", 0.0) / 100.0, f.pct)
    ws.write(12, 0, "Unattributed cost", f.text)
    ws.write_formula(12, 1, f"={cell(last_uc + 2, 2)}" if rep["statement"] else f"={t['unattributed']}", f.money,
                     t["unattributed"])
    ws.freeze_panes(top + 1, 0)

    if rep["statement"]:
        chart = wb.add_chart({"type": "column", "subtype": "stacked"})
        for col, name in ((2, "Direct"), (4, "Share of shared cost")):
            chart.add_series({"name": name, "categories": ["Summary", first_uc, 0, last_uc, 0],
                              "values": ["Summary", first_uc, col, last_uc, col]})
        chart.set_title({"name": "Charged per use case", "name_font": {"name": "Arial", "size": 11}})
        chart.set_y_axis({"num_format": MONEY, "num_font": {"name": "Arial"}})
        chart.set_x_axis({"num_font": {"name": "Arial"}})
        chart.set_legend({"position": "bottom", "font": {"name": "Arial"}})
        ws.insert_chart(check_row + 3, 0, chart, {"x_scale": 1.3, "y_scale": 0.75})

    # ---------------------------------------------------------------- breakdowns
    b = rep["breakdowns"]
    sheets = [
        ("By service", ["Use case", "Service", "Cost"], [[x["workloadid"], x["service"], x["cost"]] for x in b["byService"]], [14, 26, 16]),
        ("By agent", ["Use case", "Agent", "Cost"], [[x["workloadid"], x["agentid"], x["cost"]] for x in b["byAgent"]], [14, 22, 16]),
        ("By environment", ["Workload", "Environment", "Cost"], [[x["workloadid"], x["environment"], x["cost"]] for x in b["byEnvironment"]], [18, 20, 16]),
        ("By cost centre", ["Cost centre", "Cost"], [[x["costcenter"], x["cost"]] for x in b["byCostCenter"]], [22, 16]),
        ("Shared platform", ["Service", "Chargeback model", "Cost"], [[x["service"], x["chargebackmodel"], x["cost"]] for x in b["sharedByService"]], [26, 22, 16]),
    ]
    fd = rep.get("foundry", {})
    for name, headers, rows, widths in sheets:
        s = wb.add_worksheet(name)
        s.write(0, 0, f"{name}: {period_label}", f.title)
        nxt = _table(s, f, 2, headers, rows, {len(headers) - 1}, widths)
        s.freeze_panes(3, 0)
        if name == "Shared platform" and fd.get("sharedFoundryModelCost"):
            # Evidence for the shared-Foundry decision: how much model cost the project tag attributes to use cases.
            s.write(nxt, 0, "Shared Foundry model cost", f.label)
            s.write(nxt + 1, 0, "Charged to use cases through the project tag", f.text)
            s.write_number(nxt + 1, 2, fd["attributedByProjectTag"], f.money)
            s.write(nxt + 2, 0, "Not attributed (no project tag, for example Claude, or an unmapped project)", f.text)
            s.write_number(nxt + 2, 2, fd["notAttributed"], f.money)
            s.write(nxt + 3, 0, "Total model cost on the shared Foundry", f.total_label)
            s.write_formula(nxt + 3, 2, f"={cell(nxt + 1, 2)}+{cell(nxt + 2, 2)}", f.total_money, fd["sharedFoundryModelCost"])
            s.write(nxt + 4, 0, "Share attributed through the project tag", f.label)
            s.write_formula(nxt + 4, 2, f"=IF({cell(nxt + 3, 2)}=0,0,{cell(nxt + 1, 2)}/{cell(nxt + 3, 2)})", f.pct,
                            fd["attributedPercent"] / 100.0)

    # ---------------------------------------------------------------- shared chargeback (per shared resource)
    sc = rep.get("sharedChargeback") or {"useCases": [], "resources": [], "method": rep.get("sharedCostMethod")}
    s = wb.add_worksheet("Shared chargeback")
    s.write(0, 0, f"Shared chargeback: {period_label}", f.title)
    how = "by fixed percentages" if sc.get("method") == "fixed" else "in proportion to each use case's direct cost"
    s.write(1, 0, f"Measured usage allocates {sc.get('measuredPercent', 0.0)}% of the shared cost; the rest is split {how}.", f.subtitle)
    s.write(2, 0, "Foundry rows show only model usage without a project tag; project-tagged usage is charged directly (Summary).", f.subtitle)
    ucs = sc["useCases"]
    headers = ["Resource", "Service", "Method", "Signal", "Shared cost"] + [f"Charged to {u}" for u in ucs] + ["Not allocated", "Agent split (measured)"]
    rows = []
    for r in sc["resources"]:
        amounts = {a["workloadid"]: a["amount"] for a in r["allocations"]}
        agents = ", ".join(f"{a['agentid']} {a['amount']:,.2f}" for a in r.get("agentAllocations", []))
        rows.append([r["resource"], r["service"], r.get("method", "rule"), r.get("signal", ""), r["cost"]]
                    + [amounts.get(u, 0.0) for u in ucs] + [r["unallocated"], agents])
    money = set(range(4, 4 + 1 + len(ucs) + 1))
    _table(s, f, 3, headers, rows, money, [34, 20, 11, 46, 14] + [16] * len(ucs) + [14, 32],
           indent_cols={len(headers) - 1})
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
    rows = [[x["name"] or x["resource"], x["resourceGroup"], ", ".join(x["missingTags"]), x["cost"]] for x in c["resources"]]
    _table(s, f, 6, ["Resource", "Resource group", "Missing tags", "Cost"], rows, {3}, [40, 28, 60, 16])

    # ---------------------------------------------------------------- notes
    s = wb.add_worksheet("Notes")
    s.set_column(0, 0, 34)
    s.set_column(1, 1, 100)
    s.write(0, 0, "Notes", f.title)
    src = rep.get("source", {})
    notes = [
        ("Data source", f"Cost Management export (FOCUS), run folder {src.get('run', '')}"),
        ("Cost rows used", str(src.get("rows", ""))),
        ("Direct cost", "Cost of resources tagged with the use case's workloadid, plus model usage on the shared Foundry "
                        "resource carrying the use case's project tag."),
        ("Shared pool", "Cost of platform-shared resources tagged chargebackmodel = shared-consumption, shared out to use cases."),
        ("Platform baseline", "Cost of platform-shared resources tagged chargebackmodel = platform-baseline, kept by the platform."),
        ("Unattributed", "Cost of resources without a valid workloadid tag (see Tag compliance)."),
        ("Foundry attribution", "Foundry tags model usage with project (and agent.name for agent requests, from November "
                                "2026) for models sold by Azure, including Azure OpenAI. The project tag is a preview "
                                "feature; Claude and partner models aren't attributed to projects and stay in the shared pool."),
        ("Tagging standard", "AI Platform Resource Tagging Standard v1.0 (wiki 8.1)."),
    ]
    for i, (k, v) in enumerate(notes, start=2):
        s.write(i, 0, k, f.label)
        s.write(i, 1, v, f.text)
    row = len(notes) + 3
    s.write(row, 0, "Warnings", f.label)
    for i, w in enumerate(rep["warnings"] or ["None"], start=row):
        s.write(i, 1, w, f.warn if rep["warnings"] else f.text)

    for sheet in wb.worksheets():
        sheet.set_landscape()
        sheet.set_paper(9)          # A4
        sheet.fit_to_pages(1, 1 if sheet.name == "Summary" else 0)   # Summary on one page; others one page wide

    wb.close()
    return buf.getvalue()
