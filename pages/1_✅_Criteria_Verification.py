"""Run shared verification suites against the entire session CSV."""
from pathlib import Path

import pandas as pd
import streamlit

from framework.criteria import BLOCKED, EVIDENCE_LIMIT, FAIL, MAX_RULES, PASS, STARTER, Suite, expected_condition, verify
from framework.criteria_editor import (delete_suite_editor, dismiss_editor, open_remove, open_rule, open_save,
                                       removed_criteria, rule_editor, suite_editor)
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


NEW_SUITE = Suite("unsaved", 0, "New suite", ())


def load_draft(suite):
    st.session_state["draft"] = suite
    st.session_state["base_suite"] = suite
    st.session_state["criterion_origins"] = tuple(range(len(suite.criteria)))
    st.session_state["criteria_selection"] = 0 if suite.criteria else None
    st.session_state["criteria_table_revision"] = st.session_state.get("criteria_table_revision", 0) + 1
    dismiss_editor(st)


def show_criteria(draft, current_run):
    if not draft.criteria:
        st.info("This suite has no criteria. Add a criterion to get started.")
        return None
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
    origin = ("unsaved draft" if run.suite.revision == 0 else
              f"{'draft based on revision' if run.draft else 'revision'} {run.suite.revision}")
    message = f"{run.status} · {run.suite.name} · {origin}"
    if run.rows is not None:
        message += f" · {run.rows:,} data rows read"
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
store_available = True
try:
    suites = {suite.id: suite for suite in [STARTER, *store.list()]}
except SuiteError as error:
    st.warning(str(error))
    suites = {STARTER.id: STARTER}
    store_available = False

selected_suite = st.session_state.pop("saved_suite", None)
if selected_suite in suites:
    load_draft(suites[selected_suite])
    st.set_widget_value("suite", selected_suite)
if st.session_state.pop("new_suite_requested", False):
    load_draft(NEW_SUITE)
    st.set_widget_value("suite", NEW_SUITE.id)

draft = st.session_state.get("draft")
choices = {key: suite.name for key, suite in suites.items()}
if draft is not None and draft.id not in suites:
    # Keep a private draft selectable even after another session removes its
    # shared suite, or when the store is temporarily unavailable.
    label = (f"{draft.name} (unsaved)" if draft.id == NEW_SUITE.id else
             f"{draft.name} ({'deleted' if store_available else 'unavailable'})")
    while label in choices.values():
        label += " · draft"
    choices[draft.id] = label

with st.container(key="criteria-controls"):
    with st.container(horizontal=True, vertical_alignment="bottom"):
        suite_id = st.selectbox("Suite", list(choices), format_func=lambda key: choices[key],
                                key="suite", width=350)
        saved = suites.get(suite_id)
        can_save = suite_id == NEW_SUITE.id or (saved is not None and suite_id != STARTER.id)
        save = st.button("Save suite") if can_save else False
        new = st.button("New suite")
        copy = st.button("Save as new suite")
        delete = st.button("Delete suite", disabled=saved is None or suite_id == STARTER.id)

    if saved is not None and (draft is None or draft.id != saved.id
            or (not delete and not st.session_state.get("dialog")
                and draft == st.session_state.get("base_suite") and not removed_criteria(st, draft)
                and draft != saved)):
        load_draft(saved)
        draft = saved
    dirty = draft != st.session_state["base_suite"] or bool(removed_criteria(st, draft))
    unsaved = suite_id == NEW_SUITE.id
    if unsaved:
        st.caption("New suite · Save suite to share it with other sessions.")
    elif saved is None:
        st.warning("The saved suite is unavailable. You can keep working on this draft and save it under a new name.")
    elif dirty:
        st.markdown("**Unsaved changes** · Verification uses the current draft.")
    else:
        st.caption("Built-in suite" if suite_id == STARTER.id else f"Saved revision {draft.revision}")
    if saved is not None and draft.revision != saved.revision:
        st.warning(f"Revision {saved.revision} is available. Reload it to edit the latest saved suite.")
        if st.button("Reload saved suite"):
            load_draft(saved)
            draft = saved
            dirty = False
    if new:
        if dirty:
            st.session_state["dialog"] = "new"
        else:
            st.session_state["new_suite_requested"] = True
            st.rerun()
    elif delete and saved is not None and draft.revision == saved.revision:
        st.session_state["dialog"] = "delete"
    elif save or copy:
        open_save(st, draft, copy=copy or unsaved)

    st.caption("Linked elements’ pair uses the loaded time interval. Other criteria use the full CSV. "
               "Data row numbers follow the original CSV and exclude metadata and headers.")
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
            run = verify(dataset, draft, draft=dirty or unsaved)
    except (ValueError, OSError) as error:
        st.error(f"Verification could not finish. {error}")
    else:
        run_record = dataset.version, run
        st.session_state["run"] = run_record

run = run_record[1] if run_record else None
current = run is not None and run.suite == draft and run.draft == (dirty or unsaved)
if run is not None and not current:
    st.warning("These results use the previous configuration. Run verification again to refresh them.")

st.subheader("Criteria")
actions = st.container(horizontal=True)
if draft.criteria:
    st.caption("Select a row to edit, remove or inspect its verification evidence.")
selected = show_criteria(draft, run if current else None)
with actions:
    if st.button("Add criterion", disabled=len(draft.criteria) >= MAX_RULES):
        open_rule(st)
    if st.button("Edit selected criterion", disabled=selected is None) and selected is not None:
        open_rule(st, selected)
    if st.button("Delete selected criterion", disabled=selected is None) and selected is not None:
        open_remove(st, selected)

if run is not None:
    show_evidence(run, draft.criteria[selected].name if selected is not None else None, current)

dialog = st.session_state.get("dialog")
if dialog is not None:
    titles = {
        "add": "Add criterion", "edit": "Edit criterion",
        "copy": "Save as new suite", "save": "Save suite",
        "remove": "Delete criterion", "delete": "Delete suite", "new": "New suite",
    }

    @st.dialog(titles[dialog], width="medium", on_dismiss=lambda: dismiss_editor(st))
    def edit_dialog():
        if dialog in {"add", "edit", "remove"}:
            rule_editor(st, draft, dataset, store)
        elif dialog == "delete":
            delete_suite_editor(st, store)
        elif dialog == "new":
            st.text("Starting a new suite will discard your unsaved draft changes.")
            with st.container(horizontal=True):
                if st.button("Discard and start new", type="primary"):
                    st.session_state["new_suite_requested"] = True
                    dismiss_editor(st)
                    st.rerun()
                if st.button("Cancel"):
                    dismiss_editor(st)
                    st.rerun()
        else:
            suite_editor(st, draft, store, copy=dialog == "copy")

    edit_dialog()
