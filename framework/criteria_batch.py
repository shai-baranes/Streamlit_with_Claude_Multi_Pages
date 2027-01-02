"""Suite selection and offline verification for a single private export job."""
from html import escape
from pathlib import Path
import shutil
import tomllib

from framework.criteria import STARTER, name_value, verify
from framework.criteria_report import REPORT_END, REPORT_START, render_results
from framework.criteria_store import SuiteError, SuiteStore


CONFIG_PATH = Path(__file__).resolve().parents[1] / "local_data" / "criteria_export.toml"


def configured_suite(*, provision=True):
    """An empty selector means all. A literal suite named ALL remains selectable."""
    try:
        with CONFIG_PATH.open("rb") as stream:
            config = tomllib.load(stream)
    except FileNotFoundError:
        if not provision:
            return ""
        # Provision an editable server default on first use. Read-only deployments
        # can still verify all suites, and an administrator's file always wins.
        try:
            CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with CONFIG_PATH.open("x", encoding="utf-8") as stream:
                stream.write('# To run one suite, replace the next line with suite = "Suite#01"\nall_suites = true\n')
        except OSError:
            pass
        return ""
    except (ValueError, OSError) as error:
        raise ValueError("Cannot read criteria_export.toml. Check permissions and TOML syntax.") from error
    if set(config) == {"all_suites"} and config["all_suites"] is True:
        return ""
    if set(config) == {"suite"}:
        return name_value(config["suite"])
    raise ValueError('Expected suite = "Name" or all_suites = true in criteria_export.toml.')


def select_suites(override):
    """Freeze the selection before copying the CSV, including across worker restarts."""
    try:
        name = configured_suite() if override is None else override
        key = name_value(name).casefold() if name else ""
    except ValueError as error:
        return [{"name": "Suite selection", "error": str(error)}]

    entries = []
    if key == STARTER.name.casefold():
        return [{"name": STARTER.name, "starter": True}]
    if not key:
        entries.append({"name": STARTER.name, "starter": True})
    try:
        for row in SuiteStore().definitions():
            if not key or row[2].casefold() == key:
                entries.append({"name": row[2], "definition": row})
    except SuiteError as error:
        entries.append({"name": name or "Shared suites", "error": str(error)})
    return entries or [{"name": name, "error": "Suite not found."}]


def _render_suite(dataset, entry, index):
    suite = STARTER if entry.get("starter") else SuiteStore.decode(*entry["definition"])
    run = verify(dataset, suite)
    html = render_results(run, heading="h3", table_id=f"suite{index}")
    return html, run.status


def export_report(dataset, destination, work, settings, state, checkpoint, watchdog):
    # Keep sections in the private job directory. A worker restart resumes at
    # the interrupted suite without repeating previous runs or losing evidence.
    outcomes = state.setdefault("criteria_results", [])
    entries = settings["suites"]
    for index in range(len(outcomes), len(entries)):
        entry = entries[index]
        name = entry["name"]
        state["current_suite"] = name
        checkpoint()
        reason = state.pop("suite_interruption", None) or entry.get("error")
        if not reason:
            try:
                with watchdog():
                    content, status = _render_suite(dataset, entry, index)
            except Exception as error:
                reason = str(error) or type(error).__name__
        if reason:
            status = f"Could not run · {' '.join(reason.splitlines())}"
            content = f"<p>{escape(status)}</p>"
        section = f"<section><h2>{escape(name)}</h2>\n{content}\n</section>\n"
        (work / f"suite-{index}.html").write_text(section, encoding="utf-8")
        outcomes.append(f"{name}: {status}")
        state.pop("current_suite")

    destination.filename = "Criteria-Verification.html"
    with destination.temporary.open("w", encoding="utf-8") as report:
        report.write(REPORT_START)
        report.write(f'<p class="report-version">{escape(settings["version_caption"])}</p>')
        scope = "Entire original CSV scanned in recorded order"
        if dataset.seconds_range is not None:
            scope += " · Linked elements’ pair checks only the loaded interval."
        report.write(f'<p>{escape(dataset.name)} · {scope}</p>')
        for index in range(len(entries)):
            with (work / f"suite-{index}.html").open(encoding="utf-8") as section:
                shutil.copyfileobj(section, report)
        report.write(REPORT_END)
    return f"Saved · {destination.publish()} · {scope}"
