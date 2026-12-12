"""Session drafts and shared preset actions for the live Seconds table."""
from dataclasses import dataclass

from framework.stacked_presets import MAX_NAME_LENGTH, Preset, PresetError, PresetStore


@dataclass(frozen=True)
class View:
    columns: tuple[str, ...]
    exclusions: tuple[str, ...]
    mode: str

    def matches(self, other):
        return (self.columns == other.columns and self.mode == other.mode
                and set(self.exclusions) == set(other.exclusions))


@dataclass(frozen=True)
class Dialog:
    action: str
    target: Preset | None = None


CUSTOM_VIEW = View((), (), "Stacked by Left")
TITLES = {"new": "Save as new preset", "save": "Save preset",
          "delete": "Delete preset", "switch": "Discard unsaved changes?"}


def trim_exclusions(columns, exclusions):
    return [column for column in exclusions if column in columns][:max(0, len(columns) - 1)]


def current_view(state):
    return View(tuple(state["selected_columns_ordered"]), tuple(state["stacked_exclusion_cols"]),
                state["view_mode"])


def compatible_view(preset, available, mode):
    columns = tuple(column for column in preset.columns if column in available)
    return View(columns, tuple(trim_exclusions(columns, preset.exclusions)), preset.view_mode or mode)


def omissions(preset, view):
    missing = [column for column in preset.columns if column not in view.columns]
    excluded = [column for column in preset.exclusions if column not in view.exclusions]
    return missing, excluded


def set_base(state, preset, view=CUSTOM_VIEW):
    state["preset_base"] = preset
    state["preset_baseline"] = view


def request_choice(state):
    state["preset_request"] = (state["preset_choice"], False)


def handle_request(st, presets, available, apply_view):
    state = st.session_state
    request = state.pop("preset_request", None)
    if request is None:
        return
    target_id, confirmed = request
    base = state.get("preset_base")
    target = presets.get(target_id)
    if not target_id:
        # Choosing Custom view keeps the working settings and detaches them from the preset.
        set_base(state, None)
    elif target is None:
        st.warning("The requested preset was deleted. Your current settings are still available.")
    else:
        view = current_view(state)
        projected = compatible_view(target, available, view.mode)
        if not projected.columns:
            st.warning("None of this preset’s display columns are loaded. Apply the needed columns on Load CSV first.")
        elif not confirmed and not view.matches(state.get("preset_baseline", CUSTOM_VIEW)):
            state["preset_dialog"] = Dialog("switch", target)
        else:
            apply_view(projected)
            set_base(state, target, projected)


def close_dialog(state):
    state.pop("preset_dialog", None)


def show_omissions(st, missing, excluded):
    if missing:
        st.text("Unavailable display columns\n" + ", ".join(missing))
    if excluded:
        st.text("Exclusions omitted to keep change detection available\n" + ", ".join(excluded))


def open_save(st, previous):
    st.set_widget_value("preset_dialog_name", previous.name if previous else "")
    st.set_widget_value("preset_confirm_reduced", False)
    st.session_state["preset_dialog"] = Dialog("save" if previous else "new", previous)


def save_editor(st, store, view, previous):
    state = st.session_state
    if previous:
        st.caption(f"Update revision {previous.revision} of this shared preset. You can also rename it here.")
    else:
        st.caption("Saved presets are available to everyone on this server.")
    name = st.text_input("Preset name", key="preset_dialog_name", max_chars=MAX_NAME_LENGTH)
    with st.container(key="preset-preview"):
        st.markdown("**Current configuration**")
        st.text(f"{view.mode} · {len(view.columns):,} display columns · {len(view.exclusions):,} exclusions")
    ready = True
    if previous:
        missing, excluded = omissions(previous, state["preset_baseline"])
        if missing or excluded:
            st.warning("Saving these settings will replace a preset that was only partly applied.")
            show_omissions(st, missing, excluded)
            ready = st.checkbox("Replace the saved configuration", key="preset_confirm_reduced")
    notice = st.empty()
    with st.container(horizontal=True, vertical_alignment="center"):
        if st.button("Save changes" if previous else "Save new preset", type="primary", disabled=not ready):
            try:
                saved = store.save(name, view.columns, view.exclusions, view_mode=view.mode, previous=previous)
            except PresetError as error:
                notice.error(str(error))
            else:
                set_base(state, saved, view)
                state["preset_notice"] = "Preset updated." if previous else "Preset saved."
                close_dialog(state)
                st.rerun()
        if st.button("Cancel"):
            close_dialog(state)
            st.rerun()


def confirm_action(st, store, dialog):
    state = st.session_state
    target = dialog.target
    switching = dialog.action == "switch"
    if switching:
        base = state.get("preset_base")
        if base and target.id == base.id:
            st.text(f'Reloading “{target.name}” will discard your current changes.')
        elif base:
            st.text(f'Switching to “{target.name}” will discard your changes to “{base.name}”.')
        else:
            st.text(f'Switching to “{target.name}” will replace your custom settings.')
    else:
        st.text(f'Delete “{target.name}”?')
        st.caption("This removes the preset for everyone on this server. Your current table settings will be kept.")
    notice = st.empty()
    with st.container(horizontal=True, vertical_alignment="center"):
        confirm = st.button("Discard and switch" if switching else "Delete preset", type="primary",
                            key=f"confirm_preset_{dialog.action}")
        cancel = st.button("Cancel")
    if confirm:
        if switching:
            state["preset_request"] = (target.id, True)
        else:
            try:
                store.delete(target)
            except PresetError as error:
                notice.error(str(error))
                return
            set_base(state, None)
            state["preset_notice"] = "Preset deleted."
    if confirm or cancel:
        close_dialog(state)
        st.rerun()


def render_presets(st, available, apply_view):
    state = st.session_state
    store = PresetStore()
    try:
        presets = {preset.id: preset for preset in store.list()}
    except PresetError as error:
        st.error(str(error))
        return

    base = state.get("preset_base")
    if base and base.id not in presets:
        set_base(state, None)
        st.warning("The active preset was deleted. Your current settings are now a custom view.")
    handle_request(st, presets, available, apply_view)
    base = state.get("preset_base")
    # Reflect only the committed selection, including after a save, delete, or canceled switch.
    choice = base.id if base else ""
    if state.get("preset_choice") != choice:
        st.set_widget_value("preset_choice", choice)
    latest = presets.get(base.id) if base else None
    baseline = state.get("preset_baseline", CUSTOM_VIEW)
    view = current_view(state)
    dirty = not view.matches(baseline)
    stale = base is not None and latest.revision != base.revision

    # HTML exports use this marker only for a current view matching its saved preset.
    state["active_preset_id"] = base.id if base and not dirty and not stale else None
    notice = state.pop("preset_notice", None)
    names = {preset.name.casefold() for preset in presets.values()}
    custom_label = "Custom view"
    while custom_label.casefold() in names:
        custom_label += " (no preset)"
    with st.container(key="preset-controls"):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            st.selectbox("Preset", ["", *presets], key="preset_choice", width=350,
                         format_func=lambda key: presets[key].name if key else custom_label,
                         on_change=request_choice, args=(state,))
            if base and st.button("Save preset", disabled=stale or not view.columns):
                open_save(st, base)
            if st.button("Save as new preset", disabled=not view.columns):
                open_save(st, None)
            if base and st.button("Delete preset", type="tertiary", disabled=stale):
                state["preset_dialog"] = Dialog("delete", base)
        if notice:
            st.success(notice)
        if dirty:
            st.markdown("**Unsaved changes** · The table reflects your current settings.")
        elif base:
            st.caption(f"Saved revision {base.revision}")
        else:
            st.caption("Choose a saved preset or select columns to build a custom view.")
        if stale:
            st.warning(f"Revision {latest.revision} is available. Reload it to update this preset, "
                       "or save your current settings as a new preset.")
        if base and (dirty or stale):
            # The callback is handled above so the table widgets see the restored view.
            st.button("Reload saved preset", on_click=state.__setitem__,
                      args=("preset_request", (base.id, False)))
        if base:
            show_omissions(st, *omissions(base, baseline))

    dialog = state.get("preset_dialog")
    if dialog is None:
        return

    @st.dialog(TITLES[dialog.action], width="medium", on_dismiss=lambda: close_dialog(state))
    def edit_preset():
        with st.container(key="preset-editor"):
            if dialog.action in {"save", "new"}:
                save_editor(st, store, view, dialog.target)
            else:
                confirm_action(st, store, dialog)

    edit_preset()
