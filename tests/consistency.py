"""Cross-sheet consistency audit: every figure the workbook shows in more than one place must be the same, to the cent.

audit(book, rep) reads a workbook (values as shown, after recalculation) and returns the list of disagreements, each a
plain sentence naming the two places and both figures; an empty list means every cross-check agrees.
"""

from collections import defaultdict


def _find(ws, col, text, start=1):
    for r in range(start, ws.max_row + 1):
        if ws.cell(r, col).value == text:
            return r
    return None


def _table(ws, header_first: str, ncols: int, start=1):
    """The rows of the table whose header's first cell is header_first, until its Total row (or a blank), and the Total
    row's values."""
    top = _find(ws, 1, header_first, start)
    if top is None:
        return [], None
    rows, r = [], top + 1
    while ws.cell(r, 1).value not in (None, "Total"):
        rows.append([ws.cell(r, c).value for c in range(1, ncols + 1)])
        r += 1
    total = (
        [ws.cell(r, c).value for c in range(1, ncols + 1)]
        if ws.cell(r, 1).value == "Total"
        else None
    )
    return rows, total


def _money(v):
    return round(float(v or 0), 2)


def audit(book, rep) -> list:
    problems = []

    def same(a, b, what):
        if _money(a) != _money(b):
            problems.append(f"{what}: {_money(a):.2f} against {_money(b):.2f}")

    t = rep["totals"]
    summary = book["Summary"]

    # ---- the Summary: statement, key figures and the reconciliation
    st_top = _find(summary, 1, "Use case")
    st_rows, st_total = [], None
    r = st_top + 1
    while summary.cell(r, 1).value not in (None, "Total"):
        st_rows.append([summary.cell(r, c).value for c in range(1, 8)])
        r += 1
    st_total = [summary.cell(r, c).value for c in range(1, 8)]
    statement = {row[0]: row for row in st_rows}
    use_cases = [s["workloadid"] for s in rep["statement"]]
    charged_total = sum(_money(statement[u][6]) for u in use_cases if u in statement)
    same(st_total[6], t["total"], "Summary statement total vs the report's total")
    same(
        summary["B10"].value,
        st_total[6],
        "Key figure 'Total cost' vs the statement total",
    )
    same(
        summary["B11"].value,
        charged_total,
        "Key figure 'Charged to use cases' vs the statement's use cases",
    )
    rec_top = _find(summary, 9, "Reconciliation: the export file to this report")
    rec = {}
    for rr in range(rec_top + 1, summary.max_row + 1):
        label = summary.cell(rr, 9).value
        if not label:
            break
        rec[label] = summary.cell(rr, 10).value
    report_line = next(k for k in rec if k.startswith("This report"))
    same(
        rec[report_line],
        st_total[6],
        "Reconciliation 'This report' vs the statement total",
    )
    same(
        rec["Charged to use cases"],
        charged_total,
        "Reconciliation 'Charged to use cases' vs the statement",
    )
    same(
        rec["Kept by the platform: platform cost (platform-baseline)"],
        t["platformBaseline"],
        "Reconciliation platform cost",
    )
    same(
        rec["Kept by the platform: shared cost not measured"],
        t["keptByPlatform"],
        "Reconciliation kept (not measured)",
    )
    same(
        rec["Awaiting mapping (charged to no one yet)"],
        t["awaitingMapping"],
        "Reconciliation awaiting mapping",
    )
    same(
        rec["Unattributed (no workloadid tag)"],
        t["unattributed"],
        "Reconciliation unattributed",
    )
    for label in (
        "Check: the parts add up to this report",
        "Check: this report equals the statement's total",
    ):
        if rec.get(label) != "Yes":
            problems.append(f"Summary: '{label}' says {rec.get(label)}")

    # ---- Resources: columns, total, and each resource against the other sheets
    res = book["Resources"]
    res_rows, res_total = _table(res, "Resource", 15)
    same(
        res_total[9],
        rec["Charged to use cases"],
        "Resources 'Charged to use cases' column vs the reconciliation",
    )
    same(
        res_total[10],
        _money(rec["Kept by the platform: platform cost (platform-baseline)"])
        + _money(rec["Kept by the platform: shared cost not measured"]),
        "Resources 'Kept by the platform' column",
    )
    same(
        res_total[11],
        rec["Awaiting mapping (charged to no one yet)"],
        "Resources 'Awaiting mapping' column",
    )
    same(
        res_total[12],
        rec["Unattributed (no workloadid tag)"],
        "Resources 'Unattributed' column",
    )
    same(res_total[13], rec[report_line], "Resources total vs this report")
    for row in res_rows:
        if _money(row[13]) != round(sum(_money(row[c]) for c in (9, 10, 11, 12)), 2):
            problems.append(
                f"Resources {row[0]} {row[1] or ''}: total {row[13]} isn't the sum of its columns"
            )
    for x in range(1, res.max_row + 1):
        label = str(res.cell(x, 1).value or "")
        if label.startswith("Check") and res.cell(x, 10).value != "Yes":
            problems.append(f"Resources: '{label}' says {res.cell(x, 10).value}")
    per_resource = defaultdict(
        lambda: [0.0, 0.0, 0.0, 0.0]
    )  # its shared-pool rows: charged, kept, awaiting, total
    for row in res_rows:
        if "Shared chargeback" in str(
            row[8] or ""
        ):  # compare like with like: the rows that sheet shows
            acc = per_resource[row[0]]
            for i, c in enumerate((9, 10, 11, 13)):
                acc[i] += _money(row[c])

    # Shared chargeback: each shared resource's cost and split
    sc = book["Shared chargeback"]
    hdr = _find(sc, 1, "Resource")
    headers = [sc.cell(hdr, c).value for c in range(1, sc.max_column + 1)]
    cost_col = headers.index("Shared cost")
    charged_cols = [
        i for i, h in enumerate(headers) if str(h or "").startswith("Charged to ")
    ]
    kept_col = (
        headers.index("Kept by the platform")
        if "Kept by the platform" in headers
        else None
    )
    sc_rows, sc_total = _table(sc, "Resource", len(headers), hdr - 1)
    for row in sc_rows:
        name = row[0]
        charged = sum(_money(row[i]) for i in charged_cols)
        kept = _money(row[kept_col]) if kept_col is not None else 0.0
        got = per_resource.get(name)
        if got is None:
            problems.append(
                f"Shared chargeback lists {name}, the Resources sheet doesn't"
            )
            continue
        same(
            got[0],
            charged,
            f"{name}: charged to use cases, Resources vs Shared chargeback",
        )
        same(
            got[1],
            kept,
            f"{name}: kept by the platform, Resources vs Shared chargeback",
        )
        same(
            got[0] + got[1],
            row[cost_col],
            f"{name}: shared cost (charged and kept), Resources vs Shared chargeback",
        )
    for i in charged_cols:
        u = headers[i][len("Charged to ") :]
        if u in statement:
            same(
                sc_total[i],
                statement[u][4],
                f"Shared chargeback 'Charged to {u}' total vs the statement's share",
            )

    # Awaiting mapping: each resource
    aw = book["Awaiting mapping"]
    aw_hdr = _find(aw, 1, "Resource")
    if aw_hdr:
        aw_headers = [aw.cell(aw_hdr, c).value for c in range(1, aw.max_column + 1)]
        amount_col = next(
            i
            for i, h in enumerate(aw_headers)
            if str(h or "") in ("Amount", "Awaiting mapping", "Cost")
        )
        aw_rows, aw_total = _table(aw, "Resource", len(aw_headers), aw_hdr - 1)
        for row in aw_rows:
            got = per_resource.get(row[0])
            same(
                got[2] if got else 0.0,
                row[amount_col],
                f"{row[0]}: awaiting mapping, Resources vs Awaiting mapping",
            )
        if aw_total:
            same(
                aw_total[amount_col],
                t["awaitingMapping"],
                "Awaiting mapping total vs the Summary",
            )

    # Foundry: each resource and project, and through-project charges against the statement
    fd_rows, fd_total = _table(book["Foundry"], "Foundry resource", 6)
    by_project = defaultdict(float)
    for row in fd_rows:
        project = "" if row[1] == "(the resource itself)" else row[1]
        by_project[(row[0], project)] += _money(row[5])
    res_foundry = defaultdict(float)
    for row in res_rows:
        if "Foundry" in str(row[8] or ""):
            part = "" if row[1] in (None, "", "(no project)") else row[1]
            res_foundry[(row[0], part)] += _money(row[13])
    for key in sorted(set(by_project) | set(res_foundry)):
        same(
            res_foundry.get(key, 0.0),
            by_project.get(key, 0.0),
            f"Foundry {key[0]} {key[1] or '(no project)'}: Resources vs Foundry sheet",
        )
    through = defaultdict(float)
    for row in fd_rows:
        if row[4] == "Through the project's workloadid tag":
            through[row[2]] += _money(row[5])
    for u in use_cases:
        same(
            through.get(u, 0.0),
            statement[u][3],
            f"{u}: Foundry 'through the project' vs the statement",
        )

    # The breakdowns
    _, total = _table(book["By cost centre"], "Cost centre", 2)
    same(total[1], t["total"], "By cost centre total vs the report's total")
    direct_total = sum(_money(statement[u][2]) for u in use_cases if u in statement)
    _, total = _table(book["By service"], "Use case", 3)
    if total:
        same(total[2], direct_total, "By service total vs the statement's direct cost")
    _, total = _table(book["By agent"], "Use case", 3)
    if total:
        same(total[2], direct_total, "By agent total vs the statement's direct cost")
    _, total = _table(book["Shared platform"], "Service", 4)
    if total:
        same(
            total[2],
            _money(t["platformBaseline"]) + _money(t["sharedPool"]),
            "Shared platform total vs the Summary",
        )

    # Export check: files, days by environment, against the reconciliation
    ex = book["Export check"]
    _, files_total = _table(ex, "File", 6)
    if files_total:
        same(
            files_total[4],
            rec.get("Export file total (every row, EffectiveCost)"),
            "Export check files vs the reconciliation",
        )
    subs, _ = _table(ex, "Subscription", 5)
    if subs:
        same(
            sum(_money(r[3]) for r in subs if r[4] == "Yes"),
            rec["The month in the export"],
            "Export check subscriptions in this report vs the month in the export",
        )
        same(
            sum(_money(r[3]) for r in subs if r[4] == "No"),
            rec.get("less: rows of other subscriptions", 0.0),
            "Export check subscriptions left out vs the reconciliation",
        )
    _, days_total = _table(ex, "Day", 6)
    if days_total:
        same(
            days_total[1],
            rec["The month in the export"],
            "Export check 'Every environment' vs the month in the export",
        )
    for x in range(1, ex.max_row + 1):
        label = str(ex.cell(x, 1).value or "")
        if label.startswith("Check") and ex.cell(x, 6).value != "Yes":
            problems.append(f"Export check: '{label}' says {ex.cell(x, 6).value}")
    return problems
