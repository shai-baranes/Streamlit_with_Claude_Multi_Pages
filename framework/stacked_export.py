"""On-demand standalone Seconds event table."""
from dataclasses import asdict
from pathlib import Path

import json

import pandas as pd

from framework.config import MAX_INTERACTIVE_EXPORT_MB, MAX_PREVIEW
from framework.export_payload import InteractiveExportTooLarge, PayloadWriter, json_cell
from framework.stacked_filters import SELECTION_JS, checklist_columns
from framework.stacked_presets import MAX_NAME_LENGTH, VIEW_MODES, PresetError, PresetStore


def payload(frame, state, presets, limit, time_column, seconds, origin):
    settings = dict(columns=list(frame), selected=state["selected_columns_ordered"],
                    mode=state["view_mode"], exclusions=state["stacked_exclusion_cols"],
                    active=state.get("active_preset_id"), source=state.get("selected_source_row"),
                    firstSource=state.get("first_source_row"),
                    presets=[asdict(p) for p in presets], pageSize=MAX_PREVIEW, svgLimitBytes=limit,
                    timeColumn=time_column, origin=None if pd.isna(origin) else origin,
                    viewModes=VIEW_MODES, presetNameLimit=MAX_NAME_LENGTH)
    # Include eligibility for hidden fields that readers can add offline.
    dataset = state.get("dataset")
    projection = getattr(dataset, "frame", frame)
    settings["checklists"] = checklist_columns(dataset, projection, frame.columns)
    settings["floats"] = [name for name in frame if pd.api.types.is_float_dtype(projection[name])]
    settings["filters"] = list(state.get("column_filters", {}).items())
    writer = PayloadWriter(limit)
    writer.write(json.dumps(settings)[:-1])
    writer.write(',"rows":')
    # Carry the same parsed numbers used by the live grid alongside the original fields.
    writer.array([str(index), *map(json_cell, values), json_cell(time)]
                 for (index, *values), time in zip(
                     frame.itertuples(index=True, name=None), seconds, strict=True))
    writer.write("}")
    return writer.finish()


def export_stacked_table(report, frame, state, time_column, seconds, origin):
    def build():
        return payload(frame, state, PresetStore().list(), MAX_INTERACTIVE_EXPORT_MB * 1024**2,
                       time_column, seconds, origin)

    try:
        asset = Path(__file__)
        # The shared exporter adds metadata and version before the page emits its title.
        report.blocks.sort(key=lambda block: not block.startswith("<h1>"))
        settings = [block for block in report.blocks if block.startswith('<p class="setting">')]
        html = ""
        if settings:
            html = ('<details class="stacked-report-details"><summary>Report details</summary>'
                    + "".join(settings) + "</details>")
            report.blocks[:] = [block for block in report.blocks if not block.startswith('<p class="setting">')]
        report.component("renderStacked", build, html=html,
                         css=(asset.with_suffix(".css").read_text(encoding="utf8")
                              + asset.with_name("stacked_measurement.css").read_text(encoding="utf8")),
                         js=(SELECTION_JS + asset.with_name("stacked_filters.js").read_text(encoding="utf8")
                             + asset.with_suffix(".js").read_text(encoding="utf8")))
    except InteractiveExportTooLarge:
        report.error = ("Interactive HTML exceeds the configured size limit. "
                        "Narrow the filters or load fewer columns and export again.")
    except (ValueError, PresetError) as exc:
        report.error = str(exc)
