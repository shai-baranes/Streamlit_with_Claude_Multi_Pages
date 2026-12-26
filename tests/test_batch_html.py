from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import sys
import time
from threading import Event, Thread
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from streamlit.testing.v1 import AppTest

from framework import batch_html, data
from framework.cli import startup_csv_options
import run_server


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("custom", [True, False])
def test_manual_export_reuses_applied_data_and_reserves_new_folder(tmp_path, monkeypatch, custom):
    from framework import home

    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(batch_html, "_claimed", True)
    source = tmp_path / "input.csv"
    source.write_text("Seconds,Extra\n0,a\n1,b\n2,c\n")
    args = ["Load CSV.py", "--csv_file", str(source)]
    parent = tmp_path
    if custom:
        parent = tmp_path / "my reports"
        args.extend(["--export-pages-html", str(parent), "--criteria-suite", "Startup only"])
    monkeypatch.setattr(sys, "argv", args)
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    app.slider[0].set_range(1.0, 2.0)
    app.multiselect[0].set_value(["Extra"])
    next(b for b in app.button if b.label == "Apply columns").click().run()
    committed = app.session_state["dataset"]
    source.unlink()
    # Edits in the projection form have not been submitted for this export.
    app.slider[0].set_range(0.0, 2.0)
    app.multiselect[0].set_value([])

    def no_reload(*args, **kwargs):
        pytest.fail("Manual export reparsed the CSV on the dashboard")

    monkeypatch.setattr(home, "load_dataset", no_reload)
    calls = []
    finished = Event()

    def supervise(job, stream, settings):
        with stream:
            calls.append((settings, stream.read()))
        finished.set()

    monkeypatch.setattr(batch_html, "_supervise", supervise)
    for name in ("streamlit_pages", "streamlit_pages_2"):
        finished.clear()
        app.button(key="home:export-local").click().run()
        job = app.session_state["home:batch-job"]
        assert job.folder == parent / name and not job.private
        assert app.button(key="home:export-local").disabled
        assert job.version == committed.version
        assert finished.wait(5)
        job.done = True
        app.run()
        assert not app.exception
    assert len(calls) == 2
    for settings, content in calls:
        assert settings["source_path"] == str(source)
        assert settings["criteria_suite"] is None
        assert settings["columns"] == ["Seconds", "Extra"]
        assert settings["range"] == (1.0, 2.0) and settings["rows"] == 2
        assert content == committed.source.read_bytes()


def test_manual_load_all_write_failure_allows_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    source = tmp_path / "input.csv"
    source.write_text("Seconds,Extra\n0,a\n1,b\n")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", str(source), "--load-all"])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    assert all(b.label != "Apply columns" for b in app.button)
    version = app.session_state["dataset"].version

    def denied(parent):
        raise PermissionError(f"Access denied to {parent}")

    monkeypatch.setattr(batch_html, "reserve_output", denied)
    for _ in range(2):
        app.button(key="home:export-local").click().run()
        assert not app.exception and "Access denied" in app.error[0].value
        assert app.session_state["dataset"].version == version
        assert not app.button(key="home:export-local").disabled


@pytest.mark.parametrize("folder, expected", [
    ("Flight logs", "…/Flight logs/same.csv (partial, assumed from export folder)"),
    (None, "Unavailable (no export folder selected)"),
])
def test_upload_export_replaces_startup_destination_and_is_private(tmp_path, monkeypatch, folder, expected):
    from framework import page_export

    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(batch_html, "_claimed", True)
    source = tmp_path / "same.csv"
    source.write_text("Seconds\n1\n")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--csv_file", str(source),
                                      "--export-pages-html", str(tmp_path / "custom")])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    assert app.button(key="home:export-local")
    app.file_uploader[0].set_value((source.name, b"Seconds\n3\n4\n", "text/csv")).run()
    assert "home:export-origin" not in app.session_state
    assert "home:export-local" not in app.session_state
    next(b for b in app.button if b.label == "Apply columns").click().run()
    active = app.session_state["dataset"]
    app.session_state["home:export-request"] = {"version": "stale"}
    app.run()
    assert "home:batch-job" not in app.session_state

    finished = Event()

    def supervise(job, stream, settings):
        with stream:
            settings["pages"] = []
            batch_html._checkpoint(tmp_path, settings, {"current": None, "outcomes": {}}, complete=True)
            (job.folder / "Page.html").write_text("<p>Report</p>")
            (job.folder / "source.csv").write_text("private")
        job.done = True
        finished.set()

    monkeypatch.setattr(batch_html, "_supervise", supervise)
    app.session_state["home:export-request"] = {
        "version": active.version, "folder": bool(folder), "folderName": folder,
    }
    app.run()
    job = app.session_state["home:batch-job"]
    assert job.private and bool(job.transfer_id) == bool(folder) and job.folder.parent == active.source.parent
    assert not (tmp_path / "custom").exists()
    assert finished.wait(5) and job.done
    app.run()
    assert not app.exception and app.get("download_button")
    with ZipFile(BytesIO(page_export._archive(job.folder))) as saved:
        assert sorted(saved.namelist()) == ["streamlit_pages/Page.html", "streamlit_pages/summary.txt"]
        summary = saved.read("streamlit_pages/summary.txt").decode("utf-8")
        assert f"  - CSV source path: {expected}\n" in summary
        assert str(tmp_path) not in summary
    app.button[0].click().run()
    assert not job.folder.exists()


@pytest.mark.parametrize("address, host, origin, forwarded, allowed", [
    ("::1", "localhost:8501", "http://localhost:8501", False, True),
    ("127.0.0.1", "127.0.0.1:8503", "http://127.0.0.1:8503", False, True),
    ("10.0.0.1", "localhost:8501", "http://localhost:8501", False, False),
    (None, "localhost:8501", "http://localhost:8501", False, False),
    ("::1", "localhost:8501", "http://localhost:8501", True, False),
    ("::1", "localhost:8501", "https://example.org", False, False),
    ("::1", "localhost.example.org", "https://localhost.example.org", False, False),
])
def test_mac_dialog_requires_direct_local_browser(monkeypatch, address, host, origin, forwarded, allowed):
    from streamlit import runtime
    from streamlit.runtime import scriptrunner
    from framework import page_export

    headers = {"Host": host, "Origin": origin}
    if forwarded:
        headers["X-Forwarded-For"] = "10.0.0.1"
    client = SimpleNamespace(client_context=SimpleNamespace(remote_ip=address))
    monkeypatch.setattr(page_export, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(page_export, "st", SimpleNamespace(context=SimpleNamespace(headers=headers)))
    monkeypatch.setattr(scriptrunner, "get_script_run_ctx", lambda: SimpleNamespace(session_id="local"))
    monkeypatch.setattr(runtime, "exists", lambda: True)
    monkeypatch.setattr(runtime, "get_instance", lambda: SimpleNamespace(get_client=lambda _: client))
    assert page_export._local_mac() is allowed


def test_mac_upload_export_uses_chooser_and_preserves_previous_on_cancel(tmp_path, monkeypatch):
    from framework import page_export

    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(page_export, "_local_mac", lambda: True)
    parent = tmp_path / "CSV files"
    parent.mkdir()
    (parent / "streamlit_pages").mkdir()
    name = 'data "1".csv'
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    app.file_uploader[0].set_value((name, b"Seconds\n1\n2\n", "text/csv")).run()
    next(b for b in app.button if b.label == "Apply columns").click().run()
    active = app.session_state["dataset"]
    responses = iter([f"{parent}/\n", "\n", "\n"])

    def choose(command, **kwargs):
        assert command == ["/usr/bin/osascript", "-", name] and name not in kwargs["input"]
        return SimpleNamespace(stdout=next(responses))

    def export(source, dataset, *, export_parent, criteria_suite, source_path):
        assert source_path == f"{parent / name} (assumed from export folder)"
        assert criteria_suite is None
        assert source == active.source and dataset.version == active.version
        folder = batch_html.reserve_output(export_parent)
        (folder / "summary.txt").write_text("Complete")
        return batch_html.BatchJob(folder=folder, done=True, version=dataset.version)

    monkeypatch.setattr(page_export.subprocess, "run", choose)
    monkeypatch.setattr(batch_html, "start_export", export)
    for _ in range(3):
        app.session_state["home:export-request"] = {"version": active.version, "macPicker": True}
        app.run()
        job = app.session_state["home:batch-job"]
        assert not app.exception and not app.get("download_button")
        assert not job.private and job.folder == parent / "streamlit_pages_2"
        assert str(job.folder) in [item.value for item in app.text]
    assert next(responses, None) is None
    app.button[0].click().run()
    assert (job.folder / "summary.txt").is_file()


@pytest.mark.parametrize("local", [False, True])
def test_remote_or_unavailable_mac_chooser_keeps_zip(tmp_path, monkeypatch, local):
    from framework import page_export

    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(page_export, "_local_mac", lambda: local)

    def unavailable(name):
        assert local, "Remote browser requested a desktop prompt"
        raise OSError("No GUI")

    def export(source, dataset, *, export_parent, criteria_suite, source_path):
        assert source_path == "Unavailable (no export folder selected)"
        assert criteria_suite is None
        assert export_parent is None
        folder = batch_html.reserve_output(source.parent)
        (folder / "summary.txt").write_text("Complete")
        return batch_html.BatchJob(folder=folder, done=True, version=dataset.version)

    monkeypatch.setattr(page_export, "_choose_mac_folder", unavailable)
    monkeypatch.setattr(batch_html, "start_export", export)
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    app.file_uploader[0].set_value(("upload.csv", b"Seconds\n1\n2\n", "text/csv")).run()
    next(b for b in app.button if b.label == "Apply columns").click().run()
    active = app.session_state["dataset"]
    app.session_state["home:export-request"] = {"version": active.version, "macPicker": True}
    app.run()
    job = app.session_state["home:batch-job"]
    assert not app.exception and job.private and job.folder.parent == active.source.parent
    assert app.get("download_button") and bool(app.warning) == local


def test_browser_transfer_limits_each_read_and_uses_only_published_reports(tmp_path):
    from framework.page_export import _chunk
    from base64 import b64decode

    (tmp_path / ".page-report.tmp").write_text("in progress")
    (tmp_path / "source.csv").write_text("private")
    report = b"x" * (2 * 1024**2) + b"tail"
    (tmp_path / "Page.html").write_bytes(report)
    first = _chunk(tmp_path, dict(index=0, offset=0))
    assert first["name"] == "Page.html" and first["count"] == 1
    block = b64decode(first["content"])
    assert len(block) < len(report)
    last = _chunk(tmp_path, dict(index=0, offset=len(block)))
    assert block + b64decode(last["content"]) == report
    with pytest.raises(ValueError):
        _chunk(tmp_path, dict(index=-1, offset=0))
    with pytest.raises(ValueError):
        _chunk(tmp_path, dict(index=0, offset=len(report) + 1))


def test_batch_flag_requires_source_and_is_forwarded(tmp_path, monkeypatch):
    source = tmp_path / "my data.csv"
    source.write_text("Seconds\n1\n")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--export-pages-html"])
    with pytest.raises(ValueError, match="requires a startup CSV"):
        startup_csv_options()
    monkeypatch.setattr(sys, "argv", ["run_server.py", "--export-pages-html"])
    with pytest.raises(SystemExit):
        run_server.main()
    calls = []
    monkeypatch.setattr(run_server.subprocess, "call", lambda cmd, **kwargs: calls.append(cmd) or 0)
    monkeypatch.setattr(sys, "argv", ["run_server.py", "--csv_file", str(source), "--export-pages-html"])
    assert run_server.main() == 0
    assert calls[0][-4:] == ["--", "--csv_file", str(source), "--export-pages-html"]


def test_direct_export_preserves_positional_csv_after_flag(tmp_path, monkeypatch):
    source = tmp_path / "data.csv"
    source.touch()
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--export-pages-html", str(source), "--load-all"])
    options = startup_csv_options()
    assert options.path == source and options.export_pages_html and options.export_parent is None
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--export-pages-html", "./reports"])
    with pytest.raises(ValueError, match="requires a startup CSV"):
        startup_csv_options()


@pytest.mark.parametrize("args", [
    ("dashboard_server.py", "--csv_file", "PATH", "--all-columns"),
    ("Load CSV.py", "PATH", "--load-all"),
    ("Load CSV.py", "PATH"),
])
def test_applied_startup_projection_triggers_batch(tmp_path, monkeypatch, args):
    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    source = tmp_path / "startup.csv"
    source.write_text("Seconds,Other\n0,a\n1,b\n2,c\n")
    monkeypatch.setattr(sys, "argv", [*(str(source) if arg == "PATH" else arg for arg in args),
                                     "--export-pages-html", "--criteria-suite", "Selected suite"])
    calls = []
    monkeypatch.setattr(batch_html, "start_batch",
                        lambda path, dataset, *, export_parent, criteria_suite:
                        calls.append((path, dataset, export_parent, criteria_suite)))
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    if args == ("Load CSV.py", "PATH"):
        assert not calls
        app.slider[0].set_range(1.0, 2.0)
        app.multiselect[0].set_value(["Other"])
        next(b for b in app.button if b.label == "Apply columns").click().run()
        assert calls[0][1].frame.Seconds.tolist() == [1, 2]
    assert not app.exception and len(calls) == 1
    assert calls[0][0] == source
    assert calls[0][2] is None
    assert calls[0][3] == "Selected suite"
    assert list(calls[0][1].frame) == ["Seconds", "Other"]
    app.run()
    app.file_uploader[0].set_value((source.name, b"Seconds,Other\n4,new\n", "text/csv")).run()
    next(b for b in app.button if b.label == "Apply columns").click().run()
    assert not app.exception and len(calls) == 1
    assert app.session_state["dataset"].frame.Seconds.tolist() == [4]


@pytest.mark.parametrize("mode", ["default", "relative", "absolute"])
def test_direct_export_parent(tmp_path, monkeypatch, mode):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(batch_html, "_claimed", False)
    source = tmp_path / "input" / "data.csv"
    source.parent.mkdir()
    source.write_text("Seconds\n1\n2\n")
    parent = source.parent if mode == "default" else tmp_path / "my reports" / "today"
    args = ["Load CSV.py", "--csv_file", str(source.relative_to(tmp_path)), "--export-pages-html"]
    if mode == "relative":
        args.append(str(parent.relative_to(tmp_path)))
    elif mode == "absolute":
        args.append(str(parent))
        (parent / "streamlit_pages").mkdir(parents=True)
    monkeypatch.setattr(sys, "argv", args)
    # Run a small real export with the worker's usual app directory.
    monkeypatch.setattr(batch_html, "discover_pages", lambda _: [ROOT / "pages" / "0_🔧_Engineering_Explorer.py"])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    job = app.session_state["home:batch-job"]
    assert job.folder == parent / ("streamlit_pages_2" if mode == "absolute" else "streamlit_pages")
    assert str(job.folder) in [item.value for item in app.text]
    if mode != "default":
        assert not (source.parent / "streamlit_pages").exists()
    deadline = time.monotonic() + 30
    while not job.done and time.monotonic() < deadline:
        time.sleep(0.05)
    assert job.done and not job.error
    summary = (job.folder / "summary.txt").read_text(encoding="utf-8")
    assert "HTML batch complete" in summary
    assert f"  - CSV source path: {source.resolve()}\n" in summary
    assert list(job.folder.glob("*.html"))


def test_export_parent_is_a_file(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    monkeypatch.setattr(batch_html, "_claimed", False)
    source = tmp_path / "data.csv"
    source.write_text("Seconds\n1\n2\n")
    parent = tmp_path / "reports"
    parent.write_text("existing")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", "--csv_file", str(source),
                                     "--export-pages-html", str(parent)])
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    assert not app.exception and len(app.session_state["dataset"].frame) == 2
    assert str(parent) in app.error[0].value
    assert parent.read_text() == "existing" and not (tmp_path / "streamlit_pages").exists()


def test_replacement_before_first_apply_cannot_start_batch(tmp_path, monkeypatch):
    monkeypatch.setattr(data, "ROOT", tmp_path / "private")
    source = tmp_path / "startup.csv"
    source.write_text("Seconds\n0\n1\n")
    monkeypatch.setattr(sys, "argv", ["Load CSV.py", str(source), "--export-pages-html"])

    def unexpected(*args, **kwargs):
        pytest.fail("The replacement upload claimed the startup batch")

    monkeypatch.setattr(batch_html, "start_batch", unexpected)
    app = AppTest.from_file(str(ROOT / "Load CSV.py")).run()
    app.file_uploader[0].set_value((source.name, b"Seconds\n7\n", "text/csv")).run()
    next(b for b in app.button if b.label == "Apply columns").click().run()
    assert not app.exception
    assert app.session_state["dataset"].frame.Seconds.tolist() == [7]


def test_concurrent_claims_and_atomic_output_folders(tmp_path, monkeypatch):
    source = tmp_path / "in.csv"
    source.touch()
    dataset = SimpleNamespace(source=source, name=source.name, selected=[], seconds_range=None, frame=[])
    monkeypatch.setattr(batch_html, "_claimed", False)
    ran = Event()

    def fake_worker(job, stream, settings):
        stream.close()
        ran.set()

    monkeypatch.setattr(batch_html, "_supervise", fake_worker)
    with ThreadPoolExecutor(4) as pool:
        folders = list(pool.map(batch_html.reserve_output, [tmp_path] * 4))
        jobs = list(pool.map(lambda _: batch_html.start_batch(source, dataset), range(4)))
    assert {path.name for path in folders} == {
        "streamlit_pages", "streamlit_pages_2", "streamlit_pages_3", "streamlit_pages_4",
    }
    assert [job.folder.name for job in jobs if job] == ["streamlit_pages_5"]
    assert ran.wait(5)


def test_unwritable_output_leaves_a_failed_job(tmp_path, monkeypatch):
    source = tmp_path / "data.csv"
    source.touch()
    monkeypatch.setattr(batch_html, "_claimed", False)

    def denied(_):
        raise PermissionError("Cannot create output directory")

    monkeypatch.setattr(batch_html, "reserve_output", denied)
    job = batch_html.start_batch(source, SimpleNamespace(source=source))
    assert job.done and job.folder is None and "Cannot create" in job.error


@pytest.mark.parametrize("stamp_type", ["legacy", "operational", "plain"])
def test_batch_summary_preserves_release_and_csv_metadata(tmp_path, monkeypatch, stamp_type, operational_report):
    from utils import application_version_caption

    source = tmp_path / "data.csv"
    stamp, entries = operational_report
    field = "% Time"
    if stamp_type == "legacy":
        stamp = "% version: 1.5\n% start time: 18:00:30.35\n% end time: 19:20:54.22\n"
        field = "Seconds"
        entries = ("version: 1.5", "start time: 18:00:30.35", "end time: 19:20:54.22",
                   "Elapsed time: 01:20:23.87")
    elif stamp_type == "plain":
        stamp, entries, field = "", (), "Seconds"
    source.write_text(stamp + field + "\n1\n1.010\n", encoding="utf-8")
    interval = (0.010, 0.010) if stamp_type == "operational" else None
    dataset = data.load_dataset(source, source.name, [field], seconds_range=interval)
    if interval:
        assert dataset.frame["Seconds elapsed"].tolist() == [0.010]
        def unexpected_scan(*args):
            pytest.fail("Batch export should reuse the committed time origin")
        monkeypatch.setattr(data, "inspect_report_time_origin", unexpected_scan)
    batch_html.reserve_output(tmp_path)
    monkeypatch.setattr(batch_html, "_claimed", False)
    monkeypatch.setattr(batch_html, "discover_pages", lambda _: [])

    threads = []
    summaries = []

    def track_thread(*args, **kwargs):
        thread = Thread(*args, **kwargs)
        threads.append(thread)
        return thread

    def run_worker(command, **kwargs):
        summaries.append((tmp_path / "streamlit_pages_2" / "summary.txt").read_text(encoding="utf-8"))
        batch_html.run_worker(Path(command[-1]))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(batch_html, "Thread", track_thread)
    monkeypatch.setattr(batch_html.subprocess, "run", run_worker)
    job = batch_html.start_batch(source, dataset)
    threads[0].join(10)
    assert job.done and job.error is None
    assert job.folder.name == "streamlit_pages_2"
    summaries.append((job.folder / "summary.txt").read_text(encoding="utf-8"))

    expected_metadata = "\n".join(f"  - {entry}" for entry in (f"CSV source path: {source}", *entries))
    for summary, status in zip(summaries, ("Exporting HTML", "HTML batch complete"), strict=True):
        assert summary.startswith(status + " · 0 of 0 pages processed\n")
        assert summary.count("CSV source path:") == 1
        if interval:
            assert "Seconds elapsed interval: 0.01 to 0.01" in summary
        assert f"\n{application_version_caption()}\n\nCSV metadata:\n{expected_metadata}\n" in summary


def test_readiness_requires_completed_page_after_staging(tmp_path):
    from utils import application_version

    source = tmp_path / "data.csv"
    source.write_text("Seconds\n1\n")
    dataset = data.load_dataset(source, source.name, ["Seconds"])
    page = tmp_path / "page.py"
    release = tmp_path / "release"
    page.write_text(f"""
from pathlib import Path
from time import sleep
from framework.state import ui
st = ui(__file__).exportable_page(title="Readiness")
st.text("Complete page content")
st.finish_html_export()
while not Path({str(release)!r}).exists():
    sleep(0.01)
raise RuntimeError("after export hook")
""")
    destination = batch_html.ReportDestination(tmp_path)
    result = []
    runner = Thread(target=lambda: result.append(batch_html.run_page(page, dataset, destination)), daemon=True)
    runner.start()
    try:
        import time

        deadline = time.monotonic() + 10
        while destination.filename is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert destination.temporary.exists() and not list(tmp_path.glob("*.html"))
    finally:
        release.touch()
        runner.join(10)
    assert result == ["Failed · after export hook"]
    assert not list(tmp_path.glob("*.html"))

    page.write_text(page.read_text().split("while not Path")[0])
    assert batch_html.run_page(page, dataset, batch_html.ReportDestination(tmp_path)) == "Saved · Readiness.html"
    html = (tmp_path / "Readiness.html").read_text()
    assert html.endswith("</body></html>")
    assert f'<p class="report-version">flight-story ver: {application_version()}</p>' in html
