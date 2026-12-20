"""On-demand dialogs for the shared dictionary and session-local column search."""

from pathlib import Path
import re
from uuid import uuid4

import streamlit

from framework.column_associations import (
    AssociationError, AssociationStore, association_values, requires_confirmation,
    resolve_columns, search_columns,
)


def close_dialog(state):
    for key in ("association_dialog", "association_token", "association_form", "association_base",
                "association_preview", "association_protection", "association_draft",
                "association_focus_pending", "association_checked"):
        state.pop(key, None)


def open_dialog(state, mode):
    close_dialog(state)
    state["association_dialog"] = mode
    state["association_token"] = uuid4().hex
    state["association_form"] = uuid4().hex
    if mode == "search":
        state["association_focus_pending"] = True


def _prefix(st):
    # Dialog drafts are ephemeral, including the password. The prefix also lets
    # the existing dataset replacement cleanup clear the draft widget state.
    return f"widget:{st.scope}:association:{st.session_state['association_form']}"


def _names(st, label, values):
    if values:
        st.caption(f"{label} ({len(values)})")
        st.text(", ".join(values))


def _column_label(name):
    # Checkbox labels support Markdown. Escape punctuation so CSV headers remain literal.
    if re.fullmatch(r"[^\W_](?:\w*[^\W_])?", name):
        return name
    return re.sub(r"([\\`*_{}\[\]()<>#+.!|~:$-])", r"\\\1", name)


def _checkbox_picker(st, prefix, options, append_columns):
    state = st.session_state
    eligible = set(options)
    checked = [name for name in state.get("association_checked", []) if name in eligible]
    state["association_checked"] = checked
    if not options:
        st.info("No additional columns are available to add.")
        return

    term = streamlit.text_input(
        "Filter columns", key=f"{prefix}:filter", placeholder="Type part of a column name",
    ).strip().casefold()
    st.caption("Press Enter to apply the column filter. Checked columns stay selected.")
    visible = [name for name in options if term in name.casefold()]
    visible_set = set(visible)
    checked_set = set(checked)
    hidden = len(checked_set - visible_set)
    summary = f"{len(visible)} of {len(options)} shown · {len(checked)} selected"
    if hidden:
        summary += f" · {hidden} hidden by filter"
    st.caption(summary)

    def toggle(name, key):
        # Widget state can be removed when a column is filtered out. Keep an
        # independent ordered draft containing both visible and hidden checks.
        current = state["association_checked"]
        if streamlit.session_state[key]:
            if name not in current:
                state["association_checked"] = [*current, name]
        else:
            state["association_checked"] = [column for column in current if column != name]

    if visible:
        with st.container(
            key="semantic-search-checklist", border=True,
            height=220 if len(visible) > 6 else "content", gap="xxsmall",
        ):
            for name in visible:
                key = f"{prefix}:checked:{name}"
                value = name in checked_set
                if streamlit.session_state.get(key) != value:
                    streamlit.session_state[key] = value
                streamlit.checkbox(_column_label(name), key=key, on_change=toggle,
                                    args=(name, key), width="stretch", wrap=True)
    else:
        st.info("No columns match this filter.")

    def select_visible():
        state["association_checked"] = list(dict.fromkeys([*state["association_checked"], *visible]))

    with st.container(horizontal=True):
        streamlit.button(
            f"Select all filtered ({len(visible)})" if term else f"Select all ({len(visible)})",
            key=f"{prefix}:select-all", disabled=not (visible_set - checked_set),
            on_click=select_visible,
        )
        add = streamlit.button(f"Add selected ({len(checked)})", key=f"{prefix}:add",
                               type="primary", disabled=not checked)
    if add:
        append_columns(checked)
        close_dialog(state)
        st.rerun()


def search_dialog(st, rows, headers, loaded, selectable, append_columns):
    state = st.session_state
    prefix = _prefix(st)
    # Supply the dictionary keys once per dialog rerun. The native combobox
    # filters its suggestions in the browser as the user types.
    unique_keys = {}
    for row in rows:
        for key in row.keys:
            unique_keys.setdefault(key.casefold(), key)
    keys = sorted(unique_keys.values(), key=str.casefold)
    query = streamlit.selectbox(
        "Search association keys", keys, index=None, key=f"{prefix}:query",
        placeholder="e.g. position or height", filter_mode="contains",
        accept_new_options=True,
        on_change=lambda: streamlit.session_state.update({f"{prefix}:filter": ""}),
    ) or ""
    if state.pop("association_focus_pending", False):
        # Streamlit has no native autofocus option. Wait for the dialog's initial
        # focus handling to finish, then focus the input without stealing focus on reruns.
        streamlit.html("""
            <script>
            setTimeout(() => {
                const input = document.querySelector('.st-key-semantic-search input[placeholder="e.g. position or height"]');
                const dialog = input?.closest('[role="dialog"]');
                // Only move focus if the dialog has not already received user interaction.
                if (dialog && (document.activeElement === dialog || document.activeElement === document.body)) {
                    input.focus({preventScroll: true});
                }
            }, 150);
            </script>
        """, unsafe_allow_javascript=True)
    st.caption("Choose a suggestion or press Enter to search all matching keys. "
               "The dropdown's Add option searches your text.")
    if not rows:
        state.pop("association_checked", None)
        st.info("The dictionary is empty. Open Manage associations to add your first row.")
        return
    folded_query = query.strip().casefold()
    if not folded_query:
        state.pop("association_checked", None)
        return
    names = search_columns(rows, query)
    if not names:
        state.pop("association_checked", None)
        st.info("No dictionary matches. You can add a new association in Manage associations.")
        return
    matches = resolve_columns(names, headers, loaded)
    choices = {}
    if matches.ambiguous:
        st.warning("Several CSV headers differ only in capitalization. Choose the intended header.")
        for name, candidates in matches.ambiguous:
            choices[name] = streamlit.selectbox(
                f"Resolve {name}", candidates, index=None, key=f"{prefix}:resolve:{name}",
            )
        matches = resolve_columns(names, headers, loaded, choices)

    selected = set(state["selected_columns_ordered"])
    selectable = set(selectable)
    options = [name for name in matches.loaded if name in selectable and name not in selected]
    with st.container(key="semantic-search-info", gap="xxsmall"):
        _names(st, "Matching keys", [key for key in keys if folded_query in key.casefold()])
        st.markdown(f"**{len(options)} columns available to add**")
        _names(st, "Already displayed", [name for name in matches.loaded if name in selected])
        _names(st, "Loaded but unavailable in this table",
               [name for name in matches.loaded if name not in selectable and name not in selected])
        _names(st, "In CSV but not loaded", matches.unloaded)
        if matches.unloaded:
            st.caption("To load these fields, use Additional columns on the Load CSV page.")
        _names(st, "Missing from CSV", matches.missing)
    _checkbox_picker(st, prefix, options, append_columns)


def _row_label(row):
    return f"{', '.join(row.keys)} → {', '.join(row.columns)}"


def _reset_form(state, base):
    state["association_base"] = base
    state["association_form"] = uuid4().hex
    state.pop("association_preview", None)
    state.pop("association_protection", None)
    state.pop("association_draft", None)


def _offer_reload(st, base, latest):
    if base is None or (latest is not None and latest.revision == base.revision):
        return False
    st.warning("This row changed or was deleted by another user. Reload before saving.")
    if latest is not None:
        _names(st, "Current search keys", latest.keys)
        _names(st, "Current associated columns", latest.columns)
    if st.button("Reload row"):
        _reset_form(st.session_state, latest)
        st.session_state["association_token"] = uuid4().hex
        st.rerun()
    return True


def _confirm_edit(st, store, base, preview):
    state = st.session_state
    keys, columns = preview
    deleting = not keys
    protected = deleting or requires_confirmation(base, keys, columns)
    if deleting:
        st.warning("Delete this shared dictionary row?")
    else:
        st.markdown("**Review the dictionary row**")
        _names(st, "Search keys", keys)
        _names(st, "Associated columns", columns)
    if protected:
        _names(st, "Removed keys", [key for key in base.keys if key not in keys])
        _names(st, "Removed columns", [name for name in base.columns if name not in columns])
        from framework.criteria_store import deletion_password

        current_protection = deletion_password() is not None
        # The expected protection is captured when this confirmation first appears.
        # If the file becomes valid or invalid before submission, require a fresh review.
        if "association_protection" not in state:
            state["association_protection"] = current_protection
        expected = state["association_protection"]
        changed = expected != current_protection
        if changed:
            st.warning("Password protection changed. Review this change again.")
        elif not expected:
            st.warning("Deletion password protection is off. Confirm only if you want to proceed.")
        password = streamlit.text_input(
            "Deletion password", type="password", key=f"{_prefix(st)}:password",
        ) if current_protection else ""
    else:
        expected, changed, password = None, False, ""

    with st.container(horizontal=True):
        confirm = st.button("Confirm delete" if deleting else "Confirm save", type="primary",
                            disabled=changed)
        back = st.button("Back to edit")
    if confirm:
        try:
            if deleting:
                store.delete(base, password=password, expected_protection=expected)
            else:
                store.save(keys, columns, previous=base, password=password, expected_protection=expected)
        except AssociationError as error:
            st.error(str(error))
        else:
            state["association_notice"] = "Dictionary row deleted." if deleting else "Dictionary row saved."
            close_dialog(state)
            st.rerun()
    if back:
        state["association_draft"] = preview if not deleting else (base.keys, base.columns)
        state.pop("association_preview", None)
        state.pop("association_protection", None)
        # A new form identity clears the password and restores the reviewed draft.
        state["association_form"] = uuid4().hex
        st.rerun()


def manage_dialog(st, store, rows, headers):
    state = st.session_state
    base = state.get("association_base")
    by_id = {row.id: row for row in rows}
    if "association_preview" in state:
        if base and _offer_reload(st, base, by_id.get(base.id)):
            return
        _confirm_edit(st, store, base, state["association_preview"])
        return

    st.caption("Saved keys and column names are shared with everyone on this server.")
    latest = by_id.get(base.id) if base else None
    if base and base.id not in by_id:
        by_id[base.id] = base
    labels = {id_: f"{index}. {_row_label(row)}"
              for index, (id_, row) in enumerate(by_id.items(), start=1)}
    row_key = f"widget:{st.scope}:association-row:{state['association_token']}"
    row_id = streamlit.selectbox(
        "Dictionary row", ["", *by_id],
        index=list(by_id).index(base.id) + 1 if base else 0,
        format_func=lambda id_: labels[id_] if id_ else "Add a new row",
        key=row_key,
    )
    if row_id != (base.id if base else ""):
        base = by_id.get(row_id)
        _reset_form(state, base)
        latest = base
    if _offer_reload(st, base, latest):
        return

    prefix = _prefix(st)
    draft_keys, draft_columns = state.get("association_draft", (base.keys, base.columns) if base else ((), ()))
    keys_text = streamlit.text_input("Association keys", value=", ".join(draft_keys),
                                     key=f"{prefix}:keys", placeholder="position, location")
    # Include saved names even if they are absent from the editor's current CSV.
    options = list(dict.fromkeys([*headers, *(base.columns if base else ()), *draft_columns]))
    picked = streamlit.multiselect(
        "Find CSV columns or edit saved columns", options,
        default=list(draft_columns), key=f"{prefix}:columns", filter_mode="contains",
    )
    typed = streamlit.text_area(
        "Additional column names (one per line)", key=f"{prefix}:typed",
        placeholder="s_pos_lon\ns_pos_lat\ns_pos_alt",
        help="Use exact CSV spelling, including capitalization and spaces. Names may be absent from this CSV.",
    )
    with st.container(horizontal=True):
        preview = st.button("Review and save", type="primary")
        delete = base is not None and st.button("Delete row")
    if preview:
        try:
            keys, columns = association_values(
                [key.strip() for key in keys_text.split(",") if key.strip()],
                [*picked, *(name for name in typed.splitlines() if name.strip())],
            )
        except AssociationError as error:
            st.error(str(error))
        else:
            state["association_preview"] = (keys, columns)
            st.rerun()
    if delete:
        state["association_preview"] = ((), ())
        st.rerun()


def render_association_controls(st, headers, loaded, selectable, append_columns):
    state = st.session_state
    # A preset dialog and the association dialog cannot be open simultaneously.
    if state.get("preset_dialog") is not None:
        return
    with st.container(horizontal=True):
        pending_order = state.get("pending_column_order") is not None
        if st.button("Semantic search", disabled=pending_order,
                     help="Find columns by association key. Resolve a pending anchor change first."):
            open_dialog(state, "search")
        if st.button("Manage associations"):
            open_dialog(state, "manage")
    notice = state.pop("association_notice", None)
    if notice:
        st.success(notice)
    mode = state.get("association_dialog")
    if mode is None:
        return

    @st.dialog("Semantic search" if mode == "search" else "Manage associations",
               width="medium" if mode == "search" else "large",
               on_dismiss=lambda: close_dialog(state))
    def dialog():
        store = AssociationStore()
        try:
            rows = store.list()
        except AssociationError as error:
            st.error(str(error))
            return
        if mode == "search":
            streamlit.html(Path(__file__).with_name("semantic_search.css"))
            with st.container(key="semantic-search", gap="xsmall"):
                search_dialog(st, rows, headers, loaded, selectable, append_columns)
        else:
            manage_dialog(st, store, rows, headers)
        if st.button("Close", key="close_association_dialog"):
            close_dialog(state)
            st.rerun()

    dialog()
