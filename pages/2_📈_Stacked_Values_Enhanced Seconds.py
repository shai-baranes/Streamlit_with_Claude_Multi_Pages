import streamlit
from functools import cache
# Namespace widget persistence so legacy pages retain independent selections.
from framework.state import current_html_export, ui
st = ui(__file__)
import pandas as pd
import numpy as np
from framework.data import inspect_report_time_origin, numeric_elapsed_seconds
from framework.stacked_presets import MAX_NAME_LENGTH, VIEW_MODES, PresetError, PresetStore

from utils import REPORT_TIME_COLUMN, inject_css, require_data, sidebar_filters, render_csv_metadata
from st_aggrid import GridOptionsBuilder, DataReturnMode, JsCode
# Bound grid transport while retaining the selected source-row preview.
from framework.grid import AgGrid, grid_page_key


st.set_page_config(page_title="Stacked Values", page_icon="📈", layout="wide")
inject_css()

st = st.exportable_page(
    title="Stacked Values",
    help="Includes every loaded column and every row matching the current sidebar filters.",
)
st.title("📈 Stacked Values")
render_csv_metadata()

ELAPSED_COLUMN = "Seconds elapsed"
DELTA_COLUMN = "Dt [ms]"


def get_time_origin():
    dataset = st.session_state.get("dataset")
    if dataset is None:
        return numeric_elapsed_seconds(df_full[time_col]).min()

    # Projection controls reset on Apply. Keep the origin with the private file
    # so applying a different interval uses the same reference reading.
    cached = streamlit.session_state.get("stacked-time-origin")
    if cached is not None and cached[0] == dataset.source:
        return cached[1]
    if dataset.seconds_range is None:
        minimum = numeric_elapsed_seconds(df_full[time_col]).min()
        origin = float(minimum) if pd.notna(minimum) else None
    else:
        origin = inspect_report_time_origin(dataset.source, time_col, dataset.header)
    streamlit.session_state["stacked-time-origin"] = (dataset.source, origin)
    return origin


def init_state() -> None:
    defaults = {
        "selected_columns_ordered": [],
        "view_mode": "Stacked by Left",
        "selected_source_row": None,
        "aggrid_mount_id": 0,
        "pending_restore_scroll": False,
        "stacked_exclusion_cols": [],
        "stacked_exclusion_cols_widget": [],
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def event_grid_key() -> str:
    return f"event_table_aggrid_{st.session_state['aggrid_mount_id']}"


def mark_grid_for_remount_and_restore(*, keep_page=False) -> None:
    st.session_state.pop("pending_column_order", None)
    st.session_state["preferred_grid_page"] = (
        st.session_state.get(grid_page_key(event_grid_key())) if keep_page else None
    )
    st.session_state["aggrid_mount_id"] += 1
    st.session_state["pending_restore_scroll"] = (
        st.session_state.get("selected_source_row") is not None
    )


def on_selected_columns_change(widget_key: str, state_key: str) -> None:
    current_widget_selection = st.session_state.get(widget_key, [])
    previous_ordered_selection = st.session_state.get(state_key, [])

    previous_still_selected = [
        c for c in previous_ordered_selection if c in current_widget_selection
    ]
    newly_added = [
        c for c in current_widget_selection if c not in previous_ordered_selection
    ]

    ordered = previous_still_selected + newly_added
    st.session_state[state_key] = ordered
    if ordered != previous_ordered_selection:
        clear_preset_name()

    set_exclusions(st.session_state["stacked_exclusion_cols"])
    mark_grid_for_remount_and_restore()


def on_view_mode_change() -> None:
    # Keep the last valid exclusion selection while the control is hidden in
    # other modes so returning to Stacked by All reapplies it immediately.
    clear_preset_name()
    mark_grid_for_remount_and_restore()


def set_exclusions(exclusions) -> None:
    columns = st.session_state["selected_columns_ordered"]
    valid = [c for c in exclusions if c in columns][:max(0, len(columns) - 1)]
    st.session_state["stacked_exclusion_cols"] = valid
    st.set_widget_value("stacked_exclusion_cols_widget", valid)


def on_exclusion_change() -> None:
    previous = st.session_state["stacked_exclusion_cols"]
    set_exclusions(st.session_state["stacked_exclusion_cols_widget"])
    if st.session_state["stacked_exclusion_cols"] != previous:
        clear_preset_name()
    mark_grid_for_remount_and_restore()


def clear_preset_name() -> None:
    st.session_state.pop("active_preset_id", None)
    st.set_widget_value("preset_name", "")


def commit_column_order(order) -> None:
    st.session_state["selected_columns_ordered"] = order
    st.set_widget_value("selected_columns_widget", order)
    clear_preset_name()


def on_grid_update(response) -> None:
    event = response.get("event_data") or {}
    if event.get("streamlitRerunEventTriggerName") != "columnMoved" or not event.get("finished"):
        return
    if st.session_state.get("pending_column_order") is not None:
        return
    current = st.session_state["selected_columns_ordered"]
    columns_state = response.get("columns_state") or []
    order = [column["colId"] for column in columns_state
             if not column.get("hide") and not column.get("pinned")]
    if order == current or len(order) != len(current) or set(order) != set(current):
        return
    # Keep the committed anchor and its event rows until the user confirms.
    if st.session_state["view_mode"] == "Stacked by Left" and order[0] != current[0]:
        st.session_state["pending_column_order"] = order
    else:
        commit_column_order(order)


def resolve_anchor_change(confirm: bool) -> None:
    order = st.session_state.pop("pending_column_order", None)
    if order is None:
        return
    if confirm:
        commit_column_order(order)
    # A new component accepts a retry even when it returns the same drop payload.
    mark_grid_for_remount_and_restore(keep_page=not confirm)


def rounded_milliseconds(later, earlier):
    # Allow for binary subtraction error at exact half-millisecond boundaries.
    error_ms = (abs(later) + abs(earlier)) * np.finfo(float).eps * 1000
    return np.floor((later - earlier) * 1000 + error_ms + 0.5)


@st.cache_data(show_spinner=False)
def build_view_cached(
    df: pd.DataFrame,
    selected_columns: tuple[str, ...],
    view_mode: str,
    compare_cols: tuple[str, ...],
    seconds: pd.Series,
    origin: float,
) -> tuple[pd.DataFrame, np.ndarray | None]:
    # Sort just the time series and project only the displayed signal columns.
    seconds = seconds.dropna().sort_values(kind="stable")
    df = df.loc[seconds.index, list(selected_columns)]
    anchor_col = selected_columns[0]

    change_bits = None
    if view_mode == "Full":
        out = df
    elif view_mode == "Stacked by Left":
        mask = df[anchor_col].ne(df[anchor_col].shift())
        out = df.loc[mask]
    elif view_mode == "Stacked by All":
        compared = df.loc[:, list(compare_cols)]
        changed = compared.ne(compared.shift())
        del compared
        mask = changed.any(axis=1)
        # Reuse the event comparison and keep one bit per participating signal.
        # The first chronological reading is a baseline, even if the mask includes it.
        if all(dtype == np.dtype(bool) for dtype in changed.dtypes):
            flags = changed.to_numpy()
        else:
            flags = changed.to_numpy(dtype=bool, na_value=False)
        bits = np.packbits(flags, axis=1, bitorder="little")
        del changed, flags
        bits[:1] = 0
        change_bits = bits[mask.to_numpy(dtype=bool)]
        out = df.loc[mask]
    else:
        raise ValueError(f"Unsupported view mode: {view_mode}")

    displayed_times = seconds.loc[out.index]
    # Compute differences before rounding, including across omitted source rows.
    elapsed_ms = rounded_milliseconds(displayed_times, origin)
    delta_ms = rounded_milliseconds(displayed_times, displayed_times.shift())
    out = out.copy(deep=False)
    out.insert(0, ELAPSED_COLUMN, elapsed_ms / 1000)
    # A single text dtype keeps the dash and millisecond values Arrow-compatible.
    out.insert(1, DELTA_COLUMN, delta_ms.astype("Int64").astype("string").fillna("-"))
    out.insert(0, "_source_row", out.index.astype(str))
    return out.reset_index(drop=True), change_bits


@st.cache_data(show_spinner=False)
def build_selected_row_preview_cached(
    df_filtered: pd.DataFrame,
    selected_source_row: str | None,
    time_col: str,
    anchor_col: str,
) -> pd.DataFrame | None:
    if selected_source_row is None:
        return None

    source_idx = int(selected_source_row)
    if source_idx not in df_filtered.index:
        return None

    preferred_cols = [col for col in [time_col, anchor_col] if col in df_filtered.columns]
    remaining_cols = [c for c in df_filtered.columns if c not in preferred_cols]
    preview_cols = preferred_cols + remaining_cols

    return df_filtered.loc[[source_idx], preview_cols].copy()


def extract_selected_row(grid_response: dict) -> dict | None:
    selected_rows = grid_response.get("selected_rows")

    if selected_rows is None:
        return None

    if isinstance(selected_rows, pd.DataFrame):
        if selected_rows.empty:
            return None
        return selected_rows.iloc[0].to_dict()

    if isinstance(selected_rows, list):
        return selected_rows[0] if selected_rows else None

    return None


def build_restore_and_scroll_js(selected_source_row: str | None) -> JsCode | None:
    if selected_source_row is None:
        return None

    return JsCode(
        f"""
        function(params) {{
            const targetSourceRow = "{selected_source_row}";

            function restoreSelectionAndScroll() {{
                let matchedNode = null;

                params.api.forEachNode(function(node) {{
                    if (
                        node &&
                        node.data &&
                        String(node.data._source_row) === String(targetSourceRow)
                    ) {{
                        matchedNode = node;
                    }}
                }});

                if (matchedNode) {{
                    matchedNode.setSelected(true, true);
                    params.api.ensureIndexVisible(matchedNode.rowIndex, "top");
                }}
            }}

            setTimeout(restoreSelectionAndScroll, 120);
            setTimeout(restoreSelectionAndScroll, 300);
        }}
        """
    )


def configure_grid(
    view_df: pd.DataFrame,
    restore_scroll_js: JsCode | None,
    highlight_columns: tuple[str, ...],
) -> dict:
    gb = GridOptionsBuilder.from_dataframe(view_df)

    gb.configure_default_column(
        min_column_width=60,
        maxWidth=140,
        resizable=True,
        sortable=False,
        filterable=False,
        editable=False,
        lockPinned=True,
    )

    gb.configure_column("_source_row", hide=True, lockVisible=True, suppressMovable=True)
    gb.configure_column(
        ELAPSED_COLUMN, width=155, minWidth=130, maxWidth=190, pinned="left", suppressMovable=True,
        valueFormatter=JsCode("function(params) { const value = Number(params.value); return value === 0 ? '0' : value.toFixed(3); }"),
    )
    # The timing columns both stay pinned as the user scrolls through signals.
    gb.configure_column(DELTA_COLUMN, width=105, minWidth=95, maxWidth=130, pinned="left", suppressMovable=True)
    for col in view_df.columns[3:]:
        gb.configure_column(col, width=85, minWidth=60, maxWidth=120)
    for index, col in enumerate(highlight_columns):
        offset = (index // 8) * 2
        bit = 1 << (index % 8)
        gb.configure_column(col, cellClassRules={"stacked-change": JsCode(f"""
            function(params) {{
                const bits = params.context?.stackedChanges?.[params.data?._source_row];
                return Boolean(bits && (parseInt(bits.slice({offset}, {offset + 2}), 16) & {bit}));
            }}
        """)})

    gb.configure_selection(
        selection_mode="single",
        use_checkbox=True,
    )

    grid_options = {
        "suppressRowClickSelection": False,
        "rowDeselection": True,
        "ensureDomOrder": True,
        "maintainColumnOrder": True,
        "suppressDragLeaveHidesColumns": True,
        "suppressMovableColumns": st.session_state.get("pending_column_order") is not None,
        "getRowId": JsCode("function(params) { return params.data._source_row; }"),
    }

    if restore_scroll_js is not None:
        grid_options["onFirstDataRendered"] = restore_scroll_js

    gb.configure_grid_options(**grid_options)
    return gb.build()


init_state()

df_full = require_data()
df_filtered = sidebar_filters(df_full)
time_col = next((col for col in df_full if REPORT_TIME_COLUMN.fullmatch(col)), None)
if time_col is None:
    message = "Load a CSV with a numeric % Time column to use this table."
    st.info(message)
    st.stop(batch_skip=message)

selectable_columns = [c for c in df_filtered if c not in {time_col, ELAPSED_COLUMN, DELTA_COLUMN, "_source_row"}]


@cache
def filtered_times():
    # A single script run can render both the live table and the offline export.
    return numeric_elapsed_seconds(df_filtered[time_col])


def select_preset(presets) -> None:
    selected = presets.get(st.session_state.get("preset_choice"))
    # Keep the revision the user saw when they chose the preset.
    st.session_state["preset_edit_target"] = selected
    st.session_state.pop("preset_delete_target", None)
    st.session_state.pop("last_preset_apply", None)


def preset_apply_state(preset) -> tuple:
    return (
        preset.id,
        preset.revision,
        tuple(st.session_state["selected_columns_ordered"]),
        tuple(st.session_state["stacked_exclusion_cols"]),
        st.session_state["view_mode"],
        st.session_state.get("preset_name", ""),
    )


def apply_preset(preset) -> None:
    available = set(selectable_columns)
    columns = [c for c in preset.columns if c in available]
    if not columns:
        st.warning("None of this preset’s display columns are loaded. Apply the needed columns on the CSV loader page first.")
        return
    st.session_state["selected_columns_ordered"] = columns
    st.set_widget_value("selected_columns_widget", columns)
    set_exclusions(preset.exclusions)
    if preset.view_mode is not None:
        st.set_widget_value("view_mode", preset.view_mode)
    mark_grid_for_remount_and_restore()
    st.session_state["active_preset_id"] = preset.id
    # Retain the applied revision even after editing settings clears the name.
    st.session_state["preset_update_target"] = preset
    st.set_widget_value("preset_name", preset.name)
    st.session_state["last_preset_apply"] = preset_apply_state(preset)

    missing = [c for c in preset.columns if c not in available]
    omitted = [c for c in preset.exclusions if c not in st.session_state["stacked_exclusion_cols"]]
    if missing:
        st.text("Unavailable display columns: " + ", ".join(missing))
    if omitted:
        st.text("Exclusions omitted to match the loaded columns and keep at least one column in change detection: "
                + ", ".join(omitted))


def render_presets() -> None:
    store = PresetStore()
    with st.expander("Presets"):
        # Tint the label text area while leaving the native controls untouched.
        st.html("""
            <style>
            .st-key-seconds-saved-presets [data-testid="stWidgetLabel"] p,
            .st-key-seconds-active-preset [data-testid="stWidgetLabel"] p {
                width: fit-content;
                padding: 0.125rem 0.375rem;
                border-radius: 0.25rem;
            }
            .st-key-seconds-saved-presets [data-testid="stWidgetLabel"] p {
                background-color: rgb(59 130 246 / 16%);
            }
            .st-key-seconds-active-preset [data-testid="stWidgetLabel"] p {
                background-color: rgb(34 197 94 / 16%);
            }
            </style>
        """)
        # Save and delete run after the name widget has already rendered.
        saved_name = st.session_state.pop("preset_name_after_action", None)
        if saved_name is not None:
            st.set_widget_value("preset_name", saved_name)
        st.caption("Presets are shared with everyone on this server. Exclusions affect Stacked by All.")
        notice = st.session_state.pop("preset_notice", None)
        if notice:
            st.success(notice)
        try:
            presets = {preset.id: preset for preset in store.list()}
        except PresetError as exc:
            st.error(str(exc))
            return

        updated_id = st.session_state.pop("preset_choice_after_update", None)
        if updated_id in presets:
            st.set_widget_value("preset_choice", updated_id)
        with st.container(key="seconds-saved-presets"):
            selected_id = st.selectbox(
                "Saved presets",
                options=list(presets),
                index=None,
                placeholder="Choose a preset",
                format_func=lambda key: presets[key].name,
                key="preset_choice",
                on_change=select_preset,
                args=(presets,),
            )
        selected = presets.get(selected_id)
        # Process the click against the latest saved revision before rendering the button.
        apply_button = st.container()
        if st.session_state.pop("preset_apply_requested", False) and selected is not None:
            select_preset(presets)
            apply_preset(selected)
        apply_button.button(
            "Apply preset",
            disabled=selected is None or preset_apply_state(selected) == st.session_state.get("last_preset_apply"),
            on_click=st.session_state.__setitem__,
            args=("preset_apply_requested", True),
        )

        with st.container(key="seconds-active-preset"):
            name = st.text_input("Active preset", key="preset_name", max_chars=MAX_NAME_LENGTH)
        applied = st.session_state.get("preset_update_target")
        can_update = applied is not None and applied.id in presets
        target = st.session_state.get("preset_edit_target")
        can_edit = selected is not None and target is not None and target.id == selected.id
        if target is not None and (not can_edit or target.revision != selected.revision):
            st.warning("Apply the latest version of this preset before editing."
                       if can_edit else "The selected preset was deleted. Choose another preset.")
        pending = st.session_state.get("preset_delete_target")
        with st.container(horizontal=True):
            save_new = st.button(
                "Save new",
                disabled=pending is not None,
                help="Enter the new preset’s name in the Active preset field before saving.",
            )
            update = st.button(
                "Update selected",
                disabled=not can_update or pending is not None,
                help=f"Update the last applied preset: {applied.name}" if can_update
                else "Apply a preset before updating it.",
            )
            if st.button("Delete selected", disabled=not can_edit or pending is not None):
                pending = st.session_state["preset_delete_target"] = target

        confirm = False
        if pending is not None:
            st.warning("Deleting this preset removes it for everyone on this server.")
            st.text(pending.name)
            with st.container(horizontal=True):
                confirm = st.button("Confirm delete")
                if st.button("Cancel deletion"):
                    st.session_state.pop("preset_delete_target", None)
                    st.rerun()

        try:
            if confirm:
                st.session_state.pop("preset_delete_target", None)
                store.delete(pending)
                st.session_state.pop("preset_edit_target", None)
                if st.session_state.get("active_preset_id") == pending.id:
                    st.session_state.pop("active_preset_id")
                    st.session_state["preset_name_after_action"] = ""
                if applied is not None and applied.id == pending.id:
                    st.session_state.pop("preset_update_target")
                st.session_state["preset_notice"] = "Preset deleted."
                st.rerun()
            if save_new or update:
                saved = store.save(
                    (name.strip() or applied.name) if update else name,
                    st.session_state["selected_columns_ordered"],
                    st.session_state["stacked_exclusion_cols"],
                    view_mode=st.session_state["view_mode"],
                    previous=applied if update else None,
                )
                if update:
                    st.session_state["preset_edit_target"] = saved
                    st.session_state["preset_update_target"] = saved
                    st.session_state["preset_choice_after_update"] = saved.id
                st.session_state["active_preset_id"] = saved.id
                st.session_state["preset_name_after_action"] = saved.name
                st.session_state["preset_notice"] = "Preset updated." if update else "Preset saved."
                st.rerun()
        except PresetError as exc:
            st.error(str(exc))


@st.fragment
def render_stacked_table() -> None:
    st.subheader("Stacked event table")
    render_presets()

    st.multiselect(
        "Select columns to display",
        options=selectable_columns,
        key="selected_columns_widget",
        on_change=on_selected_columns_change,
        args=("selected_columns_widget", "selected_columns_ordered"),
        help="The first selected column is the anchor column. Seconds elapsed and Dt [ms] stay pinned on the left.",
    )

    mode_col, _ = st.columns([1, 5])

    with mode_col:
        st.selectbox(
            "View mode",
            options=VIEW_MODES,
            key="view_mode",
            on_change=on_view_mode_change,
        )

    selected_columns = st.session_state["selected_columns_ordered"]

    if st.session_state["view_mode"] == "Stacked by All" and selected_columns:
        # The widget may have been removed during a run in another view mode.
        set_exclusions(st.session_state["stacked_exclusion_cols"])
        st.multiselect(
            "Exclusion rule",
            options=selected_columns,
            key="stacked_exclusion_cols_widget",
            on_change=on_exclusion_change,
            help="Excluded columns do not participate in change detection for 'Stacked by All'. At least one selected column must still participate.",
        )

    if not selected_columns:
        st.info("No column selected. Table is intentionally empty.")
        return

    pending_order = st.session_state.get("pending_column_order")
    if pending_order is not None:
        with st.container(border=True):
            st.warning(
                f"Change the anchor from {selected_columns[0]} to {pending_order[0]}? "
                f"The table will show rows where {pending_order[0]} changes. "
                "The displayed rows and Dt [ms] values may change."
            )
            with st.container(horizontal=True):
                st.button("Change anchor", type="primary", on_click=resolve_anchor_change, args=(True,))
                st.button("Keep current order", on_click=resolve_anchor_change, args=(False,))
    elif len(selected_columns) > 1:
        st.caption("Drag signal headers to reorder.")

    seconds = filtered_times()
    invalid_count = int(seconds.isna().sum())
    if invalid_count:
        st.warning(f"Skipped {invalid_count:,} rows with missing or invalid % Time readings.")
    if not seconds.notna().any():
        st.info("The event table needs at least one numeric % Time reading in the current view.")
        return

    anchor_col = selected_columns[0]
    view_mode = st.session_state["view_mode"]
    exclusion_cols = tuple(
        c for c in st.session_state.get("stacked_exclusion_cols", [])
        if c in selected_columns
    )

    compare_cols = tuple(col for col in selected_columns if col not in exclusion_cols) or (anchor_col,)
    view_df, change_bits = build_view_cached(
        df=df_filtered,
        selected_columns=tuple(selected_columns),
        view_mode=view_mode,
        compare_cols=compare_cols if view_mode == "Stacked by All" else (),
        seconds=seconds,
        origin=get_time_origin(),
    )

    if (
        st.session_state["selected_source_row"] is not None
        and "_source_row" in view_df.columns
        and st.session_state["selected_source_row"] not in set(view_df["_source_row"])
    ):
        st.session_state["selected_source_row"] = None
        st.session_state["pending_restore_scroll"] = False

    caption_parts = [
        f"Anchor column: {anchor_col}",
        f"Mode: {view_mode}",
        f"Visible rows: {len(view_df)} / {len(df_filtered)}",
    ]
    if view_mode == "Stacked by All" and exclusion_cols:
        caption_parts.append(f"Excluded from change detection: {', '.join(exclusion_cols)}")
    if change_bits is not None:
        caption_parts.append("Highlighted cells triggered the row")

    st.caption(" | ".join(caption_parts))

    restore_scroll_js = None
    if st.session_state["pending_restore_scroll"]:
        restore_scroll_js = build_restore_and_scroll_js(
            st.session_state["selected_source_row"]
        )

    grid_options = configure_grid(
        view_df=view_df,
        restore_scroll_js=restore_scroll_js,
        highlight_columns=compare_cols if change_bits is not None else (),
    )

    def page_context(page_df, start):
        # Send only the visible page's flags, keyed by the same ID as the grid rows.
        page_bits = change_bits[start:start + len(page_df)]
        return {"stackedChanges": {
            row: bits.tobytes().hex() for row, bits in zip(page_df["_source_row"], page_bits, strict=True)
        }}

    grid_response = AgGrid(
        view_df,
        page_context=page_context if change_bits is not None else None,
        selected_source_row=st.session_state.get("selected_source_row"),
        preferred_page=st.session_state.pop("preferred_grid_page", None),
        gridOptions=grid_options,
        data_return_mode=DataReturnMode.FILTERED_AND_SORTED,
        update_on=["selectionChanged", "columnMoved"],
        should_grid_return=JsCode("""
            function({streamlitRerunEventTriggerName, eventData}) {
                return streamlitRerunEventTriggerName !== "columnMoved" ||
                    (eventData.finished && eventData.source === "uiColumnMoved");
            }
        """),
        callback=on_grid_update,
        # Restore the committed header order while asking, without resetting the grid page.
        columns_state=[{"colId": name} for name in view_df.columns] if pending_order is not None else None,
        fit_columns_on_grid_load=False,
        allow_unsafe_jscode=True,
        custom_css={".ag-cell.stacked-change": {
            "background-color": "#fef3c7", "color": "#613b09", "font-weight": "700",
        }} if change_bits is not None else None,
        theme="streamlit",
        height=450,
        key=event_grid_key(),
        reload_data=False,
    )

    visible_df = pd.DataFrame(grid_response["data"])


    st.session_state["pending_restore_scroll"] = False

    selected_row = extract_selected_row(grid_response)
    if selected_row is not None and "_source_row" in selected_row:
        st.session_state["selected_source_row"] = str(selected_row["_source_row"])

    selected_full_row = build_selected_row_preview_cached(
        df_filtered=df_filtered,
        selected_source_row=st.session_state["selected_source_row"],
        time_col=time_col,
        anchor_col=anchor_col,
    )

    if selected_full_row is not None:
        st.markdown("**Selected source row**")
        st.dataframe(selected_full_row, width="stretch")
    

    # ── Download ──────────────────────────────────────────────────────────────────
    # Generate the full export only after an explicit request.
    if st.button("Prepare CSV export"):
        # Match the grid's elapsed display in the CSV, and omit the internal row ID.
        csv_view = visible_df.reindex(columns=view_df.columns[1:])
        csv_view[ELAPSED_COLUMN] = csv_view[ELAPSED_COLUMN].map(
            lambda value: "0" if float(value) == 0 else f"{float(value):.3f}"
        )
        st.download_button(
            label="⬇️ Download filtered data as CSV",
            data=csv_view.to_csv(index=False).encode("utf-8"),
            file_name="filtered_sales_data.csv",
            mime="text/csv",
        )

    st.markdown("---")
    st.caption(f"Showing {len(visible_df):,} of {len(df_full):,} records")


report = current_html_export()
if report is None:
    render_stacked_table()
else:
    # The offline controls replace the fragment in the report, while it stays live here.
    st.begin_export_exclusion()
    try:
        render_stacked_table()
    finally:
        st.end_export_exclusion()
    from framework.stacked_export import export_stacked_table
    export_stacked_table(
        report, df_filtered, st.session_state, time_col, filtered_times(), get_time_origin()
    )
st.finish_html_export() # end section of HTML export (started as: 'st = st.exportable_page(title="Stacked Values")' - usually end of file)
