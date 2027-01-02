"""Focused dialogs for changes to a criteria suite."""
from dataclasses import replace
from decimal import localcontext
import json
from uuid import uuid4

import pandas as pd
import streamlit

from framework.criteria import (BLOCKED, DECIMAL_PRECISION, FAIL, PASS, STARTER, RESPONSE_CONDITIONS, RESPONSE_TIMING_MODES,
                                RULES, TRIGGER_CONDITIONS, Criterion, LinkedPair, channel_state_suggestions, linked_columns,
                                combination_suggestions, combination_value, default_criterion, expected_condition,
                                format_response_interval, response_interval,
                                run_draft_criterion, run_preparation, validate_criterion)
from framework.criteria_expression import (CODE_LIMIT, GROUP_REDUCTIONS, MESSAGE_LIMIT, SERIES_METHODS,
                                           STRING_METHODS, strip_debug_prints)
from framework.criteria_store import SuiteError, authorize_deletion, deletion_password
from framework.config import ELAPSED_COLUMN
from framework.data import prepared_result

EXAMPLES = {
    "sampling": "Check the gap between consecutive timestamps. A 10 ms target with 10% tolerance accepts 9–11 ms.",
    "transitions": "Check the order and delay between state changes, such as Power_2 turning on 200 ms after Power_1.",
    "trigger_response": "Check whether one channel responds within a time limit each time another channel triggers.",
    "range": "Check every reading against inclusive limits. Optionally require a reading within a narrower range.",
    "allowed": "Allow OFF, ON, and FAULT while requiring OFF and ON to appear at least once.",
    "allowed_combinations": "Check that component versions or other values coexist in an approved combination.",
    "linked_pair": "Link changes in two text columns, such as ON_1 and ON_2. Each selected change needs one match.",
    "expected_sequence": "For example, check Power_1 changing to ON, then Mode changing to 2 or 3. Any complete alternative passes.",
}
FIELD_PAIRS = {"target": "tolerance", "before": "after", "lower": "upper",
               "expected_lower": "expected_upper"}
# Keep the legacy timed transition evaluator available for existing suites.
ADD_TEMPLATES = tuple(kind for kind in RULES if kind != "transitions")


def open_rule(st, index=None):
    st.session_state.pop("preparation_preview", None)
    st.session_state["dialog"] = "add" if index is None else "edit"
    st.session_state["editor_index"] = index
    st.session_state["confirm_remove"] = False
    st.session_state["initialized_templates"] = set()
    if index is None:
        st.set_widget_value("criterion_template", ADD_TEMPLATES[0])


def initialize_rule_fields(st, rule, prefix):
    st.set_widget_value(prefix + "name", rule.name)
    st.set_widget_value(prefix + "enabled", rule.enabled)
    if rule.kind == "range":
        st.set_widget_value(prefix + "require_expected_range", rule.options.get("expected_lower") is not None)
    if rule.kind == "linked_pair":
        initialize_links(st, prefix, rule.options)
    for field in RULES[rule.kind].parameters:
        if field.kind == "pairs":
            continue
        value = rule.options.get(field.key, field.default)
        if field.kind == "combinations":
            initialize_combination_table(st, rule.options["columns"], value)
            continue
        if field.kind == "sequences":
            initialize_sequence_editor(st, prefix, value)
            continue
        if field.kind == "column":
            value = value or None
        elif field.kind == "columns":
            value = list(value)
        elif field.kind == "lines":
            value = "\n".join(value)
        elif field.kind == "allowed_subset":
            value = [item.casefold() for item in value]
        elif field.kind == "optional_text":
            st.set_widget_value(prefix + "check_" + field.key, value is not None)
            value = value or ""
        elif field.key == "delay_tolerance":
            st.set_widget_value(prefix + "allow_tolerance", value is not None)
            value = value if value is not None else "0"
        elif field.kind == "optional_decimal":
            value = value or ""
        st.set_widget_value(prefix + field.key, value)


def edit_parameter(st, field, prefix, available, report_time):
    key = prefix + field.key
    if field.kind in {"column", "columns"}:
        def column_label(name):
            if name not in available and not (field.key == "time" and name == "% Time" and report_time):
                return f"{name} (missing in this CSV)"
            return name

        selected = st.session_state[key]
        current = ([selected] if selected else []) if field.kind == "column" else selected
        choices = list(dict.fromkeys([*available, *current]))
        if field.kind == "column":
            return st.selectbox(field.label, choices, index=None, key=key, format_func=column_label) or ""
        return st.multiselect(field.label, choices, key=key, format_func=column_label,
                              help="Select channels in the order they should change state.")
    if field.kind == "lines":
        return st.text_area(field.label, key=key).splitlines()
    return st.text_input(field.label, key=key)


def edit_parameters(st, kind, prefix, dataset):
    fields = {field.key: field for field in RULES[kind].parameters}
    options = {}
    report_time = dataset.header.report_time if dataset.header else None
    if kind == "linked_pair":
        return edit_linked_pairs(st, fields, prefix, dataset, report_time)
    if kind == "trigger_response":
        return edit_trigger_response(st, fields, prefix, dataset, report_time)
    if kind == "custom":
        return edit_custom_parameters(st, fields, prefix, dataset)
    if kind == "allowed_combinations":
        return edit_combinations(st, fields, prefix, dataset)
    if kind == "expected_sequence":
        return edit_sequences(st, prefix, dataset)
    for key, field in fields.items():
        if key in options:
            continue
        partner = FIELD_PAIRS.get(key)
        if key == "lower":
            st.markdown("**Allowed range**")
        elif key == "expected_lower":
            if not st.checkbox("Require at least one value within an expected range",
                               key=prefix + "require_expected_range"):
                options[key] = options[partner] = None
                continue
            st.markdown("**Expected range**")
        if field.kind == "allowed_subset":
            # Keep the selection when the spelling of an allowed value changes.
            choices = {}
            for line in options["values"]:
                value = line.strip()
                if value:
                    choices.setdefault(value.casefold(), value)
            selected = st.multiselect(
                field.label, list(choices), key=prefix + key, format_func=choices.__getitem__,
                placeholder="Choose values that must appear",
                help="Optional. Each selected value must appear at least once in the column.",
                disabled=not choices,
            )
            options[key] = [choices[value] for value in selected]
        elif partner in fields:
            with st.container(key=f"criteria-field-pair-{key}"):
                left, right = st.columns(2)
                with left:
                    options[key] = edit_parameter(st, field, prefix, dataset.available, report_time)
                with right:
                    options[partner] = edit_parameter(st, fields[partner], prefix, dataset.available, report_time)
        else:
            options[key] = edit_parameter(st, field, prefix, dataset.available, report_time)
    return options


def new_sequence_step(st, prefix, column="", values=()):
    key = f"{prefix}step_{uuid4().hex}"
    st.set_widget_value(key + "_column", column or None)
    st.set_widget_value(key + "_values", list(values))
    return key


def clear_sequence_step(st, key):
    # PersistentUI retains values when a template is hidden. Explicitly release
    # deleted steps so their private widget values do not accumulate in a session.
    for suffix in ("_column", "_values"):
        name = key + suffix
        st.session_state.pop(name, None)
        streamlit.session_state.pop(f"value:{st.scope}:{name}", None)


def clear_sequence_editor(st):
    for steps in st.session_state.pop("sequence_editor", []):
        for key in steps:
            clear_sequence_step(st, key)
    st.session_state.pop("sequence_suggestions", None)


def initialize_sequence_editor(st, prefix, sequences):
    clear_sequence_editor(st)
    if not sequences:
        st.session_state["sequence_editor"] = [[new_sequence_step(st, prefix)]]
        return
    st.session_state["sequence_editor"] = [
        [new_sequence_step(st, prefix, column, values) for column, values in steps]
        for steps in sequences
    ]


def move_sequence_item(st, items, index, offset):
    other = index + offset
    items[index], items[other] = items[other], items[index]
    st.rerun()


def edit_sequence_values(st, dataset, key, column, cache):
    draft = st.session_state[key]
    values = draft.splitlines() if isinstance(draft, str) else draft
    values = [value.strip() for value in values if value.strip()]
    suggestions = None
    if column in dataset.available:
        try:
            if column not in cache:
                cache[column] = cached_channel_states(st, dataset, column)
            suggestions = cache[column]
        except (ValueError, OSError):
            st.caption("CSV suggestions are unavailable. Enter values manually.")
    # Preserve quoted multiline CSV states if their column is unavailable.
    # A line-separated text area would split a saved state into separate values.
    if suggestions is None and not any("\n" in value or "\r" in value for value in values):
        if not isinstance(draft, str):
            st.set_widget_value(key, "\n".join(values))
        entered = st.text_area("Expected values", key=key, height=80, placeholder="One value per line")
        return tuple(line.strip() for line in entered.splitlines() if line.strip())

    # Include the draft values so saved or custom entries remain editable when
    # a selected column changes or a value is absent from the current CSV.
    selected = list(dict.fromkeys(values))
    if draft != selected:
        st.set_widget_value(key, selected)
    choices = list(dict.fromkeys([*(suggestions.values if suggestions is not None else ()), *selected]))
    entered = st.multiselect("Expected values", choices, key=key, accept_new_options=True,
                             placeholder="Select or type values", help="Type a custom value and press Enter to add it.")
    if suggestions is not None and suggestions.limited:
        st.caption("Some CSV values are omitted from suggestions. You can still enter them manually.")
    return tuple(value.strip() for value in entered if value.strip())


def edit_sequences(st, prefix, dataset):
    available = dataset.available
    groups = st.session_state["sequence_editor"]
    version, cache = st.session_state.get("sequence_suggestions", (None, {}))
    if version != dataset.version:
        cache = {}
        st.session_state["sequence_suggestions"] = dataset.version, cache
    # Retain active columns for the duration of this dialog. The general state
    # cache is bounded to 16 columns and could otherwise rescan long sequences.
    active_columns = {st.session_state[key + "_column"] for steps in groups for key in steps}
    for column in cache.keys() - active_columns:
        del cache[column]
    sequences = []
    st.caption("Each step requires a change to one of its expected values on a later data row. "
               "Select text values or enter values manually.")
    for sequence_index, steps in enumerate(groups):
        number = sequence_index + 1
        if sequence_index:
            st.markdown("**OR**")
        with st.container(border=True):
            st.markdown(f"**Sequence {number}**")
            if len(groups) > 1:
                with st.container(horizontal=True):
                    if st.button("Move sequence up", key=f"{prefix}{number}_up", disabled=sequence_index == 0):
                        move_sequence_item(st, groups, sequence_index, -1)
                    if st.button("Move sequence down", key=f"{prefix}{number}_down",
                                 disabled=number == len(groups)):
                        move_sequence_item(st, groups, sequence_index, 1)
                    if st.button("Remove sequence", key=f"{prefix}{number}_remove"):
                        for key in groups.pop(sequence_index):
                            clear_sequence_step(st, key)
                        st.rerun()
            sequence = []
            for step_index, key in enumerate(steps):
                with st.container(horizontal=True, vertical_alignment="center"):
                    st.markdown(f"**Step {step_index + 1}**")
                    if st.button("Move up", key=key + "_up", disabled=step_index == 0):
                        move_sequence_item(st, steps, step_index, -1)
                    if st.button("Move down", key=key + "_down", disabled=step_index + 1 == len(steps)):
                        move_sequence_item(st, steps, step_index, 1)
                    if st.button("Remove step", key=key + "_remove", disabled=len(steps) == 1):
                        clear_sequence_step(st, steps.pop(step_index))
                        st.rerun()
                selected = st.session_state[key + "_column"]
                choices = list(dict.fromkeys([*available, *([selected] if selected else [])]))
                left, right = st.columns(2)
                with left:
                    column = st.selectbox("Column", choices, index=None, key=key + "_column",
                                          format_func=lambda name: name if name in available
                                          else f"{name} (missing in this CSV)")
                with right:
                    values = edit_sequence_values(st, dataset, key + "_values", column, cache)
                sequence.append((column or "", values))
            if st.button("Add step", key=f"{prefix}{number}_add"):
                steps.append(new_sequence_step(st, prefix))
                st.rerun()
            sequences.append(tuple(sequence))
    if st.button("Add alternative sequence", key=prefix + "add_sequence"):
        groups.append([new_sequence_step(st, prefix)])
        st.rerun()
    return {"sequences": tuple(sequences)}


def initialize_combination_table(st, columns, rows):
    # A dynamic data editor stores edits relative to its original input. Remount
    # it when the column selection or explicitly imported rows change.
    st.session_state["combination_table"] = {
        "columns": tuple(columns), "base": tuple(rows), "rows": tuple(rows),
        "key": f"widget:{st.scope}:combination_table:{uuid4().hex}",
    }


def edit_combinations(st, fields, prefix, dataset):
    selected = st.session_state[prefix + "columns"]
    choices = list(dict.fromkeys([*dataset.available, *selected]))
    columns = tuple(st.multiselect(
        fields["columns"].label, choices, key=prefix + "columns",
        format_func=lambda name: name if name in dataset.available else f"{name} (missing in this CSV)",
    ))
    require_match = st.checkbox(
        fields["require_match"].label, key=prefix + "require_match",
        help="When unchecked, a CSV with data rows but no complete combination can pass.",
    )
    allow_switching = st.checkbox(
        fields["allow_switching"].label, key=prefix + "allow_switching",
        help="When unchecked, the first complete approved row sets the expected values for the session.",
    )
    options = {"columns": columns, "combinations": (), "require_match": require_match,
               "allow_switching": allow_switching}
    discovery_key = dataset.version, columns
    discovery = st.session_state.get("combination_discovery")
    if discovery is not None and discovery[0] != discovery_key:
        st.session_state.pop("combination_discovery")
        discovery = None
    if len(columns) < 2:
        st.caption("Choose at least two participating columns.")
        return options

    table = st.session_state["combination_table"]
    if columns != table["columns"]:
        previous = [dict(zip(table["columns"], row)) for row in table["rows"]]
        initialize_combination_table(st, columns, [tuple(row.get(column, "") for column in columns)
                                                   for row in previous])
    elif table["key"] not in st.target.session_state:
        # Switching templates can remove the editor's widget state. Restore
        # the latest draft as a new immutable editor input.
        initialize_combination_table(st, columns, table["rows"])
    table = st.session_state["combination_table"]
    st.markdown("**Approved combinations**")
    st.caption("Add or paste one complete combination per row. Values are case-sensitive. "
               "Incomplete CSV rows (including NULL, NA, NaN and N/A) are skipped.")
    # Use internal field names so arbitrary CSV names, including _index, can
    # safely appear as editable column labels.
    field_names = [f"value_{index}" for index in range(len(columns))]
    base = pd.DataFrame(table["base"], columns=field_names, dtype="string")
    edited = st.data_editor(
        base, key=table["key"], hide_index=True, num_rows="dynamic",
        column_config={key: st.column_config.TextColumn(label=column, width="medium")
                       for key, column in zip(field_names, columns)},
    )
    rows = tuple(tuple(value if isinstance(value, str) else "" for value in row)
                 for row in edited.itertuples(index=False, name=None))
    table["rows"] = rows
    options["combinations"] = rows

    missing = set(columns) - set(dataset.available)
    if st.button("Find combinations in CSV", disabled=bool(missing)):
        st.session_state.pop("combination_discovery", None)
        discovery = None
        try:
            with st.spinner("Reading complete combinations from the CSV…"):
                suggestions = combination_suggestions(dataset, columns)
        except (ValueError, OSError) as error:
            st.warning(f"CSV suggestions are unavailable. {error}")
        else:
            discovery = discovery_key, suggestions
            st.session_state["combination_discovery"] = discovery
            st.set_widget_value(prefix + "suggestions", [])
    if missing:
        st.caption("CSV discovery requires all participating columns to be present.")
    if discovery is not None:
        suggestions = discovery[1]
        if suggestions.limited:
            st.caption("Some combinations are omitted from suggestions. You can enter them manually.")
        if not suggestions.values:
            st.caption("No complete combinations available to suggest.")
        else:
            def label(index):
                values = suggestions.values[index]
                return f"{index + 1}. " + ", ".join(f"{column}={value!r}" for column, value in zip(columns, values))

            indices = st.multiselect(
                "Combinations found in CSV", list(range(len(suggestions.values))), format_func=label,
                key=prefix + "suggestions", placeholder="Select combinations to approve",
            )
            if st.button("Add selected combinations", disabled=not indices):
                # Discard only empty placeholders. Keep partial rows and explicit
                # null markers so validation can identify entries needing attention.
                nonempty_rows = tuple(row for row in rows if any(value.strip() for value in row))
                existing = {tuple(map(combination_value, row)) for row in nonempty_rows}
                additions = tuple(suggestions.values[index] for index in indices
                                  if suggestions.values[index] not in existing)
                if additions or nonempty_rows != rows:
                    initialize_combination_table(st, columns, nonempty_rows + additions)
                    st.rerun()
                else:
                    st.caption("The selected combinations are already in the table.")
    return options


def show_termination_example(st, prefix):
    preparation = '''all_on = (
    (df["Power_1"] == "ON") & (df["Power_2"] == "ON") &
    (df["Power_3"] == "ON") & (df["Power_4"] == "ON")
)
# Check the four preceding CSV rows before filtering.
cycle4 = (
    all_on & all_on.shift(1).isin([True]) & all_on.shift(2).isin([True]) &
    all_on.shift(3).isin([True]) & all_on.shift(4).isin([True])
)
reason = ""
if not cycle4.any():
    reason = "No five consecutive rows had all four power signals ON."
else:
    t_sec_elapsed = df["Seconds elapsed"][cycle4].iloc[0]
    state = df["Terminate"]
    terminate_state = state[cycle4].iloc[0]
    print("Cycle 4 (seconds)", t_sec_elapsed)
    print("Terminate", terminate_state)
    waited = (
        state.shift(1).isin(["DONT_TERMINATE"]) &
        state.shift(2).isin(["DONT_TERMINATE"]) &
        state.shift(3).isin(["DONT_TERMINATE"]) &
        state.shift(4).isin(["DONT_TERMINATE"])
    )
    if not waited[cycle4].iloc[0]:
        reason = "Expected DONT_TERMINATE at cycles 0–3."
    elif not state.isin(["TERMINATE_"])[cycle4].iloc[0]:
        reason = "Expected TERMINATE_ at cycle 4."
if reason != "":
    print(reason)'''
    expression = 'reason == ""'
    message = "{reason}"

    st.markdown("**Termination four cycles after power-on**")
    st.caption("Use `synthetic_sales_data_real_header_2.csv` with the `Terminate` column. "
               "Cycle 0 starts when all four power signals are ON. Any OFF resets the count. "
               "Check only the first startup that reaches cycle 4.")
    if st.button("Load example", key=prefix + "load_termination",
                 help="Replace the preparation code, Boolean expression and failure message in this draft."):
        # Set the scoped values before the editor renders the three text areas.
        st.set_widget_value(prefix + "preparation", preparation)
        st.set_widget_value(prefix + "expression", expression)
        st.set_widget_value(prefix + "failure_message", message)
        st.session_state.pop("preparation_preview", None)
    st.markdown("**Preparation code**")
    st.code(preparation, language="python")
    st.markdown("**Boolean expression**")
    st.code(expression, language="python")
    st.markdown("**Failure message**")
    st.code(message, language=None)
    st.caption("Select **Run preparation** to see `TERMINATE_` at 1.84 seconds in this file. "
               "Select **Test criterion** to confirm **Pass**.")


def edit_custom_parameters(st, fields, prefix, dataset):
    st.caption("Use df or df_full to read the original CSV in recorded order. The expression must return True or False.")
    with st.expander("Column names and Python examples"):
        columns = dataset.available
        if dataset.header and dataset.header.report_time and ELAPSED_COLUMN not in columns:
            columns = [*columns, ELAPSED_COLUMN]
        column = st.selectbox("Find a CSV column", columns, index=None, key=prefix + "column_lookup")
        if column is not None:
            st.code(f"df[{json.dumps(column, ensure_ascii=False)}]", language="python")
        st.markdown("**First matching time**")
        st.code(
            '# Preparation code\n'
            'times = df_full[df_full["Power_1"] == "ON"]["Seconds elapsed"].tolist()\n\n'
            '# Boolean expression\n'
            'len(times) > 0 and times[0] <= 2',
            language="python",
        )
        st.caption("Use times[-1] for the last match or times[:3] for up to three matches. "
                   "Check the length before indexing to handle an empty list.")
        show_termination_example(st, prefix)
        st.markdown("**Preparation example for 100 Hz sampling**")
        st.code(
            'dt_ms = (df["% Time"].diff().iloc[1:] * 1000).round(3)\n'
            'invalid_gaps = (~dt_ms.between(9, 11)).sum()\n'
            'max_gap = dt_ms.max()',
            language="python",
        )
        st.markdown("**Boolean expression**")
        st.code("len(dt_ms) > 0 and invalid_gaps == 0", language="python")
        st.markdown("**Failure message**")
        st.code("Found {invalid_gaps} invalid intervals. Maximum interval was {max_gap} ms.", language=None)
        st.caption("To show distinct readings, assign `states = df[\"Power_1\"].unique()` "
                   "and enter `Found these states: {states}`.")
        st.caption("Use Run preparation to preview variables during drafting. "
                   "Add print() to show selected values in order.")
        st.code('print("Invalid intervals:", invalid_gaps)\nprint(f"Maximum gap: {max_gap:.3f} ms")',
                language="python")
        st.markdown("**Check missing and unexpected states**")
        st.code(
            '# Preparation code\n'
            'expected = pd.Index(["OFF", "ON"])\n'
            'found = pd.Index(df["Power_1"].unique())\n'
            'missing = expected.difference(found)\n'
            'unexpected = found.difference(expected)\n\n'
            '# Boolean expression\n'
            'len(missing) == 0 and len(unexpected) == 0',
            language="python",
        )
        st.code("Missing expected states: {missing}\nUnexpected states found: {unexpected}", language=None)
        methods = ", ".join(f"`.{name}()`" for name in sorted(SERIES_METHODS))
        strings = ", ".join(f"`.str.{name}()`" for name in sorted(STRING_METHODS))
        st.markdown(
            f"**Supported Series methods**  \n{methods}  \n\n"
            f"**Text methods**  \n{strings}  \n\n"
            "You can also use assignments, arithmetic, comparisons, boolean conditions, "
            "`len()`, `abs()`, and `pd.to_numeric()`. Filter a Series with `series[mask]`, "
            "or use `df.loc[mask, \"Column\"]` and `series.iloc[...]` for row selection. "
            "Use `len(states)`, `states[0]`, or `'ON' in states` after assigning "
            "`states = df[\"Power_1\"].dropna().unique()`."
        )
    with st.expander("Filtered DataFrames"):
        st.caption("Check whether all four signals first appear ON together within two seconds. "
                   "Use & for AND and | for OR. Put parentheses around each comparison.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[\n'
            '    (df["Power_1"] == "ON") &\n'
            '    (df["Power_2"] == "ON") &\n'
            '    (df["Power_3"] == "ON") &\n'
            '    (df["Power_4"] == "ON")\n'
            ']\n'
            'times = temp_df["Seconds elapsed"]\n'
            '\n'
            '# Boolean expression\n'
            'not temp_df.empty and times.iloc[0] <= 2',
            language="python",
        )
        st.caption("Run preparation shows the total count and up to 20 matches. "
                   "You can filter temp_df again or group its rows.")
        st.markdown("**Check that a power combination never occurs**")
        st.caption("In the sample CSV, Power_1 is never OFF while Power_2 is ON. "
                   "The filter returns zero rows, so temp_df.empty is True.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[(df["Power_1"] == "OFF") & (df["Power_2"] == "ON")]\n\n'
            '# Boolean expression\n'
            'temp_df.empty',
            language="python",
        )
        st.markdown("**Count rows where both signals are ON**")
        st.caption("temp_df.shape[0] counts all matching rows. The sample CSV has 1,360 matches.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]\n'
            'matches = temp_df.shape[0]\n\n'
            '# Boolean expression\n'
            'matches == 1360',
            language="python",
        )
        st.markdown("**Find the first and last rows where all four signals are ON**")
        st.caption("Use .iloc[:1] for the first match and .iloc[-1:] for the last in CSV order. "
                   "Both slices stay empty if there are no matches. "
                   "This check requires a match within two seconds and another after two seconds.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[\n'
            '    (df["Power_1"] == "ON") & (df["Power_2"] == "ON") &\n'
            '    (df["Power_3"] == "ON") & (df["Power_4"] == "ON")\n'
            ']\n'
            'first = temp_df.iloc[:1]\n'
            'last = temp_df.iloc[-1:]\n\n'
            '# Boolean expression\n'
            'not first.empty and first["Seconds elapsed"].iloc[0] <= 2 < last["Seconds elapsed"].iloc[0]',
            language="python",
        )
        st.markdown("**Read the first and last matching times directly**")
        st.caption("Check for a match before reading a single value. "
                   "This example requires at least 10 seconds between the first and last matches.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]\n'
            'if not temp_df.empty:\n'
            '    first_time = temp_df.iloc[0]["Seconds elapsed"]\n'
            '    last_time = temp_df.iloc[-1]["Seconds elapsed"]\n\n'
            '# Boolean expression\n'
            'not temp_df.empty and last_time - first_time >= 10',
            language="python",
        )
        st.markdown("**Select the time column first**")
        st.caption("Use .iloc[0] and .iloc[-1] on the column to read the first and last matches. "
                   "In the sample CSV, the times are 1.4 and 14.998 seconds.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]\n\n'
            '# Boolean expression\n'
            'not temp_df.empty and (\n'
            "    temp_df['Seconds elapsed'].iloc[-1] - temp_df['Seconds elapsed'].iloc[0] >= 10\n"
            ')',
            language="python",
        )
        st.markdown("**Read the first and last times with .values**")
        st.caption("Positions follow the filtered row order. Check for a match before reading either time.")
        st.code(
            '# Preparation code\n'
            'temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]\n'
            'if not temp_df.empty:\n'
            "    first_time = temp_df['Seconds elapsed'].values[0]\n"
            "    last_time = temp_df['Seconds elapsed'].values[-1]\n\n"
            '# Boolean expression\n'
            'not temp_df.empty and last_time - first_time >= 10',
            language="python",
        )
    with st.expander("Conditions and f-strings"):
        st.markdown("**Preparation code**")
        st.code(
            'states = set(df["Power_1"].dropna())\n'
            'if len(states) == 0:\n'
            '    reason = "No readings"\n'
            'elif "ON" not in states:\n'
            '    reason = "Power never reached ON"\n'
            'else:\n'
            '    reason = "OK"\n'
            'passed = reason == "OK"\n'
            'print(f"Result: {passed}")\n'
            'print(f"Reason: {reason}")',
            language="python",
        )
        st.markdown("**Boolean expression**")
        st.code("passed", language="python")
        st.markdown("**Failure message**")
        st.code("Power check failed. {reason}", language=None)
        st.caption("Each condition needs one Boolean. Use .any() or .all() for a Series. "
                   "Inline conditions work in both code fields.")
        st.code('df["Power_1"].iloc[-1] == "ON" if len(df) > 0 else False', language="python")
        st.caption("In print(), f-strings can show calculations and format numbers with 0 to 15 digits "
                   "of precision, for example `print(f\"Maximum gap: {max_gap:.3f} ms\")`.")
    with st.expander("GroupBy examples"):
        st.markdown("**Check each observed power pair**")
        st.code(
            '# Preparation code\n'
            'groups = df.groupby(["Power_1", "Power_2"]).size()\n'
            'rare_pairs = 0\n'
            'for (power_1, power_2), count in groups.items():\n'
            '    print(power_1, power_2, count)\n'
            '    if count < 2:\n'
            '        rare_pairs = rare_pairs + 1\n\n'
            '# Boolean expression\n'
            'len(groups) > 0 and rare_pairs == 0',
            language="python",
        )
        st.caption("Each observed pair must occur at least twice. Run preparation to see the counts. "
                   "For one grouping column, use for state, count in groups.items().")
        st.markdown("**Require a specific pair**")
        st.code(
            '# Preparation code\n'
            'groups = df.groupby(["Power_1", "Power_2"]).size()\n'
            'val = groups.loc[("ON", "OFF")]\n\n'
            '# Boolean expression\n'
            'val > 0',
            language="python",
        )
        st.caption("A missing pair gives Cannot evaluate.")
        st.markdown("**Count a missing pair as zero**")
        st.code(
            '# Preparation code\n'
            'groups = df.groupby(["Power_1", "Power_2"]).size()\n'
            'val = groups.get(("ON", "OFF"), 0)\n\n'
            '# Boolean expression\n'
            'val > 0',
            language="python",
        )
        st.markdown(
            "A partial key like `groups.loc['ON']` returns a Series. "
            "Use `groups.loc['ON'].sum() > 0` to test the total across all Power_2 states."
        )
        st.code(
            '# Preparation code\n'
            'groups = df.groupby("channel")\n'
            'maximums = groups["Temperature"].max()\n'
            'violations = maximums[maximums > 80]\n\n'
            '# Boolean expression\n'
            'len(maximums) > 0 and len(violations) == 0',
            language="python",
        )
        st.code("Channels exceeding 80 degrees: {violations}", language=None)
        st.code(
            '# Preparation code\n'
            'expected = {"OFF", "ON"}\n'
            'found = df.groupby("channel")["State"].agg(set)\n'
            'failed = found[found != expected]\n'
            'failed_channels = failed.index\n'
            'missing = expected - failed\n'
            'unexpected = failed - expected\n\n'
            '# Boolean expression\n'
            'len(found) > 0 and len(failed) == 0',
            language="python",
        )
        st.code(
            "Failed channels: {failed_channels}\nMissing states: {missing}\nUnexpected states: {unexpected}",
            language=None,
        )
        methods = ", ".join(f"`.{name}()`" for name in sorted(GROUP_REDUCTIONS))
        st.markdown(
            "Pass a quoted column name or a list of quoted names to `df.groupby()`. "
            "Use `sort=False` for first-seen order and `dropna=False` to include blank group keys. "
            f"Grouped calculations include {methods}, and `.agg(set)`."
        )
    with st.expander("Set examples"):
        st.code(
            '# Preparation code\n'
            'expected = {"OFF", "ON"}\n'
            'found = set(df["State"].unique())\n'
            'missing = expected - found\n'
            'unexpected = found - expected\n\n'
            '# Boolean expression\n'
            'found == expected',
            language="python",
        )
        st.code("Missing states: {missing}\nUnexpected states: {unexpected}", language=None)
        st.caption("Use set(arr) to take the elements of an existing array. "
                   "Sets support len(), membership, set arithmetic, and set comparisons.")
    preparation = st.text_area(fields["preparation"].label, key=prefix + "preparation",
                               height=210, max_chars=CODE_LIMIT,
                               help="Use assignments, if/elif/else blocks and for loops over groups.items(). "
                                    "Inspect values with print(). "
                                    "Print lines are removed when you add or apply the criterion.")
    show_preparation_preview(st, dataset, preparation)
    return {
        "preparation": preparation,
        "expression": st.text_area(fields["expression"].label, key=prefix + "expression", max_chars=CODE_LIMIT,
                                   placeholder="len(dt_ms) > 0 and invalid_gaps == 0"),
        "failure_message": st.text_area(fields["failure_message"].label, key=prefix + "failure_message",
                                        max_chars=MESSAGE_LIMIT,
                                        help="Use {name} for a scalar, set, grouped result, Index, or .unique() result."),
    }


def show_preparation_preview(st, dataset, source):
    current = dataset.version, source
    record = st.session_state.get("preparation_preview")
    if record and record[0] != current:
        st.session_state.pop("preparation_preview")
        record = None
    if st.button("Run preparation", disabled=not source.strip(),
                 help="Run the preparation code against the original CSV."):
        with st.spinner("Running preparation against the original CSV…"):
            record = current, run_preparation(dataset, source)
        st.session_state["preparation_preview"] = record
    if record:
        preview = record[1]
        show_debug_output(st, preview.output, preview.error)


def show_debug_output(st, output, error=None):
    with st.expander("Debug output", expanded=True):
        if output:
            st.code(output, language=None, wrap_lines=True)
        if error:
            st.error(error)
        elif not output:
            st.caption("Preparation finished without output.")


def preview_custom_criterion(st, dataset, rule):
    try:
        with st.spinner("Testing against the original CSV…"):
            result, output = run_draft_criterion(dataset, rule)
    except ValueError as error:
        st.error("Check the criterion settings.")
        st.text(str(error))
        return
    style = {PASS: st.success, FAIL: st.error, BLOCKED: st.info}
    style[result.status](result.status)
    st.text(result.observed)
    if output:
        show_debug_output(st, output)


def new_link(st, prefix, values=(None, None)):
    key = f"{prefix}pair_{uuid4().hex}"
    for side, value in enumerate(values):
        st.set_widget_value(f"{key}_{side}", value)
    return key


def clear_link(st, key):
    for side in range(2):
        name = f"{key}_{side}"
        st.session_state.pop(name, None)
        streamlit.session_state.pop(f"value:{st.scope}:{name}", None)


def clear_links(st):
    for key in st.session_state.pop("link_rows", []):
        clear_link(st, key)


def initialize_links(st, prefix, options):
    clear_links(st)
    pairs = options["pairs"]
    keys = [new_link(st, prefix, pair) for pair in pairs] or [new_link(st, prefix)]
    st.session_state["link_rows"] = keys
    span = options.get("span", ())
    st.set_widget_value(prefix + "use_span", bool(span))
    for name, value in zip(("start", "end"), span):
        st.set_widget_value(prefix + name, keys[pairs.index(value)])
    if not span:
        st.set_widget_value(prefix + "start", None)
        st.set_widget_value(prefix + "end", None)
    for side in ("left", "right"):
        st.session_state[prefix + side + "_source"] = options[side]
        st.set_widget_value(prefix + side + "_search", "")


def linked_choices(st, dataset, prefix, side, column):
    if not column:
        return ()
    key = prefix + side + "_search"
    def suggestions(query):
        cache = dataset.prepared.setdefault("linked_values", {})
        lookup = column, query
        if lookup not in cache:
            result = channel_state_suggestions(dataset, column, linked=True, search=query)
            if len(cache) >= 8:
                cache.pop(next(iter(cache)))
            cache[lookup] = result
        return cache[lookup]

    states = suggestions("")
    # Search the retained CSV for states beyond the preview limit.
    if states and states.limited:
        query = st.text_input(f"Search {column} across the CSV", key=key, max_chars=256)
        if query:
            states = suggestions(query)
        if states and states.limited:
            st.caption("Suggestions are limited. Narrow the search to find additional states.")
    return states.values if states else ()


def edit_linked_pairs(st, fields, prefix, dataset, report_time):
    def edit(name):
        return edit_parameter(st, fields[name], prefix, dataset.available, report_time)

    options = {"time": edit("time")}
    keys = st.session_state["link_rows"]
    try:
        available = prepared_result(dataset, dataset.frame, "linked_columns", lambda: linked_columns(dataset))
        if len(available) < 2:
            st.warning("This CSV needs two columns with text states.")
        suggestions = []
        for number, (side, area) in enumerate(zip(("left", "right"), st.columns(2))):
            with area:
                source_key = prefix + side + "_source"
                column = edit_parameter(st, fields[side], prefix, available, None)
                # Widget callbacks already stored the new choice when the dialog reruns.
                if st.session_state[source_key] != column:
                    st.session_state[source_key] = column
                    for key in keys:
                        st.set_widget_value(f"{key}_{number}", None)
                    st.set_widget_value(prefix + side + "_search", "")
                options[side] = column
                suggestions.append(linked_choices(st, dataset, prefix, side, column))
    except (ValueError, OSError) as error:
        st.error(f"Could not read linked states. {error}")
        if st.button("Cancel", key=prefix + "cancel_read"):
            dismiss_editor(st)
            st.rerun()
        st.stop()

    st.markdown("**Linked values**")
    pairs = {}
    for index, key in enumerate(keys, 1):
        left, right, remove = st.columns([2, 2, 1], vertical_alignment="bottom")
        values = []
        for side, area in enumerate((left, right)):
            with area:
                field = f"{key}_{side}"
                selected = st.session_state[field]
                choices = suggestions[side]
                # Preserve saved pairs when reopening against a subset of the source.
                if selected and selected not in choices:
                    choices = (*choices, selected)
                value = st.selectbox(f"Pair {index} · Value {side + 1}", choices, key=field,
                                     index=None, disabled=not choices)
                values.append(value or "")
        pairs[key] = tuple(values)
        with remove:
            if st.button("Remove", key=key + "_remove", disabled=len(keys) == 1):
                keys.remove(key)
                clear_link(st, key)
                st.rerun()
    if st.button("Add pair", key=prefix + "add_pair"):
        keys.append(new_link(st, prefix))
        st.rerun()
    options["pairs"] = tuple(pairs.values())
    options["require_all_pairs"] = st.checkbox(
        fields["require_all_pairs"].label, key=prefix + "require_all_pairs",
        help="A missing pair gives Cannot evaluate. Clear to check available pairs and skip spans with "
             "absent endpoints. At least one pair must then match. A one-sided change always fails.",
    )
    st.markdown("**Delay between columns**")
    for field, choices, area in zip(("direction", "mode"), (LinkedPair.directions, LinkedPair.modes), st.columns(2)):
        with area:
            options[field] = st.selectbox(fields[field].label, choices, key=prefix + field)
    options["maximum"] = edit("maximum").strip() or None
    st.caption("Blank or 0 ms requires simultaneous changes after both columns initialize.")
    options.update(span=(), duration=None, tolerance=None)
    if st.checkbox("Check time span between pairs", key=prefix + "use_span"):
        def label(key):
            return " ↔ ".join(pairs[key])

        endpoints = []
        for name, area in zip(("start", "end"), st.columns(2)):
            with area:
                selected = st.selectbox(f"{name.title()} pair", keys, key=prefix + name,
                                        index=None, format_func=label)
                endpoints.append(pairs.get(selected, ("", "")))
        options["span"] = tuple(endpoints)
        left, right = st.columns(2)
        with left:
            options["duration"] = edit("duration").strip() or None
        with right:
            options["tolerance"] = edit("tolerance").strip() or None
        st.caption("Each column must reach the first subsequent end within the expected span ± tolerance.")
    return options


def cached_channel_states(st, dataset, channel):
    if channel not in dataset.available:
        return None
    version, cache = st.session_state.get("state_suggestions", (None, {}))
    if version != dataset.version:
        cache = {}
        st.session_state["state_suggestions"] = dataset.version, cache
    if channel not in cache:
        result = channel_state_suggestions(dataset, channel)
        if len(cache) >= 16:
            cache.pop(next(iter(cache)))
        cache[channel] = result
    return cache[channel]


def edit_signal_value(st, field, prefix, suggestions):
    key = prefix + field.key
    draft = st.session_state[key]
    # Both widget types use the same draft, including when a starting field was hidden.
    st.set_widget_value(key, (draft or None) if suggestions is not None else (draft or ""))
    if suggestions is None:
        return st.text_input(field.label, key=key)
    return st.selectbox(
        field.label, suggestions.values, index=None, key=key, accept_new_options=True,
        placeholder="Select or type a value", help="Type a custom value and press Enter to use it.",
    ) or ""


def edit_trigger_response(st, fields, prefix, dataset, report_time):
    def edit(key):
        return edit_parameter(st, fields[key], prefix, dataset.available, report_time)

    options = {"time": edit("time")}
    for role, heading, conditions in (
        ("trigger", "Trigger — Channel 1", TRIGGER_CONDITIONS),
        ("response", "Response — Channel 2", RESPONSE_CONDITIONS),
    ):
        st.markdown(f"**{heading}**")
        channel_key = f"{role}_channel"
        condition_key = f"{role}_condition"
        start_key = f"{role}_start"
        with st.container(key=f"criteria-field-pair-{role}"):
            left, right = st.columns(2)
            with left:
                options[channel_key] = edit(channel_key)
            with right:
                options[condition_key] = st.selectbox(
                    fields[condition_key].label, list(conditions), format_func=conditions.__getitem__,
                    key=prefix + condition_key,
                )
        value_area = st.container()
        check_start = st.checkbox(
            f"Verify {role} starting value", key=prefix + "check_" + start_key,
            help=("Check this value on the first data row of the CSV." if role == "trigger"
                  else "Check this value on every trigger row, at 0 ms."),
        )
        state_match = options[condition_key] == "eq"
        suggestions = None
        with value_area:
            if state_match or check_start:
                try:
                    suggestions = cached_channel_states(st, dataset, options[channel_key])
                except (ValueError, OSError):
                    st.caption("CSV suggestions are unavailable. Enter a value manually.")
            value_key = f"{role}_value"
            options[value_key] = edit_signal_value(
                st, fields[value_key], prefix, suggestions if state_match else None,
            )
        options[start_key] = edit_signal_value(st, fields[start_key], prefix, suggestions) if check_start else None
        if suggestions is not None and suggestions.limited:
            st.caption("Some CSV values are omitted from suggestions. You can still enter them manually.")
    st.markdown("**Response timeframe**")
    # Hidden widgets can revert to their initial values. Restore the dialog draft
    # before rendering any timing widget, including after toggling tolerance.
    for name in ("timing_mode", "minimum_delay", "deadline", "expected_delay", "allow_tolerance", "delay_tolerance"):
        key = prefix + name
        st.set_widget_value(key, st.session_state[key])
    mode = st.segmented_control(
        "Timing mode", list(RESPONSE_TIMING_MODES), key=prefix + "timing_mode",
        format_func=RESPONSE_TIMING_MODES.__getitem__, required=True,
    )
    options["timing_mode"] = mode
    if mode == "range":
        with st.container(key="criteria-field-pair-response-delay"):
            left, right = st.columns(2)
            with left:
                options["minimum_delay"] = edit("minimum_delay")
            with right:
                options["deadline"] = edit("deadline")
    else:
        options["expected_delay"] = edit("expected_delay")
        tolerance_enabled = st.toggle("Allow tolerance", key=prefix + "allow_tolerance")
        options["delay_tolerance"] = edit("delay_tolerance") if tolerance_enabled else None
    try:
        with localcontext(prec=DECIMAL_PRECISION):
            interval = format_response_interval(*response_interval(options))
    except ValueError:
        pass  # The editor reports the validation error when applying the changes.
    else:
        st.caption(f"Accepted response interval · {interval}")
    return options


def dismiss_editor(st):
    st.session_state.pop("dialog", None)
    st.session_state.pop("preparation_preview", None)
    st.session_state.pop("combination_table", None)
    st.session_state.pop("combination_discovery", None)
    clear_links(st)
    clear_sequence_editor(st)
    clear_deletion_prompt(st)


def clear_deletion_prompt(st):
    st.session_state.pop("deletion_protection", None)
    key = st.session_state.pop("deletion_input_key", None)
    if key is not None:
        streamlit.session_state.pop(key, None)


def criterion_origins(st, draft):
    # The draft tracks original row positions, so renames do not count as
    # deletions and adding another row cannot conceal a removed saved row.
    origins = st.session_state.get("criterion_origins")
    if origins is None or len(origins) != len(draft.criteria):
        # Older live drafts may lack row origins. Treat unknown rows as
        # potentially published until the user loads or saves a fresh revision.
        unknown = -1 if st.session_state["base_suite"].criteria else None
        return (unknown,) * len(draft.criteria)
    return origins


def removed_criteria(st, draft):
    base = st.session_state["base_suite"]
    origins = set(criterion_origins(st, draft))
    return [rule.name for i, rule in enumerate(base.criteria) if i not in origins]


def commit_draft(st, draft, criteria, selected, *, origins=None):
    st.session_state["draft"] = replace(draft, criteria=tuple(criteria))
    if origins is not None:
        st.session_state["criterion_origins"] = tuple(origins)
    st.session_state["criteria_selection"] = selected
    st.session_state["criteria_table_revision"] = st.session_state.get("criteria_table_revision", 0) + 1
    dismiss_editor(st)
    st.rerun()


def open_remove(st, index):
    open_rule(st, index)
    st.session_state["dialog"] = "remove"
    st.session_state["confirm_remove"] = True


def add_criterion(st, draft, checked, store):
    rules = (*draft.criteria, checked)
    origins = criterion_origins(st, draft)
    base = st.session_state["base_suite"]
    if base.id == STARTER.id or base.revision == 0:
        # Built-in and unnamed suites cannot be published without a name.
        commit_draft(st, draft, rules, len(draft.criteria), origins=(*origins, None))
        return
    # Publish only the new row, never other pending edits or removals.
    # Use the original revision for optimistic concurrency control.
    written = store.save(base.name, (*base.criteria, checked), previous=base)
    st.session_state["base_suite"] = written
    message = f"Criterion saved to {written.name} (revision {written.revision})."
    if previous_notice := st.session_state.get("criterion_notice"):
        message = f"{previous_notice} {message}"
    st.session_state["criterion_notice"] = message
    commit_draft(st, replace(draft, revision=written.revision), rules, len(draft.criteria),
                 origins=(*origins, len(base.criteria)))


def change_criterion(st, draft, index, checked, store):
    """Persist only the selected saved row; keep unrelated legacy drafts private."""
    rules = list(draft.criteria)
    origins = list(criterion_origins(st, draft))
    base = st.session_state["base_suite"]
    origin = origins[index]
    deleting = checked is None
    shared = base.id != STARTER.id and base.revision != 0

    if shared and origin is not None:
        if not 0 <= origin < len(base.criteria):
            raise SuiteError("Reload the saved suite before changing a criterion with an unknown origin.")
        saved_rules = list(base.criteria)
        if deleting:
            saved_rules.pop(origin)
        else:
            saved_rules[origin] = checked
        if tuple(saved_rules) != base.criteria:
            # The store verifies the base revision atomically. Do not update
            # any session state until the write succeeds.
            written = store.save(base.name, saved_rules, previous=base)
            st.session_state["base_suite"] = written
            draft = replace(draft, revision=written.revision)
            verb = "removed from" if deleting else "saved to"
            message = f"Criterion {verb} {written.name} (revision {written.revision})."
            if previous_notice := st.session_state.get("criterion_notice"):
                message = f"{previous_notice} {message}"
            st.session_state["criterion_notice"] = message

    if deleting:
        rules.pop(index)
        origins.pop(index)
        if shared and origin is not None:
            # Remaining origin indices refer to the new saved revision.
            origins = [i - 1 if i is not None and i > origin else i for i in origins]
        selected = min(index, len(rules) - 1) if rules else None
    else:
        rules[index] = checked
        selected = index
    commit_draft(st, draft, rules, selected, origins=origins)


def rule_editor(st, draft, dataset, store):
    index = st.session_state["editor_index"]
    adding = index is None
    rules = list(draft.criteria)
    with st.container(key="criteria-editor"):
        if st.session_state["confirm_remove"]:
            origins = criterion_origins(st, draft)
            shared = draft.id != STARTER.id and draft.revision != 0 and origins[index] is not None
            destination = "the shared suite for everyone on this server" if shared else "this suite draft"
            st.text(f'Remove “{rules[index].name}” from {destination}?')
            # Check authorization immediately before removing a published or
            # built-in row, even if it was renamed in a legacy draft.
            prompt = deletion_prompt(st) if origins[index] is not None else None
            with st.container(horizontal=True):
                if st.button("Confirm removal", type="primary"):
                    try:
                        if prompt is not None:
                            confirm_deletion(prompt)
                        change_criterion(st, draft, index, None, store)
                    except ValueError as error:
                        st.error(str(error))
                if st.button("Keep criterion"):
                    if st.session_state["dialog"] == "remove":
                        dismiss_editor(st)
                    else:
                        st.session_state["confirm_remove"] = False
                        clear_deletion_prompt(st)
                    st.rerun()
            return

        if adding:
            if draft.id == STARTER.id or draft.revision == 0:
                st.caption("Save as a named suite to persist criteria in this draft.")
            else:
                st.caption("Adding saves the new criterion to the shared suite immediately. Other draft changes stay unsaved.")
            kind = st.selectbox("Criterion template", ADD_TEMPLATES, format_func=lambda key: RULES[key].label,
                                key="criterion_template")
        else:
            kind = rules[index].kind
            st.markdown(f"**{RULES[kind].label}**")
            if draft.id != STARTER.id and draft.revision != 0 and criterion_origins(st, draft)[index] is not None:
                st.caption("Applying changes immediately saves this criterion to the shared suite.")
            else:
                st.caption("Changes to this draft require a named suite save.")
        if kind != "custom":
            st.session_state.pop("preparation_preview", None)
        if kind in EXAMPLES:
            st.caption(EXAMPLES[kind])

        prefix = f"criterion_{kind}_"
        initialized = st.session_state["initialized_templates"]
        if kind not in initialized:
            # Inactive template widgets may be discarded between dialog reruns.
            initialize_rule_fields(st, replace(default_criterion(kind), name="") if adding else rules[index], prefix)
            initialized.add(kind)
        name = st.text_input("Criterion name", key=prefix + "name", max_chars=120)
        # A name is required to save, but users can preview or test settings
        # before choosing one.
        preview_name = name if name.strip() else RULES[kind].label
        options = edit_parameters(st, kind, prefix, dataset)
        enabled = st.checkbox("Enabled for verification", key=prefix + "enabled")
        preview_slot = st.empty() if kind != "custom" else None
        notice = st.empty()
        with st.container(horizontal=True, vertical_alignment="center"):
            test_requested = kind == "custom" and st.button(
                "Test criterion", help="Test the assertion and show any print output."
            )
            apply_requested = st.button("Add to suite" if adding else "Apply changes", type="primary")
            if st.button("Cancel"):
                dismiss_editor(st)
                st.rerun()
            if not adding and st.button("Remove criterion", type="tertiary"):
                st.session_state["confirm_remove"] = True
                st.rerun()

        if test_requested:
            with notice.container():
                preview_custom_criterion(st, dataset, Criterion(preview_name, kind, options, enabled))
            return
        if kind == "custom" and not apply_requested:
            return
        removed_prints = False
        try:
            if kind == "custom":
                cleaned = strip_debug_prints(options["preparation"])
                removed_prints = cleaned != options["preparation"]
                options["preparation"] = cleaned
            checked = validate_criterion(Criterion(preview_name, kind, options, enabled))
        except ValueError as error:
            checked = None
            error_message = str(error)
        else:
            if not name.strip():
                error_message = "Enter a criterion name."
            else:
                duplicate = any(i != index and rule.name.casefold() == checked.name.casefold()
                                for i, rule in enumerate(rules))
                error_message = "Criterion names must be unique within a suite." if duplicate else ""

        if preview_slot is not None:
            with preview_slot.container():
                if kind == "transitions":
                    with st.container(key="criteria-preview"):
                        st.markdown("**Channel sequence**")
                        st.text(" → ".join(options["channels"]) or "Choose channels to preview the sequence.")
                elif checked is not None:
                    with st.container(key="criteria-preview"):
                        st.markdown("**Accepted interval**" if kind == "sampling" else "**Expected condition**")
                        st.text(expected_condition(checked))

        if apply_requested and not error_message:
            if removed_prints:
                st.session_state["criterion_notice"] = "Debug print() statements were removed from the criterion."
            try:
                if adding:
                    add_criterion(st, draft, checked, store)
                else:
                    change_criterion(st, draft, index, checked, store)
            except ValueError as error:
                # The editor stays open and no draft state has changed.
                st.session_state.pop("criterion_notice", None)
                with notice.container():
                    st.error(str(error))
        if apply_requested and error_message:
            with notice.container():
                if kind == "custom":
                    st.error("Check the criterion settings.")
                    st.text(error_message)
                else:
                    st.error(error_message)


def open_save(st, draft, *, copy):
    st.set_widget_value("suite_name", "" if copy else draft.name)
    st.session_state["dialog"] = "copy" if copy else "save"


def deletion_prompt(st):
    protected = deletion_password() is not None
    previous = st.session_state.get("deletion_protection", protected)
    st.session_state["deletion_protection"] = protected
    changed = previous != protected
    if changed:
        st.warning("Password protection changed. Please review and confirm again.")
    if not protected:
        st.warning("Deletion password protection is off. Confirm only if you want to proceed.")
        return "", protected, changed
    # Use a plain widget so the password is never copied into persistent page values.
    key = st.session_state.setdefault("deletion_input_key", f"criteria-password:{uuid4().hex}")
    password = streamlit.text_input("Deletion password", type="password", key=key)
    return password, protected, changed


def confirm_deletion(prompt):
    password, protected, changed = prompt
    if changed:
        raise SuiteError("Password protection changed. Please confirm again.")
    authorize_deletion(password, protected)


def suite_editor(st, draft, store, *, copy):
    with st.container(key="criteria-editor"):
        st.caption("Saved suites are available to other sessions on this server." if copy
                   else f"Save the draft as a new revision of {draft.name}.")
        name = st.text_input("Shared suite name", key="suite_name", max_chars=120)
        removed = [] if copy else removed_criteria(st, draft)
        prompt = None
        if removed:
            st.text("Saving removes these criteria for everyone on this server:")
            for criterion in removed:
                st.text(criterion)
            prompt = deletion_prompt(st)
        notice = st.empty()
        with st.container(horizontal=True):
            if st.button("Save new suite" if copy else "Save changes", type="primary"):
                try:
                    if prompt is not None:
                        confirm_deletion(prompt)
                    written = store.save(name, draft.criteria,
                                         previous=None if copy else st.session_state["base_suite"])
                except ValueError as error:
                    notice.error(str(error))
                else:
                    st.session_state["saved_suite"] = written.id
                    dismiss_editor(st)
                    st.rerun()
            if st.button("Cancel"):
                dismiss_editor(st)
                st.rerun()


def delete_suite_editor(st, store):
    base = st.session_state["base_suite"]
    st.text(f'Delete “{base.name}” (revision {base.revision})?')
    st.caption("This removes the saved suite for everyone on this server and discards your draft.")
    prompt = deletion_prompt(st)
    with st.container(horizontal=True):
        if st.button("Confirm deletion", type="primary"):
            try:
                confirm_deletion(prompt)
                store.delete(base)
            except SuiteError as error:
                st.error(str(error))
            else:
                st.session_state["saved_suite"] = STARTER.id
                dismiss_editor(st)
                st.rerun()
        if st.button("Cancel"):
            dismiss_editor(st)
            st.rerun()
