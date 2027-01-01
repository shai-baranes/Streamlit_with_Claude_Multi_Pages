import json
import math
import re
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

from framework.config import ALWAYS_LOAD_COLUMNS
from framework.data import load_dataset, load_projection
from framework.html_export import HtmlReport

ROOT = Path(__file__).resolve().parents[1]

# A second page exercises the public opt-in without registering individual charts.
SMALL_PAGE = """
import pandas as pd
import plotly.graph_objects as go
from framework.state import ui
from utils import tutorial_box
st = ui("small.py")
st = st.exportable_page(title="Small report")
name = st.selectbox("Group", ["First", 'Δ "</script>'])
left, right = st.columns(2)
left.metric("Direct metric", name)
with right:
    st.subheader("Context heading")
tutorial_box("<b>Shared tutorial</b>")
st.plotly_chart(go.Figure(go.Bar(x=[name], y=[2])))
st.dataframe(pd.DataFrame({"Label": [name], "Hidden": ["hidden sentinel"]}),
             column_config={"Hidden": None})
st.begin_export_exclusion()
tutorial_box("excluded sentinel")
st.end_export_exclusion()
st.finish_html_export()
"""


def collect_documents(monkeypatch):
    reports = []
    original = HtmlReport.document

    def collect(report):
        content = original(report)
        reports.append(content)
        return content

    monkeypatch.setattr(HtmlReport, "document", collect)
    return reports


def test_unused_export_never_starts_collection(monkeypatch):
    def unexpected_report(*args, **kwargs):
        raise AssertionError("Idle page created an export collector")

    monkeypatch.setattr(HtmlReport, "__init__", unexpected_report)
    app = AppTest.from_string(SMALL_PAGE).run()
    app.selectbox[0].select('Δ "</script>').run()
    assert not app.exception
    assert not app.download_button


def test_operational_upload_projection_and_export(tmp_path, monkeypatch, operational_report):
    from framework import data

    monkeypatch.setattr(data, "ROOT", tmp_path)
    stamp, entries = operational_report
    reports = collect_documents(monkeypatch)
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    content = (stamp + "% Time,probe\n00017,42\n00003,7\n").encode()
    app.file_uploader[0].set_value(("signals.csv", content, "text/csv")).run()
    assert app.multiselect[0].options == ["probe"]
    app.button[-1].click().run()
    assert list(app.session_state["df_full"]) == ["% Time", "Seconds elapsed"]
    assert app.dataframe[0].value["Seconds elapsed"].tolist() == [14.0, 0.0]
    app.multiselect[0].set_value(["probe"])
    app.button[-1].click().run()
    assert app.session_state["df_full"]["% Time"].tolist() == ["00017", "00003"]
    app.switch_page("pages/0_🔧_Engineering_Explorer.py").run()
    assert not app.exception and not reports
    assert "Seconds elapsed" in next(w for w in app.selectbox if w.label == "Value field").options
    panel = next(item.value for item in app.markdown if "CSV metadata" in item.value)
    assert all(entry in panel for entry in entries)
    next(button for button in app.button if button.label == "Export page as HTML").click().run()
    assert not app.exception
    assert all(f"<li>{entry}</li>" in reports[0] for entry in entries)


def test_two_line_opt_in_and_isolated_sessions(monkeypatch, tmp_path):
    from utils import CSV_HEADER_PATTERNS

    reports = collect_documents(monkeypatch)
    stamped = tmp_path / "stamped.csv"
    stamped.write_text(
        "% version: 1.5\n% start time: 18:00:30.35\n% end time: 19:20:54.22\n"
        "% note: <script>alert(1)</script>\nSeconds\n0\n",
        encoding="utf-8",
    )
    clean = tmp_path / "clean.csv"
    clean.write_text("Seconds\n0\n", encoding="utf-8")
    with monkeypatch.context() as parsing:
        parsing.setattr("utils.CSV_HEADER_PATTERNS", [*CSV_HEADER_PATTERNS, re.compile(r"^% (note: .+)")])
        dataset = load_dataset(stamped, stamped.name, ["Seconds"])
    first = AppTest.from_string(SMALL_PAGE)
    first.session_state["dataset"] = dataset
    first.run()
    second = AppTest.from_string(SMALL_PAGE)
    second.session_state["dataset"] = load_dataset(clean, clean.name, ["Seconds"])
    second.run()
    second.selectbox[0].select('Δ "</script>').run()
    assert not reports
    for app in (first, second):
        app.button[0].click().run()
        assert not app.exception
        assert len(app.download_button) == 1
    first_report, second_report = reports
    panel = re.search(r'<aside class="csv-metadata">(.*?)</aside>', first_report).group(1)
    assert re.findall(r'<li>(.*?)</li>', panel) == [
        "version: 1.5", "start time: 18:00:30.35", "end time: 19:20:54.22",
        "Elapsed time: 01:20:23.87", "note: &lt;script&gt;alert(1)&lt;/script&gt;",
    ]
    assert first_report.index(panel) < first_report.index("Direct metric")
    assert '<aside class="csv-metadata">' not in second_report
    assert "version: 1.5" not in second_report
    with (ROOT / "pyproject.toml").open("rb") as project_file:
        version = tomllib.load(project_file)["project"]["version"]
    caption = f'<p class="report-version">flight-story ver: {version}</p>'
    assert first_report.index("</aside>") < first_report.index(caption) < first_report.index("Direct metric")
    assert second_report.index(caption) < second_report.index("Direct metric")
    assert all(report.count(caption) == 1 for report in reports)
    payload = r'<script type="application/json">(.*?)</script>'
    labels = []
    for report in reports:
        assert 'excluded sentinel' not in report and 'hidden sentinel' not in report
        assert report.index('Direct metric') < report.index('Context heading') < report.index('Shared tutorial')
        figure = json.loads(json.loads(re.search(payload, report).group(1))["figure"])
        labels.append(figure["data"][0]["x"])
    assert labels == [["First"], ['Δ "</script>']]
    assert "Δ &quot;&lt;/script&gt;" in second_report and "Δ &quot;&lt;/script&gt;" not in first_report
    second.selectbox[0].select("First").run()
    assert not second.download_button


def test_charts_report_covers_filtered_view(monkeypatch):
    reports = collect_documents(monkeypatch)
    frame = load_projection(ROOT / "synthetic_sales_data_real_header.csv", ALWAYS_LOAD_COLUMNS)
    # Each independent AppTest runtime owns its component registry.
    monkeypatch.delitem(sys.modules, "framework.measured_chart", raising=False)
    app = AppTest.from_file(str(next((ROOT / "pages").glob("*Charts (14).py"))))
    app.session_state["df_full"] = frame
    app.run(timeout=30)
    assert not app.exception
    region = frame.Region.iloc[0]
    next(w for w in app.multiselect if "Regions" in w.label).set_value([region]).run(timeout=30)
    next(w for w in app.selectbox if w.label == "Color breakdown").select("Category").run(timeout=30)
    next(w for w in app.button if w.label == "Export page as HTML").click().run(timeout=30)
    assert not app.exception
    report, = reports
    assert report.count('class="report-chart"') == 9
    assert report.count('<section class="report-chart" data-renderer="renderMeasuredChart"') == 2
    assert "Animated Geo-Trace" not in report
    assert "Aggregated Profit by Category" in report
    assert "Channel statistics" in report and "Span:" in report
    assert f"Showing {frame.Region.eq(region).sum():,} of {len(frame):,} records" in report


def test_charts_without_sales_date_keep_other_charts(monkeypatch):
    selected = ["% Time", *(column for column in ALWAYS_LOAD_COLUMNS if column != "Date")]
    frame = load_projection(ROOT / "synthetic_sales_data_real_header.csv", selected)
    monkeypatch.delitem(sys.modules, "framework.measured_chart", raising=False)
    app = AppTest.from_file(str(next((ROOT / "pages").glob("*Charts (14).py"))))
    app.session_state["df_full"] = frame
    app.run(timeout=30)
    assert not app.exception
    assert any("Load the sales Date column" in info.value for info in app.info)
    charts = [json.loads(chart.proto.spec) for chart in app.get("plotly_chart")]
    assert charts
    assert all("Aggregated Profit" not in chart["layout"].get("title", {}).get("text", "") for chart in charts)


def flight_sample():
    frame = load_projection(
        ROOT / "synthetic_sales_data_real_header.csv", ["% Time", *ALWAYS_LOAD_COLUMNS]
    )
    # Give the export tests the same valid route with or without a startup row.
    return frame.loc[frame["M_POS_ALT"].ne(0)].reset_index(drop=True)


def test_flight_report_uses_only_the_current_datasets_snapshot(monkeypatch):
    from framework import terrain, trajectory_chart

    # Each AppTest runtime has its own component registry.
    monkeypatch.delitem(sys.modules, trajectory_chart.__name__)
    monkeypatch.setattr(terrain, "ENABLE_OCEAN", False)
    reports = collect_documents(monkeypatch)
    frame = flight_sample()
    frame = frame.drop(columns=["smc_pos_lat", "smc_pos_alt"]).copy()
    frame.loc[frame.index[0], "M_POS_LAT"] = 100  # An out-of-range sample.
    page = ROOT / "pages" / "2_✈️_3D_Flight_Trajectory.py"
    key = trajectory_chart.TRAJECTORY_COMPONENT_KEY
    app = AppTest.from_file(str(page))
    app.session_state["df_full"] = frame
    app.session_state["dataset"] = SimpleNamespace(version="flight-a")
    app.run()
    assert not app.exception and not reports

    view = {"index": 17, "fps": 8, "status": "playing", "showRoute1": True}
    snapshot = {"dataset": "flight-a", "view": view}
    app.session_state[key] = {"export_snapshot": snapshot}
    app.session_state["dataset"] = SimpleNamespace(version="flight-b")
    app.run()
    assert not app.exception and not app.download_button and not reports

    app.session_state[key] = {"export_snapshot": {**snapshot, "dataset": "flight-b"}}
    app.run()
    assert not app.exception and len(app.download_button) == 1
    report, = reports
    assert 'data-renderer="renderFlightPlayer"' in report
    assert "Ignored 1 rows" in report
    assert "Showing the primary route only." in report
    assert "Playback uses 300 evenly distributed frames" in report
    data = json.loads(re.search(r'<script type="application/json">(.*?)</script>', report)[1])
    assert len(data["rows"]) == 300 and not data["hasSecondary"] and data["ocean"] is None
    assert data["initialState"] == {**view, "status": "paused"}
    assert 'velocityFormat.format(value) + " m/s"' in report
    assert report.index("<dt>Velocity</dt>") < report.index("<dt>Acceleration</dt>")
    assert report.index('id="trajectory-acceleration"') < report.index('id="trajectory-acceleration-g"')
    assert " m/s²" in report and " g" in report
    assert "const standardGravity = 9.80665" in report
    assert "const g = rate / standardGravity" in report
    assert data["rows"][0]["acceleration_mps2"] is None
    previous, current = data["rows"][16:18]
    delta = current["Seconds elapsed"] - previous["Seconds elapsed"]
    expected = (current["actual_mps"] - previous["actual_mps"]) / delta
    assert current["acceleration_mps2"] == pytest.approx(expected, abs=1e-6)
    for key in ("projected_mps", "actual_mps"):
        assert data["rows"][0][key] is None
        assert data["rows"][17][key] > 0


def test_flight_report_uses_trimmed_endpoints_and_preserves_ocean_visibility(monkeypatch):
    monkeypatch.delitem(sys.modules, "framework.trajectory_chart", raising=False)
    reports = collect_documents(monkeypatch)
    frame = flight_sample()
    frame.loc[0, "smc_pos_alt"] = 0
    app = AppTest.from_file(str(ROOT / "pages" / "2_✈️_3D_Flight_Trajectory.py"))
    app.session_state["df_full"] = frame
    app.session_state["dataset"] = SimpleNamespace(version="trimmed")
    app.run()
    assert not app.exception and not reports
    view = {"index": 25, "showRoute1": True, "showOcean": False}
    app.session_state["trajectory_3d_component"] = {
        "export_snapshot": {"dataset": "trimmed", "view": view}
    }
    app.run()
    assert not app.exception
    report, = reports
    assert "Skipped 1 initial row" in report
    data = json.loads(re.search(r'<script type="application/json">(.*?)</script>', report)[1])
    assert data["initialState"] == {**view, "status": "paused"}
    assert data["hasSecondary"] and len(data["rows"]) == 300
    assert data["rows"][0]["Seconds elapsed"] == 0.010
    assert data["rows"][-1]["actual_mps"] >= data["rows"][-1]["projected_mps"] > 0
    assert data["rows"][-1]["Seconds elapsed"] == frame["Seconds elapsed"].max()
    assert all("Seconds" not in row for row in data["rows"])
    assert data["ocean"]["altitude_km"] == [0, 0, 0, 0]
    for axis in ("M_POS_LONG", "M_POS_LAT"):
        assert set(data["ocean"][axis]) == {frame[axis].iloc[1], frame[axis].iloc[-1]}


def test_batch_trajectory_uses_polygon_defaults(tmp_path, monkeypatch):
    import trajectory_polygons
    from framework.batch_html import ReportDestination, run_page

    # Bulk generation has no live browser. Its HTML still needs hidden areas.
    examples = [dict(area) for area in trajectory_polygons.POLYGONS]
    examples[0]["visible_by_default"] = True
    examples[1]["name"] = "</script><span>North</span>"
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", examples)
    source = ROOT / "synthetic_sales_data_real_header.csv"
    dataset = load_dataset(source, source.name, ALWAYS_LOAD_COLUMNS)
    page = ROOT / "pages" / "2_✈️_2D_Flight_Trajectory.py"
    output = ReportDestination(tmp_path)
    run_page(page, dataset, output)
    assert not output.error and output.filename
    html = (tmp_path / output.filename).read_text(encoding="utf-8")
    payload = json.loads(re.search(r'<script type="application/json">(.*?)</script>', html)[1])
    assert [area["visible"] for area in payload["polygons"]] == [True, False]
    assert payload["polygons"][1]["name"] == examples[1]["name"]
    assert examples[1]["name"] not in html
    assert "plotly.min.js" not in html


def test_trajectory_report_exports_each_sessions_settings(monkeypatch, tmp_path):
    import trajectory_polygons
    from framework import trajectory_export

    # Exercise the same radian definition in the live player and downloaded report.
    radians = [(math.pi / 2, math.pi / 6), (1, 0), (1, 1), (math.pi / 2, math.pi / 6)]
    monkeypatch.setattr(trajectory_polygons, "POLYGONS", [
        {"geo_cord_units": "rad", "points": radians}, trajectory_polygons.POLYGONS[1],
    ])

    def player_data(app):
        return json.loads(app.get("bidi_component")[0].proto.json)

    reports = collect_documents(monkeypatch)
    page = ROOT / "pages" / "2_✈️_2D_Flight_Trajectory.py"
    source = tmp_path / "route.csv"
    source.write_text(
        "% Time,Seconds,M_POS_LAT,M_POS_LONG\n"
        "36181.801711,10,32,35\n36181.831711,0,33,36\n"
        "36181.811711,99,31,34\n36181.811911,1,32,35\n"
    )

    def unexpected_export(*args, **kwargs):
        raise AssertionError("Live trajectory invoked the offline builder")

    with monkeypatch.context() as inactive:
        inactive.setattr(trajectory_export, "export_trajectory", unexpected_export)
        first = AppTest.from_file(str(page))
        second = AppTest.from_file(str(page))
        for app, start in ((first, 0.010), (second, 0.0)):
            dataset = load_dataset(source, source.name, ["Seconds", "M_POS_LAT", "M_POS_LONG"],
                                   seconds_range=(start, 0.030))
            app.session_state["df_full"] = dataset.frame
            # Each AppTest starts a separate Streamlit component registry.
            monkeypatch.delitem(sys.modules, "framework.trajectory_player", raising=False)
            app.run()
        first.slider[0].set_value(8)
        first.slider[1].set_value(23)
        first.slider[2].set_value(150)
        first.run()
        assert not first.exception and not second.exception
        assert not reports
        for app in (first, second):
            player = player_data(app)
            assert not player["online"]
            assert len(player["polygons"]) == 2
            assert all(not area["visible"] for area in player["polygons"])
            assert [w.label for w in app.toggle] == ["Use online map (OpenStreetMap)"]
            assert player["layout"]["images"][0]["source"].startswith("data:image/svg+xml;base64,")
            assert "map" not in player["layout"]
        first.session_state["legacy:" + page.stem + ":polygon_selection"] = {
            "version": player_data(first)["version"], "visible": [True, False],
        }
        online = next(w for w in first.toggle if w.label.startswith("Use online map"))
        online.set_value(True).run()
        assert not first.exception
        assert next(w for w in second.toggle if w.label.startswith("Use online map")).value is False

    for app in (first, second):
        app.button[0].click().run()
        assert not app.exception
        assert len(app.download_button) == 1
        assert len(app.get("bidi_component")) == 1

    payloads = []
    for app, report in zip((first, second), reports, strict=True):
        assert report.count('<section class="report-chart" data-renderer="renderTrajectory"') == 1
        assert '<p class="setting">' not in report
        assert "open-street-map" not in report
        assert "Plotly.newPlot" not in report
        payload = json.loads(re.search(r'<script type="application/json">(.*?)</script>', report)[1])
        player = player_data(app)
        assert player["route"] == payload["route"]
        assert player["polygons"] == payload["polygons"]
        assert payload["polygons"][0]["points"][0] == pytest.approx([90, 30])
        assert [area["visible"] for area in payload["polygons"]] == [app is first, False]
        assert "trajectory-entry" in report and "trajectory-exit" in report
        assert "function crossingSegments(" in report
        assert payload["coast"]["rings"] and "Natural Earth" in payload["coast"]["source"]
        assert payload["coast"]["bounds"] == [-180, -90, 180, 90]
        assert payload["coast"]["borders"]
        assert "Use online map" not in report
        assert "Show all route points" not in report
        assert "showPoints" not in payload
        assert player["online"] is (app is first)
        payloads.append(payload)

    keys = ("zoom", "markerSize", "frameDuration")
    assert [tuple(payload[key] for key in keys) for payload in payloads] == [
        (8, 23, 150), (9, 16, 350),
    ]
    assert payloads[0]["route"] == [[0.01, 31, 34], [0.01, 32, 35], [0.03, 33, 36]]
    assert payloads[1]["route"] == [[0, 32, 35], *payloads[0]["route"]]
