from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from framework import criteria, criteria_store
from framework.criteria import BLOCKED, FAIL, PASS, STARTER, Criterion, Suite, verify
from framework.criteria_report import render_report
from framework.criteria_store import SuiteError, SuiteStore
from framework.data import load_dataset

ROOT = Path(__file__).resolve().parents[1]
PAGE = next((ROOT / "pages").glob("*Criteria_Verification.py"))


def dataset(tmp_path, text, columns=(), seconds_range=None, name="source.csv"):
    path = tmp_path / name
    path.write_text(text)
    return load_dataset(path, name, columns, seconds_range=seconds_range)


def test_sample_complete_source_even_with_projection():
    path = ROOT / "synthetic_sales_data_real_header.csv"
    active = load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 20))
    run = verify(active, STARTER, chunk_rows=13)
    assert len(active.frame) < run.rows == 1500
    assert run.status == PASS
    assert "1,499 intervals" in run.results[0].observed
    assert "121, 141, 161, 181" in run.results[1].observed


def test_sampling_boundaries_original_order_and_missing_columns(tmp_path):
    active = dataset(tmp_path,
                     "% Report details\n%  Time ,Seconds\n90000,100\n90000.009,101\n"
                     "90000.020,102\n90000.040,103\n90000.039,104\n90000.039,105\n"
                     "bad,106\n90000.068,107\n90000.077,108\n",
                     ["Seconds"], (100, 102))
    run = verify(active, STARTER, chunk_rows=2)
    cadence, power = run.results
    assert cadence.status == FAIL and power.status == BLOCKED
    assert run.rows == 9 and run.status == FAIL
    assert cadence.violations == 5
    assert [example["Data row"] for example in cadence.evidence] == [4, 5, 6, 7, 8]
    assert [example["Delta (ms)"] for example in cadence.evidence] == ["20", "-1", "0", "", ""]
    assert "Missing columns" in power.observed


def power_result(tmp_path, transitions, *, starting="OFF"):
    states = [starting] * 4
    lines = ["% Time,Power_1,Power_2,Power_3,Power_4", "0," + ",".join(states)]
    for timestamp, changes in transitions:
        for index, value in changes:
            states[index] = value
        lines.append(timestamp + "," + ",".join(states))
    active = dataset(tmp_path, "\n".join(lines) + "\n")
    suite = replace(STARTER, criteria=(STARTER.criteria[1],))
    return verify(active, suite, chunk_rows=2).results[0]


def test_power_multiple_sequences_and_fractional_delay(tmp_path):
    transitions = [
        ("0.1", [(0, "ON")]), ("0.3", [(1, "ON")]),
        ("0.5", [(2, "ON")]), ("0.7", [(3, "ON")]),
        ("1", [(0, "OFF"), (1, "OFF"), (2, "OFF"), (3, "OFF")]),
        ("1.1", [(0, " on ")]), ("1.3", [(1, "ON")]),
        ("1.5", [(2, "ON")]), ("1.7", [(3, "ON")]),
    ]
    result = power_result(tmp_path, transitions)
    assert result.status == PASS and "2 complete" in result.observed
    transitions[-1] = ("1.70000000000000000000000000000001", [(3, "ON")])
    result = power_result(tmp_path, transitions)
    assert result.status == FAIL and result.violations == 1
    assert result.evidence[0]["Data row"] == 10
    assert result.evidence[0]["Delta (ms)"] == "200.00000000000000000000000000001"


@pytest.mark.parametrize(("transitions", "first_failure"), [
    ([], "No complete startup was observed."),
    ([("0.1", [(0, "ON")])], "Incomplete startup"),
    ([("0.1", [(0, "ON"), (1, "ON")])], "Simultaneous transitions"),
    ([("0.1", [(1, "ON")])], "Out-of-order or repeated transition"),
    ([("0.1", [(0, "ON")]), ("0.2", [(0, "OFF")]), ("0.3", [(0, "ON")])],
     "Out-of-order or repeated transition"),
])
def test_power_missing_simultaneous_or_repeated_edges(tmp_path, transitions, first_failure):
    result = power_result(tmp_path, transitions)
    assert result.status == FAIL
    assert result.evidence[0]["Issue"] == first_failure


def test_range_allowed_values_and_bounded_report(tmp_path):
    active = dataset(tmp_path, "reading,state\n" + " ,<script>\n" * 25 +
                     "100, on \n101,OFF\n", ["reading"])
    suite = Suite("custom", 1, "<Suite>", (
        Criterion("Temperature", "range", {"column": "reading", "lower": "0", "upper": "100"}),
        Criterion("Valid states", "allowed", {"column": "state", "values": ("ON", "OFF")}),
        replace(STARTER.criteria[0], enabled=False),
    ))
    run = verify(active, suite, chunk_rows=3)
    assert [result.violations for result in run.results] == [26, 25]
    assert len(run.results[0].evidence) == 20
    assert run.results[0].evidence[-1]["Data row"] == 20
    html = render_report(run)
    assert "20 of 26 violations" in html and "#fee2e2" in html
    assert "&lt;Suite&gt;" in html and "&lt;script&gt;" in html and "<script>" not in html


def range_criterion(**options):
    return Criterion("Temperature", "range", {
        "column": "reading", "lower": "-10", "upper": "100",
        "expected_lower": "-0.125", "expected_upper": "0.125", **options,
    })


@pytest.mark.parametrize(("readings", "expected_upper", "matches", "violations"), [
    ("50\n50\n-0.125\n0.125\n0.12500000000000000000000000001\n", "0.125", 2, 0),
    ("50\n50\n-0.125\n-0.12500000000000000000000000001\n", "-0.125", 1, 0),
    ("50\n75\n", "0.125", 0, 1),
    ("101\n-0.125\n", "0.125", 1, 1),
    ("101\ninvalid\n", "0.125", 0, 3),
    ("", "0.125", 0, 1),
])
def test_expected_range_counts_matches_and_violations(
    tmp_path, monkeypatch, readings, expected_upper, matches, violations,
):
    source = dataset(tmp_path, "reading\n" + readings, ["reading"])
    suite = Suite("custom", 1, "Ranges", (range_criterion(expected_upper=expected_upper),))
    scans = []
    read = criteria._read_csv_chunks

    def tracked_read(*args, **kwargs):
        scans.append(kwargs["usecols"])
        return read(*args, **kwargs)

    monkeypatch.setattr(criteria, "_read_csv_chunks", tracked_read)
    run = verify(source, suite, chunk_rows=2)
    assert scans == [["reading"]]
    result, = run.results
    assert result.status == (FAIL if violations else PASS)
    assert result.violations == violations
    noun = "value" if matches == 1 else "values"
    assert f"{matches} {noun} within the expected range" in result.observed
    if not matches:
        message = f"No values found within the expected range [-0.125, {expected_upper}]."
        assert result.evidence[-1] == {"Issue": message}
        assert message in result.observed


def test_missing_expected_range_in_report_with_capped_evidence(tmp_path):
    source = dataset(tmp_path, "reading,state\n" + ",on\n" * 22 + "50,off\n", ["reading"])
    run = verify(source, Suite("custom", 1, "Ranges", (range_criterion(),)), chunk_rows=3)
    result, = run.results
    assert result.status == FAIL and result.violations == 23
    assert len(result.evidence) == 20
    assert result.evidence[-1]["Data row"] == 20
    html = render_report(run)
    assert "0 values within the expected range" in html
    assert "No values found within the expected range [-0.125, 0.125]." in html


@pytest.mark.parametrize(("changes", "message"), [
    ({"expected_lower": None}, "Enter both expected range bounds"),
    ({"expected_lower": ""}, "Expected minimum is required"),
    ({"expected_upper": "NaN"}, "Expected maximum must be a finite number"),
    ({"expected_lower": "1"}, "expected minimum must be less than or equal"),
    ({"expected_lower": "-11"}, "expected range must be within the allowed range"),
    ({"expected_upper": "101"}, "expected range must be within the allowed range"),
])
def test_validate_expected_range(changes, message):
    with pytest.raises(ValueError, match=message):
        criteria.validate_criterion(range_criterion(**changes))


def test_expected_range_shared_suite_compatibility(tmp_path):
    path = tmp_path / "suites.sqlite3"
    store = SuiteStore(path)
    saved = store.save("Ranges", (range_criterion(),))
    assert SuiteStore(path).list() == [saved]
    with store.connect(write=True) as db:
        payload = json.loads(db.execute("SELECT criteria FROM suites").fetchone()[0])
        del payload[0]["options"]["expected_lower"]
        del payload[0]["options"]["expected_upper"]
        db.execute("UPDATE suites SET criteria = ?", (json.dumps(payload),))
    legacy, = SuiteStore(path).list()
    assert legacy.criteria[0].options["expected_lower"] is None
    assert legacy.criteria[0].options["expected_upper"] is None
    source = dataset(tmp_path, "reading\n50\n", ["reading"])
    assert verify(source, legacy).status == PASS
    empty = dataset(tmp_path, "reading\n", ["reading"], name="empty.csv")
    assert verify(empty, legacy).status == BLOCKED
    absent = dataset(tmp_path, "other\n50\n", ["other"], name="absent.csv")
    assert verify(absent, saved).status == BLOCKED


def test_expected_values_can_appear_in_any_chunk(tmp_path):
    active = dataset(tmp_path, "state\nOFF\nOFF\n  oN  \n", ["state"])
    rule = Criterion("Valid states", "allowed", {
        "column": "state", "values": ("OFF", "ON", "FAULT"), "expected_values": ("OFF", "ON"),
    })
    result = verify(active, Suite("custom", 1, "States", (rule,)), chunk_rows=2).results[0]
    assert result.status == PASS and result.violations == 0


def test_missing_expected_values_survive_capped_evidence(tmp_path):
    active = dataset(tmp_path, "state\n" + "OTHER\n" * 22 + "OFF\n", ["state"])
    rule = Criterion("Valid states", "allowed", {
        "column": "state", "values": ("OFF", "ON", "FAULT"), "expected_values": ("ON", "FAULT"),
    })
    run = verify(active, Suite("custom", 1, "States", (rule,)), chunk_rows=3)
    result = run.results[0]
    assert result.status == FAIL and result.violations == 24
    assert result.evidence[-1]["Data row"] == 20
    assert "Missing expected values · 'ON', 'FAULT'" in result.observed
    assert "Missing expected values · &#39;ON&#39;, &#39;FAULT&#39;" in render_report(run)


def test_expected_values_with_empty_csv_and_legacy_suite(tmp_path):
    empty = dataset(tmp_path, "state\n", ["state"])
    rule = Criterion("Valid states", "allowed", {
        "column": "state", "values": ("OFF", "ON"), "expected_values": ("ON",),
    })
    store = SuiteStore(tmp_path / "suites.sqlite3")
    suite = store.save("States", (rule,))
    result = verify(empty, suite).results[0]
    assert result.status == FAIL and result.evidence == ({"Issue": "Missing expected value", "Expected": "ON"},)
    absent = dataset(tmp_path, "other\nON\n", ["other"], name="absent.csv")
    assert verify(absent, suite).results[0].status == BLOCKED
    with pytest.raises(ValueError, match="must also be an allowed value"):
        criteria.validate_criterion(replace(rule, options={**rule.options, "expected_values": ["FAULT"]}))

    with store.connect(write=True) as db:
        payload = json.loads(db.execute("SELECT criteria FROM suites").fetchone()[0])
        del payload[0]["options"]["expected_values"]
        db.execute("UPDATE suites SET criteria = ?", (json.dumps(payload),))
    legacy, = store.list()
    assert legacy.criteria[0].options["expected_values"] == ()
    assert verify(empty, legacy).results[0].status == BLOCKED


def test_shared_suite_revision_conflict(tmp_path):
    path = tmp_path / "suites.sqlite3"
    store = SuiteStore(path)
    assert store.list() == []
    author = store.save("Shared", STARTER.criteria)
    with pytest.raises(SuiteError, match="already exists"):
        store.save("shared", STARTER.criteria)

    def update(name):
        try:
            return SuiteStore(path).save(name, author.criteria, previous=author)
        except SuiteError as error:
            return str(error)

    with ThreadPoolExecutor(2) as workers:
        outcomes = list(workers.map(update, ("First edit", "Second edit")))
    assert sum(isinstance(outcome, Suite) for outcome in outcomes) == 1
    assert any("Reload" in outcome for outcome in outcomes if isinstance(outcome, str))
    assert len(store.list()) == 1 and store.list()[0].revision == 2


def widget(app, kind, label):
    return next(item for item in getattr(app, kind) if item.label == label)


def test_expected_range_editor_add_save_and_edit(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "reading\n10\n85\n90\n", ["reading"])
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("range").run()
    widget(app, "selectbox", "Numeric column").select("reading").run()
    require = "Require at least one value within an expected range"
    assert not widget(app, "checkbox", require).value
    assert all(item.label != "Expected minimum" for item in app.text_input)
    widget(app, "checkbox", require).check().run()
    widget(app, "button", "Add to suite").click().run()
    assert any("Expected minimum is required" in item.value for item in app.error)
    widget(app, "text_input", "Expected minimum").set_value("80.5")
    widget(app, "text_input", "Expected maximum").set_value("90").run()
    assert any("At least one value must be between 80.5 and 90" in item.value for item in app.text)
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].tolist()[-1] == PASS
    assert any("2 values within the expected range" in item.value for item in app.text)
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Temperature checks")
    widget(app, "button", "Save new suite").click().run()

    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    saved, = SuiteStore().list()
    widget(app, "selectbox", "Suite").select(saved.id).run()
    # Select the saved Numeric range row through the page's scoped table state.
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "criteria_selection"] = 2
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "checkbox", require).value
    assert widget(app, "text_input", "Expected minimum").value == "80.5"
    assert widget(app, "text_input", "Expected maximum").value == "90"
    widget(app, "checkbox", require).uncheck().run()
    assert all(item.label != "Expected minimum" for item in app.text_input)
    widget(app, "button", "Apply changes").click().run()
    widget(app, "button", "Save suite").click().run()
    widget(app, "button", "Save changes").click().run()
    revised, = SuiteStore().list()
    assert revised.id == saved.id and revised.revision == 2
    assert revised.criteria[-1].options["expected_lower"] is None
    assert revised.criteria[-1].options["expected_upper"] is None
    assert not app.exception


def test_verification_page_draft_save_and_private_results(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    scans = []

    def count_scan(active, suite, **kwargs):
        scans.append(active)
        return verify(active, suite, **kwargs)

    monkeypatch.setattr(criteria, "verify", count_scan)
    source = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n0.02,2\n",
                     ["Seconds"], (0, 1))
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    assert not app.download_button
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].tolist() == [PASS, BLOCKED]
    assert app.download_button
    widget(app, "button", "Edit selected criterion").click().run()
    widget(app, "text_input", "Target interval (ms)").set_value("invalid").run()
    widget(app, "button", "Apply changes").click().run()
    assert any("must be a finite number" in item.value for item in app.error)
    assert widget(app, "text_input", "Target interval (ms)").value == "invalid"
    widget(app, "button", "Cancel").click().run()
    assert "previous configuration" not in [item.value for item in app.warning]
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "text_input", "Target interval (ms)").value == "10"
    widget(app, "text_input", "Target interval (ms)").set_value("20")
    widget(app, "button", "Apply changes").click().run()
    assert any("previous configuration" in message.value for message in app.warning)
    assert len(scans) == 1
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].tolist() == [FAIL, BLOCKED]
    assert len(app.dataframe[1].value) == 2
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("allowed").run()
    widget(app, "selectbox", "State column").select("Seconds")
    allowed = "Allowed values, one per line"
    assert widget(app, "text_input", "Criterion name").value == "Allowed values"
    assert widget(app, "text_area", allowed).value == "OFF\nON"
    widget(app, "text_area", allowed).set_value("0\n1\n2\n3").run()
    widget(app, "multiselect", "Expected values").set_value(["1", "3"]).run()
    widget(app, "text_area", allowed).set_value("0\n1\n2\n4").run()
    assert widget(app, "multiselect", "Expected values").value == ["1"]
    widget(app, "multiselect", "Expected values").set_value(["1", "4"]).run()
    assert any("Each expected value must appear" in item.value and "'4'" in item.value for item in app.text)
    widget(app, "button", "Add to suite").click().run()
    assert app.dataframe[0].value["Criterion"].tolist() == ["100 Hz sampling", "Power-on sequence", "Allowed values"]
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("My checks")
    widget(app, "button", "Save new suite").click().run()
    saved_options = SuiteStore().list()[0].criteria[-1].options
    assert saved_options["values"] == ("0", "1", "2", "4")
    assert saved_options["expected_values"] == ("1", "4")
    assert len(scans) == 2
    assert not app.exception

    separate = AppTest.from_file(str(PAGE))
    separate.session_state["dataset"] = source
    separate.run()
    assert "My checks" in widget(separate, "selectbox", "Suite").options
    assert not separate.download_button

    app.session_state["dataset"] = dataset(tmp_path, "% Time\n0\n", name="replacement.csv")
    app.run()
    assert not app.download_button and not app.exception


def test_add_template_preview_and_confirm_removal(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("transitions").run()
    assert any("Power_1 → Power_2 → Power_3 → Power_4" in item.value for item in app.text)
    widget(app, "selectbox", "Criterion template").select("range").run()
    widget(app, "selectbox", "Numeric column").select("Seconds").run()
    assert any("between 0 and 100" in item.value for item in app.text)
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "text_input", "Criterion name").value == "Numeric range"
    widget(app, "button", "Remove criterion").click().run()
    assert any("Remove “Numeric range”" in item.value for item in app.text)
    widget(app, "button", "Keep criterion").click().run()
    assert widget(app, "text_input", "Criterion name").value == "Numeric range"
    widget(app, "button", "Remove criterion").click().run()
    widget(app, "button", "Confirm removal").click().run()
    assert app.dataframe[0].value["Criterion"].tolist() == ["100 Hz sampling", "Power-on sequence"]
    assert not app.exception
