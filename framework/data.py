"""Private source storage and bounded, projected pandas ingestion."""
from dataclasses import dataclass, field
import csv
import hashlib
import json
from pathlib import Path
import shutil
import threading
import time
import uuid
import numpy as np
import pandas as pd
import psutil
import pyarrow.compute as pc
from framework.config import ELAPSED_COLUMN, ROOT, MAX_UPLOAD_MB, MAX_FRAME_MB, TTL_SECONDS, MAX_PROCESS_MB
from utils import CSVPreamble, REPORT_TIME_COLUMN, parse_csv_preamble

INGEST_LOCK = threading.Lock()

@dataclass(frozen=True)
class CSVHeader:
    columns: tuple[str, ...]
    preamble: CSVPreamble

    @property
    def report_time(self) -> str | None:
        first = self.columns[0]
        return first if REPORT_TIME_COLUMN.fullmatch(first) else None

    @property
    def interval_column(self) -> str | None:
        # Only legacy files without an elapsed timeline use the old Seconds field.
        if self.report_time or ELAPSED_COLUMN in self.columns:
            return ELAPSED_COLUMN
        return 'Seconds' if 'Seconds' in self.columns else None

    def with_report_time(self, columns):
        # A supplied elapsed field takes precedence over deriving a same-named field.
        columns = list(columns)
        if ELAPSED_COLUMN in self.columns and ELAPSED_COLUMN not in columns:
            columns.append(ELAPSED_COLUMN)
        first = self.report_time
        return [first, *columns] if first is not None and first not in columns else columns


@dataclass
class Dataset:
    source: Path
    name: str
    available: list[str]
    selected: list[str]
    frame: pd.DataFrame
    version: str
    seconds_range: tuple[float, float] | None = None
    header: CSVHeader | None = None
    # A new projection owns a new cache. Nothing here is shared between sessions.
    prepared: dict = field(default_factory=dict, repr=False, compare=False)


def prepared_result(dataset, frame, key, build, *, retain=lambda result: True):
    """Reuse a bounded derived result only for the active projection."""
    if not isinstance(dataset, Dataset) or dataset.frame is not frame:
        return build()
    if key in dataset.prepared:
        return dataset.prepared[key]
    result = build()
    if (retain(result)
            and psutil.Process().memory_info().rss < MAX_PROCESS_MB * 1024**2):
        dataset.prepared[key] = result
    return result


@dataclass(frozen=True)
class NumericRange:
    minimum: float
    maximum: float
    step: float
    valid_rows: int
    invalid_rows: int
    origin: float | None = None


def session_directory(session_id):
    # Only server-generated UUIDs may become directory components.
    uuid.UUID(session_id)
    directory = ROOT / session_id
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory.touch()
    return directory


def cleanup(now=None):
    now = time.time() if now is None else now
    if ROOT.exists():
        for directory in ROOT.iterdir():
            if directory.is_dir() and directory.name != '.client-uploads' and now - directory.stat().st_mtime > TTL_SECONDS:
                shutil.rmtree(directory, ignore_errors=True)


def save_source(stream, session_id):
    path, _ = stage_source(stream, session_id)
    return path


def stage_source(stream, session_id):
    """Retain and validate a private source, returning its path and parsed header."""
    directory = session_directory(session_id)
    path = directory / f'{uuid.uuid4().hex}.csv'
    size = 0
    try:
        stream.seek(0)
        with path.open('wb') as output:
            while block := stream.read(1024 * 1024):
                # Cooperatively stop ingestion when an administrator ends this session.
                from framework.admin_runtime import check_cancelled
                check_cancelled()
                size += len(block)
                if size > MAX_UPLOAD_MB * 1024**2:
                    raise ValueError(f'Upload exceeds {MAX_UPLOAD_MB} MB. Reduce the source size.')
                output.write(block)
        return path, validate_source(path)
    except Exception:
        path.unlink(missing_ok=True)
        raise


def validate_source(path):
    return inspect_source(path, validate_rows=True)


def inspect_source(path, *, validate_rows=False):
    with Path(path).open(encoding='utf-8', newline='') as source:
        preamble = parse_csv_preamble(source)
        reader = csv.reader(source, strict=True)
        try:
            columns = next(reader, [])
            if not columns or any(not name.strip() for name in columns):
                raise ValueError('CSV requires one header row with nonempty field names.')
            if len(set(columns)) != len(columns):
                raise ValueError('Duplicate CSV field names are ambiguous. Rename them before uploading.')
            # Validate full rows once per staged source; usecols can mask extra fields.
            if validate_rows:
                width = len(columns)
                for row in reader:
                    if row and len(row) != width:
                        line = preamble.line_count + reader.line_num
                        raise ValueError(f'CSV row ending at line {line} has {len(row)} fields; expected {width}.')
        except csv.Error as error:
            line = preamble.line_count + reader.line_num
            raise ValueError(f'CSV parsing error at line {line}: {error}') from error
    return CSVHeader(tuple(columns), preamble)


def inspect_header(path):
    return list(inspect_source(path).columns)


def _read_csv_chunks(path, header, **options):
    with Path(path).open('rb') as source:
        if header.preamble.byte_offset:
            source.seek(header.preamble.byte_offset)
        with pd.read_csv(source, **options) as chunks:
            yield from chunks


def trim_text_values(series):
    """Strip text cells, preserving nonstrings and the reader's existing nulls."""
    if isinstance(series.dtype, pd.StringDtype):
        if series.dtype.storage == "pyarrow":
            # CSV text normally uses Arrow. Stay in its buffers to avoid constructing
            # multiple pandas masks and Series for every column in every chunk.
            original = series.array.__arrow_array__()
            trimmed = pc.utf8_trim_whitespace(original)
            blanks = pc.equal(trimmed, "")
            if pc.any(blanks).as_py():
                cleaned = pc.if_else(blanks, None, trimmed)
            elif original.equals(trimmed):
                return series
            else:
                cleaned = trimmed
            return pd.Series(cleaned, index=series.index, name=series.name,
                             dtype=series.dtype)
        trimmed = series.str.strip()
        return trimmed.mask(trimmed.eq('').fillna(False))
    if pd.api.types.is_object_dtype(series.dtype):
        # Mixed object columns can contain numbers as well as strings.
        return series.map(lambda value: (value.strip() or np.nan)
                          if isinstance(value, str) else value)
    return series


def numeric_elapsed_seconds(series):
    # Parse clean report strings in Arrow, falling back to per-value coercion for bad rows.
    try:
        values = series.astype('float64[pyarrow]').astype('float64')
    except (ValueError, TypeError, OverflowError):
        values = pd.to_numeric(series, errors='coerce').astype('float64')
    finite = np.isfinite(values.to_numpy())
    return values if finite.all() else values.where(finite)


def report_time_views(dataset, frame, filtered, column):
    """Reuse the original-precision clock and its stable chronological order."""
    def build():
        times = numeric_elapsed_seconds(frame[column])
        return times, times.dropna().sort_values(kind="stable")

    # The two series (including the sorted row index) may be large. Keep at most
    # 16 MiB of timestamp data per projection; very large views remain on demand.
    if (not isinstance(dataset, Dataset) or dataset.frame is not frame
            or len(frame) * 32 > 16 * 1024**2):
        times = numeric_elapsed_seconds(filtered[column])
        return times, times.dropna().sort_values(kind="stable")
    times, ordered = prepared_result(dataset, frame, ("report_time", column), build)
    if filtered.index.equals(frame.index):
        return times, ordered
    # Subset by source-row identity so filtered views keep ties in source order.
    return times.loc[filtered.index], ordered.loc[ordered.index.isin(filtered.index)]


def rounded_milliseconds(later, earlier):
    # Allow for binary subtraction error at exact half-millisecond boundaries.
    error_ms = (abs(later) + abs(earlier)) * np.finfo(float).eps * 1000
    return np.floor((later - earlier) * 1000 + error_ms + 0.5)


def inspect_report_time_origin(path, column, header=None):
    """Find the earliest reading even when the loaded projection has a row interval."""
    header = header or inspect_source(path)
    origin = None
    for chunk in _read_csv_chunks(path, header, usecols=[column], dtype=str, chunksize=100000):
        minimum = numeric_elapsed_seconds(chunk[column]).min()
        if pd.notna(minimum) and (origin is None or minimum < origin):
            origin = float(minimum)
    return origin


def inspect_numeric_range(path, column=None, header=None):
    """Scan one field only so the upload form can offer a bounded range slider."""
    header = header or inspect_source(path)
    column = column or header.interval_column
    if column is None:
        raise ValueError('No time field available for interval selection.')
    derived = column == ELAPSED_COLUMN and column not in header.columns
    source = header.report_time if derived else column
    if source is None:
        raise ValueError('Seconds elapsed requires a % Time column or a supplied elapsed field.')
    minimum = maximum = previous = min_step = None
    valid_rows = invalid_rows = 0
    # Parse clean numeric columns directly without allocating the raw timestamp strings.
    for chunk in _read_csv_chunks(path, header, usecols=[source], chunksize=100000,
                                  float_precision='round_trip' if derived else None):
        # Pandas may infer True/False for an entire chunk of invalid timestamp strings.
        if derived and pd.api.types.is_bool_dtype(chunk[source]):
            invalid_rows += len(chunk)
            continue
        values = numeric_elapsed_seconds(chunk[source])
        valid = values.dropna()
        valid_rows += len(valid)
        invalid_rows += int(values.isna().sum())
        if valid.empty:
            continue
        minimum = float(valid.min()) if minimum is None else min(minimum, float(valid.min()))
        maximum = float(valid.max()) if maximum is None else max(maximum, float(valid.max()))
        if column == ELAPSED_COLUMN:
            # Elapsed values have a fixed millisecond resolution, even with irregular samples.
            continue
        # Derive a useful step from observed values without retaining the full column.
        unique = valid.drop_duplicates().sort_values()
        differences = unique.diff().dropna()
        if previous is not None:
            differences = pd.concat([differences, pd.Series([abs(float(unique.iloc[0]) - previous)])])
        positive = differences[differences > 0]
        if not positive.empty:
            candidate = float(positive.min())
            min_step = candidate if min_step is None else min(min_step, candidate)
        previous = float(unique.iloc[-1])
    if minimum is None:
        raise ValueError(f'{column} has no numeric values available for interval selection.')
    if derived:
        end = float(rounded_milliseconds(maximum, minimum)) / 1000
        return NumericRange(0.0, end, 0.001, valid_rows, invalid_rows, origin=minimum)
    if column == ELAPSED_COLUMN:
        return NumericRange(minimum, maximum, 0.001, valid_rows, invalid_rows)
    span = maximum - minimum
    return NumericRange(minimum, maximum, min_step or max(span / 100, 0.01), valid_rows, invalid_rows)


def normalize(frame):
    # Preserve the legacy sales transformation only for the sales schema.
    if {'Date', 'Revenue', 'Region', 'Category'}.issubset(frame.columns):
        frame['Date'] = pd.to_datetime(frame['Date'], dayfirst=True)
        date = frame['Date'].dt
        for name, values in {'Year': date.year, 'MonthNum': date.month,
                             'Month': date.strftime('%b'),
                             'Quarter': date.quarter.map(lambda q: f'Q{q}' if pd.notna(q) else None)}.items():
            if name not in frame:
                frame[name] = values
        # Stable sorting preserves CSV row order for records sharing a date.
        frame = frame.sort_values('Date', kind='stable').reset_index(drop=True)
    return frame


def load_projection(path, selected, parquet=False, seconds_range=None, header=None, report_time_origin=None):
    header = header or inspect_source(path)
    available = header.columns
    selected = [name for name in available if name in selected]
    if not selected:
        raise ValueError('Select at least one available column.')
    time_column = header.report_time
    interval_column = header.interval_column if seconds_range is not None else None
    if seconds_range is not None and interval_column is None:
        raise ValueError('No time field available for interval selection.')
    derive_elapsed = time_column in selected and ELAPSED_COLUMN not in available
    # Never reuse a projection filtered against a different clock.
    # Version the private cache when ingestion semantics change.
    projection = [2, selected, interval_column, seconds_range, derive_elapsed]
    key = hashlib.sha256(json.dumps(projection).encode()).hexdigest()[:24]
    cache = Path(path).with_suffix(f'.{key}.parquet')
    with INGEST_LOCK:
        # Admission includes native upload buffers and other sessions already in this process.
        if psutil.Process().memory_info().rss + 3 * MAX_FRAME_MB * 1024**2 > MAX_PROCESS_MB * 1024**2:
            raise ValueError('Server memory budget is busy. Clear unused datasets or retry later.')
        if parquet and cache.exists():
            try:
                return pd.read_parquet(cache)
            except Exception:
                cache.unlink(missing_ok=True)
        chunks, memory = [], 0
        read_columns = list(selected)
        filter_derived = interval_column == ELAPSED_COLUMN and ELAPSED_COLUMN not in available
        filter_source = time_column if filter_derived else interval_column
        temporary_filter = filter_source and filter_source not in read_columns
        if temporary_filter:
            read_columns.append(filter_source)
        # The form and batch exports supply the file-wide zero. Direct callers
        # need it before any rows can be discarded from the first chunk.
        if filter_derived and report_time_origin is None:
            report_time_origin = inspect_report_time_origin(path, time_column, header)
        origin = report_time_origin if report_time_origin is not None else np.nan
        # Preserve the original elapsed-seconds reading for source-row details and exports.
        dtype = {time_column: str} if time_column in read_columns else None
        # Keep each parser chunk near 100,000 cells even for very wide selections.
        for chunk in _read_csv_chunks(path, header, usecols=read_columns, dtype=dtype,
                                      chunksize=max(1, min(10000, 100000 // len(read_columns)))):
            from framework.admin_runtime import check_cancelled
            check_cancelled()  # Native reads finish before cancellation can be observed.
            if filter_derived:
                readings = numeric_elapsed_seconds(chunk[time_column]).to_numpy()
                elapsed = rounded_milliseconds(readings, origin) / 1000
                if derive_elapsed:
                    chunk[ELAPSED_COLUMN] = elapsed
                chunk = chunk.loc[(elapsed >= seconds_range[0]) & (elapsed <= seconds_range[1])]
            elif interval_column:
                seconds = numeric_elapsed_seconds(chunk[interval_column])
                chunk = chunk.loc[seconds.between(*seconds_range, inclusive='both')]
            elif derive_elapsed:
                # Unfiltered imports only need one pass, even without a slider profile.
                chunk[ELAPSED_COLUMN] = numeric_elapsed_seconds(chunk[time_column])
                origin = np.fmin(origin, chunk[ELAPSED_COLUMN].min())
            if temporary_filter:
                del chunk[filter_source]
            # Clean only retained text columns, once per projected chunk.
            for column, dtype in chunk.dtypes.items():
                if isinstance(dtype, pd.StringDtype) or pd.api.types.is_object_dtype(dtype):
                    original = chunk[column]
                    cleaned = trim_text_values(original)
                    if cleaned is not original:
                        chunk[column] = cleaned
            memory += int(chunk.memory_usage(deep=True).sum())
            if psutil.Process().memory_info().rss + 2 * memory > MAX_PROCESS_MB * 1024**2:
                raise ValueError('Server memory budget reached. Select fewer columns or retry later.')
            if memory > MAX_FRAME_MB * 1024**2:
                raise ValueError(f'Selected data exceeds {MAX_FRAME_MB} MB. Select fewer columns.')
            chunks.append(chunk)
        frame = pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=selected)
        if derive_elapsed:
            # Reuse the origin in the stacked table without rescanning the private CSV.
            frame.attrs['report_time_origin'] = float(origin) if pd.notna(origin) else None
            if pd.isna(origin):
                frame[ELAPSED_COLUMN] = np.nan
            elif not filter_derived:
                frame[ELAPSED_COLUMN] = rounded_milliseconds(frame[ELAPSED_COLUMN].to_numpy(), origin) / 1000
        frame = normalize(frame)
        if int(frame.memory_usage(deep=True).sum()) > MAX_FRAME_MB * 1024**2:
            raise ValueError('Normalized data exceeds the working-set limit. Select fewer columns.')
        if parquet:
            try:
                frame.to_parquet(cache, index=False)
            except Exception:
                cache.unlink(missing_ok=True)
        return frame


def load_dataset(path, name, selected, parquet=False, seconds_range=None, header=None, report_time_origin=None):
    header = header or inspect_source(path)
    selected = header.with_report_time(selected)
    frame = load_projection(path, selected, parquet, seconds_range, header, report_time_origin)
    return Dataset(Path(path), name, list(header.columns), list(selected), frame,
                   uuid.uuid4().hex, seconds_range, header)
