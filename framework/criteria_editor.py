"""Focused dialogs for changes to a criteria suite."""
from dataclasses import replace
from decimal import localcontext

from framework.criteria import (DECIMAL_PRECISION, RESPONSE_CONDITIONS, RESPONSE_TIMING_MODES, RULES,
                                TRIGGER_CONDITIONS, Criterion, channel_state_suggestions, default_criterion,
                                expected_condition, format_response_interval, response_interval,
                                validate_criterion)

EXAMPLES = {
    "sampling": "Check the gap between consecutive timestamps. A 10 ms target with 10% tolerance accepts 9–11 ms.",
    "transitions": "Check the order and delay between state changes, such as Power_2 turning on 200 ms after Power_1.",
    "trigger_response": "Check whether one channel responds within a time limit each time another channel triggers.",
    "range": "Check every reading against inclusive limits. Optionally require a reading within a narrower range.",
    "allowed": "Allow OFF, ON, and FAULT while requiring OFF and ON to appear at least once.",
}
FIELD_PAIRS = {"target": "tolerance", "before": "after", "lower": "upper",
               "expected_lower": "expected_upper"}


def open_rule(st, index=None):
    st.session_state["dialog"] = "add" if index is None else "edit"
    st.session_state["editor_index"] = index
    st.session_state["confirm_remove"] = False
    st.session_state["initialized_templates"] = set()
    if index is None:
        st.set_widget_value("criterion_template", next(iter(RULES)))


def initialize_rule_fields(st, rule, prefix):
    st.set_widget_value(prefix + "name", rule.name)
    st.set_widget_value(prefix + "enabled", rule.enabled)
    if rule.kind == "range":
        st.set_widget_value(prefix + "require_expected_range", rule.options.get("expected_lower") is not None)
    for field in RULES[rule.kind].parameters:
        value = rule.options.get(field.key, field.default)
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
    if kind == "trigger_response":
        return edit_trigger_response(st, fields, prefix, dataset, report_time)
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


def commit_draft(st, draft, criteria, selected):
    st.session_state["draft"] = replace(draft, criteria=tuple(criteria))
    st.session_state["criteria_selection"] = selected
    st.session_state["criteria_table_revision"] = st.session_state.get("criteria_table_revision", 0) + 1
    dismiss_editor(st)
    st.rerun()


def rule_editor(st, draft, dataset):
    index = st.session_state["editor_index"]
    adding = index is None
    rules = list(draft.criteria)
    with st.container(key="criteria-editor"):
        if st.session_state["confirm_remove"]:
            st.text(f'Remove “{rules[index].name}” from this suite draft?')
            with st.container(horizontal=True):
                if st.button("Confirm removal", type="primary"):
                    rules.pop(index)
                    commit_draft(st, draft, rules, min(index, len(rules) - 1))
                if st.button("Keep criterion"):
                    st.session_state["confirm_remove"] = False
                    st.rerun()
            return

        if adding:
            kind = st.selectbox("Criterion template", list(RULES), format_func=lambda key: RULES[key].label,
                                key="criterion_template")
        else:
            kind = rules[index].kind
            st.markdown(f"**{RULES[kind].label}**")
        if kind in EXAMPLES:
            st.caption(EXAMPLES[kind])

        prefix = f"criterion_{kind}_"
        initialized = st.session_state["initialized_templates"]
        if kind not in initialized:
            # Inactive template widgets may be discarded between dialog reruns.
            initialize_rule_fields(st, default_criterion(kind) if adding else rules[index], prefix)
            initialized.add(kind)
        name = st.text_input("Criterion name", key=prefix + "name", max_chars=120)
        options = edit_parameters(st, kind, prefix, dataset)
        enabled = st.checkbox("Enabled for verification", key=prefix + "enabled")
        candidate = Criterion(name, kind, options, enabled)
        try:
            checked = validate_criterion(candidate)
        except ValueError as error:
            checked = None
            error_message = str(error)
        else:
            duplicate = any(i != index and rule.name.casefold() == checked.name.casefold()
                            for i, rule in enumerate(rules))
            error_message = "Criterion names must be unique within a suite." if duplicate else ""

        if kind == "transitions":
            with st.container(key="criteria-preview"):
                st.markdown("**Channel sequence**")
                st.text(" → ".join(options["channels"]) or "Choose channels to preview the sequence.")
        elif checked is not None:
            with st.container(key="criteria-preview"):
                st.markdown("**Accepted interval**" if kind == "sampling" else "**Expected condition**")
                st.text(expected_condition(checked))

        notice = st.empty()
        with st.container(horizontal=True, vertical_alignment="center"):
            if st.button("Add to suite" if adding else "Apply changes", type="primary"):
                if error_message:
                    notice.error(error_message)
                elif adding:
                    commit_draft(st, draft, [*rules, checked], len(rules))
                elif checked != rules[index]:
                    rules[index] = checked
                    commit_draft(st, draft, rules, index)
                else:
                    dismiss_editor(st)
                    st.rerun()
            if st.button("Cancel"):
                dismiss_editor(st)
                st.rerun()
            if not adding and st.button("Remove criterion", type="tertiary", disabled=len(rules) <= 1,
                                        help="A suite needs at least one criterion." if len(rules) <= 1 else None):
                st.session_state["confirm_remove"] = True
                st.rerun()


def open_save(st, draft, *, copy):
    st.set_widget_value("suite_name", "" if copy else draft.name)
    st.session_state["dialog"] = "copy" if copy else "save"


def suite_editor(st, draft, store, *, copy):
    with st.container(key="criteria-editor"):
        st.caption("Saved suites are available to other sessions on this server." if copy
                   else f"Save the draft as a new revision of {draft.name}.")
        name = st.text_input("Shared suite name", key="suite_name", max_chars=120)
        notice = st.empty()
        with st.container(horizontal=True):
            if st.button("Save new suite" if copy else "Save changes", type="primary"):
                try:
                    written = store.save(name, draft.criteria, previous=None if copy else draft)
                except ValueError as error:
                    notice.error(str(error))
                else:
                    st.session_state["saved_suite"] = written.id
                    dismiss_editor(st)
                    st.rerun()
            if st.button("Cancel"):
                dismiss_editor(st)
                st.rerun()
