# Engineering data dashboard: service and large CSV extension

Run one Streamlit server and open it from multiple computers over a trusted LAN or VPN. Each browser tab has a separate dataset and independent page settings. The existing sales and stacked-value pages remain available, alongside a schema-independent Engineering Explorer.

## Capabilities

| Capability | Behavior |
|---|---|
| Upload | Drag a CSV from Finder/File Explorer onto the highlighted drop zone, or use its Upload button; the selected filename is shown before column selection |
| Fixed fields | All 29 fixed fields from `synthetic_sales_data.csv`, including four timeline-driven power states, when present |
| Time projection | Select an inclusive `Seconds elapsed` interval before **Apply columns**. Legacy files can still use `Seconds`. |
| Extra fields | Searchable multiselect, committed with **Apply columns** |
| Data retention | Private source file and selected pandas projection per session |
| Navigation | Data, shared sales filters, and page-specific selections survive page switches |
| Engineering views | Categorical/numeric filters, grouping, aggregation, full/stacked tables, numeric/datetime trends |
| Criteria Verification | Run reusable assertion suites in recorded order and download verdicts and evidence. Linked elements’ pair honors the loaded interval |
| Sales pages | Existing calculations; missing-schema guidance instead of missing-column errors |
| Chart point measurements | Shared-X and normalized charts show signed X/Y deltas inline and in full screen; time deltas default to milliseconds |
| 3D flight simulation | Two aircraft share the `Seconds elapsed` timeline above a light-blue ocean. An adjustable distance limit adds a pink warning sleeve. |
| Rendering | Generic table defaults to 200 rows; previews capped at 1,000; engineering charts capped at 10,000 points per trace |
| Export | Explicit preparation; engineering export includes all filtered rows of the selected display fields |
| Parquet | Experimental session-private cache; opt-in, automatic conversion disabled |
| Hosting | Windows service packaging and macOS foreground debug launcher |
| Administration | Opt-in loopback UI and local CLI; remote CLI through OS-authenticated SSH |

## Measure two points on a chart

On the shared-X or normalized chart, click two points to see their coordinates,
series, and signed differences (second minus first). A third click starts a new
pair, and double-click clears the measurement. **Full screen** expands the chart
and readout together. Press Escape or **Exit full screen** to return with the
same measurement. A change to the plotted data clears the pair.

To enable measurement on another 2D Plotly figure, give the wrapper a unique
key and call it where you would render the figure.

```python
from framework.measured_chart import measured_plotly_chart

measured_plotly_chart(fig, key="my_chart", x_kind="period")
```

The default `x_kind="numeric"` uses the X values in their original units.
`x_kind="period"` interprets `YYYY-MM`, `YYYY Qn`, and `YYYY` as period starts
in UTC. Use `x_kind="seconds"` for numeric timestamps in seconds. Both time
modes display elapsed milliseconds by default. Pass `delta_time_unit="s"` to
display elapsed seconds.

## Download a page as interactive HTML

On **Charts (14)**, apply the desired filters and chart settings, click **Export
page as HTML**, then **Download HTML**. Open the saved file directly in a
modern browser. The nine charts, ruler, tutorials, applied settings, channel
statistics, and record count travel together. Click a table column heading to
sort. The shared-X and normalized charts support fresh two-click measurements
and full screen. Settings reflect the export run. After changing the live page,
export again to save the new view. The animated geo-trace is omitted.

The **Aggregated Profit over Time** chart uses the sales `Date` column. Load
`Date` to see daily, weekly, monthly, or quarterly profit totals.

For another page using `st = ui(__file__)`, add these two lines around its
report content, starting after the dataset check and before filters:

```python
st = st.exportable_page(title="My report")
# Existing controls, plots, tables, and metrics
st.finish_html_export()
```

The wrapper collects supported calls in display order, including column
methods, shared sales filters, tutorials, and measured charts. Reports use a
single column, honor table preview limits, and show widget values as text.
Use `st.begin_export_exclusion()` and `st.end_export_exclusion()` around a
section to omit it. For custom components, follow the measured chart's
`current_html_export()` adapter, passing trusted renderer assets and supplying
user values through its data argument. Pages with external maps or custom
controls need an offline renderer for those elements.

Report generation runs only on an export request. Reports with Plotly charts
include the local Plotly.js bundle once (about 4.9 MB). Anyone holding the
downloaded file can inspect the embedded chart and table data.

### Explore Pivot Tables offline

Set the sidebar filters and pivot on **Pivot Tables**, click **Export page as
HTML**, then **Download HTML**. Open the file in a browser to change **Pivot
Rows**, **Pivot Columns**, **Values**, or **Aggregation**. The shaded table
and heatmap update together. The report shows the applied sidebar filters
and record counts.

The file contains the six pivot dimensions and four value fields for every
row matching the sidebar filters. The interactive data limit defaults to
32 MiB. Narrow the sidebar filters and export again if the report exceeds
the limit.

### Investigate an Engineering Explorer report offline

On **Engineering Explorer**, click **Export page as HTML**, then **Download HTML**.
The report opens with the current grouping, aggregation, chart fields, chart
type, and X range. Change any of these settings in the downloaded file, and
click a table heading to sort the preview. The chart range applies only to
the chart. Grouped statistics use all rows in the exported projection.

The file contains every loaded row and column, including fields hidden in
the current view. The interactive payload, including preconverted chart X values,
defaults to a 32 MiB limit. If it exceeds the limit, load fewer columns or
narrow the time interval on the CSV loader page and export again.

### Play an animated trajectory offline

**Animated Trajectory 2** plots the loaded `M_POS_LAT` and `M_POS_LONG` in
`Seconds elapsed` order. Load a CSV with a leading `% Time` field or a supplied
`Seconds elapsed` column. Narrowing the interval preserves the original times.
The map skips invalid readings and leading (0, 0) positions. It shows up to
120 positions, including both endpoints, to keep the animation responsive.
The current marker and slider show elapsed seconds to three decimal places.
Frame duration controls playback speed independently of recorded time.

Set the zoom, marker size and frame duration, then click **Export page as HTML** and **Download HTML**.
The file opens at the first sample with those settings. Use **Play** and
**Pause**, or drag **Seconds elapsed** to inspect a sample. Playback stops at the final
sample. Click **Play** again to start over. Drag the map to pan, scroll over it
to zoom, or use the arrow and plus/minus keys when the map is focused. Hover
over the current marker to see its time and coordinates.

The live page starts with an embedded worldwide map showing land, sea,
coastlines and country boundaries. Turn on **Use online map (OpenStreetMap)**
when internet access is available to see roads and place names. Turn it off
to return to the embedded map. Switching modes starts playback at the first
sample and keeps the selected controls. The choice persists during page
navigation in the same session and resets when a new projection is applied.
All new manual and batch HTML exports include the worldwide offline map,
regardless of the live map choice.

The embedded map uses Natural Earth 1:110 million land (v4.1.0) and
country boundaries (v5.1.0), rounded to 0.001° in the bundled asset.
It provides approximate geographic context at close zoom. Small islands may
be omitted, and borders follow Natural Earth's de facto convention. Level 9
fits the route and visible polygons with space on every side. The offline
display uses a local longitude scale and continuous longitudes across the international date line.
[Natural Earth land data](https://www.naturalearthdata.com/downloads/110m-physical-vectors/110m-land/)
and [boundary data](https://www.naturalearthdata.com/downloads/110m-cultural-vectors/110m-admin-0-boundary-lines/)
are public domain. No additional dependency or map service is needed.

### Show polygons on the 2D flight map

On **Animated Trajectory 2**, turn on **South zone** or **North zone** to see
different stretches of the sample flight. Both examples start off. Each switch
refits the map to the whole route and all visible areas. Playback continues at
the selected speed, and a paused flight stays at the same frame.

Short green sections mark entry into a visible area. Red sections mark exit.
The rest of the traveled path stays blue, including the stretch inside an area. The player
checks the lines between the displayed positions, up to 120 per flight.
One step can cross a narrow area twice. A turn omitted during sampling can
change which crossings appear. Hiding an area also hides its crossing marks.

To add an area, edit `trajectory_polygons.py` beside `run_server.py` on the
server. Add a dictionary to `POLYGONS`, save the file and restart Streamlit.
The file runs with the server's Python permissions. Use **longitude first**,
then latitude. Repeat the first pair at the end to close the shape.

```python
{
    "name": "Training area",
    "visible_by_default": True,
    "geo_cord_units": "deg",
    "points": [
        (34.96, 32.31),
        (35.10, 32.31),
        (35.03, 32.41),
        (34.96, 32.31),
    ],
},
```

Set `geo_cord_units` for each polygon. Only `"rad"` selects radians. The default
is degrees (`"deg"`), including when the setting is missing or unrecognized.
For example, `(1.5707963267948966, 0.5235987755982988)` in radians places a
vertex at 90° east and 30° north.

Use at least three distinct vertices. Longitude and latitude must fall within
±180° and ±90° in degrees, or ±π and ±π/2 in radians, respectively.
The page warns about invalid entries and skips them.
Unnamed areas receive labels such as `Polygon 2`. Colors follow file order.
Omitting `visible_by_default` starts the polygon hidden.

Manual HTML reports open with the current polygon selections. Batch reports
use the Python defaults. Both include **all polygon names and coordinates**,
even for hidden areas, so recipients can toggle them offline.

### Play and export a 3D flight simulation

The simulation uses **Seconds elapsed** for both aircraft and displays time
to the millisecond in the live player and exported HTML. Load a report with
`% Time` as its first field or a file containing a numeric `Seconds elapsed`
column. The legacy `Seconds` field alone cannot drive playback.

Playback begins at the first valid sample where each aircraft has nonzero
Longitude, Latitude and Altitude. The simulation shows how many initial rows
it skipped and preserves the file's elapsed time. Later zero coordinates
are valid, including a landing at sea level. At least two samples must remain.

Below the legend, **Velocity** shows MMC speed in meters per second
(m/s), including climbs and descents. It covers the last second
of recorded flight, using all valid samples between playback frames. The player
uses the original precision of `% Time` when available and otherwise uses
`Seconds elapsed`. The first position shows a dash. The readings use the time
available until a full second has passed. Across gaps, the player assumes
constant speed between positions. Live playback and offline HTML use the same
readings at each frame, regardless of the playback rate.

**Acceleration** appears below Velocity in m/s² and g. The player divides
the change in MMC 3D speed by the recorded seconds between the current and
previous valid playback frames. It divides the unrounded result by 9.80665
to display the same acceleration in g to two decimal places. Positive values indicate speeding up and negative values indicate slowing
down. A turn at constant speed reads zero. A dash appears until two speeds at
distinct times are available or when the current time is invalid or repeated.

Use **Ocean** to toggle the translucent light-blue plane at 0 m. The first
and last displayed positions of Flight object 1 define opposite corners.
If the endpoints share a Latitude or Longitude, a narrow strip keeps the
surface visible. Reset restores the ocean and returns to the first retained frame.

On **3D Flight Simulation**, click **Export page as HTML** in the player and
then **Download HTML**. The file opens paused at the captured frame, with
the same camera, playback rate, visible layers, and warning distance. Use
**Play** to continue or **Reset** to return to the start. Scrubbing, camera
controls, and the aircraft separation warning work offline in a
WebGL-capable browser. The file includes the flight coordinates for up to
300 playback frames and the four corners of the ocean surface when available.

### Mark events on the 3D flight paths

Trusted server maintainers can edit `trajectory_annotations.py` in the project
root. The file runs with the server's Python permissions. All definitions are
disabled by default. Uncomment the sample function and restart Streamlit to
mark the first recorded ON reading on the MMC trajectory.

```python
@event(columns=["Power_1"])
def power_on(df_full, add_annotation):
    t_event = df_full[df_full["Power_1"] == "ON"]["Seconds elapsed"].tolist()[0]
    add_annotation(t_event, "MMC", "Power ON")
```

Declare the CSV columns each function needs. The framework supplies
`Seconds elapsed` and all original rows in file order, even for hidden columns
and a narrowed time interval. It reads the declared fields together using
the same elapsed clock, type conversion, and input limits as custom criteria.
Each function can use Python helpers, pandas, and multiple calls to
`add_annotation(seconds, trajectory, text)`. Use `MMC` or `SMC` for the route.
Keep data local to each function. The player accepts up to `DASHBOARD_MAX_POINTS`
events per displayed flight (10,000 by default). Use short labels and mark
transitions to keep nearby events readable.

When playback reaches an event, a colored vertical line and label mark its
position. Events between frames use the elapsed fraction along the displayed
segment. Rewind before the event or hide its route to hide the label and line.
Events outside the displayed time range stay hidden. On the sample CSV,
the first ON reading occurs at 1.200 s, so a 10–12 s view omits that mark.

Expand **Some flight annotations were skipped** to see missing fields,
unavailable aircraft, invalid inputs, and calculation errors. Other definitions
continue to run. Both manual and bulk HTML reports include the calculated
events and warnings for offline playback. Treat labels and warnings as report
content when sharing a file.

## Verify CSV criteria

Open **Criteria Verification**, choose a suite, and click **Run verification**.
Verification reads the retained CSV in source order and can use unselected
columns. **Linked elements’ pair** checks the loaded time interval. Other criteria
check the full recording. Data row numbers start at 1 and exclude metadata,
headers, and empty lines. Results are private to the browser session. Each new
file starts with a fresh result area. **Download HTML report** saves the current
run's settings, verdicts, and evidence for offline review.

The **Timing and power** suite checks each consecutive pair of elapsed-second
`% Time` readings against **9–11 ms**, inclusive. Duplicate, backward, and
unreadable timestamps fail their affected pairs. The power rule uses the first
row as the initial state and requires at least one complete
`Power_1 → Power_2 → Power_3 → Power_4` startup, with exactly **200 ms**
between successive `OFF → ON` edges. It reports out-of-order, simultaneous,
repeated, and incomplete startups and continues looking for subsequent cycles.
Time comparisons use the CSV decimal readings. Status conditions trim spaces and
ignore case.

Select a row in the criteria table and click **Edit selected criterion**.
Use **Add criterion** to open the template picker and enter a criterion name.
The name is initially blank for a new criterion. **Apply changes**, **Add to suite**,
and confirmed **Delete selected criterion** changes save immediately in a named
shared suite. Built-in and unnamed suites remain drafts until saved under a name.
**Cancel** discards the open edit.
Available templates cover sampling intervals, trigger and response checks,
linked pairs, inclusive numeric ranges, allowed values, allowed combinations,
expected sequences, and user-defined assertions. Existing Ordered transitions criteria,
including the built-in power startup check, can still be edited and run.

### Linked elements’ pair

Use **Linked elements’ pair** to compare two columns that record related
states. Select a time column in seconds and two different text columns. For
example, in `synthetic_sales_data_real_header_2.csv`, choose `% Time`, `link_1`
and `link_2`. Select `ON_1` opposite `ON_2`. Click **Add pair** to link more
values, including values that share a name such as `OFF` in both columns.

Opening this template scans the retained CSV for columns with text, including
columns outside the current projection. Each dropdown lists distinct states in
order of first appearance in the recording. For long lists, use the CSV search
to narrow the suggestions. Matching trims spaces and preserves case. Blank
fields, null markers and numeric readings (including `0` and `0.000`) are
excluded from the state choices.

Either column may start late. Each column initializes on its first valid text
reading. Verification starts on the next row after both have initialized,
using each column’s latest valid state as its baseline. Earlier changes and
the initial time difference are ignored. From then on, a change into a selected state counts once, even
if it lasts many rows. Leaving that state and returning counts again. Selected
changes must correspond one to one in recorded order. Extra, missing and
incorrectly paired changes fail the rule.

**Require all mapped pairs** starts checked for new criteria and older suites
that lack this setting. A saved unchecked choice persists. The check uses the
loaded **Seconds elapsed** interval, including both endpoints, or the whole
supplied CSV when no interval is set. Both columns initialize within that range.
The initial states and repeated readings do not count toward coverage.

| After initialization | Checked | Unchecked |
|---|---|---|
| Every pair occurs and all checks succeed | Pass | Pass |
| Some pairs are absent and all observed pairs pass | Cannot evaluate | Pass |
| No mapped transitions occur | Cannot evaluate | Fail |
| Only one column changes to a mapped value, including at an interval boundary | Fail | Fail |
| A match violates order, direction, timing or consistency | Fail | Fail |

When neither column changes to its mapped value, the report lists the pair as
missing. A failure takes priority over incomplete coverage. If a configured
span depends on a missing pair, the checked mode reports **Cannot evaluate**
unless another check fails. Unchecked mode skips that span and requires at
least one valid match. When both endpoints occur, the span checks below apply.
If either column cannot initialize, both modes return **Cannot evaluate**.

Choose which column leads or allow **Either direction**. A blank **Maximum
delay (ms)** or a value of zero requires simultaneous transitions. A positive
limit includes its endpoint. The signed delay is column 2's timestamp minus
column 1's timestamp in milliseconds. A positive delay means column 1 led.
**Variable** allows each delay within the direction and limit. **Consistent**
requires the exact signed delay of the first match across every selected
pair throughout the session.

Turn on **Check time span between pairs** to select a start pair and an end
pair. For each start, the first subsequent matching end closes the span.
Each column must independently meet the expected duration in milliseconds.
Blank tolerance requires an exact span. A tolerance of 2 ms around 270 ms
accepts 268–272 ms in each column, inclusive.

In the sample, the initial `OFF` readings arrive 70 ms apart. The six subsequent
changes all have a 10 ms delay with column 1 leading. With a 10 ms maximum,
the span from `ON_1` ↔ `ON_2` to `IN_WIN_1` ↔ `IN_WIN_1` is 270 ms in each
column. The next `OUT_WIN` follows 170 ms later. The report shows matched
transition counts, measured delays, spans and source rows for violations.

### Expected sequence

Choose **Expected sequence** to verify that signals change to specified values
in the recorded CSV order. Each numbered step selects one column and one or
more **Expected values**. For columns containing text states, select one or
more distinct values from the original CSV, or type a custom value and press
Enter. Suggestions include readings outside the applied projection, are
subject to the configured preview limit, and may omit long values. Numeric
columns use manual entry with one value per line. Use **Add step**, the move
buttons, and **Remove step** to define the order. The same column can
appear in multiple steps. Add another sequence with **Add alternative
sequence**. Alternatives are joined by OR and can be reordered or removed.

For example, define `Power_1 = ON → Mode in [2, 3] → Status = READY`,
or `Power_1 = ON → Status = ACTIVE`. One complete occurrence of either
sequence passes, even if other changes or a later incomplete attempt occur.
Every successive step must occur on a later data row. A signal that is already
at an expected value must change again to satisfy a step. Changing from 2 to 3
counts as a new event when both are expected values. Numeric readings compare by
exact decimal value and text states ignore case and surrounding whitespace.

The first data row establishes the initial state. A blank reading interrupts
transition detection for its column, and the next valid reading establishes a
new baseline. Unrelated changes and repeated readings are allowed between
steps. The criterion fails if all alternatives can be checked and none matches.
If an alternative needs a missing column, other alternatives still run. When no
alternative passes and at least one is unavailable, the result is **Cannot
evaluate**. The live results and HTML report identify the matched sequence,
matched steps and original data row numbers, or each alternative's progress,
next unmet step and missing columns. Failed alternatives count as incomplete
sequence violations when the criterion fails. Long sequences retain the first
19 matched step examples and the latest matched step in the result summary.

### Trigger and response

In **Trigger and response**, choose a time column in seconds and two distinct
signal columns. Channel 1 triggers when it reaches a value or state, crosses
strictly above a threshold, or crosses strictly below one. The first data row
establishes the baseline. A condition that stays true produces a single trigger
until the signal leaves the condition and enters it again.

Set Channel 2 to match a value or state, be above a threshold, or be below one.
For a channel with text states, search the CSV suggestions in the value and
optional starting-value fields, or type your own value and press Enter. The
suggestions come from the entire CSV, even outside the applied projection, and
are limited by the configured preview count. Long entries may also be omitted.
Switching channels keeps the current entry editable. Numeric thresholds and
numeric channels use text entry.
Under **Response timeframe**, use **Delay range** for inclusive minimum and
maximum delays in milliseconds. Existing saved checks open in this mode with a
0 ms minimum and their saved maximum. Use **Specific delay** for an exact delay.
Turn on **Allow tolerance** to accept delays up to that many milliseconds on
either side. Fractional delays and tolerance use exact decimal comparisons.

The first matching reading determines the delay for each trigger. An early
response fails even if it stays active until the accepted interval. One reading
can satisfy overlapping triggers. **Verify trigger starting value** checks
Channel 1 on the first data row. **Verify response starting value** checks
Channel 2 on every trigger row, including when the timing interval includes
0 ms. A response on the trigger row counts as 0 ms and must satisfy any
configured response starting value on that same row. Text states ignore case
and surrounding whitespace.

The criterion fails if no trigger occurs or any trigger lacks a response in
time, including an open window at the end of the file. Missing or unreadable
channel readings and invalid or backward timestamps count as violations. The
results and HTML report show trigger counts, successful delays, and failure
evidence with source row numbers. For the sample CSV, **Power_1** reaching
**ON** and **Power_2** reaching **ON** passes with a maximum delay of **200 ms**.

### Numeric range and allowed values

Range and allowed-value rules count blanks
as violations. In **Numeric range**, set the **Allowed range** for all readings.
Enable **Require at least one value within an expected range** to also check
that the column reaches an inclusive interval inside the allowed range.
Equal expected bounds require an exact numeric match. The live result and HTML
report show how many readings matched. Zero matches count as one additional
violation, even when the CSV has only a header.

In **Allowed values**, use **Expected values** to require any subset of the
allowed list to appear at least once. The check counts each
unexpected row and each distinct missing expected value. It lists missing
values in both the live result and the HTML report. Results show all violation
counts and the first 20 examples per criterion. When a required column is
absent, its criterion shows **Cannot evaluate** and the remaining criteria
still run.

### Allowed combinations

Use **Allowed combinations** to verify compatibility between two or more
components or other CSV fields. Select the **Participating columns**, then
enter one approved combination per row in the editable table. Values can be
typed, pasted, or removed. **Find combinations in CSV** searches the original
CSV for distinct complete rows, including rows outside the loaded projection.
Select the combinations you intend to approve and click **Add selected
combinations**. This removes any completely blank rows from the approved table.
When an approved row is incomplete, validation identifies its row number
and the columns that need values. Suggestions are bounded by the preview
and memory limits and may omit long values. You can enter any additional
approved combination manually.

For example, approve these two combinations of component versions.

| Controller | Firmware | Sensor |
|---|---|---|
| V1.0 | V2.0 | V3.0 |
| V1.1 | V2.1 | V3.1 |

All participating values must match the same approved row. A mixed
combination such as `V1.0, V2.1, V3.0` fails. Values are compared as
case-sensitive text with surrounding whitespace trimmed, preserving leading
zeros and version formatting. Empty and whitespace-only cells, as well as
`NULL`, `NA`, `NaN`, and `N/A` (case-insensitive), are missing values.
Rows with any missing participating value are skipped, even after a complete
row has been seen.

By default the first complete approved row establishes the expected
combination for the rest of the CSV. Enable **Allow switching between
approved combinations** to accept different approved combinations in one
session. Any complete unapproved row fails in either mode.

**Require at least one complete approved row** is checked by default.
Uncheck it to accept a session containing data rows but no complete readings.
If the CSV has only a header, this check fails when a match is required and
otherwise shows **Cannot evaluate**. Missing participating columns also show
**Cannot evaluate**. The results and HTML report include the counts of complete
and skipped rows, successful matches, the established baseline when applicable,
and the first 20 violation examples with source row numbers. A missing required
match counts as an additional violation.

### User-defined criteria

Choose **User-defined** under **Add criterion**. Write optional **Preparation
code** using assignments and conditions, enter a **Boolean expression**, and provide a
**Failure message**. The column picker in **Column names and Python examples**
shows the exact reference to copy. **Test criterion** runs the current editor
inputs against your CSV without changing the draft or the last verification run.

Click **Run preparation** to inspect intermediate values while drafting. You
can do this before filling in the boolean expression or failure message. By
default **Debug output** previews assigned variables. To choose what appears
and in which order, add standalone `print()` statements in **Preparation code**.
Each print accepts positional arguments, including labels and supported
expressions.

```python
states = df["Power_1"].unique()
on_rows = (df["Power_1"] == "ON").sum()
print("States:", states)
print("Rows with power on:", on_rows)
```

Collections show up to 20 entries with a count. If a later calculation fails,
the editor shows its line number and any output produced before it. Changing
the preparation code or active CSV clears the preparation preview.
**Test criterion** shows inline print output alongside the verdict.
**Add to suite** and **Apply changes** remove prints from the criterion code.
Debug output stays in the draft editor.

#### Termination four cycles after power-on

Load the version of `synthetic_sales_data_real_header_2.csv` that includes
`Terminate`. Under **Add criterion → User-defined → Column names and Python
examples**, find **Termination four cycles after power-on**. Select **Load example**
to replace **Preparation code**, **Boolean expression** and **Failure message**
in the draft. The criterion keeps its name and enabled setting.

The first row where `Power_1` through `Power_4` all read `ON` is cycle 0.
If any signal turns `OFF`, the next row with all four signals `ON` starts
again at cycle 0. The example checks only the first startup that reaches
cycle 4. It counts consecutive CSV rows, so repeated timestamps still count
as separate cycles. A recording with no complete startup fails.

| Cycle | Seconds elapsed in the sample | Required `Terminate` |
| --- | --- | --- |
| 0 through 3 | 1.80, 1.81, 1.82, 1.83 | `DONT_TERMINATE` |
| 4 | 1.84 | `TERMINATE_` |

Select **Run preparation** to inspect the elapsed time and state at cycle 4.
**Test criterion** should show **Pass** for this file. An early transition
fails even if `Terminate` still reads `TERMINATE_` at cycle 4. A late or
missing transition also fails. Use **Add to suite** to reuse the check.

#### Conditions and f-strings

Use `if`, `elif` and `else` in **Preparation code** to select a check or
explain a failure. Blocks can be nested. Each condition needs a single
Boolean, so use `.any()` or `.all()` to reduce a column of Boolean values.

```python
states = set(df["Power_1"].dropna())
if len(states) == 0:
    reason = "No readings"
elif "ON" not in states:
    reason = "Power never reached ON"
else:
    reason = "OK"
passed = reason == "OK"
print(f"Result: {passed}")
print(f"Reason: {reason}")
print(f"Found {len(states)} states: {states}")
```

Enter `passed` as the **Boolean expression** and `Power check failed. {reason}`
as the **Failure message**. Both code fields accept inline conditions. For
example, `df["Power_1"].iloc[-1] == "ON" if len(df) > 0 else False` checks
the final reading and fails on an empty CSV.

The editor checks syntax in every branch. Only the selected branch runs.
A missing column used exclusively in a skipped branch is allowed. Assign
variables on every path where you use them, including in failure messages.
An unassigned variable or a missing column on the selected path produces
**Cannot evaluate**.

Inside `print()`, use f-strings to show supported expressions. For example,
`print(f"Result: {passed}")` and `print("Result:", passed)` show the same
output. Double braces print literal braces. Numeric fields accept a fixed
precision from 0 to 15 with `f`, `e`, `g`, their uppercase forms, or `%`.
For example, `print(f"Maximum gap: {max_gap:.3f} ms")` displays three decimal
places. If a branch contains only debug prints, the editor replaces them
with `pass` when you save.

#### Sampling and data access

This preparation code measures the gap between consecutive timestamps in
milliseconds.

```python
dt_ms = (df["% Time"].diff().iloc[1:] * 1000).round(3)
invalid_gaps = (~dt_ms.between(9, 11)).sum()
max_gap = dt_ms.max()
```

Use `len(dt_ms) > 0 and invalid_gaps == 0` as the boolean expression and
`Found {invalid_gaps} invalid intervals. Maximum interval was {max_gap} ms.`
as the failure message. Placeholders accept scalars, sets, grouped results,
pandas indexes, and the values returned by `.unique()`.
Use double braces for literal braces. `False` counts as one failed assertion
and adds the message to the evidence and HTML report. Missing columns,
calculation errors and non-boolean results appear as **Cannot evaluate**.

The evaluator uses original CSV row order and loads columns referenced by
literal names such as `df["Power_1"]`. A column with only finite numeric readings
and blanks is inferred as numeric. Mixed columns stay as text. Blank and
whitespace-only cells count as missing. Numeric inference can remove leading zeros
from an entirely numeric column. Use `pd.to_numeric(series, errors="coerce")`
to convert a mixed column explicitly.

Both `df` and `df_full` read the entire original CSV, including rows outside
the selected time range and columns omitted from the dashboard. A supplied
`Seconds elapsed` column takes precedence. For a report that begins with
`% Time`, the evaluator can derive `Seconds elapsed` from the earliest valid
timestamp in the whole file, rounded to milliseconds.

Save matching rows in a temporary DataFrame to reuse them in the same
criterion. Parenthesize each comparison. Combine them with `&` for AND and
`|` for OR. This check requires all four signals to be ON together within
the first two seconds.

```python
# Preparation code
temp_df = df[
    (df["Power_1"] == "ON") &
    (df["Power_2"] == "ON") &
    (df["Power_3"] == "ON") &
    (df["Power_4"] == "ON")
]
times = temp_df["Seconds elapsed"]

# Boolean expression
not temp_df.empty and times.iloc[0] <= 2
```

**Run preparation** shows the total row count and the first 20 matches in CSV
order, subject to the 4,000-character debug limit. Use `print(temp_df)` to
preview just the matches. The preview includes columns referenced in preparation.
Calculations use every matching row. You can select another column, filter again,
use `.loc[mask, "Column"]` or group the rows with `.groupby()`. Masks align by
original row label. Missing Boolean values skip rows. Use `not temp_df.empty`
to check for a match before reading the first row.

Use `temp_df.empty` to pass when no rows match. In the sample CSV,
`Power_1` is never OFF while `Power_2` is ON, so this check passes.

```python
# Preparation code
temp_df = df[(df["Power_1"] == "OFF") & (df["Power_2"] == "ON")]

# Boolean expression
temp_df.empty
```

Use `temp_df.shape[0]` in either field to count matching rows, including
zero for an empty result. In the sample CSV, both signals are ON in 1,360 rows.

```python
# Preparation code
temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]
matches = temp_df.shape[0]

# Boolean expression
matches == 1360
```

Slice `df`, `df_full` or a filtered DataFrame by row position. Positions start
at zero and exclude the stop position. For example, `df[:5]` keeps the first
five CSV rows, `temp_df[-1:]` keeps the last match and `temp_df[::2]` keeps every
other match. The same slices work with `.iloc`. Both forms keep a DataFrame
even when the result has one row or zero rows. This check requires all four
signals to be ON together within two seconds and again after two seconds.

```python
# Preparation code
temp_df = df[
    (df["Power_1"] == "ON") & (df["Power_2"] == "ON") &
    (df["Power_3"] == "ON") & (df["Power_4"] == "ON")
]
first = temp_df.iloc[:1]
last = temp_df.iloc[-1:]

# Boolean expression
not first.empty and first["Seconds elapsed"].iloc[0] <= 2 < last["Seconds elapsed"].iloc[0]
```

To read a single value by row position and column name, use
`temp_df.iloc[0]["Seconds elapsed"]` for the first match and
`temp_df.iloc[-1]["Seconds elapsed"]` for the last. An out-of-range position
gives **Cannot evaluate**. Guard empty results to make the check fail when
there are no matches.

```python
# Preparation code
temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]
if not temp_df.empty:
    first_time = temp_df.iloc[0]["Seconds elapsed"]
    last_time = temp_df.iloc[-1]["Seconds elapsed"]

# Boolean expression
not temp_df.empty and last_time - first_time >= 10
```

You can also select the column first. In the sample CSV, the first and last
matches occur at 1.4 and 14.998 seconds. This expression checks that they
are at least 10 seconds apart.

```python
# Preparation code
temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]

# Boolean expression
not temp_df.empty and (
    temp_df['Seconds elapsed'].iloc[-1] - temp_df['Seconds elapsed'].iloc[0] >= 10
)
```

Use `.values[position]` on a column in either field to read one value in
filtered row order. Position `0` selects the first match and `-1` the last.

```python
# Preparation code
temp_df = df[(df["Power_1"] == "ON") & (df["Power_2"] == "ON")]
if not temp_df.empty:
    first_time = temp_df['Seconds elapsed'].values[0]
    last_time = temp_df['Seconds elapsed'].values[-1]

# Boolean expression
not temp_df.empty and last_time - first_time >= 10
```

To require at least one ON signal in each pair, combine OR and AND.

```python
temp_df = df[
    ((df["Power_1"] == "ON") | (df["Power_2"] == "ON")) &
    ((df["Power_3"] == "ON") | (df["Power_4"] == "ON"))
]
```

To check that the first recorded ON reading occurs within two seconds,
put this assignment in **Preparation code** and click **Run preparation**.

```python
times = df_full[df_full['Power_1'] == 'ON']['Seconds elapsed'].tolist()
```

Use `len(times) > 0 and times[0] <= 2` as the **Boolean expression**.
The length check makes an empty result fail. Accessing a missing position
directly gives **Cannot evaluate** with the field and line number.
On `synthetic_sales_data_real_header.csv`, the first match is at 1.2 seconds.

The list preserves order, duplicates and missing readings. Use `times[-1]`
for the last match and `times[:3]` for up to three matches. You can also
put the lookup directly in a comparison or include `{times}` in a failure
message. Previews and messages show up to 20 values. The criterion can use
the full list within the verification memory and time limits.

The editor lists supported operations. Use `series[mask]` or
`df.loc[mask, "Column"]` for filtering and `series.iloc[...]` for positions
and slices. Combine boolean Series with `&`, `|` and `~`. Use `and`, `or` and
`not` for scalar conditions. Use `.all()` or `.any()` to reduce a Series to a
single boolean. Test for an empty series explicitly if it should fail. Text
searches use literal strings. The interpreter accepts the documented Python
subset. Loops iterate over grouped results with `.items()`. The interpreter
rejects imports, user-defined functions and file or network operations.

Use `states = df["Power_1"].unique()` in preparation code to get the distinct
readings in first-seen order. An expression such as
`len(states) == 2 and "ON" in states and "OFF" in states` checks that only those
two states occur and both are present. If a column has missing readings,
`.unique()` includes a missing value. Call `.dropna().unique()` to exclude it.
To include the result in the failure message, enter
`Found these states: {states}`. Messages show up to the first 20 values in
their existing order and indicate how many were omitted. Long values are shortened
and missing readings are displayed as `<missing>`.

To check that all expected states appear and report any other states, use this
preparation code.

```python
expected = pd.Index(["OFF", "ON"])
found = pd.Index(df["Power_1"].unique())
missing = expected.difference(found)
unexpected = found.difference(expected)
```

Set the boolean expression to `len(missing) == 0 and len(unexpected) == 0` and
enter the failure message below. The missing list keeps the expected order.
The unexpected list keeps the order in which states first appeared. A blank
reading is unexpected unless excluded with `.dropna()`.

```text
Missing expected states: {missing}
Unexpected states found: {unexpected}
```

#### GroupBy and sets

Use `df.groupby("channel")` or `df.groupby(["channel", "mode"])` to group by
quoted CSV column names. Groups are sorted and rows with blank group keys
are excluded by default. Set `sort=False` to keep first-seen order and
`dropna=False` to include blank group keys. Use `.size()` for row counts.
Select a column for `.count()`, `.sum()`, `.mean()`, `.median()`, `.min()`,
`.max()`, `.std()`, `.nunique()`, `.all()`, `.any()`, and `.agg(set)`.
Filter a grouped result with a boolean mask and use `.index` to get its keys.
For example, `maximums[maximums > 80]` keeps only the groups above 80.

Use `.loc` or `.get()` on any grouped calculation in **Preparation code** or
the **Boolean expression**. This example counts rows where the first power
signal is ON and the second is OFF.

```python
# Preparation code
groups = df.groupby(["Power_1", "Power_2"]).size()
val = groups.get(('ON', 'OFF'), 0)

# Boolean expression
val > 0
```

Use `val = groups.loc[('ON', 'OFF')]` when a missing pair should report
**Cannot evaluate**. With `.get()`, a missing group returns the supplied
default or `None` if omitted. A present group returns its calculated value,
including a missing reading.

A partial key selects the first grouping columns in order. For example,
`groups.loc['ON']` returns counts indexed by `Power_2`, even for a single
match. Use `groups.loc['ON'].sum() > 0` to check the total. For this
two-column grouping, the empty tuple `()` selects all groups. An extra
key value makes `.loc` report **Cannot evaluate** and `.get()` return its
default, so `groups.get(('ON', 'OFF', 'ON'), 0) == 0` passes.

In **Preparation code**, use `.items()` to check each observed group. This
criterion requires at least one pair and at least two rows for every observed
pair. **Run preparation** shows the two power states and the count for each pair.

```python
# Preparation code
groups = df.groupby(["Power_1", "Power_2"]).size()
rare_pairs = 0
for (power_1, power_2), count in groups.items():
    print(power_1, power_2, count)
    if count < 2:
        rare_pairs = rare_pairs + 1

# Boolean expression
len(groups) > 0 and rare_pairs == 0
```

For one grouping column use `for state, count in groups.items():`. For several
columns, unpack the labels in grouping order or keep the entire key in one
variable with `for key, count in groups.items():`. Each value comes from the
chosen calculation, such as a maximum or a set. Initialize totals before the
loop so an empty result leaves them at their initial values. The check runs
under the same time and memory limits as other preparation code.

Use `{"OFF", "ON"}`, `set(["OFF", "ON"])` or `set(arr)` to construct sets,
and `set()` for an empty one. Sets support membership, `len()`, equality,
subset and superset comparisons, and the operators `-`, `|`, `&` and `^`.
The corresponding non-mutating methods are `.difference()`, `.union()`,
`.intersection()`, `.symmetric_difference()`, `.issubset()` and
`.issuperset()`. Repeated blanks count as one missing value in a set.
Use `.dropna()` on a Series before constructing the set to exclude blanks.

This example reports missing and unexpected states separately for each channel.

```python
expected = {"OFF", "ON"}
found = df.groupby("channel")["State"].agg(set)
failed = found[found != expected]
failed_channels = failed.index
missing = expected - failed
unexpected = failed - expected
```

Use `len(found) > 0 and len(failed) == 0` as the boolean expression. Enter
`Failed channels: {failed_channels}`, `Missing states: {missing}` and
`Unexpected states: {unexpected}` on separate lines in the failure message.
The message omits groups with empty differences and shows up to 20 groups
or values per placeholder. To exclude blank states from grouped sets, use
`found = found - {None}` before testing the sets. When combining two grouped
sets, use results with the same group keys in the same order.

The custom input limit is the smaller of 128 MiB or the configured frame limit.
The evaluator checks the process memory budget and a 20-second time budget
between reads and operations. A single pandas operation can finish before the
next check. Calculations run on demand and are private to the active session.

Use **New suite** to start with no criteria, **Save as new suite** to share a
copy, and **Save suite** to publish a new revision. On an existing named shared
suite, **Add to suite**, **Apply changes**, and **Confirm removal** immediately
save only the affected criterion as a new revision. No separate suite save is
required. Other legacy draft changes remain private; a new or built-in suite
still requires a named save. Saved suites may contain
zero to 50 criteria. Enable at least one criterion before running verification.
Use **Delete suite** to remove a saved suite for everyone on the server.
The built-in **Timing and power** suite is always available.
The shared file is `local_data/criteria_suites.sqlite3` under the app
installation. The service account needs write access to that directory. Use
**Reload saved suite** to retrieve a concurrent update before editing the latest
revision. If another session deletes a suite, you can save your draft under a new
name. Runs against a draft include that draft's exact settings and base revision
in the report, when one exists.

### Suite deletion password

On the server, edit `criteria_password.txt` in the project folder next to
`run_server.py`. Enter one nonblank ASCII line containing the password.
The service account must be able to read the file. The app checks the current
file whenever a deletion is confirmed, so a server restart is unnecessary.
The password is required when removing a criterion from a published or built-in
suite, when explicitly saving a legacy draft that removes previously saved
criteria, and when deleting a saved suite. Confirming removal from a named shared
suite authorizes and persists that removal immediately; there is no second save
or password prompt for the same removal.
Creating, copying, renaming and editing suites, removing a newly added unsaved
criterion, and running verification do not require a password.

An empty, missing, invalid or unreadable file permits deletion after an explicit
confirmation, with a warning in the dialog. The supplied file starts empty.
To avoid a temporary empty file during a password change, write the new ASCII
password to a temporary file in the same directory, then replace
`criteria_password.txt` with that file in one operation (for example, use
`os.replace`). The file can be tracked by Git, so a committed password will be
visible in repository history.

Back up `local_data/criteria_suites.sqlite3` before upgrading. Older dashboard
versions cannot load the saved suite list once it contains an empty suite.

To add a template, register an `Evaluator` and its `Parameter` definitions in
`framework/criteria.py`. The registry supplies the editor fields and column
projection. Implement `consume` for pandas chunks and `finish` for the verdict.
Keep state needed for the next chunk, a total violation count, and bounded
evidence. The framework reads the union of required columns in one scan and
checks for cancellation between chunks and criteria.

## Shared Seconds stacked-value presets

Use the **Preset** toolbar above the column controls on the Seconds
stacked-values page. Choose a saved preset to apply its display columns,
column order, exclusion rule, and view mode. If the current view has unsaved
changes, use **Discard and switch** to continue or **Cancel** to keep editing.
Choose **Custom view** to keep the current settings and detach them from the
saved preset. Applying a saved preset clears the table’s column filters and preserves sidebar filters. Older presets
keep the current view mode until they are updated.

Set up the table and choose **Save as new preset** to name and share the
configuration. Names must be unique regardless of case. With a preset active,
the toolbar shows its saved revision or **Unsaved changes**. Use **Save preset**
to update its settings or rename it, and **Reload saved preset** to discard
local edits or retrieve a newer shared revision. **Delete preset** confirms the
shared deletion and keeps the current table settings as a custom view.

The first available saved column becomes the anchor. The page lists missing
columns and adjusted exclusions after applying a preset. If no saved columns
are loaded, the current view stays in place. Saving over a partly applied
preset requires confirmation. Use **Save as new preset** to keep both versions.
Exclusions affect change detection in **Stacked by All**.

Drag signal headers to reorder the selected columns in any view mode. In
**Stacked by Left**, confirm a change to the first signal before rebuilding
the event rows. The first two columns, **Seconds elapsed** and **Dt [ms]**,
stay pinned. Presets and downloads use the committed column order.

In **Stacked by All**, the live table and downloaded HTML highlight each
included signal cell that triggered its row. The first chronological reading
is the baseline. Highlights use the preceding filtered reading even when it
appears on another page or was omitted from the event table.

Open a float signal’s header menu and choose **Greater than (>)** or
**Less than (<)**. Enter a threshold and choose **Apply**. Equal readings
and blanks are omitted. Signals in the **Exclusion rule** still support
filters because the table applies them after detecting changes.

Text, Boolean, date, and integer signals have searchable checklists across all
grid pages. Float signals also offer **Select values** when every loaded
reading is a whole number or blank. The pinned timing columns have no menu.

Use **Select all** to check or uncheck the entire list. Search narrows the
choices and keeps prior checks. Choose **(Blank)** for missing values. Use
**Apply** to keep any checked value in that column. Each filtered column must
match. **Clear** removes one rule and **Clear all filters** removes every
column rule. Removing a signal clears its filter.

The table finds changes before applying column filters. For example, two
transitions to ON separated by an OFF reading both appear when you select ON.
The first matching event shows a dash in **Dt [ms]**. Later events measure the
gap from the preceding match, even across grid pages. Cell highlights still
identify the original changes.

### Measure the time between two events

In **Stacked Values**, click one event, then hold **Ctrl** on Windows or
**⌘** on macOS and click a second event. You can change **Grid page** between
clicks. **Δt** above the table shows the absolute gap in milliseconds, with
the earlier time first in either click order (1.2 s → 1.8 s). For gaps
greater than one second, both views also show seconds. Above 60 seconds,
they add minutes and seconds. The readout drops trailing fractional zeros,
as in **Δt = 75400 ms (75.4 s, 1 min 15.4 s)**.
The table subtracts the original timestamps before rounding. Two events with
the same timestamp give **0 ms**. Compare both original records in click
order under **Selected source rows**.

Ctrl/⌘ + click either selected row to remove it. The other row stays selected
and you can Ctrl/⌘ + click a new partner. With two rows selected, clicking
a third row with or without Ctrl/⌘ starts a new measurement there. A plain
click always selects just that row. Ctrl/⌘ + click the last selected row
to clear it. Filters and stacking changes keep only matching selections.

The same controls work offline. **Export page as HTML** and **Download updated
HTML** save the current selection. Open the file to see the measurement or
choose a new pair.

On both Stacked Values pages, **Prepare CSV export** includes all matching rows
across every **Grid page** in the applied **Seconds elapsed interval**. The CSV
keeps the selected columns and view mode. Choose **Full** for every matching
reading or a stacked mode for the event rows. SVG captures the current grid page.

The server stores names and column settings in
`local_data/stacked_seconds_presets.sqlite3` under the app installation.
Session Clear and server restarts leave this file intact. The account running
the app, including the Windows service account, must be able to create and
write to `local_data/`. To back up, restore, or reset presets, stop the server
first. Copy the database file for a backup, replace it with a backup to restore,
or remove it to start with an empty preset list.

## Shared semantic column search in Stacked Values

Open **Manage associations** beside the column picker to create or edit a
dictionary row. The **Association keys** field receives keyboard focus on opening.
Choose **Add new** for a blank form or **Edit existing** to
find a saved row. Enter one or more comma-separated search keys, such as
`position, location`. Filter and check names from the entire current CSV,
including fields that are not loaded and saved names missing from the CSV.
The column filter updates as you type. Selections remain checked across filters and
pages of the checklist. Enter additional exact column names one per line.
Choose **Review changes** to see the combined keys and columns, including
additions and removals, then **Confirm save**.

Each row and the Add new form retain separate unfinished drafts while
the dialog is open. **Back to edit** restores the fields as entered. Saving
or deleting a row leaves the dialog open if other unsaved drafts remain.
Closing or dismissing the dialog discards them.

For example, a row with the keys `position, location` could contain
`M_POS_LONG`, `M_POS_LAT`, `M_POS_ALT`, `smc_pos_lon`, `smc_pos_lat`, and
`smc_pos_alt`. A separate row with `height, altitude` can contain just the
two altitude fields. Keys and columns may appear on multiple rows.

Open **Semantic search**. The search field receives keyboard focus automatically.
As you type, the dropdown immediately lists saved keys containing your text.
Choose a suggested key or press Enter to search all matching keys with your
typed text. The dropdown's **Add** option uses the text for the current search.
The results also list the matching keys.
Searches ignore capitalization and combine columns from all matching rows,
without repeating results. The app checks the full CSV header for an exact
name first. If absent, a unique case-insensitive match is accepted. When several
headers qualify, choose the intended spelling. Results show loaded columns,
columns in the CSV that are not loaded, and missing columns. Pinned and internal
fields cannot be added as display signals.

Review the availability details, then check the columns you want to add.
For long lists, scroll within the checklist or use **Filter columns** and
press Enter. **Select all filtered** checks every eligible result matching the
filter, including those outside the visible scroll area. With an empty filter,
**Select all** checks every eligible result. Filtering preserves previous
checks, and the selection count shows how many checked columns are hidden.
Choose **Add selected** to append all checked matches to the existing column
selection, including those hidden by the filter. Closing the dialog discards
the pending selection. Adding preserves the table's order and current anchor,
filters, exclusions and view mode. To investigate an unloaded column, return
to **Load CSV**, select it under **Additional columns**, and apply the projection.
Applying a projection follows the existing control-reset behavior.

Anyone can add rows, keys and column associations. Removing or renaming an
existing key, removing a column association, or deleting a row uses the
same `criteria_password.txt` and confirmation behavior as criteria deletion
(see [Suite deletion password](#suite-deletion-password)). If the file is
missing, empty, invalid or unreadable, the dialog warns that protection is off
and requires explicit confirmation. A row that another user changed must be
reloaded before saving.

The dictionary starts empty and is stored in
`local_data/column_associations.sqlite3`. Only the names explicitly saved in
the dictionary are shared. The database persists across dataset clears and
server restarts. The server account requires write access to `local_data/`.
To back up or restore the dictionary, stop the server and copy or replace the
database file. Preserve it when upgrading the application. The feature works
offline, requires no model or additional packages, and reads the dictionary
only while an association dialog is open. Standalone HTML reports retain their
existing column search.

## Session administration

See [README.md: Session administration](README.md#session-administration-offline-networks-supported)
for UI instructions, local CLI and SSH examples, exit codes and troubleshooting.

Launch with `python run_server.py --admin`; optional `--admin-port` defaults to 8502 and must
differ from the dashboard port. The administration listener runs in the same process and binds
only to `127.0.0.1`. The console needs no application token: local OS access or an authenticated
SSH tunnel is the access boundary. Without `--admin`, there is no administration listener or
monitoring loop. Normal user access is unchanged. Admin-enabled launches print the loopback
**Server URL** in the terminal using the configured administration port.

Monitoring samples every five seconds, listing connected and retained disconnected sessions,
observed client addresses, page/dataset metadata, estimated frame/upload/export sizes, private disk
size, process RSS/CPU, and available host RAM. First-observed timestamps approximate creation;
last activity reflects dashboard interaction, active playback, and completed server work.
Estimates are not hard per-session RAM or CPU accounting. The metadata registry retains no extra DataFrames.
Uninitialized Streamlit connections with no application page activity are omitted from monitoring;
they own no dashboard dataset and would otherwise appear as recurring phantom `— / —` rows.

Termination requests cancellation on the runtime event loop, closes the selected session and
transport, prevents late ingestion commits, and releases session state and private files after its
script thread exits. Locked files are retried. Native work can delay cleanup; Python may retain freed
memory for reuse. Refresh can start a new session, including normal explicit CLI source staging.
Other sessions remain independent. Expired runtime sessions also have their tracked private files cleaned.

Use **Terminate idle sessions** and its dropdown to review and confirm a manual bulk action.
Options are **5min**, **15min** (default), **30min**, and **1hr**. The server checks again at
confirmation and skips busy sessions, sessions already terminating, and sessions without a
known activity time. Connected and retained disconnected sessions qualify when their idle
duration exceeds the threshold. The audit log records the threshold and outcomes. Sessions
reported as still terminating may need time to finish cleanup.

Check **Automatically terminate idle sessions** to apply the same threshold without confirmation.
The server checks every five seconds and ends sessions idle longer than the selected value.
The checkbox and dropdown are shared across administration tabs. Automation continues after
Disconnect or closing the tab. Uncheck the box to stop it. A server restart returns to unchecked
and **15min**. The console shows the latest automatic result, and cleanup may finish after that
result is reported. The audit log records settings changes and sweeps that attempted termination.

The adapter deliberately contains Streamlit internal API dependencies. Test administration after
dependency upgrades. The bounded audit log records session IDs and termination outcomes, not data
contents. Add `--admin` to the WinSW launcher arguments to opt in for service hosting.

Administration validation on macOS (2026-09-14, Streamlit 1.63.0): the 54-test suite passed.
Live browser sessions loaded separate sample datasets; terminating one through the CLI removed
its resources while the other retained 1,500 rows and 22 columns. Refresh created an empty session.
The loopback console displayed session/resource metadata, and the listener was verified on
IPv4 loopback. Windows service, Windows ACL execution and remote SSH execution still require
validation on the target host.

```mermaid
flowchart LR
    A[Browser A] --> S[Streamlit server]
    B[Browser B] --> S
    S --> A1[Session A: source and selected frame]
    S --> B1[Session B: source and selected frame]
    A1 --> P[Page state wrappers]
    B1 --> P
    P --> V[Engineering and compatible sales views]
```

```mermaid
flowchart TD
    U[Upload CSV] --> H[Validate header; retain private source]
    H --> C[Fixed fields plus selected extra fields]
    C --> L[Serialized projected CSV parse]
    L --> M{Within memory limits?}
    M -->|No| E[Explain error; keep previous dataset]
    M -->|Yes| D[Commit session dataset]
    D --> F[Filter and aggregate all selected rows]
    F --> R[Bounded preview and chart]
    F --> X[Prepare export on request]
    D -. opt-in .-> Q[Private Parquet projection cache]
```

## Installation and launch

Python 3.11 or newer. From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_server.py
```

On a MacBook:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python run_server.py --debug --sample
# OR
(.venv) python run_server.py --debug --sample
```

`--debug` enables foreground development logging. `--sample` separately exposes a **Load sample data** button; it never silently replaces an upload. Both modes use the same session isolation. `--address` defaults to `0.0.0.0`; `--port` defaults to `8501`. Open `http://SERVER_LAN_IP:8501` from clients, or `http://localhost:8501` on the host. Opening a new browser tab starts an independent session, even on the same computer.

### Execution arguments

| Argument | Accepted value | Default | Behavior |
|---|---|---|---|
| `CSV_PATH` (positional) | Server-local `.csv` path | None | Privately stage the file in each new session; wait for Apply columns. |
| `--csv_file PATH` | Server-local `.csv` path | None | Automatically apply the always-loaded columns and the full available time interval once per new session. The form stays visible. Cannot be combined with positional CSV_PATH. |
| `--all-columns` | Flag | Off | Use every column in each CSV's header as an always-loaded column. Works without a startup CSV. |
| `--export-pages-html` | Flag | Off | Requires a startup CSV. Export supported pages once after successful import into `streamlit_pages` beside the CSV. |
| `--criteria-suite [NAME]` | Option | Server default | With `--export-pages-html`, verify one named suite or pass the flag alone to run all suites. |
| `--parquet true\|false` | `true` or `false`, case-insensitive | `false` | Set the initial experimental Parquet checkbox value, including automatic loading. Users may change it afterward. Works without a startup CSV. |
| `--debug` | Flag | Off | Enable foreground development/debug logging. |
| `--sample` | Flag | Off | Offer the explicit Load sample data button. |
| `--admin` | Flag | Off | Enable the separate loopback-only administration listener. |
| `--admin-port PORT` | Integer 1–65535 | `8502` | Administration port; must differ from dashboard port when administration is enabled. |
| `--port PORT` | TCP port | `8501` | Dashboard listening port. |
| `--address ADDRESS` | Bind address | `0.0.0.0` | Dashboard listening address; does not change the administration bind address. |
| `-h`, `--help` | Flag | — | Show launcher usage and exit. |

Windows PowerShell examples:

```powershell
.\.venv\Scripts\python.exe run_server.py
.\.venv\Scripts\python.exe run_server.py "C:\Data\file.csv"
.\.venv\Scripts\python.exe run_server.py --csv_file "C:\Data\file.csv" --parquet true
.\.venv\Scripts\python.exe run_server.py --csv_file "C:\Data\file.csv" --parquet false
.\.venv\Scripts\python.exe run_server.py --csv_file "C:\Data\file.csv" --all-columns
.\.venv\Scripts\python.exe run_server.py --all-columns --admin
```

macOS examples:

```sh
.venv/bin/python run_server.py --debug
.venv/bin/python run_server.py "/absolute/path/to/file.csv" --debug
.venv/bin/python run_server.py --csv_file "/absolute/path/to/file.csv" --parquet true --debug
.venv/bin/python run_server.py --csv_file "/absolute/path/to/file.csv" --parquet false --debug
.venv/bin/python run_server.py --csv_file "/absolute/path/to/file.csv" --all-columns
```

`--csv_file` uses the same validation, limits, and atomic commit as Apply columns.
By default, available fields from `framework.config.ALWAYS_LOAD_COLUMNS` load automatically.
Select additional fields and press **Apply columns** for later changes.

The **Seconds elapsed interval** slider starts at zero for reports with `% Time`.
Its upper bound is the latest valid reading minus the earliest one, rounded to
milliseconds. Both endpoints are included. Narrowing the interval keeps the
original zero. A supplied `Seconds elapsed` column takes precedence and uses
its own range. Files with neither field retain the legacy **Seconds interval**
control. A valid interval excludes missing or invalid time readings. If no
valid range exists, the loader keeps all rows.

If no fixed fields exist, select additional columns
and apply manually. Parquet remains experimental, session-private, and falls back to CSV on
cache failure. The checkbox preference survives navigation and later uploads/sample selection;
those later sources still require Apply. Clear dataset empties the session without reloading the
startup file. A new browser session receives its own private startup copy and initial preferences.

`--all-columns` uses each CSV's header order for every session and file served by that process.
Named startup files and client-script uploads apply automatically. Positional files, browser
uploads, and samples still require **Apply columns**. Time interval and Parquet controls remain
available. Loading more columns can reach the existing memory limits sooner.

### Direct Streamlit application arguments

Application arguments must follow Streamlit's `--` separator:

```sh
.venv/bin/streamlit run "Load CSV.py" -- --csv_file "/absolute/path/to/file.csv" --parquet true
.venv/bin/streamlit run "Load CSV.py" -- "/absolute/path/to/file.csv" --load-all
.venv/bin/streamlit run "Load CSV.py" -- --csv_file "/absolute/path/to/file.csv" --all-columns
```

```powershell
.\.venv\Scripts\python.exe -m streamlit run "Load CSV.py" -- --csv_file "C:\Data\file.csv" --all-columns
```

| Application argument | Default | Behavior |
|---|---|---|
| `CSV_PATH` | None | Stage privately and wait for Apply columns. |
| `--csv_file PATH` | None | Auto-apply always-loaded columns and the full available time interval. The form stays visible. |
| `--all-columns` | Off | Treat every column in each CSV as always loaded, with normal time filtering and Apply behavior. |
| `--export-pages-html [PARENT]` | Off | Export supported pages once after the startup CSV imports successfully. Create `streamlit_pages` under PARENT or, by default, beside the CSV. |
| `--criteria-suite [NAME]` | Server default | With `--export-pages-html`, verify one named suite or pass the flag alone to run all suites. |
| `--parquet true\|false` | `false` | Initial session checkbox/cache setting; accepted case-insensitively. |
| `--load-all` | Off | Requires positional CSV_PATH; loads every row and column and hides the projection form for that source. Cannot be combined with --csv_file and is not a run_server.py option. |

Combine `--load-all` with `--all-columns` to keep every column enabled on later files while
loading every row of the positional startup file.

### Batch HTML export

#### Export from Load CSV

Click **Export pages as HTML** below **Apply columns** to generate the supported
reports and `summary.txt`. Check the filename, column count, and interval
under the button. The export uses the last successful import with fresh page
settings. Click **Apply columns** first to include edits. With `--load-all`,
the button appears above the preview.

- **Startup CSV.** The dashboard writes `streamlit_pages` beside the original
  CSV on the host. A parent supplied to `--export-pages-html` also applies to
  manual exports of that CSV. The sample uses its own folder on the host.
- **Uploads.** Choose a folder on your computer and allow the browser to save
  the reports inside it. When you drag a CSV into a supported desktop browser
  such as Edge or Chrome, the picker can suggest its original folder. You can
  confirm the suggestion or choose another folder. Cancel to stop before export.
- **Safari on the same Mac.** Open the dashboard through `localhost` or
  `127.0.0.1`. After dragging or browsing for a CSV, click **Apply columns**
  and then **Export pages as HTML**. Safari hides the upload's original path.
  Choose the CSV's folder in the macOS dialog to create `streamlit_pages`
  beside the file. Cancelling leaves any previous export intact.
- **ZIP download.** If no folder chooser is available, use **Download reports
  as ZIP** after export. This applies to Safari on a remote dashboard and
  browsers on a plain HTTP LAN connection. The ZIP contains `streamlit_pages`
  with the saved HTML files and `summary.txt`.

Under **CSV metadata**, `summary.txt` lists the full **CSV source path** for a
startup CSV, even when you save reports elsewhere. For uploads, the dashboard
assumes the CSV sits in the folder you select for export. Select the CSV's
folder for the closest match. Chrome and Edge show a partial path such as
`…/Data/flight.csv`. The local macOS dialog supplies the full selected path.
Both estimates are labeled as assumed. A ZIP export without a selected folder
shows the path as unavailable.

Each click starts a new background export once the previous job finishes.
Existing folders keep their contents. The app uses the next available name
such as `streamlit_pages_2`. Check progress on **Load CSV** and see the
summary for saved, skipped, and failed pages.

#### Criteria Verification in bulk reports

**Criteria-Verification.html** uses the same scope as **Run verification**.
Linked elements’ pair uses the loaded interval shown in `summary.txt`.
Other criteria check the full CSV. Each suite has its own section with
its verdict, results, evidence and settings. The report may include values from
hidden columns and rows outside the selected interval.

The first export that uses the server default creates
`local_data/criteria_export.toml` if the folder is writable and the file is
missing. To select one suite, edit that file on the server and save it as
UTF-8 with a single setting. For example, use the following for Suite#01.

```toml
suite = "Suite#01"
```

To run every suite, replace that line with `all_suites = true`. A missing file
also selects all suites. The dashboard checks the built-in suite first and then
the saved shared suites in name order. It uses saved revisions and excludes
private drafts. Each suite can scan the full file, so large batches may take longer.

On **Load CSV**, the **Verification suite** dropdown above **Export pages as HTML**
starts with the server default. Choose a saved suite, the built-in suite or
**All suites**. The selection applies to manual exports of the current CSV in
your session. Loading another CSV starts with the server default again.
The server file and automatic startup export use their own settings.

Both launch methods accept these options.

| Options | Suites in the startup report |
| --- | --- |
| `--export-pages-html` | Current server default |
| `--export-pages-html --criteria-suite` | All suites |
| `--export-pages-html --criteria-suite "Suite#01"` | Only Suite#01 |

Suite names match without regard to case. Quote names with spaces. Put the CSV
path first or use `--csv_file` to keep a bare option separate from the CSV path.
A missing suite, invalid setting or suite with no enabled criteria gets an
explanation in the report and `summary.txt`. The worker continues with the
remaining suites and pages. A failed check is a verification result and the
report can still be saved. **Download HTML report** on Criteria Verification
saves the individual run you performed on that page.

#### Export automatically at startup

```sh
python run_server.py --csv_file "/absolute/path/to/file.csv" --export-pages-html
streamlit run "Load CSV.py" -- --csv_file "/absolute/path/to/file.csv" --export-pages-html
streamlit run "Load CSV.py" -- --csv_file "./synthetic_sales_data.csv" --export-pages-html "./reports"
streamlit run "Load CSV.py" -- --csv_file "./synthetic_sales_data.csv" --export-pages-html "./reports" --criteria-suite "Suite#01"
```

For direct Streamlit launches, the optional path names the parent folder.
The last two examples each create `./reports/streamlit_pages/` under the directory
where you launched Streamlit. You can also supply an absolute path.
Quote paths with spaces. The app creates missing parent folders when export
starts. If it cannot write there, the dashboard shows the export error
and keeps the imported CSV available.

With the flag alone, both launch methods save reports beside the original CSV.
Each launch uses the first available folder name, starting with `streamlit_pages`,
then `streamlit_pages_2`, `streamlit_pages_3`, and so on.

The batch starts once per launch after the first successful import of the
startup CSV. With a positional path, select columns and a time interval,
then click **Apply columns**. With `--csv_file`, opening a browser session
starts the normal automatic import when the projection is available. Direct
launches with `--load-all` import the entire file.

The dashboard stays available while reports export in the background. The
initiating session shows the folder and progress. Reports use the imported
columns and interval with fresh page settings. The host account needs write
permission in the chosen parent folder.
Open `summary.txt` for the Flight-story version, CSV metadata, counts, and
the outcome of each page, including skips and failures. Pages that exceed
the configured interactive export limit appear as failures. The completed
HTML files can be opened offline.

### Start with a CSV from the command line

`run_server.py` accepts one optional CSV path. Omitting it preserves the normal behavior: each browser session starts empty and waits for a drag-and-drop or **Upload** action.

```text
python run_server.py [CSV_PATH | --csv_file PATH] [--export-pages-html [--criteria-suite [NAME]]] [--all-columns] [--parquet true|false] [--debug] [--sample] [--admin] [--admin-port PORT] [--port PORT] [--address ADDRESS]
streamlit run "Load CSV.py" -- [CSV_PATH | --csv_file PATH] [--export-pages-html [PARENT] [--criteria-suite [NAME]]] [other app options]
```

Mac/Linux examples:

```sh
# Start normally without preloading a file.
.venv/bin/python run_server.py --debug

# Stage a CSV in every new browser session.
.venv/bin/python run_server.py "/absolute/path/to/my data.csv" --debug

# Direct Streamlit launch: -- separates Streamlit options from the app argument.
.venv/bin/streamlit run "Load CSV.py" -- "/absolute/path/to/my data.csv"

# Local CLI mode: load every row and column without the projection form.
.venv/bin/streamlit run "Load CSV.py" -- "/absolute/path/to/my data.csv" --load-all
```

Windows PowerShell examples:

```powershell
# Start normally without preloading a file.
.\.venv\Scripts\python.exe run_server.py

# Quote Windows paths containing spaces.
.\.venv\Scripts\python.exe run_server.py "C:\Engineering Data\my data.csv"

# Local CLI mode: application arguments follow Streamlit's -- separator.
.\.venv\Scripts\streamlit.exe run "Load CSV.py" -- "C:\Engineering Data\my data.csv" --load-all
```

The CLI path has the following behavior:

- It must point to an existing regular file on the **server machine** and have a `.csv` extension; paths are resolved to an absolute path before Streamlit starts.
- Only one startup file is accepted. Quote paths containing spaces.
- The file goes through the same header, structure, upload-size, projection, and memory validation used for browser uploads.
- Each new browser session receives its own private copy. The original CSV is never changed or deleted by the dashboard.
- A positional path stages the always-loaded fields. With `--csv_file`, those fields are applied automatically using the full available time interval. In the default fixed-column mode, the user may select additional fields and then press **Apply columns**, just as with a dragged file.
- With the direct Streamlit command and application argument `--load-all`, the local browser session immediately loads every column and every row from the supplied CSV. The time interval and projection form are omitted for that source. The flag must appear after Streamlit's `--` separator and requires the CSV path. It is intentionally not a `run_server.py` option; Parquet defaults to false unless explicitly enabled with `--parquet true`, and does not change later browser uploads or explicit sample loading.
- A later browser upload replaces the staged file only in that browser session.
- **Clear dataset** leaves the current session empty instead of immediately staging the CLI file again. A new browser session still receives the startup file.
- An invalid CLI path stops `run_server.py` with a command-line error. A CSV that fails content validation produces an in-app warning while leaving browser upload available.


To preload a file when using the Windows service, add its quoted server path after `run_server.py` in `deploy/service.xml.template` before installing the service. For example:

```xml
<arguments>"@ROOT@\run_server.py" "C:\Engineering Data\startup.csv" --port @PORT@</arguments>
```

The Windows service account must have read permission for the startup CSV. Re-run the service installation after changing the template so `deploy/EngineeringDashboard.xml` is regenerated.

### Windows service

1. Obtain the official stable WinSW **2.x** binary from [WinSW releases](https://github.com/winsw/winsw/releases), verify its origin, and place it at `deploy/EngineeringDashboard.exe`. The executable is not committed.
2. In an elevated PowerShell session, from the repository root:

```powershell
.\deploy\service.ps1 -Action install
.\deploy\service.ps1 -Action start
.\deploy\service.ps1 -Action status
# Maintenance:
.\deploy\service.ps1 -Action stop
.\deploy\service.ps1 -Action uninstall
```

Pass `-Python C:\path\to\python.exe -Port 8501` on installation to override defaults. Installation generates an XML configuration with absolute paths, automatic startup, failure restart, and rotating logs. Stop the service before upgrading dependencies. Configure a dedicated service account and a private writable data directory for production through Windows Services and its environment. WinSW's default account applies until an administrator changes it.

Allow inbound TCP 8501 only from the intended LAN/VPN range. Example, replacing the subnet with your actual client range:

```powershell
New-NetFirewallRule -DisplayName 'Engineering Dashboard LAN' -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8501 -RemoteAddress 192.168.1.0/24 -Profile Domain,Private
```

The scripts do not change firewall rules, install software, or expose the server publicly automatically. This release assumes a trusted LAN/VPN and has no application login. Public-internet hosting needs a separate authenticated HTTPS deployment.

### Moving the server from macOS to Windows

1. Create a fresh Windows virtual environment and install the dependencies using the
   [Windows commands above](#installation-and-launch). Start `run_server.py` in the foreground
   and open `http://127.0.0.1:8501` on the Windows server before installing the service.
2. Use `ipconfig` on the server to find its LAN address. Allow inbound TCP 8501 from the client
   LAN/VPN range as shown above. If you start with `--admin`, port 8502 stays on loopback.
3. From the Windows client, open the dashboard with the new server's LAN IP or DNS name, then
   use that URL in the existing client scripts. Check that the name resolves from the client
   and the dashboard responds over HTTP. A Windows computer name needs to be resolvable on
   your LAN or VPN. Use a DNS name that tracks the IP or a DHCP reservation for a stable address.
4. If using WinSW, give the service account read access to any server startup CSV and write
   access to the configured private data directory. Use a Windows path for `--csv_file`.
   Client uploads still take a path on the Windows client.

## Load a client-local CSV from Windows

On the server, start the dashboard with `python run_server.py` or the existing Windows service.
Client uploads use the same dashboard URL and port on the trusted LAN or VPN. The scripts
upload a CSV from the Windows client. The server option `--csv_file` instead opens a path
on the server for new sessions. Direct `streamlit run "Load CSV.py"` serves the dashboard UI only.

Keep both client scripts together on the Windows machine. Run either command:

```powershell
.\client_load_csv.ps1 -ServerUrl "http://192.168.1.177:8501" -CsvFile "C:\Engineering Data\flight.csv" -Parquet $false
.\client_load_csv.cmd "http://192.168.1.177:8501" "C:\Engineering Data\flight.csv" true
```

| PowerShell argument | CMD position | Default | Behavior |
|---|---|---|---|
| `-ServerUrl` | 1 | Required | Dashboard URL, including its port. |
| `-CsvFile` | 2 | Required for upload | Local CSV path. Quote paths with spaces. |
| `-Parquet` | 3 | False | Initial cache setting. Use `$true` or `$false` in PowerShell and `true` or `false` in CMD. Upload only. |
| `-StopAll` | 2 (`--stop-all`) | Off | Stop this terminal’s sessions on the specified server. Omit the CSV path and Parquet setting. |

The script opens a single-use link in the default browser after validation. Browser settings
determine whether it opens in a tab or window. The link expires after 10 minutes and creates an
independent session that applies the always-loaded columns over the full available time range. The projection
form stays available for adjustments. Run the script again if the link expires or the session
is lost after it was claimed. With `--admin` enabled, the browser session appears in the
loopback administration console once it connects. Pending uploads have no dashboard session.

Uploads are streamed to disk and use the existing CSV size and format limits. Staging accepts
two uploads at a time, eight in-flight or unclaimed files in total, and twice the per-file limit
in reserved bytes. The endpoint has no separate login. Keep access restricted to trusted
clients. The client transmits the CSV and launch token over the configured connection, so use
HTTPS when the network requires transport encryption.

### Stop this terminal’s client sessions

Run the stop command in the same PowerShell or Command Prompt session used to launch
the CSVs, with the same dashboard URL:

```powershell
.\client_load_csv.ps1 -ServerUrl "http://192.168.1.177:8501" -StopAll
.\client_load_csv.cmd "http://192.168.1.177:8501" --stop-all
```

Use updated scripts and restart the server with the updated `run_server.py` before
launching CSVs you want to stop this way. The command works without `--admin`. It closes
this terminal’s browser sessions on that server and cancels its active uploads and unused
launch links. Other terminals and servers keep running. A refresh that starts a new
browser session does not inherit ownership. The script sends an ownership credential over
the configured connection; use HTTPS if the network requires transport encryption.

Run the command before closing the terminal. Closing it does not end browser sessions,
and another terminal cannot recover the launch group. To clean up afterward, use **Clear
dataset** in the dashboard or terminate the session through server administration if
enabled. The stop command reports sessions still terminating: running work can delay
private-file cleanup and memory release. The server can reuse released memory even if
its reported RAM usage does not immediately drop.

If Stop All returns HTTP 405 while uploads still work, check which dashboard process
is listening at the client URL. Restart it with `run_server.py` from the updated
checkout. Restarting ends existing sessions, so relaunch any CSVs you still need.

### PowerShell says the script is not digitally signed

Use `client_load_csv.cmd` with the arguments shown above. Under `RemoteSigned`, it
asks before removing the download marker from an unsigned `.ps1` file. Approve only
after reviewing the file and confirming your organization allows it. If PowerShell
still blocks the script, the launcher prints the execution policies for each scope.

To check manually, run these commands in the folder containing `client_load_csv.ps1`.

```powershell
Get-ExecutionPolicy
Get-ExecutionPolicy -List
Get-Item -LiteralPath .\client_load_csv.ps1 -Stream Zone.Identifier -ErrorAction SilentlyContinue
```

- With `RemoteSigned`, if the last command reports `Zone.Identifier`, review the script
  and verify its source. If your organization permits it, run
  `Unblock-File -LiteralPath .\client_load_csv.ps1` and retry the same launch command.
  This removes the download marker from that file alone.
- With `AllSigned`, ask your administrator for a copy signed by a trusted publisher.
  With `Restricted`, use the browser uploader or ask your administrator about approved
  script execution.
- The CMD wrapper invokes the same PowerShell script. For manual upload, open the
  dashboard in the browser, choose **Upload**, select your CSV, and click **Apply columns**.

See [Microsoft's PowerShell execution policy guide](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1).

## Configuration and source rules

Set environment variables before starting the process. Service environments must be set for the service account/process, not only an interactive terminal.

| Setting | Default | Meaning |
|---|---:|---|
| `DASHBOARD_MAX_UPLOAD_MB` | 1024 | Native browser-upload and retained-source byte limit |
| `DASHBOARD_MAX_FRAME_MB` | 1024 | Deep pandas size limit for a selected projection |
| `DASHBOARD_MAX_PROCESS_MB` | 24576 | Ingestion admission/working-memory ceiling for the server process |
| `DASHBOARD_MAX_PREVIEW` | 1000 | Maximum table/grid preview rows |
| `DASHBOARD_MAX_POINTS` | 10000 | Engineering chart points per trace |
| `DASHBOARD_MAX_INTERACTIVE_EXPORT_MB` | 32 | Size limit in MiB for Seconds SVG images and interactive Seconds, Pivot Tables, and Explorer HTML exports |
| `DASHBOARD_TTL_SECONDS` | 86400 | Idle private-source expiry |
| `DASHBOARD_DATA_DIR` | OS temp / engineering-dashboard | Private session directories |

Edit `ALWAYS_LOAD_COLUMNS` in `framework/config.py` to change the fixed list. Exact field names are preserved and matched case-sensitively. Missing fixed fields are reported and skipped. CSV input is UTF-8 (optional BOM), comma-delimited, with one nonempty, unique header row. No hierarchical-header or automatic delimiter detection is performed. Row widths and quoting are validated in one streaming pass on upload, because projected pandas reads can otherwise hide malformed extra fields.

A CSV can start with consecutive metadata lines beginning with `%`. For an operational report, the column row starts with `% Time`. This row can also be the first line of the file. The dashboard always loads the first `% Time` field as text and preserves its spelling and spacing. All subsequent names come from the file. Available fixed fields still load automatically, and other fields appear under **Additional columns**. Quote any other first field name that begins with `%`.

For these reports, the dashboard adds a numeric **Seconds elapsed** column to
the loaded DataFrame (`df_full`). It measures seconds from the earliest valid
`% Time` in the entire CSV, rounded to the nearest millisecond. Changing the
interval keeps the same zero. Unfiltered imports leave invalid readings blank.
The column appears in the preview and is available for analysis in Engineering
Explorer. Stacked Values Enhanced Seconds keeps it pinned and excludes it from
the signal picker. The CSV stays unchanged, and a selected source column with
the same name keeps its original values.

Example operational CSV with two illustrative measurement columns and a placeholder time value:

```csv
% Dump Report (Subset = flightStory_elements)
% source file : \\my_server\new folder\test-run.dat
% start time : 08/12/2026 15:32:41.152 927
% step 10.000 ms
% slot time : 15:32:41.152 927 - 15:37:42.570 286
% Time,Valve state,Temperature
36181.801711,open,23.5
```

The CSV metadata panel shows the subset and source path, start time `08/12/2026 15:32:41`, step `10ms`, slot `15:32:41 - 15:37:42`, and duration `05:01 minutes`. Duration uses the displayed whole seconds of the slot and wraps across midnight. Tabs and repeated spaces are accepted between format elements. Spaces inside Windows paths are preserved. Metadata fields are optional and each stamp line is bounded by Python's CSV field size limit.

Legacy stamps can include entries such as `version: 1.5`, `start time: 18:00:30.35`, and `end time: 19:20:54.22`. For additional verbatim metadata entries, add a compiled regex to `CSV_HEADER_PATTERNS` in `utils.py` and put the full text to display in capture group 1. The panel shows the first occurrence of each recognized entry in file order.

Downloaded and batch-generated HTML reports show the active dataset's recognized stamp entries in a panel at the top, followed by the `flight-story ver: …` caption. The caption also appears for files without a stamp.

Each analysis page shows `flight-story ver: 0.2.0` below the CSV metadata panel, or on its own for files without a stamp. The value comes from `[project].version` in `pyproject.toml`. See [Update the application version](README.md#update-the-application-version) for the release steps.

When a legacy stamp supplies both start and end as valid clock times, the panel shows elapsed time in hours, minutes, seconds, and hundredths immediately below the end time. An end time earlier than the start time is treated as crossing midnight.

The legacy sales date transformation is applied when Date, Revenue, Region, and Category are loaded: day-first dates, missing calendar columns derived, then Date ordering. Other engineering files retain source row order. Engineering Explorer offers explicit Original/Numeric/Datetime X interpretation, excludes invalid converted X values with a notice, and supports an X-range filter.

The source is retained privately to permit later additional-field loading. Dataset replacement is atomic after successful parsing. Failed uploads/imports leave the active frame unchanged. Applying a new projection resets dependent controls; navigating pages does not. **Clear dataset** clears the session and deletes its private files. Abandoned files expire on subsequent home-page visits; directory leases refresh on page activity. Browser refresh or server restart may lose the session; disk files are not a restore/archive feature.

During CSV import, surrounding whitespace is removed from text cells in each selected chunk. For example, `" OFF "` becomes `"OFF"`, and a whitespace-only cell becomes missing. Spaces inside values, source headers, metadata and the original file are preserved. The same cleanup applies to user-defined criteria and their previews. Criteria that explicitly compare against padded values need to use the trimmed value. Existing reader-specific rules for special values such as `NA` still apply. Reload an already open dataset to apply the new cleanup.

Legacy widget and callback keys are namespaced per page. Shared sales filter keys use the shared utils scope. Whole-frame global legacy caches are bypassed to avoid retaining private frames across sessions; the selected frame itself is reused in session state.

The active projection also retains reusable calculations on first use. Sales filter options and revenue bounds, the original-precision time series and stable sort order used by Stacked Values, and the reduced 2D and 3D routes are scoped to that single dataset. Time preparation is retained only for projections whose timestamp arrays fit within approximately 16 MiB. Sales option and route results are bounded. A new projection or cleared dataset releases these results. Filter-dependent rows, event gaps, and export generation continue to use the current selection.

## Performance and limits

Selected-column parsing avoids materializing thousands of unused columns, but CSV still requires scanning source bytes. Parsing is serialized across sessions to reduce concurrent temporary allocations. Chunks are sized by column count, and both frame size and current process RSS are checked. These are admission safeguards, not an OS hard memory limit: browser uploads, chart operations, and exports can allocate outside ingestion.

The [native Streamlit uploader buffers files in RAM](https://docs.streamlit.io/knowledge-base/using-streamlit/where-file-uploader-store-when-deleted). Thus a 500,000 × 2,000 CSV may exceed the default 1 GB upload allowance. Raise limits only after measuring real CSV size, upload concurrency, selected-frame size, and available disk/RAM. The 32 GB / five-user target is not a guarantee for arbitrary field types or selecting every field. Large exports still require temporary serialization memory.

Parquet caches selected projections only. Adding columns reads the retained CSV and produces a different projection. Cache read/write failures fall back to CSV. Automatic conversion stays disabled: enable it only after representative conversion plus three reads beats four CSV reads **and** peak memory does not increase. [Arrow supports projected Parquet reads](https://arrow.apache.org/docs/python/parquet.html); current caches already contain the selected projection.

Legacy charts retain their calculations and may be heavier than the Engineering Explorer. AgGrid previews are bounded and open the page containing the selected source row when expanding stacked mode. The Grid page control exposes the remaining rows. Both Stacked Values pages prepare CSV downloads from the full filtered view on request.

### Offline Windows page benchmark

`benchmarks/windows_pages.py` compares application revisions and Python/Streamlit
environments using one CSV on the Windows server. It runs the actual page scripts
with AppTest for server-side timings and launches a separate loopback dashboard in
Microsoft Edge for time to usable content. The production service can keep running.
When measuring capacity, run at a time with comparable background load.

Prepare the baseline and optimized source directories and separate Windows Python
environments before transferring them to the offline machine. The tested baseline
project uses Python 3.11 and Streamlit 1.63.0. Candidate environments can use
Streamlit 1.68.0 and then Python 3.14.11 with the same versions of pandas, NumPy,
PyArrow, Plotly and AgGrid where compatible. Use local Windows wheels for each
Python version, and run `pip check` in each environment. Keep the original
application and environment available for the baseline.

The benchmark controller needs Python with `psutil` and Selenium 4 installed
from local wheels. Use the installed Edge browser and transfer a compatible
`msedgedriver.exe` from an online machine. The browser and driver must match
in the first three version components
([Microsoft Edge WebDriver guide](https://learn.microsoft.com/en-us/microsoft-edge/webdriver/)).
The script receives the driver path explicitly and uses temporary browser profiles
and private dataset stores.

Example from PowerShell on the Windows server (adjust the four environment and
source paths to your installations):

```powershell
$controller = 'C:\Bench\controller\Scripts\python.exe'
& $controller .\benchmarks\windows_pages.py `
  --csv 'C:\Data\synthetic_sales_data_real_header.csv' `
  --edge-driver 'C:\tools\msedgedriver.exe' `
  --case A 'C:\Bench\baseline' 'C:\Bench\py311-st163\Scripts\python.exe' `
  --case B 'C:\Bench\baseline' 'C:\Bench\py311-st168\Scripts\python.exe' `
  --case C 'C:\Bench\baseline' 'C:\Bench\py314-st168\Scripts\python.exe' `
  --case D 'C:\Bench\optimized' 'C:\Bench\py314-st168\Scripts\python.exe' `
  --runs 3 --output .\benchmark-results\windows-pages.json
```

Use one `--case` for a smoke test. Use the bundled stamped sample first because
it contains the sales fields, power signals and both trajectories. Then repeat
with a representative CSV. Override `--signals Power_1 Power_2` for different
signal names. The full CSV is loaded for this benchmark, so choose data that
fits the configured ingestion limits. For a headless benchmark, pass
`--headless` consistently for every case.

The JSON records installed versions, raw timings and medians, percentage
changes relative to the first case, peak sampled
server RSS, first page visits, repeat visits and Stacked Values widget changes.
The AppTest timings measure server-side execution in a separate process and
exclude client rendering. Edge timings include local rendering and UI readiness.
The offline route readiness check does not require external map tiles. Missing
Edge prerequisites or unavailable page results are recorded as errors, without
an automatic download. Compare results locally before changing the service.

## Validation

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
# Small reproducible smoke workload:
python benchmarks/large_csv.py --rows 5000 --columns 200 --users 5
# Full opt-in workload; creates multiple multi-GB temporary CSVs:
python benchmarks/large_csv.py --rows 500000 --columns 2000 --users 5 --include-upload-buffers
```

CI runs pytest on Windows and macOS with Python 3.11. Tests cover parsing, projection, nulls, missing/duplicate headers, size limits, isolation, Parquet parity/fallback, analytical operations, legacy page rendering, widget persistence, and atomic failed replacement.

Final local smoke measurement (MacBook, 16 GB, 5 workers, 5,000 rows × 200 fields, 4 reads per worker, synthetic raw upload buffers retained):

| Loaded fields | CSV workload / peak RSS | Parquet workload / peak RSS |
|---|---:|---:|
| Fixed 19 + 20 | 5.75 s / 170.9 MiB | 1.55 s / 182.4 MiB |
| Fixed 19 + 100 | 6.32 s / 223.3 MiB | 1.75 s / 262.3 MiB |

Source size was 4,517,013 bytes; combined peak process RSS was approximately 262 MiB. These are smoke results, not a large-server capacity claim or an automatic-conversion policy. This run included synthetic upload buffers, but not the live browser/network stack. Parquet increased measured memory, so automatic conversion remains disabled. Run it on the target server and additionally exercise five concurrent browser uploads; record total server RSS and responsiveness. The full 500,000 × 2,000 workload and Windows service lifecycle have not been validated on this 16 GB MacBook.

For browser acceptance: upload distinct files with the same name in separate tabs; verify datasets/exports differ, select filters and table fields, switch pages and return, select an AgGrid row and expand stacked mode, add source columns, and attempt malformed replacement. New tabs must not inherit another tab's data.

Local verification: 40 pytest checks passed; all Python pages compiled and `git diff --check` passed. Browser checks exercised the highlighted native upload area, selected-filename feedback, cross-page dataset/field retention, a separate empty browser session, and AgGrid row selection across a stacked-mode change. Windows service execution was not exercised.

### Investigate a Seconds export offline

On **Stacked Values Enhanced Seconds**, numeric `% Time` readings are elapsed
seconds with fractional seconds. The pinned **Seconds elapsed** column shows
time relative to the earliest valid reading in the original CSV. Its zero
stays fixed when you change the upload interval, filters, or stacking mode.
The pinned **Dt [ms]** column shows the gap between consecutive displayed
events, with a dash on the first event. Both columns display millisecond
resolution. Timestamp precision is retained during subtraction. Events stay
in chronological order and rows without a valid reading are omitted.
In **Stacked by Left** and **Stacked by All**, records with no values in any
displayed signal are skipped before change detection, even if their timestamps
are valid. Consecutive nulls are unchanged; a change between a real value and
null on a partially populated record remains a change. The first usable row
is a baseline. **Full** mode keeps all records with valid timestamps. The same
rules apply in newly exported offline HTML reports; the original CSV is unchanged.

To save a vector image from the live page, choose **Prepare SVG export** and
then **Download SVG**. `Stacked-Values.svg` includes the header and all rows
on the current **Grid page**, including those reached by scrolling. It keeps
the displayed column order, timing values, and yellow change highlights.
Column widths expand to fit the content. Controls, metadata, and the source
row preview are omitted. For a shorter image to use on a slide, narrow the
filters before exporting. The image opens offline.

The downloaded HTML opens with the current ordered columns, stacking mode,
exclusions, and selected source rows. Use **Preset** to switch saved views.
Open **Configure** to search for columns, reorder them, or change the stacking
mode. The first displayed column is the anchor. **Apply** updates the table
and **Cancel** discards edits. Open **Manage presets** inside the editor to
save, update, rename, or delete a preset, then apply the changes.

Select a row in **Stacked by Left** and switch to **Stacked by All** or **Full**,
or switch from **Stacked by All** to **Full**. The report opens the page
containing that reading and scrolls it just below the column headings. Near the
end of a page, it scrolls as far as the remaining rows allow. If a filter or
exclusion removes the reading, the selection clears.

In the offline HTML toolbar, **Download SVG** saves the current table page
directly as `Stacked-Values.svg`. It follows the applied view, including
changes made offline, and uses the size limit set when the HTML was exported.
The browser creates the image locally. If a previously saved report lacks
this button, export a new HTML report from the dashboard.

Open a signal header filter in the downloaded HTML to edit the same comparisons and checklists
offline. The report opens with the column filters applied at export. Readers can
clear them to see the other rows in the report. Switching presets clears column
filters. The preset library stores layout and stacking choices separately.

**Download updated HTML** saves the applied view, column filters, and preset library into
another editable file. Open that copy directly in a browser to keep working
offline. Preset changes are saved with the report copy. The live dashboard has
its own shared library.

Select an event to see its original source values. The exported Stacked Values
report shows CSV metadata, when available, and the application version below
the title. Open **Report details** below the table to see any sidebar filters
applied at export. The file contains all
loaded fields for those filtered rows, including columns hidden in the live
table. The encoded interactive payload is limited to
32 MiB by default (DASHBOARD_MAX_INTERACTIVE_EXPORT_MB). Narrow the filters or
load fewer columns if the report exceeds this limit. Table-only exports use
embedded JavaScript and do not require Plotly or an internet connection.

### Diagnose a missing AgGrid table on an offline Windows machine


For the most useful diagnostic run, launch directly from the project folder on the Windows machine, using the dashboard’s Python explicitly. Port 8517 lets you test alongside the service on 8501 without accidentally connecting to it. 

```powershell
.\.venv\Scripts\python.exe -m streamlit run ".\Load CSV.py" --server.address 127.0.0.1 --server.port 8517 
```

Open http://127.0.0.1:8517 on that machine, load the CSV, and reproduce the error. Leave the page open. In a second PowerShell window in the same folder, run: 

Copy `diagnose_aggrid.py` into the dashboard folder. Open the failing Stacked
Values page with a dataset loaded so Streamlit has registered the component.
From PowerShell in that folder, use the same interpreter as the service:

<!-- ```powershell
.\.venv\Scripts\python.exe .\diagnose_aggrid.py --output .\aggrid-report.txt
``` -->

```powershell
.\.venv\Scripts\python.exe .\diagnose_aggrid.py --url http://127.0.0.1:8517 --output .\aggrid-direct.txt 
```

Use the full diagnostic here. The script’s --local-only option skips the HTTP checks, and those checks matter even when the browser and server are on the same computer.

Send back aggrid-direct.txt. If every check says OK, include the first red error in the browser’s F12 → Console after reloading the failing page. That will help distinguish successful file delivery from a JavaScript or browser-policy failure during startup.



The default HTTP check uses `http://127.0.0.1:8501`. Pass `--url` followed by
the dashboard base URL to check another port, LAN address or proxy prefix.
Pass `--local-only` to check the installation while the server is stopped.
The diagnostic checks dependencies, component release mode, installed asset
checksums, and the HTTP status, content type and contents of served assets.
It writes a UTF-8 report and returns exit code 1 for failed checks.
The report includes interpreter paths and the tested server address.
