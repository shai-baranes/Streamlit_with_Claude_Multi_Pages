from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
import pandas as pd
import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from framework import grid, stacked_svg


PAGE = Path(__file__).resolve().parents[1] / "pages" / "2_📚_Stacked_Values.py"
SVG = "{http://www.w3.org/2000/svg}"


def test_standalone_svg_escapes_text_and_marks_changes_across_bytes():
    names = [f"Channel_{i}" for i in range(9)]
    label = 'Δ flux & <script> "特殊"'
    value = "ON <&>   Ω " * 10
    frame = pd.DataFrame([[None, *range(9), value + "\x01"]], columns=[label, *names, "Note"])
    root = ET.fromstring(stacked_svg.render_table_svg(frame, tuple(names), np.array([[0, 1]], dtype="uint8")))
    assert root.tag == SVG + "svg"
    assert {node.tag for node in root.iter()} <= {SVG + tag for tag in ("svg", "text", "g", "rect", "line")}
    texts = root.findall(SVG + "text")
    assert [node.text for node in texts] == [*frame.columns, *map(str, range(9)), value]
    assert [node.text for node in texts if node.get("fill") == "#613b09"] == ["8"]
    assert int(root.get("width")) - int(texts[-1].get("x")) >= len(value) * 9


@pytest.mark.parametrize("mode", ["Full", "Stacked by Left", "Stacked by All"])
def test_csv_spans_all_pages_while_svg_uses_current_page(monkeypatch, mode):
    downloads = {}
    monkeypatch.setattr(grid, "MAX_PREVIEW", 2)
    # The component's last event can refer to an earlier page.
    monkeypatch.setattr(grid, "original_aggrid", lambda frame, **kwargs: {"data": [{"A": "stale"}]})
    monkeypatch.setattr(st, "download_button", lambda label, data, file_name, **kw: downloads.update({file_name: data}))
    app = AppTest.from_file(str(PAGE))
    app.session_state["df_full"] = pd.DataFrame({
        "% Time": [1, 1.01, 1.02, 1.03], "A": [0, 1, 2, 3],
        "B": ["a", "b", "b", "c"], "Hidden": ["private"] * 4,
    })
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(["B", "A"]).run()
    next(w for w in app.selectbox if w.label == "View mode").set_value(mode).run()
    if mode == "Stacked by All":
        next(w for w in app.multiselect if w.label == "Exclusion rule").set_value(["A"]).run()
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    assert not app.exception and not downloads

    def prepare(kind):
        next(w for w in app.button if w.label == f"Prepare {kind} export").click().run()
        assert not app.exception

    prepare("CSV")
    header = "Seconds elapsed,Dt [ms],B,A\n"
    first_page = "0,-,a,0\n0.010,10,b,1\n"
    second_page = "0.020,10,b,2\n0.030,10,c,3" if mode == "Full" else "0.030,20,c,3"
    assert downloads.pop("filtered_sales_data.csv").decode().strip() == header + first_page + second_page
    assert not downloads
    prepare("SVG")
    root = ET.fromstring(downloads.pop("Stacked-Values.svg"))
    texts = root.findall(SVG + "text")
    assert [node.text for node in texts] == (header + second_page).replace("\n", ",").split(",")
    highlighted = [node.text for node in texts if node.get("fill") == "#613b09"]
    assert highlighted == (["c"] if mode == "Stacked by All" else [])

    monkeypatch.setattr(stacked_svg, "MAX_INTERACTIVE_EXPORT_MB", 0)
    prepare("SVG")
    assert not downloads and any("SVG exceeds" in w.value for w in app.warning)

    # Header filters apply to the result across pages, after event detection.
    app.session_state[f"legacy:{PAGE.stem}:column_filters"] = {"B": {"all": False, "values": ["a", "c"]}}
    app.run()
    prepare("CSV")
    assert downloads.pop("filtered_sales_data.csv").decode().strip() == header + "0,-,a,0\n0.030,30,c,3"
