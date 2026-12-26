"""Check source-time lookups, displayed path geometry and both flight report paths."""
import json
from pathlib import Path
import re
import sys

import pytest
from streamlit.testing.v1 import AppTest

import trajectory_annotations as definitions
from framework.batch_html import ReportDestination, run_page
from framework.config import ELAPSED_COLUMN
from framework.data import load_dataset
from framework.trajectory import TRAJECTORY_COLUMNS, SECONDARY_TRAJECTORY_COLUMNS, dataset_trajectory
from framework.trajectory_annotations import trajectory_annotations


ROOT = Path(__file__).resolve().parents[1]
PAGE = next((ROOT / "pages").glob("*3D_Flight_Trajectory.py"))


def sample(tmp_path, interval=None, secondary=True):
    path = tmp_path / "recording.csv"
    path.write_text(
        "% Time,Power_1,M_POS_LONG,M_POS_LAT,M_POS_ALT,smc_pos_lon,smc_pos_lat,smc_pos_alt\n"
        "10,OFF,1,2,100,10,20,1000\n"
        "11,ON,2,3,200,20,30,2000\n"
        "12,ON,3,4,300,30,40,3000\n"
        "13,ON,4,5,400,40,50,4000\n"
    )
    columns = TRAJECTORY_COLUMNS[1:] + (SECONDARY_TRAJECTORY_COLUMNS if secondary else ())
    return load_dataset(path, path.name, columns, seconds_range=interval)


def test_no_definitions_skip_csv(monkeypatch, tmp_path):
    monkeypatch.setattr(definitions, "EVENTS", [])
    data = sample(tmp_path)
    data.source.unlink()
    assert trajectory_annotations(data, data.frame) == ([], [])
    assert not data.prepared


def test_original_rows_reduced_frames_and_private_results(monkeypatch, tmp_path):
    monkeypatch.setattr(definitions, "EVENTS", [])
    calls = []

    @definitions.event(columns=["Power_1"])
    def power_on(df_full, add_annotation):
        reading = df_full[df_full["Power_1"] == "ON"][ELAPSED_COLUMN].tolist()[0]
        calls.append(reading)
        add_annotation(reading, "MMC", "Power ON")
        add_annotation(2.25, "SMC", "Release")
        add_annotation(4, "MMC", "Outside")

    first = sample(tmp_path)
    second = sample(tmp_path, (2, 3))
    assert "Power_1" not in first.frame
    route = dataset_trajectory(first, first.frame, 2).frame
    events, skipped = trajectory_annotations(first, route)
    assert not skipped
    assert events == [
        dict(seconds=1, frame=1, trajectory="MMC", text="Power ON", x=2, y=3, z=.2),
        dict(seconds=2.25, frame=1, trajectory="SMC", text="Release", x=32.5, y=42.5, z=3.25),
    ]
    assert trajectory_annotations(first, route)[0] is events
    narrowed, skipped = trajectory_annotations(second, dataset_trajectory(second, second.frame, 2).frame)
    assert not skipped and narrowed == events[1:]
    assert calls == [1, 1]


def test_unavailable_events_leave_valid_endpoints(monkeypatch, tmp_path):
    monkeypatch.setattr(definitions, "EVENTS", [])

    @definitions.event(columns=["absent"])
    def missing_column(df_full, add_annotation):
        raise AssertionError("A missing column should skip this definition")

    @definitions.event(columns=["Power_1"])
    def no_match(df_full, add_annotation):
        df_full[df_full["Power_1"] == "UNKNOWN"][ELAPSED_COLUMN].tolist()[0]

    @definitions.event(columns=[])
    def no_reading(df_full, add_annotation):
        if len(df_full) == 0:
            add_annotation(0, "MMC", "Empty")

    @definitions.event(columns=[])
    def other(df_full, add_annotation):
        add_annotation(float("nan"), "MMC", "Invalid")
        add_annotation(1, "SMC", "No aircraft")
        add_annotation(0, "MMC", "Start")
        add_annotation(3, "MMC", "End")

    dataset = sample(tmp_path, secondary=False)
    events, skipped = trajectory_annotations(dataset, dataset_trajectory(dataset, dataset.frame, 3).frame)
    assert [item["text"] for item in events] == ["Start", "End"]
    assert len(skipped) == 5
    for label in ("missing_column", "no_match", "no_reading", "finite", "SMC"):
        assert any(label in warning for warning in skipped)


@pytest.mark.parametrize("batch", [False, True])
def test_player_export_includes_only_calculated_events_and_warnings(monkeypatch, tmp_path, batch):
    from framework.html_export import HtmlReport

    monkeypatch.delitem(sys.modules, "framework.trajectory_chart", raising=False)
    monkeypatch.setattr(definitions, "EVENTS", [])

    @definitions.event(columns=["Power_1"])
    def mark(df_full, add_annotation):
        add_annotation(1.25, "SMC", "Safe </script>")
        add_annotation(None, "MMC", "Bad time")

    dataset = sample(tmp_path)
    if batch:
        result = run_page(PAGE, dataset, ReportDestination(tmp_path))
        assert result.startswith("Saved"), result
        html = next(tmp_path.glob("*.html")).read_text()
    else:
        documents = []
        original = HtmlReport.document

        def capture(report):
            documents.append(original(report))
            return documents[-1]

        monkeypatch.setattr(HtmlReport, "document", capture)
        app = AppTest.from_file(str(PAGE))
        app.session_state["dataset"] = dataset
        app.session_state["df_full"] = dataset.frame
        app.run(timeout=20)
        assert not app.exception and not documents
        app.session_state["trajectory_3d_component"] = {
            "export_snapshot": {"dataset": dataset.version, "view": {"index": 2}}
        }
        app.run(timeout=20)
        assert not app.exception
        html, = documents
    payload = json.loads(re.search(r'<script type="application/json">(.*?)</script>', html)[1])
    assert payload["initialState"]["index"] == (0 if batch else 2)
    assert payload["events"] == [
        dict(seconds=1.25, frame=2, trajectory="SMC", text="Safe </script>", x=22.5, y=32.5, z=2.25)
    ]
    assert "mark" in payload["skipped"][0]
    assert "Power_1" not in payload["rows"][0]
    assert "Safe </script>" not in html
