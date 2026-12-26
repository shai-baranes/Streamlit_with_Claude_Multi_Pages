"""Optional server-local CSV argument shared by both launch methods."""
from dataclasses import dataclass
from pathlib import Path
import sys
import argparse


@dataclass(frozen=True)
class StartupCSVOptions:
    path: Path | None
    load_all: bool = False
    auto_apply: bool = False
    parquet: bool = False
    all_columns: bool = False
    export_pages_html: bool = False
    export_parent: Path | None = None
    # None reads the server default. A bare option selects every suite.
    criteria_suite: str | None = None

# the value is probably the path input into the CLI cmd line
def validate_csv_path(value):
    path = Path(value).expanduser().resolve()
    if path.suffix.lower() != '.csv':
        raise ValueError('The startup file must have a .csv extension.')
    if not path.is_file():
        raise ValueError(f'CSV file not found or not a regular file: {path}')
    return path


def startup_csv_options(*, validate_path=True):
    # Only inspect application arguments, never a hosting process's unrelated argv.
    entry = Path(sys.argv[0]).name
    if entry not in {'Load CSV.py', 'Load CSV_2.py', 'dashboard_server.py'}:
        return StartupCSVOptions(None)
    parser = _ApplicationParser(add_help=False, allow_abbrev=False)
    add_csv_arguments(parser, direct=entry != 'dashboard_server.py')
    parser.add_argument('--load-all', action='store_true')
    args = parser.parse_args(sys.argv[1:])
    export_parent = args.export_pages_html if isinstance(args.export_pages_html, Path) else None
    # A bare flag could already precede the positional startup CSV.
    if (export_parent is not None and export_parent.suffix.lower() == '.csv'
            and not (args.csv_path or args.csv_file)):
        args.csv_path = str(export_parent)
        export_parent = None
    if sys.argv[1:].count('--load-all') > 1:
        raise ValueError('Supply --load-all only once.')
    if args.csv_path and args.csv_file:
        raise ValueError('Supply either CSV_PATH or --csv_file, not both.')
    if args.load_all and args.csv_file:
        raise ValueError('--load-all cannot be combined with --csv_file.')
    if args.load_all and not args.csv_path:
        raise ValueError('--load-all requires a CSV path after Streamlit\'s -- separator.')
    source = args.csv_file or args.csv_path
    if args.criteria_suite is not None and not args.export_pages_html:
        raise ValueError('--criteria-suite requires --export-pages-html.')
    if args.export_pages_html and not source:
        raise ValueError('--export-pages-html requires a startup CSV path.')
    path = None
    if source:
        path = validate_csv_path(source) if validate_path else Path(source)
    return StartupCSVOptions(
        path=path,
        load_all=args.load_all,
        auto_apply=args.csv_file is not None,
        parquet=args.parquet,
        all_columns=args.all_columns,
        export_pages_html=bool(args.export_pages_html),
        export_parent=export_parent,
        criteria_suite=args.criteria_suite,
    )


class _ApplicationParser(argparse.ArgumentParser):
    def error(self, message):
        # In-app argument errors must leave the upload UI available.
        raise ValueError(message)


def parse_boolean(value):
    if value.lower() not in {'true', 'false'}:
        raise argparse.ArgumentTypeError('Expected true or false.')
    return value.lower() == 'true'


def add_csv_arguments(parser, *, direct=False):
    """Share CSV options while allowing an output parent only on direct launches."""
    parser.add_argument('csv_path', nargs='?', help='Server-local CSV to stage in each new session')
    parser.add_argument('--csv_file', metavar='PATH', help='Automatically apply always-loaded columns and the full available time interval')
    parser.add_argument('--all-columns', action='store_true',
                        help='Treat every column in each CSV as always loaded')
    parser.add_argument('--criteria-suite', nargs='?', const='', metavar='NAME',
                        help='With --export-pages-html, verify NAME or all suites if given without a name')
    if direct:
        parser.add_argument('--export-pages-html', nargs='?', const=True, type=Path, metavar='PARENT',
                            help='Export supported pages under PARENT or beside the startup CSV')
    else:
        parser.add_argument('--export-pages-html', action='store_true',
                            help='Export supported pages beside the startup CSV after its first successful import')
    parser.add_argument('--parquet', type=parse_boolean, default=False, metavar='true|false',
                        help='Initial experimental Parquet checkbox value (default: false)')


def startup_csv_argument():
    """Compatibility view used by callers that need only the optional path."""
    return startup_csv_options().path
