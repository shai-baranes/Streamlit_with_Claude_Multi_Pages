"""Portable launcher; debug does not enable sample data or weaken isolation."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
from framework.config import MAX_UPLOAD_MB
from framework.cli import validate_csv_path, add_csv_arguments

def main():
    parser = argparse.ArgumentParser()
    # Optional positional path preserves the existing no-argument launch behavior.
    add_csv_arguments(parser)
    parser.add_argument('--debug', action='store_true', help='Foreground macOS/development logging')
    parser.add_argument('--sample', action='store_true', help='Offer explicit sample-data button')
    # Administration is a separate loopback listener inside the Streamlit process.
    parser.add_argument('--admin', action='store_true', help='Enable server-local session administration')
    parser.add_argument('--admin-port', type=int, default=8502)
    parser.add_argument('--port', type=int, default=8501)
    parser.add_argument('--address', default='0.0.0.0')
    args = parser.parse_args()
    if not 1 <= args.admin_port <= 65535 or (args.admin and args.admin_port == args.port):
        parser.error('Admin port must be 1–65535 and different from the dashboard port.')
    if args.csv_path and args.csv_file:
        parser.error('Supply either CSV_PATH or --csv_file, not both.')
    if args.criteria_suite is not None and not args.export_pages_html:
        parser.error('--criteria-suite requires --export-pages-html.')
    if args.export_pages_html and not (args.csv_file or args.csv_path):
        parser.error('--export-pages-html requires a startup CSV path.')
    try:
        source = args.csv_file or args.csv_path
        csv_path = validate_csv_path(source) if source else None
    except ValueError as error:
        parser.error(str(error))
    env = dict(os.environ, DASHBOARD_SAMPLE='1' if args.sample else '0')
    env.update(DASHBOARD_ADMIN='1' if args.admin else '0', DASHBOARD_ADMIN_PORT=str(args.admin_port))
    command = [sys.executable, '-m', 'streamlit', 'run', 'dashboard_server.py',
               f'--server.port={args.port}', f'--server.address={args.address}',
               '--server.headless=true', f'--server.maxUploadSize={MAX_UPLOAD_MB}',
               '--server.enableXsrfProtection=true', '--server.enableCORS=true',
               '--logger.level=' + ('debug' if args.debug else 'info')]
    if args.admin:
        command[2] = 'framework.admin_bootstrap'
        # The administration listener is loopback-only, so print the exact local or
        # SSH-tunnel destination instead of presenting it as a remote network URL.
        print(f'Server URL: http://127.0.0.1:{args.admin_port}', flush=True)
    # Resolve before changing cwd and forward after Streamlit's argument separator.
    application_args = []
    if csv_path is not None:
        application_args.extend(['--csv_file', str(csv_path)] if args.csv_file else [str(csv_path)])
    if args.parquet:
        application_args.extend(['--parquet', 'true'])
    if args.all_columns:
        application_args.append('--all-columns')
    if args.export_pages_html:
        application_args.append('--export-pages-html')
        if args.criteria_suite is not None:
            # Preserve the difference between an omitted option and a bare flag.
            application_args.append(f'--criteria-suite={args.criteria_suite}' if args.criteria_suite
                                    else '--criteria-suite')
    if application_args:
        command.extend(['--', *application_args])
    return subprocess.call(command, cwd=Path(__file__).parent, env=env)

if __name__ == '__main__':
    raise SystemExit(main())
