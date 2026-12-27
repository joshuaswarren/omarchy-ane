"""Contract tests for Reminders adapters, plus tests for the SQLite store.

Every test that takes `adapter` runs against each backend in the fixture. The
in-memory backend uses only the public interface and issues ids and revisions
in another format, so it stands in for EventKit and CalDAV.
"""

import sqlite3
import stat
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from connectors.reminders import (
    DEFAULT_LIST,
    Reminder,
    ReminderFields,
    ReminderNotFound,
    RemindersAdapter,
    RemindersError,
    RevisionConflict,
    SQLiteRemindersAdapter,
)

WHEN = datetime(2027, 1, 5, 9, 30, tzinfo=timezone(timedelta(hours=-6)))


class MemoryAdapter(RemindersAdapter):
    def __init__(self):
        self.items = {}
        self.writes = 0

    def _put(self, reminder_id, fields, created_at=None):
        self.writes += 1
        now = datetime.now(timezone.utc)
        etag = f'"etag-{self.writes}"'
        self.items[reminder_id] = Reminder(reminder_id, fields, created_at or now, now, etag)
        return self.items[reminder_id]

    def _check(self, reminder_id, expected):
        current = self.read(reminder_id)
        if expected is not None and expected != current.revision:
            raise RevisionConflict(reminder_id, expected, current.revision)
        return current

    def create(self, fields):
        return self._put(f"/tasks/{self.writes}.ics", fields)

    def read(self, reminder_id):
        if reminder_id not in self.items:
            raise ReminderNotFound(reminder_id)
        return self.items[reminder_id]

    def list_reminders(self, *, list_name=None, include_completed=True):
        return [
            item
            for item in self.items.values()
            if list_name in (None, item.fields.list_name)
            and (include_completed or not item.fields.completed)
        ]

    def update(self, reminder_id, fields, *, expected_revision=None):
        current = self._check(reminder_id, expected_revision)
        return self._put(reminder_id, fields, current.created_at)

    def delete(self, reminder_id, *, expected_revision=None):
        self._check(reminder_id, expected_revision)
        del self.items[reminder_id]


@pytest.fixture(params=["sqlite", "memory"])
def adapter(request, tmp_path):
    if request.param == "memory":
        yield MemoryAdapter()
    else:
        with SQLiteRemindersAdapter(tmp_path / "reminders.db") as store:
            yield store


def titles(reminders):
    return sorted(reminder.fields.title for reminder in reminders)


def test_create_uses_defaults(adapter):
    created = adapter.create(ReminderFields("Buy milk"))
    assert created.id and created.revision
    assert created.fields == ReminderFields("Buy milk", "", None, 0, DEFAULT_LIST, None)
    assert created.created_at == created.updated_at
    assert created.created_at.utcoffset() is not None


@pytest.mark.parametrize("due", [None, date(2027, 1, 5), WHEN])
def test_create_then_read_keeps_every_field(adapter, due):
    fields = ReminderFields("Café ☕", "line 1\nline 2", due, 1, "Home", WHEN)
    created = adapter.create(fields)
    read = adapter.read(created.id)
    assert read == created
    assert read.fields == fields
    assert type(read.fields.due) is type(due)


def test_create_gives_each_reminder_its_own_id(adapter):
    assert adapter.create(ReminderFields("Same")).id != adapter.create(ReminderFields("Same")).id


def test_list_filters(adapter):
    adapter.create(ReminderFields("open home", list_name="Home"))
    adapter.create(ReminderFields("done home", list_name="Home", completed_at=WHEN))
    adapter.create(ReminderFields("open work", list_name="Work"))
    assert titles(adapter.list_reminders()) == ["done home", "open home", "open work"]
    assert titles(adapter.list_reminders(list_name="Home")) == ["done home", "open home"]
    assert titles(adapter.list_reminders(include_completed=False)) == ["open home", "open work"]
    assert titles(adapter.list_reminders(list_name="Home", include_completed=False)) == [
        "open home"
    ]
    assert adapter.list_reminders(list_name="None such") == []


def test_update_replaces_fields_and_changes_revision(adapter):
    created = adapter.create(ReminderFields("Draft", "keep", date(2027, 1, 5)))
    other = adapter.create(ReminderFields("Other"))
    updated = adapter.update(created.id, replace(created.fields, title="Final", due=None))
    assert updated.fields == ReminderFields("Final", "keep")
    assert (updated.id, updated.created_at) == (created.id, created.created_at)
    assert updated.updated_at >= created.updated_at
    assert updated.revision != created.revision
    assert adapter.read(created.id) == updated
    assert adapter.read(other.id) == other


def test_update_completes_and_reopens(adapter):
    created = adapter.create(ReminderFields("Task"))
    done = adapter.update(created.id, replace(created.fields, completed_at=WHEN))
    assert done.fields.completed
    assert not adapter.update(done.id, replace(done.fields, completed_at=None)).fields.completed


def test_delete_removes_only_that_reminder(adapter):
    gone = adapter.create(ReminderFields("Gone"))
    kept = adapter.create(ReminderFields("Kept"))
    adapter.delete(gone.id)
    with pytest.raises(ReminderNotFound):
        adapter.read(gone.id)
    assert adapter.list_reminders() == [kept]


def test_missing_id_raises(adapter):
    for call in (
        lambda: adapter.read("missing"),
        lambda: adapter.update("missing", ReminderFields("x")),
        lambda: adapter.delete("missing"),
    ):
        with pytest.raises(ReminderNotFound) as caught:
            call()
        assert caught.value.reminder_id == "missing"


def test_stale_revision_changes_nothing(adapter):
    first = adapter.create(ReminderFields("v1"))
    second = adapter.update(first.id, ReminderFields("v2"), expected_revision=first.revision)
    with pytest.raises(RevisionConflict):
        adapter.update(first.id, ReminderFields("v3"), expected_revision=first.revision)
    with pytest.raises(RevisionConflict):
        adapter.delete(first.id, expected_revision=first.revision)
    assert adapter.read(first.id) == second
    adapter.delete(first.id, expected_revision=second.revision)
    assert adapter.list_reminders() == []


@pytest.mark.parametrize(
    "bad",
    [
        {"title": " "},
        {"list_name": ""},
        {"priority": -1},
        {"priority": 10},
        {"due": datetime(2027, 1, 5)},
        {"completed_at": datetime(2027, 1, 5)},
    ],
)
def test_invalid_fields_are_rejected(bad):
    with pytest.raises(ValueError):
        ReminderFields(**{"title": "ok", **bad})


def test_interface_cannot_be_instantiated():
    with pytest.raises(TypeError):
        RemindersAdapter()


def test_sqlite_keeps_data_after_reopen(tmp_path):
    path = tmp_path / "new" / "dir" / "reminders.db"
    with SQLiteRemindersAdapter(path) as store:
        created = store.create(ReminderFields("Persist", due=WHEN))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with SQLiteRemindersAdapter(path) as store:
        assert store.list_reminders() == [created]


def test_sqlite_two_connections_see_each_other(tmp_path):
    path = tmp_path / "reminders.db"
    with SQLiteRemindersAdapter(path) as one, SQLiteRemindersAdapter(path) as two:
        created = one.create(ReminderFields("Shared"))
        two.update(created.id, ReminderFields("Changed"))
        with pytest.raises(RevisionConflict):
            one.update(created.id, ReminderFields("Lost"), expected_revision=created.revision)
        assert one.read(created.id).fields.title == "Changed"


def test_sqlite_refuses_a_newer_schema(tmp_path):
    path = tmp_path / "reminders.db"
    db = sqlite3.connect(path)
    db.execute("PRAGMA user_version = 99")
    db.close()
    with pytest.raises(RemindersError, match="99"):
        SQLiteRemindersAdapter(path)
