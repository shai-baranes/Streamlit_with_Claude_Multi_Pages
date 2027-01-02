from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import re

import pytest
from streamlit.proto.WidgetStates_pb2 import WidgetState
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.element_tree import Selectbox

from framework import criteria, criteria_editor, criteria_store
from framework.criteria import BLOCKED, FAIL, PASS, STARTER, Criterion, Suite, verify
from framework.criteria_expression import strip_debug_prints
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
    active = load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 12))
    run = verify(active, STARTER, chunk_rows=13)
    assert len(active.frame) == 201 < run.rows == 1501
    assert run.status == FAIL
    cadence, power = run.results
    # The initial zero-coordinate row repeats the first timestamp, and the
    # final source timestamp gives an 18.289 ms interval.
    assert cadence.status == FAIL and cadence.violations == 2
    assert "1,500 intervals" in cadence.observed
    assert [item["Issue"] for item in cadence.evidence] == ["Duplicate timestamp", "Interval outside limits"]
    assert [item["Data row"] for item in cadence.evidence] == [2, 1501]
    assert [item["Delta (ms)"] for item in cadence.evidence] == ["0", "18.289"]
    assert power.status == PASS and power.violations == 0
    assert "122, 142, 162, 182" in power.observed


def test_user_defined_criteria_share_text_cleanup(tmp_path):
    active = dataset(tmp_path, '% Time,State\n0," OFF "\n1,"IN WINDOW"\n2,"   "\n', ["% Time"])
    rule = custom_rule(
        'df["State"].iloc[0] == "OFF" and df["State"].iloc[1] == "IN WINDOW" and df["State"].isna().sum() == 1'
    )
    run = verify(active, replace(STARTER, criteria=(rule,)), chunk_rows=1)
    assert run.results[0].status == PASS


def test_sampling_boundaries_original_order_and_missing_columns(tmp_path):
    active = dataset(tmp_path,
                     "% Report details\n%  Time ,Seconds\n90000,100\n90000.009,101\n"
                     "90000.020,102\n90000.040,103\n90000.039,104\n90000.039,105\n"
                     "bad,106\n90000.068,107\n90000.077,108\n",
                     ["Seconds"], (0, 0.020))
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


def response_rule(**options):
    return Criterion("Timed response", "trigger_response", {
        "time": "% Time", "trigger_channel": "Trigger", "trigger_condition": "eq",
        "trigger_value": "ON", "response_channel": "Response", "response_condition": "eq",
        "response_value": "READY", "deadline": "200", **options,
    })


def response_run(active, **options):
    suite = Suite("custom", 1, "Responses", (response_rule(**options),))
    return verify(active, suite, chunk_rows=2)


@pytest.mark.parametrize(("trigger", "target", "prior", "reached"), [
    ("eq", "on", "OFF", " On "), ("gt", "5", "5.0", "5.0001"), ("lt", "5", "5.0", "4.9999"),
])
@pytest.mark.parametrize(("response", "target_value", "waiting", "matched"), [
    ("eq", "Ready", "HOLD", " READY "), ("gt", "10", "10", "10.001"), ("lt", "10", "10", "9.999"),
])
def test_trigger_response_condition_pairs(
    tmp_path, trigger, target, prior, reached, response, target_value, waiting, matched,
):
    active = dataset(tmp_path, f"%  Time ,Trigger,Response\n"
                     f"0,{prior},{waiting}\n0.01,{reached},{waiting}\n0.015,{reached},{matched}\n")
    result, = response_run(active, trigger_condition=trigger, trigger_value=target,
                           response_condition=response, response_value=target_value,
                           deadline="5").results
    assert result.status == PASS
    assert "1 trigger · 1 successful response · 0 missed responses" in result.observed
    assert "5 ms" in result.observed and "2 → 3" in result.observed


@pytest.mark.parametrize(("deadline", "status"), [("200", PASS), ("199", FAIL)])
def test_trigger_response_sample_exact_deadline(deadline, status):
    path = ROOT / "synthetic_sales_data_real_header.csv"
    # The sample events remain available even when outside the loaded projection.
    active = load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 12))
    run = response_run(active, trigger_channel="Power_1", response_channel="Power_2",
                       response_value="ON", trigger_start="OFF", response_start="OFF", deadline=deadline)
    result, = run.results
    assert run.rows == 1501 and result.status == status
    if status == PASS:
        assert "200 ms" in result.observed and "122 → 142" in result.observed
    else:
        assert result.violations == 1
        evidence, = result.evidence
        assert evidence["Issue"] == "Response too late"
        assert evidence["Trigger row"] == 122 and evidence["Data row"] == 142
        assert evidence["Elapsed (ms)"] == "200"
        assert "Response too late" in render_report(run)


def test_overlapping_triggers_and_first_row_baseline(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n"
                     "0,1.0,NO\n0.010,0,NO\n0.02,1,NO\n0.03,0,NO\n"
                     "0.04,1.00,NO\n0.05,1,READY\n0.06,1,READY\n")
    result, = response_run(active, trigger_value="1.000", trigger_start="1",
                           response_start=" no ", deadline="30").results
    assert result.status == PASS
    assert "2 triggers · 2 successful responses" in result.observed
    assert "10–30 ms" in result.observed
    result, = response_run(active, trigger_value="1", deadline="29").results
    assert result.status == FAIL and result.violations == 1
    assert "2 triggers · 1 successful response · 1 missed response" in result.observed
    assert result.evidence[0]["Trigger row"] == 3


def test_same_row_response_and_independent_start_checks(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,OFF,READY\n0.01,ON,READY\n")
    result, = response_run(active, deadline="0").results
    assert result.status == PASS and "0 ms" in result.observed and "2 → 2" in result.observed
    result, = response_run(active, trigger_start="off", response_start="WAIT").results
    assert result.status == FAIL and result.violations == 1
    assert result.evidence == ({
        "Issue": "Incorrect response starting value", "Data row": 2,
        "Trigger row": 2, "Trigger time (s)": "0.01", "Elapsed (ms)": "0",
        "Channel": "Response", "Expected": "WAIT", "Observed": "READY",
    },)


def test_no_trigger_no_response_and_fractional_deadline(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,ON,READY\n1,ON,READY\n")
    result, = response_run(active).results
    assert result.status == FAIL and result.evidence == ({"Issue": "No trigger was observed."},)
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,OFF,WAIT\n0.1,ON,WAIT\n", name="short.csv")
    result, = response_run(active).results
    assert result.status == FAIL and result.evidence[0]["Issue"] == "Missing response"
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,OFF,WAIT\n0.1,ON,WAIT\n"
                     "0.1000005,ON,READY\n", name="precise.csv")
    result, = response_run(active, deadline=".0005").results
    assert result.status == PASS
    result, = response_run(active, deadline=".000499999999999999999999999").results
    assert result.status == FAIL and result.evidence[0]["Elapsed (ms)"] == "0.0005"


@pytest.mark.parametrize(("timing", "response_time", "issue"), [
    ({"minimum_delay": "150"}, "0.100", "Response too early"),
    ({"minimum_delay": "150"}, "0.150", None),
    ({"minimum_delay": "150"}, "0.200", None),
    ({"minimum_delay": "150"}, "0.201", "Response too late"),
    ({"timing_mode": "specific", "expected_delay": "200"}, "0.199", "Response too early"),
    ({"timing_mode": "specific", "expected_delay": "200"}, "0.200", None),
    ({"timing_mode": "specific", "delay_tolerance": "10.5"}, "0.1894999", "Response too early"),
    ({"timing_mode": "specific", "delay_tolerance": "10.5"}, "0.1895", None),
    ({"timing_mode": "specific", "delay_tolerance": "10.5"}, "0.2105", None),
    ({"timing_mode": "specific", "delay_tolerance": "10.5"}, "0.2105001", "Response too late"),
])
def test_response_timeframe_first_match_and_inclusive_limits(tmp_path, timing, response_time, issue):
    active = dataset(tmp_path, f"% Time,Trigger,Response\n-1,OFF,WAIT\n0,ON,WAIT\n"
                     f"{response_time},ON,READY\n0.211,ON,READY\n")
    run = response_run(active, **timing)
    result, = run.results
    assert result.status == (FAIL if issue else PASS)
    assert ("Specific delay" if timing.get("timing_mode") else "Delay range") in result.expected
    if issue:
        example, = result.evidence
        assert example["Issue"] == issue
        assert example["Data row"] == 3 and example["Trigger row"] == 2
        assert example["Elapsed (ms)"]
        assert issue in render_report(run)


def test_late_response_evidence_survives_expiration_and_chunk_boundary(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n-1,OFF,WAIT\n0,ON,WAIT\n"
                     "0.201,ON,WAIT\n0.220,ON,WAIT\n0.231,ON,READY\n")
    result, = response_run(active).results
    assert result.status == FAIL and result.violations == 1
    example, = result.evidence
    assert example["Issue"] == "Response too late"
    assert example["Data row"] == 5 and example["Elapsed (ms)"] == "231"


def test_response_start_checks_each_trigger_and_can_still_match_earlier_trigger(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,OFF,READY\n"
                     "0.10,ON,WAIT\n0.12,OFF,WAIT\n0.20,ON,READY\n0.30,ON,READY\n")
    result, = response_run(active, trigger_start="OFF", response_start="WAIT").results
    assert result.status == FAIL and result.violations == 1
    assert "1 successful response" in result.observed
    assert "2 → 4" in result.observed
    example, = result.evidence
    assert example["Issue"] == "Incorrect response starting value" and example["Trigger row"] == 4
    assert example["Expected"] == "WAIT" and example["Observed"] == "READY"

    valid = dataset(tmp_path, "% Time,Trigger,Response\n0,OFF,READY\n0.10,ON,WAIT\n0.20,ON,READY\n",
                    name="valid.csv")
    assert response_run(valid, response_start="WAIT").status == PASS


def test_overlapping_triggers_can_match_and_fail_early_on_same_row(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n-1,OFF,WAIT\n0,ON,WAIT\n"
                     "0.050,OFF,WAIT\n0.060,ON,WAIT\n0.150,ON,READY\n0.211,ON,READY\n")
    result, = response_run(active, minimum_delay="150").results
    assert result.status == FAIL and result.violations == 1
    assert "1 successful response" in result.observed
    assert result.evidence[0]["Trigger row"] == 4 and result.evidence[0]["Elapsed (ms)"] == "90"


def test_legacy_response_criterion_loads_existing_maximum(tmp_path):
    store = SuiteStore(tmp_path / "suites.sqlite3")
    saved = store.save("Legacy responses", (response_rule(deadline="120.5"),))
    with store.connect(write=True) as db:
        payload = json.loads(db.execute("SELECT criteria FROM suites WHERE id = ?", (saved.id,)).fetchone()[0])
        for key in ("timing_mode", "minimum_delay", "expected_delay", "delay_tolerance"):
            del payload[0]["options"][key]
        db.execute("UPDATE suites SET criteria = ? WHERE id = ?", (json.dumps(payload), saved.id))
    reopened, = store.list()
    options = reopened.criteria[0].options
    assert (options["timing_mode"], options["minimum_delay"], options["deadline"]) == ("range", "0", "120.5")
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,OFF,WAIT\n0.10,ON,READY\n")
    assert verify(active, reopened).status == PASS


def test_invalid_readings_never_create_a_response_or_bridge_a_trigger(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n0,0,0\n0.01,bad,0\n"
                     "0.02,2,0\n0.03,0,0\n0.04,2,0\nbad,2,1\n0.02,2,1\n0.05,2,\n")
    result, = response_run(active, trigger_condition="gt", trigger_value="1", response_value="1").results
    assert result.status == FAIL and result.violations == 5
    assert "1 trigger · 0 successful responses · 1 missed response" in result.observed
    assert [item["Data row"] for item in result.evidence[:-1]] == [2, 6, 7, 8]
    assert result.evidence[-1]["Trigger row"] == 5


def test_trigger_response_caps_evidence_and_handles_missing_columns(tmp_path):
    active = dataset(tmp_path, "% Time,Trigger,Response\n" +
                     "".join(f"{i},{'ON' if i % 2 else 'OFF'},WAIT\n" for i in range(60)))
    result, = response_run(active, deadline="100000").results
    assert result.status == FAIL and result.violations == 30
    assert len(result.evidence) == criteria.EVIDENCE_LIMIT
    assert result.evidence[-1]["Trigger row"] == 40
    missing = dataset(tmp_path, "% Time,Trigger\n0,ON\n", name="missing.csv")
    assert response_run(missing).status == BLOCKED
    aliased = dataset(tmp_path, "%  Time ,Trigger\n0,ON\n", name="alias.csv")
    assert response_run(aliased, response_channel="%  Time ").status == BLOCKED


@pytest.mark.parametrize(("changes", "message"), [
    ({"response_channel": "Trigger"}, "two distinct channels"),
    ({"response_channel": "% Time"}, "separate time column"),
    ({"trigger_condition": "invalid"}, "supported trigger and response condition"),
    ({"trigger_condition": "gt"}, "Trigger value must be a finite number"),
    ({"response_condition": "lt"}, "Response value must be a finite number"),
    ({"deadline": "-1"}, "Maximum delay must be a finite nonnegative number"),
    ({"deadline": "NaN"}, "must be a finite number"),
    ({"response_start": ""}, "Response starting value is required"),
    ({"minimum_delay": "201"}, "Minimum delay must be less than or equal"),
    ({"minimum_delay": "-0.001"}, "Minimum delay must be a finite nonnegative number"),
    ({"timing_mode": "specific", "expected_delay": "-1"}, "Expected delay must be a finite nonnegative number"),
    ({"timing_mode": "specific", "delay_tolerance": "-1"}, "Tolerance must be a finite nonnegative number"),
    ({"timing_mode": "specific", "delay_tolerance": "201"}, "Tolerance must be less than or equal"),
    ({"timing_mode": "invalid"}, "Choose a supported response timing mode"),
])
def test_validate_trigger_response(changes, message):
    with pytest.raises(ValueError, match=message):
        criteria.validate_criterion(response_rule(**changes))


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


def test_channel_state_suggestions_from_full_csv(tmp_path, monkeypatch):
    source = dataset(
        tmp_path,
        "% Report details\n% Time,State,Number,Blank,Mixed\n"
        "0, OFF ,1.23,,001\n0.01,off,-2e3, ,2\n0.02,NA,0,,FAULT\n0.03,ON,4,,3\n",
        ["% Time"],
    )
    suggest = criteria.channel_state_suggestions
    assert suggest(source, "State") == criteria.StateSuggestions(("OFF", "NA", "ON"), False)
    assert suggest(source, "Mixed") == criteria.StateSuggestions(("001", "2", "FAULT", "3"), False)
    for column in ("Number", "Blank", "Missing"):
        assert suggest(source, column) is None
    monkeypatch.setattr(criteria, "MAX_PREVIEW", 2)
    assert suggest(source, "State") == criteria.StateSuggestions(("OFF", "NA"), True)
    assert suggest(source, "Mixed") == criteria.StateSuggestions(("001", "2"), True)
    assert suggest(source, "Number") is None


def test_trigger_response_suggestions_and_custom_value(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(
        tmp_path,
        "% Time,Seconds,Power_1,Power_2,Status\n0,0,OFF,OFF,IDLE\n"
        "0.01,1,ON,OFF,BUSY\n0.02,2,on,ON,IDLE\n",
        ["Seconds"], (0, 0),
    )
    checked = []
    inspect = criteria_editor.channel_state_suggestions

    def record(dataset, column):
        checked.append((dataset.version, column))
        return inspect(dataset, column)

    monkeypatch.setattr(criteria_editor, "channel_state_suggestions", record)
    # AppTest encodes selectboxes by option index. Send custom strings the same
    # way the browser does so entries outside the list exercise the wrapper.
    original = Selectbox._widget_state.fget

    def selectbox_state(widget):
        if widget.proto.accept_new_options and widget.value is not None:
            return WidgetState(id=widget.id, string_value=widget.value)
        return original(widget)

    monkeypatch.setattr(Selectbox, "_widget_state", property(selectbox_state))
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("trigger_response").run()
    assert checked == []
    widget(app, "selectbox", "Trigger channel").select("Power_1")
    widget(app, "selectbox", "Response channel").select("Power_2").run()
    for role in ("Trigger", "Response"):
        field = widget(app, "selectbox", f"{role} value")
        assert field.options == ["OFF", "ON"] and field.value is None
        widget(app, "checkbox", f"Verify {role.lower()} starting value").check().run()
        field = widget(app, "selectbox", f"{role} starting value")
        assert field.options == ["OFF", "ON"]
        field.select("OFF").run()
    widget(app, "selectbox", "Trigger value").select("FAULT").run()
    widget(app, "selectbox", "Response value").select("ON").run()
    widget(app, "selectbox", "Trigger channel").select("Status").run()
    trigger = widget(app, "selectbox", "Trigger value")
    assert trigger.options == ["IDLE", "BUSY"] and trigger.value == "FAULT"
    assert widget(app, "selectbox", "Trigger starting value").value == "OFF"
    widget(app, "selectbox", "Trigger channel").select("Seconds").run()
    assert widget(app, "text_input", "Trigger value").value == "FAULT"
    widget(app, "selectbox", "Trigger channel").select("Power_1").run()
    assert widget(app, "selectbox", "Trigger value").value == "FAULT"
    assert checked == [(source.version, name) for name in ("Power_1", "Power_2", "Status", "Seconds")]
    widget(app, "text_input", "Criterion name").set_value("Trigger and response")
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Custom states")
    widget(app, "button", "Save new suite").click().run()
    saved, = SuiteStore().list()
    assert saved.criteria[-1].options["trigger_value"] == "FAULT"

    alternate = dataset(tmp_path, "% Time,Power_1,Power_2\n0,HOLD,WAIT\n", name="alternate.csv")
    app.session_state["dataset"] = alternate
    app.run()
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "criteria_selection"] = 2
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget(app, "button", "Edit selected criterion").click().run()
    trigger = widget(app, "selectbox", "Trigger value")
    assert trigger.options == ["HOLD"] and trigger.value == "FAULT"
    assert widget(app, "selectbox", "Response value").options == ["WAIT"]
    assert checked[-2:] == [(alternate.version, name) for name in ("Power_1", "Power_2")]
    assert not app.exception

    other = AppTest.from_file(str(PAGE))
    other.session_state["dataset"] = alternate
    other.run()
    widget(other, "button", "Add criterion").click().run()
    widget(other, "selectbox", "Criterion template").select("trigger_response").run()
    widget(other, "selectbox", "Trigger channel").select("Power_1").run()
    assert len(checked) == 7 and checked[-1] == (alternate.version, "Power_1")
    assert widget(other, "selectbox", "Trigger value").value is None
    assert not other.exception


def test_trigger_response_editor_and_shared_suite_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "% Time,Trigger,Response\n0,5,WAIT\n0.01,5.1,WAIT\n0.0155,6,READY\n")
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("trigger_response").run()
    assert not widget(app, "checkbox", "Verify trigger starting value").value
    assert not widget(app, "checkbox", "Verify response starting value").value
    assert not any(item.label.endswith("starting value") for item in app.text_input)
    widget(app, "selectbox", "Trigger channel").select("Trigger")
    widget(app, "selectbox", "Trigger condition").select("gt")
    widget(app, "text_input", "Trigger value").set_value("5")
    widget(app, "selectbox", "Response channel").select("Response").run()
    widget(app, "selectbox", "Response value").select("READY")
    assert app.segmented_control[0].value == "range"
    assert widget(app, "text_input", "Minimum delay (ms)").value == "0"
    widget(app, "text_input", "Minimum delay (ms)").set_value("4")
    widget(app, "text_input", "Maximum delay (ms)").set_value("8")
    widget(app, "checkbox", "Verify response starting value").check().run()
    widget(app, "selectbox", "Response starting value").select("WAIT").run()
    app.segmented_control[0].set_value("specific").run()
    assert not widget(app, "toggle", "Allow tolerance").value
    assert not any(item.label.startswith("Tolerance") for item in app.text_input)
    widget(app, "text_input", "Expected delay (ms)").set_value("5")
    widget(app, "toggle", "Allow tolerance").set_value(True).run()
    widget(app, "text_input", "Tolerance (± ms)").set_value("0.5").run()
    assert any("Trigger crosses above 5" in item.value and "4.5–5.5 ms" in item.value for item in app.text)
    app.segmented_control[0].set_value("range").run()
    assert widget(app, "text_input", "Minimum delay (ms)").value == "4"
    assert widget(app, "text_input", "Maximum delay (ms)").value == "8"
    app.segmented_control[0].set_value("specific").run()
    assert widget(app, "text_input", "Expected delay (ms)").value == "5"
    widget(app, "toggle", "Allow tolerance").set_value(False).run()
    assert any("5 ms exactly" in item.value for item in app.caption)
    widget(app, "toggle", "Allow tolerance").set_value(True).run()
    assert widget(app, "text_input", "Tolerance (± ms)").value == "0.5"
    widget(app, "text_input", "Criterion name").set_value("Trigger and response")
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].iloc[-1] == PASS
    assert app.download_button
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Response checks")
    widget(app, "button", "Save new suite").click().run()
    saved, = SuiteStore().list()
    rule = saved.criteria[-1]
    assert rule.options["response_start"] == "WAIT" and rule.options["trigger_start"] is None
    assert rule.options["trigger_condition"] == "gt" and rule.options["timing_mode"] == "specific"
    assert rule.options["expected_delay"] == "5" and rule.options["delay_tolerance"] == "0.5"

    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "selectbox", "Suite").select(saved.id).run()
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "criteria_selection"] = 2
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "checkbox", "Verify response starting value").value
    assert widget(app, "selectbox", "Response starting value").value == "WAIT"
    assert app.segmented_control[0].value == "specific"
    assert widget(app, "toggle", "Allow tolerance").value
    widget(app, "toggle", "Allow tolerance").set_value(False)
    widget(app, "checkbox", "Verify response starting value").uncheck()
    widget(app, "checkbox", "Enabled for verification").uncheck().run()
    widget(app, "button", "Apply changes").click().run()
    revised, = SuiteStore().list()
    assert revised.revision == 2
    assert revised.criteria[-1].options["response_start"] is None
    assert revised.criteria[-1].options["delay_tolerance"] is None
    assert not revised.criteria[-1].enabled
    assert not app.exception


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
    widget(app, "text_input", "Criterion name").set_value("Numeric range")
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
                     ["Seconds"], (0, 0.010))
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
    assert widget(app, "text_input", "Criterion name").value == ""
    assert widget(app, "text_area", allowed).value == "OFF\nON"
    widget(app, "text_area", allowed).set_value("0\n1\n2\n3").run()
    widget(app, "multiselect", "Expected values").set_value(["1", "3"]).run()
    widget(app, "text_area", allowed).set_value("0\n1\n2\n4").run()
    assert widget(app, "multiselect", "Expected values").value == ["1"]
    widget(app, "multiselect", "Expected values").set_value(["1", "4"]).run()
    assert any("Each expected value must appear" in item.value and "'4'" in item.value for item in app.text)
    widget(app, "text_input", "Criterion name").set_value("Allowed values")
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
    password = tmp_path / "criteria_password.txt"
    password.write_text("test-secret", encoding="ascii")
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()
    widget(app, "button", "Add criterion").click().run()
    assert "Ordered transitions" not in widget(app, "selectbox", "Criterion template").options
    assert widget(app, "text_input", "Criterion name").value == ""
    widget(app, "text_input", "Criterion name").set_value("Sampling draft").run()
    widget(app, "selectbox", "Criterion template").select("range").run()
    assert widget(app, "text_input", "Criterion name").value == ""
    widget(app, "selectbox", "Criterion template").select("sampling").run()
    assert widget(app, "text_input", "Criterion name").value == "Sampling draft"
    widget(app, "selectbox", "Criterion template").select("range").run()
    widget(app, "selectbox", "Numeric column").select("Seconds").run()
    assert any("between 0 and 100" in item.value for item in app.text)
    widget(app, "button", "Add to suite").click().run()
    assert any("Enter a criterion name" in item.value for item in app.error)
    assert app.dataframe[0].value["Criterion"].tolist() == ["100 Hz sampling", "Power-on sequence"]
    widget(app, "text_input", "Criterion name").set_value("Numeric range")
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "text_input", "Criterion name").value == "Numeric range"
    widget(app, "button", "Remove criterion").click().run()
    assert any("Remove “Numeric range”" in item.value for item in app.text)
    widget(app, "button", "Keep criterion").click().run()
    assert widget(app, "text_input", "Criterion name").value == "Numeric range"
    widget(app, "button", "Remove criterion").click().run()
    assert all(item.label != "Deletion password" for item in app.text_input)
    widget(app, "button", "Confirm removal").click().run()
    assert app.dataframe[0].value["Criterion"].tolist() == ["100 Hz sampling", "Power-on sequence"]
    # The built-in legacy criterion remains editable even though the template is hidden.
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "criteria_selection"] = 1
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "text_input", "Criterion name").value == "Power-on sequence"
    assert any("Power_1 → Power_2 → Power_3 → Power_4" in item.value for item in app.text)
    assert not app.exception


def expected_sequence_rule(*sequences):
    return Criterion("Expected order", "expected_sequence", {"sequences": sequences})


@pytest.mark.parametrize("chunk_rows", [1, 2, 100])
def test_expected_sequence_changes_lists_and_repeated_columns(tmp_path, chunk_rows):
    active = dataset(tmp_path, "Power,Mode,Status\n"
                     "OFF,1,IDLE\nON,1.0,IDLE\non,2,IDLE\nON,3,READY\n"
                     "OFF,3,ACTIVE\nON,3, ready \nOFF,3,IDLE\n", ["Power"])
    rule = expected_sequence_rule((("Power", ("ON",)), ("Mode", ("2", "3")),
                                   ("Mode", ("2", "3")), ("Status", ("READY",))))
    suite = Suite("sequence", 1, "Sequence", (rule,))
    run = verify(active, suite, chunk_rows=chunk_rows)
    result, = run.results
    assert result.status == PASS and result.violations == 0
    assert "Sequence 1 matched (4/4 steps)" in result.observed
    assert all(f"(row {row})" in result.observed for row in (2, 3, 4, 6))
    assert "Step 4: Status=' ready ' (row 6)" in result.observed
    assert "Mode in ['2', '3']" in result.expected
    html = render_report(run)
    assert "Sequence 1 matched (4/4 steps)" in html and "(row 6)" in html


@pytest.mark.parametrize(("readings", "matched", "status"), [
    ("OFF,ON\nON,ON\nON,ON\n", 1, FAIL),  # Earlier state persists.
    ("OFF,OFF\nON,ON\nON,ON\n", 1, FAIL),  # Same row cannot satisfy successive steps.
    ("OFF,OFF\nOFF,ON\nON,ON\n", 1, FAIL),  # Reverse order only.
    ("ON,OFF\nON,ON\n", 0, FAIL),  # Initial row is only a baseline.
    ("OFF,OFF\nON,OFF\nON,\nON,ON\n", 1, FAIL),  # No inferred edge across a gap.
    ("OFF,OFF\nON,OFF\nON,\nON,OFF\nON,ON\n", 2, PASS),
    ("OFF,OFF\nOFF,ON\nON,ON\nON,OFF\nON,ON\n", 2, PASS),
    ("", 0, FAIL),
])
def test_expected_sequence_order_baseline_and_gaps(tmp_path, readings, matched, status):
    active = dataset(tmp_path, "A,B\n" + readings, ["A"])
    rule = expected_sequence_rule((("A", ("ON",)), ("B", ("ON",))))
    suite = Suite("sequence", 1, "Sequence", (rule,))
    for chunk_rows in (1, 2, 100):
        result, = verify(active, suite, chunk_rows=chunk_rows).results
        assert result.status == status
        assert f"matched {matched}/2 steps" in result.observed or f"matched ({matched}/2 steps)" in result.observed
        if status == FAIL:
            assert result.violations == 1
            assert result.evidence[0]["Issue"] == "Incomplete sequence"


def test_expected_sequence_numeric_equality_and_actual_list_changes(tmp_path):
    active = dataset(tmp_path, "Mode\n2\n2.0\n3\n3e0\n2\n", ["Mode"])
    rule = expected_sequence_rule((("Mode", ("2", "3")), ("Mode", ("2.00", "3"))))
    result, = verify(active, Suite("sequence", 1, "Sequence", (rule,)), chunk_rows=1).results
    assert result.status == PASS
    assert "Mode='3' (row 3)" in result.observed and "Mode='2' (row 5)" in result.observed


def test_expected_sequence_or_projection_and_missing_columns(tmp_path, monkeypatch):
    active = dataset(tmp_path, "A,B,Unused\nOFF,OFF,OFF\nON,OFF,OFF\nON,ON,ON\n", ["A"])
    projected = []
    original = criteria._verification_chunks

    def recording_chunks(dataset, header, columns, chunk_rows):
        projected.append(tuple(columns))
        return original(dataset, header, columns, chunk_rows)

    monkeypatch.setattr(criteria, "_verification_chunks", recording_chunks)
    blocked = (("Missing", ("ON",)), ("Unused", ("ON",)))
    passing = (("A", ("ON",)), ("B", ("ON",)))
    failing = (("B", ("ON",)), ("A", ("ON",)))
    for sequences, status in [((blocked, passing), PASS), ((blocked, failing), BLOCKED),
                              ((failing, failing), FAIL), ((blocked,), BLOCKED)]:
        rule = expected_sequence_rule(*sequences)
        result, = verify(active, Suite("sequence", 1, "Sequence", (rule,))).results
        assert result.status == status
        if blocked in sequences:
            assert "Sequence 1: Missing columns · Missing" in result.observed
        if status == PASS:
            assert "Sequence 2 matched" in result.observed
        if status == BLOCKED and failing in sequences:
            assert "Sequence 2: matched 1/2 steps" in result.observed
    assert projected == [("A", "B")] * 3


def test_expected_sequence_first_completed_alternative_is_deterministic(tmp_path):
    active = dataset(tmp_path, "A,B\nOFF,OFF\nON,OFF\nON,ON\nOFF,ON\n", ["A"])
    rule = expected_sequence_rule((("A", ("ON",)), ("A", ("OFF",))), (("B", ("ON",)),))
    suite = Suite("sequence", 1, "Sequence", (rule,))
    results = [verify(active, suite, chunk_rows=size).results[0] for size in (1, 2, 100)]
    assert results[0] == results[1] == results[2]
    assert "Sequence 2 matched" in results[0].observed


def test_expected_sequence_long_match_evidence_and_html_escaping(tmp_path):
    count = criteria.EVIDENCE_LIMIT + 5
    active = dataset(tmp_path, "State\nBASE\n" + "\n".join(f"<{i}>" for i in range(count)) + "\n", ["State"])
    rule = expected_sequence_rule(tuple(("State", (f"<{i}>",)) for i in range(count)))
    run = verify(active, Suite("sequence", 1, "Sequence", (rule,)), chunk_rows=3)
    result, = run.results
    assert result.status == PASS
    assert result.observed.count("(row ") == criteria.EVIDENCE_LIMIT
    assert "5 omitted" in result.observed and f"(row {count + 1})" in result.observed
    report = render_report(run)
    assert "&lt;0&gt;" in report and "<0>" not in report


@pytest.mark.parametrize("sequences", [(), ((),), ((("", ("ON",)),),),
                                        ((("A", ()),),), ((("A", (" ",)),),),
                                        ((("A", "ON"),),)])
def test_expected_sequence_rejects_incomplete_definitions(sequences):
    with pytest.raises(ValueError):
        criteria.validate_criterion(expected_sequence_rule(*sequences))


def test_expected_sequence_editor_and_shared_suite(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "A,B\nOFF,0\nON,0\nON,2\n", ["A"])
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("expected_sequence").run()
    assert not app.exception
    widget(app, "selectbox", "Column").select("B")
    widget(app, "text_area", "Expected values").set_value("2\n3").run()
    widget(app, "button", "Add step").click().run()

    def columns():
        return [item for item in app.selectbox if item.label == "Column"]

    def values():
        fields = {item.key: item for item in [*app.text_area, *app.multiselect]
                  if item.label == "Expected values"}
        return [fields[item.key.removesuffix("_column") + "_values"] for item in columns()]

    columns()[1].select("A").run()
    assert values()[1].options == ["OFF", "ON"]
    values()[1].set_value(["ON", "OFF"]).run()
    [button for button in app.button if button.label == "Move up"][1].click().run()
    assert [item.value for item in columns()] == ["A", "B"]
    assert [item.value for item in values()] == [["ON", "OFF"], "2\n3"]
    widget(app, "button", "Add alternative sequence").click().run()
    columns()[2].select("B")
    values()[2].set_value("99").run()
    [button for button in app.button if button.label == "Move sequence up"][1].click().run()
    assert [item.value for item in columns()] == ["B", "A", "B"]
    [button for button in app.button if button.label == "Move sequence down"][0].click().run()
    widget(app, "selectbox", "Criterion template").select("allowed").run()
    widget(app, "selectbox", "Criterion template").select("expected_sequence").run()
    assert [item.value for item in columns()] == ["A", "B", "B"]
    assert [item.value for item in values()] == [["ON", "OFF"], "2\n3", "99"]
    assert widget(app, "text_input", "Criterion name").value == ""
    widget(app, "text_input", "Criterion name").set_value("Expected sequence")
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].tolist()[-1] == PASS
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Sequence checks")
    widget(app, "button", "Save new suite").click().run()
    saved, = SuiteStore().list()
    assert saved.criteria[-1].options["sequences"] == ((("A", ("ON", "OFF")), ("B", ("2", "3"))),
                                                       (("B", ("99",)),))
    other = AppTest.from_file(str(PAGE))
    other.session_state["dataset"] = dataset(tmp_path, "A\nOFF\nON\n", ["A"], name="subset.csv")
    other.run()
    widget(other, "selectbox", "Suite").select(saved.id).run()
    scope = "legacy:" + PAGE.stem + ":"
    other.session_state[scope + "criteria_selection"] = 2
    other.session_state[scope + "criteria_table_revision"] += 1
    other.run()
    widget(other, "button", "Edit selected criterion").click().run()
    saved_columns = [item for item in other.selectbox if item.label == "Column"]
    assert [item.value for item in saved_columns] == ["A", "B", "B"]
    assert "B (missing in this CSV)" in saved_columns[-1].options
    [button for button in other.button if button.label == "Remove step"][1].click().run()
    [button for button in other.button if button.label == "Remove sequence"][1].click().run()
    assert len([item for item in other.selectbox if item.label == "Column"]) == 1
    widget(other, "button", "Cancel").click().run()
    widget(other, "button", "Edit selected criterion").click().run()
    assert len([item for item in other.selectbox if item.label == "Column"]) == 3
    assert widget(other, "multiselect", "Expected values").value == ["ON", "OFF"]
    assert not app.exception and not other.exception


def test_expected_sequence_value_suggestions_from_full_source(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    monkeypatch.setattr(criteria, "MAX_PREVIEW", 3)
    source = dataset(tmp_path, "Seconds,State,Mixed,Number\n0,OFF,1,0\n1, ON ,FAULT,1\n"
                     "2,on,2,2\n3,READY,GO,3\n", ["Seconds"], (0, 0))
    scanned = []
    original = criteria_editor.channel_state_suggestions

    def record(active, column):
        scanned.append((active.version, column))
        return original(active, column)

    monkeypatch.setattr(criteria_editor, "channel_state_suggestions", record)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("expected_sequence").run()
    assert scanned == []
    widget(app, "selectbox", "Column").select("State").run()
    field = widget(app, "multiselect", "Expected values")
    assert field.options == ["OFF", "ON", "READY"]
    field.set_value(["ON", "READY", "FUTURE"]).run()
    assert widget(app, "multiselect", "Expected values").value == ["ON", "READY", "FUTURE"]
    widget(app, "selectbox", "Column").select("Number").run()
    field = widget(app, "text_area", "Expected values")
    assert field.value == "ON\nREADY\nFUTURE"
    field.set_value("2\n3").run()
    widget(app, "selectbox", "Column").select("Mixed").run()
    field = widget(app, "multiselect", "Expected values")
    assert field.options == ["1", "FAULT", "2", "3"] and field.value == ["2", "3"]
    assert any("Some CSV values are omitted" in caption.value for caption in app.caption)
    field.set_value(["FAULT", "GO"]).run()
    widget(app, "button", "Add step").click().run()
    columns = [item for item in app.selectbox if item.label == "Column"]
    columns[1].select("Mixed").run()
    fields = [item for item in app.multiselect if item.label == "Expected values"]
    assert fields[0].value == ["FAULT", "GO"] and fields[1].options == ["1", "FAULT", "2"]
    fields[1].set_value(["GO"]).run()
    assert scanned == [(source.version, column) for column in ("State", "Number", "Mixed")]
    assert not app.exception


def test_expected_sequence_saved_multiline_state_survives_missing_column(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, 'State\nIDLE\n"READY\nACTIVE"\n', ["State"])
    rule = expected_sequence_rule((("State", ("READY\nACTIVE",)),))
    saved = SuiteStore().save("Quoted states", (rule,))
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "selectbox", "Suite").select(saved.id).run()
    widget(app, "button", "Edit selected criterion").click().run()
    field = widget(app, "multiselect", "Expected values")
    assert field.options == ["IDLE", "READY\nACTIVE"] and field.value == ["READY\nACTIVE"]
    app.session_state["dataset"] = dataset(tmp_path, "Number\n1\n", ["Number"], name="replacement.csv")
    app.run()
    assert widget(app, "multiselect", "Expected values").value == ["READY\nACTIVE"]
    widget(app, "button", "Apply changes").click().run()
    assert SuiteStore().list()[0].criteria == (rule,)
    assert not app.exception


def test_expected_sequence_active_suggestions_avoid_rescans_on_rerun(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    columns = [f"State_{index}" for index in range(17)]
    source = dataset(tmp_path, ",".join(columns) + "\n" + ",".join(["OFF"] * len(columns))
                     + "\n" + ",".join(["ON"] * len(columns)) + "\n", [columns[0]])
    rule = expected_sequence_rule(tuple((column, ("ON",)) for column in columns))
    saved = SuiteStore().save("Many states", (rule,))
    scanned = []
    original = criteria_editor.channel_state_suggestions

    def record(active, column):
        scanned.append(column)
        return original(active, column)

    monkeypatch.setattr(criteria_editor, "channel_state_suggestions", record)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "selectbox", "Suite").select(saved.id).run()
    assert scanned == []
    widget(app, "button", "Edit selected criterion").click().run()
    assert scanned == columns
    widget(app, "multiselect", "Expected values").set_value(["ON", "OFF"]).run()
    assert scanned == columns
    assert not app.exception


def combination_rule(**options):
    return Criterion("Versions", "allowed_combinations", {
        "columns": ("Controller", "Firmware", "Sensor"),
        "combinations": (("01", "2.10", "v3"), ("02", "2.20", "V3")),
        "require_match": True, "allow_switching": False, **options,
    })


@pytest.mark.parametrize("switching", [False, True])
@pytest.mark.parametrize("chunk_rows", [1, 3, 100])
def test_allowed_combinations_source_order(tmp_path, monkeypatch, switching, chunk_rows):
    source = dataset(tmp_path, "% Report details\n% Time,Controller,Firmware,Sensor\n"
                     "0,wrong,NULL,wrong\n"
                     "1,01,2.20,v3\n"       # Unapproved; cannot establish the baseline.
                     "2, 01 ,2.10,v3\n"     # First approved row.
                     "3,02,2.20,NaN\n"      # Incomplete even after the baseline.
                     "4,02,2.20,V3\n"       # Approved switch.
                     "5,01,2.10,v3\n"
                     "6,1,2.10,v3\n"        # Leading zero differs.
                     "7,01,2.1,v3\n"        # Decimal spelling differs.
                     "8,01,2.10,V3\n",      # Case differs.
                     ["% Time"], (0, 0))
    rule = combination_rule(allow_switching=switching)
    single_column = Criterion("Controller", "allowed", {"column": "Controller", "values": ("01",)})
    scans = []
    reader = criteria._read_csv_chunks

    def tracked(*args, **kwargs):
        scans.append(kwargs["usecols"])
        return reader(*args, **kwargs)

    monkeypatch.setattr(criteria, "_read_csv_chunks", tracked)
    run = verify(source, Suite("test", 1, "Versions", (rule, single_column)), chunk_rows=chunk_rows)
    assert len(source.frame) == 1 and run.rows == 9
    assert scans == [["Controller", "Firmware", "Sensor"]]
    result = run.results[0]
    assert result.status == FAIL and result.violations == (4 if switching else 5)
    assert "7 complete rows checked" in result.observed and "2 incomplete rows skipped" in result.observed
    assert f"{3 if switching else 2} successful matches" in result.observed
    assert [item["Data row"] for item in result.evidence] == ([2, 7, 8, 9] if switching else [2, 5, 7, 8, 9])
    assert result.evidence[0]["Issue"] == "Unapproved combination"
    if switching:
        assert "Baseline" not in result.observed
    else:
        assert "Baseline at data row 3" in result.observed
        assert result.evidence[1]["Issue"] == "Approved combination changed"
        assert result.evidence[1]["Earlier row"] == 3
        assert "Controller='01'" in result.evidence[1]["Expected"]
    report = render_report(run)
    assert "Unapproved combination" in report and "2 incomplete rows skipped" in report


@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("switching", [False, True])
def test_allowed_combinations_optional_complete_row(tmp_path, required, switching):
    rule = combination_rule(require_match=required, allow_switching=switching)
    suite = Suite("test", 1, "Versions", (rule,))
    header = "Controller,Firmware,Sensor\n"
    incomplete = dataset(tmp_path, header + ",,\nNA,n/a,NaN\n01, ,v3\nNULL,2.10,v3\n",
                         ["Controller"])
    result, = verify(incomplete, suite, chunk_rows=1).results
    assert result.status == (FAIL if required else PASS)
    assert result.violations == int(required)
    assert "4 incomplete rows skipped" in result.observed
    if required:
        assert result.evidence == ({"Issue": "No complete approved combination observed"},)
    empty = dataset(tmp_path, header, ["Controller"], name="empty.csv")
    assert verify(empty, suite).status == (FAIL if required else BLOCKED)
    absent = dataset(tmp_path, "Controller,Firmware\n01,2.10\n", ["Controller"], name="absent.csv")
    assert verify(absent, suite).status == BLOCKED
    good = dataset(tmp_path, header + "01,2.10,v3\n02,2.20,V3\n", ["Controller"], name="good.csv")
    assert verify(good, suite, chunk_rows=1).status == (PASS if switching else FAIL)


@pytest.mark.parametrize("required", [False, True])
def test_allowed_combinations_missing_match_and_evidence_limit(tmp_path, required):
    source = dataset(tmp_path, "Controller,Firmware,Sensor\n" + "01,<script>,v3\n" * 25,
                     ["Controller"])
    rule = combination_rule(require_match=required)
    run = verify(source, Suite("test", 1, "Versions", (rule,)), chunk_rows=2)
    result, = run.results
    assert result.status == FAIL and result.violations == 25 + int(required)
    assert len(result.evidence) == 20 and result.evidence[-1]["Data row"] == 20
    assert ("No complete approved combination observed" in result.observed) == required
    html = render_report(run)
    assert f"20 of {25 + int(required)} violations" in html
    assert "&lt;script&gt;" in html and "<script>" not in html


@pytest.mark.parametrize(("changes", "message"), [
    ({"columns": ("Controller",)}, "at least two"),
    ({"columns": ("Controller", "Controller")}, "duplicates"),
    ({"combinations": ()}, "at least one approved"),
    ({"combinations": (("01", "2.10"),)}, "one value per"),
    ({"combinations": (("01", "2.10", None),)}, "nonblank text"),
    ({"combinations": (("01", "2.10", " n/A "),)}, "null markers"),
    ({"combinations": (("01", "2.10", "v3"), (" 01 ", "2.10", "v3"))}, "duplicates"),
    ({"combinations": ((1, "2.10", "v3"),)}, "nonblank text"),
    ({"allow_switching": "false"}, "true or false"),
    ({"require_match": 1}, "true or false"),
])
def test_validate_allowed_combinations(changes, message):
    if changes.get("columns") == ("Controller",):
        changes = {**changes, "combinations": (("01",),)}
    with pytest.raises(ValueError, match=message):
        criteria.validate_criterion(combination_rule(**changes))


def test_combination_suggestions_full_source_and_limits(tmp_path, monkeypatch):
    source = dataset(tmp_path, "% Time,Controller,Firmware,Sensor\n"
                     "0,NA,2.10,v3\n1,01,2.10,v3\n2, 01 ,2.10,v3\n"
                     "3,01,2.10,V3\n4,02,2.20,V3\n",
                     ["% Time"], (0, 0))
    columns = ("Sensor", "Controller", "Firmware")
    all_values = (("v3", "01", "2.10"), ("V3", "01", "2.10"), ("V3", "02", "2.20"))
    assert criteria.combination_suggestions(source, columns) == criteria.CombinationSuggestions(all_values, False)
    monkeypatch.setattr(criteria, "MAX_PREVIEW", 2)
    assert criteria.combination_suggestions(source, columns) == criteria.CombinationSuggestions(all_values[:2], True)
    with pytest.raises(ValueError, match="present"):
        criteria.combination_suggestions(source, ("Sensor", "Absent"))


def test_allowed_combinations_editor_and_shared_suite(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "Controller,Firmware,Sensor\n"
                     "01,2.10,v3\n02,2.20,V3\n01,2.10,NA\n", ["Controller"])
    scans = []
    discover = criteria_editor.combination_suggestions

    def record(active, columns):
        scans.append((active.version, columns))
        return discover(active, columns)

    monkeypatch.setattr(criteria_editor, "combination_suggestions", record)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("allowed_combinations").run()
    columns = ("Controller", "Firmware", "Sensor")
    widget(app, "multiselect", "Participating columns").set_value(list(columns)).run()
    require = "Require at least one complete approved row"
    switching = "Allow switching between approved combinations"
    assert widget(app, "checkbox", require).value
    assert not widget(app, "checkbox", switching).value
    assert scans == [] and not app.exception
    widget(app, "button", "Add to suite").click().run()
    assert any("Enter at least one approved combination" in item.value for item in app.error)
    widget(app, "button", "Find combinations in CSV").click().run()
    widget(app, "multiselect", "Combinations found in CSV").set_value([0, 1]).run()
    widget(app, "button", "Add selected combinations").click().run()
    scope = "legacy:" + PAGE.stem + ":"
    table_key = scope + "combination_table"
    assert app.session_state[table_key]["rows"] == (("01", "2.10", "v3"), ("02", "2.20", "V3"))
    assert scans == [(source.version, columns)]
    # AppTest has no public data-editor setter. Submit the same edit-state
    # message as the browser to exercise manual cell changes and row additions.
    editor = next(item for item in app.dataframe if item.key == app.session_state[table_key]["key"])
    states = app._tree.get_widget_states()
    states.widgets.append(WidgetState(id=editor.proto.id, string_value=json.dumps({
        "edited_rows": {"0": {"value_0": "01"}},
        "added_rows": [{"value_0": "003", "value_1": "2.30", "value_2": "v4"}],
        "deleted_rows": [],
    })))
    app._run(states)
    assert not app.exception
    assert app.session_state[table_key]["rows"][-1] == ("003", "2.30", "v4")
    reordered = ("Sensor", "Controller", "Firmware")
    widget(app, "multiselect", "Participating columns").set_value(list(reordered)).run()
    expected = (("v3", "01", "2.10"), ("V3", "02", "2.20"), ("v4", "003", "2.30"))
    assert app.session_state[table_key]["rows"] == expected
    assert not any(item.label == "Combinations found in CSV" for item in app.multiselect)
    widget(app, "selectbox", "Criterion template").select("allowed").run()
    widget(app, "selectbox", "Criterion template").select("allowed_combinations").run()
    assert app.session_state[table_key]["rows"] == expected
    widget(app, "checkbox", switching).check().run()
    widget(app, "text_input", "Criterion name").set_value("Allowed combinations")
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].tolist()[-1] == PASS
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Component compatibility")
    widget(app, "button", "Save new suite").click().run()
    saved, = SuiteStore().list()
    assert saved.criteria[-1].options == {
        "columns": reordered, "combinations": expected, "require_match": True, "allow_switching": True,
    }
    other = AppTest.from_file(str(PAGE))
    other.session_state["dataset"] = source
    other.run()
    widget(other, "selectbox", "Suite").select(saved.id).run()
    assert not other.download_button
    other.session_state[scope + "criteria_selection"] = 2
    other.session_state[scope + "criteria_table_revision"] += 1
    other.run()
    widget(other, "button", "Edit selected criterion").click().run()
    assert other.session_state[table_key]["rows"] == expected
    assert widget(other, "checkbox", switching).value
    widget(other, "checkbox", switching).uncheck().run()
    widget(other, "button", "Cancel").click().run()
    widget(other, "button", "Edit selected criterion").click().run()
    assert widget(other, "checkbox", switching).value
    assert scans == [(source.version, columns)]
    assert not other.exception and not app.exception


def test_adding_combinations_removes_only_empty_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "Controller,Firmware,Sensor\n01,2.10,v3\n", ["Controller"])
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("allowed_combinations").run()
    widget(app, "multiselect", "Participating columns").set_value(["Controller", "Firmware", "Sensor"]).run()
    widget(app, "button", "Find combinations in CSV").click().run()
    widget(app, "multiselect", "Combinations found in CSV").set_value([0]).run()
    table_key = f"legacy:{PAGE.stem}:combination_table"

    def edit_table(**edits):
        # Send the data editor's browser-style edit payload through AppTest.
        editor = next(item for item in app.dataframe if item.key == app.session_state[table_key]["key"])
        states = app._tree.get_widget_states()
        states.widgets.append(WidgetState(id=editor.proto.id, string_value=json.dumps(edits)))
        app._run(states)
        assert not app.exception

    edit_table(added_rows=[
        {"value_0": "custom", "value_1": "1.0", "value_2": "v1"},
        {},
        {"value_0": "  ", "value_1": "\t", "value_2": ""},
        {"value_0": "partial", "value_1": "", "value_2": "N/A"},
        {"value_0": "NULL", "value_1": "NA", "value_2": "NaN"},
    ])
    assert len(app.session_state[table_key]["rows"]) == 5
    widget(app, "button", "Add selected combinations").click().run()
    assert app.session_state[table_key]["rows"] == (
        ("custom", "1.0", "v1"), ("partial", "", "N/A"), ("NULL", "NA", "NaN"), ("01", "2.10", "v3"),
    )
    widget(app, "button", "Add to suite").click().run()
    assert any("row 2 is incomplete" in item.value and "'Firmware', 'Sensor'" in item.value
               for item in app.error)

    # Even when the selected suggestion is already approved, the import
    # should remove blank rows while retaining corrected and complete rows.
    edit_table(edited_rows={"1": {"value_1": "2.0", "value_2": "v2"}}, deleted_rows=[2], added_rows=[{}])
    assert len(app.session_state[table_key]["rows"]) == 4
    widget(app, "button", "Add selected combinations").click().run()
    assert app.session_state[table_key]["rows"] == (
        ("custom", "1.0", "v1"), ("partial", "2.0", "v2"), ("01", "2.10", "v3"),
    )
    widget(app, "text_input", "Criterion name").set_value("Allowed combinations")
    widget(app, "button", "Add to suite").click().run()
    assert "Allowed combinations" in app.dataframe[0].value["Criterion"].tolist()
    assert not app.error and not app.exception


def custom_rule(expression, *, preparation="", message="Custom check failed.", name="User-defined check"):
    return Criterion(name, "custom", {
        "preparation": preparation, "expression": expression, "failure_message": message,
    })


@pytest.fixture(scope="module")
def termination_editor(tmp_path_factory):
    # Some revisions of the sample omit Terminate. Keep the transition rows self-contained.
    folder = tmp_path_factory.mktemp("termination")
    source = dataset(
        folder,
        "% Time,Power_1,Power_2,Power_3,Power_4,Terminate\n"
        "0,ON,ON,ON,OFF,DONT_TERMINATE\n"
        "1.80,ON,ON,ON,ON,DONT_TERMINATE\n"
        "1.81,ON,ON,ON,ON,DONT_TERMINATE\n"
        "1.82,ON,ON,ON,ON,DONT_TERMINATE\n"
        "1.83,ON,ON,ON,ON,DONT_TERMINATE\n"
        "1.84,ON,ON,ON,ON,TERMINATE_\n",
        ["% Time"], (0, 0.1),
    )
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(criteria_store, "STORE_PATH", folder / "suites.sqlite3")
        app = AppTest.from_file(str(PAGE))
        app.session_state["dataset"] = source
        app.run()
        widget(app, "button", "Add criterion").click().run()
        widget(app, "selectbox", "Criterion template").select("custom").run()
        panel = next(item for item in app.expander if item.label == "Column names and Python examples")
        snippets = [item.value for item in panel.code]
        start = next(i for i, code in enumerate(snippets) if code.startswith("all_on ="))
        code, expression, message = snippets[start:start + 3]
        saved = custom_rule(expression, preparation=strip_debug_prints(code), message=message)
        yield app, code, saved


def test_editor_termination_example(termination_editor):
    app, code, rule = termination_editor
    widget(app, "text_input", "Criterion name").set_value("Startup timing")
    widget(app, "text_area", "Preparation code").set_value('print("Old preview")').run()
    widget(app, "text_area", "Boolean expression").set_value("False")
    widget(app, "text_area", "Failure message").set_value("Old message").run()
    widget(app, "button", "Run preparation").click().run()
    assert any(item.value == "Old preview" for item in app.code)

    widget(app, "button", "Load example").click().run()
    assert not app.exception and all(item.value != "Old preview" for item in app.code)
    assert widget(app, "text_input", "Criterion name").value == "Startup timing"
    assert widget(app, "text_area", "Preparation code").value == code
    assert widget(app, "text_area", "Boolean expression").value == rule.options["expression"]
    assert widget(app, "text_area", "Failure message").value == rule.options["failure_message"]
    widget(app, "button", "Run preparation").click().run()
    assert any("Cycle 4 (seconds) 1.84\nTerminate TERMINATE_" in item.value for item in app.code)
    widget(app, "button", "Test criterion").click().run()
    assert not app.exception and any(item.value == PASS for item in app.success)


@pytest.mark.parametrize(("sequence", "expected", "reason"), [
    ("....T", PASS, ""),
    ("....T-X....", PASS, ""),
    ("..-....T", PASS, ""),
    ("..-..T..", FAIL, "DONT_TERMINATE"),
    ("....-....T", PASS, ""),
    (".T-....T", PASS, ""),
    ("...TT-....T", FAIL, "DONT_TERMINATE"),
    (".....T", FAIL, "Expected TERMINATE_"),
    (".....", FAIL, "Expected TERMINATE_"),
    ("....X", FAIL, "Expected TERMINATE_"),
    ("..X.T", FAIL, "DONT_TERMINATE"),
    ("----", FAIL, "No five consecutive rows"),
    ("....", FAIL, "No five consecutive rows"),
    ("..-..-..", FAIL, "No five consecutive rows"),
])
def test_termination_first_uninterrupted_startup(tmp_path, termination_editor, sequence, expected, reason):
    # Duplicate times ensure that cycle 4 is selected by row position.
    states = {".": "DONT_TERMINATE", "T": "TERMINATE_", "-": "DONT_TERMINATE", "X": ""}
    rows = "".join(f"0,ON,ON,{'OFF' if token == '-' else 'ON'},ON,{states[token]}\n" for token in sequence)
    source = dataset(tmp_path, "% Time,Power_1,Power_2,Power_3,Power_4,Terminate\n" + rows)
    _, _, saved = termination_editor
    result = verify(source, replace(STARTER, criteria=(saved,)), chunk_rows=2).results[0]
    assert result.status == expected, result.observed
    assert reason in result.observed


def test_filtered_frames_use_full_csv_and_bound_preparation_preview():
    path = ROOT / "synthetic_sales_data_real_header.csv"
    active = load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 12))
    code = """matches = df_full[
    (df["Power_1"] == "ON") & (df["Power_2"] == "ON") &
    (df["Power_3"] == "ON") & (df["Power_4"] == "ON")
]
times = matches["Seconds elapsed"]"""
    preview = criteria.run_preparation(active, code, chunk_rows=17)
    assert preview.error is None
    assert "matches = DataFrame · 1,320 rows" in preview.output
    assert preview.output.count("ON | ON | ON | ON |") == 20
    assert "1,300 more rows" in preview.output
    assert "ON | ON | ON | ON | 1.8\n" in preview.output
    assert "Revenue" not in preview.output
    printed = criteria.run_preparation(active, code + "\nprint(matches)")
    assert printed.output.startswith("DataFrame · 1,320 rows") and "times =" not in printed.output
    rule = custom_rule('len(matches) == 1320 and times.iloc[0] == 1.8 and matches["Seconds elapsed"].max() > 12',
                       preparation=code)
    assert criteria.run_draft_criterion(active, rule)[0].status == PASS
    assert verify(active, replace(STARTER, criteria=(rule,))).status == PASS


def test_editor_filtered_frame_example_and_mixed_masks(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    path = ROOT / "synthetic_sales_data_real_header.csv"
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 12))
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("custom").run()
    panel = next(item for item in app.expander if item.label == "Filtered DataFrames")
    code, assertion = panel.code[0].value.split("# Boolean expression\n")
    mixed = """temp_df = df[
    ((df["Power_1"] == "ON") | (df["Power_2"] == "ON")) &
    ((df["Power_3"] == "ON") | (df["Power_4"] == "ON"))
]
times = temp_df["Seconds elapsed"]"""
    for source, count in [(code, "1,320"), (code.replace("&", "|"), "1,380"), (mixed, "1,340")]:
        widget(app, "text_area", "Preparation code").set_value(source).run()
        widget(app, "button", "Run preparation").click().run()
        assert any(f"{count} rows" in item.value for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value(assertion)
    widget(app, "text_area", "Failure message").set_value("Unexpected time").run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)

    code, assertion = panel.code[1].value.split("# Boolean expression\n")
    widget(app, "text_area", "Preparation code").set_value(code).run()
    widget(app, "button", "Run preparation").click().run()
    assert any("DataFrame · 0 rows" in item.value for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value(assertion).run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)

    code, assertion = panel.code[2].value.split("# Boolean expression\n")
    widget(app, "text_area", "Preparation code").set_value(code).run()
    widget(app, "button", "Run preparation").click().run()
    assert any("matches = 1360" in item.value for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value(assertion).run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)

    code, assertion = panel.code[3].value.split("# Boolean expression\n")
    widget(app, "text_area", "Preparation code").set_value(code).run()
    widget(app, "button", "Run preparation").click().run()
    for name in ("first", "last"):
        assert any(f"{name} = DataFrame · 1 row\n" in item.value for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value(assertion).run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)

    code, assertion = panel.code[4].value.split("# Boolean expression\n")
    widget(app, "text_area", "Preparation code").set_value(code).run()
    widget(app, "button", "Run preparation").click().run()
    assert any("first_time = 1.4 " in item.value and "last_time = " in item.value for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value(assertion).run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)

    code, assertion = panel.code[5].value.split("# Boolean expression\n")
    widget(app, "text_area", "Preparation code").set_value(code).run()
    widget(app, "text_area", "Boolean expression").set_value(assertion).run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)

    code, assertion = panel.code[6].value.split("# Boolean expression\n")
    widget(app, "text_area", "Preparation code").set_value(code).run()
    widget(app, "button", "Run preparation").click().run()
    assert any("first_time = 1.4 " in item.value and "last_time = 14.998 " in item.value for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value(assertion).run()
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)


def test_filtered_column_values_follow_row_order_and_report_missing_positions(tmp_path):
    source = dataset(tmp_path, "% Time,A,Label\n3,0,a\n6,1,b\n5,0,c\n4,1,d\n", ["% Time"])
    code = """rows = df[df["A"] == 1]
first = rows['Seconds elapsed'].values[0]
last = rows['Seconds elapsed'].values[-1]"""
    rule = custom_rule(
        'first == 3 and last == 1 and rows["Label"].values[0] == "b" '
        'and rows[::-1]["Label"].values[0] == "d" and rows["Seconds elapsed"].values[-1] == last',
        preparation=code,
    )
    empty = 'rows = df[df["A"] == 9]'
    guarded = custom_rule('not rows.empty and rows["A"].values[0] == 9', preparation=empty, name="Guarded")
    missing = custom_rule('rows["A"].values[-1] == 9', preparation=empty, name="Empty")
    report = verify(source, replace(STARTER, criteria=(rule, guarded, missing)))
    assert [item.status for item in report.results] == [PASS, FAIL, BLOCKED]
    assert "Boolean expression, line 1" in report.results[2].observed
    with pytest.raises(ValueError, match="Unsupported syntax"):
        criteria.validate_criterion(custom_rule('df["A"].values'))


def test_frame_iloc_cells_use_selected_positions_and_original_values(tmp_path):
    source = dataset(tmp_path, "% Time,A,Label\n3,0,a\n6,1,b\n5,0,c\n4,1,d\n", ["% Time"])
    code = """rows = df[df["A"] == 1]
first = rows.iloc[0]['Seconds elapsed']
last = rows.iloc[-1]['Seconds elapsed']
pos = -2"""
    rule = custom_rule(
        'first == 3 and last == 1 and rows.iloc[pos]["Label"] == "b" '
        'and rows["Seconds elapsed"].iloc[0] == first and rows["Seconds elapsed"].iloc[-1] == last '
        'and rows.iloc[::-1].iloc[0]["Label"] == "d" and df_full.iloc[-1]["A"] == 1 '
        'and df[df["A"] == 1].iloc[0]["Label"] == "b"',
        preparation=code,
    )
    empty = 'rows = df[df["A"] == 9]'
    guarded = custom_rule('not rows.empty and rows.iloc[0]["A"] == 9', preparation=empty, name="Guarded")
    missing = custom_rule('rows.iloc[-1]["A"] == 9', preparation=empty, name="Empty")
    report = verify(source, replace(STARTER, criteria=(rule, guarded, missing)))
    assert [item.status for item in report.results] == [PASS, FAIL, BLOCKED]
    assert "Boolean expression, line 1" in report.results[2].observed
    preview = criteria.run_preparation(source, code + '\nbad = rows.iloc[2]["Label"]')
    assert "Preparation code, line 5" in preview.error and "out of range" in preview.error


def test_frame_iloc_slices_keep_filtered_order_and_columns(tmp_path):
    source = dataset(tmp_path, "% Time,A\n0,0\n1,1\n2,0\n3,1\n4,0\n")
    rule = custom_rule(
        'first.shape[0] == 1 and first["Seconds elapsed"].iloc[0] == 1 '
        'and last["Seconds elapsed"].iloc[0] == 3 and rows.iloc[::-1].iloc[:1]["Seconds elapsed"].iloc[0] == 3 '
        'and df.iloc[1:4:2]["A"].sum() == 2 and df_full.iloc[:0].iloc[-1:].empty '
        'and df[df["A"] > 1].iloc[:1].empty',
        preparation='rows = df[df["A"] == 1]\nfirst = rows.iloc[:1]\nlast = rows.iloc[-1:]',
    )
    assert verify(source, replace(STARTER, criteria=(rule,))).status == PASS
    preview = criteria.run_preparation(source, "rows = df.iloc[::0]")
    assert "Preparation code, line 1" in preview.error and "zero" in preview.error


def test_frame_slices_preserve_csv_labels_and_selected_order(tmp_path):
    source = dataset(tmp_path, "% Time,A\n0,0\n1,1\n2,0\n3,1\n4,1\n")
    code = """rows = df_full[df["A"] == 1]
limit = 2
tail = rows[-limit:]
reverse = df[::-1]
times = reverse[df["A"] == 1]["Seconds elapsed"].tolist()"""
    rule = custom_rule(
        'df[1:4:2]["A"].sum() == 2 and tail[:1]["Seconds elapsed"].iloc[0] == 3 '
        'and times[0] == 4 and times[-1] == 1 and df[:0].empty and rows[9:].shape[0] == 0 '
        'and rows[::-1].groupby("A").size().sum() == 3 and df[:2].shape[0] == 2',
        preparation=code,
    )
    assert verify(source, replace(STARTER, criteria=(rule,))).status == PASS
    preview = criteria.run_preparation(source, "last = df[-1:]")
    assert preview.error is None and "CSV data row\n5" in preview.output
    for bad in ["df[::0]", "df[:1.5]"]:
        preview = criteria.run_preparation(source, "rows = " + bad)
        assert "Preparation code, line 1" in preview.error


def test_frame_row_count_in_boolean_expression(tmp_path):
    source = dataset(tmp_path, "% Time,State\n0,ON\n1,OFF\n2,ON\n")
    rule = custom_rule('rows.shape[0] == 2 and rows[rows["State"] == "OFF"].shape[0] == 0',
                       preparation='rows = df_full[df_full["State"] == "ON"]')
    original = custom_rule("df.shape[0] == 3 and df_full.shape[0] == 3", name="Original rows")
    assert verify(source, replace(STARTER, criteria=(rule, original))).status == PASS
    with pytest.raises(ValueError, match="shape"):
        criteria.validate_criterion(custom_rule("df.shape[1] > 0"))


def test_frame_empty_in_preparation_and_assertion(tmp_path):
    source = dataset(tmp_path, "% Time,Power_1,Power_2\n0,OFF,ON\n1,ON,ON\n")
    code = """temp_df = df[(df["Power_1"] == "OFF") & (df["Power_2"] == "ON")]
found = not temp_df.empty
missing = temp_df[temp_df["Power_2"] == "OFF"].empty"""
    rule = custom_rule("found and missing and not temp_df.empty", preparation=code)
    unexpected = custom_rule("temp_df.empty", preparation=code, name="Unexpected combination")
    original = custom_rule("not df.empty and not df_full.empty", name="Original rows")
    report = verify(source, replace(STARTER, criteria=(rule, unexpected, original)))
    assert [result.status for result in report.results] == [PASS, FAIL, PASS]


def test_filtered_frame_skips_blanks_and_checks_columns_on_taken_branch(tmp_path):
    source = dataset(tmp_path, "% Time,State,Value\n0,,2\n1,ON,3\n2,OFF,8\n")
    code = """if len(df) > 0:
    df_full = df_full[df_full["State"].str.contains("ON")]
else:
    df_full = df[df["Absent"] == 0]
alias = df_full
print(alias)"""
    rule = custom_rule('len(alias) == 1 and alias["Value"].iloc[0] == 3', preparation=code)
    result, output = criteria.run_draft_criterion(source, rule)
    assert result.status == PASS and "1 row" in output
    invalid = criteria.run_preparation(source, 'rows = df[df["Value"]]')
    assert "Preparation code, line 1" in invalid.error and "boolean" in invalid.error


def test_filtered_frames_align_masks_and_reuse_groups(tmp_path):
    source = dataset(tmp_path, "% Time,A,B,C\n0,x,0,4\n1,y,2,3\n2,x,1,9\n3,y,1,6\n4,z,0,4\n")
    code = """keep = (df["A"] == "x") | (df["B"] > 0)
rows = df[keep]
subset = rows[(df["B"] == 1) & (rows["C"] > 4)]
groups = subset.groupby("A")
counts = groups.size()
total = 0
for key, count in counts.items():
    total = total + count
values = subset.loc[df["A"] == "y", "C"].tolist()"""
    rule = custom_rule(
        'len(rows) == 4 and len(subset) == total and total == 2 and values[0] == 6 '
        'and counts.loc["x"] == 1 and counts.get("y", 0) == 1 and groups["C"].sum().sum() == 15 '
        'and len(subset[subset["C"] == 9]) == 1 and subset["Seconds elapsed"].iloc[0] == 2',
        preparation=code,
    )
    assert criteria.run_draft_criterion(source, rule)[0].status == PASS
    invalid = criteria.run_preparation(source, code + '\nbad = df[subset["B"] == 1]')
    assert "Preparation code, line 10" in invalid.error and "mask" in invalid.error
    empty = 'rows = df[df["B"] > 9]'
    preview = criteria.run_preparation(source, empty)
    assert preview.error is None and "0 rows" in preview.output
    first = custom_rule('rows["C"].iloc[0] == 0', preparation=empty)
    result, _ = criteria.run_draft_criterion(source, first)
    assert result.status == BLOCKED and "Boolean expression, line 1" in result.observed


def test_custom_first_matching_elapsed_time_uses_full_sample():
    path = ROOT / "synthetic_sales_data_real_header.csv"
    active = load_dataset(path, path.name, ["Seconds"], seconds_range=(10, 12))
    lookup = "df_full[df_full['Power_1'] == 'ON']['Seconds elapsed'].tolist()"
    assert "Power_1" not in active.frame and active.frame["Seconds elapsed"].min() == 10
    preview = criteria.run_preparation(active, f"first_on = {lookup}[0]", chunk_rows=17)
    assert preview.error is None and "first_on = 1.2 " in preview.output
    rule = custom_rule(f"{lookup}[0] <= 2")
    result, _ = criteria.run_draft_criterion(active, rule)
    assert result.status == PASS
    report = verify(active, replace(STARTER, criteria=(rule,)))
    assert report.status == PASS and report.rows == 1501
    assert "df_full" in render_report(report)


def test_custom_lists_keep_order_and_use_full_file_origin(tmp_path):
    active = dataset(tmp_path, "% Time,Power_1\n13.0005,ON\n12,OFF\n13.0005,ON\n10,ON\n11,ON\n")
    code = """mask = df_full["Power_1"] == "ON"
times = df[mask]["Seconds elapsed"].tolist()
last = times[-1]
first_two = times[:2]
backwards = times[::-2]"""
    preview = criteria.run_preparation(active, code, chunk_rows=1)
    assert preview.error is None and "times = [3.001, 3.001, 0.0, 1.0]" in preview.output
    rule = custom_rule(
        'len(times) == 4 and last == 1 and first_two[1] == 3.001 and backwards[-1] == 3.001 '
        'and df_full.loc[mask, "% Time"].tolist()[0] == 13.0005 and len(df_full) == 5',
        preparation=code,
    )
    assert verify(active, replace(STARTER, criteria=(rule,)), chunk_rows=2).status == PASS


def test_custom_list_empty_guard_index_errors_and_source_precedence(tmp_path):
    active = dataset(tmp_path, "% Time,Seconds elapsed,State\n10,99,OFF\n20,2,OFF\n")
    code = 'times = df_full[df_full["State"] == "ON"]["Seconds elapsed"].tolist()'
    preview = criteria.run_preparation(active, code + "\nfirst = times[0]")
    assert "times = []" in preview.output
    assert "Preparation code, line 2" in preview.error and "out of range" in preview.error
    rules = (
        custom_rule("times[0] <= 2", preparation=code, name="Missing position"),
        custom_rule("len(times) > 0 and times[0] <= 2", preparation=code, name="Guarded"),
        custom_rule('len(times[:3]) == 0 and df_full["Seconds elapsed"].tolist()[0] == 99',
                    preparation=code, name="Supplied time"),
        custom_rule("df_full[-1] == 2", preparation='df_full = df["Seconds elapsed"].tolist()', name="Local"),
        custom_rule('times[-3] == 1', preparation='times = df["Seconds elapsed"].tolist()', name="Bad negative"),
    )
    run = verify(active, replace(STARTER, criteria=rules))
    assert [r.status for r in run.results] == [BLOCKED, FAIL, PASS, PASS, BLOCKED]
    assert "Boolean expression, line 1" in run.results[0].observed
    assert "out of range" in render_report(run)


def test_custom_list_preview_and_message_are_bounded(tmp_path):
    active = dataset(tmp_path, "Seconds,State\n" + "".join(f"{i},ON\n" for i in range(27)), ["Seconds"])
    code = 'states = df_full["State"].tolist()'
    preview = criteria.run_preparation(active, code)
    assert "… (+7 more)] (list · 27 values)" in preview.output
    rule = custom_rule('states[26] != "ON"', preparation=code, message="Found {states}")
    result, _ = criteria.run_draft_criterion(active, rule)
    assert result.status == FAIL and "… (+7 more)" in result.observed


def test_custom_criterion_across_chunks_and_projection(tmp_path):
    active = dataset(
        tmp_path,
        "% Report details\n% Time,Seconds,Power_1,Note\n0,0,OFF,001\n0.01,1, off ,002\n"
        "0.04,2,ON,NA\n0.05,3,ON,\n",
        ["Seconds"], (0, 0.010),
    )
    rule = custom_rule(
        "len(dt_ms) > 0 and invalid == 0",
        preparation=('dt_ms = (df["% Time"].diff().iloc[1:] * 1000).round(3)\n'
                     'invalid = (~dt_ms.between(9, 11)).sum()\nmaximum = dt_ms.max()'),
        message="Found {invalid} invalid intervals.\nMaximum interval was {maximum} ms.",
    )
    power = custom_rule(
        "len(df) == 4 and off_rows.isin(['001', '002']).all() and df['Note'].isna().sum() == 1",
        preparation=('off = df["Power_1"].str.strip().str.casefold() == "off"\n'
                     'off_rows = df.loc[off, "Note"]'),
        name="Power states",
    )
    run = verify(active, replace(STARTER, criteria=(rule, power)), chunk_rows=2)
    timing, states = run.results
    assert len(active.frame) == 2 and run.rows == 4
    assert timing.status == FAIL and timing.violations == 1
    assert timing.observed == "Found 1 invalid intervals.\nMaximum interval was 30.0 ms."
    assert timing.evidence == ({"Issue": timing.observed},)
    assert states.status == PASS
    html = render_report(run)
    assert "30.0 ms." in html and "dt_ms.max()" in html


@pytest.mark.parametrize(("readings", "first", "second", "absent", "preview"), [
    (("OFF", "ON"), '"OFF"', '"ON"', '"FAULT"', "['OFF', <missing>, 'ON']"),
    (("10", "20"), "10", "20", "30", "[10.0, <missing>, 20.0]"),
])
def test_custom_unique_values(tmp_path, readings, first, second, absent, preview):
    a, b = readings
    active = dataset(tmp_path, f"% Time,Channel\n0,{a}\n0.01,\n0.02,{a}\n0.03,{b}\n", ["% Time"])
    rule = custom_rule(
        f"count == 3 and len(states) == 2 and states[0] == {first} and "
        f"{second} in states and {absent} not in states and present.all()",
        preparation=('raw = df["Channel"].unique()\n'
                     'count = len(raw)\n'
                     'samples = df["Channel"].dropna()\n'
                     'states = samples.unique()\n'
                     'present = samples.isin(states)'),
    )
    suite = replace(STARTER, criteria=(rule,))
    run = verify(active, suite, chunk_rows=2)
    assert run.status == PASS and run.rows == 4

    non_boolean = replace(rule, options={**rule.options, "expression": 'df["Channel"].unique()'})
    result, = verify(active, replace(suite, criteria=(non_boolean,))).results
    assert result.status == BLOCKED
    assert "Expected one True or False value" in result.observed

    failure = replace(rule, options={**rule.options, "expression": "False",
                                     "failure_message": "Found these {count} states: {raw}"})
    run = verify(active, replace(suite, criteria=(failure,)), chunk_rows=2)
    result, = run.results
    assert result.status == FAIL and result.violations == 1
    assert result.observed == f"Found these 3 states: {preview}"
    assert result.evidence == ({"Issue": result.observed},)
    assert "&lt;missing&gt;" in render_report(run)


def test_custom_failure_message_limits_unique_preview(tmp_path):
    readings = ["A" * 200, *(f"state-{index}" for index in range(99))]
    active = dataset(tmp_path, "% Time,Channel\n" + "\n".join(
        f"{index},{reading}" for index, reading in enumerate(readings)
    ))
    rule = custom_rule("False", preparation='states = df["Channel"].unique()', message="States: {states}")
    result, = verify(active, replace(STARTER, criteria=(rule,)), chunk_rows=13).results
    assert result.status == FAIL
    assert "A" * 39 + "…" in result.observed and "A" * 40 not in result.observed
    assert "'state-18', … (+80 more)]" in result.observed
    assert "state-19" not in result.observed


@pytest.mark.parametrize(("readings", "status", "missing", "unexpected"), [
    (("ON", "OFF", "IDLE", "OFF"), PASS, "[]", "[]"),
    (("ON", "IDLE", "ON"), FAIL, "['OFF']", "[]"),
    (("ON", "OFF", "IDLE", "FAULT"), FAIL, "[]", "['FAULT']"),
    (("ON", "FAULT", "", "ALARM", "FAULT"), FAIL, "['OFF', 'IDLE']", "['FAULT', <missing>, 'ALARM']"),
])
def test_custom_failure_message_shows_missing_and_unexpected_states(tmp_path, readings, status, missing, unexpected):
    active = dataset(tmp_path, "% Time,Channel\n" + "\n".join(
        f"{index},{reading}" for index, reading in enumerate(readings)
    ))
    rule = custom_rule(
        "len(missing) == 0 and len(unexpected) == 0",
        preparation=('expected = pd.Index(["OFF", "IDLE", "ON"])\n'
                     'found = pd.Index(df["Channel"].unique())\n'
                     'missing = expected.difference(found)\n'
                     'unexpected = found.difference(expected)'),
        message="Missing expected states: {missing}\nUnexpected states found: {unexpected}",
    )
    run = verify(active, replace(STARTER, criteria=(rule,)), chunk_rows=2)
    result, = run.results
    assert result.status == status
    if status == FAIL:
        assert result.observed == f"Missing expected states: {missing}\nUnexpected states found: {unexpected}"
        assert result.evidence == ({"Issue": result.observed},)
        html = render_report(run)
        assert "Missing expected states:" in html and "Unexpected states found:" in html


def test_custom_groupby_statistics_and_group_keys(tmp_path):
    active = dataset(
        tmp_path,
        '% Time,channel,mode,Temperature\n0,C,run,85\n1,A,run,72\n2,C,run,92\n'
        '3,A,idle,84\n4,,run,90\n5,C,idle,\n',
        ["% Time"],
    )
    statistics = custom_rule(
        'len(sizes) == 2 and counts.sum() == 4 and (mean <= 90).all() and len(violations) == 0',
        preparation=('groups = df.groupby("channel", sort=False)\n'
                     'sizes = groups.size()\n'
                     'counted = groups["Temperature"]\n'
                     'counts = counted.count()\n'
                     'mean = counted.mean()\n'
                     'maximums = counted.max()\n'
                     'violations = maximums[maximums > 80]\n'
                     'keys = violations.index'),
        message="Keys {keys}\nTemperatures {violations}",
    )
    multiple = custom_rule(
        'sizes.sum() == 6 and len(sizes) == 5 and keys[0] == ("C", "run") and ("A", "idle") in keys',
        preparation=('sizes = df.groupby(["channel", "mode"], dropna=False, sort=False).size()\n'
                     'keys = sizes.index'),
        message="Sizes {sizes}\nKeys {keys}",
        name="Multiple group keys",
    )
    results = verify(active, replace(STARTER, criteria=(statistics, multiple)), chunk_rows=2).results
    assert [result.status for result in results] == [FAIL, PASS]
    assert results[0].observed == "Keys ['C', 'A']\nTemperatures C = 92.0, A = 84.0"

    multiple = replace(multiple, options={**multiple.options, "expression": "False"})
    result, = verify(active, replace(STARTER, criteria=(multiple,))).results
    assert result.status == FAIL
    assert "('C', 'run') = 2" in result.observed and "(<missing>, 'run') = 1" in result.observed


def test_custom_group_lookups_in_preparation_and_boolean_expression(tmp_path):
    source = dataset(
        tmp_path,
        "% Time,Power_1,Power_2,Reading,State\n0,ON,OFF,7,A\n1,ON,OFF,9,B\n2,ON,ON,5,A\n3,OFF,ON,6,A\n",
        ["% Time"],
    )
    preparation = (
        'pairs = df.groupby(["Power_1", "Power_2"], sort=False)\n'
        'groups = pairs.size()\n'
        'val = groups.loc[("ON", "OFF")]\n'
        'missing = groups.get(("OFF", "OFF"), 0)\n'
        'states = pairs["State"].agg(set)'
    )
    preview = criteria.run_preparation(source, preparation + '\nprint(val, missing, groups.loc["ON"].sum())',
                                       chunk_rows=2)
    assert preview.error is None and preview.output == "2 0 3"
    criterion = custom_rule(
        'val == groups.get(("ON", "OFF"), 0) == 2 and missing == 0 '
        'and groups.loc["ON"].loc["OFF"] == 2 and groups.get("OFF", 0).sum() == 1 '
        'and groups.get("unknown", -1) == -1 and groups.get("unknown") == None '
        'and pairs["Reading"].max().loc[("ON", "OFF")] == 9 '
        'and pairs["Reading"].all().get(("ON", "ON"), False) '
        'and states.loc[("ON", "OFF")] == {"A", "B"} '
        'and (states.get("ON") == {"A", "B"}).any() '
        'and df.groupby("Power_1").size().loc["ON"] == 3',
        preparation=preparation,
    )
    result, _ = criteria.run_draft_criterion(source, criterion)
    assert result.status == PASS, result.observed
    assert verify(source, replace(STARTER, criteria=(criterion,)), chunk_rows=2).status == PASS


@pytest.mark.parametrize("expression", [
    'groups.loc[()].sum() == 3 and groups.get((), 0).sum() == 3',
    'groups.get(("ON", "OFF", "ON"), 0) == 0',
    'groups.loc[("ON",)].sum() == 2 and len(groups.get("OFF", 0)) == 1',
])
def test_custom_group_key_lengths_follow_pandas(tmp_path, expression):
    source = dataset(tmp_path, "% Time,A,B\n0,ON,OFF\n1,ON,ON\n2,OFF,ON\n")
    rule = custom_rule(expression, preparation='groups = df.groupby(["A", "B"]).size()')
    result, _ = criteria.run_draft_criterion(source, rule)
    assert result.status == PASS, result.observed


@pytest.mark.parametrize("lookup, error", [
    ('groups.loc[("OFF", "OFF")]', "OFF"),
    ('groups.loc["unknown"]', "unknown"),
    ('groups.loc[("ON", "OFF", "ON")]', "indexers"),
    ('df["A"].get("ON", 0)', "grouped result"),
    ('df["A"].loc[0]', "grouped result"),
    ('groups.get(df["A"], 0)', "group label"),
])
def test_custom_group_lookup_errors_are_located(tmp_path, lookup, error):
    source = dataset(tmp_path, "% Time,A,B\n0,ON,OFF\n1,ON,ON\n")
    preparation = 'groups = df.groupby(["A", "B"]).size()'
    preview = criteria.run_preparation(source, preparation + "\nvalue = " + lookup)
    assert "Preparation code, line 2" in preview.error and error in preview.error
    rule = custom_rule(f"{lookup} == 0", preparation=preparation)
    result, = verify(source, replace(STARTER, criteria=(rule,))).results
    assert result.status == BLOCKED and "Boolean expression, line 1" in result.observed
    assert error in result.observed


def test_group_items_unpacks_power_pairs_in_preview_draft_and_verification(tmp_path):
    source = dataset(tmp_path, "% Time,Power_1,Power_2\n0,ON,OFF\n1,OFF,ON\n2,ON,OFF\n", ["% Time"])
    code = """groups = df.groupby(["Power_1", "Power_2"], sort=False).size()
rare_pairs = 0
for (power_1, power_2), count in groups.items():
    print(power_1, power_2, count)
    if count < 2:
        rare_pairs = rare_pairs + 1
        first = power_1
        second = power_2"""
    preview = criteria.run_preparation(source, code, chunk_rows=1)
    assert preview.error is None and preview.output == "ON OFF 2\nOFF ON 1"
    rule = custom_rule("len(groups) > 0 and rare_pairs == 0", preparation=code,
                       message="{rare_pairs} rare pairs including {first}/{second}")
    result, output = criteria.run_draft_criterion(source, rule)
    assert result.status == FAIL and result.observed == "1 rare pairs including OFF/ON"
    assert output == preview.output
    saved = custom_rule(rule.options["expression"], preparation=strip_debug_prints(code),
                        message=rule.options["failure_message"])
    assert verify(source, replace(STARTER, criteria=(saved,)), chunk_rows=1).results == (result,)


def test_group_items_supports_scalar_keys_whole_keys_and_grouped_sets(tmp_path):
    source = dataset(tmp_path, "% Time,A,B,State\n0,X,Y,ON\n1,X,Y,OFF\n2,X,Z,ON\n")
    code = """pairs = df.groupby(["A", "B"])
counts = pairs.size()
states = pairs["State"].agg(set)
total = 0
for (a, b), count in counts.items():
    if count == counts.loc[(a, b)] and count == counts.get((a, b), 0):
        total = total + count
for key, found in states.items():
    if "OFF" in found:
        off_count = counts.loc[key]
for state, count in counts.loc["X"].items():
    print(state, count)
for name, peak in df.groupby("B")["% Time"].max().items():
    print(name, peak)"""
    preview = criteria.run_preparation(source, code)
    assert preview.error is None and preview.output.splitlines()[:2] == ["Y 2", "Z 1"]
    rule = custom_rule("total == 3 and off_count == 2 and name == 'Z' and peak == 2", preparation=code)
    result, _ = criteria.run_draft_criterion(source, rule)
    assert result.status == PASS, result.observed


def test_group_items_empty_input_and_debug_limit(tmp_path):
    source = dataset(tmp_path, "Seconds,State\n" + "".join(f"{i},s{i}\n" for i in range(100)), ["State"])
    code = """groups = df.groupby("State").size()
total = 0
for state, count in groups.items():
    print(state, "1234567890123456789012345678901234567890")
    total = total + count"""
    result, output = criteria.run_draft_criterion(source, custom_rule("total == 100", preparation=code))
    assert result.status == PASS and output.endswith("(debug output truncated)")
    empty = code.replace('groups.items()', 'groups[groups > 1].items()')
    result, output = criteria.run_draft_criterion(source, custom_rule("total == 0", preparation=empty))
    assert result.status == PASS and output == ""
    preview = criteria.run_preparation(source, empty + "\nafter = count")
    assert "not assigned" in preview.error
    only_print = 'for state, count in df.groupby("State").size().items():\n    print(state)'
    assert strip_debug_prints(only_print) == only_print.replace("print(state)", "pass")


@pytest.mark.parametrize("code, error", [
    ('for key, value in df["State"].items(): pass', "grouped result"),
    ('for (a, b), count in df.groupby("State").size().items(): pass', "grouping column"),
    ('for key, value in groups.items(1): pass', "groups.items()"),
    ('for df, count in groups.items(): pass', "variable names"),
    ('for key, count in groups.items():\n    import os', "line 3"),
    ('for key, count in groups.items():\n    bad = count / 0', "line 3"),
    ('for key, count in groups.items():\n    df["State"] = key', "line 3"),
    ('for key in df["State"]: pass', "groups.items()"),
])
def test_group_items_rejects_invalid_loops_and_locates_errors(tmp_path, code, error):
    source = dataset(tmp_path, "Seconds,State\n0,ON\n", ["State"])
    preview = criteria.run_preparation(source, 'groups = df.groupby("State").size()\n' + code)
    assert error in preview.error


def test_custom_set_operators_and_methods(tmp_path):
    active = dataset(tmp_path, '% Time,State,Number\n0,ON,-1\n1,OFF,\n2,ON,\n3,,5\n4,,\n', ["% Time"])
    rule = custom_rule(
        'found == {"ON", "OFF", None} and numbers == {-1, None, 5} and empty < allowed '
        'and allowed <= found and found > allowed and found >= allowed '
        'and "ON" in found and "FAULT" not in found '
        'and missing == {None} and combined == found and shared == allowed and changed == {None} '
        'and found.issuperset(allowed) and allowed.issubset(found) and found.difference(allowed) == missing '
        'and allowed.union(found) == combined and found.intersection(allowed) == shared '
        'and allowed.symmetric_difference(found) == changed and finite.isin({-1, 5}).all()',
        preparation=('allowed = set(["OFF", "ON"])\n'
                     'found = set(df["State"].unique())\n'
                     'numbers = set(df["Number"])\n'
                     'finite = df["Number"].dropna()\n'
                     'empty = set()\n'
                     'missing = found - allowed\n'
                     'combined = found | allowed\n'
                     'shared = found & allowed\n'
                     'changed = found ^ allowed'),
    )
    result, = verify(active, replace(STARTER, criteria=(rule,)), chunk_rows=2).results
    assert result.status == PASS, result.observed
    failure = replace(rule, options={**rule.options, "expression": "False", "failure_message": "Found {found}"})
    result, = verify(active, replace(STARTER, criteria=(failure,))).results
    assert result.observed == "Found {<missing>, 'OFF', 'ON'}"


def test_custom_grouped_sets_and_failure_message(tmp_path):
    active = dataset(tmp_path, '% Time,channel,State\n0,C,OFF\n1,A,ON\n2,C,FAULT\n3,B,ON\n'
                               '4,A,ON\n5,B,OFF\n6,A,\n7,A,\n', ["% Time"])
    rule = custom_rule(
        "len(found) > 0 and len(failed) == 0",
        preparation=('expected = {"OFF", "ON"}\n'
                     'found = df.groupby("channel")["State"].agg(set) - {None}\n'
                     'failed = found[found != expected]\n'
                     'failed_channels = failed.index\n'
                     'missing = expected - failed\n'
                     'unexpected = failed.difference(expected)'),
        message="Failed channels {failed_channels}\nMissing states {missing}\nUnexpected states {unexpected}",
    )
    run = verify(active, replace(STARTER, criteria=(rule,)), chunk_rows=2)
    result, = run.results
    assert result.status == FAIL and result.violations == 1
    assert result.observed == (
        "Failed channels ['A', 'C']\nMissing states A = {'OFF'}, C = {'ON'}\nUnexpected states C = {'FAULT'}"
    )
    assert result.evidence == ({"Issue": result.observed},)
    assert "Unexpected states C = {&#39;FAULT&#39;}" in render_report(run)
    store = SuiteStore(tmp_path / "suites.sqlite3")
    store.save("Grouped state checks", (rule,))
    saved, = store.list()
    assert verify(active, saved).results == run.results
    empty = dataset(tmp_path, "% Time,channel,State\n", name="empty.csv")
    assert verify(empty, replace(STARTER, criteria=(rule,))).status == FAIL


@pytest.mark.parametrize(("rows", "status", "reason"), [
    ("", FAIL, "No readings"),
    ("0,OFF\n", FAIL, "Never ON"),
    ("0,ON\n", FAIL, "Always ON"),
    ("0,ON\n0.01,FAULT\n", FAIL, "Fault"),
    ("0,OFF\n0.01,ON\n", PASS, "OK"),
])
def test_custom_conditionals_and_formatted_prints(tmp_path, rows, status, reason):
    source = dataset(tmp_path, "% Time,Power_1\n" + rows, ["% Time"])
    code = '''states = set(df["Power_1"].dropna())
reason = "OK"
if len(states) == 0:
    reason = "No readings"
elif "ON" not in states:
    reason = "Never ON"
elif len(states) == 1:
    reason = "Always ON"
else:
    if "FAULT" in states:
        reason = "Fault"
passed = reason == "OK"
print("Result:", passed)
print(f"Result: {passed}")
print(f"Reason: {reason}")
print(f"{{{len(states)}}} states, {'PASS' if passed else 'FAIL'}")'''
    expression = 'passed if len(df) > 0 else False'
    rule = custom_rule(expression, preparation=code, message="Power check failed. {reason}")
    preview = criteria.run_preparation(source, code, chunk_rows=1)
    result, output = criteria.run_draft_criterion(source, rule, chunk_rows=1)
    assert preview.error is None and output == preview.output
    assert result.status == status
    assert output.splitlines() == [f"Result: {status == PASS}", f"Result: {status == PASS}",
                                   f"Reason: {reason}", f"{{{len(rows.splitlines())}}} states, {status.upper()}"]
    if status == FAIL:
        assert result.observed == f"Power check failed. {reason}"
    clean = custom_rule(expression, preparation=strip_debug_prints(code), message=rule.options["failure_message"])
    assert verify(source, replace(STARTER, criteria=(clean,)), chunk_rows=1).results == (result,)


def test_custom_conditional_projection_and_grouped_prints(tmp_path, monkeypatch):
    source = dataset(tmp_path, "% Time,Group,Reading\n0,A,4\n1,A,9\n", ["% Time"])
    code = '''if (df["Reading"] > 0).all():
    groups = df.groupby("Group")
elif df["Absent"].any():
    groups = df.groupby("Missing")
else:
    bad = 1 / 0
    groups = df.groupby("Other")
maximum = groups["Reading"].max()
avg = df["Reading"].mean() if len(df) > 0 else df["Missing"].mean()
print(f"Groups: {maximum}")
print(f"Average: {avg:.3f}, ratio: {avg / 10:.1%}", f"Rows: {len(df)}")'''
    expression = 'maximum.max() == 9 if avg > 5 else df.loc[df["Reading"] > 0, "Other"].any()'
    original = criteria._custom_dataframe
    scans = []

    def record(dataset, header, columns, *args):
        scans.append(columns)
        return original(dataset, header, columns, *args)

    monkeypatch.setattr(criteria, "_custom_dataframe", record)
    rule = custom_rule(expression, preparation=code)
    result, output = criteria.run_draft_criterion(source, rule)
    assert result.status == PASS, result.observed
    assert output == "Groups: [A = 9] (Series · 1 group)\nAverage: 6.500, ratio: 65.0% Rows: 2"
    assert scans == [("Group", "Reading")]
    clean = custom_rule(expression, preparation=strip_debug_prints(code))
    assert verify(source, replace(STARTER, criteria=(clean,))).status == PASS
    assert len(scans) == 2


@pytest.mark.parametrize(("preparation", "expression", "message", "error"), [
    ('if df["Reading"] > 0:\n    x = 1', 'True', 'Failed', 'Reduce a Series'),
    ('', 'True if 1 else False', 'Failed', 'Expected one True or False'),
    ('if False:\n    x = True', 'x', 'Failed', "Boolean expression, line 1 · 'x' was not assigned"),
    ('if False:\n    x = 1', 'False', '{x}', "Failure message · 'x' was not assigned"),
    ('if True:\n    x = df["Absent"]', 'True', 'Failed', "Preparation code, line 2 · Missing columns · Absent"),
    ('', 'False if False else df["Absent"].any()', 'Failed', "Boolean expression, line 1 · Missing columns"),
    ('if True:\n    g = df.groupby(["Reading", "Absent"])', 'True', 'Failed', 'Missing columns · Absent'),
    ('if True:\n    g = df.groupby("Reading")["Absent"]', 'True', 'Failed', 'Missing columns · Absent'),
])
def test_custom_conditional_errors(tmp_path, preparation, expression, message, error):
    source = dataset(tmp_path, "% Time,Reading\n0,1\n1,2\n", ["% Time"])
    rule = custom_rule(expression, preparation=preparation, message=message)
    result, _ = criteria.run_draft_criterion(source, rule)
    assert result.status == BLOCKED and error in result.observed
    assert verify(source, replace(STARTER, criteria=(rule,))).results == (result,)


def test_custom_nested_debug_output_and_cleanup(tmp_path):
    source = dataset(tmp_path, "% Time,Reading\n0,1\n1,2\n", ["% Time"])
    code = '''if True:
    if False: print("unused")
    elif True:
        print(f"Début {len(df)}")  # Preserve comment
        print(f"{df['Reading'].iloc[9]}")
    else: print("skipped"); print("skipped again")
else:
    print("unused")
passed = True'''
    preview = criteria.run_preparation(source, code)
    assert preview.output == "Début 2"
    assert preview.error.startswith("Preparation code, line 5")
    cleaned = strip_debug_prints(code)
    assert "print(" not in cleaned and len(re.findall(r"\bpass\b", cleaned)) == 4
    assert "# Preserve comment" in cleaned
    assert criteria.run_preparation(source, cleaned).output == "passed = True (bool)"
    assert criteria.run_draft_criterion(source, custom_rule("passed", preparation=cleaned))[0].status == PASS


@pytest.mark.parametrize(("expression", "preparation", "message", "error"), [
    ("True", "if False:\n    import pandas", "Failure", "Preparation code, line 2"),
    ("True if True else open('data')", "", "Failure", "Unsupported function"),
    ("True", "text = f'{len(df)}'", "Failure", "Use f-strings directly inside print()"),
    ('df["Power_1" == "ON"', "", "Failure", "Boolean expression, line"),
    ("True", "import pandas", "Failure", "Preparation code, line 1"),
    ("len(df) > 0", 'df["Power_1"] = "ON"', "Failure", "Preparation code, line 1"),
    ('df_full["Power_1"].tolist().pop() == 0', "", "Failure", ".pop() is unsupported"),
    ('len(df_full["Power_1"].tolist(1)) > 0', "", "Failure", ".tolist() takes"),
    ('df_full["Power_1"].tolist()[0].__class__', "", "Failure", "Unsupported syntax"),
    ('len(pd.read_csv("unavailable.csv")) > 0', "", "Failure", ".read_csv() is unsupported"),
    ('df["Power_1"].map(str).all()', "", "Failure", "Unknown name 'str'"),
    ('df["Power_1"].str.contains(".*", regex=True).any()', "", "Failure", "positional arguments"),
    ("True", "x = 1", "{x.__class__}", "placeholders"),
    ("True", "x = 1", "{x:99999}", "placeholders"),
    ("True", "x = 1", "{never_assigned}", "placeholders"),
    ("True", "x = 1", "{x", "double braces"),
    ("True", 'g = df.groupby("channel", axis=1)', "Failure", "Use only sort=True or False"),
    ("True", 'g = df.groupby(["channel", "channel"])', "Failure", "distinct grouping columns"),
    ("True", 'g = df.groupby("channel")["State"].agg("count")', "Failure", "Use .agg(set)"),
    ("True", 'x = set()\nx.update(["ON"])', "Failure", "Use simple variable assignments"),
    ("len(df) > 0", "\n".join("x = 1" for _ in range(130)), "Failure", "too many tokens"),
])
def test_custom_rejects_unsupported_code(expression, preparation, message, error):
    with pytest.raises(ValueError, match=re.escape(error)):
        criteria.validate_criterion(custom_rule(expression, preparation=preparation, message=message))


def test_custom_errors_do_not_stop_other_criteria(tmp_path, monkeypatch):
    active = dataset(tmp_path, '% Time,Power_1\n0,OFF\n0.01,ON\n')
    rules = (
        STARTER.criteria[0],
        custom_rule('df["Missing"].count() > 0', name="Missing column"),
        custom_rule('df["Power_1"] == "ON"', name="Unreduced mask"),
        custom_rule('df["Power_1"].iloc[10] == "ON"', name="Bad row"),
        custom_rule('False', preparation='states = df["Power_1"]', message="{states}", name="Non-scalar message"),
        custom_rule('pd.to_numeric(df["Power_1"], errors="coerce").isna().all()', name="Convert text"),
        custom_rule('1', name="Integer"),
        custom_rule('len(df) == 2', name="Data row count"),
    )
    suite = replace(STARTER, criteria=rules)
    run = verify(active, suite)
    assert [result.status for result in run.results] == [
        PASS, BLOCKED, BLOCKED, BLOCKED, BLOCKED, PASS, BLOCKED, PASS,
    ]
    assert "Missing columns" in run.results[1].observed
    assert "Reduce a Series" in run.results[2].observed
    assert "Boolean expression, line 1" in run.results[3].observed
    assert "scalar value" in run.results[4].observed
    monkeypatch.setattr(criteria, "CUSTOM_RUNTIME_SECONDS", 0)
    limited = verify(active, suite)
    assert limited.results[0].status == PASS
    assert limited.results[2].status == BLOCKED and "time limit" in limited.results[2].observed


def test_custom_empty_csv_and_plain_report_escape(tmp_path):
    active = dataset(tmp_path, "% Time,Power_1\n")
    run = verify(active, replace(STARTER, criteria=(
        custom_rule('df["Power_1"].count() > 0', message="<strong>No readings</strong>"),
    )))
    assert run.rows == 0 and run.status == FAIL
    html = render_report(run)
    assert "&lt;strong&gt;No readings&lt;/strong&gt;" in html
    assert "<strong>No readings</strong>" not in html


def test_custom_preparation_previews_full_source_and_partial_output(tmp_path, monkeypatch):
    source = dataset(
        tmp_path, "Seconds,Channel,Reading\n" + "".join(
            f"{i / 100},a,{i if i else ''}\n" for i in range(25)
        ), ["Seconds"], seconds_range=(0, 0.1),
    )
    preparation = (
        'readings = df["Reading"]\n'
        'states = readings.unique()\n'
        'groups = df.groupby("Channel")["Reading"].agg(set)\n'
        'count = len(df)\n'
        'empty = set()'
    )
    automatic = criteria.run_preparation(source, preparation, chunk_rows=4)
    assert automatic.error is None
    assert "readings = [0 = <missing>, 1 = 1.0" in automatic.output
    assert "… (+5 more)] (Series · 25 rows)" in automatic.output
    assert "states = [<missing>, 1.0" in automatic.output
    assert "groups = [a = {" in automatic.output
    assert "Series · 1 group)" in automatic.output
    assert "count = 25 (int)" in automatic.output
    assert "empty = set() (set · 0 values)" in automatic.output
    grouped = criteria.run_preparation(source, preparation + '\nshifted = groups.shift()\nunique = groups.unique()')
    assert grouped.error is None
    assert "shifted = [a = <missing>]" in grouped.output
    assert "unique = [{" in grouped.output and "(ndarray · 1 values)" in grouped.output

    printed = criteria.run_preparation(
        source, preparation + '\nprint("Rows:", count)\nprint("First reading:", readings.iloc[0])\n'
        'bad = readings.iloc[99]\nprint("Unreachable")',
    )
    assert printed.output == "Rows: 25\nFirst reading: <missing>"
    assert "Preparation code, line 8" in printed.error
    failure = criteria.run_preparation(source, preparation + "\nbad = readings.iloc[99]")
    assert failure.output == automatic.output
    assert "Preparation code, line 6" in failure.error

    monkeypatch.setattr(criteria, "CUSTOM_RUNTIME_SECONDS", 0)
    assert "time limit" in criteria.run_preparation(source, preparation).error


@pytest.mark.parametrize(("preparation", "error"), [
    ('if False:\n    print(f"{df.to_csv()}")', ".to_csv() is unsupported"),
    ('print(f"{1:.16f}")', "precision from 0 to 15"),
    ('print(f"{1:1000000f}")', "precision from 0 to 15"),
    ('print(f"{1:{len(df)}f}")', "precision from 0 to 15"),
    ('print(f"{True:.3f}")', "requires a single number"),
    ('if False:\n    x = 1\nprint(f"{x}")', "Preparation code, line 3 · 'x' was not assigned"),
    ('print("x", file="sample.log")', "positional arguments only"),
    ('print(pd.read_csv("sample.csv"))', ".read_csv() is unsupported"),
    ('print(df["Absent"])', "Missing columns · Absent"),
    ("print(never_assigned)", "Unknown name 'never_assigned'"),
])
def test_custom_preparation_uses_restricted_syntax(tmp_path, preparation, error):
    source = dataset(tmp_path, "Seconds\n0\n", ["Seconds"])
    result = criteria.run_preparation(source, preparation)
    assert result.output == "" and error in result.error


def test_custom_preparation_removes_print_statements_and_preserves_code():
    source = (
        '# Keep the setup\r\nstate = "é"; print(state)\r\n'
        'print(\r\n    "Ignore this multiline print", state\r\n); active = True  # Keep this\r\n'
        'print("Last"); print("More")  # Keep this too\r\n'
    )
    assert strip_debug_prints(source) == (
        '# Keep the setup\r\nstate = "é"; \r\n'
        'active = True  # Keep this\r\n  # Keep this too\r\n'
    )
    assert strip_debug_prints('print("Only");') == ""
    assert strip_debug_prints('value = "Keep print(1) in text"') == 'value = "Keep print(1) in text"'


def test_custom_editor_runs_preparation_before_assertion_and_keeps_it_private(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "% Time,Power_1\n0,OFF\n0.01,ON\n")
    original = criteria_editor.run_preparation
    runs = []

    def record(*args, **kwargs):
        runs.append(args[0].version)
        return original(*args, **kwargs)

    monkeypatch.setattr(criteria_editor, "run_preparation", record)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("custom").run()

    assignments = '# Keep this comment\nstates = df["Power_1"].unique()\n'
    debug_line = 'print("Private debug", states)\n'
    code = assignments + debug_line
    widget(app, "text_area", "Preparation code").set_value(code).run()
    assert not runs and not app.download_button
    widget(app, "button", "Run preparation").click().run()
    assert len(runs) == 1 and any(item.value.startswith("Private debug ['OFF', 'ON']") for item in app.code)
    assert not app.download_button

    widget(app, "text_area", "Boolean expression").set_value("len(states) == 2").run()
    assert len(runs) == 1 and any(item.value.startswith("Private debug ['OFF', 'ON']") for item in app.code)
    widget(app, "text_area", "Preparation code").set_value(code + "# Edited").run()
    assert not any(item.value.startswith("Private debug ['OFF', 'ON']") for item in app.code)
    widget(app, "button", "Run preparation").click().run()
    other_source = dataset(tmp_path, "% Time,Power_1\n1,ON\n2,OFF\n", name="other.csv")
    app.session_state["dataset"] = other_source
    app.run()
    assert len(runs) == 2 and not any(item.value.startswith("Private debug ['OFF', 'ON']") for item in app.code)

    widget(app, "text_area", "Failure message").set_value("Expected two states.")
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)
    assert any(item.value.startswith("Private debug ['ON', 'OFF']") for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value('states[9] == "ON"')
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == BLOCKED for item in app.info)
    assert any("Boolean expression, line 1" in item.value for item in app.text)
    assert any(item.value.startswith("Private debug ['ON', 'OFF']") for item in app.code)
    widget(app, "text_area", "Boolean expression").set_value("len(states) == 2")
    widget(app, "text_input", "Criterion name").set_value("User-defined")
    widget(app, "button", "Add to suite").click().run()
    assert any("Debug print()" in item.proto.body for item in app.get("toast"))
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Debugged checks")
    widget(app, "button", "Save new suite").click().run()
    saved, = SuiteStore().list()
    assert saved.criteria[-1].options["preparation"] == assignments + "\n# Edited"
    run = verify(other_source, saved)
    assert run.results[-1].status == PASS and "Private debug" not in render_report(run)
    assert len(runs) == 2 and not app.exception


def test_custom_editor_testing_and_save_reopen(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    source = dataset(tmp_path, "% Time,Power_1\n0,OFF\n0.01,ON\n")
    original_load = criteria._custom_dataframe
    scans = []

    def record(*args, **kwargs):
        scans.append(1)
        return original_load(*args, **kwargs)

    monkeypatch.setattr(criteria, "_custom_dataframe", record)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "selectbox", "Criterion template").select("custom").run()
    assert "Seconds elapsed" in widget(app, "selectbox", "Find a CSV column").options
    widget(app, "selectbox", "Find a CSV column").select("Power_1").run()
    assert any(item.value == 'df["Power_1"]' for item in app.code)
    widget(app, "text_area", "Preparation code").set_value(
        'on_rows = (df["Power_1"] == "ON").sum()\n'
        'if on_rows > 0:\n'
        '    print(f"ON rows: {on_rows}")\n'
        'else:\n'
        '    print("No ON rows")\n'
        'states = df["Power_1"].unique()'
    )
    widget(app, "text_area", "Boolean expression").set_value("on_rows == 2")
    widget(app, "text_area", "Failure message").set_value("Only {on_rows} rows match. Found {states}.").run()
    assert scans == []
    widget(app, "button", "Test criterion").click().run()
    assert scans == [1] and any(item.value == "Only 1 rows match. Found ['OFF', 'ON']." for item in app.text)
    assert any(item.value == "ON rows: 1" for item in app.code)
    assert not app.download_button
    widget(app, "text_input", "Criterion name").set_value("User-defined")
    widget(app, "button", "Add to suite").click().run()
    widget(app, "button", "Save as new suite").click().run()
    widget(app, "text_input", "Shared suite name").set_value("Custom checks")
    widget(app, "button", "Save new suite").click().run()
    saved, = SuiteStore().list()
    assert saved.criteria[-1].options["failure_message"] == "Only {on_rows} rows match. Found {states}."
    assert "if on_rows > 0:\n    pass\nelse:\n    pass" in saved.criteria[-1].options["preparation"]
    assert scans == [1]
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].iloc[-1] == FAIL
    assert app.download_button
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "selectbox", "Suite").select(saved.id).run()
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "criteria_selection"] = 2
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget(app, "button", "Edit selected criterion").click().run()
    assert widget(app, "text_area", "Preparation code").value == saved.criteria[-1].options["preparation"]
    assert widget(app, "text_area", "Boolean expression").value == "on_rows == 2"
    widget(app, "text_area", "Boolean expression").set_value("on_rows == 1")
    widget(app, "button", "Test criterion").click().run()
    assert any(item.value == PASS for item in app.success)
    assert len(scans) == 3
    assert not any(item.label == "Debug output" for item in app.get("expander"))
    widget(app, "button", "Apply changes").click().run()
    widget(app, "button", "Run verification").click().run()
    assert app.dataframe[0].value["Result"].iloc[-1] == PASS
    assert not app.exception


def test_empty_suite_lifecycle_and_deletion_password(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    password = tmp_path / "criteria_password.txt"
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    password.write_bytes(b"first-secret\r\n")
    source = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()

    def click(label):
        widget(app, "button", label).click().run()
        assert not app.exception

    click("New suite")
    assert widget(app, "button", "Run verification").disabled
    assert widget(app, "button", "Edit selected criterion").disabled
    assert widget(app, "button", "Delete selected criterion").disabled
    click("Save suite")
    widget(app, "text_input", "Shared suite name").set_value("Empty")
    click("Save new suite")
    saved, = SuiteStore().list()
    assert saved.criteria == ()

    click("Add criterion")
    widget(app, "text_input", "Criterion name").set_value("Sampling interval")
    click("Add to suite")
    assert len(SuiteStore().list()[0].criteria) == 1
    click("Run verification")
    assert app.download_button
    click("Delete selected criterion")
    assert widget(app, "text_input", "Deletion password")
    widget(app, "text_input", "Deletion password").set_value("wrong")
    click("Confirm removal")
    assert any("Incorrect deletion password" in item.value for item in app.error)
    assert not widget(app, "button", "Run verification").disabled
    assert len(SuiteStore().list()[0].criteria) == 1
    # Recheck the current password at confirmation, not the one when the
    # dialog opened. A failed confirmation must not change the database.
    password.write_text("second-secret", encoding="ascii")
    widget(app, "text_input", "Deletion password").set_value("first-secret")
    click("Confirm removal")
    assert any("Incorrect deletion password" in item.value for item in app.error)
    assert len(SuiteStore().list()[0].criteria) == 1
    widget(app, "text_input", "Deletion password").set_value("second-secret")
    click("Confirm removal")
    assert SuiteStore().list()[0].criteria == ()
    assert widget(app, "button", "Run verification").disabled
    assert app.download_button
    assert any("Previous verification" in item.value for item in app.subheader)
    # No second password or suite save is required.
    assert all(item.label != "Deletion password" for item in app.text_input)

    click("Delete suite")
    widget(app, "text_input", "Deletion password").set_value("wrong")
    click("Confirm deletion")
    assert any("Incorrect deletion password" in item.value for item in app.error)
    assert SuiteStore().list()
    click("Cancel")
    click("Delete suite")
    password.unlink()
    click("Confirm deletion")
    assert SuiteStore().list()
    assert any("protection changed" in item.value for item in app.error)
    click("Confirm deletion")
    assert SuiteStore().list() == []
    assert "Timing and power" in widget(app, "selectbox", "Suite").options

    # A password configured while an unprotected dialog is open must be
    # required before the deletion can proceed.
    click("Save as new suite")
    widget(app, "text_input", "Shared suite name").set_value("Second")
    click("Save new suite")
    click("Delete suite")
    password.write_text("third-secret", encoding="ascii")
    click("Confirm deletion")
    assert SuiteStore().list()
    widget(app, "text_input", "Deletion password").set_value("third-secret")
    click("Confirm deletion")
    assert not SuiteStore().list()


def test_add_to_named_suite_persists_without_saving_other_draft_edits(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    store = SuiteStore()
    original = store.save("Shared", STARTER.criteria)
    source = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "selectbox", "Suite").select(original.id).run()

    # Simulate a draft created by an older app version, before edits autosaved.
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "draft"] = replace(
        original, criteria=(replace(original.criteria[0], name="Draft rename"), *original.criteria[1:]))
    app.run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "text_input", "Criterion name").set_value("New check")
    widget(app, "button", "Add to suite").click().run()
    assert not app.exception
    saved, = store.list()
    assert saved.revision == original.revision + 1
    assert saved.criteria[:-1] == original.criteria
    assert saved.criteria[-1].name == "New check"
    assert app.dataframe[0].value["Criterion"].tolist()[0] == "Draft rename"

    other = AppTest.from_file(str(PAGE))
    other.session_state["dataset"] = source
    other.run()
    widget(other, "selectbox", "Suite").select(original.id).run()
    assert other.dataframe[0].value["Criterion"].tolist() == [rule.name for rule in saved.criteria]
    widget(app, "button", "Save suite").click().run()
    widget(app, "button", "Save changes").click().run()
    revised, = store.list()
    assert revised.revision == saved.revision + 1
    assert revised.criteria[0].name == "Draft rename"
    assert revised.criteria[-1].name == "New check"


def test_add_to_named_suite_handles_write_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    store = SuiteStore()
    original = store.save("Shared", STARTER.criteria)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()
    widget(app, "selectbox", "Suite").select(original.id).run()
    widget(app, "button", "Add criterion").click().run()
    widget(app, "text_input", "Criterion name").set_value("New check")

    def reject(*args, **kwargs):
        raise SuiteError("This suite changed. Reload the saved suite before updating it.")

    with monkeypatch.context() as m:
        m.setattr(SuiteStore, "save", reject)
        widget(app, "button", "Add to suite").click().run()
        assert any("This suite changed" in error.value for error in app.error)
        assert widget(app, "text_input", "Criterion name").value == "New check"
        assert store.list() == [original]
    widget(app, "button", "Add to suite").click().run()
    assert store.list()[0].criteria[-1].name == "New check"


def test_saved_deletion_tracks_origin_and_preserves_other_session(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    password = tmp_path / "criteria_password.txt"
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    password.write_text("test-secret", encoding="ascii")
    store = SuiteStore()
    saved = store.save("Shared", STARTER.criteria)
    source = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = source
    app.run()
    widget(app, "selectbox", "Suite").select(saved.id).run()

    def click(label):
        widget(app, "button", label).click().run()
        assert not app.exception

    click("Edit selected criterion")
    widget(app, "text_input", "Criterion name").set_value("Renamed")
    click("Apply changes")
    assert all(item.label != "Deletion password" for item in app.text_input)
    updated, = store.list()
    assert updated.revision == saved.revision + 1
    assert updated.criteria[0].name == "Renamed"
    with pytest.raises(SuiteError, match="changed"):
        store.delete(saved)
    updated = store.save("Shared", updated.criteria, previous=updated)
    click("Delete suite")
    assert any("Revision 3 is available" in item.value for item in app.warning)
    assert not any(item.label == "Confirm deletion" for item in app.button)
    click("Reload saved suite")
    click("Delete selected criterion")
    widget(app, "text_input", "Deletion password").set_value("test-secret")
    click("Confirm removal")
    removed, = store.list()
    assert removed.revision == updated.revision + 1
    assert removed.criteria == updated.criteria[1:]
    click("Add criterion")
    widget(app, "text_input", "Criterion name").set_value("Sampling interval")
    click("Add to suite")
    latest, = store.list()
    assert latest.revision == removed.revision + 1
    assert latest.criteria[:-1] == removed.criteria
    updated = latest
    # A second session sees both the deletion and the addition.
    other = AppTest.from_file(str(PAGE))
    other.session_state["dataset"] = source
    other.run()
    widget(other, "selectbox", "Suite").select(updated.id).run()
    assert other.dataframe[0].value["Criterion"].tolist() == [rule.name for rule in updated.criteria]
    # Deleting from another session must not discard the local copy.
    store.delete(updated)
    app.run()
    assert not app.exception
    assert "deleted" in widget(app, "selectbox", "Suite").options[-1]
    assert len(app.dataframe[0].value) == 2
    click("Save as new suite")
    widget(app, "text_input", "Shared suite name").set_value("Recovered")
    click("Save new suite")
    assert store.list()[0].name == "Recovered"


def test_deletion_password_configuration_and_empty_payload(tmp_path, monkeypatch):
    password = tmp_path / "criteria_password.txt"
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    for contents in (None, b"", b"  \r\n", b"two\nlines", b"\xff"):
        if contents is not None:
            password.write_bytes(contents)
        assert criteria_store.deletion_password() is None
        criteria_store.authorize_deletion("", False)
    password.unlink()
    password.mkdir()  # An unreadable password path also permits confirmation alone.
    criteria_store.authorize_deletion("", False)
    store = SuiteStore(tmp_path / "suites.sqlite3")
    empty = store.save("Empty", ())
    store.save("Existing", STARTER.criteria)
    assert empty in store.list()
    with pytest.raises(ValueError, match="Enable at least one"):
        verify(None, empty)
    with pytest.raises(SuiteError, match="built-in"):
        store.delete(STARTER)
    with store.connect(write=True) as db:
        db.execute("UPDATE suites SET criteria = '{}' WHERE id = ?", (empty.id,))
    with pytest.raises(SuiteError, match="invalid definition"):
        store.list()


def test_published_criterion_removal_from_edit_dialog_requires_password(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    password = tmp_path / "criteria_password.txt"
    password.write_text("test-secret", encoding="ascii")
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()

    def click(label):
        widget(app, "button", label).click().run()
        assert not app.exception

    click("Edit selected criterion")
    click("Remove criterion")
    assert widget(app, "text_input", "Deletion password")
    click("Confirm removal")
    assert any("Incorrect deletion password" in item.value for item in app.error)
    assert len(app.dataframe[0].value) == len(STARTER.criteria)
    click("Keep criterion")
    click("Remove criterion")
    assert widget(app, "text_input", "Deletion password").value == ""
    widget(app, "text_input", "Deletion password").set_value("test-secret")
    click("Confirm removal")
    assert len(app.dataframe[0].value) == len(STARTER.criteria) - 1


@pytest.mark.parametrize("deleting", [False, True])
def test_named_criterion_change_conflict_retains_editor(tmp_path, monkeypatch, deleting):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    password = tmp_path / "criteria_password.txt"
    password.write_text("test-secret", encoding="ascii")
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    store = SuiteStore()
    original = store.save("Shared", STARTER.criteria)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()
    widget(app, "selectbox", "Suite").select(original.id).run()
    if deleting:
        widget(app, "button", "Delete selected criterion").click().run()
        widget(app, "text_input", "Deletion password").set_value("test-secret")
        action = "Confirm removal"
    else:
        widget(app, "button", "Edit selected criterion").click().run()
        widget(app, "text_input", "Criterion name").set_value("My rename")
        action = "Apply changes"

    newer = store.save("Shared", (*original.criteria, replace(original.criteria[0], name="Other change")),
                       previous=original)
    widget(app, "button", action).click().run()
    assert not app.exception
    assert any("This suite changed" in error.value for error in app.error)
    assert store.list() == [newer]
    assert app.dataframe[0].value["Criterion"].tolist() == [rule.name for rule in original.criteria]
    if not deleting:
        assert widget(app, "text_input", "Criterion name").value == "My rename"


def test_named_criterion_edit_and_delete_preserve_unrelated_legacy_drafts(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    password = tmp_path / "criteria_password.txt"
    password.write_text("test-secret", encoding="ascii")
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    store = SuiteStore()
    original = store.save("Shared", (*STARTER.criteria, replace(STARTER.criteria[0], name="Third")))
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()
    widget(app, "selectbox", "Suite").select(original.id).run()
    scope = "legacy:" + PAGE.stem + ":"
    app.session_state[scope + "draft"] = replace(
        original, criteria=(original.criteria[0], replace(original.criteria[1], name="Private edit"),
                            original.criteria[2]))
    app.run()

    widget(app, "button", "Edit selected criterion").click().run()
    widget(app, "text_input", "Criterion name").set_value("Published rename")
    widget(app, "button", "Apply changes").click().run()
    updated, = store.list()
    assert updated.revision == original.revision + 1
    assert updated.criteria[0].name == "Published rename"
    assert updated.criteria[1:] == original.criteria[1:]
    assert app.dataframe[0].value["Criterion"].tolist() == ["Published rename", "Private edit", "Third"]

    widget(app, "button", "Delete selected criterion").click().run()
    widget(app, "text_input", "Deletion password").set_value("test-secret")
    widget(app, "button", "Confirm removal").click().run()
    removed, = store.list()
    assert removed.revision == updated.revision + 1
    assert removed.criteria == original.criteria[1:]
    assert app.dataframe[0].value["Criterion"].tolist() == ["Private edit", "Third"]
    assert app.session_state[scope + "criterion_origins"] == (0, 1)

    # Edit the shifted second row: this must not replace the wrong saved row.
    app.session_state[scope + "criteria_selection"] = 1
    app.session_state[scope + "criteria_table_revision"] += 1
    app.run()
    widget(app, "button", "Edit selected criterion").click().run()
    widget(app, "text_input", "Criterion name").set_value("Shifted edit")
    widget(app, "button", "Apply changes").click().run()
    final, = store.list()
    assert final.criteria[0] == original.criteria[1]
    assert final.criteria[1].name == "Shifted edit"
    assert app.dataframe[0].value["Criterion"].tolist() == ["Private edit", "Shifted edit"]
    assert not app.exception


def test_edit_and_remove_from_named_editor_retry_write_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(criteria_store, "STORE_PATH", tmp_path / "suites.sqlite3")
    password = tmp_path / "criteria_password.txt"
    password.write_text("test-secret", encoding="ascii")
    monkeypatch.setattr(criteria_store, "PASSWORD_PATH", password)
    store = SuiteStore()
    original = store.save("Shared", STARTER.criteria)
    app = AppTest.from_file(str(PAGE))
    app.session_state["dataset"] = dataset(tmp_path, "% Time,Seconds\n0,0\n0.01,1\n", ["Seconds"])
    app.run()
    widget(app, "selectbox", "Suite").select(original.id).run()

    def reject(*args, **kwargs):
        raise SuiteError("Unable to access the shared suite store.")

    widget(app, "button", "Edit selected criterion").click().run()
    widget(app, "button", "Apply changes").click().run()
    assert store.list() == [original]  # no-op must not advance the revision

    widget(app, "button", "Edit selected criterion").click().run()
    widget(app, "text_input", "Criterion name").set_value("Renamed")
    with monkeypatch.context() as m:
        m.setattr(SuiteStore, "save", reject)
        widget(app, "button", "Apply changes").click().run()
        assert any("Unable to access" in error.value for error in app.error)
        assert widget(app, "text_input", "Criterion name").value == "Renamed"
        assert store.list() == [original]
    widget(app, "button", "Apply changes").click().run()
    edited, = store.list()
    assert edited.revision == original.revision + 1
    assert edited.criteria[0].name == "Renamed"

    widget(app, "button", "Edit selected criterion").click().run()
    widget(app, "button", "Remove criterion").click().run()
    widget(app, "text_input", "Deletion password").set_value("test-secret")
    with monkeypatch.context() as m:
        m.setattr(SuiteStore, "save", reject)
        widget(app, "button", "Confirm removal").click().run()
        assert any("Unable to access" in error.value for error in app.error)
        assert store.list() == [edited]
        assert app.dataframe[0].value["Criterion"].tolist()[0] == "Renamed"
    widget(app, "text_input", "Deletion password").set_value("test-secret")
    widget(app, "button", "Confirm removal").click().run()
    removed, = store.list()
    assert removed.revision == edited.revision + 1
    assert removed.criteria == edited.criteria[1:]
    assert all(item.label != "Deletion password" for item in app.text_input)
    assert not app.exception
