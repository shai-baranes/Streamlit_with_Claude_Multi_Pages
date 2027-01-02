import streamlit
from functools import cache
from io import BytesIO
from pathlib import Path
# Namespace widget persistence so legacy pages retain independent selections.
from framework.state import current_html_export, ui
st = ui(__file__)
import pandas as pd
import numpy as np
from framework.data import (ELAPSED_COLUMN, inspect_report_time_origin, numeric_elapsed_seconds,
                            report_time_views, rounded_milliseconds)
from framework.stacked_preset_editor import render_presets, trim_exclusions
from framework.stacked_presets import VIEW_MODES
from framework.stacked_filters import (GRID_RETURN, checklist_component, choices,
                                       checklist_columns, matching_rows)

from utils import REPORT_TIME_COLUMN, inject_css, require_data, sidebar_filters, render_csv_metadata
from st_aggrid import GridOptionsBuilder, DataReturnMode, JsCode
# Bound grid transport while retaining the selected source-row preview.
from framework.grid import AgGrid, grid_page_key
from framework.config import MAX_PREVIEW


st.set_page_config(page_title="Stacked Values", page_icon="📚", layout="wide")
inject_css()

st = st.exportable_page(
    title="Stacked Values",
    help="Includes every loaded column and every row matching the current sidebar filters.",
)
st.title("📚 Stacked Values")
render_csv_metadata()

DELTA_COLUMN = "Dt [ms]"
CHANGE_BACKGROUND = "#fef3c7"
CHANGE_TEXT = "#613b09"


def get_time_origin():
    if "report_time_origin" in df_full.attrs:
        return df_full.attrs["report_time_origin"]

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
        "first_source_row": None,
        "aggrid_mount_id": 0,
        "pending_restore_scroll": False,
        "column_filters": {},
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

    set_exclusions(st.session_state["stacked_exclusion_cols"])
    mark_grid_for_remount_and_restore()


def on_view_mode_change() -> None:
    # Keep the last valid exclusion selection while the control is hidden in
    # other modes so returning to Stacked by All reapplies it immediately.
    mark_grid_for_remount_and_restore()


def set_exclusions(exclusions) -> None:
    columns = st.session_state["selected_columns_ordered"]
    valid = trim_exclusions(columns, exclusions)
    st.session_state["stacked_exclusion_cols"] = valid
    st.set_widget_value("stacked_exclusion_cols_widget", valid)


def on_exclusion_change() -> None:
    set_exclusions(st.session_state["stacked_exclusion_cols_widget"])
    mark_grid_for_remount_and_restore()


def commit_column_order(order) -> None:
    st.session_state["selected_columns_ordered"] = order
    st.set_widget_value("selected_columns_widget", order)


def clear_filters():
    st.session_state["column_filters"] = {}
    st.session_state.pop("choice_request", None)
    mark_grid_for_remount_and_restore()


def selected_sources() -> list[str]:
    # The latest pick also determines where the grid opens after a mode change.
    return [row for row in (st.session_state["first_source_row"], st.session_state["selected_source_row"])
            if row is not None]


def set_selection(rows: list[str]) -> None:
    st.session_state["first_source_row"] = rows[0] if len(rows) == 2 else None
    st.session_state["selected_source_row"] = rows[-1] if rows else None


def on_grid_update(response) -> None:
    # Consume clicks only in the callback. AgGrid can replay old return data on reruns.
    rows = response.get("selected_sources")
    if rows is not None:
        set_selection(rows)
        return
    request = response.get("checklist")
    if request and request.get("column") in st.session_state["selected_columns_ordered"]:
        if "rule" in request:
            name = request["column"]
            filters = st.session_state["column_filters"]
            if request["rule"] is None:
                filters.pop(name, None)
            else:
                filters[name] = request["rule"]
            st.session_state.pop("choice_request", None)
            mark_grid_for_remount_and_restore()
        else:
            st.session_state["choice_request"] = request
        return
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


@st.cache_data(show_spinner=False)
def build_view_cached(
    df: pd.DataFrame,
    selected_columns: tuple[str, ...],
    view_mode: str,
    compare_cols: tuple[str, ...],
    seconds: pd.Series,
    origin: float,
    filters: dict,
    request: dict | None,
) -> tuple[pd.DataFrame, np.ndarray | None, str | None]:
    # The shared preparation supplies valid timestamps in stable chronological order.
    df = df.loc[seconds.index, list(selected_columns)]
    anchor_col = selected_columns[0]

    change_bits = None
    if view_mode == "Full":
        out = df
    elif view_mode in {"Stacked by Left", "Stacked by All"}:
        # The CSV loader already normalizes whitespace-only cells to null.
        # Omit all-empty displayed signal rows before comparing consecutive
        # usable records; a timestamp alone is not a signal event.
        df = df.loc[df.notna().any(axis=1)]
        compared = df.loc[:, [anchor_col] if view_mode == "Stacked by Left" else list(compare_cols)]
        previous = compared.shift()
        # Two missing values are equal regardless of pandas dtype; transitions
        # between a real value and a missing value still count on partial rows.
        changed = ~(compared.eq(previous).fillna(False) | (compared.isna() & previous.isna()))
        del compared, previous
        if len(changed):
            changed.iloc[0] = False  # Baseline, not a highlighted change.
        mask = changed.any(axis=1)
        if len(mask):
            mask.iloc[0] = True
        if view_mode == "Stacked by All":
            # Keep one bit per participating signal for the visible grid/SVG.
            bits = np.packbits(changed.to_numpy(dtype=bool), axis=1, bitorder="little")
            change_bits = bits[mask.to_numpy(dtype=bool)]
        out = df.loc[mask]
    else:
        raise ValueError(f"Unsupported view mode: {view_mode}")

    # Match only established events, keeping their trigger bits and full-precision clocks.
    reply = choices(out, filters, request) if request else None
    keep = matching_rows(out, filters)
    if keep is not None:
        out = out.loc[keep]
        if change_bits is not None:
            change_bits = change_bits[keep.to_numpy(dtype=bool)]
    displayed_times = seconds.loc[out.index]
    # Compute differences before rounding, including across omitted source rows.
    elapsed_ms = rounded_milliseconds(displayed_times, origin)
    delta_ms = rounded_milliseconds(displayed_times, displayed_times.shift())
    out = out.copy(deep=False)
    out.insert(0, ELAPSED_COLUMN, elapsed_ms / 1000)
    # A single text dtype keeps the dash and millisecond values Arrow-compatible.
    out.insert(1, DELTA_COLUMN, delta_ms.astype("Int64").astype("string").fillna("-"))
    out.insert(0, "_source_row", out.index.astype(str))
    return out.reset_index(drop=True), change_bits, reply


def measurement_seconds(milliseconds: float) -> str:
    return f"{milliseconds / 1000:.3f}".rstrip("0").rstrip(".") + " s"


def show_measurement(rows: list[str], seconds: pd.Series, origin: float) -> None:
    if len(rows) < 2:
        st.caption("Select a row, then Ctrl + click (⌘ + click on Mac) another row to measure Δt.")
        return
    # Order only the measurement. The source preview follows click order.
    first, second = sorted(float(seconds.at[int(row)]) for row in rows)
    gap = rounded_milliseconds(second, first)
    # Apply thresholds before rounding, then use the same millisecond count for all units.
    duration = f"{gap:.0f} ms"
    if second > first + 1:
        units = measurement_seconds(gap)
        if second > first + 60:
            minutes, remainder = divmod(int(gap), 60_000)
            units += f", {minutes} min {measurement_seconds(remainder)}"
        duration += f" ({units})"
    start, end = (measurement_seconds(rounded_milliseconds(t, origin)) for t in (first, second))
    # Only the computed gap shares the grid's change highlight.
    st.html(Path(__file__).resolve().parents[1] / "framework" / "stacked_measurement.css")
    st.markdown(
        '<span class="stacked-measurement">'
        f'<strong style="background-color: {CHANGE_BACKGROUND}; color: {CHANGE_TEXT}">Δt = {duration}</strong>'
        f" · {start} → {end}</span>",
        unsafe_allow_html=True,
    )


def show_source_rows(rows: list[str], anchor_col: str) -> None:
    if not rows:
        return
    preferred = [time_col, anchor_col]
    columns = preferred + [c for c in df_filtered if c not in preferred]
    preview = df_filtered.loc[[int(row) for row in rows], columns]
    st.markdown("**Selected source rows**" if len(rows) == 2 else "**Selected source row**")
    # A deployment can limit each preview to just one row.
    for start in range(0, len(rows), MAX_PREVIEW):
        st.dataframe(preview.iloc[start:start + MAX_PREVIEW], width="stretch")


def configure_grid(
    view_df: pd.DataFrame,
    restore_scroll: bool,
    highlight_columns: tuple[str, ...],
    checklists: list[str],
    filters: dict,
    reply: str | None,
) -> dict:
    gb = GridOptionsBuilder.from_dataframe(view_df)

    gb.configure_default_column(
        min_column_width=60,
        maxWidth=140,
        resizable=True,
        sortable=False,
        filter=False,
        editable=False,
        lockPinned=True,
    )

    gb.configure_column("_source_row", hide=True, lockVisible=True, suppressMovable=True)
    gb.configure_column(
        ELAPSED_COLUMN, width=155, minWidth=130, maxWidth=190, pinned="left", suppressMovable=True, filter=False,
        valueFormatter=JsCode("function(params) { const value = Number(params.value); return value === 0 ? '0' : value.toFixed(3); }"),
    )
    # The timing columns both stay pinned as the user scrolls through signals.
    gb.configure_column(DELTA_COLUMN, width=105, minWidth=95, maxWidth=130, pinned="left",
                        suppressMovable=True, filter=False)
    for col in view_df.columns[3:]:
        # Fractional signals only need the threshold editor, never a distinct-value scan.
        rule = filters.get(col, {})
        gb.configure_column(
            col, width=110, minWidth=86, filter="stackedChecklist", suppressHeaderMenuButton=True,
            filterParams=dict(stackedFloat=pd.api.types.is_float_dtype(view_df[col].dtype),
                              stackedList=col in checklists,
                              stackedComparison=rule if "operator" in rule else None),
            headerClass="stacked-filtered" if col in filters else None,
        )
    for index, col in enumerate(highlight_columns):
        offset = (index // 8) * 2
        bit = 1 << (index % 8)
        gb.configure_column(col, cellClassRules={"stacked-change": JsCode(f"""
            function(params) {{
                const bits = params.context?.stackedChanges?.[params.data?._source_row];
                return Boolean(bits && (parseInt(bits.slice({offset}, {offset + 2}), 16) & {bit}));
            }}
        """)})

    # A third Ctrl/Command click starts over, so only the click handler changes the pair.
    grid_options = {
        "rowSelection": {"mode": "multiRow", "checkboxes": False, "headerCheckbox": False,
                         "enableClickSelection": False},
        "context": {"stackedSelection": selected_sources(), "restoreScroll": restore_scroll},
        "onFirstDataRendered": JsCode("""
            function(params) {
                const ids = params.context.stackedSelection;
                for (const id of ids) params.api.getRowNode(id)?.setSelected(true);
                const target = params.api.getRowNode(ids.at(-1));
                if (target && params.context.restoreScroll) params.api.ensureIndexVisible(target.rowIndex, "top");
            }
        """),
        "onRowDataUpdated": JsCode("""
            function(params) {
                for (const id of params.context.stackedSelection) params.api.getRowNode(id)?.setSelected(true);
            }
        """),
        "ensureDomOrder": True,
        "maintainColumnOrder": True,
        "suppressDragLeaveHidesColumns": True,
        "suppressMovableColumns": st.session_state.get("pending_column_order") is not None,
        "getRowId": JsCode("function(params) { return params.data._source_row; }"),
    }

    # Apply the mask on the server before paging. AG Grid only presents the filter controls.
    grid_options["components"] = {"stackedChecklist": checklist_component()}
    if reply:
        grid_options["context"]["stackedChoices"] = reply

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
    # Keep the original order for exports and chronological order for event views.
    return report_time_views(st.session_state.get("dataset"), df_full, df_filtered, time_col)


def apply_preset_view(view) -> None:
    st.session_state["column_filters"] = {}
    st.session_state.pop("choice_request", None)
    columns = list(view.columns)
    st.session_state["selected_columns_ordered"] = columns
    st.set_widget_value("selected_columns_widget", columns)
    set_exclusions(view.exclusions)
    st.set_widget_value("view_mode", view.mode)
    mark_grid_for_remount_and_restore()


def append_associated_columns(columns) -> None:
    current = st.session_state["selected_columns_ordered"]
    eligible = set(selectable_columns)
    ordered = list(dict.fromkeys([*current, *(column for column in columns if column in eligible)]))
    if ordered != current:
        # Preserve the anchor, exclusion rule and preset baseline just as manual additions do.
        commit_column_order(ordered)
        set_exclusions(st.session_state["stacked_exclusion_cols"])
        mark_grid_for_remount_and_restore()


st.html(Path(__file__).resolve().parents[1] / "framework" / "criteria_editor.css")


def export_table(rows, selected_columns):
    # Match the grid's elapsed display and omit the internal row ID.
    table = rows.loc[:, [ELAPSED_COLUMN, DELTA_COLUMN, *selected_columns]]
    table[ELAPSED_COLUMN] = table[ELAPSED_COLUMN].map(
        lambda value: "0" if float(value) == 0 else f"{float(value):.3f}"
    )
    return table


@st.fragment
def render_stacked_table() -> None:
    st.subheader("Stacked event table")
    render_presets(st, selectable_columns, apply_preset_view)

    if current_html_export() is None:
        from framework.column_association_editor import render_association_controls

        dataset = st.session_state.get("dataset")
        headers = dataset.available if dataset is not None else df_full.columns
        render_association_controls(st, headers, df_full.columns, selectable_columns, append_associated_columns)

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

    checklists = checklist_columns(st.session_state.get("dataset"), df_full, selected_columns)
    filters = {name: rule for name, rule in st.session_state["column_filters"].items()
               if name in selected_columns}
    st.session_state["column_filters"] = filters
    if not selected_columns:
        set_selection([])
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

    seconds, ordered_seconds = filtered_times()
    invalid_count = int(seconds.isna().sum())
    if invalid_count:
        st.warning(f"Skipped {invalid_count:,} rows with missing or invalid % Time readings.")
    if not seconds.notna().any():
        set_selection([])
        st.info("The event table needs at least one numeric % Time reading in the current view.")
        return

    anchor_col = selected_columns[0]
    view_mode = st.session_state["view_mode"]
    exclusion_cols = tuple(
        c for c in st.session_state.get("stacked_exclusion_cols", [])
        if c in selected_columns
    )

    compare_cols = tuple(col for col in selected_columns if col not in exclusion_cols) or (anchor_col,)
    request = st.session_state.pop("choice_request", None)
    origin = get_time_origin()
    view_df, change_bits, reply = build_view_cached(
        df=df_filtered,
        selected_columns=tuple(selected_columns),
        view_mode=view_mode,
        compare_cols=compare_cols if view_mode == "Stacked by All" else (),
        seconds=ordered_seconds,
        origin=origin,
        filters=filters,
        request=request if request and request["column"] in checklists else None,
    )

    # Validate against all matching events before paging, including an off-page partner.
    rows = [row for row in selected_sources() if view_df["_source_row"].eq(row).any()]
    set_selection(rows)
    if not rows:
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
    if filters:
        st.button("Clear all filters", on_click=clear_filters,
                  help="Active column filters · " + ", ".join(filters))
        if view_df.empty:
            st.info("No rows match the column filters. Adjust a header filter or clear all filters.")

    show_measurement(rows, seconds, origin)
    grid_options = configure_grid(
        view_df=view_df,
        checklists=checklists,
        filters=filters,
        reply=reply,
        restore_scroll=st.session_state["pending_restore_scroll"],
        highlight_columns=compare_cols if change_bits is not None else (),
    )

    visible_df = view_df
    page_bits = None

    def page_context(page_df, start):
        # This read-only grid can return its previous selection's data after paging.
        # Capture the slice sent to the browser for the page-sized SVG.
        nonlocal visible_df, page_bits
        visible_df = page_df
        if change_bits is None:
            return None
        # Send only the visible page's flags, keyed by the same ID as the grid rows.
        page_bits = change_bits[start:start + len(page_df)]
        return {"stackedChanges": {
            row: bits.tobytes().hex() for row, bits in zip(page_df["_source_row"], page_bits, strict=True)
        }}

    AgGrid(
        view_df,
        page_context=page_context,
        selected_source_row=st.session_state.get("selected_source_row"),
        preferred_page=st.session_state.pop("preferred_grid_page", None),
        gridOptions=grid_options,
        data_return_mode=DataReturnMode.CUSTOM,
        custom_jscode_for_grid_return=GRID_RETURN,
        update_on=["rowClicked", "cellKeyDown", "columnMoved", "filterModified"],
        should_grid_return=JsCode("""
            function({streamlitRerunEventTriggerName, eventData}) {
                if (streamlitRerunEventTriggerName === "cellKeyDown") return eventData.event.key === " ";
                return streamlitRerunEventTriggerName !== "columnMoved" ||
                    (eventData.finished && eventData.source === "uiColumnMoved");
            }
        """),
        callback=on_grid_update,
        # Restore the committed header order while asking, without resetting the grid page.
        columns_state=[{"colId": name} for name in view_df.columns] if pending_order is not None else None,
        fit_columns_on_grid_load=False,
        allow_unsafe_jscode=True,
        custom_css={".ag-header-cell.stacked-filtered": {
            "background-color": "#dbeafe", "color": "#153e80",
        }, ".ag-cell.stacked-change": {
            "background-color": CHANGE_BACKGROUND, "color": CHANGE_TEXT, "font-weight": "700",
        }},
        theme="streamlit",
        height=450,
        key=event_grid_key(),
        reload_data=False,
    )

    st.session_state["pending_restore_scroll"] = False

    show_source_rows(rows, anchor_col)

    with st.container(horizontal=True):
        prepare_csv = st.button(
            "Prepare CSV export",
            help="Save all matching rows across every grid page in the loaded interval.",
        )
        prepare_svg = st.button(
            "Prepare SVG export",
            help="Save the current grid page as a vector image, including rows reached by scrolling.",
            disabled=visible_df.empty,
        )
    if prepare_csv:
        # Bound formatting memory independently of grid pagination, including for wide views.
        csv = BytesIO()
        chunk_rows = max(1, 100_000 // len(view_df.columns))
        for start in range(0, max(1, len(view_df)), chunk_rows):
            rows = view_df.iloc[start:start + chunk_rows]
            export_table(rows, selected_columns).to_csv(csv, index=False, header=start == 0)
        st.download_button(
            label="⬇️ Download filtered data as CSV",
            data=csv.getvalue(),
            file_name="filtered_sales_data.csv",
            mime="text/csv",
        )
    if prepare_svg:
        from framework.stacked_svg import InteractiveExportTooLarge, render_table_svg

        try:
            svg = render_table_svg(export_table(visible_df, selected_columns), compare_cols, page_bits)
        except InteractiveExportTooLarge:
            st.warning("SVG exceeds the export size limit. Select fewer columns or narrow the filters.")
        else:
            st.download_button(
                "Download SVG", data=svg, file_name="Stacked-Values.svg",
                mime="image/svg+xml", on_click="ignore",
            )

    st.markdown("---")
    st.caption(f"Showing {len(visible_df):,} of {len(view_df):,} matching rows")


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
        report, df_filtered, st.session_state, time_col, filtered_times()[0], get_time_origin()
    )
st.finish_html_export() # end section of HTML export (started as: 'st = st.exportable_page(title="Stacked Values")' - usually end of file)
