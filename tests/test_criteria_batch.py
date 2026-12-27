"""End-to-end checks for automatic and manual verification in HTML batches."""
from dataclasses import replace
from pathlib import Path
import sys
import time
from types import SimpleNamespace

import pytest
from streamlit.testing.v1 import AppTest

from framework import batch_html, criteria_batch, criteria_store, data
from framework.cli import startup_csv_options
from framework.criteria import STARTER, Criterion, verify
from framework.criteria_store import SuiteStore
import run_server

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    monkeypatch.setattr(criteria_batch, "CONFIG_PATH", tmp_path / "criteria_export.toml")
    monkeypatch.setattr(batch_html, "_claimed", False)
    pages = [page for page in batch_html.discover_pages(ROOT / "pages")
             if page.name.endswith("_Criteria_Verification.py")]
    assert len(pages) == 1
    monkeypatch.setattr(batch_html, "discover_pages", lambda _: pages)
    return SuiteStore()


def finished(job):
    deadline = time.monotonic() + 45
    while not job.done and time.monotonic() < deadline:
        time.sleep(.05)
    assert job.done and not job.error
    report = (job.folder / "Criteria-Verification.html").read_text(encoding="utf-8")
    log = (job.folder / "summary.txt").read_text(encoding="utf-8")
    assert "1 of 1 pages processed" in log and "Saved · Criteria-Verification.html" in log
    return report, log


def test_bulk_matches_full_source_with_projected_rows_and_hidden_columns(server, tmp_path):
    path = ROOT / "synthetic_sales_data_real_header.csv"
    active = data.load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 12))
    reference = verify(active, STARTER)
    assert len(active.frame) == 201 and reference.rows == 1501
    server.save("Disabled <test>", [replace(STARTER.criteria[0], enabled=False)])
    lookup = Criterion("First ON time", "custom", {
        "preparation": 'times = df_full[df_full["Power_1"] == "ON"]["Seconds elapsed"].tolist()',
        "expression": "times[0] == 1.2", "failure_message": "Unexpected first time",
    })
    grouped = Criterion("Power state counts", "custom", {
        "preparation": ('counts = df.groupby(["Power_1", "Power_2"]).size()\n'
                        'first = counts.loc[("ON", "OFF")]\n'
                        'total = 0\n'
                        'for (power_1, power_2), count in counts.items():\n'
                        '    total = total + count'),
        "expression": 'counts.get(("ON", "OFF"), 0) == first and first > 0 and total == counts.sum()',
        "failure_message": "Unexpected power states",
    })
    filtered = Criterion("All four signals", "custom", {
        "preparation": ('matches = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON") & '
                        '(df["Power_3"] == "ON") & (df["Power_4"] == "ON")]'),
        "expression": 'not matches.empty and matches.shape[0] == 1320 and matches["Seconds elapsed"].values[0] == 1.8',
        "failure_message": "Unexpected matching signals",
    })
    server.save("Saved & active", [lookup, grouped, filtered])
    job = batch_html.start_export(path, active, export_parent=tmp_path)
    report, log = finished(job)
    assert report.count("<!doctype html>") == report.count("</html>") == 1
    assert report.count("<section>") == 3
    assert report.index(STARTER.name) < report.index("Disabled &lt;test&gt;") < report.index("Saved &amp; active")
    assert report.count("1,501 data rows read") == 2 and "Rows: 201" in log
    assert report.count("Exact suite settings") == 2
    assert "T_suite0" in report and "T_suite2" in report
    assert str(reference.results[0].evidence[-1]["Delta (ms)"]) in report
    assert f"{STARTER.name}: {reference.status}" in log
    assert "Disabled <test>: Could not run" in log and "Enable at least one criterion" in report
    assert "Saved & active: Pass" in log and "Entire original CSV" in log
    assert "First ON time" in report and "df_full" in report
    assert "All four signals" in report and "matches" in report
    assert "Power state counts" in report and "counts.get" in report


def test_auto_override_then_manual_default_on_same_csv(tmp_path, monkeypatch, server):
    source = tmp_path / "input.csv"
    source.write_text("Seconds\n0\n1\n")
    server.save("Custom suite", STARTER.criteria)
    config = criteria_batch.CONFIG_PATH
    config.write_text("all_suites = true")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--csv_file", str(source), "--export-pages-html",
                                     "--criteria-suite", "custom SUITE"])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    assert not app.exception
    first, _ = finished(app.session_state["home:batch-job"])
    assert app.selectbox[0].value == "All suites"
    assert "<h2>Custom suite</h2>" in first and STARTER.name not in first
    config.write_text(f'suite = "{STARTER.name}"')
    app.run()
    assert app.selectbox[0].value == STARTER.name
    app.button(key="home:export-local").click().run()
    assert not app.exception
    second, _ = finished(app.session_state["home:batch-job"])
    assert STARTER.name in second and "Custom suite" not in second
    config.write_text('suite = "<deleted>"')
    app.run()
    app.button(key="home:export-local").click().run()
    third, log = finished(app.session_state["home:batch-job"])
    assert "&lt;deleted&gt;" in third and "Suite not found" in third and "Suite not found" in log
    assert STARTER.name not in third and "Custom suite" not in third


def test_load_csv_suite_picker_overrides_default_for_single_csv(server, tmp_path, monkeypatch):
    source = tmp_path / "example.csv"
    source.write_text("Seconds\n0\n1\n")
    server.save("Custom suite", STARTER.criteria)
    config = criteria_batch.CONFIG_PATH
    config.write_text('suite = "custom SUITE"')
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--csv_file", str(source)])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    picker = app.selectbox[0]
    assert picker.label == "Verification suite" and picker.value == "Custom suite"
    assert picker.options == ["All suites", STARTER.name, "Custom suite"]
    picker.select("All suites").run()
    assert "home:batch-job" not in app.session_state
    app.button(key="home:export-local").click().run()
    combined, _ = finished(app.session_state["home:batch-job"])
    assert STARTER.name in combined and "Custom suite" in combined
    app.run()
    app.selectbox[0].select(STARTER.name).run()
    app.button(key="home:export-local").click().run()
    single, _ = finished(app.session_state["home:batch-job"])
    assert STARTER.name in single and "Custom suite" not in single
    assert config.read_text() == 'suite = "custom SUITE"'
    app.file_uploader[0].set_value((source.name, b"Seconds\n4\n5\n", "text/csv")).run()
    assert app.selectbox[0].disabled and app.selectbox[0].value == "Custom suite"
    next(b for b in app.button if b.label == "Apply columns").click().run()
    assert not app.selectbox[0].disabled
    app.selectbox[0].select("All suites").run()
    app.session_state["home:export-request"] = {"version": app.session_state["dataset"].version}
    app.run()
    report, _ = finished(app.session_state["home:batch-job"])
    assert STARTER.name in report and "Custom suite" in report
    assert not app.exception


def test_picker_distinguishes_combined_report_from_literal_suite(server, tmp_path, monkeypatch):
    server.save("All suites", STARTER.criteria)
    source = tmp_path / "input.csv"
    source.write_text("Seconds\n0\n1\n")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--csv_file", str(source)])
    config = criteria_batch.CONFIG_PATH
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    assert not config.exists()
    assert app.selectbox[0].value == "All suites (combined)"
    config.write_text('suite = "All suites"')
    app.run()
    assert app.selectbox[0].value == "All suites"
    config.write_text('suite = "Deleted"')
    app.run()
    assert app.selectbox[0].value == "Deleted (unavailable)" and app.warning
    config.write_text("suite =")
    app.run()
    assert app.selectbox[0].value == "Invalid server configuration" and app.warning
    app.selectbox[0].select(STARTER.name).run()
    assert not app.exception and app.session_state["home:manual-suite"][1] == STARTER.name


def test_config_precedence_and_invalid_setting(server):
    server.save("ALL", STARTER.criteria)
    config = criteria_batch.CONFIG_PATH
    assert len(criteria_batch.select_suites(None)) == 2
    assert "all_suites = true" in config.read_text()
    config.write_text('suite = "ALL"')
    assert [s["name"] for s in criteria_batch.select_suites(None)] == ["ALL"]
    assert [s["name"] for s in criteria_batch.select_suites("")] == [STARTER.name, "ALL"]
    assert config.read_text() == 'suite = "ALL"'
    config.write_text("all_suites = true")
    assert [s["name"] for s in criteria_batch.select_suites(None)] == [STARTER.name, "ALL"]
    for invalid in ("suite =", "all_suites = false", 'suite = "ALL"\nall_suites = true'):
        config.write_text(invalid)
        assert criteria_batch.select_suites(None)[0]["error"]
        assert criteria_batch.select_suites("ALL")[0]["name"] == "ALL"


def test_restart_retains_prior_evidence_and_continues_after_timeout(server, tmp_path, monkeypatch):
    source = tmp_path / "test.csv"
    source.write_text("Seconds\n0\n1\n")
    active = data.load_dataset(source, source.name, ["Seconds"])
    server.save("Slow", STARTER.criteria)
    server.save("Survivor", STARTER.criteria)
    calls = []
    verify_suite = criteria_batch.verify

    def interrupt(dataset, suite):
        calls.append(suite.name)
        if suite.name == "Slow":
            # Simulate the watchdog killing the process at its durable checkpoint.
            raise SystemExit(batch_html.TIMEOUT_EXIT)
        return verify_suite(dataset, suite)

    def worker(command, **kwargs):
        try:
            batch_html.run_worker(Path(command[-1]))
        except SystemExit as error:
            return SimpleNamespace(returncode=error.code)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(criteria_batch, "verify", interrupt)
    monkeypatch.setattr(batch_html.subprocess, "run", worker)
    report, log = finished(batch_html.start_export(source, active, export_parent=tmp_path))
    assert calls == [STARTER.name, "Slow", "Survivor"]
    assert report.count("<section>") == 3 and report.count("Exact suite settings") == 2
    assert "Suite timed out" in report and "Slow: Could not run" in log


@pytest.mark.parametrize("selection", [None, "", "Engine checks"])
def test_both_launchers_forward_suite_choice(tmp_path, monkeypatch, selection):
    source = tmp_path / "data.csv"
    source.touch()
    args = ["--csv_file", str(source), "--export-pages-html"]
    if selection is not None:
        args.append("--criteria-suite")
        if selection:
            args.append(selection)
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", *args])
    assert startup_csv_options().criteria_suite == selection
    calls = []
    monkeypatch.setattr(run_server.subprocess, "call", lambda cmd, **kwargs: calls.append(cmd) or 0)
    monkeypatch.setattr(sys, "argv", ["run_server.py", *args])
    assert run_server.main() == 0
    cmd = calls[0]
    monkeypatch.setattr(sys, "argv", ["dashboard_server.py", *cmd[cmd.index("--") + 1:]])
    assert startup_csv_options().criteria_suite == selection
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", str(source), "--criteria-suite"])
    with pytest.raises(ValueError, match="requires --export-pages-html"):
        startup_csv_options()
    monkeypatch.setattr(sys, "argv", ["run_server.py", str(source), "--criteria-suite"])
    with pytest.raises(SystemExit):
        run_server.main()
