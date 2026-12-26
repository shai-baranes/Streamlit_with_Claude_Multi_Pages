"""Display and export the same bounded verification results."""
from dataclasses import asdict
from html import escape
import json

import pandas as pd

from framework.criteria import BLOCKED, EVIDENCE_LIMIT, FAIL, PASS, Verification

STATUS_STYLE = {
    PASS: "background-color:#dcfce7;color:#14532d;font-weight:600",
    FAIL: "background-color:#fee2e2;color:#7f1d1d;font-weight:600",
    BLOCKED: "background-color:#e5e7eb;color:#374151;font-weight:600",
}


def summary(run: Verification) -> pd.DataFrame:
    return pd.DataFrame(
        [(result.name, result.status, result.expected, result.observed,
          None if result.status == BLOCKED else result.violations) for result in run.results],
        columns=["Criterion", "Result", "Expected", "Observed", "Violations"],
    ).astype({"Violations": "Int64"})


def evidence_frame(evidence) -> pd.DataFrame:
    frame = pd.DataFrame(evidence).fillna("")
    for column in ("Earlier row", "Trigger row", "Data row"):
        if column in frame:
            frame[column] = frame[column].map(lambda value: str(int(value)) if value != "" else "")
    return frame


def render_report(run: Verification) -> str:
    return REPORT_START + render_results(run) + REPORT_END


REPORT_START = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Criteria Verification</title>
<style>
body {margin:auto; max-width:1200px; padding:clamp(12px,3vw,32px); font:16px/1.5 system-ui,sans-serif; color:#1e293b}
h1,h2,h3 {line-height:1.2} .table, pre {overflow:auto}
table {width:100%; border-collapse:collapse; font-variant-numeric:tabular-nums; font-size:.92rem}
th,td {padding:.5rem .65rem; text-align:start; border-bottom:1px solid #cbd5e1}
details {margin:.65rem 0} summary {cursor:pointer} .verdict {padding:.25rem .55rem; border-radius:.3rem}
section + section {border-top:2px solid #94a3b8; margin-top:2rem; padding-top:1rem}
</style></head><body>
<h1>Criteria Verification</h1>
"""
REPORT_END = "</body></html>"


def render_results(run: Verification, *, heading="h2", table_id=None) -> str:
    """Render one run inside either the individual or combined document."""
    table = summary(run).style.map(STATUS_STYLE.__getitem__, subset=["Result"]).hide(axis="index")
    if table_id is not None:
        table.set_uuid(table_id)
    result_table = table.format(escape="html", na_rep="").to_html()
    sections = []
    for result in run.results:
        if result.evidence:
            evidence = evidence_frame(result.evidence).to_html(index=False, escape=True, border=0)
            count = f"{len(result.evidence)} of {result.violations:,} violations"
            sections.append(f"<details><summary>{escape(result.name)} · {count}</summary>"
                            f'<div class="table">{evidence}</div></details>')
    rules = escape(json.dumps([asdict(rule) for rule in run.suite.criteria], ensure_ascii=False, indent=2))
    source = escape(run.filename)
    suite = escape(run.suite.name)
    origin = ("unsaved draft" if run.suite.revision == 0 else
              f"{'draft based on revision' if run.draft else 'revision'} {run.suite.revision}")
    rows = f"{run.rows:,} data rows read" if run.rows is not None else "No data rows read"
    return f"""<p>{source} · {suite} · {origin} · {run.timestamp:%Y-%m-%d %H:%M:%S UTC}</p>
<p><strong class="verdict" style="{STATUS_STYLE[run.status]}">{run.status}</strong> · {rows} · Original CSV order</p>
<{heading}>Results</{heading}><div class="table">{result_table}</div>
<{heading}>Evidence</{heading}><p>Up to {EVIDENCE_LIMIT} examples per criterion. Data row numbers exclude headers and metadata.</p>
{''.join(sections) or '<p>No violation examples recorded.</p>'}
<details><summary>Exact suite settings</summary><pre>{rules}</pre></details>"""
