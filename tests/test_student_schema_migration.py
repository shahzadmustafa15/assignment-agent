
import sqlite3

import pytest

from app.database import Database
from app.database_migrations import (
    DatabaseMigrationError,
    upgrade_student_schema_database,
    upgrade_student_schema_database_with_backup,
)


def _create_legacy_student_database(tmp_path):
    """Create an integration-aware database with the old student schema."""

    database_path = tmp_path / "assignments.db"
    Database(database_path)

    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "ALTER TABLE students ADD COLUMN session_path TEXT"
        )
        connection.execute(
            "ALTER TABLE students ADD COLUMN auth_status TEXT"
        )
        connection.execute(
            "ALTER TABLE students ADD COLUMN last_scan_at TEXT"
        )

        connection.execute(
            """
            INSERT INTO students (
                id,
                name,
                email,
                enabled,
                created_at,
                updated_at,
                session_path,
                auth_status,
                last_scan_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "shahzad",
                "Shahzad",
                "shahzad@example.com",
                1,
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
                "credentials/students/shahzad/bahria_storage_state.json",
                "ACTIVE",
                "2026-01-02T00:00:00+00:00",
            ),
        )

        connection.execute(
            """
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
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "shahzad",
                "bahria",
                "credentials/students/shahzad/bahria_storage_state.json",
                1,
                "ACTIVE",
                "2026-01-02T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
                "2026-01-02T00:00:00+00:00",
            ),
        )

    return database_path


def test_student_schema_migration_removes_legacy_columns_and_preserves_data(
    tmp_path,
):
    database_path = _create_legacy_student_database(tmp_path)

    result = upgrade_student_schema_database(database_path)

    assert result["student_count"] == 1
    assert result["integration_count"] == 1
    assert result["removed_columns"] == [
        "session_path",
        "auth_status",
        "last_scan_at",
    ]

    with sqlite3.connect(database_path) as connection:
        connection.row_factory = sqlite3.Row

        student_columns = {
            row["name"]
            for row in connection.execute(
                'PRAGMA table_info("students")'
            )
        }

        assert not {
            "session_path",
            "auth_status",
            "last_scan_at",
        } & student_columns

        student = connection.execute(
            """
            SELECT id, name, email, enabled, created_at, updated_at
            FROM students
            WHERE id = ?
            """,
            ("shahzad",),
        ).fetchone()

        assert dict(student) == {
            "id": "shahzad",
            "name": "Shahzad",
            "email": "shahzad@example.com",
            "enabled": 1,
            "created_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:00+00:00",
        }

        integration = connection.execute(
            """
            SELECT *
            FROM student_integrations
            WHERE student_id = ? AND integration_id = ?
            """,
            ("shahzad", "bahria"),
        ).fetchone()

        assert integration["auth_status"] == "ACTIVE"
        assert integration["last_scan_at"] == (
            "2026-01-02T00:00:00+00:00"
        )
        assert integration["session_path"] == (
            "credentials/students/shahzad/bahria_storage_state.json"
        )

        assert connection.execute(
            "PRAGMA integrity_check"
        ).fetchone()[0] == "ok"

        assert connection.execute(
            "PRAGMA foreign_key_check"
        ).fetchall() == []


def test_student_schema_migration_rejects_missing_connections(tmp_path):
    database_path = _create_legacy_student_database(tmp_path)

    with sqlite3.connect(database_path) as connection:
        connection.execute("DELETE FROM student_integrations")

    with pytest.raises(
        DatabaseMigrationError,
        match="no integration connection",
    ):
        upgrade_student_schema_database(database_path)

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                'PRAGMA table_info("students")'
            )
        }

        assert {
            "session_path",
            "auth_status",
            "last_scan_at",
        }.issubset(columns)


def test_student_schema_migration_rejects_second_upgrade_without_changes(
    tmp_path,
):
    database_path = _create_legacy_student_database(tmp_path)

    upgrade_student_schema_database(database_path)

    with pytest.raises(
        DatabaseMigrationError,
        match="expected legacy schema",
    ):
        upgrade_student_schema_database(database_path)

    with sqlite3.connect(database_path) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                'PRAGMA table_info("students")'
            )
        }

        assert not {
            "session_path",
            "auth_status",
            "last_scan_at",
        } & columns

        assert connection.execute(
            "SELECT COUNT(*) FROM students"
        ).fetchone()[0] == 1


def test_student_schema_migration_with_backup_preserves_backup(tmp_path):
    database_path = _create_legacy_student_database(tmp_path)

    result = upgrade_student_schema_database_with_backup(database_path)

    backup_path = result["backup_path"]

    assert backup_path
    assert backup_path != str(database_path)

    import os

    assert os.path.isfile(backup_path)

    with sqlite3.connect(backup_path) as connection:
        columns = {
            row[1]
            for row in connection.execute(
                'PRAGMA table_info("students")'
            )
        }

        assert {
            "session_path",
            "auth_status",
            "last_scan_at",
        }.issubset(columns)

        assert connection.execute(
            "SELECT COUNT(*) FROM students"
        ).fetchone()[0] == 1

    assert result["student_count"] == 1
    assert result["integration_count"] == 1
