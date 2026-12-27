"""The interface every Reminders backend implements."""

from __future__ import annotations

from abc import ABC, abstractmethod

from .model import Reminder, ReminderFields


class RemindersError(Exception):
    """Base class for errors an adapter raises."""


class ReminderNotFound(RemindersError):
    def __init__(self, reminder_id: str) -> None:
        super().__init__(f"no reminder with id {reminder_id!r}")
        self.reminder_id = reminder_id


class RevisionConflict(RemindersError):
    """The reminder changed after the caller read it."""

    def __init__(self, reminder_id: str, expected: str, actual: str | None = None) -> None:
        found = "" if actual is None else f", found {actual!r}"
        super().__init__(f"reminder {reminder_id!r}: expected revision {expected!r}{found}")
        self.reminder_id = reminder_id
        self.expected = expected
        self.actual = actual


class RemindersAdapter(ABC):
    """Create, read, update and delete reminders in one backend.

    The backend assigns ids and revisions, so an EventKit item identifier or a
    CalDAV resource name and ETag fit without a change here. A write that gets
    `expected_revision` must fail with `RevisionConflict` if the stored revision
    differs; without it the write is unconditional.

    `tests/test_reminders.py` holds the contract tests. A new backend adds
    itself to the `adapter` fixture there.
    """

    @abstractmethod
    def create(self, fields: ReminderFields) -> Reminder:
        """Store a new reminder and return it with its id and revision."""

    @abstractmethod
    def read(self, reminder_id: str) -> Reminder:
        """Return one reminder, or raise `ReminderNotFound`."""

    @abstractmethod
    def list_reminders(
        self, *, list_name: str | None = None, include_completed: bool = True
    ) -> list[Reminder]:
        """Return matching reminders in no guaranteed order."""

    @abstractmethod
    def update(
        self,
        reminder_id: str,
        fields: ReminderFields,
        *,
        expected_revision: str | None = None,
    ) -> Reminder:
        """Replace all caller fields, or raise `ReminderNotFound`.

        To change one field, pass `dataclasses.replace(reminder.fields, ...)`.
        """

    @abstractmethod
    def delete(self, reminder_id: str, *, expected_revision: str | None = None) -> None:
        """Remove a reminder, or raise `ReminderNotFound`."""
