
"""Student-specific LMS integration connections."""

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
import re

from app.database import Database


VALID_AUTH_STATUSES = frozenset(
    {
        "UNKNOWN",
        "ACTIVE",
        "EXPIRED",
        "LOGIN_REQUIRED",
    }
)

STUDENT_ID_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
INTEGRATION_ID_PATTERN = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")


@dataclass(frozen=True)
class StudentIntegration:
    """A student's connection to one LMS integration."""

    student_id: str
    integration_id: str
    session_path: str
    enabled: bool = True
    auth_status: str = "UNKNOWN"
    last_scan_at: str | None = None


def validate_integration_id(integration_id: str) -> str:
    """Validate a canonical integration identifier."""

    if (
        not isinstance(integration_id, str)
        or not INTEGRATION_ID_PATTERN.fullmatch(integration_id)
    ):
        raise ValueError("Invalid integration ID.")

    return integration_id


def _validate_student_id(student_id: str) -> str:
    """Validate the student identifier used in a connection."""

    if (
        not isinstance(student_id, str)
        or not STUDENT_ID_PATTERN.fullmatch(student_id)
    ):
        raise ValueError("Invalid student ID.")

    return student_id


def _validate_session_path(
    student_id: str,
    integration_id: str,
    session_path: str,
) -> str:
    """Require credential paths to remain inside their student's directory.

    Paths stored in the database are project-relative POSIX paths.
    Provider-specific path conventions can be extended independently.
    """

    _validate_student_id(student_id)
    validate_integration_id(integration_id)

    if not isinstance(session_path, str) or not session_path.strip():
        raise ValueError("A session path is required.")

    if "\\" in session_path:
        raise ValueError("Session paths must use relative POSIX paths.")

    path = PurePosixPath(session_path)

    if (
        path.is_absolute()
        or ".." in path.parts
        or "." in path.parts
        or len(path.parts) < 4
        or path.parts[:3] != (
            "credentials",
            "students",
            student_id,
        )
    ):
        raise ValueError(
            "Session paths must remain inside the student's "
            "credentials directory."
        )

    # Preserve the established Bahria credential convention.
    if integration_id == "bahria":
        expected = (
            PurePosixPath("credentials")
            / "students"
            / student_id
            / "bahria_storage_state.json"
        )

        if path != expected:
            raise ValueError(
                "Bahria sessions must use the student's "
                "bahria_storage_state.json file."
            )

    return path.as_posix()


def _record(row) -> StudentIntegration | None:
    """Convert a database row into a connection model."""

    if row is None:
        return None

    return StudentIntegration(
        student_id=row["student_id"],
        integration_id=row["integration_id"],
        session_path=row["session_path"],
        enabled=bool(row["enabled"]),
        auth_status=row["auth_status"],
        last_scan_at=row["last_scan_at"],
    )


def _insert_student_integration(
    connection,
    *,
    student_id: str,
    integration_id: str,
    session_path: str,
    now: str,
) -> None:
    """Insert a connection using an existing database transaction.

    This helper deliberately does not open another database connection.
    It allows student creation and default connection creation to remain
    atomic.
    """

    integration_id = validate_integration_id(integration_id)
    session_path = _validate_session_path(
        student_id,
        integration_id,
        session_path,
    )

    connection.execute(
        """
        INSERT INTO student_integrations (
            student_id,
            integration_id,
            session_path,
            enabled,
            auth_status,
            created_at,
            updated_at
        )
        VALUES (?, ?, ?, 1, 'UNKNOWN', ?, ?)
        """,
        (
            student_id,
            integration_id,
            session_path,
            now,
            now,
        ),
    )


def add_student_integration(
    database: Database,
    student_id: str,
    integration_id: str,
    session_path: str,
) -> StudentIntegration:
    """Register one integration connection for an existing student."""

    student_id = _validate_student_id(student_id)
    integration_id = validate_integration_id(integration_id)
    session_path = _validate_session_path(
        student_id,
        integration_id,
        session_path,
    )

    now = datetime.now(timezone.utc).isoformat()

    with database._connect() as connection:
        student = connection.execute(
            "SELECT 1 FROM students WHERE id = ?",
            (student_id,),
        ).fetchone()

        if student is None:
            raise ValueError(f"Unknown student: {student_id}")

        existing = connection.execute(
            """
            SELECT 1
            FROM student_integrations
            WHERE student_id = ? AND integration_id = ?
            """,
            (student_id, integration_id),
        ).fetchone()

        if existing is not None:
            raise ValueError(
                "Integration already exists for student: "
                f"{student_id}/{integration_id}"
            )

        _insert_student_integration(
            connection,
            student_id=student_id,
            integration_id=integration_id,
            session_path=session_path,
            now=now,
        )

    result = get_student_integration(
        database,
        student_id,
        integration_id,
    )

    if result is None:
        raise RuntimeError("The integration connection was not persisted.")

    return result


def get_student_integration(
    database: Database,
    student_id: str,
    integration_id: str = "bahria",
) -> StudentIntegration | None:
    """Retrieve one student's connection to an integration."""

    student_id = _validate_student_id(student_id)
    integration_id = validate_integration_id(integration_id)

    with database._connect() as connection:
        row = connection.execute(
            """
            SELECT
                student_id,
                integration_id,
                session_path,
                enabled,
                auth_status,
                last_scan_at
            FROM student_integrations
            WHERE student_id = ? AND integration_id = ?
            """,
            (student_id, integration_id),
        ).fetchone()

    return _record(row)


def student_integration_session_path(integration, project_root):
    """Resolve an integration's isolated session path with filesystem checks."""

    from app.lms.base import LMSError

    student_id = _validate_student_id(integration.student_id)
    integration_id = validate_integration_id(integration.integration_id)

    # Bahria is currently the only registered integration and retains
    # the established credentials path convention.
    if integration_id != "bahria":
        raise LMSError(
            f"No session path policy is configured for {integration_id}."
        )

    project_root = Path(project_root).resolve()
    path = Path(integration.session_path)

    if not path.is_absolute():
        path = project_root / path

    expected = (
        project_root
        / "credentials"
        / "students"
        / student_id
    )

    if (
        path.parent != expected
        or path.name != "bahria_storage_state.json"
        or any(item.is_symlink() for item in (path, *path.parents))
    ):
        raise LMSError(
            "Integration session must use that student's isolated "
            "credentials directory."
        )

    return path


def list_student_integrations(
    database: Database,
    student_id: str,
    *,
    enabled_only: bool = False,
) -> list[StudentIntegration]:
    """List all integration connections belonging to one student."""

    student_id = _validate_student_id(student_id)

    if not isinstance(enabled_only, bool):
        raise ValueError("enabled_only must be a boolean.")

    query = """
        SELECT
            student_id,
            integration_id,
            session_path,
            enabled,
            auth_status,
            last_scan_at
        FROM student_integrations
        WHERE student_id = ?
    """

    if enabled_only:
        query += " AND enabled = 1"

    query += " ORDER BY integration_id"

    with database._connect() as connection:
        rows = connection.execute(
            query,
            (student_id,),
        ).fetchall()

    return [_record(row) for row in rows]


def set_student_integration_enabled(
    database: Database,
    student_id: str,
    integration_id: str,
    enabled: bool,
) -> None:
    """Enable or disable a student's integration connection."""

    student_id = _validate_student_id(student_id)
    integration_id = validate_integration_id(integration_id)

    if not isinstance(enabled, bool):
        raise ValueError("Connection enabled state must be a boolean.")

    now = datetime.now(timezone.utc).isoformat()

    with database._connect() as connection:
        result = connection.execute(
            """
            UPDATE student_integrations
            SET enabled = ?, updated_at = ?
            WHERE student_id = ? AND integration_id = ?
            """,
            (
                int(enabled),
                now,
                student_id,
                integration_id,
            ),
        )

        if result.rowcount == 0:
            raise ValueError(
                "Unknown student integration: "
                f"{student_id}/{integration_id}"
            )


def set_student_integration_auth_status(
    database: Database,
    student_id: str,
    integration_id: str,
    status: str,
) -> None:
    """Update the authentication status of one integration connection."""

    student_id = _validate_student_id(student_id)
    integration_id = validate_integration_id(integration_id)

    if not isinstance(status, str) or status not in VALID_AUTH_STATUSES:
        raise ValueError("Invalid authentication status.")

    now = datetime.now(timezone.utc).isoformat()

    with database._connect() as connection:
        result = connection.execute(
            """
            UPDATE student_integrations
            SET auth_status = ?, updated_at = ?
            WHERE student_id = ? AND integration_id = ?
            """,
            (status, now, student_id, integration_id),
        )

        if result.rowcount == 0:
            raise ValueError(
                "Unknown student integration: "
                f"{student_id}/{integration_id}"
            )


def set_student_integration_last_scan(
    database: Database,
    student_id: str,
    integration_id: str,
    scanned_at: str | None = None,
) -> None:
    """Record the last successful scan for one integration."""

    student_id = _validate_student_id(student_id)
    integration_id = validate_integration_id(integration_id)

    if scanned_at is not None and (
        not isinstance(scanned_at, str) or not scanned_at.strip()
    ):
        raise ValueError("Scan timestamp must be a non-empty string or None.")

    now = datetime.now(timezone.utc).isoformat()
    scanned_at = scanned_at or now

    with database._connect() as connection:
        result = connection.execute(
            """
            UPDATE student_integrations
            SET last_scan_at = ?, updated_at = ?
            WHERE student_id = ? AND integration_id = ?
            """,
            (scanned_at, now, student_id, integration_id),
        )

        if result.rowcount == 0:
            raise ValueError(
                "Unknown student integration: "
                f"{student_id}/{integration_id}"
            )
