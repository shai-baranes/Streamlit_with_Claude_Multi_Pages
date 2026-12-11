"""Private source storage and bounded, projected pandas ingestion."""
from dataclasses import dataclass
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
from framework.config import ROOT, MAX_UPLOAD_MB, MAX_FRAME_MB, TTL_SECONDS, MAX_PROCESS_MB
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

    def with_report_time(self, columns):
        # Operational reports always carry their original time field in the applied dataset.
        first = self.report_time
        return [first, *columns] if first is not None and first not in columns else list(columns)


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


@dataclass(frozen=True)
class NumericRange:
    minimum: float
    maximum: float
    step: float
    valid_rows: int
    invalid_rows: int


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


def numeric_elapsed_seconds(series):
    values = pd.to_numeric(series, errors='coerce').astype('float64')
    return values.where(np.isfinite(values))


def inspect_report_time_origin(path, column, header=None):
    """Find the earliest reading even when the loaded projection has a row interval."""
    header = header or inspect_source(path)
    origin = None
    for chunk in _read_csv_chunks(path, header, usecols=[column], dtype=str, chunksize=100000):
        minimum = numeric_elapsed_seconds(chunk[column]).min()
        if pd.notna(minimum) and (origin is None or minimum < origin):
            origin = float(minimum)
    return origin


def inspect_numeric_range(path, column='Seconds', header=None):
    """Scan one field only so the upload form can offer a bounded range slider."""
    header = header or inspect_source(path)
    minimum = maximum = previous = min_step = None
    valid_rows = invalid_rows = 0
    for chunk in _read_csv_chunks(path, header, usecols=[column], chunksize=100000):
        values = pd.to_numeric(chunk[column], errors='coerce')
        valid = values.dropna()
        valid_rows += len(valid)
        invalid_rows += int(values.isna().sum())
        if valid.empty:
            continue
        minimum = float(valid.min()) if minimum is None else min(minimum, float(valid.min()))
        maximum = float(valid.max()) if maximum is None else max(maximum, float(valid.max()))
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


def load_projection(path, selected, parquet=False, seconds_range=None, header=None):
    header = header or inspect_source(path)
    available = header.columns
    selected = [name for name in available if name in selected]
    if not selected:
        raise ValueError('Select at least one available column.')
    # Include the requested interval so Parquet projections never cross time selections.
    key = hashlib.sha256(json.dumps([selected, seconds_range]).encode()).hexdigest()[:24]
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
        # Keep each parser chunk near 100,000 cells even for very wide selections.
        read_columns = selected if seconds_range is None or 'Seconds' in selected else selected + ['Seconds']
        # Preserve the original elapsed-seconds reading for source-row details and exports.
        time_column = header.report_time
        dtype = {time_column: str} if time_column in read_columns else None
        for chunk in _read_csv_chunks(path, header, usecols=read_columns, dtype=dtype,
                                      chunksize=max(1, min(10000, 100000 // len(read_columns)))):
            from framework.admin_runtime import check_cancelled
            check_cancelled()  # Native reads finish before cancellation can be observed.
            if seconds_range is not None:
                seconds = pd.to_numeric(chunk['Seconds'], errors='coerce')
                chunk = chunk.loc[seconds.between(*seconds_range, inclusive='both'), selected]
            memory += int(chunk.memory_usage(deep=True).sum())
            if psutil.Process().memory_info().rss + 2 * memory > MAX_PROCESS_MB * 1024**2:
                raise ValueError('Server memory budget reached. Select fewer columns or retry later.')
            if memory > MAX_FRAME_MB * 1024**2:
                raise ValueError(f'Selected data exceeds {MAX_FRAME_MB} MB. Select fewer columns.')
            chunks.append(chunk)
        frame = normalize(pd.concat(chunks, ignore_index=True) if chunks else pd.DataFrame(columns=selected))
        if int(frame.memory_usage(deep=True).sum()) > MAX_FRAME_MB * 1024**2:
            raise ValueError('Normalized data exceeds the working-set limit. Select fewer columns.')
        if parquet:
            try:
                frame.to_parquet(cache, index=False)
            except Exception:
                cache.unlink(missing_ok=True)
        return frame


def load_dataset(path, name, selected, parquet=False, seconds_range=None, header=None):
    header = header or inspect_source(path)
    selected = header.with_report_time(selected)
    frame = load_projection(path, selected, parquet, seconds_range, header)
    return Dataset(Path(path), name, list(header.columns), list(selected), frame,
                   uuid.uuid4().hex, seconds_range, header)
