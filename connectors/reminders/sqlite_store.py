"""Local-first Reminders storage in one SQLite file. It needs no network or account."""

from __future__ import annotations

import os
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

from .adapter import (
    ReminderNotFound,
    RemindersAdapter,
    RemindersError,
    RevisionConflict,
)
from .model import Reminder, ReminderFields

SCHEMA_VERSION = 1

_CREATE_TABLE = """
CREATE TABLE reminders (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    notes        TEXT NOT NULL,
    due          TEXT,
    priority     INTEGER NOT NULL,
    list_name    TEXT NOT NULL,
    completed_at TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    revision     INTEGER NOT NULL
)
"""


def _to_text(value: date | datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _parse_due(text: str | None) -> date | datetime | None:
    if text is None:
        return None
    return datetime.fromisoformat(text) if "T" in text else date.fromisoformat(text)


def _field_values(fields: ReminderFields) -> dict[str, str | int | None]:
    return {
        "title": fields.title,
        "notes": fields.notes,
        "due": _to_text(fields.due),
        "priority": fields.priority,
        "list_name": fields.list_name,
        "completed_at": _to_text(fields.completed_at),
    }


def _from_row(row: sqlite3.Row) -> Reminder:
    completed_at = row["completed_at"]
    return Reminder(
        id=row["id"],
        fields=ReminderFields(
            title=row["title"],
            notes=row["notes"],
            due=_parse_due(row["due"]),
            priority=row["priority"],
            list_name=row["list_name"],
            completed_at=None if completed_at is None else datetime.fromisoformat(completed_at),
        ),
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
        revision=str(row["revision"]),
    )


class SQLiteRemindersAdapter(RemindersAdapter):
    """Reminders in the SQLite file at `path`, which is created if missing.

    Several processes may open the same file. One instance belongs to the
    thread that made it.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite would create the file with the umask's mode; reminders are private.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        self._db = sqlite3.connect(path, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._prepare_schema()
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> SQLiteRemindersAdapter:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def create(self, fields: ReminderFields) -> Reminder:
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "id": str(uuid.uuid4()),
            **_field_values(fields),
            "created_at": now,
            "updated_at": now,
            "revision": 1,
        }
        columns = ", ".join(row)
        values = ", ".join(f":{name}" for name in row)
        with self._write():
            self._db.execute(f"INSERT INTO reminders ({columns}) VALUES ({values})", row)
            return self.read(row["id"])

    def read(self, reminder_id: str) -> Reminder:
        row = self._db.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        if row is None:
            raise ReminderNotFound(reminder_id)
        return _from_row(row)

    def list_reminders(
        self, *, list_name: str | None = None, include_completed: bool = True
    ) -> list[Reminder]:
        rows = self._db.execute(
            "SELECT * FROM reminders"
            " WHERE (:list_name IS NULL OR list_name = :list_name)"
            " AND (:include_completed OR completed_at IS NULL)"
            " ORDER BY created_at, id",
            {"list_name": list_name, "include_completed": include_completed},
        )
        return [_from_row(row) for row in rows]

    def update(
        self,
        reminder_id: str,
        fields: ReminderFields,
        *,
        expected_revision: str | None = None,
    ) -> Reminder:
        values = _field_values(fields)
        assignments = ", ".join(f"{name} = :{name}" for name in values)
        with self._write():
            self._check_revision(reminder_id, expected_revision)
            self._db.execute(
                f"UPDATE reminders SET {assignments}, updated_at = :updated_at,"
                " revision = revision + 1 WHERE id = :id",
                {
                    **values,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "id": reminder_id,
                },
            )
            return self.read(reminder_id)

    def delete(self, reminder_id: str, *, expected_revision: str | None = None) -> None:
        with self._write():
            self._check_revision(reminder_id, expected_revision)
            self._db.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))

    def _check_revision(self, reminder_id: str, expected: str | None) -> None:
        actual = self.read(reminder_id).revision
        if expected is not None and expected != actual:
            raise RevisionConflict(reminder_id, expected, actual)

    @contextmanager
    def _write(self) -> Iterator[None]:
        # IMMEDIATE takes the write lock before the revision check, so another
        # process cannot write between the check and the change.
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        self._db.execute("COMMIT")

    def _prepare_schema(self) -> None:
        with self._write():
            version = self._db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                self._db.execute(_CREATE_TABLE)
                self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            elif version != SCHEMA_VERSION:
                raise RemindersError(
                    f"store has schema version {version}; this code supports {SCHEMA_VERSION}"
                )
