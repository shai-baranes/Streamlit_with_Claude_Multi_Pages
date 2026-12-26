"""Shared suite definitions. Verification results stay in session state."""
from contextlib import closing, contextmanager
from dataclasses import asdict
from hmac import compare_digest
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from framework.criteria import Criterion, STARTER, Suite, name_value, validate_suite

STORE_PATH = Path(__file__).resolve().parent.parent / "local_data" / "criteria_suites.sqlite3"
PASSWORD_PATH = STORE_PATH.parent.parent / "criteria_password.txt"


class SuiteError(ValueError):
    pass


def deletion_password():
    """An absent or invalid password file enables confirmation-only deletion."""
    try:
        lines = PASSWORD_PATH.read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        return None
    return lines[0] if len(lines) == 1 and lines[0].strip() else None


def authorize_deletion(password, expected_protection):
    # Read again at submission, so an open dialog cannot use an old password.
    current = deletion_password()
    if (current is not None) != expected_protection:
        raise SuiteError("Password protection changed. Please review and confirm again.")
    if current is not None and not compare_digest(password.encode("utf-8"), current.encode("ascii")):
        raise SuiteError("Incorrect deletion password.")


class SuiteStore:
    def __init__(self, path=None):
        self.path = STORE_PATH if path is None else Path(path)

    @contextmanager
    def connect(self, *, write=False):
        try:
            if write:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            mode = "rwc" if write else "ro"
            with closing(sqlite3.connect(self.path.resolve().as_uri() + f"?mode={mode}",
                                         uri=True, timeout=2)) as db, db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""
                        CREATE TABLE IF NOT EXISTS suites (
                            id TEXT PRIMARY KEY, revision INTEGER NOT NULL,
                            name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
                            criteria TEXT NOT NULL
                        )
                    """)
                yield db
        except sqlite3.IntegrityError as error:
            raise SuiteError("A suite with this name already exists.") from error
        except (OSError, sqlite3.Error) as error:
            raise SuiteError("Unable to access the shared suite store. Check the server's local_data directory.") from error

    def _exists(self):
        try:
            self.path.stat()
        except FileNotFoundError:
            return False
        except OSError as error:
            raise SuiteError("Unable to read the shared suite store.") from error
        return True

    def names(self) -> list[str]:
        """Keep the export picker independent of the size of the saved rules."""
        if not self._exists():
            return []
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT name FROM suites ORDER BY name_key")]

    def definitions(self):
        """Snapshot the saved rows so batch exports can handle each definition independently."""
        if not self._exists():
            return []
        with self.connect() as db:
            return db.execute("SELECT id, revision, name, criteria FROM suites ORDER BY name_key").fetchall()

    @staticmethod
    def decode(id_, revision, name, payload) -> Suite:
        try:
            rules = json.loads(payload)
            if not isinstance(rules, list):
                raise ValueError("Expected a list of criteria.")
            return Suite(id_, revision, name, validate_suite(name, [Criterion(**rule) for rule in rules]))
        except (ValueError, TypeError, AttributeError) as error:
            raise SuiteError("The shared suite store contains an invalid definition.") from error

    def list(self) -> list[Suite]:
        return [self.decode(*row) for row in self.definitions()]

    def save(self, name, criteria, *, previous: Suite | None = None) -> Suite:
        name = name_value(name)
        if name.casefold() == STARTER.name.casefold() or (previous and previous.id == STARTER.id):
            raise SuiteError("Choose a different name for your shared suite.")
        criteria = validate_suite(name, criteria)
        payload = json.dumps([asdict(rule) for rule in criteria])
        with self.connect(write=True) as db:
            if previous is None:
                id_, revision = uuid4().hex, 1
                db.execute("INSERT INTO suites VALUES (?, ?, ?, ?, ?)",
                           (id_, revision, name, name.casefold(), payload))
            else:
                id_, revision = previous.id, previous.revision + 1
                cursor = db.execute("""
                    UPDATE suites SET revision = ?, name = ?, name_key = ?, criteria = ?
                    WHERE id = ? AND revision = ?
                """, (revision, name, name.casefold(), payload, id_, previous.revision))
                if cursor.rowcount != 1:
                    raise SuiteError("This suite changed. Reload the saved suite before updating it.")
        return Suite(id_, revision, name, criteria)

    def delete(self, suite):
        if suite.id == STARTER.id:
            raise SuiteError("The built-in suite cannot be deleted.")
        with self.connect(write=True) as db:
            cursor = db.execute("DELETE FROM suites WHERE id = ? AND revision = ?",
                                (suite.id, suite.revision))
            if cursor.rowcount != 1:
                raise SuiteError("This suite changed or was deleted. Reload before deleting it.")
