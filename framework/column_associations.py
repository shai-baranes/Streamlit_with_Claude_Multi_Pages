"""Shared, offline column associations. Only explicitly saved names leave a session."""

from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from uuid import uuid4


STORE_PATH = Path(__file__).resolve().parent.parent / "local_data" / "column_associations.sqlite3"


class AssociationError(ValueError):
    """An association error suitable for display in the editor."""


@dataclass(frozen=True)
class Association:
    id: str
    revision: int
    keys: tuple[str, ...]
    columns: tuple[str, ...]


def association_values(keys, columns):
    if not isinstance(keys, (list, tuple)) or any(not isinstance(key, str) for key in keys):
        raise AssociationError("Enter one or more search keys.")
    # Treat case variants of a key as duplicates while preserving its display spelling.
    unique_keys = {}
    for key in keys:
        key = key.strip()
        if not key or not key.isprintable() or "," in key:
            raise AssociationError("Enter nonempty, printable search keys separated by commas.")
        unique_keys.setdefault(key.casefold(), key)
    if not unique_keys:
        raise AssociationError("Enter at least one search key.")
    if (not isinstance(columns, (list, tuple)) or not columns
            or any(not isinstance(name, str) or not name.strip() for name in columns)):
        raise AssociationError("Choose or type at least one nonempty column name.")
    # CSV header identity includes capitalization and whitespace.
    return tuple(unique_keys.values()), tuple(dict.fromkeys(columns))


def _signature(keys, columns):
    return json.dumps([sorted(key.casefold() for key in keys), sorted(columns)])


def requires_confirmation(previous, keys, columns):
    return previous is not None and (
        not set(previous.keys).issubset(keys) or not set(previous.columns).issubset(columns)
    )


def _authorize(password, expected_protection):
    # Reuse the criteria password and its current-file check, including the warning fallback.
    from framework.criteria_store import SuiteError, authorize_deletion

    if expected_protection is None:
        raise AssociationError("Confirm the protected change before saving.")
    try:
        authorize_deletion(password, expected_protection)
    except SuiteError as error:
        raise AssociationError(str(error)) from error


class AssociationStore:
    def __init__(self, path=None):
        self.path = STORE_PATH if path is None else Path(path)

    @contextmanager
    def _connect(self, *, write=False, create=False):
        try:
            if create:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            mode = "rwc" if create else "rw" if write else "ro"
            with closing(sqlite3.connect(self.path.resolve().as_uri() + f"?mode={mode}",
                                         uri=True, timeout=2)) as db, db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if create and version == 0 and self.path.stat().st_size == 0:
                    db.execute("""
                        CREATE TABLE associations (
                            id TEXT PRIMARY KEY,
                            revision INTEGER NOT NULL,
                            keys_json TEXT NOT NULL,
                            columns_json TEXT NOT NULL,
                            signature TEXT NOT NULL UNIQUE
                        )
                    """)
                    db.execute("PRAGMA user_version = 1")
                elif version != 1:
                    raise AssociationError("Unsupported dictionary file. Ask the server operator to check or restore it.")
                yield db
        except sqlite3.IntegrityError as error:
            raise AssociationError("A row with these keys and columns already exists.") from error
        except (OSError, sqlite3.Error) as error:
            raise AssociationError(
                "Unable to access the shared dictionary. Retry or ask the server operator to check local_data."
            ) from error

    @staticmethod
    def _decode(row):
        id_, revision, keys_json, columns_json, signature = row
        try:
            keys, columns = association_values(json.loads(keys_json), json.loads(columns_json))
            if (not id_ or type(revision) is not int or revision < 1
                    or signature != _signature(keys, columns)):
                raise ValueError("Invalid dictionary metadata")
        except (ValueError, TypeError) as error:
            raise AssociationError("Invalid saved dictionary row. Ask the server operator to restore it.") from error
        return Association(id_, revision, keys, columns)

    def list(self):
        try:
            self.path.stat()
        except FileNotFoundError:
            return []
        except OSError as error:
            raise AssociationError("Unable to read the shared dictionary.") from error
        with self._connect() as db:
            return [self._decode(row) for row in db.execute(
                "SELECT id, revision, keys_json, columns_json, signature FROM associations ORDER BY rowid"
            )]

    def _current(self, db, previous):
        row = db.execute(
            "SELECT id, revision, keys_json, columns_json, signature FROM associations WHERE id = ?",
            (previous.id,),
        ).fetchone()
        if row is None or row[1] != previous.revision:
            raise AssociationError("This row changed or was deleted. Reload the row before saving.")
        return self._decode(row)

    def save(self, keys, columns, *, previous=None, password="", expected_protection=None):
        keys, columns = association_values(keys, columns)
        values = (json.dumps(keys), json.dumps(columns), _signature(keys, columns))
        with self._connect(write=True, create=previous is None) as db:
            if previous is None:
                id_, revision = uuid4().hex, 1
                db.execute(
                    "INSERT INTO associations (id, revision, keys_json, columns_json, signature) VALUES (?, ?, ?, ?, ?)",
                    (id_, revision, *values),
                )
            else:
                current = self._current(db, previous)
                if requires_confirmation(current, keys, columns):
                    _authorize(password, expected_protection)
                if (keys, columns) == (current.keys, current.columns):
                    return current
                id_, revision = current.id, current.revision + 1
                db.execute(
                    "UPDATE associations SET revision = ?, keys_json = ?, columns_json = ?, signature = ? WHERE id = ?",
                    (revision, *values, id_),
                )
        return Association(id_, revision, keys, columns)

    def delete(self, previous, *, password="", expected_protection=None):
        with self._connect(write=True) as db:
            self._current(db, previous)
            _authorize(password, expected_protection)
            db.execute("DELETE FROM associations WHERE id = ?", (previous.id,))


def search_columns(rows, query):
    """Union matching rows directly, without following links through other rows."""
    query = query.strip().casefold()
    if not query:
        return ()
    return tuple(dict.fromkeys(
        column
        for row in rows if any(query in key.casefold() for key in row.keys)
        for column in row.columns
    ))


@dataclass(frozen=True)
class Matches:
    loaded: tuple[str, ...]
    unloaded: tuple[str, ...]
    missing: tuple[str, ...]
    ambiguous: tuple[tuple[str, tuple[str, ...]], ...]


def resolve_columns(names, headers, loaded, choices=None):
    """Resolve against the complete header before considering the current projection."""
    exact = set(headers)
    loaded = set(loaded)
    folded = defaultdict(list)
    for header in headers:
        folded[header.casefold()].append(header)
    choices = choices or {}
    found, missing, ambiguous = {}, [], []
    for name in names:
        if name in exact:
            found[name] = None
            continue
        candidates = folded.get(name.casefold(), [])
        if not candidates:
            missing.append(name)
        elif len(candidates) == 1:
            found[candidates[0]] = None
        elif choices.get(name) in candidates:
            found[choices[name]] = None
        else:
            ambiguous.append((name, tuple(candidates)))
    return Matches(
        tuple(name for name in found if name in loaded),
        tuple(name for name in found if name not in loaded),
        tuple(missing),
        tuple(ambiguous),
    )
