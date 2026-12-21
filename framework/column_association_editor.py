"""On-demand dialogs for the shared dictionary and session-local column search."""

from dataclasses import dataclass
from pathlib import Path
import re
from uuid import uuid4

import streamlit

from framework.column_associations import (
    Association, AssociationError, AssociationStore, association_values, requires_confirmation,
    resolve_columns, search_columns,
)


def _live_column_filter():
    # Register lazily with the active Streamlit runtime. The definition is
    # identical across reruns and contains no session data.
    return streamlit.components.v2.component(
        "association_live_column_filter",
        html="""
            <label for="column-filter">Find columns in this CSV</label>
            <input id="column-filter" type="text" placeholder="Filter by column name" autocomplete="off">
        """,
        css="""
            label {
                display: block;
                color: #1e293b;
                font: 650 .875rem var(--st-font, sans-serif);
                margin-bottom: .5rem;
            }
            input {
                box-sizing: border-box;
                width: 100%;
                min-height: 40px;
                background: #fff;
                color: #0f172a;
                border: 2px solid #64748b;
                border-radius: .45rem;
                padding: .45rem .75rem;
                font: 16px var(--st-font, sans-serif);
            }
            input::placeholder { color: #475569; opacity: 1; }
            input:focus { outline: 2px solid #1d4ed8; outline-offset: 2px; }
        """,
        js="""
            export default function ({data, parentElement, setStateValue}) {
                const input = parentElement.querySelector("input");
                // Each new draft/form gets a new component key. Keep the browser's
                // current text and caret when a previous filter update rerenders it.
                if (input.dataset.initialized !== "true") {
                    input.value = data.value;
                    input.dataset.initialized = "true";
                    input.lastSent = data.value;
                }
                const publish = () => {
                    clearTimeout(input.filterTimer);
                    if (input.isConnected && input.value !== input.lastSent) {
                        input.lastSent = input.value;
                        setStateValue("value", input.value);
                    }
                };
                input.oninput = event => {
                    clearTimeout(input.filterTimer);
                    if (!event.isComposing) input.filterTimer = setTimeout(publish, 120);
                };
                input.oncompositionend = publish;
                input.onblur = publish;
            }
        """,
    )


def close_dialog(state):
    # Passwords belong to the confirmation widget only, never to a saved draft.
    if state.get("association_form"):
        streamlit.session_state.pop(
            f"widget:{state.scope}:association:{state['association_form']}:password", None,
        )
    for key in ("association_dialog", "association_token", "association_form",
                "association_preview", "association_protection", "association_drafts",
                "association_active", "association_manage_mode", "association_edit_row",
                "association_focus_pending", "association_checked"):
        state.pop(key, None)


def open_dialog(state, mode):
    close_dialog(state)
    state["association_dialog"] = mode
    state["association_token"] = uuid4().hex
    state["association_form"] = uuid4().hex
    state["association_focus_pending"] = True


def _focus_initial_field(state):
    if not state.pop("association_focus_pending", False):
        return
    # Focus only on opening. Let the dialog finish its initial focus handling
    # and respect any interaction the user has already started.
    streamlit.html("""
        <script>
        setTimeout(() => {
            const input = document.querySelector(
                '.st-key-semantic-search input[placeholder="e.g. position or height"], ' +
                '.st-key-manage-associations input[placeholder="position, location"]'
            );
            const dialog = input?.closest('[role="dialog"]');
            if (dialog && (document.activeElement === dialog || document.activeElement === document.body)) {
                input.focus({preventScroll: true});
            }
        }, 150);
        </script>
    """, unsafe_allow_javascript=True)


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
    _focus_initial_field(state)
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
    examples = ", ".join(row.columns[:2]) + (" …" if len(row.columns) > 2 else "")
    return f"{', '.join(row.keys)} · {len(row.columns)} columns · {examples}"


@dataclass
class AssociationDraft:
    base: Association | None
    keys_text: str
    picked: list[str]
    typed: str = ""
    filter_text: str = ""
    page: int = 0

    @classmethod
    def from_row(cls, row):
        return cls(row, ", ".join(row.keys) if row else "", list(row.columns) if row else [])

    @property
    def dirty(self):
        return (self.keys_text != (", ".join(self.base.keys) if self.base else "")
                or self.picked != (list(self.base.columns) if self.base else [])
                or bool(self.typed))

    def values(self):
        return association_values(
            [key.strip() for key in self.keys_text.split(",") if key.strip()],
            [*self.picked, *(name for name in self.typed.splitlines() if name.strip())],
        )


def _reset_form(state):
    state["association_form"] = uuid4().hex
    state.pop("association_preview", None)
    state.pop("association_protection", None)


def _offer_reload(st, draft, latest):
    base = draft.base
    if base is None or (latest is not None and latest.revision == base.revision):
        return False
    st.warning("This row changed or was deleted by another user. Reload before saving.")
    if latest is not None:
        _names(st, "Current search keys", latest.keys)
        _names(st, "Current associated columns", latest.columns)
    if st.button("Reload row"):
        state = st.session_state
        streamlit.session_state.pop(f"{_prefix(st)}:password", None)
        drafts = state["association_drafts"]
        if latest is not None:
            drafts[base.id] = AssociationDraft.from_row(latest)
        else:
            drafts.pop(base.id, None)
            state["association_edit_row"] = None
            state["association_active"] = None
        _reset_form(state)
        state["association_token"] = uuid4().hex
        st.rerun()
    return True


def _confirm_edit(st, store, draft, preview):
    state = st.session_state
    base = draft.base
    keys, columns = preview
    deleting = not keys
    protected = deleting or requires_confirmation(base, keys, columns)
    with st.container(key="manage-association-review", gap="xxsmall"):
        if deleting:
            st.warning("Delete this shared dictionary row?")
        else:
            st.markdown("**Review the dictionary row**")
            _names(st, "Search keys", keys)
            _names(st, "Associated columns", columns)
            if base is not None:
                _names(st, "Added keys", [key for key in keys if key not in base.keys])
                _names(st, "Added columns", [name for name in columns if name not in base.columns])
        if base is not None:
            _names(st, "Removed keys", [key for key in base.keys if key not in keys])
            _names(st, "Removed columns", [name for name in base.columns if name not in columns])
        st.caption("Confirming updates the shared dictionary for everyone.")
    if protected:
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
            drafts = state["association_drafts"]
            drafts.pop(state["association_active"], None)
            remaining = [row_id for row_id, item in drafts.items() if item.dirty]
            if remaining:
                # Continue with another unfinished draft after a successful save or deletion.
                next_id = remaining[0]
                state["association_active"] = next_id
                state["association_manage_mode"] = "Edit existing" if next_id else "Add new"
                if next_id:
                    state["association_edit_row"] = next_id
                elif deleting:
                    state["association_edit_row"] = None
                streamlit.session_state.pop(f"{_prefix(st)}:password", None)
                _reset_form(state)
                state["association_token"] = uuid4().hex
            else:
                close_dialog(state)
            st.rerun()
    if back:
        streamlit.session_state.pop(f"{_prefix(st)}:password", None)
        # The draft still contains the original fields, including manual text.
        _reset_form(state)
        st.rerun()


def _manage_column_picker(st, draft, headers, prefix):
    # Include exact saved names that are absent from the current CSV.
    options = list(dict.fromkeys([*(draft.base.columns if draft.base else ()), *headers, *draft.picked]))
    filter_key = f"{prefix}:filter"

    def update_filter():
        value = streamlit.session_state.get(filter_key, {}).get("value", draft.filter_text)
        if isinstance(value, str) and value != draft.filter_text:
            draft.filter_text = value
            draft.page = 0

    # The component emits text changes from the browser without Enter.
    # Keep the draft current even if a mode switch arrives in the same rerun.
    update_filter()
    _live_column_filter()(
        key=filter_key, data={"value": draft.filter_text},
        default={"value": draft.filter_text}, on_value_change=update_filter,
    )
    st.caption("Filter as you type. Check columns from the full CSV, including unloaded fields. "
               "Saved names absent from this CSV are also listed.")
    term = draft.filter_text.strip().casefold()
    matches = [name for name in options if term in name.casefold()]
    checked = set(draft.picked)
    hidden = len(checked.difference(matches))
    # Bound the number of widgets for wide engineering datasets.
    page_size = 48
    page_count = max(1, (len(matches) + page_size - 1) // page_size)
    draft.page = min(draft.page, page_count - 1)
    start = draft.page * page_size
    visible = matches[start:start + page_size]
    summary = f"{len(matches)} of {len(options)} matching · {len(checked)} selected"
    if hidden:
        summary += f" · {hidden} hidden by filter"
    st.caption(summary)

    def toggle(name, key):
        if streamlit.session_state[key]:
            if name not in draft.picked:
                draft.picked.append(name)
        else:
            draft.picked = [column for column in draft.picked if column != name]

    if visible:
        with st.container(key="manage-association-checklist", border=True,
                          height=220 if len(visible) > 6 else "content", gap="xxsmall"):
            for name in visible:
                key = f"{prefix}:checked:{name}"
                value = name in checked
                if streamlit.session_state.get(key) != value:
                    streamlit.session_state[key] = value
                streamlit.checkbox(_column_label(name), key=key, on_change=toggle,
                                    args=(name, key), width="stretch", wrap=True)
        if page_count > 1:
            with st.container(horizontal=True, vertical_alignment="center"):
                streamlit.button("Previous", key=f"{prefix}:prev", disabled=draft.page == 0,
                                 on_click=lambda: setattr(draft, "page", draft.page - 1))
                st.caption(f"Columns {start + 1}–{start + len(visible)} of {len(matches)}")
                streamlit.button("Next", key=f"{prefix}:next", disabled=draft.page + 1 == page_count,
                                 on_click=lambda: setattr(draft, "page", draft.page + 1))
    else:
        st.info("No matching columns. Enter an exact name below if needed.")

    def select_matches():
        draft.picked = list(dict.fromkeys([*draft.picked, *matches]))

    with st.container(horizontal=True):
        streamlit.button("Select all filtered" if term else "Select all columns",
                         key=f"{prefix}:select-all", disabled=not set(matches).difference(checked),
                         on_click=select_matches)
        streamlit.button("Clear selection", key=f"{prefix}:clear", disabled=not checked,
                         on_click=lambda: setattr(draft, "picked", []))


def manage_dialog(st, store, rows, headers):
    state = st.session_state
    drafts = state.setdefault("association_drafts", {})
    by_id = {row.id: row for row in rows}
    active = state.get("association_active")
    if "association_preview" in state:
        draft = drafts[active]
        if _offer_reload(st, draft, by_id.get(active)):
            return
        _confirm_edit(st, store, draft, state["association_preview"])
        return

    with st.container(key="manage-association-notice", gap="xxsmall"):
        st.caption("Saved changes affect everyone who uses this dictionary.")
        if any(draft.dirty for draft in drafts.values()):
            st.caption("Closing this dialog discards unfinished drafts.")
    token = f"widget:{st.scope}:association-row:{state['association_token']}"
    dirty = {row_id for row_id, item in drafts.items() if item.dirty}
    modes = ["Add new", "Edit existing"]
    mode = streamlit.segmented_control(
        "Choose an action", modes, default=state.get("association_manage_mode", modes[0]),
        required=True, key=f"{token}:mode", label_visibility="collapsed",
    )
    state["association_manage_mode"] = mode
    if dirty:
        label = "draft" if len(dirty) == 1 else "drafts"
        st.caption(f"{len(dirty)} unsaved {label}" + (" · Add new has a draft" if "" in dirty else ""))
    row_id = ""
    if mode == "Edit existing":
        # Keep stale drafts reachable so users can reload just the affected row.
        options = dict(by_id)
        options.update({id_: draft.base for id_, draft in drafts.items() if id_ and id_ not in options})
        labels = {
            id_: f"{index}. {_row_label(row)}"
                 + (" · Unsaved draft" if id_ in dirty else "")
                 + (" · Deleted" if id_ not in by_id else "")
            for index, (id_, row) in enumerate(options.items(), start=1)
        }
        selected = state.get("association_edit_row")
        if not options:
            st.info("No saved associations. Choose Add new to create a row.")
            state["association_active"] = None
            return
        row_id = streamlit.selectbox(
            "Saved row", list(options),
            index=list(options).index(selected) if selected in options else 0,
            format_func=labels.__getitem__, key=f"{token}:row", filter_mode="contains",
        )
        state["association_edit_row"] = row_id
    if row_id != active:
        state["association_active"] = row_id
        _reset_form(state)
    if row_id not in drafts:
        drafts[row_id] = AssociationDraft.from_row(by_id.get(row_id))
    draft = drafts[row_id]
    if _offer_reload(st, draft, by_id.get(row_id)):
        return

    prefix = _prefix(st)
    keys_key, typed_key = f"{prefix}:keys", f"{prefix}:typed"
    draft.keys_text = streamlit.text_input(
        "Association keys", value=draft.keys_text, key=keys_key, placeholder="position, location",
        on_change=lambda: setattr(draft, "keys_text", streamlit.session_state[keys_key]),
    )
    _focus_initial_field(state)
    st.caption("Separate keys with commas. Each key finds all the columns in this row.")
    _manage_column_picker(st, draft, headers, prefix)
    draft.typed = streamlit.text_area(
        "Additional column names (one per line)", value=draft.typed, key=typed_key,
        placeholder="smc_pos_lon\nsmc_pos_lat\nsmc_pos_alt", height=100,
        on_change=lambda: setattr(draft, "typed", streamlit.session_state[typed_key]),
    )
    st.caption("Use exact CSV spelling, including capitalization and spaces. Names may be absent from this CSV.")
    try:
        values = draft.values()
    except AssociationError:
        values = None
    if values:
        key_label = "key" if len(values[0]) == 1 else "keys"
        column_label = "column" if len(values[1]) == 1 else "columns"
        st.caption(f"{len(values[0])} {key_label} · {len(values[1])} unique {column_label}")
    with st.container(horizontal=True):
        preview = st.button("Review changes", type="primary")
        delete = draft.base is not None and st.button("Delete row")
    if preview:
        try:
            keys, columns = draft.values()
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
    mode = state.get("association_dialog")
    if mode is None:
        notice = state.pop("association_notice", None)
        if notice:
            st.success(notice)
        return

    @st.dialog("Semantic search" if mode == "search" else "Manage associations",
               width="medium",
               on_dismiss=lambda: close_dialog(state))
    def dialog():
        store = AssociationStore()
        try:
            rows = store.list()
        except AssociationError as error:
            st.error(str(error))
            return
        streamlit.html(Path(__file__).with_name("semantic_search.css"))
        if mode == "search":
            with st.container(key="semantic-search", gap="xsmall"):
                search_dialog(st, rows, headers, loaded, selectable, append_columns)
        else:
            with st.container(key="manage-associations", gap="xsmall"):
                notice = state.pop("association_notice", None)
                if notice:
                    st.success(notice)
                manage_dialog(st, store, rows, headers)
        if st.button("Close", key="close_association_dialog"):
            close_dialog(state)
            st.rerun()

    dialog()
