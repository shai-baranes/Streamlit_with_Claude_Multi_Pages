"""Signal filters for the complete chronological event view, before grid paging."""
from functools import cache
import json
from pathlib import Path

import numpy as np
from pandas.api.types import is_float_dtype, is_integer_dtype
from st_aggrid import JsCode

from framework.data import prepared_result
from framework.export_payload import json_cell


def checklist_columns(dataset, frame, columns):
    """Test the loaded projection once, including rows outside the current sidebar filters."""
    def whole_numbers(series):
        for start in range(0, len(series), 65536):
            values = series.iloc[start:start + 65536].to_numpy(dtype=float, na_value=np.nan)
            if not (np.isnan(values) | (np.isfinite(values) & (values == np.trunc(values)))).all():
                return False
        return True

    return [name for name in columns if not is_float_dtype(frame[name]) or prepared_result(
        dataset, frame, ("stacked_whole_numbers", name), lambda: whole_numbers(frame[name])
    )]


def matching_rows(frame, filters, *, skip=None):
    # Small exclusion lists can represent "all except" even in a large ID column.
    mask = None
    for name, rule in filters.items():
        if name == skip:
            continue
        series = frame[name]
        if "operator" in rule:
            # Exclusions affect change detection only. Compare the original event readings.
            threshold = rule["threshold"]
            match = series.gt(threshold) if rule["operator"] == "gt" else series.lt(threshold)
            match = match.fillna(False)
        else:
            match = checklist_match(series, rule)
        mask = match if mask is None else mask & match
    return mask


def checklist_match(series, rule):
    values = [v for v in rule["values"] if v is not None]
    if is_integer_dtype(series) or is_float_dtype(series):
        # HTML stores integers beyond JS safe precision as decimal strings.
        values = [int(v) for v in values]
    match = series.isin(values)
    if None in rule["values"]:
        match |= series.isna()
    return ~match if rule["all"] else match


def choices(frame, filters, request):
    """Send one page of distinct choices. Reopening a filter allows changing its own picks."""
    name = request["column"]
    mask = matching_rows(frame, filters, skip=name)
    series = frame[name] if mask is None else frame.loc[mask, name]
    query = request["query"].lower()
    offset = request["offset"]
    values = []
    for raw in series.unique():
        value = json_cell(raw)
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        label = "(Blank)" if value is None else str(value)
        if query and query not in label.lower():
            continue
        if offset:
            offset -= 1
            continue
        values.append(value)
        if len(values) > 100:
            break
    response = dict(id=request["id"], values=values[:100], more=len(values) > 100,
                    rule=filters.get(name))
    # st-aggrid interprets JsCode markers anywhere in grid options. CSV values are data.
    return json.dumps(response, ensure_ascii=True).replace("::", r"\u003a\u003a")


@cache
def checklist_component():
    return JsCode(Path(__file__).with_suffix(".js").read_text(encoding="utf8"))


SELECTION_JS = Path(__file__).with_name("stacked_selection.js").read_text(encoding="utf8")


GRID_RETURN = JsCode("""
function({streamlitRerunEventTriggerName, eventData}) {
    const api = eventData.api;
    if (streamlitRerunEventTriggerName === "filterModified") {
        return {checklist: eventData.checklist};
    }
    if (streamlitRerunEventTriggerName === "columnMoved") {
        return {event_data: {streamlitRerunEventTriggerName, finished: eventData.finished},
                columns_state: api.getColumnState().map(({colId, hide, pinned}) => ({colId, hide, pinned}))};
    }
    // AgGrid collects the payload before should_grid_return filters modifier key presses.
    if (streamlitRerunEventTriggerName === "cellKeyDown" && eventData.event.key !== " ") return {};
    """ + SELECTION_JS + """
    const context = api.getGridOption("context");
    const ids = stackedSelection(context.stackedSelection, eventData.data._source_row, eventData.event);
    context.stackedSelection = ids;
    for (const node of api.getSelectedNodes()) {
        if (!ids.includes(node.id)) node.setSelected(false);
    }
    for (const id of ids) api.getRowNode(id)?.setSelected(true);
    return {selected_sources: ids};
}
""")
