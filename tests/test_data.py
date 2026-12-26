import io
import uuid
import pandas as pd
import pytest
from framework import data
from framework.config import ALWAYS_LOAD_COLUMNS
from framework.analysis import aggregate, chronological_order, filter_range, filter_values, transitions, reduce_points

@pytest.fixture(autouse=True)
def private_root(tmp_path, monkeypatch):
    monkeypatch.setattr(data, 'ROOT', tmp_path)

def source(text, session=None):
    return data.save_source(io.BytesIO(text.encode()), session or str(uuid.uuid4()))

def test_sample_regression():
    frame = data.load_projection('synthetic_sales_data_real_header.csv', ALWAYS_LOAD_COLUMNS)
    # The fixture has five stamp lines followed by the actual % Time header.
    expected = pd.read_csv('synthetic_sales_data_real_header.csv', skiprows=5, usecols=ALWAYS_LOAD_COLUMNS)
    # The sample has padded power states. Import trims surrounding text whitespace.
    for column in expected.filter(regex='^Power_'):
        expected[column] = expected[column].str.strip()
    expected['Date'] = pd.to_datetime(expected.Date, dayfirst=True)
    expected = expected.sort_values('Date', kind='stable').reset_index(drop=True)
    pd.testing.assert_frame_equal(frame, expected)


@pytest.mark.parametrize('newline', ['\n', '\r\n', '\r'])
def test_stamped_source_matches_clean_source(newline):
    csv_text = '"%Label",Seconds,value\n"%row",2,"one\n%still data"\nlast,1,\n'
    stamp = ('% café END TIME: 19:20:54.22 before version: 1.5, extra text\n'
             '%% unknown "quotes\n%% version: 9.9\n'
             '% start time: 18:00:30.35\n%\n')
    clean = source(csv_text.replace('\n', newline))
    path, header = data.stage_source(
        io.BytesIO(('\ufeff' + stamp + csv_text).replace('\n', newline).encode('utf-8')),
        str(uuid.uuid4()),
    )
    assert header.preamble.entries == ('END TIME: 19:20:54.22', 'Elapsed time: 01:20:23.87',
                                       'version: 1.5', 'start time: 18:00:30.35')
    columns = ['%Label', 'Seconds', 'value']
    assert data.inspect_header(path) == columns
    assert data.inspect_numeric_range(path) == data.inspect_numeric_range(clean)
    for seconds_range in [None, (2, 2)]:
        expected = data.load_projection(clean, columns, seconds_range=seconds_range)
        for _ in range(2):  # The second load can use the private Parquet projection.
            active = data.load_dataset(path, 'stamped.csv', columns, True, seconds_range, header)
            assert active.header is header
            pd.testing.assert_frame_equal(active.frame, expected)
    assert expected['value'].tolist() == ['one' + newline + '%still data']


@pytest.mark.parametrize('row', ['one,2,3', '"unterminated'])
def test_stamped_validation_reports_original_line(row):
    with pytest.raises(ValueError, match='line 5'):
        source(f'% version: 1.5\r\n%\r\n"a\r\nb",c\r\n{row}\r\n')


def test_stamp_without_column_header_is_invalid():
    with pytest.raises(ValueError, match='requires one header row'):
        source('% version: 1.5\n%')


def test_report_header_and_raw_time(operational_report):
    stamp, entries = operational_report
    text = '\ufeff' + stamp + '% Time,"probe, A"\r\n00017,4\r\n00003,\r\n'
    path = source(text)
    header = data.validate_source(path)
    assert header.preamble.entries == entries
    assert header.preamble.line_count == 5
    assert path.read_bytes()[header.preamble.byte_offset:].startswith(b'% Time,')
    for parquet in (False, True, True):
        dataset = data.load_dataset(path, 'flight.csv', ['probe, A'], parquet, header=header)
        assert dataset.selected == ['% Time', 'probe, A']
        assert list(dataset.frame) == [*dataset.selected, 'Seconds elapsed']
        assert dataset.frame['% Time'].tolist() == ['00017', '00003']
        assert dataset.frame['Seconds elapsed'].tolist() == [14.0, 0.0]
        assert dataset.frame.attrs['report_time_origin'] == 3.0
        assert pd.isna(dataset.frame.iloc[1, 1])


@pytest.mark.parametrize('name', ['% Time', '%\tTime', '%  Time'])
def test_report_with_single_field_and_no_stamp(name):
    path = source(f'{name}\n08/12/2026 15:32:41.152 927\n')
    dataset = data.load_dataset(path, 'flight.csv', [])
    assert dataset.header.preamble.entries == ()
    assert list(dataset.frame) == [name, 'Seconds elapsed']
    assert dataset.frame.iloc[0, 0] == '08/12/2026 15:32:41.152 927'
    assert dataset.frame['Seconds elapsed'].isna().all()


def test_elapsed_uses_whole_file_before_interval_filter_and_rounds_once():
    path = source('%  Time,Seconds\n'
                  '36181.812211,1\n36181.811210,2\ninvalid,3\ninf,4\n,5\n'
                  + '36181.810000,0\n' * 9995 + '36181.801711,0\n')
    unfiltered = data.load_dataset(path, 'flight.csv', []).frame
    assert unfiltered['Seconds elapsed'].iloc[2:5].isna().all()
    assert data.inspect_numeric_range(path) == data.NumericRange(
        0, 0.011, 0.001, 9998, 3, origin=36181.801711
    )
    # The earliest reading is outside the interval and the last chunk is fully excluded.
    for parquet in (False, True, True):
        frame = data.load_dataset(path, 'flight.csv', [], parquet, (0.009, 0.011)).frame
        assert list(frame) == ['%  Time', 'Seconds elapsed']
        assert frame.attrs['report_time_origin'] == 36181.801711
        assert frame['Seconds elapsed'].tolist() == [0.011, 0.009]
    assert data.load_dataset(path, 'flight.csv', [], seconds_range=(6, 7)).frame.empty


def test_elapsed_preserves_same_named_source_column():
    path = source('% Time,Seconds elapsed\n1,101\n2,102\n')
    frame = data.load_dataset(path, 'flight.csv', ['Seconds elapsed']).frame
    assert list(frame) == ['% Time', 'Seconds elapsed']
    assert frame['Seconds elapsed'].tolist() == [101, 102]
    assert data.load_dataset(path, 'flight.csv', [], seconds_range=(102, 102)).frame['% Time'].tolist() == ['2']


def test_elapsed_interval_filters_without_retaining_unselected_time():
    path = source('% Time,signal\n9.91,x\n9.90,y\n9.92,z\n')
    frame = data.load_projection(path, ['signal'], seconds_range=(0.01, 0.02))
    assert frame.to_dict('list') == {'signal': ['x', 'z']}


def test_wide_report_header_is_not_a_stamp_line(monkeypatch):
    import csv

    monkeypatch.setattr(csv, 'field_size_limit', lambda: 32)
    fields = ['% Time'] + [f'signal_{i}' for i in range(100)]
    path = source('% Time range,unknown\n' + ','.join(fields) + '\n')
    assert data.inspect_header(path) == fields
    with pytest.raises(ValueError, match='line 3'):
        source('% Time range,unknown\n% Time,signal\n0001,2,3\n')
    with pytest.raises(ValueError, match='exceeds'):
        source('% ' + 'x' * 33 + '\n% Time\n')


@pytest.mark.parametrize('slot, duration', [
    ('23:59:59.999 999 - 00:00:01.000 001', '00:02'),
    ('01:00:00 - 03:01:00', '121:00'),
    ('26:00:00 - 03:01:00', None),
])
def test_partial_report_fields(slot, duration):
    stamp = '% source file: C:\\Test  Data\\run.dat\n% step 2.500 ms\n'
    header = data.inspect_source(source(stamp + f'% slot time: {slot}\n% Time\n'))
    assert header.preamble.entries[:2] == (r'Source file: C:\Test  Data\run.dat', 'Step: 2.5ms')
    durations = [entry for entry in header.preamble.entries if entry.startswith('Duration:')]
    assert durations == ([f'Duration: {duration} minutes'] if duration else [])


@pytest.mark.parametrize('stamp, expected', [
    ('% start time: 23:59:59.95\n% end time: 00:00:00.20\n', '00:00:00.25'),
    ('% start time: 08:00:00.00\n% end time: 08:00:00.00\n', '00:00:00.00'),
    ('% start time: 08:00:00.00\n', None),
    ('% start time: 99:00:00.00\n% end time: 08:00:00.00\n', None),
])
def test_stamp_elapsed_time(stamp, expected):
    header = data.inspect_source(source(stamp + 'Seconds\n0\n'))
    elapsed = [entry for entry in header.preamble.entries if entry.startswith('Elapsed time:')]
    assert elapsed == ([f'Elapsed time: {expected}'] if expected is not None else [])

def test_projection_and_add_columns():
    path = source('time,state,speed,other\n0,on,3,x\n1,off,4,y\n')
    assert list(data.load_projection(path, ['time']).columns) == ['time']
    assert list(data.load_projection(path, ['time', 'speed']).columns) == ['time', 'speed']
    assert data.load_projection(path, ['speed']).speed.tolist() == [3, 4]

def test_seconds_profile_and_inclusive_projection():
    path = source('Seconds,value\n0,a\n0.5,b\nbad,c\n1.5,d\n2,e\n')
    profile = data.inspect_numeric_range(path)
    assert (profile.minimum, profile.maximum, profile.step) == (0, 2, 0.5)
    assert (profile.valid_rows, profile.invalid_rows) == (4, 1)
    frame = data.load_projection(path, ['Seconds', 'value'], seconds_range=(0.5, 1.5))
    # Filtering coerces a temporary comparison series while preserving source dtype.
    assert frame.Seconds.tolist() == ['0.5', '1.5']
    assert frame.value.tolist() == ['b', 'd']

def test_seconds_filter_works_when_seconds_is_not_selected():
    path = source('Seconds,value\n0,a\n1,b\n2,c\n')
    frame = data.load_projection(path, ['value'], seconds_range=(1, 2))
    assert list(frame) == ['value']
    assert frame.value.tolist() == ['b', 'c']

def test_seconds_profile_requires_a_numeric_value():
    path = source('Seconds,value\ninvalid,a\n,b\n')
    with pytest.raises(ValueError, match='no numeric values'):
        data.inspect_numeric_range(path)

def test_isolation_and_cleanup():
    a = source('time,x\n0,1\n')
    b = source('time,x\n0,2\n')
    assert a.parent != b.parent
    assert data.load_dataset(a, 'same.csv', ['x']).frame.x.iloc[0] == 1
    assert data.load_dataset(b, 'same.csv', ['x']).frame.x.iloc[0] == 2
    data.cleanup(now=a.parent.stat().st_mtime + data.TTL_SECONDS + 2)
    assert not a.exists() and not b.exists()

@pytest.mark.parametrize('text', ['', 'a,a\n1,2\n', 'a,\n1,2\n'])
def test_bad_headers(text):
    with pytest.raises(ValueError): source(text)

def test_invalid_uuid():
    with pytest.raises(ValueError): source('a\n1', '../escape')

def test_limits(monkeypatch):
    monkeypatch.setattr(data, 'MAX_FRAME_MB', 0)
    with pytest.raises(ValueError, match='fewer columns'):
        data.load_projection(source('a\n1'), ['a'])
    monkeypatch.setattr(data, 'MAX_UPLOAD_MB', 0)
    with pytest.raises(ValueError, match='Upload exceeds'):
        source('a\n1')

def test_parquet_equivalence_and_fallback(monkeypatch):
    path = source('time,state,speed\n2,on,1.5\n1,,\n0,off,3\n')
    expected = data.load_projection(path, ['time', 'state', 'speed'])
    pd.testing.assert_frame_equal(expected, data.load_projection(path, list(expected), True))
    pd.testing.assert_frame_equal(expected, data.load_projection(path, list(expected), True))
    for cache in path.parent.glob('*.parquet'): cache.write_bytes(b'broken')
    pd.testing.assert_frame_equal(expected, data.load_projection(path, list(expected), True))


def test_projection_cleans_only_text_and_preserves_source(tmp_path):
    raw = ' state ,number,other\n" OFF ",1,"IN WINDOW"\n"\tON\t",2,"   "\n,3," NA "\n'
    path = source(raw)
    header = data.inspect_source(path)
    for parquet in (False, True, True):
        frame = data.load_dataset(path, 'states.csv', header.columns, parquet).frame
        assert list(frame) == [' state ', 'number', 'other']
        assert frame[' state '].iloc[:2].tolist() == ['OFF', 'ON']
        assert pd.isna(frame[' state '].iloc[2])
        assert frame['other'].iloc[0] == 'IN WINDOW'
        assert pd.isna(frame['other'].iloc[1])
        assert frame['other'].iloc[2] == 'NA'
        assert frame['number'].tolist() == [1, 2, 3]
    assert path.read_text() == raw
    mixed = pd.Series([42, ' OFF ', '   ', None], dtype=object)
    result = data.trim_text_values(mixed)
    assert result.iloc[:2].tolist() == [42, 'OFF']
    assert result.iloc[2:].isna().all()


def test_report_time_reuse_preserves_precision_and_filtered_order():
    path = source('% Time,signal\n1.0004,x\n1.0001,y\n1.0001,z\ninvalid,w\n')
    dataset = data.load_dataset(path, 'time.csv', ['signal'])
    frame = dataset.frame
    times, sorted_times = data.report_time_views(dataset, frame, frame, '% Time')
    assert sorted_times.index.tolist() == [1, 2, 0]
    assert times.iloc[0] == 1.0004
    assert pd.isna(times.iloc[3])
    assert data.report_time_views(dataset, frame, frame, '% Time')[1] is sorted_times
    subset = frame.loc[[0, 2, 3]]
    selected, ordered = data.report_time_views(dataset, frame, subset, '% Time')
    assert selected.index.tolist() == [0, 2, 3]
    assert ordered.index.tolist() == [2, 0]
    replacement = data.load_dataset(path, 'time.csv', ['signal'])
    assert not replacement.prepared
    assert data.report_time_views(replacement, replacement.frame, replacement.frame, '% Time')[1] is not sorted_times

def test_operations():
    frame = pd.DataFrame({'time': [0,1,2,3], 'state': ['a','a','b','b'], 'v':[1,2,3,4]})
    assert filter_range(frame, 'v', 2, 3).v.tolist() == [2,3]
    assert filter_values(frame, 'state', ['a']).v.tolist() == [1,2]
    assert aggregate(frame, ['state'], 'v', 'sum').v.tolist() == [3,7]
    assert transitions(frame, ['state']).time.tolist() == [0,2]
    assert reduce_points(frame, 2).time.tolist() == [0,3]
    nulls = pd.DataFrame({'a':[None,None,1,1]})
    assert transitions(nulls, ['a']).index.tolist() == [0,2]


def test_chronological_order_is_stable_and_supports_seconds_tiebreaking():
    frame = pd.DataFrame(
        {
            'Date': ['02/01/2024', '01/01/2024', '01/01/2024'],
            'Seconds': [2.0, 1.0, 0.5],
            'value': ['later', 'second', 'first'],
        },
        index=[20, 10, 5],
    )
    ordered = chronological_order(frame, 'Date', secondary='Seconds')
    assert ordered.value.tolist() == ['first', 'second', 'later']
    assert ordered.index.tolist() == [5, 10, 20]
    assert chronological_order(frame, 'Seconds', numeric=True).Seconds.tolist() == [0.5, 1.0, 2.0]

@pytest.mark.parametrize('text', ['a,b\n1,2,3\n', 'a,b\n1\n', 'a,b\n"unclosed,2\n'])
def test_malformed_rows(text):
    import csv
    with pytest.raises((ValueError, csv.Error)):
        source(text)
