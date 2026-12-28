from dataclasses import replace
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.database import AssignmentNotFoundError, Database, DuplicateAssignmentError
from app.models import Assignment, Source, Status

NOW = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)


def sample(**changes):
    return Assignment(**(dict(course="Synthetic CS", title="Practice task", deadline=NOW) | changes))


def test_initialization(database):
    assert database.path.is_file()
    database.initialize()
    assert database.list_assignments() == []


def test_create_read_and_persistence(database):
    record = database.create_assignment(sample(teacher="Test teacher", description="Synthetic only",
        uploaded_at=NOW - timedelta(days=1), lms_url="https://example.invalid/task",
        source=Source.GMAIL, external_message_id="synthetic-001"))
    assert record.id is not None
    assert database.get_assignment(record.id) == record
    assert Database(database.path).get_assignment(record.id) == record
    assert record.created_at.tzinfo is not None
    assert database.assignment_exists(sample())
    assert database.get_assignment(99999) is None


def test_external_identifier_duplicate(database):
    database.create_assignment(sample(source="gmail", external_message_id=" abc "))
    duplicate = sample(source="gmail", external_message_id="abc", title="Changed title",
                       deadline=NOW + timedelta(days=1))
    assert database.assignment_exists(duplicate)
    with pytest.raises(DuplicateAssignmentError):
        database.create_assignment(duplicate)
    # External IDs belong to their source namespace.
    database.create_assignment(replace(duplicate, source=Source.LMS))


@pytest.mark.parametrize("deadline", [NOW, None])
def test_natural_key_duplicate(database, deadline):
    database.create_assignment(sample(deadline=deadline))
    equivalent = deadline.astimezone(ZoneInfo("Asia/Karachi")) if deadline else None
    duplicate = sample(course="  synthetic   CS ", title="PRACTICE task", deadline=equivalent,
                       source="lms", external_message_id="another-source")
    assert database.assignment_exists(duplicate)
    with pytest.raises(DuplicateAssignmentError):
        database.create_assignment(duplicate)
    assert len(database.list_assignments()) == 1


def test_distinct_deadlines_and_blank_identifier(database):
    database.create_assignment(sample(external_message_id=" "))
    record = sample(deadline=NOW + timedelta(days=1))
    assert not database.assignment_exists(record)
    database.create_assignment(record)
    assert len(database.list_assignments()) == 2


def test_status_filter(database):
    first = database.create_assignment(sample())
    second = database.create_assignment(sample(title="Other", status=Status.IN_PROGRESS))
    assert database.list_by_status("NEW") == [first]
    assert database.list_assignments(Status.IN_PROGRESS) == [second]
    with pytest.raises(ValueError):
        database.list_by_status("INVALID")


def test_update(database):
    record = database.create_assignment(sample())
    updated = database.update_assignment(record.id, title="Edited", status="REVIEWED",
                                         needs_review=False, deadline=None)
    assert updated.title == "Edited"
    assert updated.status is Status.REVIEWED
    assert updated.needs_review is False
    assert updated.deadline is None
    assert updated.created_at == record.created_at
    assert updated.updated_at >= record.updated_at
    assert database.get_assignment(record.id) == updated
    with pytest.raises(ValueError):
        database.update_assignment(record.id, id=100)
    with pytest.raises(AssignmentNotFoundError):
        database.update_assignment(9999, title="Missing")


def test_duplicate_update_rolls_back(database):
    first = database.create_assignment(sample())
    second = database.create_assignment(sample(title="Second"))
    with pytest.raises(DuplicateAssignmentError):
        database.update_assignment(second.id, title=first.title)
    assert database.get_assignment(second.id) == second


def test_mark_submitted(database):
    record = database.create_assignment(sample())
    assert database.mark_submitted(record.id).status is Status.SUBMITTED
    assert database.get_assignment(record.id).status is Status.SUBMITTED
    with pytest.raises(AssignmentNotFoundError):
        database.mark_submitted(9999)


def test_overdue_and_upcoming(database):
    past = NOW - timedelta(seconds=1)
    for status in Status:
        database.create_assignment(sample(title=status.value, deadline=past, status=status))
    at_deadline = database.create_assignment(sample(title="At deadline"))
    future = database.create_assignment(sample(title="Future", deadline=NOW + timedelta(days=1)))
    unknown = database.create_assignment(sample(title="Unknown", deadline=None))
    assert database.mark_overdue(NOW.astimezone(ZoneInfo("Asia/Karachi"))) == 4
    assert len(database.list_by_status(Status.OVERDUE)) == 5
    assert len(database.list_by_status(Status.SUBMITTED)) == 1
    assert database.mark_overdue(NOW) == 0
    assert database.upcoming(NOW) == [at_deadline, future]
    assert database.get_assignment(unknown.id).status is Status.NEW


def test_delete(database):
    record = database.create_assignment(sample())
    assert database.delete_assignment(record.id)
    assert database.get_assignment(record.id) is None
    assert not database.assignment_exists(record)
    assert not database.delete_assignment(record.id)


@pytest.mark.parametrize("changes", [
    {"deadline": datetime(2030, 1, 1)}, {"uploaded_at": datetime(2030, 1, 1)},
    {"course": " "}, {"title": ""}, {"status": "INVALID"},
    {"source": "INVALID"}, {"needs_review": "false"}, {"created_at": None},
])
def test_invalid_model(changes):
    with pytest.raises(ValueError):
        sample(**changes)


def test_naive_overdue_clock_rejected(database):
    with pytest.raises(ValueError):
        database.mark_overdue(datetime(2030, 1, 1))


def test_legacy_single_student_database_requires_explicit_upgrade(tmp_path):
    import sqlite3

    path = tmp_path / "legacy.db"

    with sqlite3.connect(path) as connection:
        connection.executescript("""
            CREATE TABLE assignments (
                id INTEGER PRIMARY KEY,
                course TEXT NOT NULL,
                title TEXT NOT NULL,
                teacher TEXT NOT NULL,
                description TEXT NOT NULL,
                uploaded_at TEXT,
                deadline TEXT,
                lms_url TEXT,
                source TEXT NOT NULL
                    CHECK(source IN ('gmail', 'lms', 'manual')),
                external_message_id TEXT,
                status TEXT NOT NULL
                    CHECK(status IN (
                        'NEW', 'REVIEWED', 'IN_PROGRESS',
                        'READY_TO_SUBMIT', 'SUBMITTED', 'OVERDUE'
                    )),
                needs_review INTEGER NOT NULL
                    CHECK(needs_review IN (0, 1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                course_key TEXT NOT NULL,
                title_key TEXT NOT NULL,
                deadline_key TEXT NOT NULL,
                UNIQUE(course_key, title_key, deadline_key)
            );

            CREATE TABLE gmail_messages (
                message_id TEXT PRIMARY KEY,
                assignment_id INTEGER REFERENCES assignments(id)
                    ON DELETE SET NULL,
                subject TEXT NOT NULL,
                sender TEXT NOT NULL,
                received_at TEXT,
                outcome TEXT NOT NULL
                    CHECK(outcome IN ('created', 'duplicate', 'ignored')),
                processed_at TEXT NOT NULL,
                notified_at TEXT
            );

            INSERT INTO assignments VALUES (
                42, 'Synthetic CS', 'Legacy assignment',
                'Test teacher', 'Synthetic test record',
                NULL, NULL, NULL, 'manual', NULL,
                'NEW', 1, '2030-01-01', '2030-01-01',
                'synthetic cs', 'legacy assignment', ''
            );

            INSERT INTO gmail_messages VALUES (
                'legacy-message-001', 42, 'Synthetic subject',
                'sender@example.invalid', NULL, 'created',
                '2030-01-01', NULL
            );
        """)

    with pytest.raises(RuntimeError, match="database-upgrade"):
        Database(path)

    with sqlite3.connect(path) as connection:
        assignment = connection.execute(
            "SELECT id, title FROM assignments WHERE id = 42"
        ).fetchone()
        message = connection.execute(
            "SELECT message_id, assignment_id FROM gmail_messages"
        ).fetchone()
        students_table = connection.execute("""
            SELECT name FROM sqlite_master
            WHERE type = 'table' AND name = 'students'
        """).fetchone()

    assert assignment == (42, "Legacy assignment")
    assert message == ("legacy-message-001", 42)
    assert students_table is None
