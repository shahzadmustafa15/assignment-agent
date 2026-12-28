
import sqlite3

import pytest

from app.database_migrations import (
    DatabaseMigrationError,
    upgrade_legacy_database,
)


def create_legacy_database(path):
    """Create a realistic single-student database for migration tests."""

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
                status TEXT NOT NULL CHECK(status IN (
                    'NEW','REVIEWED','IN_PROGRESS',
                    'READY_TO_SUBMIT','SUBMITTED','OVERDUE'
                )),
                needs_review INTEGER NOT NULL
                    CHECK(needs_review IN (0,1)),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                course_key TEXT NOT NULL,
                title_key TEXT NOT NULL,
                deadline_key TEXT NOT NULL,
                UNIQUE(course_key, title_key, deadline_key)
            );

            CREATE UNIQUE INDEX assignment_external_id
                ON assignments(source, external_message_id)
                WHERE external_message_id IS NOT NULL;

            CREATE INDEX assignment_status_deadline
                ON assignments(status, deadline);

            CREATE TABLE gmail_messages (
                message_id TEXT PRIMARY KEY,
                assignment_id INTEGER
                    REFERENCES assignments(id) ON DELETE SET NULL,
                subject TEXT NOT NULL,
                sender TEXT NOT NULL,
                received_at TEXT,
                outcome TEXT NOT NULL
                    CHECK(outcome IN ('created', 'duplicate', 'ignored')),
                processed_at TEXT NOT NULL,
                notified_at TEXT
            );

            CREATE TABLE lms_records (
                assignment_id INTEGER PRIMARY KEY
                    REFERENCES assignments(id) ON DELETE CASCADE,
                course TEXT NOT NULL,
                title TEXT NOT NULL,
                deadline TEXT,
                notify_pending INTEGER NOT NULL DEFAULT 0,
                notified_at TEXT
            );

            CREATE TABLE notification_events (
                event_key TEXT NOT NULL,
                assignment_id INTEGER
                    REFERENCES assignments(id) ON DELETE CASCADE,
                channel TEXT NOT NULL CHECK(channel = 'gmail'),
                event_type TEXT NOT NULL CHECK(event_type IN (
                    'NEW_ASSIGNMENT',
                    'DUE_TOMORROW',
                    'DUE_TODAY',
                    'LMS_AUTH_EXPIRED'
                )),
                deadline TEXT NOT NULL DEFAULT '',
                state TEXT NOT NULL DEFAULT 'pending'
                    CHECK(state IN (
                        'pending','attempted','sent','failed','cancelled'
                    )),
                attempted_at TEXT,
                sent_at TEXT,
                PRIMARY KEY(event_key, channel)
            );

            CREATE TABLE reminder_events (
                assignment_id INTEGER NOT NULL
                    REFERENCES assignments(id) ON DELETE CASCADE,
                deadline TEXT NOT NULL,
                reminder_type TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY(assignment_id, deadline, reminder_type)
            );

            CREATE TABLE reminder_events_legacy (
                assignment_id INTEGER NOT NULL
                    REFERENCES assignments(id) ON DELETE CASCADE,
                deadline TEXT NOT NULL,
                reminder_type TEXT NOT NULL,
                sent_at TEXT NOT NULL
            );

            INSERT INTO assignments VALUES (
                42,
                'Artificial Intelligence Lab',
                'Legacy assignment',
                'Test Teacher',
                'Original description',
                NULL,
                '2026-12-25T18:59:00+00:00',
                'https://example.edu/assignment/42',
                'lms',
                'legacy-assignment-42',
                'NEW',
                0,
                '2026-12-01T10:00:00+00:00',
                '2026-12-01T10:00:00+00:00',
                'artificial intelligence lab',
                'legacy assignment',
                '2026-12-25T18:59:00+00:00'
            );

            INSERT INTO notification_events VALUES (
                'legacy-event-42',
                42,
                'gmail',
                'NEW_ASSIGNMENT',
                '',
                'sent',
                '2026-12-01T10:00:00+00:00',
                '2026-12-01T10:00:05+00:00'
            );

            INSERT INTO reminder_events VALUES (
                42,
                '2026-12-25T18:59:00+00:00',
                'DUE_TOMORROW',
                '2026-12-24T10:00:00+00:00'
            );

            INSERT INTO reminder_events_legacy VALUES (
                42,
                '2026-12-25T18:59:00+00:00',
                'DUE_TODAY',
                '2026-12-25T10:00:00+00:00'
            );
        """)

        # Add six more assignments to represent the real legacy dataset.
        for assignment_id in range(43, 49):
            course = f"Legacy Course {assignment_id}"
            title = f"Legacy Assignment {assignment_id}"
            deadline = "2026-12-30T18:59:00+00:00"

            connection.execute("""
                INSERT INTO assignments VALUES (
                    ?, ?, ?, ?, ?, NULL, ?, NULL, 'lms', NULL,
                    'SUBMITTED', 0, ?, ?, ?, ?, ?
                )
            """, (
                assignment_id,
                course,
                title,
                "Test Teacher",
                f"Description for assignment {assignment_id}",
                deadline,
                "2026-12-01T10:00:00+00:00",
                "2026-12-01T10:00:00+00:00",
                course.casefold(),
                title.casefold(),
                deadline,
            ))

        # Seven LMS records, each linked to its original assignment.
        for assignment_id in range(42, 49):
            connection.execute("""
                INSERT INTO lms_records VALUES (
                    ?, ?, ?, ?, 0, NULL
                )
            """, (
                assignment_id,
                "Artificial Intelligence Lab",
                f"LMS Assignment {assignment_id}",
                "2026-12-30T18:59:00+00:00",
            ))

        # 122 Gmail messages, matching the legacy database count.
        # All are initially unlinked from assignments.
        for message_number in range(1, 123):
            connection.execute("""
                INSERT INTO gmail_messages VALUES (
                    ?, NULL, ?, ?, NULL, 'ignored', ?, NULL
                )
            """, (
                f"gmail-{message_number:03d}",
                f"Legacy email {message_number}",
                "teacher@example.edu",
                "2026-12-01T10:00:00+00:00",
            ))


def test_legacy_database_migration_preserves_data(tmp_path):
    path = tmp_path / "legacy.db"
    create_legacy_database(path)

    result = upgrade_legacy_database(
        path,
        name="Original Student",
        email="student@example.edu",
    )

    assert result["assignment_count"] == 7
    assert result["notification_event_count"] == 1
    assert result["student_id"] == "original-student"

    with sqlite3.connect(path) as connection:
        connection.row_factory = sqlite3.Row

        student = connection.execute(
            "SELECT * FROM students"
        ).fetchone()

        assignment = connection.execute(
            "SELECT * FROM assignments WHERE id = 42"
        ).fetchone()

        assignment_count = connection.execute(
            "SELECT COUNT(*) FROM assignments"
        ).fetchone()[0]

        gmail_count = connection.execute(
            "SELECT COUNT(*) FROM gmail_messages"
        ).fetchone()[0]

        lms_count = connection.execute(
            "SELECT COUNT(*) FROM lms_records"
        ).fetchone()[0]

        gmail = connection.execute(
            "SELECT * FROM gmail_messages WHERE message_id = 'gmail-001'"
        ).fetchone()

        event = connection.execute(
            "SELECT * FROM notification_events"
        ).fetchone()

        reminder_count = connection.execute(
            "SELECT COUNT(*) FROM reminder_events"
        ).fetchone()[0]

        legacy_reminder_count = connection.execute(
            "SELECT COUNT(*) FROM reminder_events_legacy"
        ).fetchone()[0]

        reminder = connection.execute(
            "SELECT * FROM reminder_events WHERE assignment_id = 42"
        ).fetchone()

        legacy_reminder = connection.execute(
            "SELECT * FROM reminder_events_legacy WHERE assignment_id = 42"
        ).fetchone()

        violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        assignment_indexes = {
            row[0]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'index'
                  AND tbl_name = 'assignments'
                  AND name NOT LIKE 'sqlite_%'
                """
            )
        }

    assert assignment_indexes == {
        "assignment_external_id",
        "assignment_status_deadline",
        "assignment_student_id",
        "assignment_student_status_deadline",
    }

    assert student["name"] == "Original Student"
    assert student["email"] == "student@example.edu"
    assert student["session_path"] == (
        "credentials/students/original-student/bahria_storage_state.json"
    )

    assert assignment_count == 7
    assert assignment["id"] == 42
    assert assignment["student_id"] == "original-student"
    assert assignment["title"] == "Legacy assignment"
    assert assignment["description"] == "Original description"

    assert gmail_count == 122
    assert gmail["assignment_id"] is None
    assert lms_count == 7

    assert event["event_key"] == "legacy-event-42"
    assert event["student_id"] == "original-student"
    assert event["state"] == "sent"
    assert event["sent_at"] == "2026-12-01T10:00:05+00:00"

    assert reminder_count == 1
    assert legacy_reminder_count == 1
    assert reminder["reminder_type"] == "DUE_TOMORROW"
    assert legacy_reminder["reminder_type"] == "DUE_TODAY"

    assert violations == []


def test_migration_preserves_gmail_messages_and_delete_behavior(tmp_path):
    path = tmp_path / "legacy.db"
    create_legacy_database(path)

    upgrade_legacy_database(
        path,
        name="Original Student",
        email="student@example.edu",
    )

    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")

        # Link one Gmail message temporarily to test ON DELETE SET NULL.
        connection.execute("""
            UPDATE gmail_messages
            SET assignment_id = 42
            WHERE message_id = 'gmail-001'
        """)

        connection.execute("DELETE FROM assignments WHERE id = 42")

        gmail = connection.execute(
            "SELECT assignment_id FROM gmail_messages "
            "WHERE message_id = 'gmail-001'"
        ).fetchone()

        gmail_count = connection.execute(
            "SELECT COUNT(*) FROM gmail_messages"
        ).fetchone()[0]

        lms_count = connection.execute(
            "SELECT COUNT(*) FROM lms_records"
        ).fetchone()[0]

        event_count = connection.execute(
            "SELECT COUNT(*) FROM notification_events"
        ).fetchone()[0]

        reminder_count = connection.execute(
            "SELECT COUNT(*) FROM reminder_events"
        ).fetchone()[0]

        legacy_reminder_count = connection.execute(
            "SELECT COUNT(*) FROM reminder_events_legacy"
        ).fetchone()[0]

    assert gmail[0] is None
    assert gmail_count == 122
    assert lms_count == 6
    assert event_count == 0
    assert reminder_count == 0
    assert legacy_reminder_count == 0


def test_migration_rejects_second_upgrade_without_changes(tmp_path):
    path = tmp_path / "legacy.db"
    create_legacy_database(path)

    upgrade_legacy_database(
        path,
        name="Original Student",
        email="student@example.edu",
    )

    with pytest.raises(
        DatabaseMigrationError,
        match="already has student ownership",
    ):
        upgrade_legacy_database(
            path,
            name="Original Student",
            email="student@example.edu",
        )


def test_migration_rolls_back_when_notification_event_is_unsupported(
    tmp_path,
):
    path = tmp_path / "legacy.db"
    create_legacy_database(path)

    with sqlite3.connect(path) as connection:
        connection.execute("DROP TABLE notification_events")

        connection.execute("""
            CREATE TABLE notification_events (
                event_key TEXT NOT NULL,
                assignment_id INTEGER,
                channel TEXT NOT NULL,
                event_type TEXT NOT NULL,
                deadline TEXT NOT NULL,
                state TEXT NOT NULL,
                attempted_at TEXT,
                sent_at TEXT,
                PRIMARY KEY(event_key, channel)
            )
        """)

        connection.execute("""
            INSERT INTO notification_events VALUES (
                'bad-event',
                42,
                'gmail',
                'UNKNOWN_EVENT',
                '',
                'pending',
                NULL,
                NULL
            )
        """)

    with pytest.raises(
        DatabaseMigrationError,
        match="Unsupported notification event type",
    ):
        upgrade_legacy_database(
            path,
            name="Original Student",
            email="student@example.edu",
        )

    with sqlite3.connect(path) as connection:
        assignment_columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(assignments)"
            )
        }

        students_exists = connection.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'students'
        """).fetchone()

        assignment = connection.execute(
            "SELECT id, title FROM assignments WHERE id = 42"
        ).fetchone()

        assignment_count = connection.execute(
            "SELECT COUNT(*) FROM assignments"
        ).fetchone()[0]

        gmail_count = connection.execute(
            "SELECT COUNT(*) FROM gmail_messages"
        ).fetchone()[0]

    assert "student_id" not in assignment_columns
    assert students_exists is None
    assert assignment == (42, "Legacy assignment")
    assert assignment_count == 7
    assert gmail_count == 122

def test_database_upgrade_cli_creates_verified_backup(
    tmp_path,
    monkeypatch,
    capsys,
):
    from app.main import main

    database_path = tmp_path / "data" / "assignments.db"
    database_path.parent.mkdir(parents=True)

    create_legacy_database(database_path)

    monkeypatch.setenv(
        "ASSIGNMENT_DATA_DIR",
        str(database_path.parent),
    )

    result = main([
        "database-upgrade",
        "--name",
        "Legacy Owner",
        "--email",
        "owner@example.com",
    ])

    assert result == 0

    output = capsys.readouterr().out
    assert "Database upgrade completed successfully." in output
    assert "Assignments migrated: 7" in output
    assert "Student ID: legacy-owner" in output
    assert "Verified backup:" in output

    
    backups = sorted(
    database_path.parent.glob(
        "assignments.pre-multistudent-*.db"
    ),
    key=lambda path: path.stat().st_mtime_ns,
    )

    assert len(backups) == 1

    # The backup must still contain the original legacy schema and data.
    with sqlite3.connect(backups[0]) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(assignments)"
            )
        }

        assert "student_id" not in columns
        assert connection.execute(
            "SELECT COUNT(*) FROM assignments"
        ).fetchone()[0] == 7

        assert connection.execute(
            "SELECT COUNT(*) FROM gmail_messages"
        ).fetchone()[0] == 122

    # The original configured database must now have the migrated schema.
    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(assignments)"
            )
        }

        assert "student_id" in columns
        assert connection.execute(
            "SELECT COUNT(*) FROM assignments"
        ).fetchone()[0] == 7


def test_database_upgrade_failure_keeps_verified_backup(
    tmp_path,
    monkeypatch,
    capsys,
):
    from app.database_migrations import DatabaseMigrationError
    from app.main import main

    database_path = tmp_path / "data" / "assignments.db"
    database_path.parent.mkdir(parents=True)

    create_legacy_database(database_path)

    monkeypatch.setenv(
        "ASSIGNMENT_DATA_DIR",
        str(database_path.parent),
    )

    def fail_migration(*args, **kwargs):
        raise DatabaseMigrationError("Synthetic migration failure")

    monkeypatch.setattr(
        "app.database_migrations.upgrade_legacy_database",
        fail_migration,
    )

    result = main([
        "database-upgrade",
        "--name",
        "Legacy Owner",
        "--email",
        "owner@example.com",
    ])

    assert result == 1
    assert "Synthetic migration failure" in capsys.readouterr().err

    backups = list(
        database_path.parent.glob(
            "assignments.pre-multistudent-*.db"
        )
    )

    assert len(backups) == 1

    # Failed migration must not alter the original database schema.
    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                "PRAGMA table_info(assignments)"
            )
        }

        assert "student_id" not in columns
        assert connection.execute(
            "SELECT COUNT(*) FROM assignments"
        ).fetchone()[0] == 7


def create_integration_aware_database(path):
    """Build a current-schema database awaiting student integrations migration."""

    from app.database import Database

    path.parent.mkdir(parents=True, exist_ok=True)

    # Initialize the current schema, including integration-aware assignments
    # and LMS records.
    Database(path)

    with sqlite3.connect(path) as connection:
        # Simulate the database state immediately before this migration.
        connection.execute("DROP TABLE student_integrations")

                # Recreate the legacy student connection columns so this fixture
        # represents the schema immediately before the student integrations
        # migration.
        connection.execute(
            """
            ALTER TABLE students
            ADD COLUMN session_path TEXT NOT NULL DEFAULT ''
            """
        )
        connection.execute(
            """
            ALTER TABLE students
            ADD COLUMN auth_status TEXT NOT NULL DEFAULT 'UNKNOWN'
            """
        )
        connection.execute(
            """
            ALTER TABLE students
            ADD COLUMN last_scan_at TEXT
            """
        )

        # Add two students with distinct legacy connection settings.
        connection.executemany(
            """
            INSERT INTO students (
                id, name, email, session_path, enabled, auth_status,
                last_scan_at, created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    "original-owner",
                    "Original Owner",
                    "owner@example.com",
                    "credentials/students/original-owner/bahria_storage_state.json",
                    1,
                    "UNKNOWN",
                    None,
                    "2026-12-10T09:00:00+00:00",
                    "2026-12-10T09:00:00+00:00",
                ),
                (
                    "second-student",
                    "Second Student",
                    "second@example.com",
                    "credentials/students/second-student/bahria_storage_state.json",
                    0,
                    "EXPIRED",
                    "2026-12-20T10:30:00+00:00",
                    "2026-12-10T09:00:00+00:00",
                    "2026-12-20T10:30:00+00:00",
                ),
            ],
        )

    return path



def test_student_integrations_migration_preserves_existing_student_data(
    tmp_path,
):
    from app.database_migrations import (
        upgrade_student_integrations_database,
    )

    database_path = create_integration_aware_database(
        tmp_path / "assignments.db"
    )

    with sqlite3.connect(database_path) as connection:
        original_students = connection.execute("""
            SELECT
                id, session_path, enabled, auth_status,
                last_scan_at, created_at, updated_at
            FROM students
            ORDER BY id
        """).fetchall()

        original_counts = {
            table: connection.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]
            for table in (
                "assignments",
                "gmail_messages",
                "notification_events",
                "reminder_events",
            )
        }

    result = upgrade_student_integrations_database(database_path)

    assert result["student_count"] == 2
    assert result["integration_count"] == 2
    assert result["integration_id"] == "bahria"

    with sqlite3.connect(database_path) as connection:
        migrated_students = connection.execute("""
            SELECT
                student_id, session_path, enabled, auth_status,
                last_scan_at, created_at, updated_at
            FROM student_integrations
            ORDER BY student_id
        """).fetchall()

        migrated_counts = {
            table: connection.execute(
                f'SELECT COUNT(*) FROM "{table}"'
            ).fetchone()[0]
            for table in original_counts
        }

        student_count = connection.execute(
            "SELECT COUNT(*) FROM students"
        ).fetchone()[0]

        foreign_key_violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

    expected_connections = [
        (
            student_id,
            session_path,
            enabled,
            auth_status,
            last_scan_at,
            created_at,
            updated_at,
        )
        for (
            student_id,
            session_path,
            enabled,
            auth_status,
            last_scan_at,
            created_at,
            updated_at,
        ) in original_students
    ]

    assert migrated_students == expected_connections
    assert migrated_counts == original_counts
    assert student_count == 2
    assert foreign_key_violations == []


def test_student_integrations_migration_rejects_second_upgrade_without_changes(
    tmp_path,
):
    from app.database_migrations import (
        upgrade_student_integrations_database,
    )

    database_path = create_integration_aware_database(
        tmp_path / "assignments.db"
    )

    upgrade_student_integrations_database(database_path)

    with sqlite3.connect(database_path) as connection:
        before = connection.execute("""
            SELECT *
            FROM student_integrations
            ORDER BY student_id, integration_id
        """).fetchall()

    with pytest.raises(
        DatabaseMigrationError,
        match="already exists",
    ):
        upgrade_student_integrations_database(database_path)

    with sqlite3.connect(database_path) as connection:
        after = connection.execute("""
            SELECT *
            FROM student_integrations
            ORDER BY student_id, integration_id
        """).fetchall()

    assert after == before


def test_student_integrations_migration_rejects_invalid_auth_status(
    tmp_path,
):
    from app.database_migrations import (
        upgrade_student_integrations_database,
    )

    database_path = create_integration_aware_database(
        tmp_path / "assignments.db"
    )

    with sqlite3.connect(database_path) as connection:
        connection.execute("""
            UPDATE students
            SET auth_status = 'INVALID_STATUS'
            WHERE id = 'second-student'
        """)

    with pytest.raises(
        DatabaseMigrationError,
        match="invalid connection data",
    ):
        upgrade_student_integrations_database(database_path)

    with sqlite3.connect(database_path) as connection:
        table_exists = connection.execute("""
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'student_integrations'
        """).fetchone()

        assert table_exists is None


def test_student_integrations_cli_creates_verified_backup(
    tmp_path,
    monkeypatch,
    capsys,
):
    from app.main import main

    database_path = create_integration_aware_database(
        tmp_path / "data" / "assignments.db"
    )

    monkeypatch.setenv(
        "ASSIGNMENT_DATA_DIR",
        str(database_path.parent),
    )

    result = main(["database-upgrade-student-integrations"])

    assert result == 0

    output = capsys.readouterr().out
    assert "Student integrations migration completed successfully." in output
    assert "Students migrated: 2" in output
    assert "Connections created: 2" in output
    assert "Default integration: bahria" in output
    assert "Verified backup:" in output

    backups = list(
        database_path.parent.glob(
            "assignments.pre-multistudent-*.db"
        )
    )

    # The two earlier migrations each made a backup, and this migration
    # must create one more verified backup.
    assert len(backups) == 1

    with sqlite3.connect(backups[-1]) as connection:
        table_exists = connection.execute("""
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'student_integrations'
        """).fetchone()

        assert table_exists is None
        assert connection.execute(
            "SELECT COUNT(*) FROM students"
        ).fetchone()[0] == 2

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM student_integrations"
        ).fetchone()[0] == 2


def test_database_backup_collision_preserves_existing_file(
    tmp_path,
    monkeypatch,
):
    from datetime import datetime, timezone

    import app.database_migrations as migrations

    database_path = tmp_path / "assignments.db"

    with sqlite3.connect(database_path) as connection:
        connection.execute("""
            CREATE TABLE assignments (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL
            )
        """)
        connection.execute(
            "INSERT INTO assignments (title) VALUES (?)",
            ("Original assignment",),
        )

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            return datetime(
                2026, 12, 23, 12, 0, 0,
                tzinfo=timezone.utc,
            )

    monkeypatch.setattr(
        migrations,
        "datetime",
        FixedDateTime,
    )

    existing_backup = tmp_path / (
        "assignments.pre-multistudent-20261223T120000000000Z.db"
    )

    original_contents = b"Existing backup must remain untouched."
    existing_backup.write_bytes(original_contents)

    with pytest.raises(
        migrations.DatabaseMigrationError,
        match="Could not create a verified database backup",
    ):
        migrations.create_database_backup(database_path)

    assert existing_backup.exists()
    assert existing_backup.read_bytes() == original_contents


@pytest.mark.parametrize(
    ("invalid_column", "invalid_value"),
    [
        ("enabled", None),
        ("auth_status", None),
    ],
)
def test_student_integrations_migration_rejects_null_connection_values(
    invalid_column,
    invalid_value,
):
    from app.database_migrations import (
        DatabaseMigrationError,
        _validate_student_integrations_migration_source,
    )

    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row

    try:
        # Deliberately allow NULL values to test migration validation itself.
        connection.execute("""
            CREATE TABLE students (
                id TEXT,
                session_path TEXT,
                enabled INTEGER,
                auth_status TEXT,
                last_scan_at TEXT,
                created_at TEXT,
                updated_at TEXT
            )
        """)

        connection.execute("""
            CREATE TABLE assignments (
                student_id TEXT,
                integration_id TEXT
            )
        """)

        values = {
            "id": "test-student",
            "session_path": "credentials/students/test-student/bahria_storage_state.json",
            "enabled": 1,
            "auth_status": "ACTIVE",
            "last_scan_at": None,
            "created_at": "2026-12-20T10:00:00+00:00",
            "updated_at": "2026-12-20T10:00:00+00:00",
        }

        values[invalid_column] = invalid_value

        connection.execute("""
            INSERT INTO students (
                id, session_path, enabled, auth_status,
                last_scan_at, created_at, updated_at
            )
            VALUES (
                :id, :session_path, :enabled, :auth_status,
                :last_scan_at, :created_at, :updated_at
            )
        """, values)

        with pytest.raises(
            DatabaseMigrationError,
            match="invalid connection data",
        ):
            _validate_student_integrations_migration_source(connection)

    finally:
        connection.close()
