"""Run shared verification suites against the entire session CSV."""
from pathlib import Path

import pandas as pd
import streamlit

from framework.criteria import BLOCKED, EVIDENCE_LIMIT, FAIL, MAX_RULES, PASS, STARTER, expected_condition, verify
from framework.criteria_editor import dismiss_editor, open_rule, open_save, rule_editor, suite_editor
from framework.criteria_report import STATUS_STYLE, evidence_frame, render_report, summary
from framework.criteria_store import SuiteError, SuiteStore
from framework.state import ui
from utils import render_csv_metadata

streamlit.set_page_config(page_title="Criteria Verification", page_icon="✅", layout="wide")
# streamlit.set_page_config(page_title="Criteria Verification", layout="wide")
st = ui(__file__)
st.title("Criteria Verification")
render_csv_metadata()

dataset = st.session_state.get("dataset")
if dataset is None:
    st.info("Open Load CSV and apply a file before running verification.")
    st.stop()

st.html(Path(__file__).resolve().parents[1] / "framework" / "criteria_editor.css")
st.text(dataset.name)
if criterion_notice := st.session_state.pop("criterion_notice", None):
    st.toast(criterion_notice)


def load_draft(suite):
    st.session_state["draft"] = suite
    st.session_state["base_suite"] = suite
    st.session_state["criteria_selection"] = 0
    st.session_state["criteria_table_revision"] = st.session_state.get("criteria_table_revision", 0) + 1
    dismiss_editor(st)


def show_criteria(draft, current_run):
    results = {result.name: result for result in current_run.results} if current_run else {}
    rows = []
    for rule in draft.criteria:
        result = results.get(rule.name)
        row = {
            "Criterion": rule.name,
            "Enabled": rule.enabled,
            "Expected": result.expected if result is not None else expected_condition(rule),
        }
        if current_run:
            row.update({
                "Result": result.status if result is not None else "Disabled",
                "Violations": result.violations if result is not None and result.status != BLOCKED else None,
            })
        rows.append(row)

    frame = pd.DataFrame(rows)
    if current_run:
        frame = frame.astype({"Violations": "Int64"})
        frame = frame.style.map(STATUS_STYLE.get, subset=["Result"])
        order = ["Criterion", "Result", "Enabled", "Expected", "Violations"]
    else:
        order = ["Criterion", "Enabled", "Expected"]
    revision = st.session_state["criteria_table_revision"]
    # This bounded configuration table must show every criterion, including when the
    # configured CSV preview cap is smaller. Remount to clear stale row indexes.
    table = streamlit.dataframe(
        frame, hide_index=True, column_order=order,
        column_config={
            "Criterion": st.column_config.TextColumn(width="medium"),
            "Expected": st.column_config.TextColumn("Expected condition", width="large"),
            "Enabled": st.column_config.CheckboxColumn(width="small"),
            "Violations": st.column_config.NumberColumn(width="small"),
        },
        key=f"widget:{st.scope}:criteria_table:{revision}",
        on_select="rerun", selection_mode="single-row-required",
        selection_default={"selection": {"rows": [st.session_state["criteria_selection"]]}},
    )
    return table.selection.rows[0] if table.selection.rows else 0


def show_evidence(run, selected, current):
    if not current:
        st.subheader("Previous verification")
    style = {PASS: st.success, FAIL: st.error, BLOCKED: st.info}
    origin = "draft based on revision" if run.draft else "revision"
    message = f"{run.status} · {run.suite.name} · {origin} {run.suite.revision}"
    if run.rows is not None:
        message += f" · {run.rows:,} data rows"
    style[run.status](message)
    results = {result.name: result for result in run.results}
    if not current:
        st.dataframe(summary(run).style.map(STATUS_STYLE.__getitem__, subset=["Result"]), hide_index=True)
        selected = st.selectbox("Inspect previous criterion", list(results), key="inspect")

    if selected in results:
        result = results[selected]
        st.subheader("Evidence")
        st.text(f"{result.name} · {result.observed}")
        if result.evidence:
            st.caption(f"Showing {len(result.evidence):,} of {result.violations:,} violations, "
                       f"up to {EVIDENCE_LIMIT} examples per criterion.")
            st.dataframe(evidence_frame(result.evidence), hide_index=True)
    else:
        st.caption("The selected criterion was disabled for this run.")

    st.download_button("Download HTML report", data=lambda: render_report(run),
                       file_name="criteria-verification.html", mime="text/html", on_click="ignore")


store = SuiteStore()
try:
    suites = {suite.id: suite for suite in [STARTER, *store.list()]}
except SuiteError as error:
    st.warning(str(error))
    suites = {STARTER.id: STARTER}

selected_suite = st.session_state.pop("saved_suite", None)
if selected_suite is not None:
    st.set_widget_value("suite", selected_suite)
with st.container(key="criteria-controls"):
    with st.container(horizontal=True, vertical_alignment="bottom"):
        suite_id = st.selectbox("Suite", list(suites), format_func=lambda key: suites[key].name,
                                key="suite", width=350)
        save = st.button("Save suite") if suite_id != STARTER.id else False
        copy = st.button("Save as new suite")

    saved = suites[suite_id]
    draft = st.session_state.get("draft")
    if (selected_suite is not None or draft is None or draft.id != saved.id
            or (draft == st.session_state.get("base_suite") and draft != saved)):
        load_draft(saved)
        draft = saved
    dirty = draft != st.session_state["base_suite"]
    if dirty:
        st.markdown("**Unsaved changes** · Verification uses the current draft.")
    else:
        st.caption("Built-in suite" if suite_id == STARTER.id else f"Saved revision {draft.revision}")
    if draft.revision != saved.revision:
        st.warning(f"Revision {saved.revision} is available. Reload it to edit the latest saved suite.")
        if st.button("Reload saved suite"):
            load_draft(saved)
            draft = saved
            dirty = False
    if save or copy:
        open_save(st, draft, copy=copy)

    st.caption("Verification reads the entire original CSV in recorded order. Data row numbers exclude metadata and headers.")
    can_run = any(rule.enabled for rule in draft.criteria)
    run_requested = st.button("Run verification", type="primary", disabled=not can_run)
    if not can_run:
        st.caption("Enable at least one criterion to run verification.")

run_record = st.session_state.get("run")
if run_record is not None and run_record[0] != dataset.version:
    st.session_state.pop("run")
    run_record = None
if run_requested:
    try:
        with st.spinner("Reading and verifying the CSV…"):
            run = verify(dataset, draft, draft=dirty)
    except (ValueError, OSError) as error:
        st.error(f"Verification could not finish. {error}")
    else:
        run_record = dataset.version, run
        st.session_state["run"] = run_record

run = run_record[1] if run_record else None
current = run is not None and run.suite == draft and run.draft == dirty
if run is not None and not current:
    st.warning("These results use the previous configuration. Run verification again to refresh them.")

st.subheader("Criteria")
actions = st.container(horizontal=True)
st.caption("Select a row to edit its criterion or inspect its verification evidence.")
selected = show_criteria(draft, run if current else None)
with actions:
    if st.button("Add criterion", disabled=len(draft.criteria) >= MAX_RULES):
        open_rule(st)
    if st.button("Edit selected criterion"):
        open_rule(st, selected)

if run is not None:
    show_evidence(run, draft.criteria[selected].name, current)

dialog = st.session_state.get("dialog")
if dialog is not None:
    titles = {
        "add": "Add criterion", "edit": "Edit criterion",
        "copy": "Save as new suite", "save": "Save suite",
    }

    @st.dialog(titles[dialog], width="medium", on_dismiss=lambda: dismiss_editor(st))
    def edit_dialog():
        if dialog in {"add", "edit"}:
            rule_editor(st, draft, dataset)
        else:
            suite_editor(st, draft, store, copy=dialog == "copy")

    edit_dialog()
