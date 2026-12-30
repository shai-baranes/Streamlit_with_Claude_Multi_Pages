from pathlib import Path
import sys
import tomllib
import pytest
from streamlit.testing.v1 import AppTest
from framework.data import load_projection
from framework.config import ALWAYS_LOAD_COLUMNS

ROOT = Path(__file__).resolve().parents[1]

def test_home():
    app = AppTest.from_file(str(ROOT / 'Load CSV.py')).run()
    assert not app.exception
    assert app.title[0].value == 'Flight-story Dashboard'
    with (ROOT / 'pyproject.toml').open('rb') as project_file:
        version = tomllib.load(project_file)['project']['version']
    assert app.caption[0].value == f'(version: {version})'
    assert app.get('file_uploader')[0].label == (
        'Drag and drop a CSV file here, or select it with Upload'
    )


def test_sample_action_is_optional(monkeypatch):
    monkeypatch.delenv('DASHBOARD_SAMPLE', raising=False)
    app = AppTest.from_file(str(ROOT / 'Load CSV.py')).run()
    assert all(button.label != 'Load sample data' for button in app.button)

    monkeypatch.setenv('DASHBOARD_SAMPLE', '1')
    app = AppTest.from_file(str(ROOT / 'Load CSV.py')).run()
    assert any(button.label == 'Load sample data' for button in app.button)

def test_widget_navigation_and_isolation():
    script = '''
import streamlit as real
from framework.state import ui
st = ui('example.py')
if real.session_state.get('visible', True):
    st.multiselect('Fields', ['a', 'b'], key='fields')
'''
    one = AppTest.from_string(script).run()
    two = AppTest.from_string(script).run()
    one.multiselect[0].set_value(['b']).run()
    one.session_state['visible'] = False
    one.run()
    one.session_state['visible'] = True
    one.run()
    assert not one.exception
    assert one.multiselect[0].value == ['b']
    assert two.multiselect[0].value == []

@pytest.mark.parametrize('page', sorted((ROOT / 'pages').glob('*.py')))
def test_pages_sample(page, monkeypatch):
    compile(page.read_text(encoding="utf-8"), str(page), "exec")
    # AppTest creates a fresh component registry even when a prior export imported this module.
    monkeypatch.delitem(sys.modules, 'framework.measured_chart', raising=False)
    app = AppTest.from_file(str(page))
    app.session_state['df_full'] = load_projection(ROOT / 'synthetic_sales_data_real_header.csv', ALWAYS_LOAD_COLUMNS)
    app.run(timeout=30)
    assert not app.exception


def test_animated_map_requires_loaded_elapsed_time_and_coordinates():
    import pandas as pd

    app = AppTest.from_file(str(ROOT / 'pages' / '2_✈️_2D_Flight_Trajectory.py')).run()
    assert app.warning and not app.get('bidi_component')
    frame = pd.DataFrame({'Seconds': [0, 1], 'M_POS_LAT': [32, 33], 'M_POS_LONG': [34, 35]})
    app.session_state['df_full'] = frame
    app.run()
    assert 'Seconds elapsed' in app.warning[0].value and not app.get('bidi_component')
    app.session_state['df_full'] = frame.assign(**{'Seconds elapsed': ['invalid', None]})
    app.run()
    assert not app.exception and 'No usable route positions' in app.info[0].value
    assert not app.get('bidi_component')


def test_trajectory_map_mode_survives_navigation_and_resets_on_import(tmp_path, monkeypatch):
    from framework import data

    monkeypatch.setattr(data, "ROOT", tmp_path / "sessions")
    first = tmp_path / "japan.csv"
    first.write_text("% Time,M_POS_LAT,M_POS_LONG\n0,35,139\n1,36,140\n")
    bad = tmp_path / "bad.csv"
    bad.write_text('% Time,M_POS_LAT,M_POS_LONG\n0,35,"unclosed\n')
    replacement = tmp_path / "date-line.csv"
    replacement.write_text("% Time,M_POS_LAT,M_POS_LONG\n0,51,179\n1,51,-179\n")

    app = AppTest.from_file(str(ROOT / "Load CSV.py"))
    app.session_state["pending_source"] = first
    app.run()
    app.button[-1].click().run()
    sys.modules.pop("framework.trajectory_player", None)
    map_page = "pages/2_✈️_2D_Flight_Trajectory.py"

    def online_toggle():
        return next(w for w in app.toggle if w.label.startswith("Use online map"))

    app.switch_page(map_page).run()
    assert not online_toggle().value
    online_toggle().set_value(True).run()
    app.switch_page("Load CSV.py").run()
    app.switch_page(map_page).run()
    assert online_toggle().value

    app.session_state["pending_source"] = bad
    app.switch_page("Load CSV.py").run()
    app.button[-1].click().run()
    assert app.error
    app.switch_page(map_page).run()
    assert online_toggle().value

    app.session_state["pending_source"] = replacement
    app.switch_page("Load CSV.py").run()
    app.button[-1].click().run()
    app.switch_page(map_page).run()
    assert not app.exception and not online_toggle().value
    assert app.session_state["df_full"]["M_POS_LONG"].tolist() == [179, -179]


def test_engineering_and_sales_gate():
    import pandas as pd
    frame = pd.DataFrame({'time':[0,1,2], 'state':['a','a','b'], 'speed':[1,2,3]})
    for pattern in ['0_*', '1_*']:
        app = AppTest.from_file(str(next((ROOT / 'pages').glob(pattern))))
        app.session_state['df_full'] = frame
        app.run()
        assert not app.exception


def test_engineering_explorer_starts_with_horizontal_aggregation_controls():
    page = ROOT / "pages" / "0_🔧_Engineering_Explorer.py"
    app = AppTest.from_file(str(page))
    app.session_state["df_full"] = load_projection(
        ROOT / "synthetic_sales_data_real_header.csv", ALWAYS_LOAD_COLUMNS
    )
    app.run(timeout=30)

    assert [widget.label for widget in app.multiselect] == [
        "Group by",
        "Trend - Y field/s (only numeric fields)",
    ]
    assert [widget.label for widget in app.selectbox[:2]] == [
        "Value field",
        "Aggregation",
    ]
    assert len(app.columns) == 3
    assert all(widget.label != "Filter fields" for widget in app.multiselect)
    assert any("background-color: #f5f7fa" in block.value for block in app.markdown)
    assert not app.exception


def test_engineering_chart_range_survives_numeric_to_datetime_switch():
    page = ROOT / "pages" / "0_🔧_Engineering_Explorer.py"
    app = AppTest.from_file(str(page))
    app.session_state["df_full"] = load_projection(
        ROOT / "synthetic_sales_data_real_header.csv", ALWAYS_LOAD_COLUMNS
    )
    app.run(timeout=30)

    next(w for w in app.selectbox if w.label == "Time - X field").set_value(
        "Seconds"
    ).run(timeout=30)
    next(w for w in app.radio if w.label == "X interpretation").set_value(
        "Numeric"
    ).run(timeout=30)
    assert any(slider.label == "Chart X range" for slider in app.slider)

    next(w for w in app.selectbox if w.label == "Time - X field").set_value(
        "Date"
    ).run(timeout=30)
    next(w for w in app.radio if w.label == "X interpretation").set_value(
        "Datetime"
    ).run(timeout=30)

    assert any(slider.label == "Chart X range" for slider in app.slider)
    assert not app.exception


def test_engineering_chart_treats_numeric_years_as_calendar_dates():
    page = ROOT / "pages" / "0_🔧_Engineering_Explorer.py"
    app = AppTest.from_file(str(page))
    app.session_state["df_full"] = load_projection(
        ROOT / "synthetic_sales_data_real_header.csv", ALWAYS_LOAD_COLUMNS
    )
    app.run(timeout=30)

    next(w for w in app.selectbox if w.label == "Time - X field").set_value(
        "Year"
    ).run(timeout=30)
    next(w for w in app.radio if w.label == "X interpretation").set_value(
        "Datetime"
    ).run(timeout=30)

    range_slider = next(slider for slider in app.slider if slider.label == "Chart X range")
    assert tuple(value.year for value in range_slider.value) == (2022, 2024)
    assert not app.exception

def test_atomic_replacement_and_additional_columns(tmp_path, monkeypatch):
    from framework import data

    first = tmp_path / 'first.csv'
    first.write_text('% version: 1.5\ntime,state,speed\n0,on,2\n1,off,3\n')
    parses = []
    parse = data.parse_csv_preamble

    def count_preamble(stream):
        parses.append(stream.name)
        return parse(stream)

    monkeypatch.setattr(data, 'parse_csv_preamble', count_preamble)
    app = AppTest.from_file(str(ROOT / 'Load CSV.py'))
    app.session_state['pending_source'] = first
    app.session_state['pending_name'] = 'same.csv'
    app.run()
    app.multiselect[0].set_value(['time', 'state'])
    app.button[-1].click().run()
    assert list(app.session_state['df_full']) == ['time', 'state']
    app.multiselect[0].set_value(['time', 'state', 'speed'])
    app.button[-1].click().run()
    assert 'speed' in app.session_state['df_full']
    assert parses == [str(first)]
    assert app.session_state['dataset'].header.preamble.entries == ('version: 1.5',)

    def panel():
        return [item.value.replace('\\', '') for item in app.markdown if 'CSV metadata' in item.value]

    with (ROOT / 'pyproject.toml').open('rb') as project_file:
        version_caption = f"flight-story ver: {tomllib.load(project_file)['project']['version']}"

    # Check the metadata on every page, including views with schema guidance.
    for page in sorted((ROOT / 'pages').glob('*.py')):
        app.switch_page(str(page.relative_to(ROOT))).run(timeout=30)
        assert not app.exception
        assert len(panel()) == 1 and 'version: 1.5' in panel()[0]
        assert [item.value for item in app.caption].count(version_caption) == 1
    assert parses == [str(first)]

    # A parse failure must leave the active dataset and its values intact.
    bad = tmp_path / 'bad.csv'
    bad.write_text('% version: 2.0\ntime\n"unclosed\n')
    app.session_state['pending_source'] = bad
    app.switch_page('Load CSV.py').run()
    app.multiselect[0].set_value(['time'])
    app.button[-1].click().run()
    assert app.error
    assert app.session_state['df_full']['speed'].tolist() == [2, 3]
    app.switch_page('pages/0_🔧_Engineering_Explorer.py').run()
    assert 'version: 1.5' in panel()[0]

    clean = tmp_path / 'clean.csv'
    clean.write_text('time,speed\n0,90\n1,95\n')
    app.session_state['pending_source'] = clean
    app.switch_page('Load CSV.py').run()
    app.switch_page('pages/0_🔧_Engineering_Explorer.py').run()
    assert 'version: 1.5' in panel()[0]
    app.switch_page('Load CSV.py').run()
    app.multiselect[0].set_value(['speed'])
    app.button[-1].click().run()
    assert app.session_state['df_full']['speed'].tolist() == [90, 95]
    app.switch_page('pages/0_🔧_Engineering_Explorer.py').run()
    assert not panel()
    assert [item.value for item in app.caption].count(version_caption) == 1
    app.switch_page('Load CSV.py').run()
    app.button[0].click().run()
    app.switch_page('pages/0_🔧_Engineering_Explorer.py').run()
    assert not panel() and 'dataset' not in app.session_state


def test_scope_separates_legacy_callback_values():
    script = '''
import streamlit as st
from framework.state import ui
for name in ['first.py', 'second.py']:
    page = ui(name)
    page.multiselect(name, ['a','b'], key='selected_columns_ordered')
'''
    app = AppTest.from_string(script).run()
    app.multiselect[0].set_value(['b']).run()
    assert app.multiselect[1].value == []
    assert app.session_state['legacy:first:selected_columns_ordered'] == ['b']

@pytest.mark.parametrize("page_name", ["2_📈_Stacked_Values_Enhanced.py", "2_📚_Stacked_Values.py"])
def test_stacked_csv_spans_loaded_interval_from_middle_page(tmp_path, monkeypatch, page_name):
    from io import BytesIO

    import pandas as pd
    import streamlit as st
    from framework import grid

    source = tmp_path / "readings.csv"
    source.write_text("% Time,Date,Reading\n" + "".join(
        f"{100 + i},2024-01-01,{i}\n" for i in range(7)
    ))
    frame = load_projection(source, ["Date", "% Time", "Reading", "Seconds elapsed"], seconds_range=(1, 5))
    downloads = []
    monkeypatch.setattr(grid, "MAX_PREVIEW", 2)
    monkeypatch.setattr(grid, "original_aggrid", lambda frame, **kwargs: {"data": frame})
    monkeypatch.setattr(st, "download_button", lambda label, data, **kwargs: downloads.append(data))
    app = AppTest.from_file(str(ROOT / "pages" / page_name))
    app.session_state["df_full"] = frame
    app.run()
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(["Reading"]).run()
    next(w for w in app.selectbox if w.label == "View mode").set_value("Full").run()
    next(w for w in app.number_input if w.label == "Grid page").set_value(2).run()
    assert not app.exception and not downloads
    next(w for w in app.button if w.label == "Prepare CSV export").click().run()
    assert not app.exception
    exported = pd.read_csv(BytesIO(downloads.pop()))
    assert exported["Reading"].tolist() == [1, 2, 3, 4, 5]
    if "Seconds elapsed" in exported:
        assert exported["Seconds elapsed"].tolist() == [1, 2, 3, 4, 5]


def test_stacked_selection_and_initial_mode():
    page = next((ROOT / 'pages').glob('*Stacked_Values_Enhanced.py'))
    app = AppTest.from_file(str(page))
    app.session_state['df_full'] = load_projection(ROOT / 'synthetic_sales_data_real_header.csv', ALWAYS_LOAD_COLUMNS)
    app.run()
    assert next(w for w in app.selectbox if w.label == 'View mode').value == 'Stacked by Left'
    next(w for w in app.multiselect if w.label == 'Select columns to display').set_value(['Region']).run()
    assert not app.exception
    assert any('Region' in c.value and 'Anchor' in c.value for c in app.caption)
    next(w for w in app.selectbox if w.label == 'View mode').set_value('Full').run()
    assert not app.exception


@pytest.mark.parametrize(
    "page_name",
    ["2_📈_Stacked_Values_Enhanced.py", "2_📚_Stacked_Values.py"],
)
def test_stacked_exclusion_survives_full_mode_round_trip(page_name):
    app = AppTest.from_file(str(ROOT / "pages" / page_name))
    sample = "synthetic_sales_data_real_header.csv" if "Seconds" in page_name else "synthetic_sales_data_real_header.csv"
    app.session_state["df_full"] = load_projection(
        ROOT / sample, [*ALWAYS_LOAD_COLUMNS, "% Time"]
    )
    app.run(timeout=30)
    next(w for w in app.multiselect if w.label == "Select columns to display").set_value(
        ["Power_1", "Power_2", "Power_3", "Power_4", "M_POS_ALT"]
    ).run(timeout=30)
    next(w for w in app.selectbox if w.label == "View mode").set_value(
        "Stacked by All"
    ).run(timeout=30)
    next(w for w in app.multiselect if w.label == "Exclusion rule").set_value(
        ["M_POS_ALT"]
    ).run(timeout=30)
    expected_caption = next(
        c.value for c in app.caption if "Excluded from change detection" in c.value
    )

    next(w for w in app.selectbox if w.label == "View mode").set_value("Full").run(
        timeout=30
    )
    next(w for w in app.selectbox if w.label == "View mode").set_value(
        "Stacked by All"
    ).run(timeout=30)

    exclusion = next(w for w in app.multiselect if w.label == "Exclusion rule")
    restored_caption = next(
        c.value for c in app.caption if "Excluded from change detection" in c.value
    )
    assert exclusion.value == ["M_POS_ALT"]
    assert restored_caption == expected_caption
    assert not app.exception


def test_sales_filters_keep_full_range_across_reruns():
    script = '''
import streamlit as st
from utils import sidebar_filters
st.metric('Rows', len(sidebar_filters(st.session_state['df_full'])))
'''
    app = AppTest.from_string(script)
    frame = load_projection(ROOT / 'synthetic_sales_data_real_header.csv', ALWAYS_LOAD_COLUMNS)
    app.session_state['df_full'] = frame
    app.run().run()
    assert not app.exception
    assert int(app.metric[0].value) == len(frame)


def test_sales_filter_options_follow_active_dataset():
    from framework.data import load_dataset
    source = ROOT / 'synthetic_sales_data_real_header.csv'
    first = load_dataset(source, source.name, ALWAYS_LOAD_COLUMNS)
    second = load_dataset(source, source.name, ALWAYS_LOAD_COLUMNS)
    second.frame["Region"] = "New region"
    app = AppTest.from_string("""
import streamlit as st
from utils import sidebar_filters
st.metric('Rows', len(sidebar_filters(st.session_state['df_full'])))
""")
    app.session_state['dataset'] = first
    app.session_state['df_full'] = first.frame
    app.run()
    options = first.prepared["sales_filters"]
    app.run()
    assert first.prepared["sales_filters"] is options
    app.session_state['dataset'] = second
    app.session_state['df_full'] = second.frame
    app.run()
    assert second.prepared["sales_filters"][0]["Region"] == ["New region"]
    assert first.prepared["sales_filters"] is options


def test_sales_filters_with_missing_categories_and_constant_revenue():
    script = '''
import streamlit as st
from utils import sidebar_filters
st.dataframe(sidebar_filters(st.session_state['df_full']))
'''
    app = AppTest.from_string(script)
    frame = load_projection(ROOT / 'synthetic_sales_data_real_header.csv', ALWAYS_LOAD_COLUMNS).head(3).copy()
    frame.loc[0, 'Region'] = None
    frame['Revenue'] = 10.0
    app.session_state['df_full'] = frame
    app.run()
    assert not app.exception


def test_header_only_dataset_has_explanation():
    import pandas as pd
    app = AppTest.from_file(str(next((ROOT / 'pages').glob('0_*'))))
    app.session_state['df_full'] = pd.DataFrame(columns=['time', 'speed'])
    app.run()
    assert not app.exception
    assert any('no data rows' in message.value for message in app.info)


def test_3d_flight_page_controls_and_missing_field_guidance():
    page = next((ROOT / 'pages').glob('*3D_Flight_Trajectory.py'))
    sample = load_projection(
        ROOT / 'synthetic_sales_data_real_header.csv', ['% Time', *ALWAYS_LOAD_COLUMNS]
    )
    # Each AppTest owns a component registry, so reload the wrapper for this test runtime.
    sys.modules.pop('framework.trajectory_chart', None)
    app = AppTest.from_file(str(page))
    app.session_state['df_full'] = sample
    app.run(timeout=30)
    assert not app.exception
    # Controls, metrics, and Plotly share a component so playback cannot remount the chart.
    simulation = app.session_state['trajectory_3d_component']['simulation']
    assert simulation['fps'] == 5
    assert simulation['maxDistance'] == 2000
    assert simulation['showRoute1'] and simulation['showRoute2']
    assert simulation['showOcean']
    assert simulation['camera']['eye']['x'] == 1.55

    missing = AppTest.from_file(str(page))
    missing.session_state['df_full'] = sample.drop(columns=['M_POS_ALT'])
    missing.run()
    assert not missing.exception
    assert any('M_POS_ALT' in message.value for message in missing.warning)

    legacy = AppTest.from_file(str(page))
    legacy.session_state['df_full'] = sample.drop(columns=['Seconds elapsed', '% Time'])
    legacy.run()
    assert not legacy.exception
    assert any('Seconds elapsed' in message.value for message in legacy.warning)
    assert any('% Time' in message.value for message in legacy.info)
    assert 'trajectory_3d_component' not in legacy.session_state


def test_3d_flight_page_explains_insufficient_rows_after_startup():
    import pandas as pd

    page = next((ROOT / 'pages').glob('*3D_Flight_Trajectory.py'))
    sys.modules.pop('framework.trajectory_chart', None)
    app = AppTest.from_file(str(page))
    app.session_state['df_full'] = pd.DataFrame({
        'Seconds elapsed': [0, 0, 0.01], 'M_POS_LONG': [0, 34, 34],
        'M_POS_LAT': [32, 32, 32], 'M_POS_ALT': [100, 0, 100],
    })
    app.run()
    assert not app.exception
    assert any('Skipped 2 initial rows' in item.value for item in app.caption)
    assert any('At least two valid trajectory records' in item.value for item in app.info)
    assert 'trajectory_3d_component' not in app.session_state


def test_3d_flight_page_resets_for_replaced_dataset():
    page = next((ROOT / 'pages').glob('*3D_Flight_Trajectory.py'))
    sample = load_projection(
        ROOT / 'synthetic_sales_data_real_header.csv', ['% Time', *ALWAYS_LOAD_COLUMNS]
    )
    # Re-register the inline component in this independent AppTest runtime.
    sys.modules.pop('framework.trajectory_chart', None)
    app = AppTest.from_file(str(page))
    app.session_state['df_full'] = sample
    app.run(timeout=30)
    app.session_state['trajectory_3d_component']['simulation']['index'] = 20
    app.session_state['df_full'] = sample.assign(M_POS_ALT=sample['M_POS_ALT'] + 10)
    app.run(timeout=30)
    assert app.session_state['trajectory_3d_component']['simulation']['index'] == 0
