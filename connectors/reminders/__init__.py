"""Reminders connector: a backend-neutral CRUD interface and a local SQLite store."""

from .adapter import (
    ReminderNotFound,
    RemindersAdapter,
    RemindersError,
    RevisionConflict,
)
from .model import DEFAULT_LIST, Reminder, ReminderFields
from .sqlite_store import SQLiteRemindersAdapter

__all__ = [
    "DEFAULT_LIST",
    "Reminder",
    "ReminderFields",
    "ReminderNotFound",
    "RemindersAdapter",
    "RemindersError",
    "RevisionConflict",
    "SQLiteRemindersAdapter",
]
