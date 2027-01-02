import json
import re
import shutil
import subprocess

import pytest
from pathlib import Path

import pandas as pd
import streamlit as st
from streamlit.testing.v1 import AppTest

from framework import data, grid, stacked_export
from framework.html_export import HtmlReport
from framework.stacked_presets import Preset

PAGE = Path(__file__).resolve().parents[1] / "pages" / "2_📚_Stacked_Values.py"


def test_stacked_snapshot_retry_and_session_isolation(monkeypatch, tmp_path, operational_report):
    documents = []
    render = HtmlReport.document

    def capture(report):
        documents.append(render(report))
        return documents[-1]

    field = 'Δ "</script>'
    preset = Preset("p", 1, "Signals", (field, "unloaded"), (), None)
    monkeypatch.setattr(HtmlReport, "document", capture)
    monkeypatch.setattr(stacked_export.PresetStore, "list", lambda self: [preset])
    stamp, entries = operational_report
    for label, preamble in (("alpha", stamp), ("beta", "")):
        app = AppTest.from_file(str(PAGE))
        frame = pd.DataFrame({
            "% Time": ["1.5", "0.5", "0.5"], field: [label, label, None], "hidden": [3, 2, 1]})
        source = tmp_path / f"{label}.csv"
        source.write_text(preamble + frame.to_csv(index=False), encoding="utf-8")
        dataset = data.load_dataset(source, source.name, list(frame))
        app.session_state["dataset"] = dataset
        app.session_state["df_full"] = dataset.frame
        app.run()
        next(w for w in app.multiselect if w.label == "Select columns to display").set_value([field]).run()
        assert not app.download_button
        assert len(documents) == (0 if label == "alpha" else 1)
        next(w for w in app.selectbox if w.label == "View mode").select("Full").run()
        app.session_state[f"legacy:{PAGE.stem}:first_source_row"] = "0"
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
        header = html.split("<body>")[1].split('<section class="report-chart"')[0]
        assert header.startswith("<h1>📚 Stacked Values</h1>")
        assert '<details' not in header and 'class="report-version"' in header
        if preamble:
            assert html.count('<aside class="csv-metadata">') == 1
            assert re.findall(r"<li>(.*?)</li>", header) == list(entries)
            assert header.index("</aside>") < header.index('class="report-version"')
        else:
            assert '<aside class="csv-metadata">' not in html
        assert 'class="stacked-report-details"' not in html
        assert html.count('class="report-version"') == 1
        assert html.count('<script type="application/json">') == 1
        assert "Download updated HTML" in html
        assert ".stacked-measurement:has(> strong)" in html
        assert '"Download SVG", downloadSvg' in html
        assert "Stacked-Values.svg" in html and "image/svg+xml" in html
        payload = json.loads(re.search(r'<script type="application/json">(.*?)</script>', html)[1])
        assert payload["svgLimitBytes"] == 32 * 1024**2
        assert payload["selected"] == [field] and payload["source"] == "1"
        assert payload["firstSource"] == "0"
        assert payload["timeColumn"] == "% Time" and payload["origin"] == 0.5
        # The CSV loader adds Seconds elapsed before the export's raw time value.
        assert payload["rows"][0] == ["0", "1.5", label, 3, 1.0, 1.5]
        assert payload["presets"][0]["id"] == "p"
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
    assert frame["_source_row"].tolist() == ["0", "1"]
    assert options["context"]["stackedChanges"] == {"0": "00", "1": "04"}
    assert {col["field"] for col in options["columnDefs"] if "cellClassRules" in col} == {
        "A", "B", "Float", "Nullable"
    }
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["2", "3"]
    assert options["context"]["stackedChanges"] == {"2": "01", "3": "04"}
    next(w for w in app.number_input if w.label == "Grid page").set_value(3).run()
    frame, options = grids[-1]
    assert frame["_source_row"].tolist() == ["4", "5"]
    assert frame["Dt [ms]"].tolist() == ["0", "10"]
    assert options["context"]["stackedChanges"] == {"4": "03", "5": "08"}

    next(w for w in app.selectbox if w.label == "View mode").set_value("Full").run()
    assert "stackedChanges" not in grids[-1][1].get("context", {})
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
        return {"data": frame}

    monkeypatch.setattr(data, "inspect_report_time_origin", unexpected_scan)
    monkeypatch.setattr(grid, "original_aggrid", capture_grid)
    monkeypatch.setattr(grid, "MAX_PREVIEW", 2)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset
    app.session_state["df_full"] = dataset.frame
    app.run()
    picker = next(w for w in app.multiselect if w.label == "Select columns to display")
    assert picker.options == ["Seconds", "Power"]
    app.session_state[f"legacy:{PAGE.stem}:selected_source_row"] = str(dataset.frame.index[1])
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


@pytest.mark.parametrize(("end", "duration"), [
    (1.0999, "1000 ms"),
    (1.1, "1000 ms"),
    (1.1001, "1000 ms (1 s)"),
    (1.105, "1005 ms (1.005 s)"),
    (1.334, "1234 ms (1.234 s)"),
    (60.0999, "60000 ms (60 s)"),
    (60.1, "60000 ms (60 s)"),
    (60.1001, "60000 ms (60 s, 1 min 0 s)"),
    (61.3, "61200 ms (61.2 s, 1 min 1.2 s)"),
    (75.532, "75432 ms (75.432 s, 1 min 15.432 s)"),
    (120.0999, "120000 ms (120 s, 2 min 0 s)"),
])
def test_pair_duration_thresholds(end, duration, monkeypatch):
    monkeypatch.setattr(grid, "original_aggrid", lambda frame, **kwargs: {})
    app = AppTest.from_file(str(PAGE))
    app.session_state["df_full"] = pd.DataFrame({"% Time": [.1, end], "Power": [0, 1]})
    app.run()
    app.session_state[f"legacy:{PAGE.stem}:first_source_row"] = "1"
    app.session_state[f"legacy:{PAGE.stem}:selected_source_row"] = "0"
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(["Power"]).run()
    assert not app.exception
    line = next(w.value for w in app.markdown if "Δt =" in w.value)
    assert 'class="stacked-measurement"' in line and "background-color: #fef3c7" in line
    assert f"Δt = {duration}</strong> ·" in line


def test_pair_precision_click_order_paging_and_filtering(monkeypatch):
    def capture_grid(frame, **kwargs):
        def pick(rows):
            kwargs["callback"]({"selected_sources": rows})

        st.button("Pick pair", on_click=pick, args=(["3", "1"],))
        st.button("Pick tie", on_click=pick, args=(["2", "1"],))
        st.button("Clear pair", on_click=pick, args=([],))
        return {"data": frame}

    monkeypatch.setattr(grid, "original_aggrid", capture_grid)
    monkeypatch.setattr(grid, "MAX_PREVIEW", 2)
    app = AppTest.from_file(str(PAGE))
    app.session_state["df_full"] = pd.DataFrame({
        "% Time": [0., .0101, .0101, .0107], "Power": [0, 1, 2, 3], "Extra": [4, 5, 6, 7],
    })
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(["Power"]).run()

    def click(label):
        next(w for w in app.button if w.label == label).click().run()
        assert not app.exception

    click("Pick tie")
    assert any("Δt = 0 ms" in w.value for w in app.markdown)
    click("Pick pair")
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    assert any("Δt = 1 ms</strong> · 0.01 s → 0.011 s" in w.value for w in app.markdown)
    assert app.dataframe[0].value["Extra"].tolist() == [7, 5]
    app.session_state[f"legacy:{PAGE.stem}:column_filters"] = {"Power": {"all": False, "values": [3]}}
    app.run()
    assert app.dataframe[0].value["Extra"].tolist() == [7]
    assert not any("Δt =" in w.value for w in app.markdown)
    click("Clear pair")
    assert not app.dataframe


@pytest.mark.skipif(shutil.which("node") is None, reason="JavaScript runtime unavailable")
def test_stacked_selection_in_both_renderers():
    script = (PAGE.parents[1] / "framework" / "stacked_selection.js").read_text(encoding="utf8") + """
    const equal = require("node:assert/strict").deepEqual;
    for (const modifier of [{ctrlKey:true}, {metaKey:true}]) {
      const a = stackedSelection([], "a", {});
      const pair = stackedSelection(a, "b", modifier);
      equal(pair, ["a", "b"]);
      equal(stackedSelection(pair, "a", modifier), ["b"]);
      equal(stackedSelection(pair, "b", modifier), a);
      equal(stackedSelection(pair, "c", modifier), ["c"]);
      equal(stackedSelection(pair, "c", {}), ["c"]);
      equal(stackedSelection(pair, "b", {}), ["b"]);
      equal(stackedSelection(a, "a", modifier), []);
    }
    """
    subprocess.run(["node", "-e", script], check=True)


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


@pytest.fixture(params=["\n", "\r\n"], ids=["LF", "CRLF"])
def blank_signal_dataset(tmp_path, request):
    source = tmp_path / "blank-signals.csv"
    rows = [
        "% Time,Reading,State,Hidden",
        "0,,,",             # valid time alone, before baseline
        "1,10,ON,other",
        "2,,,",             # delimiter-only signals
        "3, ,  ,other",     # whitespace, but non-displayed data
        "4,10,ON,other",    # same as previous usable row
        "5,,ON,other",      # genuinely partial change (real -> null)
        "6, ,ON,other",     # same partial row
        "7,10,ON,other",    # null -> real
        "8,10,OFF,other",   # non-anchor change
        "9,,,",             # blank gap
        "10,0,OFF,other",   # zero is a value, not a blank
        ",,,",              # invalid time remains omitted in every mode
    ]
    raw = (request.param.join(rows) + request.param).encode("utf-8")
    source.write_bytes(raw)
    return data.load_dataset(source, source.name, ["Reading", "State", "Hidden"]), raw


def test_blank_signal_rows_are_skipped_before_stacking_but_kept_in_full(blank_signal_dataset, monkeypatch):
    active, raw = blank_signal_dataset
    before = active.frame.copy(deep=True)
    grids = []

    def capture(frame, **kwargs):
        grids.append((frame.copy(), kwargs["gridOptions"]))
        return {"data": frame}

    monkeypatch.setattr(grid, "original_aggrid", capture)
    app = AppTest.from_file(str(PAGE), default_timeout=10)
    app.session_state["dataset"] = active
    app.session_state["df_full"] = active.frame
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(
        ["Reading", "State"]
    ).run()
    for mode, ids, deltas in [
        ("Stacked by Left", ["1", "5", "7", "10"], ["-", "4000", "2000", "3000"]),
        ("Stacked by All", ["1", "5", "7", "8", "10"], ["-", "4000", "2000", "1000", "2000"]),
        ("Full", [str(i) for i in range(11)], ["-"] + ["1000"] * 10),
    ]:
        next(w for w in app.selectbox if w.label == "View mode").select(mode).run()
        frame, options = grids[-1]
        assert frame["_source_row"].tolist() == ids
        assert frame["Dt [ms]"].tolist() == deltas
        if mode == "Stacked by All":
            assert options["context"]["stackedChanges"] == {
                "1": "00", "5": "01", "7": "01", "8": "02", "10": "01",
            }
        assert not app.exception
    assert active.source.read_bytes() == raw
    pd.testing.assert_frame_equal(active.frame, before)


@pytest.mark.skipif(shutil.which("node") is None, reason="JavaScript runtime unavailable")
def test_offline_stacked_events_match_null_rules(blank_signal_dataset):
    active, _ = blank_signal_dataset
    frame = active.frame
    seconds = data.numeric_elapsed_seconds(frame["% Time"])
    state = {"selected_columns_ordered": ["Reading", "State"], "view_mode": "Stacked by All",
             "stacked_exclusion_cols": []}
    payload = stacked_export.payload(frame, state, [], 100000, "% Time", seconds, 0.0)
    script = (PAGE.parents[1] / "framework" / "stacked_export.js").read_text(encoding="utf-8") + """
    const d = JSON.parse(require("node:fs").readFileSync(0, "utf8"));
    const time = d.columns.length + 1;
    const ordered = d.rows.filter(row => Number.isFinite(row[time])).sort((a,b) => a[time]-b[time]);
    const selected = d.selected.map(name => d.columns.indexOf(name) + 1);
    const modes = ["Stacked by Left", "Stacked by All", "Full"];
    console.log(JSON.stringify(modes.map(mode => buildStackedEvents(
      ordered, selected, mode === "Stacked by Left" ? selected.slice(0,1) : selected, mode, time, d.origin
    ).map(event => ({id: event.row[0], dt: event.delta, changed: selected.map(col =>
      stackedSignalChanged(event.row, event.previous, col))})))));
    """
    result = subprocess.run(["node", "-e", script], input=payload, text=True, capture_output=True, check=True)
    left, all_, full = json.loads(result.stdout)
    assert [e["id"] for e in left] == ["1", "5", "7", "10"]
    assert [e["dt"] for e in left] == ["-", 4000, 2000, 3000]
    assert [e["id"] for e in all_] == ["1", "5", "7", "8", "10"]
    assert [e["changed"] for e in all_] == [[False, False], [True, False], [True, False],
                                             [False, True], [True, False]]
    assert [e["dt"] for e in all_] == ["-", 4000, 2000, 1000, 2000]
    assert [e["id"] for e in full] == [str(i) for i in range(11)]


def test_all_blank_selected_signals_have_no_stacked_events(monkeypatch):
    captures = []
    monkeypatch.setattr(grid, "original_aggrid", lambda frame, **kwargs: captures.append(frame.copy()) or {"data": frame})
    app = AppTest.from_file(str(PAGE), default_timeout=10)
    app.session_state["df_full"] = pd.DataFrame({
        "% Time": [0, 1], "A": pd.array([None, None], dtype="Float64"), "Other": [1, 2],
    })
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(["A"]).run()
    for mode in ("Stacked by Left", "Stacked by All"):
        next(w for w in app.selectbox if w.label == "View mode").select(mode).run()
        assert not app.exception
        assert captures[-1].empty
    next(w for w in app.selectbox if w.label == "View mode").select("Full").run()
    assert captures[-1]["_source_row"].tolist() == ["0", "1"]
