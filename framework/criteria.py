"""Bounded, source-order verification of a retained CSV."""
from collections import deque
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, localcontext
from operator import eq, gt, lt
import re
from threading import Lock
from time import monotonic
from typing import ClassVar

import numpy as np
import pandas as pd
import psutil

from framework.admin_runtime import check_cancelled
from framework.config import ELAPSED_COLUMN, MAX_FRAME_MB, MAX_PREVIEW, MAX_PROCESS_MB
from framework.criteria_expression import (ExpressionError, Interpreter, PreparationPreview, format_debug_output,
                                           preview_preparation)
from framework.data import (Dataset, INGEST_LOCK, _read_csv_chunks, inspect_source, numeric_elapsed_seconds,
                            rounded_milliseconds, trim_text_values)

PASS = "Pass"
FAIL = "Fail"
BLOCKED = "Cannot evaluate"
EVIDENCE_LIMIT = 20
MAX_RULES = 50
DECIMAL_PATTERN = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
# Enough for the difference or product of any two supported decimal readings.
DECIMAL_PRECISION = 5200


def decimal_value(raw) -> Decimal | None:
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not DECIMAL_PATTERN.fullmatch(text):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    # Bound arithmetic on malformed exponents while preserving CSV measurement precision.
    if value.is_finite():
        parts = value.as_tuple()
        if len(parts.digits) <= 256 and abs(parts.exponent) <= 1000:
            return value
    return None


def display(value) -> str:
    if value is None or value == "":
        return "Blank"
    text = str(value)
    return text if len(text) <= 160 else text[:157] + "..."


def milliseconds(value: Decimal) -> str:
    if value == 0:
        return "0"
    value = value.normalize()
    return format(value, "f") if -8 <= value.adjusted() <= 12 else str(value)


@dataclass(frozen=True)
class Parameter:
    key: str
    label: str
    kind: str
    default: str | bool | tuple | None
    default_if_missing: bool = False


@dataclass(frozen=True)
class Criterion:
    name: str
    kind: str
    options: dict
    enabled: bool = True


@dataclass(frozen=True)
class Suite:
    id: str
    revision: int
    name: str
    criteria: tuple[Criterion, ...]


@dataclass(frozen=True)
class Result:
    name: str
    expected: str
    status: str
    observed: str
    violations: int
    evidence: tuple[dict, ...]


@dataclass(frozen=True)
class Verification:
    filename: str
    suite: Suite
    timestamp: datetime
    rows: int | None
    results: tuple[Result, ...]
    draft: bool = False

    @property
    def status(self) -> str:
        statuses = {result.status for result in self.results}
        if FAIL in statuses:
            return FAIL
        if statuses == {PASS}:
            return PASS
        return BLOCKED


class Chunk:
    def __init__(self, frame: pd.DataFrame, offset: int):
        self.frame = frame
        self.offset = offset
        self.numbers = {}

    def numeric(self, column: str) -> pd.Series:
        if column not in self.numbers:
            self.numbers[column] = self.frame[column].map(decimal_value)
        return self.numbers[column]


class Evaluator:
    label: ClassVar[str]
    parameters: ClassVar[tuple[Parameter, ...]]

    def __init__(self, criterion: Criterion):
        self.criterion = criterion
        self.settings = criterion.options
        self.violations = 0
        self.evidence = []

    @property
    def columns(self):
        for parameter in self.parameters:
            value = self.settings[parameter.key]
            if parameter.kind == "column":
                yield value
            elif parameter.kind == "columns":
                yield from value

    @property
    def expected(self) -> str:
        raise NotImplementedError

    def consume(self, chunk: Chunk) -> None:
        raise NotImplementedError

    def issue(self, reason: str, **measurements) -> None:
        self.violations += 1
        if len(self.evidence) < EVIDENCE_LIMIT:
            self.evidence.append({"Issue": reason, **measurements})

    def result(self, observed: str, *, blocked=False) -> Result:
        status = BLOCKED if blocked else (FAIL if self.violations else PASS)
        return Result(self.criterion.name, self.expected, status, observed,
                      self.violations, tuple(self.evidence))

    def finish(self, rows: int) -> Result:
        raise NotImplementedError


TIME = Parameter("time", "Time column (seconds)", "column", "% Time")


class SamplingInterval(Evaluator):
    label = "Sampling interval"
    parameters = (TIME, Parameter("target", "Target interval (ms)", "decimal", "10"),
                  Parameter("tolerance", "Tolerance (%)", "decimal", "10"))

    def __init__(self, criterion):
        super().__init__(criterion)
        target = Decimal(self.settings["target"])
        tolerance = Decimal(self.settings["tolerance"])
        if target <= 0 or not 0 <= tolerance <= 100:
            raise ValueError("Enter a positive target and a tolerance from 0 to 100%.")
        margin = target * tolerance / 100
        self.lower, self.upper = target - margin, target + margin
        self.previous = None
        self.minimum = self.maximum = None

    @property
    def expected(self):
        return (f"Each {self.settings['time']} interval is positive and "
                f"{milliseconds(self.lower)}–{milliseconds(self.upper)} ms.")

    def consume(self, chunk):
        column = self.settings["time"]
        for row, (raw, value) in enumerate(zip(chunk.frame[column], chunk.numeric(column)),
                                           chunk.offset + 1):
            if self.previous is not None:
                earlier_raw, earlier = self.previous
                delta = (value - earlier) * 1000 if value is not None and earlier is not None else None
                if delta is not None:
                    self.minimum = delta if self.minimum is None else min(self.minimum, delta)
                    self.maximum = delta if self.maximum is None else max(self.maximum, delta)
                    if 0 < delta and self.lower <= delta <= self.upper:
                        self.previous = raw, value
                        continue
                reason = ("Missing or invalid timestamp" if delta is None else
                          "Duplicate timestamp" if delta == 0 else
                          "Backward timestamp" if delta < 0 else
                          "Interval outside limits")
                self.issue(reason, **{"Earlier row": row - 1, "Data row": row,
                                      "Earlier time (s)": display(earlier_raw), "Time (s)": display(raw),
                                      "Delta (ms)": milliseconds(delta) if delta is not None else ""})
            self.previous = raw, value

    def finish(self, rows):
        if rows < 2:
            self.issue("At least two data rows are required.")
        observed = f"{max(0, rows - 1):,} intervals checked"
        if self.minimum is not None:
            observed += f" · min {milliseconds(self.minimum)} ms · max {milliseconds(self.maximum)} ms"
        return self.result(observed)


class OrderedTransitions(Evaluator):
    label = "Ordered transitions"
    parameters = (
        TIME, Parameter("channels", "Channels in startup order", "columns",
                        ("Power_1", "Power_2", "Power_3", "Power_4")),
        Parameter("before", "Starting state", "text", "OFF"),
        Parameter("after", "Transition to state", "text", "ON"),
        Parameter("target", "Target delay (ms)", "decimal", "200"),
        Parameter("tolerance", "Tolerance (ms)", "decimal", "0"),
    )

    def __init__(self, criterion):
        super().__init__(criterion)
        self.channels = self.settings["channels"]
        self.before, self.after = (self.settings[key].casefold() for key in ("before", "after"))
        self.target, self.tolerance = (Decimal(self.settings[key]) for key in ("target", "tolerance"))
        if (len(self.channels) < 2 or self.settings["time"] in self.channels
                or self.before == self.after or self.target <= 0 or self.tolerance < 0):
            raise ValueError("Choose two or more distinct channels, two distinct states, a positive delay, and a nonnegative tolerance.")
        self.previous_states = {}
        self.previous_time = None
        self.pending = []
        self.cycle_valid = True
        self.completed = self.passed = 0
        self.last_completed = ()

    @property
    def expected(self):
        order = " → ".join(self.channels)
        delay = milliseconds(self.target)
        if self.tolerance:
            delay += f" ± {milliseconds(self.tolerance)}"
        return (f"{order} · {self.settings['before']} → {self.settings['after']} "
                f"edges {delay} ms apart · at least one complete startup.")

    def consume(self, chunk):
        column = self.settings["time"]
        times = chunk.numeric(column)
        events, invalid = {}, {}
        for channel in self.channels:
            states = chunk.frame[channel].str.strip().str.casefold()
            previous = states.shift(fill_value=self.previous_states.get(channel, ""))
            self.previous_states[channel] = states.iat[-1]
            for index in states.index[~states.isin((self.before, self.after))]:
                invalid.setdefault(index, []).append(f"{channel}={display(chunk.frame.at[index, channel])}")
            for index in states.index[states.eq(self.after) & previous.eq(self.before)]:
                events.setdefault(index, []).append(channel)

        for position, (index, value) in enumerate(times.items()):
            row = chunk.offset + position + 1
            if value is None or (self.previous_time is not None and value < self.previous_time):
                self.issue("Missing, invalid, or backward timestamp",
                           **{"Data row": row, "Observed": display(chunk.frame.at[index, column])})
            self.previous_time = value
            if index in invalid:
                self.issue("Unexpected channel state",
                           **{"Data row": row, "Observed": ", ".join(invalid[index])})
            if index in events:
                self.edge(row, value, events[index])

    def edge(self, row, time, channels):
        expected = self.channels[len(self.pending)]
        self.cycle_valid &= time is not None
        if channels != [expected]:
            self.issue("Simultaneous transitions" if len(channels) > 1 else "Out-of-order or repeated transition",
                       **{"Data row": row, "Expected": expected, "Observed": ", ".join(channels),
                          "Earlier row": self.pending[-1][0] if self.pending else ""})
            self.pending.clear()
            self.cycle_valid = time is not None
            if channels != [self.channels[0]]:
                return
        if self.pending:
            previous_row, previous_time = self.pending[-1]
            delta = (time - previous_time) * 1000 if time is not None and previous_time is not None else None
            if delta is None or delta <= 0 or abs(delta - self.target) > self.tolerance:
                self.issue("Transition delay outside limits",
                           **{"Earlier row": previous_row, "Data row": row, "Expected": expected,
                              "Observed": channels[0], "Delta (ms)": milliseconds(delta) if delta is not None else ""})
                self.cycle_valid = False
        self.pending.append((row, time))
        if len(self.pending) == len(self.channels):
            self.completed += 1
            self.passed += int(self.cycle_valid)
            self.last_completed = tuple(row for row, _ in self.pending)
            self.pending.clear()
            self.cycle_valid = True

    def finish(self, rows):
        if self.pending:
            self.issue("Incomplete startup",
                       **{"Data row": self.pending[-1][0], "Expected": self.channels[len(self.pending)]})
        if self.completed == 0 and self.violations == 0:
            self.issue("No complete startup was observed.")
        observed = f"{self.completed:,} complete · {self.passed:,} with matching delays"
        if self.last_completed:
            observed += f" · Last complete startup at data rows {', '.join(map(str, self.last_completed))}"
        return self.result(observed)


TRIGGER_CONDITIONS = {"eq": "Reaches value/state", "gt": "Crosses above", "lt": "Crosses below"}
RESPONSE_CONDITIONS = {"eq": "Reaches value/state", "gt": "Is above", "lt": "Is below"}
COMPARISONS = {"eq": eq, "gt": gt, "lt": lt}


class SignalCondition:
    def __init__(self, operator, value, label):
        number = decimal_value(value)
        if number is None and operator != "eq":
            raise ValueError(f"{label} must be a finite number for a threshold condition.")
        self.numeric = number is not None
        self.target = number if self.numeric else value.casefold()
        self.compare = COMPARISONS[operator]

    def readings(self, chunk, column):
        if self.numeric:
            return chunk.numeric(column)
        return chunk.frame[column].str.strip().str.casefold()

    def matches(self, reading):
        if reading is None or reading == "":
            return None
        return self.compare(reading, self.target)

    def matches_start(self, raw):
        reading = decimal_value(raw) if self.numeric else raw.strip().casefold()
        return self.matches(reading)


RESPONSE_TIMING_MODES = {"range": "Delay range", "specific": "Specific delay"}


def response_interval(options):
    """Resolve either timing mode to inclusive decimal bounds in milliseconds."""
    def delay(key, default, label):
        value = decimal_value(options.get(key, default))
        if value is None or value < 0:
            raise ValueError(f"{label} must be a finite nonnegative number.")
        return value

    mode = options.get("timing_mode", "range")
    if mode == "range":
        lower = delay("minimum_delay", "0", "Minimum delay")
        upper = delay("deadline", "200", "Maximum delay")
        if lower > upper:
            raise ValueError("Minimum delay must be less than or equal to maximum delay.")
        return lower, upper
    if mode != "specific":
        raise ValueError("Choose a supported response timing mode.")
    target = delay("expected_delay", "200", "Expected delay")
    tolerance = delay("delay_tolerance", "0", "Tolerance") if options.get("delay_tolerance") is not None else Decimal(0)
    if tolerance > target:
        raise ValueError("Tolerance must be less than or equal to expected delay.")
    return target - tolerance, target + tolerance


def format_response_interval(lower, upper):
    if lower == upper:
        return f"{milliseconds(lower)} ms exactly"
    return f"{milliseconds(lower)}–{milliseconds(upper)} ms, inclusive"


class TriggerResponse(Evaluator):
    label = "Trigger and response"
    parameters = (
        TIME,
        Parameter("trigger_channel", "Trigger channel", "column", ""),
        Parameter("trigger_condition", "Trigger condition", "choice", "eq"),
        Parameter("trigger_value", "Trigger value", "text", ""),
        Parameter("trigger_start", "Trigger starting value", "optional_text", None),
        Parameter("response_channel", "Response channel", "column", ""),
        Parameter("response_condition", "Response condition", "choice", "eq"),
        Parameter("response_value", "Response value", "text", ""),
        Parameter("response_start", "Response starting value", "optional_text", None),
        Parameter("timing_mode", "Timing mode", "choice", "range", default_if_missing=True),
        Parameter("minimum_delay", "Minimum delay (ms)", "decimal", "0", default_if_missing=True),
        Parameter("deadline", "Maximum delay (ms)", "decimal", "200", default_if_missing=True),
        Parameter("expected_delay", "Expected delay (ms)", "decimal", "200", default_if_missing=True),
        Parameter("delay_tolerance", "Tolerance (± ms)", "optional_decimal", None),
    )

    def __init__(self, criterion):
        super().__init__(criterion)
        options = self.settings
        if len(set(self.columns)) != 3:
            raise ValueError("Choose two distinct channels and a separate time column.")
        if (options["trigger_condition"] not in TRIGGER_CONDITIONS
                or options["response_condition"] not in RESPONSE_CONDITIONS):
            raise ValueError("Choose a supported trigger and response condition.")
        self.trigger = SignalCondition(options["trigger_condition"], options["trigger_value"], "Trigger value")
        self.response = SignalCondition(options["response_condition"], options["response_value"], "Response value")
        self.lower_ms, self.upper_ms = response_interval(options)
        self.earliest = self.lower_ms / 1000
        self.window = self.upper_ms / 1000
        self.trigger_start = options.get("trigger_start")
        self.response_start = options.get("response_start")
        self.response_start_check = (SignalCondition("eq", self.response_start, "Response starting value")
                                     if self.response_start is not None else None)
        self.previous_trigger = None
        self.last_time = None
        # Keep only triggers whose deadlines are still open, in timestamp order.
        self.pending = deque()
        # Retain only displayed failures to fill in the first late response, if one arrives.
        self.expired_evidence = []
        self.incorrect_starts = self.early = 0
        self.triggers = self.passed = 0
        self.minimum = self.maximum = self.last_match = None

    @property
    def timing_description(self):
        mode = RESPONSE_TIMING_MODES[self.settings.get("timing_mode", "range")]
        return f"{mode} · {format_response_interval(self.lower_ms, self.upper_ms)}"

    @property
    def response_description(self):
        condition = {"eq": "equals", "gt": "is above", "lt": "is below"}[self.settings["response_condition"]]
        return f"{self.settings['response_channel']} {condition} {self.settings['response_value']}"

    @property
    def expected(self):
        options = self.settings
        trigger = {"eq": "reaches", "gt": "crosses above", "lt": "crosses below"}[options["trigger_condition"]]
        description = (f"When {options['trigger_channel']} {trigger} {options['trigger_value']}, "
                       f"{self.response_description}. {self.timing_description}.")
        if self.trigger_start is not None:
            description += f" First data row requires {options['trigger_channel']} = {self.trigger_start}."
        if self.response_start is not None:
            description += f" Each trigger row requires {options['response_channel']} = {self.response_start}."
        return description

    def check_trigger_start(self, column, raw):
        condition = SignalCondition("eq", self.trigger_start, "Trigger starting value")
        if not condition.matches_start(raw):
            self.issue("Incorrect starting value", **{
                "Data row": 1, "Channel": column, "Expected": self.trigger_start, "Observed": display(raw),
            })

    def consume(self, chunk):
        time_column = self.settings["time"]
        trigger_column = self.settings["trigger_channel"]
        response_column = self.settings["response_channel"]
        if chunk.offset == 0 and self.trigger_start is not None:
            self.check_trigger_start(trigger_column, chunk.frame[trigger_column].iat[0])
        rows = zip(chunk.numeric(time_column), self.trigger.readings(chunk, trigger_column),
                   self.response.readings(chunk, response_column), strict=True)
        raw_responses = chunk.frame[response_column]
        for position, (time, trigger_value, response_value) in enumerate(rows):
            row = chunk.offset + position + 1
            trigger = self.trigger.matches(trigger_value)
            response = self.response.matches(response_value)
            entered = self.previous_trigger is False and trigger is True
            self.previous_trigger = trigger
            for column, match in ((trigger_column, trigger), (response_column, response)):
                if match is None:
                    self.issue("Missing or invalid channel reading", **{
                        "Data row": row, "Channel": column, "Observed": display(chunk.frame[column].iat[position]),
                    })
            if time is None or (self.last_time is not None and time < self.last_time):
                self.issue("Missing, invalid, or backward timestamp", **{
                    "Data row": row, "Observed": display(chunk.frame[time_column].iat[position]),
                })
                continue
            self.last_time = time
            if self.pending:
                cutoff = time - self.window
                if self.pending[0][1] < cutoff:
                    self.expire(cutoff)
            if entered:
                self.open_trigger(row, time, raw_responses.iat[position])
            if response and (self.pending or self.expired_evidence):
                self.record_response(time, row, raw_responses.iat[position])

    def open_trigger(self, row, time, raw_response):
        self.triggers += 1
        if self.response_start_check and not self.response_start_check.matches_start(raw_response):
            self.incorrect_starts += 1
            self.issue("Incorrect response starting value", **{
                "Trigger row": row, "Trigger time (s)": str(time), "Data row": row, "Elapsed (ms)": "0",
                "Channel": self.settings["response_channel"], "Expected": self.response_start,
                "Observed": display(raw_response),
            })
        else:
            self.pending.append((row, time))

    def failure_details(self, trigger_row, trigger_time):
        return {
            "Trigger row": trigger_row, "Trigger time (s)": str(trigger_time),
            "Expected": f"{self.response_description} · {self.timing_description}",
        }

    def expire(self, cutoff):
        while self.pending and self.pending[0][1] < cutoff:
            trigger_row, trigger_time = self.pending.popleft()
            self.violations += 1
            if len(self.evidence) < EVIDENCE_LIMIT:
                example = {"Issue": "Missing response", **self.failure_details(trigger_row, trigger_time)}
                self.evidence.append(example)
                self.expired_evidence.append((example, trigger_time))

    @staticmethod
    def measured_response(trigger_time, time, row, raw_response):
        return {"Data row": row, "Time (s)": str(time),
                "Elapsed (ms)": milliseconds((time - trigger_time) * 1000), "Observed": display(raw_response)}

    def record_response(self, time, row, raw_response):
        for example, trigger_time in self.expired_evidence:
            example.update(self.measured_response(trigger_time, time, row, raw_response))
            example["Issue"] = "Response too late"
        self.expired_evidence.clear()
        # Later triggers see a shorter delay for this same reading.
        if self.earliest:
            cutoff = time - self.earliest
            while self.pending and self.pending[-1][1] > cutoff:
                trigger_row, trigger_time = self.pending.pop()
                self.early += 1
                self.violations += 1
                if len(self.evidence) < EVIDENCE_LIMIT:
                    self.evidence.append({
                        "Issue": "Response too early", **self.failure_details(trigger_row, trigger_time),
                        **self.measured_response(trigger_time, time, row, raw_response),
                    })
        if self.pending:
            self.record_matches(time, row)

    def record_matches(self, time, row):
        _, oldest_time = self.pending[0]
        newest_row, newest_time = self.pending[-1]
        shortest, longest = (time - newest_time) * 1000, (time - oldest_time) * 1000
        self.minimum = shortest if self.minimum is None else min(self.minimum, shortest)
        self.maximum = longest if self.maximum is None else max(self.maximum, longest)
        self.last_match = (newest_row, row)
        self.passed += len(self.pending)
        self.pending.clear()

    def finish(self, rows):
        if self.pending:
            while self.pending and len(self.evidence) < EVIDENCE_LIMIT:
                row, time = self.pending.popleft()
                self.issue("Missing response", **self.failure_details(row, time))
            self.violations += len(self.pending)
            self.pending.clear()
        if not self.triggers:
            self.issue("No trigger was observed.")
        missed = self.triggers - self.passed - self.incorrect_starts - self.early
        counts = [(self.triggers, "trigger"), (self.passed, "successful response"), (missed, "missed response")]
        if self.incorrect_starts:
            counts.append((self.incorrect_starts, "incorrect response starting value"))
        if self.early:
            counts.append((self.early, "early response"))
        observed = " · ".join(f"{count:,} {label}{'' if count == 1 else 's'}" for count, label in counts)
        if not self.triggers:
            observed += " · No trigger was observed."
        if self.last_match:
            if self.minimum == self.maximum:
                observed += f" · Successful delay {milliseconds(self.minimum)} ms"
            else:
                observed += f" · Successful delays {milliseconds(self.minimum)}–{milliseconds(self.maximum)} ms"
            observed += f" · Last match at data rows {self.last_match[0]} → {self.last_match[1]}"
        return self.result(observed)


class NumericRange(Evaluator):
    label = "Numeric range"
    parameters = (Parameter("column", "Numeric column", "column", ""),
                  Parameter("lower", "Minimum", "decimal", "0"),
                  Parameter("upper", "Maximum", "decimal", "100"),
                  Parameter("expected_lower", "Expected minimum", "optional_decimal", None),
                  Parameter("expected_upper", "Expected maximum", "optional_decimal", None))

    def __init__(self, criterion):
        super().__init__(criterion)
        self.lower, self.upper = (Decimal(self.settings[key]) for key in ("lower", "upper"))
        if self.lower > self.upper:
            raise ValueError("The minimum must be less than or equal to the maximum.")
        self.expected_bounds = None
        self.expected_matches = 0
        expected_lower = self.settings.get("expected_lower")
        expected_upper = self.settings.get("expected_upper")
        if expected_lower is not None or expected_upper is not None:
            if expected_lower is None or expected_upper is None:
                raise ValueError("Enter both expected range bounds.")
            low, high = Decimal(expected_lower), Decimal(expected_upper)
            if low > high:
                raise ValueError("The expected minimum must be less than or equal to the expected maximum.")
            if low < self.lower or high > self.upper:
                raise ValueError("The expected range must be within the allowed range.")
            self.expected_bounds = (low, high)

    @property
    def expected(self):
        condition = f"{self.settings['column']} is numeric and between {self.lower} and {self.upper}, inclusive."
        if self.expected_bounds is not None:
            low, high = self.expected_bounds
            condition += f" At least one value must be between {low} and {high}, inclusive."
        return condition

    def consume(self, chunk):
        column = self.settings["column"]
        numeric = chunk.numeric(column)
        fails = ~numeric.between(self.lower, self.upper)
        self.violations += int(fails.sum())
        for index in fails.index[fails][:max(0, EVIDENCE_LIMIT - len(self.evidence))]:
            self.evidence.append({"Issue": "Missing, invalid, or outside range",
                                  "Data row": chunk.offset + index + 1,
                                  "Observed": display(chunk.frame.at[index, column])})
        if self.expected_bounds is not None:
            self.expected_matches += int(numeric.between(*self.expected_bounds).sum())

    def finish(self, rows):
        observed = f"{rows:,} values checked" if rows else "The CSV has no data rows."
        if self.expected_bounds is not None:
            low, high = self.expected_bounds
            noun = "value" if self.expected_matches == 1 else "values"
            observed += f" · {self.expected_matches:,} {noun} within the expected range [{low}, {high}]"
            if self.expected_matches == 0:
                message = f"No values found within the expected range [{low}, {high}]."
                self.issue(message)
                observed += f" · {message}"
        return self.result(observed, blocked=rows == 0 and self.expected_bounds is None)


class AllowedValues(Evaluator):
    label = "Allowed values"
    parameters = (Parameter("column", "State column", "column", ""),
                  Parameter("values", "Allowed values, one per line", "lines", ("OFF", "ON")),
                  Parameter("expected_values", "Expected values", "allowed_subset", ()))

    def __init__(self, criterion):
        super().__init__(criterion)
        self.allowed = {value.casefold() for value in self.settings["values"]}
        self.expected_values = {value.casefold(): value for value in self.settings.get("expected_values", ())}
        if self.expected_values.keys() - self.allowed:
            raise ValueError("Each expected value must also be an allowed value.")
        self.missing = self.expected_values.copy()

    @property
    def expected(self):
        values = ", ".join(repr(value) for value in self.settings["values"])
        condition = f"Each reading in {self.settings['column']} is one of {values}."
        if self.expected_values:
            required = ", ".join(map(repr, self.expected_values.values()))
            condition += f" Each expected value must appear at least once ({required})."
        return condition

    def consume(self, chunk):
        column = self.settings["column"]
        readings = chunk.frame[column].str.strip().str.casefold()
        if self.missing:
            for value in readings[readings.isin(self.missing)].unique():
                del self.missing[value]
        fails = ~readings.isin(self.allowed)
        self.violations += int(fails.sum())
        for index in fails.index[fails][:max(0, EVIDENCE_LIMIT - len(self.evidence))]:
            self.evidence.append({"Issue": "Unexpected value", "Data row": chunk.offset + index + 1,
                                  "Observed": display(chunk.frame.at[index, column])})

    def finish(self, rows):
        observed = f"{rows:,} values checked" if rows else "The CSV has no data rows."
        if self.missing:
            for value in self.missing.values():
                self.issue("Missing expected value", Expected=value)
            missing = ", ".join(map(repr, self.missing.values()))
            observed += f" · Missing expected values · {missing}"
        return self.result(observed, blocked=rows == 0 and not self.expected_values)


COMBINATION_NULLS = {"", "null", "na", "nan", "n/a"}


def combination_value(raw) -> str | None:
    if isinstance(raw, str):
        value = raw.strip()
        if value.casefold() not in COMBINATION_NULLS:
            return value
    return None


def combination_rows(frame, columns):
    # Read the selected columns in criterion order, without copying the chunk.
    for readings in zip(*(frame[column] for column in columns)):
        yield tuple(map(combination_value, readings))


def format_combination(columns, values):
    return ", ".join(f"{column}={display(value)!r}" for column, value in zip(columns, values))


class AllowedCombinations(Evaluator):
    label = "Allowed combinations"
    parameters = (
        Parameter("columns", "Participating columns", "columns", ()),
        Parameter("combinations", "Approved combinations", "combinations", ()),
        Parameter("require_match", "Require at least one complete approved row", "boolean", True),
        Parameter("allow_switching", "Allow switching between approved combinations", "boolean", False),
    )

    def __init__(self, criterion):
        super().__init__(criterion)
        self.channels = self.settings["columns"]
        if len(self.channels) < 2:
            raise ValueError("Choose at least two participating columns.")
        self.approved = set(self.settings["combinations"])
        self.complete = self.matches = 0
        self.baseline = None
        self.baseline_row = None

    @property
    def expected(self):
        combinations = self.settings["combinations"]
        examples = " OR ".join(
            f"({format_combination(self.channels, values)})" for values in combinations[:EVIDENCE_LIMIT]
        )
        if len(combinations) > EVIDENCE_LIMIT:
            examples += f" OR {len(combinations) - EVIDENCE_LIMIT:,} more"
        condition = f"Each complete row must match an approved combination. {examples}."
        if not self.settings["allow_switching"]:
            condition += " The first approved row establishes the expected combination for the session."
        if self.settings["require_match"]:
            condition += " At least one complete approved row is required."
        else:
            condition += " A session with only incomplete rows is accepted."
        return condition + " Incomplete rows are skipped."

    def consume(self, chunk):
        for row, values in enumerate(combination_rows(chunk.frame, self.channels), chunk.offset + 1):
            if None in values:
                continue
            self.complete += 1
            if values not in self.approved:
                reason = "Unapproved combination"
            elif self.baseline is not None and values != self.baseline:
                reason = "Approved combination changed"
            else:
                self.matches += 1
                if not self.settings["allow_switching"] and self.baseline is None:
                    self.baseline, self.baseline_row = values, row
                continue
            # Construct evidence strings only for the first few failures.
            self.violations += 1
            if len(self.evidence) < EVIDENCE_LIMIT:
                expected = (format_combination(self.channels, self.baseline) if self.baseline is not None
                            else f"One of {len(self.approved):,} approved combinations")
                evidence = {"Issue": reason, "Data row": row,
                            "Observed": format_combination(self.channels, values), "Expected": expected}
                if self.baseline_row is not None:
                    evidence["Earlier row"] = self.baseline_row
                self.evidence.append(evidence)

    def finish(self, rows):
        incomplete = rows - self.complete
        complete_label = "row" if self.complete == 1 else "rows"
        incomplete_label = "row" if incomplete == 1 else "rows"
        match_label = "match" if self.matches == 1 else "matches"
        observed = (f"{self.complete:,} complete {complete_label} checked"
                    f" · {incomplete:,} incomplete {incomplete_label} skipped"
                    f" · {self.matches:,} successful {match_label}")
        if self.baseline is not None:
            observed += (f" · Baseline at data row {self.baseline_row:,} · "
                         f"{format_combination(self.channels, self.baseline)}")
        if self.settings["require_match"] and not self.matches:
            message = "No complete approved combination observed"
            self.issue(message)
            observed += f" · {message}"
        if not rows:
            observed += " · The CSV has no data rows."
        return self.result(observed, blocked=rows == 0 and not self.settings["require_match"])


def sequence_value(raw):
    if not isinstance(raw, str) or not (text := raw.strip()):
        return None
    number = decimal_value(text)
    return number if number is not None else text.casefold()


def sequence_step_text(step):
    column, values = step
    if len(values) == 1:
        return f"{column} = {values[0]!r}"
    return f"{column} in [{', '.join(map(repr, values))}]"


@dataclass
class SequenceProgress:
    steps: tuple
    accepted: tuple
    matched: int = 0
    missing: tuple[str, ...] = ()
    readings: list[str] = field(default_factory=list)

    def record(self, row, column, value):
        self.matched += 1
        reading = f"Step {self.matched}: {column}={display(value)!r} (row {row:,})"
        # Preserve the beginning and latest match even for long definitions.
        if len(self.readings) < EVIDENCE_LIMIT:
            self.readings.append(reading)
        else:
            self.readings[-1] = reading

    def evidence_text(self):
        if self.matched > len(self.readings):
            omitted = self.matched - len(self.readings)
            return " → ".join([*self.readings[:-1], f"… {omitted} omitted …", self.readings[-1]])
        return " → ".join(self.readings)


class ExpectedSequence(Evaluator):
    label = "Expected sequence"
    parameters = (Parameter("sequences", "Expected sequences", "sequences", ()),)

    def __init__(self, criterion):
        super().__init__(criterion)
        self.sequences = [SequenceProgress(steps, tuple(frozenset(map(sequence_value, values))
                                                         for _, values in steps))
                          for steps in self.settings["sequences"]]
        self.previous = {}
        self.winner = None

    @property
    def columns(self):
        # A missing column blocks only its alternative, so omit unusable branches.
        return tuple(dict.fromkeys(column for sequence in self.sequences if not sequence.missing
                                   for column, _ in sequence.steps))

    def select_available(self, columns):
        available = set(columns)
        for sequence in self.sequences:
            sequence.missing = tuple(dict.fromkeys(column for column, _ in sequence.steps
                                                   if column not in available))

    @property
    def expected(self):
        alternatives = " OR ".join(
            f"({' → '.join(map(sequence_step_text, sequence.steps))})" for sequence in self.sequences)
        return f"At least one ordered sequence of changes: {alternatives}."

    def consume(self, chunk):
        if self.winner is not None:
            return

        events = {}
        for column in self.columns:
            raw = chunk.frame[column]
            # Normalize distinct readings once per chunk. Consecutive blanks or
            # the first valid reading after a blank cannot generate an event.
            values = raw.map({value: sequence_value(value) for value in raw.unique()})
            previous = values.shift(fill_value=self.previous.get(column))
            self.previous[column] = values.iat[-1]
            events[column] = values[values.notna() & previous.notna() & values.ne(previous)]

        completed = []
        for index, sequence in enumerate(self.sequences):
            if sequence.missing:
                continue
            position = -1
            while sequence.matched < len(sequence.steps):
                column, _ = sequence.steps[sequence.matched]
                changes = events[column]
                # Each step consumes a strictly later event, including when the
                # same column appears twice or two columns change simultaneously.
                candidates = changes.iloc[changes.index.searchsorted(position, side="right"):]
                accepted = sequence.accepted[sequence.matched]
                match = next((row for row, value in candidates.items() if value in accepted), None)
                if match is None:
                    break
                position = match
                sequence.record(chunk.offset + position + 1, column, chunk.frame.at[position, column])
            if sequence.matched == len(sequence.steps):
                completed.append((position, index))
        if completed:
            # Choose the first completion in source order, regardless of chunk size.
            self.winner = min(completed)[1]

    def finish(self, rows):
        unavailable = [f"Sequence {index}: Missing columns · {', '.join(sequence.missing)}"
                       for index, sequence in enumerate(self.sequences, 1) if sequence.missing]
        if self.winner is not None:
            winner = self.sequences[self.winner]
            observed = [f"Sequence {self.winner + 1} matched ({winner.matched}/{len(winner.steps)} steps)"
                        f" · {winner.evidence_text()}", *unavailable]
            return self.result(" · ".join(observed))

        observed = []
        for index, sequence in enumerate(self.sequences, 1):
            if sequence.missing:
                continue
            next_step = sequence_step_text(sequence.steps[sequence.matched])
            prefix = (f"Sequence {index}: matched {sequence.matched}/{len(sequence.steps)} steps"
                      f" · Next expected step {sequence.matched + 1}: {next_step}")
            if sequence.readings:
                prefix += f" · {sequence.evidence_text()}"
            observed.append(prefix)
            if not unavailable:
                self.issue("Incomplete sequence", Sequence=index, Matched=sequence.matched,
                           Expected=next_step, Observed=sequence.evidence_text())
        return self.result(" · ".join([*observed, *unavailable]), blocked=bool(unavailable))


def linked_text(raw):
    """CSV parsing preserves numeric spellings, including zero-filled preambles."""
    if not isinstance(raw, str):
        return None
    value = raw.strip()
    if value.casefold() in COMBINATION_NULLS or DECIMAL_PATTERN.fullmatch(value):
        return None
    return value


def linked_pairs(value):
    if not isinstance(value, (tuple, list)) or not value:
        raise ValueError("Add at least one linked pair.")
    pairs = []
    for row in value:
        if not isinstance(row, (tuple, list)) or len(row) != 2 or not all(map(linked_text, row)):
            raise ValueError("Select a text value from each column for every pair.")
        pairs.append(tuple(item.strip() for item in row))
    if len(set(pairs)) != len(pairs):
        raise ValueError("Remove duplicate linked pairs.")
    return tuple(pairs)


@dataclass(frozen=True)
class LinkedChange:
    row: int
    time: Decimal
    value: str


class LinkedPair(Evaluator):
    label = "Linked elements’ pair"
    parameters = (
        TIME,
        Parameter("left", "Column 1", "column", ""),
        Parameter("right", "Column 2", "column", ""),
        Parameter("pairs", "Linked values", "pairs", ()),
        Parameter("require_all_pairs", "Require all mapped pairs", "boolean", True, default_if_missing=True),
        Parameter("direction", "Direction", "choice", "Either direction"),
        Parameter("mode", "Delay mode", "choice", "Variable"),
        Parameter("maximum", "Maximum delay (ms)", "optional_decimal", None),
        Parameter("span", "Time span", "pairs", (), default_if_missing=True),
        Parameter("duration", "Expected span (ms)", "optional_decimal", None),
        Parameter("tolerance", "Span tolerance (± ms)", "optional_decimal", None),
    )
    directions = ("Column 1 leads", "Column 2 leads", "Either direction")
    modes = ("Variable", "Consistent")

    def __init__(self, criterion):
        super().__init__(criterion)
        opts = self.settings
        if len(set(self.columns)) != 3:
            raise ValueError("Choose two distinct text columns and a separate time column.")
        if opts["direction"] not in self.directions or opts["mode"] not in self.modes:
            raise ValueError("Choose a supported direction and delay mode.")
        self.maximum = Decimal(opts["maximum"] or "0")
        self.window = self.maximum / 1000
        self.duration = decimal_value(opts["duration"])
        self.tolerance = Decimal(opts["tolerance"] or "0")
        if min(self.maximum, self.duration or 0, self.tolerance) < 0:
            raise ValueError("Delay, span and tolerance must be nonnegative.")
        self.pairs = set(opts["pairs"])
        self.matched_pairs = set()
        self.unpaired = [set(), set()]
        self.scope = "Full CSV"
        self.span = opts["span"]
        if self.span:
            if len(self.span) != 2 or not self.pairs.issuperset(self.span) or self.duration is None:
                raise ValueError("Choose a start and end from the linked pairs and enter the expected span.")
        elif self.duration is not None or opts["tolerance"] is not None:
            raise ValueError("Choose start and end pairs for the time span.")
        self.channels = opts["left"], opts["right"]
        self.selected = [set(values) for values in zip(*self.pairs)]
        self.initialized = False
        self.previous = [None, None]
        self.last_time = self.reference = None
        self.pending = deque()
        self.first_start = self.last_start = None
        self.open_spans = 0
        self.matches = self.spans = 0
        self.delays = []
        self.measured = [[], []]

    @property
    def expected(self):
        opts = self.settings
        labels = ", ".join(f"{a} ↔ {b}" for a, b in opts["pairs"])
        summary = (f"{opts['left']} ↔ {opts['right']} on {opts['time']} · {labels} · "
                   f"{opts['direction']} · {opts['mode']} · maximum {milliseconds(self.maximum)} ms")
        coverage = "Require all mapped pairs" if opts["require_all_pairs"] else "Check available pairs only"
        summary += f" · {coverage} · {self.scope}"
        if self.span:
            start, end = (" ↔ ".join(pair) for pair in self.span)
            summary += (f" · {start} to {end} in both columns "
                        f"{milliseconds(self.duration)} ± {milliseconds(self.tolerance)} ms")
        return summary

    def consume(self, chunk):
        time, left, right = self.columns
        # Interval filtering retains each row's original position within the CSV chunk.
        readings = zip(chunk.frame.index, chunk.numeric(time), chunk.frame[left], chunk.frame[right])
        for position, stamp, a, b in readings:
            row = chunk.offset + position + 1
            if not self.initialized:
                # Track the early channel up to the row that initializes the late one.
                for side, raw in enumerate((a, b)):
                    state = linked_text(raw)
                    if state is not None:
                        self.previous[side] = state
                self.initialized = None not in self.previous
                if self.initialized:
                    self.last_time = stamp
                continue
            if stamp is None or (self.last_time is not None and stamp < self.last_time):
                raw_time = chunk.frame[time].at[position]
                self.issue("Invalid or backward timestamp", **{"Data row": row, "Time (s)": display(raw_time)})
                continue
            self.last_time = stamp
            for side, raw in enumerate((a, b)):
                value = linked_text(raw)
                if value == self.previous[side]:
                    continue
                self.previous[side] = value
                if value in self.selected[side]:
                    self.transition(side, LinkedChange(row, stamp, value))
            # Discard changes once the opposite column can no longer match in time.
            # Process this row first so a late partner still gives a measured delay.
            while self.pending and stamp - self.pending[0][1].time > self.window:
                self.unmatched(*self.pending.popleft())

    def unmatched(self, side, event):
        self.unpaired[side].add(event.value)
        column = self.channels[side]
        self.issue("Unmatched transition", Column=column,
                   **{"Data row": event.row, "Time (s)": str(event.time), "State": event.value})

    def transition(self, side, event):
        # Keep source order even when several changes precede the other channel.
        if self.pending and self.pending[0][0] != side:
            _, earlier = self.pending.popleft()
            if side == 1:
                self.match(earlier, event)
            else:
                self.match(event, earlier)
        else:
            self.pending.append((side, event))

    def match(self, left, right):
        pair = left.value, right.value
        delay = (right.time - left.time) * 1000
        details = {"Pair": " ↔ ".join(pair), "Row 1": left.row, "Row 2": right.row,
                   "Time 1 (s)": str(left.time), "Time 2 (s)": str(right.time),
                   "Signed delay (ms)": milliseconds(delay)}
        if pair not in self.pairs:
            self.unpaired[0].add(left.value)
            self.unpaired[1].add(right.value)
            self.issue("Unexpected pair or order", **details)
            return
        self.matched_pairs.add(pair)
        self.matches += 1
        self.record_range(self.delays, delay)
        if self.reference is None:
            self.reference = delay
        direction = self.settings["direction"]
        if (direction == "Column 1 leads" and delay < 0) or (direction == "Column 2 leads" and delay > 0):
            self.issue("Wrong direction", **details)
        if abs(delay) > self.maximum:
            self.issue("Maximum delay exceeded", **details)
        if self.settings["mode"] == "Consistent" and delay != self.reference:
            self.issue("Delay or direction changed", **details, **{"Reference (ms)": milliseconds(self.reference)})
        if self.span:
            self.check_span(pair, (left, right))

    @staticmethod
    def record_range(bounds, value):
        if bounds:
            bounds[0] = min(bounds[0], value)
            bounds[1] = max(bounds[1], value)
        else:
            bounds.extend([value, value])

    def check_span(self, pair, events):
        if pair == self.span[0]:
            if not self.open_spans:
                self.first_start = events
            self.last_start = events
            self.open_spans += 1
        elif pair == self.span[1] and self.open_spans:
            # Every open start shares this first end. With monotonic clocks the
            # earliest and latest starts bound all spans, even across CSV chunks.
            self.spans += self.open_spans
            self.measure_span(self.first_start, events)
            if self.open_spans > 1:
                self.measure_span(self.last_start, events)
            self.open_spans = 0

    def measure_span(self, start, end):
        for column, bounds, first, last in zip(self.channels, self.measured, start, end):
            length = (last.time - first.time) * 1000
            self.record_range(bounds, length)
            if abs(length - self.duration) > self.tolerance:
                self.issue("Span outside limits", Column=column,
                           **{"Start state": first.value, "End state": last.value,
                              "Start row": first.row, "End row": last.row, "Start (s)": str(first.time),
                              "End (s)": str(last.time), "Span (ms)": milliseconds(length)})

    def finish(self, rows):
        if not self.initialized:
            return self.result("Both columns need a valid text state.", blocked=True)
        for side, event in self.pending:
            self.unmatched(side, event)
        # Different mappings can share a state. Only an exact match covers a
        # pair, and one-sided changes already have their own failure evidence.
        missing = [pair for pair in self.settings["pairs"] if pair not in self.matched_pairs
                   and pair[0] not in self.unpaired[0] and pair[1] not in self.unpaired[1]]
        required = self.settings["require_all_pairs"]
        if not required and not self.matches and not self.violations:
            self.issue("No selected transitions after initialization.")
        missing_endpoint = any(pair in missing for pair in self.span)
        # Keep the ordering check when both endpoints occur, even if another pair is absent.
        if self.open_spans and not missing_endpoint:
            first, second = self.first_start
            self.issue("Missing span end", **{"Open starts": self.open_spans, "Row 1": first.row,
                                             "Row 2": second.row, "Time 1 (s)": str(first.time),
                                             "Time 2 (s)": str(second.time)})
        elif self.span and not self.spans and not missing_endpoint:
            self.issue("No span start observed.")

        def measured(bounds):
            lo, hi = map(milliseconds, bounds)
            return f"{lo} ms" if lo == hi else f"{lo} to {hi} ms"

        summary = f"{self.matches:,} matched transition" + ("" if self.matches == 1 else "s")
        if self.delays:
            summary += f" · Signed delay (2 − 1) {measured(self.delays)}"
        if self.spans:
            count = "1 span" if self.spans == 1 else f"{self.spans:,} spans"
            summary += (f" · {count} · {self.settings['left']} {measured(self.measured[0])}"
                        f" · {self.settings['right']} {measured(self.measured[1])}")
        if missing:
            summary += " · Missing pairs: " + ", ".join(f"{a} ↔ {b}" for a, b in missing)
        if missing_endpoint:
            summary += " · Span unavailable" if required else " · Span skipped"
        incomplete = required and bool(missing)
        return self.result(summary, blocked=incomplete and not self.violations)


class UserDefined(Evaluator):
    label = "User-defined"
    parameters = (
        Parameter("preparation", "Preparation code", "optional_code", ""),
        Parameter("expression", "Boolean expression", "code", ""),
        Parameter("failure_message", "Failure message", "text", ""),
    )

    def compile(self, *, debug=False):
        return Interpreter().compile(self.settings["preparation"], self.settings["expression"],
                                     self.settings["failure_message"], debug=debug)

    @property
    def expected(self):
        return self.settings["expression"]

    def evaluate(self, program, frame, check_budget, *, debug_lines=None):
        try:
            passed, observed = program.evaluate(frame, check_budget, debug_lines=debug_lines)
        except ExpressionError as error:
            return self.result(str(error), blocked=True)
        if not passed:
            self.issue(observed)
        return self.result(observed)


RULES = {
    "sampling": SamplingInterval, "transitions": OrderedTransitions, "trigger_response": TriggerResponse,
    "range": NumericRange, "allowed": AllowedValues, "allowed_combinations": AllowedCombinations,
    "expected_sequence": ExpectedSequence, "linked_pair": LinkedPair, "custom": UserDefined,
}


def name_value(value) -> str:
    if not isinstance(value, str) or not 0 < len(value.strip()) <= 120 or not value.strip().isprintable():
        raise ValueError("Enter a name with 1–120 printable characters.")
    return value.strip()


def default_criterion(kind: str, *, name=None, enabled=True) -> Criterion:
    rule = RULES[kind]
    return Criterion(name or rule.label, kind, {p.key: p.default for p in rule.parameters}, enabled)


def expected_condition(criterion: Criterion) -> str:
    with localcontext(prec=DECIMAL_PRECISION):
        return RULES[criterion.kind](criterion).expected


def _validate_criterion_fields(criterion: Criterion) -> Criterion:
    rule = RULES.get(criterion.kind)
    if rule is None or type(criterion.enabled) is not bool:
        raise ValueError("Unsupported criterion.")
    options = {}
    for parameter in rule.parameters:
        value = criterion.options.get(parameter.key, parameter.default if parameter.default_if_missing else None)
        if parameter.kind in {"optional_decimal", "optional_text"} and value is None:
            options[parameter.key] = None
            continue
        if parameter.kind == "boolean":
            if type(value) is not bool:
                raise ValueError(f"{parameter.label} must be true or false.")
        elif parameter.kind == "pairs":
            value = () if parameter.key == "span" and value in ((), []) else linked_pairs(value)
        elif parameter.kind == "sequences":
            if not isinstance(value, (tuple, list)) or not value:
                raise ValueError("Enter at least one expected sequence.")
            sequences = []
            for number, steps in enumerate(value, 1):
                if not isinstance(steps, (tuple, list)) or not steps:
                    raise ValueError(f"Sequence {number} requires at least one step.")
                sequence = []
                for position, step in enumerate(steps, 1):
                    if (not isinstance(step, (tuple, list)) or len(step) != 2
                            or not isinstance(step[0], str) or not step[0].strip()):
                        raise ValueError(f"Choose a column for sequence {number}, step {position}.")
                    column, values = step
                    if (not isinstance(values, (tuple, list)) or not values
                            or any(sequence_value(item) is None for item in values)):
                        raise ValueError(f"Enter at least one nonblank expected value for sequence {number}, "
                                         f"step {position}.")
                    sequence.append((column, tuple(item.strip() for item in values)))
                sequences.append(tuple(sequence))
            value = tuple(sequences)
        elif parameter.kind == "combinations":
            if not isinstance(value, (tuple, list)) or not value:
                raise ValueError("Enter at least one approved combination.")
            combinations = []
            for row_number, row in enumerate(value, 1):
                if not isinstance(row, (tuple, list)) or len(row) != len(options["columns"]):
                    raise ValueError(f"Approved combination row {row_number} must have one value per participating column.")
                normalized = tuple(map(combination_value, row))
                if None in normalized:
                    missing = ", ".join(repr(column) for column, item in zip(options["columns"], normalized)
                                        if item is None)
                    raise ValueError(f"Approved combination row {row_number} is incomplete. "
                                     f"Enter nonblank text values without null markers in {missing}.")
                combinations.append(normalized)
            if len(set(combinations)) != len(combinations):
                raise ValueError("Approved combinations contain duplicates.")
            value = tuple(combinations)
        elif parameter.kind == "allowed_subset":
            value = criterion.options.get(parameter.key, parameter.default)
            if not isinstance(value, (tuple, list)) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise ValueError(f"{parameter.label} must be a list of nonblank values.")
            value = tuple(item.strip() for item in value)
        elif parameter.kind in {"columns", "lines"}:
            if not isinstance(value, (tuple, list)) or not value or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise ValueError(f"{parameter.label} requires at least one entry.")
            value = tuple(item.strip() if parameter.kind == "lines" else item for item in value)
            if len(set(value)) != len(value):
                raise ValueError(f"{parameter.label} contains duplicates.")
        elif parameter.kind in {"code", "optional_code"}:
            if not isinstance(value, str) or (parameter.kind == "code" and not value.strip()):
                raise ValueError(f"{parameter.label} is required.")
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"{parameter.label} is required.")
        elif parameter.kind != "column":
            value = value.strip()
        if parameter.kind in {"decimal", "optional_decimal"} and decimal_value(value) is None:
            raise ValueError(f"{parameter.label} must be a finite number.")
        options[parameter.key] = value
    return Criterion(name_value(criterion.name), criterion.kind, options, criterion.enabled)


def validate_criterion(criterion: Criterion) -> Criterion:
    validated = _validate_criterion_fields(criterion)
    with localcontext(prec=DECIMAL_PRECISION):
        evaluator = RULES[validated.kind](validated)
        if isinstance(evaluator, UserDefined):
            evaluator.compile()
    return validated


def validate_suite(name, criteria) -> tuple[Criterion, ...]:
    name_value(name)
    if len(criteria) > MAX_RULES:
        raise ValueError(f"A suite supports at most {MAX_RULES} criteria.")
    rules = tuple(map(validate_criterion, criteria))
    if len({rule.name.casefold() for rule in rules}) != len(rules):
        raise ValueError("Criterion names must be unique within a suite.")
    return rules


STARTER = Suite("starter", 1, "Timing and power", (
    default_criterion("sampling", name="100 Hz sampling"),
    default_criterion("transitions", name="Power-on sequence"),
))


def _linked_interval_mask(frame, dataset, header):
    # Match load_projection's inclusive bounds and file-wide zero, even if the
    # criterion measures delays on a different clock.
    clock = header.interval_column
    if clock in header.columns:
        return numeric_elapsed_seconds(frame[clock]).between(*dataset.seconds_range)
    origin = dataset.frame.attrs.get("report_time_origin")
    readings = numeric_elapsed_seconds(frame[header.report_time]).to_numpy()
    elapsed = rounded_milliseconds(readings, origin if origin is not None else np.nan) / 1000
    lower, upper = dataset.seconds_range
    return (elapsed >= lower) & (elapsed <= upper)


def verify(dataset: Dataset, suite: Suite, *, chunk_rows: int = 10_000, draft=False) -> Verification:
    if not any(rule.enabled for rule in suite.criteria):
        raise ValueError("Enable at least one criterion to run verification.")
    header = dataset.header or inspect_source(dataset.source)
    results, evaluators, custom = {}, {}, {}
    timestamp = datetime.now(timezone.utc)
    rows = None
    with localcontext(prec=DECIMAL_PRECISION):
        for i, criterion in enumerate(validate_suite(suite.name, suite.criteria)):
            if not criterion.enabled:
                continue
            rule = RULES[criterion.kind](criterion)
            if isinstance(rule, UserDefined):
                custom[i] = rule, rule.compile()
                continue
            if isinstance(rule, ExpectedSequence):
                rule.select_available(header.columns)
                if rule.columns:
                    evaluators[i] = rule
                else:
                    results[i] = rule.finish(0)
                continue
            if header.report_time and rule.settings.get("time") == "% Time":
                rule.settings = {**rule.settings, "time": header.report_time}
            required = set(rule.columns)
            missing = sorted(required.difference(header.columns))
            if missing:
                results[i] = rule.result("Missing columns · " + ", ".join(missing), blocked=True)
            elif isinstance(rule, (TriggerResponse, LinkedPair)) and len(required) != 3:
                # The portable "% Time" selector can resolve to a selected signal column.
                results[i] = rule.result("Choose two distinct channels and a separate time column.", blocked=True)
            else:
                evaluators[i] = rule
        if evaluators:
            needed = {column for rule in evaluators.values() for column in rule.columns}
            linked = [rule for rule in evaluators.values() if isinstance(rule, LinkedPair)]
            interval = dataset.seconds_range if linked else None
            if interval is not None:
                clock = header.interval_column
                needed.add(clock if clock in header.columns else header.report_time)
                linked_fields = {col for rule in linked for col in rule.columns}
                linked_columns_used = [col for col in header.columns if col in linked_fields]
                for rule in linked:
                    rule.scope = f"{clock} {interval[0]}–{interval[1]} s (inclusive)"
            columns = [column for column in header.columns if column in needed]
            rows = 0
            with INGEST_LOCK:
                process = psutil.Process()
                if process.memory_info().rss + 3 * MAX_FRAME_MB * 1024**2 > MAX_PROCESS_MB * 1024**2:
                    raise ValueError("Server memory budget is busy. Retry after clearing unused datasets.")
                check_cancelled()
                with _verification_chunks(dataset, header, columns, chunk_rows) as chunks:
                    for frame in chunks:
                        check_cancelled()
                        if frame.empty:
                            continue
                        size = int(frame.memory_usage(deep=True).sum())
                        if (size > MAX_FRAME_MB * 1024**2
                                or process.memory_info().rss + 2 * size > MAX_PROCESS_MB * 1024**2):
                            raise ValueError("Verification exceeded the server memory budget.")
                        chunk = Chunk(frame.reset_index(drop=True), rows)
                        linked_chunk = chunk
                        if interval is not None:
                            # Share one mask across linked rules. Keep the original clock for timing.
                            mask = _linked_interval_mask(chunk.frame, dataset, header)
                            if not mask.any():
                                linked_chunk = None
                            elif not mask.all():
                                linked_chunk = Chunk(chunk.frame.loc[mask, linked_columns_used], rows)
                        for rule in evaluators.values():
                            check_cancelled()
                            selected = linked_chunk if isinstance(rule, LinkedPair) else chunk
                            if selected is not None:
                                rule.consume(selected)
                        rows += len(frame)
            results.update({i: rule.finish(rows) for i, rule in evaluators.items()})
    if custom:
        custom_results, custom_rows = _verify_user_defined(dataset, header, custom, chunk_rows)
        results.update(custom_results)
        if rows is None:
            rows = custom_rows
    check_cancelled()
    return Verification(dataset.name, suite, timestamp, rows,
                        tuple(results[i] for i in sorted(results)), draft)


def _verification_chunks(dataset, header, columns, chunk_rows):
    return closing(_read_csv_chunks(
        dataset.source, header, usecols=columns, dtype=str, keep_default_na=False,
        chunksize=max(1, min(chunk_rows, 100_000 // len(columns))),
    ))


CUSTOM_FRAME_MB = 128
CUSTOM_RUNTIME_SECONDS = 20
CUSTOM_LOCK = Lock()


@contextmanager
def _custom_budget():
    process = psutil.Process()
    with CUSTOM_LOCK:
        deadline = monotonic() + CUSTOM_RUNTIME_SECONDS
        frame_limit = min(CUSTOM_FRAME_MB, MAX_FRAME_MB) * 1024**2
        rss_limit = min(MAX_PROCESS_MB * 1024**2, process.memory_info().rss + 5 * frame_limit)

        def check_budget(extra=0):
            check_cancelled()
            if monotonic() >= deadline:
                raise ExpressionError("User-defined verification reached its time limit.")
            if process.memory_info().rss + extra >= rss_limit:
                raise ExpressionError("User-defined verification reached its memory limit.")

        yield frame_limit, check_budget


def _custom_projection(program, header):
    # Read available branch inputs in the same scan, deferring missing ones until use.
    available = set(header.columns)
    if header.report_time:
        available.add(ELAPSED_COLUMN)
    missing = sorted(program.required_columns.difference(available))
    if missing:
        raise ExpressionError("Missing columns · " + ", ".join(missing))
    return tuple(sorted(available.intersection(program.columns)))


@contextmanager
def _load_custom_preview(dataset, program, chunk_rows):
    with _custom_budget() as (frame_limit, check_budget):
        try:
            header = dataset.header or inspect_source(dataset.source)
            columns = _custom_projection(program, header)
            check_budget()
            frame = _custom_dataframe(dataset, header, columns, chunk_rows, frame_limit, check_budget)
        except ExpressionError:
            raise
        except (ValueError, OSError):
            raise ExpressionError("The CSV input could not be read.") from None
        yield frame, check_budget


def run_preparation(dataset: Dataset, source: str, *, chunk_rows: int = 10_000) -> PreparationPreview:
    """Preview preparation using the original CSV and the verification resource budget."""
    interpreter = Interpreter()
    try:
        preparation = interpreter.compile_preparation(source, debug=True)
        if not preparation.steps:
            return PreparationPreview()
        with _load_custom_preview(dataset, interpreter, chunk_rows) as (frame, check_budget):
            return preview_preparation(preparation, frame, check_budget)
    except ExpressionError as error:
        return PreparationPreview(error=str(error))


def run_draft_criterion(dataset: Dataset, criterion: Criterion, *, chunk_rows: int = 10_000) -> tuple[Result, str]:
    """Test a user-defined criterion and collect its prints during the same read and evaluation."""
    if criterion.kind != "custom":
        raise ValueError("Choose a User-defined criterion.")
    rule = UserDefined(_validate_criterion_fields(criterion))
    program = rule.compile(debug=True)
    debug_lines = []
    try:
        with _load_custom_preview(dataset, program, chunk_rows) as (frame, check_budget):
            result = rule.evaluate(program, frame, check_budget, debug_lines=debug_lines)
    except ExpressionError as error:
        result = rule.result(str(error), blocked=True)
    return result, format_debug_output(debug_lines)


def _verify_user_defined(dataset, header, rules, chunk_rows):
    # Reuse identical projections and release each frame before building the next.
    results, rows = {}, None
    groups = {}
    for index, (rule, program) in rules.items():
        try:
            columns = _custom_projection(program, header)
        except ExpressionError as error:
            results[index] = rule.result(str(error), blocked=True)
            continue
        groups.setdefault(columns, []).append((index, rule, program))

    with _custom_budget() as (frame_limit, check_budget):
        for columns, group in groups.items():
            try:
                check_budget()
                frame = _custom_dataframe(dataset, header, columns, chunk_rows, frame_limit, check_budget)
            except ExpressionError as error:
                results.update((index, rule.result(str(error), blocked=True)) for index, rule, _ in group)
                continue
            except (ValueError, OSError):
                results.update((index, rule.result("The CSV input could not be read.", blocked=True))
                               for index, rule, _ in group)
                continue
            rows = len(frame)
            for index, rule, program in group:
                results[index] = rule.evaluate(program, frame, check_budget)
            del frame
    return results, rows


def original_event_frame(dataset: Dataset, columns) -> pd.DataFrame:
    """Give trusted flight definitions the same bounded, source-order inputs as criteria."""
    header = dataset.header or inspect_source(dataset.source)
    with _custom_budget() as (frame_limit, check_budget):
        check_budget()
        return _custom_dataframe(dataset, header, columns, 10_000, frame_limit, check_budget)


def _custom_dataframe(dataset, header, columns, chunk_rows, frame_limit, check_budget):
    chunks, rows, size = [], 0, 0
    derive_elapsed = ELAPSED_COLUMN in columns and ELAPSED_COLUMN not in header.columns
    inputs = columns
    if derive_elapsed:
        inputs = tuple(dict.fromkeys(header.report_time if c == ELAPSED_COLUMN else c for c in columns))
    # A column is needed for pandas to count rows when only len(df) is used.
    with INGEST_LOCK, _verification_chunks(dataset, header, inputs or header.columns[:1], chunk_rows) as reader:
        for frame in reader:
            rows += len(frame)
            if columns:
                if derive_elapsed:
                    frame[ELAPSED_COLUMN] = numeric_elapsed_seconds(frame[header.report_time])
                    if header.report_time not in columns:
                        del frame[header.report_time]
                size += int(frame.memory_usage(deep=True).sum())
                if size > frame_limit:
                    raise ExpressionError("Referenced CSV columns exceed the user-defined input size limit.")
                chunks.append(frame)
            check_budget(size)
        if not columns:
            return pd.DataFrame(index=pd.RangeIndex(rows))
        data = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=list(columns))
    del chunks
    for column in data:
        check_budget()
        if derive_elapsed and column == ELAPSED_COLUMN:
            # Use the complete file's earliest valid reading, including later chunks.
            readings = data[column].to_numpy(dtype=float)
            origin = data[column].min()
            data[column] = rounded_milliseconds(readings, origin) / 1000 if pd.notna(origin) else np.nan
            continue
        text = trim_text_values(data[column])
        number = pd.to_numeric(text, errors="coerce")
        # Infer from the entire column so chunk boundaries cannot change the dtype.
        missing = text.isna()
        data[column] = number if not missing.all() and (np.isfinite(number) | missing).all() else text
    check_budget()
    return data


@dataclass(frozen=True)
class StateSuggestions:
    values: tuple[str, ...]
    limited: bool


def _suggestion_frames(dataset, header, columns):
    with INGEST_LOCK:
        process = psutil.Process()
        if process.memory_info().rss >= MAX_PROCESS_MB * 1024**2:
            raise ValueError("Server memory budget is busy.")
        with _verification_chunks(dataset, header, columns, 10_000) as chunks:
            for frame in chunks:
                check_cancelled()
                if (int(frame.memory_usage(deep=True).sum()) > MAX_FRAME_MB * 1024**2
                        or process.memory_info().rss >= MAX_PROCESS_MB * 1024**2):
                    raise ValueError("Reading channel values exceeded the server memory budget.")
                yield frame


def linked_columns(dataset):
    """Discover text columns in one pass, including text that appears late in a CSV."""
    header = dataset.header or inspect_source(dataset.source)
    pending = set(header.columns)
    with closing(_suggestion_frames(dataset, header, list(header.columns))) as frames:
        for frame in frames:
            for column in tuple(pending):
                if any(linked_text(raw) for raw in frame[column].unique()):
                    pending.remove(column)
            if not pending:
                break
    return tuple(column for column in header.columns if column not in pending)


def channel_state_suggestions(dataset: Dataset, column: str, *, linked=False, search="") -> StateSuggestions | None:
    """Read source states even when the column or rows are outside the projection."""
    header = dataset.header or inspect_source(dataset.source)
    if column not in header.columns:
        return None

    states = {}
    has_text = limited = False
    query = search.casefold()
    payload = 0
    with closing(_suggestion_frames(dataset, header, [column])) as frames:
        for frame in frames:
            for raw in frame[column].unique():
                value = linked_text(raw) if linked else raw.strip()
                if not value or (linked and query and query not in value.casefold()):
                    continue
                normalized = value if linked else value.casefold()
                if normalized in states:
                    continue
                has_text = has_text or linked or decimal_value(value) is None
                # Bound the session cache even for columns with long, unique states.
                if (len(states) >= MAX_PREVIEW or (not linked and len(value) > 256)
                        or (linked and payload + len(value) > 256 * 1024)):
                    limited = True
                else:
                    states[normalized] = value
                    payload += len(value)
                if has_text and len(states) >= MAX_PREVIEW and limited:
                    return StateSuggestions(tuple(states.values()), limited=True)
    return StateSuggestions(tuple(states.values()), limited) if has_text else None


@dataclass(frozen=True)
class CombinationSuggestions:
    values: tuple[tuple[str, ...], ...]
    limited: bool


def combination_suggestions(dataset: Dataset, columns) -> CombinationSuggestions:
    """Find distinct complete combinations in the retained source, on request."""
    header = dataset.header or inspect_source(dataset.source)
    if len(columns) < 2 or len(set(columns)) != len(columns) or set(columns) - set(header.columns):
        raise ValueError("Select at least two distinct columns present in the CSV.")
    found = {}
    limited = False
    # Bound the suggestion payload for wide selections as well as long readings.
    limit = min(MAX_PREVIEW, max(1, 100_000 // len(columns)))
    payload_limit = min(MAX_FRAME_MB * 1024**2, 1024**2)
    payload_size = 0
    # The picker labels repeat the column names for every suggested combination.
    label_overhead = sum(len(column.encode("utf-8")) + 8 for column in columns)
    with INGEST_LOCK:
        process = psutil.Process()
        if process.memory_info().rss + 3 * MAX_FRAME_MB * 1024**2 > MAX_PROCESS_MB * 1024**2:
            raise ValueError("Server memory budget is busy.")
        check_cancelled()
        with _verification_chunks(dataset, header, list(columns), 10_000) as chunks:
            for frame in chunks:
                check_cancelled()
                size = int(frame.memory_usage(deep=True).sum())
                if (size > MAX_FRAME_MB * 1024**2
                        or process.memory_info().rss + 2 * size > MAX_PROCESS_MB * 1024**2):
                    raise ValueError("Reading combinations exceeded the server memory budget.")
                for values in combination_rows(frame, columns):
                    if None in values or values in found:
                        continue
                    if any(len(value) > 256 for value in values):
                        limited = True
                        continue
                    if len(found) >= limit:
                        return CombinationSuggestions(tuple(found), limited=True)
                    size = label_overhead + sum(len(repr(value).encode("utf-8")) for value in values)
                    if payload_size + size > payload_limit:
                        return CombinationSuggestions(tuple(found), limited=True)
                    found[values] = None
                    payload_size += size
    return CombinationSuggestions(tuple(found), limited)
