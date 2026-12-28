
"""Explicit SQLite database migrations.

Supported migrations:
- Legacy single-student schema -> multi-student schema.
- Multi-student schema -> integration-aware LMS identity schema.
- Multi-student database -> per-student LMS integration connections.

Migrations are explicit. Database startup never performs these upgrades.
"""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path


class DatabaseMigrationError(RuntimeError):
    """Raised when a database cannot be safely upgraded."""


ASSIGNMENT_COLUMNS = (
    "id",
    "course",
    "title",
    "teacher",
    "description",
    "uploaded_at",
    "deadline",
    "lms_url",
    "source",
    "external_message_id",
    "status",
    "needs_review",
    "created_at",
    "updated_at",
    "course_key",
    "title_key",
    "deadline_key",
)

NOTIFICATION_COLUMNS = (
    "event_key",
    "assignment_id",
    "channel",
    "event_type",
    "deadline",
    "state",
    "attempted_at",
    "sent_at",
)

INTEGRATION_ASSIGNMENT_COLUMNS = (
    "id",
    "student_id",
    "course",
    "title",
    "teacher",
    "description",
    "uploaded_at",
    "deadline",
    "lms_url",
    "integration_id",
    "source",
    "external_message_id",
    "status",
    "needs_review",
    "created_at",
    "updated_at",
    "course_key",
    "title_key",
    "deadline_key",
)

LMS_RECORD_COLUMNS = (
    "student_id",
    "external_id",
    "assignment_id",
    "metadata",
    "observed_at",
    "notify_pending",
    "notified_at",
)

EVENT_TYPES = {
    "NEW_ASSIGNMENT",
    "DUE_TOMORROW",
    "DUE_TODAY",
    "OVERDUE",
    "DEADLINE_EXTENDED",
    "DEADLINE_SHORTENED",
    "LMS_AUTH_EXPIRED",
}


def _student_details(name, email, student_id):
    """Validate the original owner's identity without creating a Database."""

    from app.students import (
        make_student_id,
        validate_email,
        validate_student_id,
    )

    name = " ".join(name.split()) if isinstance(name, str) else ""

    if not name:
        raise ValueError("The original student's name is required.")

    email = validate_email(email)
    student_id = student_id or make_student_id(name)
    validate_student_id(student_id)

    return name, email, student_id


def _table_exists(connection, table_name):
    return connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table' AND name = ?
        """,
        (table_name,),
    ).fetchone() is not None


def _columns(connection, table_name):
    return {
        row["name"]
        for row in connection.execute(
            f'PRAGMA table_info("{table_name}")'
        )
    }


def _create_students_table(connection):
    connection.execute("""
        CREATE TABLE students (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            session_path TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
                CHECK(enabled IN (0,1)),
            auth_status TEXT NOT NULL DEFAULT 'UNKNOWN',
            last_scan_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)


def _create_assignments_table(connection):
    connection.execute("""
        CREATE TABLE assignments_new (
            id INTEGER PRIMARY KEY,
            student_id TEXT NOT NULL
                REFERENCES students(id) ON DELETE CASCADE,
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
                'NEW',
                'REVIEWED',
                'IN_PROGRESS',
                'READY_TO_SUBMIT',
                'SUBMITTED',
                'OVERDUE'
            )),
            needs_review INTEGER NOT NULL
                CHECK(needs_review IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            course_key TEXT NOT NULL,
            title_key TEXT NOT NULL,
            deadline_key TEXT NOT NULL,
            UNIQUE(
                student_id,
                course_key,
                title_key,
                deadline_key
            )
        )
    """)


def _migrate_assignments(connection, student_id):
    old_columns = _columns(connection, "assignments")

    missing = set(ASSIGNMENT_COLUMNS) - old_columns

    if missing:
        raise DatabaseMigrationError(
            "The legacy assignments table is missing required columns: "
            + ", ".join(sorted(missing))
        )

    _create_assignments_table(connection)

    column_sql = ", ".join(ASSIGNMENT_COLUMNS)

    connection.execute(
        f"""
        INSERT INTO assignments_new (
            student_id,
            {column_sql}
        )
        SELECT
            ?,
            {column_sql}
        FROM assignments
        """,
        (student_id,),
    )

    # Keep the existing table name as the foreign-key target.
    connection.execute("DROP TABLE assignments")
    connection.execute(
        "ALTER TABLE assignments_new RENAME TO assignments"
    )


def _create_notification_table(connection, table_name):
    connection.execute(f"""
        CREATE TABLE "{table_name}" (
            event_key TEXT NOT NULL,
            assignment_id INTEGER
                REFERENCES assignments(id) ON DELETE CASCADE,
            student_id TEXT
                REFERENCES students(id) ON DELETE CASCADE,
            channel TEXT NOT NULL CHECK(channel = 'gmail'),
            event_type TEXT NOT NULL CHECK(event_type IN (
                'NEW_ASSIGNMENT',
                'DUE_TOMORROW',
                'DUE_TODAY',
                'OVERDUE',
                'DEADLINE_EXTENDED',
                'DEADLINE_SHORTENED',
                'LMS_AUTH_EXPIRED'
            )),
            deadline TEXT NOT NULL DEFAULT '',
            previous_deadline TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT 'pending'
                CHECK(state IN (
                    'pending',
                    'attempted',
                    'sent',
                    'failed',
                    'cancelled'
                )),
            attempted_at TEXT,
            sent_at TEXT,
            created_at TEXT NOT NULL DEFAULT '',
            recipient_email TEXT,
            gmail_message_id TEXT,
            error_type TEXT,
            error_message TEXT,
            PRIMARY KEY(event_key, channel)
        )
    """)


def _migrate_notification_events(connection, student_id):
    if not _table_exists(connection, "notification_events"):
        _create_notification_table(connection, "notification_events")
        return

    old_columns = _columns(connection, "notification_events")

    missing = set(NOTIFICATION_COLUMNS) - old_columns

    if missing:
        raise DatabaseMigrationError(
            "The legacy notification_events table is missing required "
            "columns: " + ", ".join(sorted(missing))
        )

    connection.execute(
        "DROP TABLE IF EXISTS notification_events_new"
    )
    _create_notification_table(
        connection,
        "notification_events_new",
    )

    select_expressions = {
        "event_key": "event_key",
        "assignment_id": "assignment_id",
        "student_id": "?",
        "channel": "channel",
        "event_type": "event_type",
        "deadline": "deadline",
        "previous_deadline": (
            "previous_deadline"
            if "previous_deadline" in old_columns
            else "''"
        ),
        "state": "state",
        "attempted_at": "attempted_at",
        "sent_at": "sent_at",
        "created_at": (
            "created_at"
            if "created_at" in old_columns
            else "''"
        ),
        "recipient_email": (
            "recipient_email"
            if "recipient_email" in old_columns
            else "NULL"
        ),
        "gmail_message_id": (
            "gmail_message_id"
            if "gmail_message_id" in old_columns
            else "NULL"
        ),
        "error_type": (
            "error_type"
            if "error_type" in old_columns
            else "NULL"
        ),
        "error_message": (
            "error_message"
            if "error_message" in old_columns
            else "NULL"
        ),
    }

    rows = connection.execute(
        "SELECT * FROM notification_events"
    ).fetchall()

    for row in rows:
        if row["event_type"] not in EVENT_TYPES:
            raise DatabaseMigrationError(
                "Unsupported notification event type in legacy data: "
                f"{row['event_type']!r}. No records were migrated."
            )

    target_columns = tuple(select_expressions)
    target_sql = ", ".join(target_columns)
    select_sql = ", ".join(
        select_expressions[column]
        for column in target_columns
    )

    connection.execute(
        f"""
        INSERT INTO notification_events_new ({target_sql})
        SELECT {select_sql}
        FROM notification_events
        """,
        (student_id,),
    )

    connection.execute("DROP TABLE notification_events")
    connection.execute(
        """
        ALTER TABLE notification_events_new
        RENAME TO notification_events
        """
    )


def _create_assignment_indexes(connection):
    connection.execute("""
        CREATE UNIQUE INDEX assignment_external_id
        ON assignments(student_id, source, external_message_id)
        WHERE external_message_id IS NOT NULL
    """)

    connection.execute("""
        CREATE INDEX assignment_status_deadline
        ON assignments(status, deadline)
    """)

    connection.execute("""
        CREATE INDEX assignment_student_id
        ON assignments(student_id)
    """)

    connection.execute("""
        CREATE INDEX assignment_student_status_deadline
        ON assignments(student_id, status, deadline)
    """)


def upgrade_legacy_database(
    database_path,
    *,
    name,
    email,
    student_id=None,
):
    """Upgrade a legacy single-student SQLite database."""

    name, email, student_id = _student_details(
        name,
        email,
        student_id,
    )

    path = Path(database_path).expanduser().resolve()

    if not path.is_file():
        raise DatabaseMigrationError(
            f"Database file does not exist: {path}"
        )

    now = datetime.now(timezone.utc).isoformat()
    session_path = (
        f"credentials/students/{student_id}/bahria_storage_state.json"
    )

    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row

    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")

        if not _table_exists(connection, "assignments"):
            raise DatabaseMigrationError(
                "No assignments table was found. "
                "This does not appear to be a legacy database."
            )

        assignment_columns = _columns(connection, "assignments")

        if "student_id" in assignment_columns:
            raise DatabaseMigrationError(
                "This database already has student ownership. "
                "It will not be upgraded again."
            )

        if _table_exists(connection, "students"):
            raise DatabaseMigrationError(
                "A students table already exists alongside the legacy "
                "assignments schema. Manual review is required."
            )

        _create_students_table(connection)

        connection.execute(
            """
            INSERT INTO students (
                id,
                name,
                email,
                session_path,
                enabled,
                auth_status,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, 1, 'UNKNOWN', ?, ?)
            """,
            (
                student_id,
                name,
                email,
                session_path,
                now,
                now,
            ),
        )

        _migrate_assignments(connection, student_id)

        _migrate_notification_events(
            connection,
            student_id,
        )

        _create_assignment_indexes(connection)

        violations = connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall()

        if violations:
            details = "; ".join(
                f"table={row[0]}, rowid={row[1]}, "
                f"parent={row[2]}, fk={row[3]}"
                for row in violations
            )
            raise DatabaseMigrationError(
                "Foreign-key validation failed. "
                "The migration has been rolled back. "
                + details
            )

        connection.commit()
        connection.execute("PRAGMA foreign_keys = ON")

        return {
            "database_path": str(path),
            "student_id": student_id,
            "student_name": name,
            "assignment_count": connection.execute(
                "SELECT COUNT(*) FROM assignments"
            ).fetchone()[0],
            "notification_event_count": connection.execute(
                "SELECT COUNT(*) FROM notification_events"
            ).fetchone()[0],
        }

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise

    finally:
        connection.close()



def create_database_backup(database_path):
    """Create and verify a consistent SQLite backup without overwriting files."""

    path = Path(database_path).expanduser().resolve()

    if not path.is_file():
        raise DatabaseMigrationError(
            f"Database file does not exist: {path}"
        )

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )

    backup_path = path.with_name(
        f"{path.stem}.pre-multistudent-{timestamp}{path.suffix}"
    )

    backup_created = False

    try:
        with backup_path.open("xb"):
            backup_created = True

        with sqlite3.connect(path, timeout=30) as source:
            with sqlite3.connect(backup_path, timeout=30) as destination:
                source.backup(destination)

                integrity = destination.execute(
                    "PRAGMA integrity_check"
                ).fetchone()

                if not integrity or integrity[0] != "ok":
                    raise DatabaseMigrationError(
                        "The database backup failed its integrity check."
                    )

        return backup_path

    except Exception as exc:
        # Never delete a file that existed before this backup attempt.
        if backup_created:
            backup_path.unlink(missing_ok=True)

        raise DatabaseMigrationError(
            f"Could not create a verified database backup: {exc}"
        ) from exc



def upgrade_legacy_database_with_backup(
    database_path,
    *,
    name,
    email,
    student_id=None,
):
    """Verify identity, back up the database, then perform the migration."""

    name, email, student_id = _student_details(
        name,
        email,
        student_id,
    )

    backup_path = create_database_backup(database_path)

    result = upgrade_legacy_database(
        database_path,
        name=name,
        email=email,
        student_id=student_id,
    )

    result["backup_path"] = str(backup_path)
    return result


# ---------------------------------------------------------------------------
# Integration identity migration
# ---------------------------------------------------------------------------

def _create_integration_assignments_table(connection):
    """Create the integration-aware assignments table.

    The old global natural-key UNIQUE constraint is intentionally absent.
    Provider-aware duplicate matching will be enforced by repository logic.
    """

    connection.execute("""
        CREATE TABLE assignments_new (
            id INTEGER PRIMARY KEY,
            student_id TEXT NOT NULL
                REFERENCES students(id) ON DELETE CASCADE,
            course TEXT NOT NULL,
            title TEXT NOT NULL,
            teacher TEXT NOT NULL,
            description TEXT NOT NULL,
            uploaded_at TEXT,
            deadline TEXT,
            lms_url TEXT,
            integration_id TEXT,
            source TEXT NOT NULL
                CHECK(source IN ('gmail', 'lms', 'manual')),
            external_message_id TEXT,
            status TEXT NOT NULL CHECK(status IN (
                'NEW',
                'REVIEWED',
                'IN_PROGRESS',
                'READY_TO_SUBMIT',
                'SUBMITTED',
                'OVERDUE'
            )),
            needs_review INTEGER NOT NULL
                CHECK(needs_review IN (0,1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            course_key TEXT NOT NULL,
            title_key TEXT NOT NULL,
            deadline_key TEXT NOT NULL
        )
    """)


def _create_integration_lms_records_table(connection):
    """Create LMS provenance storage with provider-scoped source identity."""

    connection.execute("""
        CREATE TABLE lms_records_new (
            student_id TEXT NOT NULL
                REFERENCES students(id) ON DELETE CASCADE,
            integration_id TEXT NOT NULL,
            external_id TEXT NOT NULL,
            assignment_id INTEGER NOT NULL
                REFERENCES assignments(id) ON DELETE CASCADE,
            metadata TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            notify_pending INTEGER NOT NULL DEFAULT 0
                CHECK(notify_pending IN (0,1)),
            notified_at TEXT,
            PRIMARY KEY(student_id, integration_id, external_id)
        )
    """)


def _lms_records_primary_key(connection, table_name="lms_records"):
    """Return the ordered primary-key columns for an LMS records table."""

    rows = connection.execute(
        f'PRAGMA table_info("{table_name}")'
    ).fetchall()

    return tuple(
        row["name"]
        for row in sorted(
            (row for row in rows if row["pk"]),
            key=lambda row: row["pk"],
        )
    )


def _validate_integration_migration_source(connection):
    if not _table_exists(connection, "assignments"):
        raise DatabaseMigrationError(
            "No assignments table was found."
        )

    assignment_columns = _columns(connection, "assignments")

    if "student_id" not in assignment_columns:
        raise DatabaseMigrationError(
            "This is a legacy single-student database. "
            "Run the database-upgrade command first."
        )

    if "integration_id" in assignment_columns:
        raise DatabaseMigrationError(
            "The assignments table already contains integration_id. "
            "This database has already received the integration migration "
            "or requires manual schema review."
        )

    missing = set(ASSIGNMENT_COLUMNS) - assignment_columns

    if missing:
        raise DatabaseMigrationError(
            "The assignments table is missing required columns: "
            + ", ".join(sorted(missing))
        )

    if not _table_exists(connection, "students"):
        raise DatabaseMigrationError(
            "The students table is missing."
        )

    if _table_exists(connection, "assignments_new"):
        raise DatabaseMigrationError(
            "A temporary assignments_new table already exists. "
            "Manual review is required before migration."
        )

    if _table_exists(connection, "lms_records_new"):
        raise DatabaseMigrationError(
            "A temporary lms_records_new table already exists. "
            "Manual review is required before migration."
        )

    if _table_exists(connection, "lms_records"):
        lms_columns = _columns(connection, "lms_records")

        missing_lms = set(LMS_RECORD_COLUMNS) - lms_columns

        if missing_lms:
            raise DatabaseMigrationError(
                "The lms_records table is missing required columns: "
                + ", ".join(sorted(missing_lms))
            )

        if "integration_id" in lms_columns:
            raise DatabaseMigrationError(
                "The lms_records table already contains integration_id. "
                "Manual schema review is required."
            )


def _migrate_integration_assignments(connection):
    """Rebuild assignments, preserving IDs and all existing assignment data."""

    _create_integration_assignments_table(connection)

    old_columns = (
        "id",
        "student_id",
        "course",
        "title",
        "teacher",
        "description",
        "uploaded_at",
        "deadline",
        "lms_url",
        "source",
        "external_message_id",
        "status",
        "needs_review",
        "created_at",
        "updated_at",
        "course_key",
        "title_key",
        "deadline_key",
    )

    target_columns = ", ".join(INTEGRATION_ASSIGNMENT_COLUMNS)
    source_columns = ", ".join(old_columns)

    connection.execute(
        f"""
        INSERT INTO assignments_new ({target_columns})
        SELECT
            id,
            student_id,
            course,
            title,
            teacher,
            description,
            uploaded_at,
            deadline,
            lms_url,
            CASE
                WHEN source = 'lms' THEN 'bahria'
                ELSE NULL
            END,
            source,
            external_message_id,
            status,
            needs_review,
            created_at,
            updated_at,
            course_key,
            title_key,
            deadline_key
        FROM assignments
        """
    )

    connection.execute("DROP TABLE assignments")
    connection.execute(
        "ALTER TABLE assignments_new RENAME TO assignments"
    )

    _create_assignment_indexes(connection)


def _migrate_integration_lms_records(connection):
    """Rebuild provenance rows, assigning existing records to Bahria."""

    if not _table_exists(connection, "lms_records"):
        _create_integration_lms_records_table(connection)
        connection.execute(
            "ALTER TABLE lms_records_new RENAME TO lms_records"
        )
        return

    _create_integration_lms_records_table(connection)

    source_columns = ", ".join(LMS_RECORD_COLUMNS)

    connection.execute(
        f"""
        INSERT INTO lms_records_new (
            student_id,
            integration_id,
            external_id,
            assignment_id,
            metadata,
            observed_at,
            notify_pending,
            notified_at
        )
        SELECT
            student_id,
            'bahria',
            external_id,
            assignment_id,
            metadata,
            observed_at,
            notify_pending,
            notified_at
        FROM lms_records
        """
    )

    connection.execute("DROP TABLE lms_records")
    connection.execute(
        "ALTER TABLE lms_records_new RENAME TO lms_records"
    )



def _validate_integration_migration_result(connection, expected):
    """Verify schema, preserved counts, integration identity, and integrity."""

    assignment_columns = _columns(connection, "assignments")
    lms_columns = _columns(connection, "lms_records")

    if "integration_id" not in assignment_columns:
        raise DatabaseMigrationError(
            "The migrated assignments table lacks integration_id."
        )

    if "integration_id" not in lms_columns:
        raise DatabaseMigrationError(
            "The migrated lms_records table lacks integration_id."
        )

    expected_pk = ("student_id", "integration_id", "external_id")
    actual_pk = _lms_records_primary_key(connection)

    if actual_pk != expected_pk:
        raise DatabaseMigrationError(
            "The migrated lms_records primary key is incorrect: "
            f"{actual_pk!r}"
        )

    for table_name, expected_count in expected.items():
        if not _table_exists(connection, table_name):
            if expected_count == 0:
                continue

            raise DatabaseMigrationError(
                f"Table {table_name} disappeared during migration."
            )

        actual_count = connection.execute(
            f'SELECT COUNT(*) FROM "{table_name}"'
        ).fetchone()[0]

        if actual_count != expected_count:
            raise DatabaseMigrationError(
                f"Record count changed for {table_name}: "
                f"expected {expected_count}, found {actual_count}."
            )

    wrong_assignment_integrations = connection.execute("""
        SELECT COUNT(*)
        FROM assignments
        WHERE
            (source = 'lms' AND integration_id IS NOT 'bahria')
            OR (source != 'lms' AND integration_id IS NOT NULL)
    """).fetchone()[0]

    if wrong_assignment_integrations:
        raise DatabaseMigrationError(
            "Assignment integration identity validation failed."
        )

    wrong_lms_integrations = connection.execute("""
        SELECT COUNT(*)
        FROM lms_records
        WHERE integration_id IS NOT 'bahria'
    """).fetchone()[0]

    if wrong_lms_integrations:
        raise DatabaseMigrationError(
            "Historical LMS provenance was not fully assigned to Bahria."
        )

    integrity = connection.execute(
        "PRAGMA integrity_check"
    ).fetchone()

    if not integrity or integrity[0] != "ok":
        raise DatabaseMigrationError(
            "SQLite integrity_check failed after migration."
        )

    violations = connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if violations:
        details = "; ".join(
            f"table={row[0]}, rowid={row[1]}, "
            f"parent={row[2]}, fk={row[3]}"
            for row in violations
        )
        raise DatabaseMigrationError(
            "Foreign-key validation failed after migration: "
            + details
        )


def upgrade_integration_identity_database(database_path):
    """Upgrade an existing multi-student database to integration-aware identity.

    Existing LMS assignments and provenance records are assigned to Bahria.
    Gmail and manual assignments retain a NULL integration_id.

    The migration preserves assignment IDs, dependent Gmail records,
    notification events, reminder history, and LMS notification state.
    """

    path = Path(database_path).expanduser().resolve()

    if not path.is_file():
        raise DatabaseMigrationError(
            f"Database file does not exist: {path}"
        )

    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row

    try:
        # SQLite requires this to be changed outside the transaction.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("BEGIN IMMEDIATE")

        _validate_integration_migration_source(connection)

        table_counts = {
            "assignments": connection.execute(
                "SELECT COUNT(*) FROM assignments"
            ).fetchone()[0],
            "lms_records": (
                connection.execute(
                    "SELECT COUNT(*) FROM lms_records"
                ).fetchone()[0]
                if _table_exists(connection, "lms_records")
                else 0
            ),
            "gmail_messages": (
                connection.execute(
                    "SELECT COUNT(*) FROM gmail_messages"
                ).fetchone()[0]
                if _table_exists(connection, "gmail_messages")
                else 0
            ),
            "notification_events": (
                connection.execute(
                    "SELECT COUNT(*) FROM notification_events"
                ).fetchone()[0]
                if _table_exists(connection, "notification_events")
                else 0
            ),
            "reminder_events": (
                connection.execute(
                    "SELECT COUNT(*) FROM reminder_events"
                ).fetchone()[0]
                if _table_exists(connection, "reminder_events")
                else 0
            ),
        }

        _migrate_integration_assignments(connection)
        _migrate_integration_lms_records(connection)

        _validate_integration_migration_result(
            connection,
            table_counts,
        )

        connection.commit()

        return {
            "database_path": str(path),
            "assignment_count": table_counts["assignments"],
            "lms_record_count": table_counts["lms_records"],
            "gmail_message_count": table_counts["gmail_messages"],
            "notification_event_count": table_counts["notification_events"],
            "reminder_event_count": table_counts["reminder_events"],
            "integration_id": "bahria",
        }

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise

    finally:
        connection.close()


def upgrade_integration_identity_database_with_backup(database_path):
    """Create a verified backup, then migrate integration identities.

    The backup deliberately remains available if migration fails.
    """

    backup_path = create_database_backup(database_path)

    result = upgrade_integration_identity_database(database_path)
    result["backup_path"] = str(backup_path)

    return result
def _validate_student_integrations_migration_source(connection):
    """Validate the integration-aware multi-student schema before migration."""

    if not _table_exists(connection, "students"):
        raise DatabaseMigrationError(
            "The students table is missing. Run the earlier database migrations first."
        )

    if _table_exists(connection, "student_integrations"):
        raise DatabaseMigrationError(
            "The student_integrations table already exists. "
            "This migration has already run or requires manual schema review."
        )

    required_student_columns = {
        "id",
        "session_path",
        "enabled",
        "auth_status",
        "last_scan_at",
        "created_at",
        "updated_at",
    }
    missing = required_student_columns - _columns(connection, "students")

    if missing:
        raise DatabaseMigrationError(
            "The students table is missing required columns: "
            + ", ".join(sorted(missing))
        )

    if not _table_exists(connection, "assignments"):
        raise DatabaseMigrationError("The assignments table is missing.")

    assignment_columns = _columns(connection, "assignments")
    if not {"student_id", "integration_id"}.issubset(assignment_columns):
        raise DatabaseMigrationError(
            "The database must first receive the integration identity migration."
        )

    if _table_exists(connection, "lms_records"):
        lms_columns = _columns(connection, "lms_records")
        if not {"student_id", "integration_id"}.issubset(lms_columns):
            raise DatabaseMigrationError(
                "The lms_records table must first receive the integration identity migration."
            )

    invalid_students = connection.execute("""
        SELECT id
        FROM students
        WHERE
            id IS NULL OR length(trim(id)) = 0
            OR session_path IS NULL OR length(trim(session_path)) = 0
            OR enabled is NULL
            OR enabled NOT in (0,1)
            OR auth_status is NULL
            OR auth_status NOT IN (
                'UNKNOWN', 'ACTIVE', 'EXPIRED', 'LOGIN_REQUIRED'
            )
            OR created_at IS NULL OR length(trim(created_at)) = 0
            OR updated_at IS NULL OR length(trim(updated_at)) = 0
        LIMIT 10
    """).fetchall()

    if invalid_students:
        student_ids = ", ".join(str(row["id"]) for row in invalid_students)
        raise DatabaseMigrationError(
            "Student records contain invalid connection data. "
            f"Review these student IDs: {student_ids}"
        )


def _validate_student_integrations_migration_result(
    connection,
    expected_student_count,
):
    """Validate migrated connections, schema, and SQLite integrity."""

    if not _table_exists(connection, "student_integrations"):
        raise DatabaseMigrationError(
            "The student_integrations table was not created."
        )

    columns = {
        row["name"]: row
        for row in connection.execute(
            'PRAGMA table_info("student_integrations")'
        ).fetchall()
    }

    required = {
        "student_id",
        "integration_id",
        "session_path",
        "enabled",
        "auth_status",
        "last_scan_at",
        "created_at",
        "updated_at",
    }

    if not required.issubset(columns):
        raise DatabaseMigrationError(
            "The new student_integrations table has an incomplete schema."
        )

    primary_key = tuple(
        row["name"]
        for row in sorted(
            (row for row in columns.values() if row["pk"]),
            key=lambda row: row["pk"],
        )
    )

    if primary_key != ("student_id", "integration_id"):
        raise DatabaseMigrationError(
            "The student_integrations primary key is incorrect."
        )

    actual_count = connection.execute(
        "SELECT COUNT(*) FROM student_integrations"
    ).fetchone()[0]

    if actual_count != expected_student_count:
        raise DatabaseMigrationError(
            "Student integration count mismatch: "
            f"expected {expected_student_count}, found {actual_count}."
        )

    mismatches = connection.execute("""
        SELECT s.id
        FROM students AS s
        LEFT JOIN student_integrations AS si
            ON si.student_id = s.id
            AND si.integration_id = 'bahria'
        WHERE
            si.student_id IS NULL
            OR si.session_path IS NOT s.session_path
            OR si.enabled IS NOT s.enabled
            OR si.auth_status IS NOT s.auth_status
            OR si.last_scan_at IS NOT s.last_scan_at
            OR si.created_at IS NOT s.created_at
            OR si.updated_at IS NOT s.updated_at
        LIMIT 10
    """).fetchall()

    if mismatches:
        student_ids = ", ".join(str(row["id"]) for row in mismatches)
        raise DatabaseMigrationError(
            "Migrated Bahria connection data does not match the original "
            f"student records: {student_ids}"
        )

    non_bahria_rows = connection.execute("""
        SELECT COUNT(*)
        FROM student_integrations
        WHERE integration_id != 'bahria'
    """).fetchone()[0]

    if non_bahria_rows:
        raise DatabaseMigrationError(
            "Unexpected integration records were found during migration."
        )

    integrity = connection.execute(
        "PRAGMA integrity_check"
    ).fetchone()

    if not integrity or integrity[0] != "ok":
        raise DatabaseMigrationError(
            "SQLite integrity_check failed after student integrations migration."
        )

    violations = connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if violations:
        details = "; ".join(
            f"table={row[0]}, rowid={row[1]}, "
            f"parent={row[2]}, fk={row[3]}"
            for row in violations
        )
        raise DatabaseMigrationError(
            "Foreign-key validation failed after student integrations migration: "
            + details
        )


def upgrade_student_integrations_database(database_path):
    """Create a default Bahria connection for every existing student.

    Existing student records remain unchanged. Their connection settings are
    copied into the new student_integrations table.
    """

    path = Path(database_path).expanduser().resolve()

    if not path.is_file():
        raise DatabaseMigrationError(
            f"Database file does not exist: {path}"
        )

    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row

    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")

        _validate_student_integrations_migration_source(connection)

        student_count = connection.execute(
            "SELECT COUNT(*) FROM students"
        ).fetchone()[0]

        connection.execute("""
            CREATE TABLE student_integrations (
                student_id TEXT NOT NULL
                    REFERENCES students(id) ON DELETE CASCADE,
                integration_id TEXT NOT NULL
                    CHECK(length(trim(integration_id)) > 0),
                session_path TEXT NOT NULL
                    CHECK(length(trim(session_path)) > 0),
                enabled INTEGER NOT NULL DEFAULT 1
                    CHECK(enabled IN (0,1)),
                auth_status TEXT NOT NULL DEFAULT 'UNKNOWN'
                    CHECK(auth_status IN (
                        'UNKNOWN',
                        'ACTIVE',
                        'EXPIRED',
                        'LOGIN_REQUIRED'
                    )),
                last_scan_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (student_id, integration_id)
            )
        """)

        connection.execute("""
            INSERT INTO student_integrations (
                student_id,
                integration_id,
                session_path,
                enabled,
                auth_status,
                last_scan_at,
                created_at,
                updated_at
            )
            SELECT
                id,
                'bahria',
                session_path,
                enabled,
                auth_status,
                last_scan_at,
                created_at,
                updated_at
            FROM students
        """)

        _validate_student_integrations_migration_result(
            connection,
            student_count,
        )

        connection.commit()

        return {
            "database_path": str(path),
            "student_count": student_count,
            "integration_count": student_count,
            "integration_id": "bahria",
        }

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise

    finally:
        connection.close()


def upgrade_student_integrations_database_with_backup(database_path):
    """Create a verified backup before migrating student integrations."""

    backup_path = create_database_backup(database_path)

    result = upgrade_student_integrations_database(database_path)
    result["backup_path"] = str(backup_path)

    return result


def _validate_student_schema_cleanup_source(connection):
    """Validate the database before removing legacy connection columns."""

    if not _table_exists(connection, "students"):
        raise DatabaseMigrationError("The students table is missing.")

    if not _table_exists(connection, "student_integrations"):
        raise DatabaseMigrationError(
            "The student_integrations table is missing. "
            "Run the student integrations migration first."
        )

    student_columns = _columns(connection, "students")
    required_student_columns = {
        "id",
        "name",
        "email",
        "session_path",
        "enabled",
        "auth_status",
        "last_scan_at",
        "created_at",
        "updated_at",
    }

    missing = required_student_columns - student_columns
    if missing:
        raise DatabaseMigrationError(
            "The students table does not have the expected legacy schema. "
            "Missing columns: " + ", ".join(sorted(missing))
        )

    integration_columns = _columns(connection, "student_integrations")
    required_integration_columns = {
        "student_id",
        "integration_id",
        "session_path",
        "enabled",
        "auth_status",
        "last_scan_at",
        "created_at",
        "updated_at",
    }

    missing = required_integration_columns - integration_columns
    if missing:
        raise DatabaseMigrationError(
            "The student_integrations table has an incomplete schema. "
            "Missing columns: " + ", ".join(sorted(missing))
        )

    invalid_students = connection.execute("""
        SELECT id
        FROM students
        WHERE
            id IS NULL OR length(trim(id)) = 0
            OR name IS NULL OR length(trim(name)) = 0
            OR email IS NULL OR length(trim(email)) = 0
            OR enabled IS NULL OR enabled NOT IN (0, 1)
            OR created_at IS NULL OR length(trim(created_at)) = 0
            OR updated_at IS NULL OR length(trim(updated_at)) = 0
        LIMIT 10
    """).fetchall()

    if invalid_students:
        ids = ", ".join(str(row["id"]) for row in invalid_students)
        raise DatabaseMigrationError(
            "Student account records contain invalid data. "
            f"Review these student IDs: {ids}"
        )

    students_without_connections = connection.execute("""
        SELECT s.id
        FROM students AS s
        LEFT JOIN student_integrations AS si
            ON si.student_id = s.id
        WHERE si.student_id IS NULL
        LIMIT 10
    """).fetchall()

    if students_without_connections:
        ids = ", ".join(
            str(row["id"]) for row in students_without_connections
        )
        raise DatabaseMigrationError(
            "Some students have no integration connection. "
            f"Review these student IDs: {ids}"
        )


def _validate_student_schema_cleanup_result(
    connection,
    expected_student_count,
    expected_integration_count,
):
    """Validate the cleaned student schema and preserved database data."""

    student_columns = _columns(connection, "students")
    removed_columns = {
        "session_path",
        "auth_status",
        "last_scan_at",
    }

    remaining = removed_columns & student_columns
    if remaining:
        raise DatabaseMigrationError(
            "Legacy connection columns remain in students: "
            + ", ".join(sorted(remaining))
        )

    required_columns = {
        "id",
        "name",
        "email",
        "enabled",
        "created_at",
        "updated_at",
    }

    missing = required_columns - student_columns
    if missing:
        raise DatabaseMigrationError(
            "The cleaned students table is missing required columns: "
            + ", ".join(sorted(missing))
        )

    student_count = connection.execute(
        "SELECT COUNT(*) FROM students"
    ).fetchone()[0]

    if student_count != expected_student_count:
        raise DatabaseMigrationError(
            "Student count changed during schema cleanup: "
            f"expected {expected_student_count}, found {student_count}."
        )

    integration_count = connection.execute(
        "SELECT COUNT(*) FROM student_integrations"
    ).fetchone()[0]

    if integration_count != expected_integration_count:
        raise DatabaseMigrationError(
            "Integration count changed during schema cleanup: "
            f"expected {expected_integration_count}, "
            f"found {integration_count}."
        )

    integrity = connection.execute(
        "PRAGMA integrity_check"
    ).fetchone()

    if not integrity or integrity[0] != "ok":
        raise DatabaseMigrationError(
            "SQLite integrity_check failed after student schema cleanup."
        )

    violations = connection.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if violations:
        details = "; ".join(
            f"table={row[0]}, rowid={row[1]}, "
            f"parent={row[2]}, fk={row[3]}"
            for row in violations
        )
        raise DatabaseMigrationError(
            "Foreign-key validation failed after student schema cleanup: "
            + details
        )


def upgrade_student_schema_database(database_path):
    """Remove obsolete LMS connection fields from the students table.

    Connection-specific data is already stored in student_integrations.
    This migration preserves student accounts and all integration records.
    """

    path = Path(database_path).expanduser().resolve()

    if not path.is_file():
        raise DatabaseMigrationError(
            f"Database file does not exist: {path}"
        )

    if sqlite3.sqlite_version_info < (3, 35, 0):
        raise DatabaseMigrationError(
            "Student schema cleanup requires SQLite 3.35.0 or newer."
        )

    connection = sqlite3.connect(path, timeout=30)
    connection.row_factory = sqlite3.Row

    try:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN IMMEDIATE")

        _validate_student_schema_cleanup_source(connection)

        expected_student_count = connection.execute(
            "SELECT COUNT(*) FROM students"
        ).fetchone()[0]

        expected_integration_count = connection.execute(
            "SELECT COUNT(*) FROM student_integrations"
        ).fetchone()[0]

        # These columns are no longer authoritative. Their values have
        # already been transferred to student_integrations.
        connection.execute(
            "ALTER TABLE students DROP COLUMN session_path"
        )
        connection.execute(
            "ALTER TABLE students DROP COLUMN auth_status"
        )
        connection.execute(
            "ALTER TABLE students DROP COLUMN last_scan_at"
        )

        _validate_student_schema_cleanup_result(
            connection,
            expected_student_count,
            expected_integration_count,
        )

        connection.commit()

        return {
            "database_path": str(path),
            "student_count": expected_student_count,
            "integration_count": expected_integration_count,
            "removed_columns": [
                "session_path",
                "auth_status",
                "last_scan_at",
            ],
        }

    except DatabaseMigrationError:
        if connection.in_transaction:
            connection.rollback()
        raise

    except sqlite3.Error as exc:
        if connection.in_transaction:
            connection.rollback()
        raise DatabaseMigrationError(
            f"Student schema cleanup failed: {exc}"
        ) from exc

    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise

    finally:
        connection.close()


def upgrade_student_schema_database_with_backup(database_path):
    """Back up the database before removing legacy student columns."""

    backup_path = create_database_backup(database_path)

    result = upgrade_student_schema_database(database_path)
    result["backup_path"] = str(backup_path)

    return result
