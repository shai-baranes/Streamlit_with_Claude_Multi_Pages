"""
utils.py — shared helpers imported by every page.

TUTORIAL NOTE ───────────────────────────────────────────────────────────────
In a multipage Streamlit app, each page is a separate Python script that
Streamlit runs independently. To share code (CSS, caching, sidebar filters)
across pages we put it in a plain Python module and import it.

st.session_state persists across page navigations within the same browser
session, so the uploaded file and all filter selections survive page switches.
─────────────────────────────────────────────────────────────────────────────
"""

import csv
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cache
from html import escape
import io
from pathlib import Path
import re
import sys
import tomllib
from typing import TextIO
import streamlit as st
# Keep shared filter state without registering a page visit when ingestion imports this module.
from framework.state import current_html_export, PersistentUI
st = PersistentUI(st, "utils")
import pandas as pd
import streamlit.components.v1 as _cv1

# Group 1 of each pattern contains the full key and value shown on the pages.
CSV_HEADER_PATTERNS = [
    re.compile(r"^%.*?\b(version:\s*\d+(?:\.\d+)+)\b(?!\.\w)", re.IGNORECASE),
    re.compile(r"^%.*?\b(start time:\s*\d{2}:\d{2}:\d{2}\.\d{2})\b", re.IGNORECASE),
    re.compile(r"^%.*?\b(end time:\s*\d{2}:\d{2}:\d{2}\.\d{2})\b", re.IGNORECASE),
]

# Match only the complete first CSV field. Keep its original whitespace as its name.
REPORT_TIME_COLUMN = re.compile(r"%[ \t]+Time[ \t]*")
_CLOCK = r"(\d{2}:\d{2}:\d{2})(?:\.\d+(?:[ \t]+\d+)?)?"
_REPORT_FIELDS = (
    ("Subset", re.compile(r"%\s*Dump\s+Report\s*\(\s*Subset\s*=\s*([^\s)].*)\)", re.I)),
    ("Source file", re.compile(r"%\s*source\s+file\s*:\s*(\S.*)", re.I)),
    ("Start time", re.compile(r"%\s*start\s+time\s*:\s*(\d{2}/\d{2}/\d{4})\s+" + _CLOCK + r"\s*", re.I)),
    ("Step", re.compile(r"%\s*step\s+(\d+(?:\.\d+)?)\s*ms\s*", re.I)),
    ("Slot time", re.compile(r"%\s*slot\s+time\s*:\s*" + _CLOCK + r"\s*-\s*" + _CLOCK + r"\s*", re.I)),
)


def _report_entries(line: str, seen: set[str]) -> list[str] | None:
    line = line.rstrip()
    for label, pattern in _REPORT_FIELDS:
        match = pattern.fullmatch(line)
        if match is None:
            continue
        if label in seen:
            return []
        seen.add(label)
        value = match[1].rstrip()
        if label == "Start time":
            value = f"{value} {match[2]}"
        elif label == "Step":
            if "." in value:
                value = value.rstrip("0").rstrip(".")
            value += "ms"
        elif label == "Slot time":
            end = match[2]
            entries = [f"Slot time: {value} - {end}"]
            try:
                elapsed = datetime.strptime(end, "%H:%M:%S") - datetime.strptime(value, "%H:%M:%S")
            except ValueError:
                return entries
            # Timedelta.seconds wraps at midnight. Duration uses the displayed whole seconds.
            minutes, seconds = divmod(elapsed.seconds, 60)
            return [*entries, f"Duration: {minutes:02d}:{seconds:02d} minutes"]
        return [f"{label}: {value}"]
    return None


@dataclass(frozen=True)
class CSVPreamble:
    byte_offset: int
    line_count: int
    entries: tuple[str, ...]


def _insert_elapsed_time(entries: list[str]) -> None:
    times = {}
    for index, entry in enumerate(entries):
        key, _, value = entry.partition(":")
        key = key.casefold()
        if key in {"start time", "end time"}:
            times.setdefault(key, (index, value.strip()))
    if "start time" not in times or "end time" not in times:
        return

    end_index, end_value = times["end time"]
    try:
        start = datetime.strptime(times["start time"][1], "%H:%M:%S.%f")
        end = datetime.strptime(end_value, "%H:%M:%S.%f")
    except ValueError:
        # The stamp text is still useful when it contains an invalid clock time.
        return
    # The stamp contains only clock times, so an earlier end rolls over once.
    elapsed = (end - start) % timedelta(days=1)
    hours, remainder = divmod(elapsed.seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    hundredths = elapsed.microseconds // 10_000
    entries.insert(end_index + 1, f"Elapsed time: {hours:02d}:{minutes:02d}:{seconds:02d}.{hundredths:02d}")


def parse_csv_preamble(source: TextIO) -> CSVPreamble:
    """Read leading % lines from a UTF-8 stream opened with newline=''."""
    marker = source.read(1)
    offset = 0
    if marker == "\ufeff":
        offset = 3
        marker = source.read(1)
    lines = 0
    entries = []
    matched = set()
    report_fields = set()
    limit = csv.field_size_limit()
    while marker == "%":
        remainder = source.readline(limit + 1)
        line = "%" + remainder.rstrip("\r\n")
        first, separator, _ = line.partition(",")
        # A wide column row can exceed the stamp-line limit, so check its first field first.
        if (separator or len(remainder) <= limit) and REPORT_TIME_COLUMN.fullmatch(first):
            break
        if len(remainder) > limit:
            raise ValueError(f"CSV stamp line {lines + 1} exceeds {limit:,} characters after %.")
        report_entries = _report_entries(line, report_fields)
        if report_entries is not None:
            entries.extend(report_entries)
        else:
            line_matches = []
            for index, pattern in enumerate(CSV_HEADER_PATTERNS):
                if index in matched:
                    continue
                match = pattern.match(line)
                if match:
                    line_matches.append((match.start(1), match.group(1)))
                    matched.add(index)
            entries.extend(entry for _, entry in sorted(line_matches))
        # Count raw UTF-8 bytes so pandas can seek without scanning skipped lines.
        offset += 1 + len(remainder.encode("utf-8"))
        lines += 1
        marker = source.read(1)
    source.seek(offset)
    if entries:
        _insert_elapsed_time(entries)
    return CSVPreamble(offset, lines, tuple(entries))


def csv_metadata_entries() -> tuple[str, ...]:
    """Return the active dataset's saved metadata for live and exported pages."""
    dataset = st.session_state.get("dataset")
    header = getattr(dataset, "header", None)
    return header.preamble.entries if header is not None else ()


@cache
def application_version() -> str:
    """Read the release version once per server process."""
    try:
        with Path(__file__).with_name("pyproject.toml").open("rb") as project_file:
            return tomllib.load(project_file)["project"]["version"]
    except FileNotFoundError:
        # Source-only deployments can still run if the release manifest is missing.
        return "unavailable"


def application_version_caption() -> str:
    return f"flight-story ver: {application_version()}"


def render_csv_metadata() -> None:
    """Show the active dataset's metadata above the application version."""
    entries = csv_metadata_entries()
    if entries:
        colors = ("#2563eb", "#15803d", "#7c3aed")
        bullets = []
        for index, entry in enumerate(entries):
            # Keep paths copyable with their original spacing and all stamp text literal.
            color = colors[index % len(colors)]
            bullets.append(f'<div style="white-space:pre-wrap;overflow-wrap:anywhere">'
                           f'<span style="color:{color}">●</span> {escape(entry)}</div>')
        with st.container(border=True):
            st.markdown("<div><strong>CSV metadata</strong>" + "".join(bullets) + "</div>",
                        unsafe_allow_html=True)
    st.caption(application_version_caption())


# ── Shared CSS ────────────────────────────────────────────────────────────────
# Light theme: white/light-grey backgrounds, dark text, indigo/teal accents.
# NOTE: In Streamlit 1.12, config.toml theming is not fully supported and
# class-based CSS is often overridden by Streamlit's own injected styles.
# We keep the CSS for elements Streamlit doesn't override (metric cards, headers)
# but tutorial boxes now use inline styles to guarantee their appearance.
CSS = """
<style>
    /* ── Page background ── */
    .main  { background-color: #f5f7fa; }
    .stApp { background-color: #f5f7fa; }

    /* ── Sidebar ── */
    [data-testid="stSidebar"] { background-color: #ffffff; border-right: 1px solid #e2e8f0; }

    /* ── KPI metric cards ── */
    [data-testid="metric-container"] {
        background: linear-gradient(135deg, #ffffff 0%, #eef2ff 100%);
        border: 1px solid #c7d2fe;
        border-radius: 12px;
        padding: 16px;
        box-shadow: 0 1px 4px rgba(99,102,241,0.08);
    }

    /* ── Section headers ── */
    .section-header {
        font-size: 1.4rem;
        font-weight: 700;
        color: #1e293b;
        border-left: 4px solid #6366f1;
        padding-left: 12px;
        margin: 24px 0 12px 0;
    }

    /* ── General text ── */
    h1, h2, h3 { color: #1e293b !important; }
    p, li       { color: #374151; }
</style>
"""

# ── Tutorial box HTML ─────────────────────────────────────────────────────────
# TUTORIAL NOTE:
# In Streamlit 1.12, class-based CSS targeting custom divs is unreliable —
# Streamlit's own injected stylesheet often wins the specificity battle.
# The solution is inline styles, which always have the highest CSS specificity
# and cannot be overridden by any external stylesheet.
def tutorial_box(html_content: str) -> None:
    """Render a styled tutorial callout box using fully inline styles."""
    report = current_html_export()
    if report is not None:
        report.rich_text(html_content)
    st.markdown(f"""
<div style="
    background: #eff6ff;
    border: 1px solid #bfdbfe;
    border-left: 4px solid #3b82f6;
    border-radius: 8px;
    padding: 16px 20px;
    margin: 12px 0;
    font-size: 0.88rem;
    color: #1e293b;
    line-height: 1.7;
    font-family: sans-serif;
">
{html_content}
</div>
""", unsafe_allow_html=True)

def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


# ── CSV loader (cached) ───────────────────────────────────────────────────────
# @st.cache
@st.cache_data
def load_csv(file_bytes: bytes) -> pd.DataFrame:
    """
    TUTORIAL NOTE ───────────────────────────────────────────────────────────
    Accepts bytes (not UploadedFile) so the argument is hashable for @st.cache.
    Derives time columns if they are absent from the CSV.
    ─────────────────────────────────────────────────────────────────────────
    """
    with io.TextIOWrapper(io.BytesIO(file_bytes), encoding="utf-8", newline="") as source:
        parse_csv_preamble(source)
        df = pd.read_csv(source)
    # df["Date"] = pd.to_datetime(df["Date"])
    df["Date"] = pd.to_datetime(df["Date"], dayfirst=True)
    if "Year"     not in df.columns: df["Year"]     = df["Date"].dt.year
    if "MonthNum" not in df.columns: df["MonthNum"]  = df["Date"].dt.month
    if "Month"    not in df.columns: df["Month"]     = df["Date"].dt.strftime("%b")
    if "Quarter"  not in df.columns: df["Quarter"]   = df["Date"].dt.quarter.apply(lambda q: f"Q{q}")
    return df.sort_values("Date").reset_index(drop=True)


# ── Upload gate ───────────────────────────────────────────────────────────────
def require_data() -> pd.DataFrame:
    """
    Call at the top of every page.
    Returns df_full if a file has been uploaded, otherwise shows the upload
    prompt and calls st.stop() so nothing else on the page renders.

    TUTORIAL NOTE ───────────────────────────────────────────────────────────
    st.session_state["df_full"] acts as a cross-page data store.
    The file is uploaded once on the home page; every other page reads it
    from session_state without re-uploading.
    ─────────────────────────────────────────────────────────────────────────
    """
    # Cover legacy pages that bypass the persistent UI wrapper, including empty sessions.
    from framework.admin_runtime import activity
    import sys
    activity(sys._getframe(1).f_code.co_filename)
    if st.session_state.get("df_full") is None:
        st.warning("⚠️ No data loaded yet. Please go to the **Home** page and upload a CSV file.")
        st.stop()
    # Refresh the private directory lease while a user works on any page.
    if st.session_state.get("session_id"):
        from framework.data import session_directory
        session_directory(st.session_state["session_id"])
    # Header-only CSVs remain valid uploads but cannot drive ranges or aggregations.
    if st.session_state["df_full"].empty:
        st.info("The loaded CSV has no data rows. Upload a file with records to analyze.")
        st.stop()
    return st.session_state["df_full"]


# ── Sidebar filters ───────────────────────────────────────────────────────────
def sales_filter_options(frame):
    from framework.data import prepared_result

    def build():
        choices = {name: sorted(frame[name].dropna().unique().tolist())
                   for name in ("Year", "Region", "Category", "Segment")}
        return choices, float(frame["Revenue"].min()), float(frame["Revenue"].max())

    # Unexpectedly high-cardinality sales fields should not become a retained copy.
    def bounded(result):
        return sum(sys.getsizeof(value) for values in result[0].values()
                   for value in values) <= 1024**2

    return prepared_result(st.session_state.get("dataset"), frame, "sales_filters",
                           build, retain=bounded)


def sidebar_filters(df_full: pd.DataFrame) -> pd.DataFrame:
    """
    Renders all sidebar filters and returns the filtered DataFrame.
    Call once per page — widget keys are stable so session_state
    preserves selections when navigating between pages.
    """
    # Generic files bypass sales-only filters; Engineering Explorer supplies field filters.
    if not {"Year", "Region", "Category", "Segment", "Revenue", "Deal_Won"}.issubset(df_full.columns):
        return df_full
    choices, rev_min, rev_max = sales_filter_options(df_full)
    with st.sidebar:
        st.image("https://streamlit.io/images/brand/streamlit-mark-color.png", width=40) # TBD replace it with a locally saved image to avoid external dependency   
        st.title("🎛️ Filters")
        st.markdown("---")

        # ── helper: bi-directional All checkbox ──────────────────────────────
        def _all_multiselect(label, emoji, all_opts, cb_key, ms_key, prev_key):
            _prev = st.session_state.get(prev_key, all_opts)
            _cur  = st.session_state.get(ms_key,   all_opts)
            if set(_cur) < set(_prev) and st.session_state.get(cb_key, True):
                st.session_state[cb_key] = False
            # all_cb = st.checkbox(f"All {label}", value=True, key=cb_key) # no need for user defined 'All' button since the drop-down option already includes 'All'    
            # if all_cb:
            #     st.session_state[ms_key] = all_opts
            selected = st.multiselect(
                f"{emoji} {label}", options=all_opts, default=all_opts, key=ms_key,
            )
            st.session_state[prev_key] = st.session_state.get(ms_key, all_opts)
            return selected
            # return all_opts if all_cb else selected

        # Missing category values cannot be sorted alongside strings in widget options.
        selected_years = _all_multiselect(
            "Years", "📅",
            choices["Year"],
            "all_years_cb", "ms_years", "ms_years_prev",
        )
        selected_regions = _all_multiselect(
            "Regions", "🌍",
            choices["Region"],
            "all_regions_cb", "ms_regions", "ms_regions_prev",
        )
        selected_categories = _all_multiselect(
            "Categories", "🏷️",
            choices["Category"],
            "all_cats_cb", "ms_categories", "ms_categories_prev",
        )
        selected_segments = _all_multiselect(
            "Segments", "🎯",
            choices["Segment"],
            "all_segs_cb", "ms_segments", "ms_segments_prev",
        )

        st.markdown("---")
        # Constant or empty revenue ranges cannot be represented by a Streamlit slider.
        revenue_range = (rev_min, rev_max)
        if pd.notna(rev_min) and pd.notna(rev_max) and rev_min < rev_max:
            revenue_range = st.slider(
                "💰 Revenue Range ($)",
                min_value=rev_min, max_value=rev_max,
                value=(rev_min, rev_max), format="$%.0f",
            )
        st.markdown("---")
        won_only = st.checkbox("🏆 Won Deals Only", value=False)
        st.caption(f"Total records: {len(df_full):,}")

    # Browser sliders can round floating endpoints; retain inclusive dataset boundaries.
    import math
    low, high = revenue_range
    if math.isclose(low, rev_min, rel_tol=1e-6, abs_tol=1e-8):
        low = rev_min
    if math.isclose(high, rev_max, rel_tol=1e-6, abs_tol=1e-8):
        high = rev_max
    revenue_range = (low, high)

    report = current_html_export()
    if report is not None:
        for label, selection in (("Years", selected_years), ("Regions", selected_regions),
                                 ("Categories", selected_categories), ("Segments", selected_segments),
                                 ("Revenue range", revenue_range), ("Won deals only", won_only)):
            report.setting(label, selection)

    # Apply filters
    df = df_full[
        (df_full["Year"].isin(selected_years))
        & (df_full["Region"].isin(selected_regions))
        & (df_full["Category"].isin(selected_categories))
        & (df_full["Segment"].isin(selected_segments))
        & (df_full["Revenue"].between(*revenue_range))
    ]
    if won_only:
        df = df[df["Deal_Won"] == True]
    return df


# ── Sidebar filters ───────────────────────────────────────────────────────────
def sidebar_filters_2(df_full: pd.DataFrame) -> pd.DataFrame:
    """
    Renders all sidebar filters and returns the filtered DataFrame.
    Call once per page — widget keys are stable so session_state
    preserves selections when navigating between pages.
    """
    with st.sidebar:
        st.image("https://streamlit.io/images/brand/streamlit-mark-color.png", width=40)
        st.title("🎛️ Filters")
        st.markdown("---")

        # ── helper: bi-directional All checkbox ──────────────────────────────
        def _all_multiselect(label, emoji, all_opts, cb_key, ms_key, prev_key):
            _prev = st.session_state.get(prev_key, all_opts)
            _cur  = st.session_state.get(ms_key,   all_opts)
            if set(_cur) < set(_prev) and st.session_state.get(cb_key, True):
                st.session_state[cb_key] = False
            all_cb = st.checkbox(f"All {label}", value=True, key=cb_key)
            if all_cb:
                st.session_state[ms_key] = all_opts
            selected = st.multiselect(
                f"{emoji} {label}", options=all_opts, default=all_opts, key=ms_key,
            )
            st.session_state[prev_key] = st.session_state.get(ms_key, all_opts)
            return all_opts if all_cb else selected

        # Missing category values cannot be sorted alongside strings in widget options.
        selected_years = _all_multiselect(
            "Years", "📅",
            sorted(df_full["Year"].dropna().unique().tolist()),
            "all_years_cb", "ms_years", "ms_years_prev",
        )
        selected_regions = _all_multiselect(
            "Regions", "🌍",
            sorted(df_full["Region"].dropna().unique().tolist()),
            "all_regions_cb", "ms_regions", "ms_regions_prev",
        )
        # selected_categories = _all_multiselect(
        #     "Categories", "🏷️",
        #     sorted(df_full["Category"].dropna().unique().tolist()),
        #     "all_cats_cb", "ms_categories", "ms_categories_prev",
        # )
        # selected_segments = _all_multiselect(
        #     "Segments", "🎯",
        #     sorted(df_full["Segment"].dropna().unique().tolist()),
        #     "all_segs_cb", "ms_segments", "ms_segments_prev",
        # )

        # st.markdown("---")
        # rev_min = float(df_full["Revenue"].min())
        # rev_max = float(df_full["Revenue"].max())
        # revenue_range = st.slider(
        #     "💰 Revenue Range ($)",
        #     min_value=rev_min, max_value=rev_max,
        #     value=(rev_min, rev_max), format="$%.0f",
        # )
        # st.markdown("---")
        won_only = st.checkbox("🏆 Won Deals Only", value=False)
        st.caption(f"Total records: {len(df_full):,}")

    # Apply filters
    df = df_full[
        (df_full["Year"].isin(selected_years))
        & (df_full["Region"].isin(selected_regions))
        # & (df_full["Category"].isin(selected_categories))
        # & (df_full["Segment"].isin(selected_segments))
        # & (df_full["Revenue"].between(*revenue_range))
    ]
    if won_only:
        df = df[df["Deal_Won"] == True]
    return df

def my_func(chart_name):
    _cv1.html(f"""
    <div id="coord-box" style="
        font-family: monospace;
        font-size: 13px;
        line-height: 1.45;
        padding: 8px 14px;
        background: #eff6ff;
        border: 1px solid #bfdbfe;
        border-left: 4px solid #3b82f6;
        border-radius: 6px;
        min-height: 92px;
        color: #1e293b;
        white-space: pre-line;
    ">
        🖊 Click points on the chart to see both points and deltas.
    </div>

    <script>
    (function() {{
        var coordBox = document.getElementById("coord-box");
        var pt1 = null;
        var pt2 = null;

        function findPlotDiv() {{
            var candidates = [];
            try {{
                window.parent.document.querySelectorAll(".js-plotly-plot")
                    .forEach(function(d) {{ candidates.push(d); }});
            }} catch(e) {{}}
            try {{
                window.parent.document.querySelectorAll("iframe")
                    .forEach(function(fr) {{
                        try {{
                            fr.contentDocument.querySelectorAll(".js-plotly-plot")
                                .forEach(function(d) {{ candidates.push(d); }});
                        }} catch(e) {{}}
                    }});
            }} catch(e) {{}}
            for (var i = candidates.length - 1; i >= 0; i--) {{
                var t = candidates[i].querySelector(".gtitle");
                if (t && t.textContent.indexOf("{chart_name}") !== -1) return candidates[i];
            }}
            return candidates[candidates.length - 1] || null;
        }}

        function fmt(v, digits) {{
            if (v === null || v === undefined) return "--";
            if (typeof v === "number") return v.toFixed(digits || 4);
            return String(v);
        }}

        function toNum(v) {{
            if (typeof v === "number") return v;

            var d = new Date(v);
            if (!isNaN(d.getTime())) return d.getTime();

            var n = Number(v);
            if (!isNaN(n)) return n;

            return null;
        }}

        function renderBox() {{
            if (!pt1 && !pt2) {{
                coordBox.innerHTML = "🖊 Click points on the chart to see both points and deltas.";
                return;
            }}

            var x1 = pt1 ? pt1.x : null;
            var y1 = pt1 ? pt1.y : null;
            var x2 = pt2 ? pt2.x : null;
            var y2 = pt2 ? pt2.y : null;

            var x1n = toNum(x1);
            var x2n = toNum(x2);
            var y1n = toNum(y1);
            var y2n = toNum(y2);

            var dx = (x1n !== null && x2n !== null) ? (x2n - x1n) : null;
            var dy = (y1n !== null && y2n !== null) ? (y2n - y1n) : null;

            coordBox.innerHTML =
                "<b>Point 1</b>: x1 = " + fmt(x1, 4) + " | y1 = " + fmt(y1, 4) + "<br>" +
                "<b>Point 2</b>: x2 = " + fmt(x2, 4) + " | y2 = " + fmt(y2, 4) + "<br>" +
                "<b>Delta</b>: dx = " + (dx === null ? "--" : fmt(dx, 4)) +
                " | dy = " + (dy === null ? "--" : fmt(dy, 4));
        }}

        function attach() {{
            var plotDiv = findPlotDiv();
            if (!plotDiv) {{ setTimeout(attach, 600); return; }}
            if (plotDiv._coordListenerAttached) return;
            plotDiv._coordListenerAttached = true;

            plotDiv.on("plotly_click", function(data) {{
                if (!data || !data.points || !data.points.length) return;

                var pt = data.points[0];
                var newPt = {{
                    x: pt.x,
                    y: pt.y,
                    pointNumber: pt.pointNumber
                }};

                if (pt1 === null) {{
                    pt1 = newPt;
                }} else if (pt2 === null) {{
                    pt2 = newPt;
                }} else {{
                    pt1 = pt2;
                    pt2 = newPt;
                }}

                renderBox();
            }});

            plotDiv.on("plotly_doubleclick", function() {{
                pt1 = null;
                pt2 = null;
                renderBox();
            }});

            renderBox();
        }}

        if (document.readyState === "complete") {{ attach(); }}
        else {{ window.addEventListener("load", attach); }}

        setTimeout(attach, 1000);
        setTimeout(attach, 2500);
    }})();
    </script>
    """, height=110)


# console.log("plotly_click", data);
def my_func(chart_name):
    _cv1.html(f"""
    <div id="coord-box" style="
        font-family: monospace;
        font-size: 13px;
        line-height: 1.45;
        padding: 8px 14px;
        background: #eff6ff;
        border: 1px solid #bfdbfe;
        border-left: 4px solid #3b82f6;
        border-radius: 6px;
        min-height: 92px;
        color: #1e293b;
        white-space: pre-line;
    ">
        🖊 Click points on the chart to see both points and deltas.
    </div>

    <script>
    (function() {{
        var coordBox = document.getElementById("coord-box");
        var pt1 = null;
        var pt2 = null;
        var waitingForSecondPoint = false;

        function findPlotDiv() {{
            var candidates = [];
            try {{
                window.parent.document.querySelectorAll(".js-plotly-plot")
                    .forEach(function(d) {{ candidates.push(d); }});
            }} catch(e) {{}}
            try {{
                window.parent.document.querySelectorAll("iframe")
                    .forEach(function(fr) {{
                        try {{
                            fr.contentDocument.querySelectorAll(".js-plotly-plot")
                                .forEach(function(d) {{ candidates.push(d); }});
                        }} catch(e) {{}}
                    }});
            }} catch(e) {{}}

            for (var i = candidates.length - 1; i >= 0; i--) {{
                var t = candidates[i].querySelector(".gtitle");
                if (t && t.textContent.indexOf({chart_name!r}) !== -1) return candidates[i];
            }}
            return candidates[candidates.length - 1] || null;
        }}

        function fmt(v, digits) {{
            if (v === null || v === undefined) return "--";
            if (typeof v === "number") return v.toFixed(digits || 4);
            return String(v);
        }}

        function toNum(v) {{
            if (v === null || v === undefined) return null;
            if (typeof v === "number") return v;

            var d = new Date(v);
            if (!isNaN(d.getTime())) return d.getTime();

            var n = Number(v);
            if (!isNaN(n)) return n;

            return null;
        }}

        function renderBox() {{
            if (!coordBox) return;

            if (!pt1 && !pt2) {{
                coordBox.innerHTML = "🖊 Click points on the chart to see both points and deltas.";
                return;
            }}

            var x1 = pt1 ? pt1.x : null;
            var y1 = pt1 ? pt1.y : null;
            var x2 = pt2 ? pt2.x : null;
            var y2 = pt2 ? pt2.y : null;

            var x1n = toNum(x1);
            var x2n = toNum(x2);
            var y1n = toNum(y1);
            var y2n = toNum(y2);

            var dx = (x1n !== null && x2n !== null) ? (x2n - x1n) : null;
            var dy = (y1n !== null && y2n !== null) ? (y2n - y1n) : null;

            coordBox.innerHTML =
                "<b>Point 1</b>: x1 = " + fmt(x1, 4) + " | y1 = " + fmt(y1, 4) + "<br>" +
                "<b>Point 2</b>: x2 = " + fmt(x2, 4) + " | y2 = " + fmt(y2, 4) + "<br>" +
                "<b>Delta</b>: dx = " + (dx === null ? "--" : fmt(dx, 4)) +
                " | dy = " + (dy === null ? "--" : fmt(dy, 4));
        }}

        function resetPoints() {{
            pt1 = null;
            pt2 = null;
            waitingForSecondPoint = false;
            renderBox();
        }}

        function attach() {{
            var plotDiv = findPlotDiv();

            console.log("attach() called");
            console.log("plotDiv found:", plotDiv);
            console.log("plotDiv has .on:", !!(plotDiv && plotDiv.on));
            console.log("plotDiv class:", plotDiv ? plotDiv.className : null);

            if (!plotDiv) {{
                console.log("No plotDiv yet, retrying...");
                setTimeout(attach, 600);
                return;
            }}

            if (typeof plotDiv.on !== "function") {{
                console.log("plotDiv exists but .on is not ready, retrying...");
                setTimeout(attach, 600);
                return;
            }}

            if (plotDiv._coordListenerAttached) {{
                console.log("Listener already attached");
                return;
            }}

            plotDiv._coordListenerAttached = true;
            console.log("Attaching plotly_click listener");

            plotDiv.on("plotly_click", function(data) {{
                console.log("plotly_click fired", data);

                if (!data || !data.points || !data.points.length) return;

                var pt = data.points[0];
                var newPt = {{
                    x: pt.x,
                    y: pt.y,
                    pointNumber: pt.pointNumber
                }};

                if (!waitingForSecondPoint) {{
                    pt1 = newPt;
                    pt2 = null;
                    waitingForSecondPoint = true;
                }} else {{
                    pt2 = newPt;
                    waitingForSecondPoint = false;
                }}

                renderBox();
            }});

            plotDiv.on("plotly_doubleclick", function() {{
                console.log("plotly_doubleclick fired");
                resetPoints();
            }});

            renderBox();
        }}


        if (document.readyState === "complete") {{
            attach();
        }} else {{
            window.addEventListener("load", attach);
        }}

        setTimeout(attach, 1000);
        setTimeout(attach, 2500);
    }})();
    </script>
    """, height=110)


# console.log("plotly_click", data);
def my_func__3(chart_name):
    _cv1.html(f"""
    <div id="coord-box" style="
        font-family: monospace;
        font-size: 13px;
        line-height: 1.45;
        padding: 8px 14px;
        background: #eff6ff;
        border: 1px solid #bfdbfe;
        border-left: 4px solid #3b82f6;
        border-radius: 6px;
        min-height: 92px;
        color: #1e293b;
        white-space: pre-line;
    ">
        🖊 Click points on the chart to see both points and deltas.
    </div>

    <script>
    (function() {{
        var parentWin = window.parent;
        var parentDoc = parentWin.document;

        if (!parentWin.__coordToolState) {{
            parentWin.__coordToolState = {{
                pt1: null,
                pt2: null,
                waitingForSecondPoint: false,
                attachedPlots: {{}}
            }};
        }}

        var state = parentWin.__coordToolState;
        var localBox = document.getElementById("coord-box");

        function fmt(v, digits) {{
            if (v === null || v === undefined) return "--";
            if (typeof v === "number") return v.toFixed(digits || 4);
            return String(v);
        }}

        function toNum(v) {{
            if (v === null || v === undefined) return null;
            if (typeof v === "number") return v;

            var d = new Date(v);
            if (!isNaN(d.getTime())) return d.getTime();

            var n = Number(v);
            if (!isNaN(n)) return n;

            return null;
        }}

        function renderBox() {{
            if (!localBox) return;

            var pt1 = state.pt1;
            var pt2 = state.pt2;

            if (!pt1 && !pt2) {{
                localBox.innerHTML = "🖊 Click points on the chart to see both points and deltas.";
                return;
            }}

            var x1 = pt1 ? pt1.x : null;
            var y1 = pt1 ? pt1.y : null;
            var x2 = pt2 ? pt2.x : null;
            var y2 = pt2 ? pt2.y : null;

            var x1n = toNum(x1);
            var x2n = toNum(x2);
            var y1n = toNum(y1);
            var y2n = toNum(y2);

            var dx = (x1n !== null && x2n !== null) ? (x2n - x1n) : null;
            var dy = (y1n !== null && y2n !== null) ? (y2n - y1n) : null;

            localBox.innerHTML =
                "<b>Point 1</b>: x1 = " + fmt(x1, 4) + " | y1 = " + fmt(y1, 4) + "<br>" +
                "<b>Point 2</b>: x2 = " + fmt(x2, 4) + " | y2 = " + fmt(y2, 4) + "<br>" +
                "<b>Delta</b>: dx = " + (dx === null ? "--" : fmt(dx, 4)) +
                " | dy = " + (dy === null ? "--" : fmt(dy, 4));
        }}

        function resetPoints() {{
            state.pt1 = null;
            state.pt2 = null;
            state.waitingForSecondPoint = false;
            renderBox();
        }}

        function findPlotDiv() {{
            var candidates = [];
            try {{
                parentDoc.querySelectorAll(".js-plotly-plot").forEach(function(d) {{
                    candidates.push(d);
                }});
            }} catch (e) {{}}

            for (var i = candidates.length - 1; i >= 0; i--) {{
                var d = candidates[i];
                var titleEl = d.querySelector(".gtitle");
                var titleText = titleEl ? titleEl.textContent : "";
                if (typeof d.on === "function" && titleText.indexOf({chart_name!r}) !== -1) {{
                    return d;
                }}
            }}

            for (var j = candidates.length - 1; j >= 0; j--) {{
                if (typeof candidates[j].on === "function") return candidates[j];
            }}

            return null;
        }}

        function attach() {{
            var plotDiv = findPlotDiv();
            if (!plotDiv || typeof plotDiv.on !== "function") {{
                setTimeout(attach, 700);
                return;
            }}

            var plotKey = plotDiv.id || ("plot_" + Array.from(parentDoc.querySelectorAll(".js-plotly-plot")).indexOf(plotDiv));

            if (state.attachedPlots[plotKey]) {{
                renderBox();
                return;
            }}

            state.attachedPlots[plotKey] = true;

            plotDiv.on("plotly_click", function(data) {{
                if (!data || !data.points || !data.points.length) return;

                var pt = data.points[0];
                var newPt = {{
                    x: pt.x,
                    y: pt.y,
                    pointNumber: pt.pointNumber
                }};

                if (!state.waitingForSecondPoint) {{
                    state.pt1 = newPt;
                    state.pt2 = null;
                    state.waitingForSecondPoint = true;
                }} else {{
                    state.pt2 = newPt;
                    state.waitingForSecondPoint = false;
                }}

                renderBox();
            }});

            plotDiv.on("plotly_doubleclick", function() {{
                resetPoints();
            }});

            renderBox();
        }}

        if (document.readyState === "complete") attach();
        else window.addEventListener("load", attach);

        setTimeout(attach, 1000);
        setTimeout(attach, 2500);
        renderBox();
    }})();
    </script>
    """, height=110)


def my_func3(chart_name):
    # Keep click measurements active independently of Streamlit widget state.
    _cv1.html(f"""
    <div id="coord-box" style="
        font-family: monospace;
        font-size: 13px;
        line-height: 1.45;
        padding: 8px 14px;
        background: #eff6ff;
        border: 1px solid #bfdbfe;
        border-left: 4px solid #3b82f6;
        border-radius: 6px;
        min-height: 92px;
        color: #1e293b;
        white-space: pre-line;
    ">
        🖊 Click points on the chart to see both points and deltas.
    </div>

    <script>
    (function() {{
        var coordBox = document.getElementById("coord-box");
        var pt1 = null;
        var pt2 = null;

        function findPlotDiv() {{
            var candidates = [];
            try {{
                window.parent.document.querySelectorAll(".js-plotly-plot")
                    .forEach(function(d) {{ candidates.push(d); }});
            }} catch(e) {{}}
            try {{
                window.parent.document.querySelectorAll("iframe")
                    .forEach(function(fr) {{
                        try {{
                            fr.contentDocument.querySelectorAll(".js-plotly-plot")
                                .forEach(function(d) {{ candidates.push(d); }});
                        }} catch(e) {{}}
                    }});
            }} catch(e) {{}}
            for (var i = candidates.length - 1; i >= 0; i--) {{
                var t = candidates[i].querySelector(".gtitle");
                if (t && t.textContent.indexOf("{chart_name}") !== -1) return candidates[i];
            }}
            return candidates[candidates.length - 1] || null;
        }}

        function fmt(v, digits) {{
            if (v === null || v === undefined) return "--";
            if (typeof v === "number") return v.toFixed(digits || 4);
            return String(v);
        }}

        function toNum(v) {{
            if (typeof v === "number") return v;

            var d = new Date(v);
            if (!isNaN(d.getTime())) return d.getTime();

            var n = Number(v);
            if (!isNaN(n)) return n;

            return null;
        }}

        function renderBox() {{
            if (!pt1 && !pt2) {{
                coordBox.innerHTML = "🖊 Click points on the chart to see both points and deltas.";
                return;
            }}

            var x1 = pt1 ? pt1.x : null;
            var y1 = pt1 ? pt1.y : null;
            var x2 = pt2 ? pt2.x : null;
            var y2 = pt2 ? pt2.y : null;

            var x1n = toNum(x1);
            var x2n = toNum(x2);
            var y1n = toNum(y1);
            var y2n = toNum(y2);

            var dx = (x1n !== null && x2n !== null) ? (x2n - x1n) : null;
            var dy = (y1n !== null && y2n !== null) ? (y2n - y1n) : null;

            coordBox.innerHTML =
                "<b>Point 1</b>: x1 = " + fmt(x1, 4) + " | y1 = " + fmt(y1, 4) + "<br>" +
                "<b>Point 2</b>: x2 = " + fmt(x2, 4) + " | y2 = " + fmt(y2, 4) + "<br>" +
                "<b>Delta</b>: dx = " + (dx === null ? "--" : fmt(dx, 4)) +
                " | dy = " + (dy === null ? "--" : fmt(dy, 4));
        }}

        function attach() {{
            var plotDiv = findPlotDiv();
            if (!plotDiv) {{ setTimeout(attach, 600); return; }}
            if (plotDiv._coordListenerAttached) return;
            plotDiv._coordListenerAttached = true;

            plotDiv.on("plotly_click", function(data) {{
                if (!data || !data.points || !data.points.length) return;

                var pt = data.points[0];
                var newPt = {{
                    x: pt.x,
                    y: pt.y,
                    pointNumber: pt.pointNumber
                }};

                if (pt1 === null || (pt1 !== null && pt2 !== null)) {{
                    pt1 = newPt;
                    pt2 = null;
                }} else {{
                    pt2 = newPt;
                }}

                renderBox();
            }});

            plotDiv.on("plotly_doubleclick", function() {{
                pt1 = null;
                pt2 = null;
                renderBox();
            }});

            renderBox();
        }}

        if (document.readyState === "complete") {{ attach(); }}
        else {{ window.addEventListener("load", attach); }}

        setTimeout(attach, 1000);
        setTimeout(attach, 2500);
    }})();
    </script>
    """, height=110)
