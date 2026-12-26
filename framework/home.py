"""Shared upload page for both historical entry points."""
from pathlib import Path
import os
import shutil
import uuid
import streamlit as st
from framework.config import ALWAYS_LOAD_COLUMNS, ELAPSED_COLUMN, MAX_UPLOAD_MB
from framework.data import (cleanup, stage_source, inspect_source, inspect_numeric_range,
                            load_dataset, session_directory)
from framework.state import reset_controls
from framework.cli import startup_csv_options, StartupCSVOptions, validate_csv_path
from utils import application_version

DASHBOARD_TITLE = 'Flight-story Dashboard'


def render():
    # Register the home page as well as pages using the shared UI wrapper.
    from framework.admin_runtime import activity, check_cancelled
    activity('Load CSV')
    st.set_page_config(page_title=DASHBOARD_TITLE, layout='wide')
    st.markdown(
        '''
        <style>
        /* Make the entire native Streamlit uploader an obvious file drop target. */
        [data-testid="stFileUploaderDropzone"] {
            min-height: 9rem;
            border: 2px dashed #3b82f6;
            border-radius: 0.85rem;
            background: linear-gradient(135deg, #eff6ff 0%, #f8fafc 100%);
            padding: 1.5rem;
            transition: border-color 120ms ease, background-color 120ms ease;
        }
        [data-testid="stFileUploaderDropzone"]:hover {
            border-color: #1d4ed8;
            background: #dbeafe;
        }
        [data-testid="stFileUploaderDropzone"]::before {
            content: "⬇  DROP CSV FILE HERE";
            color: #1d4ed8;
            font-size: 1.05rem;
            font-weight: 700;
            letter-spacing: 0.02em;
        }
        [data-testid="stFileUploader"] > label p {
            font-size: 1rem;
            font-weight: 650;
        }
        </style>
        ''',
        unsafe_allow_html=True,
    )
    with st.container(horizontal=True, wrap=True, vertical_alignment='center'):
        st.title(DASHBOARD_TITLE, width='content')
        st.caption(f'(version: {application_version()})', width='content')
    cleanup()
    if 'session_id' not in st.session_state:
        st.session_state.session_id = str(uuid.uuid4())
    session_directory(st.session_state.session_id)
    # Keep the optional sample action on the same row as the clear action.
    clear_col, _, sample_col = st.columns([1.2, 3, 1.4])
    clear_clicked = clear_col.button('Clear dataset', width='stretch')
    sample_clicked = False
    if os.environ.get('DASHBOARD_SAMPLE') == '1':
        sample_clicked = sample_col.button('Load sample data', width='stretch')

    if clear_clicked:
        private_id = st.session_state.session_id
        cli_options = st.session_state.get('home:cli-options')
        shutil.rmtree(session_directory(private_id), ignore_errors=True)
        st.session_state.clear()
        # Keep the directory identity registered with client session cleanup.
        st.session_state.session_id = private_id
        # Retain the launch policy even if the original startup file has since moved.
        if cli_options is not None:
            st.session_state['home:cli-options'] = cli_options
        # Clear must leave an empty session even when the server has a startup file.
        st.session_state['cli_initialized'] = True
        st.rerun()
    from framework import client_upload
    if client_upload.TOKEN_PARAM in st.query_params:
        tokens = st.query_params.get_all(client_upload.TOKEN_PARAM)
        st.session_state['cli_initialized'] = True
        try:
            if st.session_state.get('dataset'):
                raise ValueError('Open the launch link in a new browser tab.')
            store = client_upload.staging
            from streamlit.runtime.scriptrunner import get_script_run_ctx

            runtime_id = get_script_run_ctx().session_id
            claimed = None
            if store and len(tokens) == 1:
                claimed = store.claim(tokens[0], st.session_state.session_id, runtime_id, include_header=True)
            check_cancelled()
            if claimed is None:
                raise ValueError('This launch link is invalid, expired, or already used. Run client_load_csv again.')
            path, name, parquet, header = claimed
            st.session_state.pop('client_upload_error', None)
            st.session_state.update(pending_source=path, pending_name=name,
                                    pending_header=(path, header), cli_auto_apply_source=path)
            st.session_state['home:parquet'] = parquet
            st.session_state['home:parquet-widget'] = parquet
        except (ValueError, OSError) as error:
            st.session_state['client_upload_error'] = str(error) if isinstance(error, ValueError) else 'Unable to claim the uploaded CSV. Try opening the link again.'
        finally:
            del st.query_params[client_upload.TOKEN_PARAM]
    if st.session_state.get('client_upload_error'):
        st.warning(st.session_state['client_upload_error'])
    if 'home:cli-options' not in st.session_state:
        try:
            # A missing startup file should not discard options for later uploads.
            st.session_state['home:cli-options'] = startup_csv_options(validate_path=False)
        except ValueError as error:
            st.session_state['home:cli-options'] = StartupCSVOptions(None)
            st.session_state['cli_error'] = f'Startup CSV could not be loaded: {error}'
    # Keep using the private copy if the original startup file later disappears.
    cli_options = st.session_state['home:cli-options']
    # Saved preference survives widget cleanup when navigating to another page.
    st.session_state.setdefault('home:parquet', cli_options.parquet)
    # Stage once, through the same validator/private storage used by browser uploads.
    if not st.session_state.get('cli_initialized'):
        st.session_state['cli_initialized'] = True
        if not st.session_state.get('dataset') and not st.session_state.get('pending_source'):
            try:
                cli_path = cli_options.path
                if cli_path is not None:
                    cli_path = validate_csv_path(cli_path)
                    with cli_path.open('rb') as source:
                        path, header = stage_source(source, st.session_state.session_id)
                    st.session_state.update(pending_source=path, pending_name=cli_path.name,
                                            pending_header=(path, header))
                    # Only this private copy inherits the startup file's host destination.
                    st.session_state['home:export-origin'] = (path, cli_path, cli_options.export_parent)
                    if cli_options.export_pages_html:
                        st.session_state['home:batch-source'] = path
                    if cli_options.auto_apply:
                        st.session_state['cli_auto_apply_source'] = path
                    if cli_options.load_all:
                        # This application argument is reserved for an explicit local
                        # Streamlit CLI launch and never enabled by the server wrapper.
                        candidate = load_dataset(path, cli_path.name, header.columns,
                                                 st.session_state['home:parquet'], None, header)
                        check_cancelled()
                        reset_controls()
                        st.session_state.update(
                            dataset=candidate,
                            df_full=candidate.frame,
                            pending_source=None,
                            pending_header=None,
                            cli_load_all_active=True,
                        )
            except Exception as error:
                st.session_state['cli_error'] = f'Startup CSV could not be loaded: {error}'
    if st.session_state.get('cli_error'):
        st.warning(st.session_state['cli_error'])
    # Streamlit's native drop zone accepts both an OS drag-and-drop and the
    # adjacent Upload button, and feeds both paths through the same validator.
    uploaded = st.file_uploader(
        'Drag and drop a CSV file here, or select it with Upload',
        type=['csv'],
        max_upload_size=MAX_UPLOAD_MB,
        help='Drag one .csv file from Finder or File Explorer onto this area, '
             'or click Upload to browse for it.',
    )
    upload_failed = False
    if uploaded is not None and uploaded.file_id != st.session_state.get('upload_id'):
        try:
            path, header = stage_source(uploaded, st.session_state.session_id)
            old_pending = st.session_state.get('pending_source')
            active = st.session_state.get('dataset')
            if old_pending and (active is None or old_pending != active.source):
                Path(old_pending).unlink(missing_ok=True)
            st.session_state.update(pending_source=path, pending_name=uploaded.name,
                                    pending_header=(path, header),
                                    upload_id=uploaded.file_id, cli_load_all_active=False)
            st.session_state.pop('home:export-origin', None)
        except Exception as error:
            upload_failed = True
            st.error(f'Upload failed: {error}')
    if sample_clicked:
        sample = Path('synthetic_sales_data_real_header.csv').absolute()
        with sample.open('rb') as source:
            path, header = stage_source(source, st.session_state.session_id)
        st.session_state['home:export-origin'] = (path, sample, None)
        st.session_state.update(pending_source=path, pending_header=(path, header))
        st.session_state.pending_name = 'synthetic_sales_data_real_header.csv'
        st.session_state.cli_load_all_active = False
    if pending_name := st.session_state.get('pending_name'):
        # Plain text keeps unusual filenames from being interpreted as Markdown.
        with st.container(border=True):
            st.markdown('**📄 Selected CSV file**')
            st.text(pending_name)
    active = st.session_state.get('dataset')
    path = st.session_state.get('pending_source') or (active.source if active else None)
    if path and not Path(path).is_file():
        st.warning('The retained source expired. Upload the CSV again to change columns.')
        st.session_state.pop('pending_source', None)
        st.session_state.pop('pending_header', None)
        path = None
    # An automatically loaded CLI source needs no projection form; later uploads do.
    show_projection = path and not (
        st.session_state.get('cli_load_all_active')
        and active is not None and active.source == path
    )
    if show_projection:
        # Bind the cached header to its source so a pending replacement stays private
        # and cannot change the active dataset's metadata before a successful parse.
        cached_path, header = st.session_state.get('pending_header') or (None, None)
        if cached_path != path or header is None:
            header = getattr(active, 'header', None) if active and active.source == path else None
            header = header or inspect_source(path)
            st.session_state['pending_header'] = (path, header)
        available = header.columns
        if cli_options.all_columns:
            fixed = available
            options = []
            st.caption(f'Always loaded: all {len(available)} columns')
        else:
            fixed = header.with_report_time([c for c in ALWAYS_LOAD_COLUMNS if c in available])
            st.caption('Always loaded: ' + (', '.join(fixed) or '(none present)'))
            missing = [c for c in ALWAYS_LOAD_COLUMNS if c not in available]
            if missing:
                st.caption('Fixed fields absent from this file: ' + ', '.join(missing))
            options = [c for c in available if c not in fixed]
        defaults = [c for c in (active.selected if active and active.source == path else []) if c in options]
        seconds_profile = None
        seconds_error = None
        interval_column = header.interval_column
        if interval_column:
            profile_key = f'home:time-profile:{interval_column}:{path}'
            if profile_key not in st.session_state:
                try:
                    st.session_state[profile_key] = inspect_numeric_range(path, header=header)
                except Exception as error:
                    st.session_state[profile_key] = error
            profile_result = st.session_state[profile_key]
            if isinstance(profile_result, Exception):
                seconds_error = str(profile_result)
            else:
                seconds_profile = profile_result
        with st.form(f'columns:{path.stem}'):
            seconds_range = None
            if seconds_profile and seconds_profile.minimum < seconds_profile.maximum:
                applied_range = (active.seconds_range if active and active.source == path
                                 and active.seconds_range else
                                 (seconds_profile.minimum, seconds_profile.maximum))
                # Form batching applies the interval and column projection in one parse.
                seconds_range = st.slider(
                    f'{interval_column} interval', min_value=seconds_profile.minimum,
                    max_value=seconds_profile.maximum, value=applied_range,
                    step=seconds_profile.step, key=f'home:interval:{interval_column}:{path.stem}',
                    format='%.3f' if interval_column == ELAPSED_COLUMN else None,
                    help=('Seconds from the earliest valid % Time in the CSV. Both endpoints are included.'
                          if seconds_profile.origin is not None else
                          f'Load rows within this {interval_column} range, including both endpoints.'),
                )
            elif seconds_profile:
                seconds_range = (seconds_profile.minimum, seconds_profile.maximum)
                st.caption(f'Only one numeric {interval_column} value is available: {seconds_profile.minimum:g}.')
            elif seconds_error:
                st.warning(seconds_error)
            if seconds_profile and seconds_profile.invalid_rows:
                st.caption(f'{seconds_profile.invalid_rows:,} rows with invalid or missing {interval_column} values will be excluded.')
            extra = st.multiselect('Additional columns', options, default=defaults, key=f'home:extra:{path.stem}')
            st.session_state.setdefault('home:parquet-widget', st.session_state['home:parquet'])
            parquet = st.checkbox('Use experimental Parquet cache', key='home:parquet-widget',
                                  help='Off by default until benchmarks demonstrate a benefit.')
            apply = st.form_submit_button('Apply columns')
        st.session_state['home:parquet'] = parquet
        # Consume the request before parsing so failures never retry on every rerun.
        auto_source = st.session_state.pop('cli_auto_apply_source', None)
        auto_apply = auto_source == path
        if auto_apply and not fixed:
            st.info('No fixed fields are available. Select additional columns and press Apply columns.')
        if apply or (auto_apply and fixed):
            try:
                candidate = load_dataset(path, st.session_state.get('pending_name', active.name if active else 'CSV'),
                                         [*fixed, *extra], parquet, seconds_range, header,
                                         seconds_profile.origin if seconds_profile else None)
                check_cancelled()  # A terminated session must not publish a late parse result.
                # Commit only after parsing succeeds; a failed import leaves the old view usable.
                reset_controls()
                st.session_state.update(dataset=candidate, df_full=candidate.frame)
                active = candidate
            except Exception as error:
                st.error(f'Import failed: {error}')
    if cli_options.export_pages_html:
        if active is not None and active.source == st.session_state.get('home:batch-source'):
            from framework.batch_html import start_batch

            # The suite override belongs only to the automatic startup export.
            # The origin retains the validated absolute path even for a relative CLI argument.
            original = st.session_state['home:export-origin'][1]
            job = start_batch(original, active, export_parent=cli_options.export_parent,
                              criteria_suite=cli_options.criteria_suite)
            if job is not None:
                st.session_state['home:batch-job'] = job
            st.session_state.pop('home:batch-source')
    # Outside the form, export uses the last committed projection and interval.
    from framework.page_export import export_controls

    export_controls(active, path, uploaded, upload_failed)
    if active:
        st.success(f'{active.name}: {len(active.frame):,} rows, {len(active.frame.columns):,} loaded fields')
        st.dataframe(active.frame.head(5))
        st.info('Use the sidebar to open Engineering Explorer or a compatible legacy page.')
