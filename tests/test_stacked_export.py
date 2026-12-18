import json
import re
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

from framework import data, grid, stacked_export
from framework.html_export import HtmlReport
from framework.stacked_presets import Preset

PAGE = next((Path(__file__).resolve().parents[1] / "pages").glob("*Enhanced Seconds.py"))


def test_stacked_snapshot_retry_and_session_isolation(monkeypatch):
    documents = []
    render = HtmlReport.document

    def capture(report):
        documents.append(render(report))
        return documents[-1]

    field = 'Δ "</script>'
    preset = Preset("p", 1, "Signals", (field, "unloaded"), (), None)
    monkeypatch.setattr(HtmlReport, "document", capture)
    monkeypatch.setattr(stacked_export.PresetStore, "list", lambda self: [preset])
    for label in ("alpha", "beta"):
        app = AppTest.from_file(str(PAGE))
        app.session_state["df_full"] = pd.DataFrame({
            "% Time": ["1.5", "0.5", "0.5"], field: [label, label, None], "hidden": [3, 2, 1]})
        app.run()
        next(w for w in app.multiselect if w.label == "Select columns to display").set_value([field]).run()
        assert not app.download_button
        assert len(documents) == (0 if label == "alpha" else 1)
        app.session_state[f"legacy:{PAGE.stem}:selected_source_row"] = "1"
        def export():
            next(w for w in app.button if w.label == "Export page as HTML").click().run()
            assert not app.exception
        monkeypatch.setattr(stacked_export, "MAX_INTERACTIVE_EXPORT_MB", 0)
        export()
        assert not app.download_button
        assert any("size limit" in w.value for w in app.warning)
        monkeypatch.setattr(stacked_export, "MAX_INTERACTIVE_EXPORT_MB", 32)
        export()
        assert app.download_button
        html = documents[-1]
        assert "Plotly.newPlot" not in html and field not in html
        assert html.count('class="stacked-report-details"') == 1
        assert html.count('class="report-version"') == 1
        assert html.count('<script type="application/json">') == 1
        assert "Download updated HTML" in html
        assert '"Download SVG", downloadSvg' in html
        assert "Stacked-Values.svg" in html and "image/svg+xml" in html
        data = json.loads(re.search(r'<script type="application/json">(.*?)</script>', html)[1])
        assert data["svgLimitBytes"] == 32 * 1024**2
        assert data["selected"] == [field] and data["source"] == "1"
        assert data["timeColumn"] == "% Time" and data["origin"] == 0.5
        assert data["rows"][0] == ["0", "1.5", label, 3, 1.5]
        assert data["presets"][0]["id"] == "p"
    assert "alpha" not in documents[-1]


def test_stacked_by_all_highlights_only_event_signals_on_each_page(monkeypatch):
    grids = []

    def capture_grid(frame, **kwargs):
        grids.append((frame.copy(), kwargs["gridOptions"]))
        return {"data": frame}

    monkeypatch.setattr(grid, "original_aggrid", capture_grid)
    monkeypatch.setattr(grid, "MAX_PREVIEW", 2)
    app = AppTest.from_file(str(PAGE))
    app.session_state["df_full"] = pd.DataFrame({
        "% Time": [0, .01, .02, .03, .03, .04],
        "A": [0, 0, 1, 1, 2, 2],
        "B": [0, 0, 0, 0, 1, 1],
        "Excluded": [0, 1, 1, 1, 2, 2],
        "Nullable": pd.array([1, None, None, 1, 1, 1], dtype="Float64"),
        "Float": [1.0, 1.0, 1.0, 1.0, 1.0, float("nan")],
    })
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(
        ["A", "B", "Nullable", "Float", "Excluded"]
    ).run()
    next(w for w in app.selectbox if w.label == "View mode").set_value("Stacked by All").run()
    next(w for w in app.multiselect if w.label == "Exclusion rule").set_value(["Excluded"]).run()
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["0", "2"]
    assert options["context"]["stackedChanges"] == {"0": "00", "2": "01"}
    assert {col["field"] for col in options["columnDefs"] if "cellClassRules" in col} == {
        "A", "B", "Float", "Nullable"
    }
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["4", "5"]
    assert frame["Dt [ms]"].tolist() == ["10", "10"]
    assert options["context"]["stackedChanges"] == {"4": "03", "5": "08"}

    next(w for w in app.selectbox if w.label == "View mode").set_value("Full").run()
    assert "context" not in grids[-1][1]
    assert not app.exception


def test_elapsed_origin_and_delta_across_stacking_and_pages(tmp_path, monkeypatch):
    source = tmp_path / "report.csv"
    source.write_text(
        "% Time,Seconds,Power\n"
        "36181.801711,0,off\n"
        "36181.831811,5,off\n"
        "36181.811311,1,on\n"
        "36181.811911,2,on\n"
        "36181.811911,3,on\n"
        "inf,4,off\n"
    )
    dataset = data.load_dataset(source, source.name, ["Seconds", "Power"], seconds_range=(0.010, 0.030))
    grids = []
    def unexpected_scan(*args):
        raise AssertionError("The loaded projection already has the original time reference")

    def capture_grid(frame, **kwargs):
        grids.append((frame.copy(), kwargs["gridOptions"]))
        return {"data": frame, "selected_rows": [{"_source_row": frame.iloc[0]["_source_row"]}]}

    monkeypatch.setattr(data, "inspect_report_time_origin", unexpected_scan)
    monkeypatch.setattr(grid, "original_aggrid", capture_grid)
    monkeypatch.setattr(grid, "MAX_PREVIEW", 2)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset
    app.session_state["df_full"] = dataset.frame
    app.run()
    picker = next(w for w in app.multiselect if w.label == "Select columns to display")
    assert picker.options == ["Seconds", "Power"]
    picker.set_value(["Power"]).run()
    assert not app.exception
    frame, options = grids[-1]
    assert list(frame) == ["_source_row", "Seconds elapsed", "Dt [ms]", "Power"]
    assert frame["Seconds elapsed"].tolist() == [0.010, 0.030]
    assert frame["Dt [ms]"].tolist() == ["-", "21"]
    assert [col["field"] for col in options["columnDefs"] if col.get("pinned") == "left"] == [
        "Seconds elapsed", "Dt [ms]"]
    assert options["defaultColDef"]["sortable"] is False
    # Invalid time readings are already outside the loader's elapsed interval.
    assert not any("Skipped" in warning.value for warning in app.warning)
    assert app.dataframe[0].value["% Time"].tolist() == ["36181.811311"]

    next(w for w in app.selectbox if w.label == "View mode").select("Full").run()
    first_page = grids[-1][0]
    assert first_page["Seconds elapsed"].tolist() == [0.010, 0.010]
    # Both elapsed values display as 0.010, but their original readings differ by 0.6 ms.
    assert first_page["Dt [ms]"].tolist() == ["-", "1"]
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    assert grids[-1][0]["Dt [ms]"].tolist() == ["0", "20"]
    assert not app.exception

def test_column_moves_commit_only_a_complete_order_and_confirm_the_left_anchor(monkeypatch):
    move = {"order": ["B", "A"], "finished": False}

    def capture_grid(frame, **kwargs):
        def dispatch_move():
            kwargs["callback"]({
                "event_data": {
                    "streamlitRerunEventTriggerName": "columnMoved",
                    "finished": move["finished"],
                },
                "columns_state": [{"colId": name} for name in move["order"]],
            })

        st.button("Simulate column drag", on_click=dispatch_move)
        return {"data": frame, "selected_rows": None}

    monkeypatch.setattr(grid, "original_aggrid", capture_grid)
    app = AppTest.from_file(str(PAGE))
    app.session_state["df_full"] = pd.DataFrame({
        "% Time": [0, 1, 2], "A": [1, 1, 1], "B": [1, 2, 3],
    })
    app.run()

    def chooser():
        return next(w for w in app.multiselect if w.label == "Select columns to display")

    def button(label):
        return next(w for w in app.button if w.label == label)

    chooser().set_value(["A", "B"]).run()
    button("Simulate column drag").click().run()
    assert chooser().value == ["A", "B"]
    assert not app.warning

    move.update(order=["A", "unexpected"], finished=True)
    button("Simulate column drag").click().run()
    assert chooser().value == ["A", "B"]
    assert not app.warning

    move["order"] = ["B", "A"]
    button("Simulate column drag").click().run()
    assert any("Change the anchor from A to B" in item.value for item in app.warning)
    assert chooser().value == ["A", "B"]
    button("Keep current order").click().run()
    assert chooser().value == ["A", "B"]
    assert not app.warning

    button("Simulate column drag").click().run()
    button("Change anchor").click().run()
    assert chooser().value == ["B", "A"]
    assert any("Visible rows: 3 / 3" in item.value for item in app.caption)
    assert not app.exception
