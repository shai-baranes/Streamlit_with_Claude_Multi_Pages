"""Offline page benchmark. Run from a separate Python environment on the Windows server."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen

PAGES = (
    ("stacked", "2_📚_Stacked_Values.py"),
    ("2d", "2_✈️_2D_Flight_Trajectory.py"),
    ("3d", "2_✈️_3D_Flight_Trajectory.py"),
    ("kpis", "1_📊_KPIs.py"),
)
PACKAGES = ("streamlit", "pandas", "numpy", "pyarrow", "plotly", "streamlit-aggrid")


def timings(samples):
    return {"seconds": samples, "median_seconds": statistics.median(samples)}


@contextmanager
def monitor_memory(pid, result, *, include_children=True):
    import psutil

    stop = threading.Event()

    def sample():
        try:
            process = psutil.Process(pid)
            processes = [process, *process.children(recursive=True)] if include_children else [process]
            rss = sum(p.memory_info().rss for p in processes if p.is_running())
            result["peak_rss_bytes"] = max(result.get("peak_rss_bytes", 0), rss)
        except (psutil.Error, PermissionError):
            pass

    def monitor():
        while not stop.wait(0.02):
            sample()

    sample()
    thread = threading.Thread(target=monitor, daemon=True)
    thread.start()
    try:
        yield
    finally:
        sample()
        stop.set()
        thread.join()


def measured(action, repeats):
    samples = []
    for _ in range(repeats):
        start = time.perf_counter()
        action()
        samples.append(time.perf_counter() - start)
    return timings(samples)


def server_worker(args):
    """Run real page scripts with AppTest in the candidate interpreter."""
    import uuid
    from importlib.metadata import version

    sys.path.insert(0, str(Path.cwd()))
    from streamlit.testing.v1 import AppTest
    from framework.data import load_dataset, stage_source

    result = {"python": sys.version, "packages": {name: version(name) for name in PACKAGES}}
    with monitor_memory(os.getpid(), result, include_children=False):
        active = None

        def load():
            nonlocal active
            with args.csv.open("rb") as source:
                path, header = stage_source(source, str(uuid.uuid4()))
            active = load_dataset(path, args.csv.name, header.columns, header=header)

        result["csv_import"] = measured(load, 1)
        result["shape"] = list(active.frame.shape)
        result["pages"] = {}
        for name, filename in PAGES:
            section = result["pages"][name] = {}
            try:
                # Each page runs against the same projection used for subsequent visits.
                app = AppTest.from_file(str(Path.cwd() / "pages" / filename))
                app.session_state["dataset"] = active
                app.session_state["df_full"] = active.frame

                def run():
                    app.run(timeout=args.timeout)
                    if app.exception:
                        raise RuntimeError(str(app.exception))

                section["first"] = measured(run, 1)
                if name == "2d" and "trajectory_2d_component" not in app.session_state:
                    raise RuntimeError("CSV has no usable 2D route.")
                if name == "3d" and "trajectory_3d_component" not in app.session_state:
                    raise RuntimeError("CSV has no usable 3D route.")
                if name == "kpis" and not app.metric:
                    raise RuntimeError("CSV does not support the sales KPI view.")
                if name == "stacked":
                    field = next(w for w in app.multiselect if w.label == "Select columns to display")
                    field.set_value(args.signals)
                    section["select_signals"] = measured(run, 1)

                    def change():
                        box = next(w for w in app.selectbox if w.label == "View mode")
                        box.set_value("Full" if box.value != "Full" else "Stacked by Left")
                        run()

                    section["change_view"] = measured(change, args.runs)
                section["repeat"] = measured(run, args.runs)
            except Exception as error:
                section["error"] = str(error)
    args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")


def stop_server(process):
    import psutil

    try:
        parent = psutil.Process(process.pid)
        children = parent.children(recursive=True)
    except psutil.NoSuchProcess:
        return
    for child in children:
        try:
            child.terminate()
        except psutil.NoSuchProcess:
            pass
    if process.poll() is None:
        process.terminate()
    _, alive = psutil.wait_procs([parent, *children], timeout=5)
    for child in alive:
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
    process.wait(timeout=10)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def browser_session(args, root, python, temporary, result):
    from selenium import webdriver
    from selenium.common.exceptions import (NoSuchFrameException, StaleElementReferenceException,
                                            TimeoutException)
    from selenium.webdriver.common.by import By
    from selenium.webdriver.edge.service import Service
    from selenium.webdriver.support.ui import WebDriverWait

    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = dict(os.environ, DASHBOARD_DATA_DIR=str(temporary / "browser_data"),
               STREAMLIT_BROWSER_GATHER_USAGE_STATS="false")
    # Match the AppTest worker's full projection, using the documented local CLI entry.
    command = [str(python), "-m", "streamlit", "run", "Load CSV.py",
               "--server.address=127.0.0.1", f"--server.port={port}",
               "--server.headless=true", "--", "--load-all", str(args.csv)]
    with (temporary / "streamlit.log").open("w", encoding="utf-8") as log:
        process = subprocess.Popen(command, cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            with monitor_memory(process.pid, result):
                deadline = time.monotonic() + args.timeout
                while True:
                    if process.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError("Benchmark dashboard failed to start. See streamlit.log.")
                    try:
                        with urlopen(url + "/_stcore/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(0.1)
                options = webdriver.EdgeOptions()
                options.add_argument(f"--user-data-dir={temporary / 'edge-profile'}")
                options.add_argument("--window-size=1440,1000")
                options.add_argument("--no-first-run")
                options.add_argument("--disable-background-networking")
                if args.headless:
                    options.add_argument("--headless=new")
                # Supplying the executable explicitly avoids Selenium Manager downloads.
                driver = webdriver.Edge(service=Service(str(args.edge_driver)), options=options)
                try:
                    result["edge_version"] = driver.capabilities.get("browserVersion")
                    result["driver_version"] = driver.capabilities.get("msedge", {}).get("msedgedriverVersion")
                    if result["edge_version"] and result["driver_version"]:
                        browser_build = result["edge_version"].split(".")[:3]
                        driver_build = result["driver_version"].split(".")[:3]
                        if browser_build != driver_build:
                            raise RuntimeError("Edge and EdgeDriver must match in their first three version components.")
                    driver.set_page_load_timeout(args.timeout)
                    wait = WebDriverWait(driver, args.timeout, poll_frequency=0.05,
                                         ignored_exceptions=(StaleElementReferenceException,
                                                             NoSuchFrameException))

                    def exists(selector):
                        return any(element.is_displayed()
                                   for element in driver.find_elements(By.CSS_SELECTOR, selector))

                    def idle():
                        return bool(driver.find_elements(
                            By.CSS_SELECTOR, '[data-test-script-state="notRunning"]'))

                    def heading(text):
                        return any(text in element.text for element in
                                   driver.find_elements(By.CSS_SELECTOR, "h1, h2"))

                    def link(filename):
                        # Legacy multipage URLs use the name after the numeric prefix and emoji.
                        slug = filename.split("_", 2)[2].removesuffix(".py")
                        for element in driver.find_elements(By.CSS_SELECTOR, '[data-testid="stSidebarNav"] a'):
                            path = unquote(urlsplit(element.get_attribute("href")).path).rstrip("/")
                            if path.rsplit("/", 1)[-1].replace(" ", "_") == slug:
                                return element
                        return False

                    def navigate(filename):
                        element = wait.until(lambda _: link(filename))
                        driver.execute_script("arguments[0].click()", element)

                    def grid_ready(signals=None):
                        signals = args.signals if signals is None else signals
                        driver.switch_to.default_content()
                        try:
                            for iframe in driver.find_elements(By.CSS_SELECTOR, "iframe"):
                                driver.switch_to.frame(iframe)
                                try:
                                    if exists(".ag-center-cols-container .ag-cell"):
                                        headers = driver.find_elements(By.CSS_SELECTOR, ".ag-header-cell")
                                        if all(any(signal in h.text or signal == h.get_attribute("col-id")
                                                   for h in headers) for signal in signals):
                                            return True
                                finally:
                                    driver.switch_to.default_content()
                            return False
                        except (NoSuchFrameException, StaleElementReferenceException):
                            return False

                    def ready(name, *, grid=True):
                        if not idle():
                            return False
                        if name == "stacked":
                            return heading("Stacked Values") and (grid_ready() if grid else
                                                                  exists('[data-testid="stMultiSelect"]'))
                        if name == "2d":
                            return heading("Animated trajectory") and bool(driver.execute_script(
                                "return [...document.querySelectorAll('.js-plotly-plot')]"
                                ".some(p => p._fullLayout && p._fullData?.length)"))
                        if name == "3d":
                            return heading("3D flight simulation") and bool(driver.execute_script(
                                "const p=document.querySelector('#trajectory-plot');"
                                "const b=document.querySelector('#trajectory-play');"
                                "const s=document.querySelector('#trajectory-progress');"
                                "return !!(p?._fullLayout && b && !b.disabled && Number(s?.max)>0)"))
                        return heading("Key Performance Indicators") and exists('[data-testid="stMetric"]')

                    def select_widget(kind, label, value):
                        widgets = driver.find_elements(By.CSS_SELECTOR, f'[data-testid="{kind}"]')
                        widget = next(w for w in widgets if label in w.text)
                        field = widget.find_element(By.CSS_SELECTOR, "input")
                        field.click()
                        if not field.get_attribute("readonly"):
                            field.send_keys(value)
                        option = wait.until(lambda _: next((e for e in driver.find_elements(
                            By.CSS_SELECTOR, '[role="option"]') if e.text.strip() == value), False))
                        option.click()

                    def load():
                        driver.get(url)
                        wait.until(lambda _: idle() and exists('[data-testid="stAlert"]')
                                   and "loaded fields" in driver.find_element(By.TAG_NAME, "body").text)

                    result["csv_import_and_home"] = measured(load, 1)
                    sections = result["pages"] = {}
                    for name, filename in PAGES:
                        section = sections[name] = {}
                        try:
                            def open_page():
                                navigate(filename)
                                wait.until(lambda _: ready(name, grid=name != "stacked"
                                                           or "select_signals" in section))

                            section["first"] = measured(open_page, 1)
                            if name == "stacked":
                                def select_signals():
                                    for count, signal in enumerate(args.signals, start=1):
                                        select_widget("stMultiSelect", "Select columns to display", signal)
                                        wait.until(lambda _: idle() and grid_ready(args.signals[:count]))
                                    wait.until(lambda _: ready(name))

                                section["select_signals"] = measured(select_signals, 1)
                                mode = "Full"

                                def change_view():
                                    nonlocal mode
                                    old_frames = driver.find_elements(By.CSS_SELECTOR, "iframe")
                                    select_widget("stSelectbox", "View mode", mode)
                                    wait.until(lambda _: all(frame not in driver.find_elements(
                                        By.CSS_SELECTOR, "iframe") for frame in old_frames)
                                        and ready(name))
                                    mode = "Stacked by Left" if mode == "Full" else "Full"

                                section["change_view"] = measured(change_view, args.runs)

                            def revisit():
                                # Return home without reconnecting or losing the session.
                                home = wait.until(lambda _: next((e for e in driver.find_elements(
                                    By.CSS_SELECTOR, '[data-testid="stSidebarNav"] a')
                                    if urlsplit(e.get_attribute("href")).path.rstrip("/") == ""), False))
                                driver.execute_script("arguments[0].click()", home)
                                wait.until(lambda _: heading("Flight-story Dashboard") and idle())
                                start = time.perf_counter()
                                open_page()
                                return time.perf_counter() - start

                            section["return_visit"] = timings([revisit() for _ in range(args.runs)])
                        except (TimeoutException, RuntimeError, StopIteration) as error:
                            section["error"] = f"{type(error).__name__}: {str(error)}"
                finally:
                    driver.quit()
        finally:
            stop_server(process)


def run_case(args, label, root, python):
    root, python = Path(root).resolve(), Path(python).resolve()
    if not (root / "Load CSV.py").is_file() or not python.is_file():
        raise ValueError(f"{label}: invalid application directory or Python executable.")
    result = {"case": label, "root": str(root), "interpreter": str(python)}
    with tempfile.TemporaryDirectory(prefix="dashboard-benchmark-") as directory:
        temp = Path(directory)
        server_file = temp / "server.json"
        env = dict(os.environ, DASHBOARD_DATA_DIR=str(temp / "worker_data"), PYTHONUTF8="1")
        command = [str(python), str(Path(__file__).resolve()), "--worker", "--csv", str(args.csv),
                   "--output", str(server_file), "--runs", str(args.runs), "--timeout", str(args.timeout),
                   "--signals", *args.signals]
        worker = subprocess.run(command, cwd=root, env=env, capture_output=True,
                                encoding="utf-8", errors="replace")
        if worker.returncode == 0 and server_file.exists():
            result["server_app_test"] = json.loads(server_file.read_text(encoding="utf-8"))
        else:
            result["server_error"] = worker.stderr[-4000:]
        result["edge"] = {}
        if not args.edge_driver or not args.edge_driver.is_file():
            result["edge"]["error"] = "Local msedgedriver.exe is missing. Browser measurements unavailable."
        else:
            try:
                browser_session(args, root, python, temp, result["edge"])
            except Exception as error:
                result["edge"]["error"] = f"{type(error).__name__}: {error}"
                log = temp / "streamlit.log"
                if log.exists():
                    result["edge"]["server_log_tail"] = log.read_text(encoding="utf-8", errors="replace")[-3000:]
    return result


def compare_cases(cases):
    """Collect comparable medians and memory peaks relative to the first case."""
    def metrics(value, prefix=""):
        found = {}
        if isinstance(value, dict):
            if "median_seconds" in value:
                found[prefix + ".median_seconds"] = value["median_seconds"]
            for key, item in value.items():
                name = f"{prefix}.{key}" if prefix else key
                if key == "peak_rss_bytes":
                    found[name] = item
                elif isinstance(item, dict) and "error" not in item:
                    found.update(metrics(item, name))
        return found

    by_case = {case["case"]: metrics(case) for case in cases}
    baseline = by_case[cases[0]["case"]]
    return [
        {"metric": name, "baseline": original, "cases": {
            label: {"value": values[name], "change_percent": (values[name] / original - 1) * 100}
            for label, values in by_case.items() if name in values and original > 0
        }}
        for name, original in sorted(baseline.items())
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", nargs=3, action="append", metavar=("LABEL", "APP_ROOT", "PYTHON"))
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--edge-driver", type=Path)
    parser.add_argument("--signals", nargs="+", default=["Power_1", "Power_2"])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--output", type=Path, default=Path("benchmark-results/windows-pages.json"))
    parser.add_argument("--headless", action="store_true", help="Use Edge headless mode for all cases.")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    args.csv = args.csv.resolve()
    args.output = args.output.resolve()
    if args.edge_driver:
        args.edge_driver = args.edge_driver.resolve()
    if args.runs < 1 or args.timeout < 1 or not args.csv.is_file():
        parser.error("Supply an existing CSV, positive run count and timeout.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.worker:
        server_worker(args)
        return
    if os.name != "nt":
        parser.error("Run the Edge comparison on the target Windows server.")
    if not args.case:
        parser.error("Provide at least one --case LABEL APP_ROOT PYTHON.")
    if len({label for label, _, _ in args.case}) != len(args.case):
        parser.error("Each benchmark case needs a unique label.")
    result = {"csv": str(args.csv), "file_bytes": args.csv.stat().st_size,
              "signals": args.signals, "runs": args.runs, "headless": args.headless, "cases": []}
    for label, root, python in args.case:
        print(f"Benchmarking {label}", flush=True)
        try:
            result["cases"].append(run_case(args, label, root, python))
        except (ValueError, OSError) as error:
            result["cases"].append({"case": label, "error": str(error)})
        result["comparison"] = compare_cases(result["cases"])
        args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Results: {args.output}")


if __name__ == "__main__":
    main()
