"""Reminder values shared by every backend."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

DEFAULT_LIST = "Reminders"


def _require_aware(name: str, value: datetime) -> None:
    if value.utcoffset() is None:
        raise ValueError(f"{name} must have a timezone")


@dataclass(frozen=True)
class ReminderFields:
    """The part of a reminder that a caller sets.

    `due` is a `date` for an all-day reminder and a timezone-aware `datetime`
    for a timed one. `priority` uses the scale EventKit and iCalendar share:
    0 is none, 1 is highest, 9 is lowest.
    """

    title: str
    notes: str = ""
    due: date | datetime | None = None
    priority: int = 0
    list_name: str = DEFAULT_LIST
    completed_at: datetime | None = None

    def __post_init__(self) -> None:
        if not self.title.strip():
            raise ValueError("title must not be empty")
        if not self.list_name.strip():
            raise ValueError("list_name must not be empty")
        if not 0 <= self.priority <= 9:
            raise ValueError("priority must be from 0 to 9")
        if isinstance(self.due, datetime):
            _require_aware("due", self.due)
        if self.completed_at is not None:
            _require_aware("completed_at", self.completed_at)

    @property
    def completed(self) -> bool:
        return self.completed_at is not None


@dataclass(frozen=True)
class Reminder:
    """A stored reminder: caller fields plus what the backend assigns.

    `id` and `revision` are opaque. Only the backend that issued them can
    interpret them; callers may only compare them for equality.
    """

    id: str
    fields: ReminderFields
    created_at: datetime
    updated_at: datetime
    revision: str
