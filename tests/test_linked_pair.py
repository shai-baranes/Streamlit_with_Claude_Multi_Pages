"""Source-order linked changes, time spans and the Criteria Verification editor."""
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from framework import criteria, criteria_batch, criteria_store
from framework.criteria import (BLOCKED, FAIL, PASS, Suite, channel_state_suggestions,
                                default_criterion, linked_columns, validate_criterion, verify)
from framework.criteria_report import render_report
from framework.data import load_dataset

PAGE = next((Path(__file__).resolve().parents[1] / "pages").glob("*Criteria_Verification.py"))
ON = ("ON_1", "ON_2")
OFF = ("OFF", "OFF")
WINDOW = ("IN_WIN_1", "IN_WIN_1")
OUT = ("OUT_WIN", "OUT_WIN")

# Preserve the sample's relevant changes while varying CSV chunk boundaries.
DATA = """% Time,link_1,link_2,Number
0,0,0,1
0.01, ,NULL,2
0.04, OFF ,0.000,3
0.06,ON_1,0,4
0.09,OFF,,5
0.11,OFF,OFF,6
0.21,ON_1,OFF,7
0.22,ON_1,ON_2,8
0.23,ON_1,ON_2,9
0.36,OFF,ON_2,10
0.37,OFF,OFF,11
0.48,IN_WIN_1,OFF,12
0.49,IN_WIN_1,IN_WIN_1,13
0.65,OUT_WIN,IN_WIN_1,14
0.66,OUT_WIN,OUT_WIN,15
0.79,IN_WIN_2,OUT_WIN,16
0.80,IN_WIN_2,IN_WIN_2,17
1.05,OUT_WIN,IN_WIN_2,18
1.06,OUT_WIN,OUT_WIN,19
"""


def source(tmp_path, data=DATA):
    path = tmp_path / "links.csv"
    path.write_text(data)
    return load_dataset(path, path.name, ["Number"])


def linked(**changes):
    criterion = default_criterion("linked_pair", name=changes.pop("name", None))
    criterion.options.update(left="link_1", right="link_2", pairs=(ON, WINDOW), maximum="10")
    criterion.options.update(changes)
    return criterion


def run(dataset, chunk=1, **changes):
    return verify(dataset, Suite("draft", 0, "Links", (linked(**changes),)), chunk_rows=chunk)


def test_linked_suggestions(tmp_path, monkeypatch):
    dataset = source(tmp_path)
    assert linked_columns(dataset) == ("link_1", "link_2")
    values = channel_state_suggestions(dataset, "link_1", linked=True)
    assert values.values == ("OFF", "ON_1", "IN_WIN_1", "OUT_WIN", "IN_WIN_2")
    assert channel_state_suggestions(dataset, "Number", linked=True) is None
    monkeypatch.setattr(criteria, "MAX_PREVIEW", 2)
    assert channel_state_suggestions(dataset, "link_1", linked=True).limited
    assert channel_state_suggestions(dataset, "link_1", linked=True, search="in_win").values == (
        "IN_WIN_1", "IN_WIN_2")


@pytest.mark.parametrize("chunk", [1, 7, 100])
def test_linked_initialization_and_exact_shift(tmp_path, chunk):
    dataset = source(tmp_path)
    pairs = (ON, OFF, WINDOW, OUT, ("IN_WIN_2", "IN_WIN_2"))
    result, = run(dataset, chunk, mode="Consistent", direction="Column 1 leads",
                  pairs=pairs, span=(ON, WINDOW), duration="270").results
    assert result.status == PASS and "6 matched" in result.observed
    assert "link_1 270 ms" in result.observed and "link_2 270 ms" in result.observed
    for maximum in (None, "0", "9.999"):
        failure, = run(dataset, chunk, maximum=maximum).results
        assert failure.status == FAIL and failure.violations == 2
        assert failure.evidence[0]["Signed delay (ms)"] == "10"
    assert run(dataset, chunk, direction="Column 2 leads").status == FAIL


def test_linked_span_uses_first_end_and_checks_each_signal(tmp_path):
    dataset = source(tmp_path)
    opts = dict(pairs=(WINDOW, OUT), span=(WINDOW, OUT))
    assert run(dataset, **opts, duration="170").status == PASS
    result, = run(dataset, **opts, duration="570").results
    assert result.status == FAIL and result.violations == 2
    assert {item["Span (ms)"] for item in result.evidence} == {"170"}
    changed = source(tmp_path, DATA.replace("0.66,", "0.661,"))
    assert run(changed, **opts, maximum="11", duration="170", tolerance="1").status == PASS
    result, = run(changed, **opts, maximum="11", duration="170", tolerance=".9999").results
    assert result.violations == 1 and result.evidence[0]["Column"] == "link_2"
    assert "171" in result.observed
    failure = run(changed, pairs=(WINDOW, OUT), maximum="11", mode="Consistent")
    assert failure.status == FAIL
    assert "Delay or direction changed" in render_report(failure)


def test_reverse_shift_and_missing_transitions(tmp_path):
    dataset = source(tmp_path, DATA.replace("0.21,ON_1,OFF", "0.21,OFF,ON_2"))
    assert run(dataset, mode="Variable").status == PASS
    assert run(dataset, mode="Consistent").status == FAIL
    assert run(dataset, direction="Column 1 leads").status == FAIL
    assert run(dataset, right="Missing").status == BLOCKED
    for a, b in [("ON_1", "OFF"), ("ON_2", "OFF")]:
        changed = source(tmp_path, DATA.replace(a, b))
        result, = run(changed, pairs=(ON,)).results
        assert result.status == FAIL and "Unmatched" in result.evidence[0]["Issue"]


def test_simultaneous_after_late_left_initialization(tmp_path):
    dataset = source(tmp_path, "% Time,link_1,link_2,Number\n0,NULL,OFF,1\n1,0,ON_2,2\n"
                     "2,OFF,OFF,3\n3,ON_1,ON_2,4\n3.1,ON_1,ON_2,5\n")
    for direction in criteria.LinkedPair.directions:
        result, = run(dataset, pairs=(ON,), direction=direction, maximum=None).results
        assert result.status == PASS and "1 matched" in result.observed


@pytest.mark.parametrize("options", [dict(left="link_2"), dict(pairs=()), dict(pairs=(ON, ON)),
                                     dict(pairs=(("0.00", "valid"),)), dict(maximum="-1"),
                                     dict(span=(ON, OFF), duration="1"), dict(span=(ON, WINDOW)),
                                     dict(tolerance="1"), dict(direction="invalid")])
def test_invalid_pair_settings(options):
    with pytest.raises(ValueError):
        validate_criterion(linked(**options))


def test_linked_editor_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source(tmp_path)
    app.run()

    def widget(kind, label):
        assert not app.exception
        return next(item for item in getattr(app, kind) if item.label == label)

    widget("button", "Add criterion").click().run()
    widget("selectbox", "Criterion template").select("linked_pair").run()
    assert widget("selectbox", "Column 1").options == ["link_1", "link_2"]
    widget("selectbox", "Column 1").select("link_1")
    widget("selectbox", "Column 2").select("link_2").run()
    assert widget("checkbox", "Require all mapped pairs").value
    widget("checkbox", "Require all mapped pairs").uncheck().run()
    widget("selectbox", "Pair 1 · Value 1").select("ON_1")
    widget("selectbox", "Pair 1 · Value 2").select("ON_2").run()
    widget("button", "Add pair").click().run()
    widget("selectbox", "Pair 2 · Value 1").select("IN_WIN_1")
    widget("selectbox", "Pair 2 · Value 2").select("IN_WIN_1").run()
    widget("selectbox", "Delay mode").select("Consistent")
    widget("selectbox", "Direction").select("Column 1 leads")
    widget("text_input", "Maximum delay (ms)").set_value("10")
    widget("checkbox", "Check time span between pairs").check().run()
    start = widget("selectbox", "Start pair")
    start.select(start.options[0])
    end = widget("selectbox", "End pair")
    end.select(end.options[1])
    widget("text_input", "Expected span (ms)").set_value("270")
    widget("text_input", "Criterion name").set_value("Link timing")
    widget("button", "Add to suite").click().run()
    widget("button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].iloc[-1] == PASS
    widget("button", "Save as new suite").click().run()
    widget("text_input", "Shared suite name").set_value("Linked suite")
    widget("button", "Save new suite").click().run()
    saved, = criteria_store.SuiteStore().list()
    assert saved.criteria[-1] == linked(name="Link timing", mode="Consistent", direction="Column 1 leads",
                                       require_all_pairs=False, span=(ON, WINDOW), duration="270")

    entry, = criteria_batch.select_suites(saved.name)
    report, status = criteria_batch._render_suite(source(tmp_path), entry, 0)
    assert status == verify(source(tmp_path), saved).status
    assert "270 ms" in report and "10 ms" in report and "Link timing" in report
    other = AppTest.from_file(str(PAGE))
    other.session_state["dataset"] = source(tmp_path)
    other.run()
    app = other
    widget("selectbox", "Suite").select(saved.id).run()
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "criteria_selection"] = 2
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget("button", "Edit selected criterion").click().run()
    assert not widget("checkbox", "Require all mapped pairs").value
    assert widget("selectbox", "Pair 1 · Value 1").value == "ON_1"
    assert widget("selectbox", "Pair 2 · Value 2").value == "IN_WIN_1"
    assert widget("selectbox", "End pair").index == 1
    assert widget("text_input", "Expected span (ms)").value == "270"
    [item for item in app.button if item.label == "Remove"][1].click().run()
    assert widget("selectbox", "End pair").value is None
    widget("selectbox", "Column 1").select("link_2").run()
    assert widget("selectbox", "Pair 1 · Value 1").value is None
    assert not app.exception


def test_incomplete_initialization_no_events_and_order(tmp_path):
    early = "% Time,link_1,link_2,Number\n0,OFF,NULL,1\n1,ON_1,0,2\n"
    assert run(source(tmp_path, early)).status == BLOCKED
    initialized = early + "2,OFF,OFF,3\n"
    assert run(source(tmp_path, initialized)).status == BLOCKED
    assert run(source(tmp_path, initialized), require_all_pairs=False).status == FAIL
    wrong = source(tmp_path, initialized + "3,ON_1,IN_WIN_1,4\n4,IN_WIN_1,ON_2,5\n")
    result, = run(wrong).results
    assert result.status == FAIL and result.violations == 2
    assert result.evidence[0]["Row 1"] == 4
    incomplete = source(tmp_path, initialized + "3,ON_1,ON_2,4\n")
    assert run(incomplete, span=(ON, WINDOW), duration="10").status == BLOCKED


@pytest.mark.parametrize("end,checked,unchecked", [
    (.20, BLOCKED, FAIL), (.21, FAIL, FAIL), (.22, BLOCKED, PASS),
    (.40, BLOCKED, PASS), (.48, FAIL, FAIL), (.49, PASS, PASS),
])
def test_pair_coverage_interval_and_short_csv(tmp_path, end, checked, unchecked):
    full = source(tmp_path)
    interval = load_dataset(full.source, full.name, ["Number"], seconds_range=(.11, end))
    subset = [line for line in DATA.splitlines()[1:] if .11 <= float(line.split(",")[0]) <= end]
    short = tmp_path / "short.csv"
    short.write_text(DATA.splitlines()[0] + "\n" + "\n".join(subset) + "\n")
    for dataset in (interval, load_dataset(short, short.name, ["Number"])):
        for required, expected in [(True, checked), (False, unchecked)]:
            opts = dict(require_all_pairs=required, span=(ON, WINDOW), duration="270")
            result, = run(dataset, **opts).results
            assert result.status == expected
            if end == .4:
                assert "IN_WIN_1" in result.observed and "Missing pairs" in result.observed
                if not required:
                    assert "Span skipped" in result.observed
                assert run(dataset, maximum="9", **opts).status == FAIL
            if end == .21:
                assert result.evidence[0]["Data row"] == (7 if dataset is interval else 2)
                assert "Missing pairs: IN_WIN_1" in result.observed


@pytest.mark.parametrize("clock", ["Seconds elapsed", "Seconds"])
def test_interval_uses_loaded_clock_and_original_rows(tmp_path, clock):
    # The report clock includes an out-of-range row between the two selected changes.
    path = tmp_path / "clocks.csv"
    path.write_text(f"Time,{clock},link_1,link_2,Number\n"
                    "31,1,OFF,OFF,1\n31.01,2,ON_1,OFF,2\n"
                    "invalid,9,OFF,OFF,3\n31.02,3,ON_1,ON_2,4\n")
    dataset = load_dataset(path, path.name, ["Number"], seconds_range=(1, 3))
    opts = dict(time="Time", pairs=(ON,))
    assert run(dataset, **opts).status == PASS
    result, = run(dataset, chunk=10, maximum="9", **opts).results
    assert result.violations == 1
    assert result.evidence[0]["Row 2"] == 4
    assert clock in result.expected


def test_shared_value_requires_exact_pair_and_span_order(tmp_path):
    active = source(tmp_path)
    shared = (ON, ("ON_1", "OTHER"))
    assert run(active, pairs=shared).status == BLOCKED
    assert run(active, pairs=shared, require_all_pairs=False).status == PASS
    for required in (True, False):
        # Both endpoints occur in reverse order. A third pair is entirely absent.
        result, = run(active, pairs=(ON, WINDOW, ("X", "Y")), span=(WINDOW, ON),
                      duration="270", require_all_pairs=required).results
        assert result.status == FAIL and "Missing span end" in result.evidence[0]["Issue"]


def test_mixed_suite_interval_and_reports(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    path = Path(__file__).resolve().parents[1] / "synthetic_sales_data_real_header_2.csv"
    active = load_dataset(path, path.name, ["Revenue"], seconds_range=(.11, .4))
    saved = criteria_store.SuiteStore().save("Partial", (linked(), criteria.STARTER.criteria[0]))
    verification = verify(active, saved, chunk_rows=17)
    pair, sampling = verification.results
    assert pair.status == BLOCKED and "1 matched transition" in pair.observed
    assert "1,500 intervals" in sampling.observed
    entry, = criteria_batch.select_suites(saved.name)
    batch, _ = criteria_batch._render_suite(active, entry, 0)
    for report in (render_report(verification), batch):
        assert "Require all mapped pairs" in report and "0.11–0.4" in report
        assert "Missing pairs: IN_WIN_1" in report


def test_legacy_pair_default(tmp_path):
    store = criteria_store.SuiteStore(tmp_path / "suites.sqlite3")
    store.save("Legacy", (linked(),))
    with store.connect(write=True) as db:
        payload = json.loads(db.execute("SELECT criteria FROM suites").fetchone()[0])
        del payload[0]["options"]["require_all_pairs"]
        db.execute("UPDATE suites SET criteria = ?", (json.dumps(payload),))
    saved, = store.list()
    assert saved.criteria[0].options["require_all_pairs"] is True


def test_multiple_starts_and_fractional_delays(tmp_path):
    active = source(tmp_path, """% Time,link_1,link_2,Number
0,OFF,OFF,0
1.00000,ON_1,OFF,1
1.00025,ON_1,ON_2,2
1.001,OFF,OFF,3
1.002,ON_1,OFF,4
1.00225,ON_1,ON_2,5
1.003,IN_WIN_1,ON_2,6
1.00325,IN_WIN_1,IN_WIN_1,7
""")
    settings = dict(span=(ON, WINDOW), duration="2", maximum=".25", mode="Consistent")
    result, = run(active, tolerance="1", **settings).results
    assert result.status == PASS and "2 spans" in result.observed and "0.25 ms" in result.observed
    assert run(active, tolerance=".99", **settings).status == FAIL


def test_late_text_discovery_and_expired_changes(tmp_path):
    csv = "% Time,link_1,link_2,Number\n" + "0,0.000, ,0\n" * 10001
    csv += "1,OFF,OFF,1\n1.01,ON_1,OFF,2\n1.02,ON_1,OFF,3\n1.03,ON_1,ON_2,4\n"
    active = source(tmp_path, csv)
    assert linked_columns(active) == ("link_1", "link_2")
    result, = run(active, chunk=1000, pairs=(ON,), maximum="1").results
    assert result.status == FAIL and "Unmatched" in result.evidence[0]["Issue"]


def test_missing_time_and_invalid_timestamps(tmp_path):
    active = source(tmp_path, DATA.replace("0.21,", "bad,"))
    assert run(active, time="invalid").status == BLOCKED
    result, = run(active).results
    assert result.status == FAIL and "timestamp" in result.evidence[0]["Issue"]
