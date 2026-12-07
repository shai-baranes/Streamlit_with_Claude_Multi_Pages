"""Offline Flight-story AgGrid diagnostics. Run with the dashboard's Python."""
import argparse
import base64
import hashlib
from html.parser import HTMLParser
from http.client import HTTPException
from importlib import metadata
import mimetypes
from pathlib import Path, PurePosixPath
import platform
import subprocess
import sys
import tempfile
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


COMPONENT = "component/st_aggrid.AgGrid.agGrid/"
REPAIR = ("Repair streamlit-aggrid with the release wheel in your offline wheelhouse, "
          "using this Python and pip install --no-index --no-deps --force-reinstall <wheel-path>.")


class Report:
    def __init__(self):
        self.lines = []
        self.failed = False

    def add(self, level, message):
        self.lines.append(f"[{level}] {message}")
        if level == "FAIL":
            self.failed = True


class AssetLinks(HTMLParser):
    """Read only scripts and styles referenced by the installed component."""
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script" and attrs.get("src"):
            self.paths.append(attrs["src"])
        if tag == "link" and "stylesheet" in (attrs.get("rel") or "").split() and attrs.get("href"):
            self.paths.append(attrs["href"])


def local_assets(report):
    try:
        package = metadata.distribution("streamlit-aggrid")
    except metadata.PackageNotFoundError:
        report.add("FAIL", "streamlit-aggrid is missing from this interpreter. " + REPAIR)
        return {}
    build = PurePosixPath("st_aggrid/frontend/build")
    records = {str(p).replace("\\", "/"): p for p in package.files or []}
    assets = {}
    paths = ["index.html"]
    for name in paths:
        key = str(build / name)
        try:
            content = Path(package.locate_file(key)).read_bytes()
        except OSError as error:
            report.add("FAIL", f"{name}: {error}. {REPAIR}")
            continue
        if not content:
            report.add("FAIL", f"{name} is empty. {REPAIR}")
            continue
        digest = hashlib.sha256(content).digest()
        assets[name] = digest
        record = records.get(key)
        expected = record.hash if record else None
        if expected and expected.mode == "sha256":
            if base64.urlsafe_b64encode(digest).decode().rstrip("=") != expected.value:
                report.add("FAIL", f"{name} differs from the installed wheel RECORD. {REPAIR}")
            else:
                report.add("OK", f"{name}: {len(content):,} bytes, wheel checksum matches.")
        else:
            report.add("WARN", f"{name} is readable, no wheel SHA-256 available for comparison.")
        if name == "index.html":
            parser = AssetLinks()
            parser.feed(content.decode("utf-8", errors="replace"))
            for link in parser.paths:
                path = PurePosixPath(link)
                # Only probe files inside the component; never follow external asset links.
                if any(c in link for c in ":\\?#") or path.is_absolute() or ".." in path.parts:
                    report.add("WARN", "Index references a non-local or unsupported asset path; skipped.")
                elif str(path) not in paths:
                    paths.append(str(path))
            if not any(p.endswith(".js") for p in paths):
                report.add("FAIL", "No local JavaScript entry point in index.html. " + REPAIR)
    return assets


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def check_http(report, url, assets):
    opener = build_opener(NoRedirect())
    for name in ["_stcore/health", "index.html", *[p for p in assets if p != "index.html"]]:
        health = name == "_stcore/health"
        route = name if health else COMPONENT + name
        request = Request(url + "/" + route, headers={"Accept-Encoding": "identity"})
        try:
            with opener.open(request, timeout=8) as response:
                mime = response.headers.get_content_type()
                if health:
                    if response.read(64).strip() != b"ok":
                        report.add("FAIL", f"{route}: unexpected health response. Verify dashboard URL and base path.")
                        return
                    report.add("OK", "Streamlit health endpoint is ready.")
                    continue
                valid_types = ({"text/javascript", "application/javascript", "application/x-javascript"}
                               if name.endswith(".js") else
                               {"text/css"} if name.endswith(".css") else {"text/html"})
                if mime not in valid_types:
                    report.add("FAIL", f"{route}: HTTP {response.status}, Content-Type {mime}. "
                               "Check for a proxy/login response or incorrect server MIME mapping.")
                    continue
                if name in assets and hashlib.file_digest(response, "sha256").digest() != assets[name]:
                    report.add("FAIL", f"{route}: served bytes differ from the local installation. "
                               "Compare the service interpreter, proxy response and deployed version.")
                else:
                    report.add("OK", f"{route}: HTTP {response.status}, {mime}.")
        except (HTTPError, URLError, OSError, HTTPException) as error:
            report.add("FAIL", f"{route}: {error}")
            if health:
                report.add("NEXT", "Confirm the service is running and supply its dashboard URL including any base path.")
                return
            if name == "index.html":
                report.add("NEXT", "Open the affected page with data in this server session first. "
                           "If it still fails, compare loopback and LAN results and check component routing.")
                return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8501", help="Dashboard base URL including any path prefix")
    parser.add_argument("--local-only", action="store_true", help="Skip all HTTP requests")
    parser.add_argument("--output", type=Path, help="Report file (default: a unique file in the temp directory)")
    args = parser.parse_args()
    try:
        url = urlsplit(args.url)
        _ = url.port  # Validate the port before issuing any requests.
    except ValueError as error:
        parser.error(str(error))
    if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.query or url.fragment:
        parser.error("Use an HTTP(S) dashboard base URL without credentials, query or fragment.")
    report = Report()
    report.add("INFO", f"{platform.system()} {platform.release()}, Python {platform.python_version()}, {sys.executable}")
    if sys.version_info < (3, 11):
        report.add("FAIL", "Flight-story requires Python 3.11 or later. Run this script with the dashboard interpreter.")
    for name in ("streamlit", "streamlit-aggrid", "pandas", "pyarrow", "python-decouple"):
        try:
            report.add("INFO", f"{name} {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            report.add("FAIL", f"{name} missing. Install its compatible wheel in the dashboard environment.")
    # Import in a separate process to check DLL loading and AgGrid's actual decouple setting.
    checks = [
        ("Dependency check", [sys.executable, "-m", "pip", "check"]),
        ("AgGrid import", [sys.executable, "-B", "-c",
                           "from importlib import import_module; import pyarrow.lib; "
                           "print('release' if import_module('st_aggrid.AgGrid')._RELEASE else 'development')"]),
    ]
    for label, command in checks:
        try:
            result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=60)
        except (OSError, subprocess.TimeoutExpired) as error:
            report.add("FAIL", f"{label}: {error}")
            continue
        if result.returncode:
            detail = (result.stdout.strip() or result.stderr.strip()).splitlines()
            report.add("FAIL", f"{label}: " + "\n".join(detail[-6:]))
        elif label == "AgGrid import" and result.stdout.strip() == "development":
            report.add("FAIL", "AGGRID_RELEASE is false in this environment. Remove the false setting from "
                       "the service environment or .env, restart the service and reload.")
        else:
            report.add("OK", f"{label}: {result.stdout.strip()}")
    report.add("INFO", f"Local MIME guesses: .js={mimetypes.guess_type('main.js')[0]}, "
               f".css={mimetypes.guess_type('main.css')[0]}")
    assets = local_assets(report)
    if not args.local_only and sys.version_info >= (3, 11):
        report.add("INFO", f"Checking {args.url} from this machine.")
        check_http(report, args.url.rstrip("/"), assets)
    if args.local_only or sys.version_info < (3, 11):
        report.add("NEXT", "Server delivery was skipped. Open the affected page, then rerun with --url.")
    else:
        report.add("NEXT", "If the grid still fails, compare the LAN and loopback URLs. In the affected "
                   "browser, reload with F12 open and record the first Console error plus the component "
                   "request status and Content-Type. Python cannot verify the browser handshake.")
    output = "\n".join(report.lines) + "\n"
    print(output.encode(sys.stdout.encoding or "utf-8", errors="backslashreplace").decode(sys.stdout.encoding or "utf-8"))
    try:
        if args.output:
            args.output.write_text(output, encoding="utf-8")
            destination = args.output
        else:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix="flight-story-aggrid-",
                                             suffix=".txt", delete=False) as stream:
                stream.write(output)
                destination = stream.name
        print(f"Report saved: {destination}")
    except OSError as error:
        print(f"Could not save report: {error}", file=sys.stderr)
        return 1
    return int(report.failed)


if __name__ == "__main__":
    sys.exit(main())
