"""Focused dialogs for changes to a criteria suite."""
from dataclasses import replace

from framework.criteria import RULES, Criterion, default_criterion, expected_condition, validate_criterion

EXAMPLES = {
    "sampling": "Check the gap between consecutive timestamps. A 10 ms target with 10% tolerance accepts 9–11 ms.",
    "transitions": "Check the order and delay between state changes, such as Power_2 turning on 200 ms after Power_1.",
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
