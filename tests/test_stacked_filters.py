"""Column filters must operate on stacked events across pages, in the live grid and reports."""
import json
from pathlib import Path
import re

import pandas as pd
from streamlit.testing.v1 import AppTest

from framework import grid
from framework.html_export import HtmlReport
from framework.stacked_filters import choices, checklist_columns, matching_rows


PAGE = next((Path(__file__).resolve().parents[1] / "pages").glob("2*Stacked_Values.py"))


def test_choice_types_search_blanks_and_other_columns():
    table = pd.DataFrame({
        "Code": [1., 2., None, 2.],
        "State": ["A", "B", "B", "A"],
        "Fraction": [1., 2., 2.5, None],
        "Flag": [True, False, True, False],
    })
    assert checklist_columns(None, table, list(table)) == ["Code", "State", "Flag"]
    rules = {"Code": {"all": False, "values": [None, 1]},
             "State": {"all": True, "values": ["A"]}}
    assert table.index[matching_rows(table, rules)].tolist() == [2]
    request = dict(column="Code", query="", offset=0, id="open")
    reply = json.loads(choices(table, rules, request))
    assert reply["values"] == [2, None] and reply["rule"] == rules["Code"]
    request.update(query="blank")
    assert json.loads(choices(table, rules, request))["values"] == [None]


def test_float_thresholds_ignore_blanks_and_equality_and_combine_with_checklists():
    table = pd.DataFrame({
        "Reading": pd.Series([-1.25, None, 0.5, 2.75, 3.5], dtype="Float64"),
        "State": ["ON", "ON", "ON", "ON", "OFF"],
    })
    rules = {"Reading": {"operator": "lt", "threshold": 0.5}}
    assert table.index[matching_rows(table, rules)].tolist() == [0]
    rules["Reading"]["operator"] = "gt"
    rules["State"] = {"all": False, "values": ["ON"]}
    assert table.index[matching_rows(table, rules)].tolist() == [3]
    request = dict(column="State", query="", offset=0, id="other")
    assert json.loads(choices(table, rules, request))["values"] == ["ON", "OFF"]


def test_cross_page_choices_keep_numeric_ids_and_literal_csv_text():
    big = 2**60
    table = pd.DataFrame({"Code": range(big, big + 1300), "Text": ["::JSCODE::"] * 1300})
    request = dict(column="Code", query="", offset=0, id="first")
    response = json.loads(choices(table, {}, request))
    assert response["more"] and len(response["values"]) == 100
    request.update(query=str(big + 1299))
    value, = json.loads(choices(table, {}, request))["values"]
    mask = matching_rows(table, {"Code": {"all": False, "values": [value]}})
    assert table.index[mask].tolist() == [1299]
    request.update(column="Text", query="")
    reply = choices(table, {}, request)
    assert "::JSCODE::" not in reply and json.loads(reply)["values"] == ["::JSCODE::"]


def test_checklists_retime_after_stacking_and_export_the_complete_history(monkeypatch):
    grids, documents = [], []
    original = HtmlReport.document

    def capture(report):
        documents.append(original(report))
        return documents[-1]

    def grid_capture(frame, **kwargs):
        grids.append((frame.copy(), kwargs))
        return {}

    monkeypatch.setattr(grid, "original_aggrid", grid_capture)
    monkeypatch.setattr(grid, "MAX_PREVIEW", 1)
    monkeypatch.setattr(HtmlReport, "document", capture)
    app = AppTest.from_file(str(PAGE), default_timeout=12)
    app.session_state["df_full"] = pd.DataFrame({
        "% Time": [0, .0101, .0107, .0307],
        "State": ["OFF", "ON", "OFF", "ON"],
        "Mode": [0, 1, 2, 2],
        "Reading": [0., 1., 2., 3.2],
    })
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(
        ["State", "Mode", "Reading"]
    ).run()
    next(w for w in app.selectbox if w.label == "View mode").set_value("Stacked by All").run()
    rule = {"all": False, "values": ["ON"]}
    key = f"legacy:{PAGE.stem}:"
    app.session_state[key + "column_filters"] = {"State": rule}
    app.session_state[key + "selected_source_row"] = "0"
    app.run()
    assert not app.exception
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["1"]
    assert frame["Dt [ms]"].tolist() == ["-"]
    assert app.session_state[key + "selected_source_row"] is None
    cols = {col["field"]: col.get("filter") for col in options["gridOptions"]["columnDefs"]}
    assert cols["State"] == cols["Mode"] == "stackedChecklist"
    reading = next(col for col in options["gridOptions"]["columnDefs"] if col["field"] == "Reading")
    assert cols["Reading"] == "stackedChecklist"
    assert reading["filterParams"]["stackedFloat"] and not reading["filterParams"]["stackedList"]
    assert not any(cols[field] for field in ["Dt [ms]", "Seconds elapsed"])
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["3"]
    assert frame["Dt [ms]"].tolist() == ["21"]
    # Mode changed on the hidden row. Its change bit must stay off on the visible row.
    assert options["gridOptions"]["context"]["stackedChanges"] == {"3": "05"}
    next(w for w in app.multiselect if w.label == "Exclusion rule").set_value(["Reading"]).run()
    comparison = {"operator": "gt", "threshold": 3.1}
    app.session_state[key + "column_filters"] = {"State": rule, "Reading": comparison}
    app.run()
    assert not app.exception
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["3"]
    assert frame["Dt [ms]"].tolist() == ["-"]
    assert options["gridOptions"]["context"]["stackedChanges"] == {"3": "01"}
    next(w for w in app.button if w.label == "Export page as HTML").click().run()
    assert not app.exception
    report, = documents
    payload = json.loads(re.search(r'<script type="application/json">(.*?)</script>', report)[1])
    assert len(payload["rows"]) == 4
    assert payload["filters"] == [["State", rule], ["Reading", comparison]]
    assert "Reading" in payload["floats"] and payload["exclusions"] == ["Reading"]
    assert "Reading" not in payload["checklists"]
    next(w for w in app.button if w.label == "Clear all filters").click().run()
    assert not app.exception and app.session_state[key + "column_filters"] == {}
