"""Session controls and browser delivery for manual page exports."""
from base64 import b64encode
from functools import partial
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import streamlit as st


def _local_mac():
    """Only a browser connected directly to this Mac may prompt its desktop."""
    if sys.platform != "darwin":
        return False
    from streamlit import runtime
    from streamlit.runtime.scriptrunner import get_script_run_ctx

    # st.context.ip_address maps both loopback and missing connections to None.
    ctx = get_script_run_ctx()
    client = runtime.get_instance().get_client(ctx.session_id) if ctx and runtime.exists() else None
    connection = client.client_context if client else None
    if not connection or connection.remote_ip not in ("127.0.0.1", "::1"):
        return False
    headers = st.context.headers
    host = headers.get("Host", "")
    return (bool(re.fullmatch(r"(localhost|127\.0\.0\.1|\[::1\])(:[0-9]+)?", host))
            and headers.get("Origin") in (f"http://{host}", f"https://{host}")
            and not any(key in headers for key in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host")))


def _choose_mac_folder(name):
    # The CSV name is a display-only argument. Only the native dialog supplies a path.
    script = """
    on run argv
        activate
        try
            set promptText to "Choose the folder containing " & (item 1 of argv) & " to save streamlit_pages there."
            return POSIX path of (choose folder with prompt promptText)
        on error number -128
            return ""
        end try
    end run
    """
    result = subprocess.run(
        ["/usr/bin/osascript", "-", name], input=script, capture_output=True,
        encoding="utf-8", check=True, timeout=120,
    )
    selected = result.stdout.removesuffix("\n")
    if not selected:
        return None
    folder = Path(selected)
    if not folder.is_absolute() or not folder.is_dir():
        raise OSError("The selected folder is unavailable.")
    return folder


def _reports(folder):
    # Keep worker snapshots and unfinished files out of both delivery methods.
    return sorted(path for path in folder.iterdir()
                  if (path.suffix == ".html" or path.name == "summary.txt")
                  and not path.is_symlink() and path.is_file())


def _archive(folder):
    # Streamlit calls this on download. Compress on disk before handing off the ZIP.
    with TemporaryFile() as output:
        with ZipFile(output, "w", compression=ZIP_DEFLATED, compresslevel=1) as archive:
            for path in _reports(folder):
                archive.write(path, f"streamlit_pages/{path.name}")
        output.seek(0)
        return output.read()


def _chunk(folder, request):
    # The browser supplies an index and offset. Only the server selects file paths.
    index, offset = request["index"], request["offset"]
    files = _reports(folder)
    if not (type(index) is int and 0 <= index < len(files) and type(offset) is int and offset >= 0):
        raise ValueError("Invalid export position.")
    path = files[index]
    size = path.stat().st_size
    if offset > size:
        raise ValueError("Invalid export offset.")
    with path.open("rb") as stream:
        stream.seek(offset)
        block = stream.read(2 * 1024**2)
    return dict(name=path.name, index=index, offset=offset, size=size, count=len(files),
                content=b64encode(block).decode("ascii"))


def _ignore():
    # Register the component events so Streamlit includes them in its result.
    pass


@st.fragment
def _browser_button(data, folder):
    # Isolate chunk requests from the loader and data preview.
    key = "home:html-control"
    cursor = st.session_state.get(key, {}).get("cursor")
    if folder and isinstance(cursor, dict) and cursor.get("job") == data["job"]:
        try:
            data = dict(data, chunk=_chunk(folder, cursor))
        except (OSError, ValueError, KeyError, TypeError):
            data = dict(data, transferError=True)

    event = _register_control()(data=data, key=key, on_export_change=_ignore, on_cursor_change=_ignore)
    if (isinstance(event.export, dict) and not data["disabled"]
            and event.export.get("version") == data["version"]):
        # Return to the full page to start the worker and mount its progress fragment.
        st.session_state["home:export-request"] = event.export
        st.rerun()


@st.fragment
def _suite_picker(path, disabled):
    """Changing the suite leaves pending column edits and the preview alone."""
    from framework.criteria import STARTER
    from framework.criteria_batch import configured_suite
    from framework.criteria_store import SuiteError, SuiteStore

    names = [STARTER.name]
    try:
        names.extend(SuiteStore().names())
    except SuiteError as error:
        st.warning(str(error))

    try:
        default = configured_suite(provision=False)
        default = next((name for name in names if name.casefold() == default.casefold()), default)
    except ValueError as error:
        st.warning(str(error))
        default = None

    # A saved suite can itself be named "All suites". Keep the labels distinct.
    all_label = "All suites"
    while all_label in names:
        all_label += " (combined)"
    choices = {all_label: "", **{name: name for name in names}}
    state = st.session_state
    previous = state.get("home:manual-suite")
    selected = previous[1] if previous and previous[0] == path else default
    if selected not in choices.values():
        label = f"{selected} (unavailable)" if selected else "Invalid server configuration"
        while label in choices:
            label += " (server)"
        choices[label] = selected
        if selected:
            st.warning("This verification suite is unavailable. Choose another suite or export the explanation.")

    # A changed server default should refresh an untouched selection on the next run.
    options = list(choices)
    choice = st.selectbox(
        "Verification suite", options, index=list(choices.values()).index(selected),
        key=f"home:export-suite:{path.stem}:{default}", disabled=disabled, width=400,
        help="Choose one saved suite or all suites for this CSV. The initial selection comes from the server.",
    )
    suite = choices[choice]
    state["home:manual-suite"] = (path, suite) if suite != default else None


def _upload_source_path(name, parent, folder_name):
    # The browser supplies display text only. It cannot select a server path.
    if parent is not None:
        return f"{parent / name} (assumed from export folder)"
    if isinstance(folder_name, str) and folder_name and "/" not in folder_name:
        return f"…/{folder_name}/{name} (partial, assumed from export folder)"
    return "Unavailable (no export folder selected)"


def export_controls(active, path, uploaded, upload_failed):
    state = st.session_state
    job = state.get("home:batch-job")
    busy = job is not None and not job.done
    ready = active is not None and active.source == path and not upload_failed
    origin = state.get("home:export-origin")
    local = origin is not None and origin[0] == path
    mac_picker = ready and not local and bool(state.get("upload_id")) and _local_mac()
    # A staged delivery belongs to a single successful import. A job in flight
    # owns its files until the worker exits, even while another CSV is pending.
    if job and job.private and job.done and (not active or active.version != job.version):
        _discard(job)
        state.pop("home:batch-job")
        job = None

    if path:
        _suite_picker(path, disabled=busy or not ready)
    request = state.pop("home:export-request", None)
    if local and ready and st.button("Export pages as HTML", key="home:export-local", disabled=busy):
        request = {"version": active.version}

    start = ready and not busy and request and request.get("version") == active.version
    source, parent = origin[1:] if local else (path, None)
    dialog_id = None
    if start and mac_picker and request.get("macPicker") is True:
        # Even successive cancellations must refresh the disabled component button.
        dialog_id = uuid4().hex
        try:
            with st.spinner("Choose the CSV folder in the macOS dialog."):
                parent = _choose_mac_folder(active.name)
            # Cancellation must also leave any previously completed export intact.
            start = parent is not None
        except subprocess.TimeoutExpired:
            st.info("Folder selection timed out. Click Export pages as HTML to try again.")
            start = False
        except (OSError, subprocess.CalledProcessError):
            st.warning("macOS could not open the folder chooser. The reports will be available as a ZIP.")

    if start:
        from framework.batch_html import start_export

        if job and job.private:
            _discard(job)
        # Only browser delivery needs a temporary copy under the session directory.
        selection = state.get("home:manual-suite")
        suite = selection[1] if selection and selection[0] == path else None
        source_path = None
        if not local:
            folder_name = request.get("folderName") if request.get("folder") else None
            source_path = _upload_source_path(active.name, parent, folder_name)
        job = start_export(source, active, export_parent=parent, criteria_suite=suite,
                           source_path=source_path)
        state["home:batch-job"] = job
        job.private = not local and parent is None
        if job.private and request.get("folder"):
            job.transfer_id = uuid4().hex
        busy = not job.done
        if local:
            st.rerun()

    current = ready and job is not None and job.version == active.version
    deliver = current and job.private and not busy and not job.error
    # Mount even on an empty page so the browser can capture the first drop.
    _browser_button(dict(
        session=state.session_id, visible=bool(path and not (local and ready)), disabled=busy or not ready,
        macPicker=mac_picker, dialogId=dialog_id,
        version=active.version if ready else None, upload=state.get("upload_id"),
        name=uploaded.name if uploaded else None, size=uploaded.size if uploaded else None,
        job=job.transfer_id if deliver else None, failed=bool(current and job.error),
    ), job.folder if deliver else None)

    if ready:
        bounds = active.seconds_range
        interval = f"{active.header.interval_column} {bounds[0]:g} – {bounds[1]:g}" if bounds else "all rows"
        st.caption(f"HTML export · {len(active.selected)} applied columns · {interval}. "
                   "Criteria Verification includes unselected columns. Linked elements’ pair uses the loaded interval. "
                   "Other criteria use the full CSV.")

    if job and (busy or current):
        from framework.batch_html import show_progress

        show_progress(job)
        if busy and job.done:
            # The worker finished between rendering the button and the progress panel.
            st.rerun()
        if deliver:
            st.download_button("Download reports as ZIP", data=partial(_archive, job.folder),
                               file_name="streamlit_pages.zip", mime="application/zip", on_click="ignore")


def _discard(job):
    from framework.data import session_directory

    if job.folder and job.folder.parent == session_directory(st.session_state.session_id):
        shutil.rmtree(job.folder, ignore_errors=True)


def _register_control():
    # Each Streamlit runtime owns its component registry, including isolated AppTest runs.
    return st.components.v2.component(
        "html_export_control",
        html='<button type="button">Export pages as HTML</button><div role="status"></div>',
        css="""
        button {
            color: var(--st-text-color);
            background: var(--st-background-color);
            border: 1px solid var(--st-border-color, #b0b8c5);
            border-radius: var(--st-base-radius, 0.5rem);
            font: inherit;
            padding: .38rem .8rem;
            cursor: pointer;
        }
        button:hover:enabled { color: var(--st-primary-color); border-color: currentColor; }
        button:disabled { opacity: .5; cursor: default; }
        [role=status] { font-size: .9rem; margin-top: .3rem; }
        """,
        js=_CONTROL_JS,
    )


_CONTROL_JS = Path(__file__).with_name("page_export.js").read_text(encoding="utf-8")
