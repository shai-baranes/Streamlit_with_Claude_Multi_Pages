"""On-demand standalone Seconds event table."""
from dataclasses import asdict
from pathlib import Path

import json

import pandas as pd

from framework.config import MAX_INTERACTIVE_EXPORT_MB, MAX_PREVIEW
from framework.export_payload import InteractiveExportTooLarge, PayloadWriter, json_cell
from framework.stacked_presets import MAX_NAME_LENGTH, VIEW_MODES, PresetError, PresetStore


def payload(frame, state, presets, limit, time_column, seconds, origin):
    # Nullable extension arrays propagate NA through pandas ne/shift. In a
    # selection mask (and any(axis=1)) that comparison contributes no change.
    nullable = [i + 1 for i, dtype in enumerate(frame.dtypes)
                if getattr(dtype, "na_value", None) is pd.NA]
    settings = dict(columns=list(frame), nullable=nullable, selected=state["selected_columns_ordered"],
                    mode=state["view_mode"], exclusions=state["stacked_exclusion_cols"],
                    active=state.get("active_preset_id"), source=state.get("selected_source_row"),
                    presets=[asdict(p) for p in presets], pageSize=MAX_PREVIEW, svgLimitBytes=limit,
                    timeColumn=time_column, origin=None if pd.isna(origin) else origin,
                    viewModes=VIEW_MODES, presetNameLimit=MAX_NAME_LENGTH)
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
        # Keep the original filter and metadata markup in the downloadable document.
        detail_tags = ('<aside class="csv-metadata">', '<p class="report-version">', '<p class="setting">')
        details = [block for block in report.blocks if block.startswith(detail_tags)]
        html = '<details class="stacked-report-details"><summary>Report details</summary>' + "".join(details) + "</details>"
        report.component("renderStacked", build, html=html,
                         css=asset.with_suffix(".css").read_text(encoding="utf8"),
                         js=asset.with_suffix(".js").read_text(encoding="utf8"))
        report.blocks[:] = [block for block in report.blocks if not block.startswith(detail_tags)]
    except InteractiveExportTooLarge:
        report.error = ("Interactive HTML exceeds the configured size limit. "
                        "Narrow the filters or load fewer columns and export again.")
    except (ValueError, PresetError) as exc:
        report.error = str(exc)
