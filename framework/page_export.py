"""Session controls and browser delivery for manual page exports."""
from base64 import b64encode
from functools import partial
from pathlib import Path
import shutil
from tempfile import TemporaryFile
from uuid import uuid4
from zipfile import ZipFile, ZIP_DEFLATED

import streamlit as st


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


def export_controls(active, path, uploaded, upload_failed):
    state = st.session_state
    job = state.get("home:batch-job")
    busy = job is not None and not job.done
    ready = active is not None and active.source == path and not upload_failed
    origin = state.get("home:export-origin")
    local = origin is not None and origin[0] == path
    # A staged delivery belongs to a single successful import. A job in flight
    # owns its files until the worker exits, even while another CSV is pending.
    if job and job.private and job.done and (not active or active.version != job.version):
        _discard(job)
        state.pop("home:batch-job")
        job = None

    request = state.pop("home:export-request", None)
    if local and ready and st.button("Export pages as HTML", key="home:export-local", disabled=busy):
        request = {"version": active.version}

    if ready and not busy and request and request.get("version") == active.version:
        from framework.batch_html import start_export

        if job and job.private:
            _discard(job)
        # Uploaded files live under the current session's private directory.
        source, parent = origin[1:] if local else (active.source, None)
        job = start_export(source, active, export_parent=parent)
        state["home:batch-job"] = job
        job.private = not local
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
        version=active.version if ready else None, upload=state.get("upload_id"),
        name=uploaded.name if uploaded else None, size=uploaded.size if uploaded else None,
        job=job.transfer_id if deliver else None, failed=bool(current and job.error),
    ), job.folder if deliver else None)

    if ready:
        bounds = active.seconds_range
        interval = f"{active.header.interval_column} {bounds[0]:g} – {bounds[1]:g}" if bounds else "all rows"
        st.caption(f"HTML export · {len(active.selected)} applied columns · {interval}")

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
