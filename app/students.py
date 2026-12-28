
"""Multi-student account registry."""

from dataclasses import dataclass
from datetime import datetime, timezone
import re

from app.database import Database
from app.student_integrations import (
    _insert_student_integration,
    validate_integration_id,
)


@dataclass(frozen=True)
class Student:
    id: str
    name: str
    email: str
    enabled: bool = True


def make_student_id(name: str) -> str:
    if not isinstance(name, str):
        raise ValueError("Student name must be a string.")

    value = name.strip().casefold()
    value = re.sub(r"[^a-z0-9]+", "-", value)

    return value.strip("-")


def validate_student_id(student_id: str) -> str:
    if (
        not isinstance(student_id, str)
        or not re.fullmatch(
            r"[a-z0-9]+(?:-[a-z0-9]+)*",
            student_id,
        )
    ):
        raise ValueError(
            "Student ID must contain lowercase letters, digits "
            "and single hyphens."
        )

    return student_id


def validate_email(email: str) -> str:
    if not isinstance(email, str):
        raise ValueError("Invalid email address")

    email = email.strip()

    pattern = (
        r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
        r"[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?"
        r"\.[A-Za-z]{2,}"
    )

    if not re.fullmatch(pattern, email):
        raise ValueError("Invalid email address")

    return email


def _student_from_row(row) -> Student | None:
    if row is None:
        return None

    return Student(
        id=row["id"],
        name=row["name"],
        email=row["email"],
        enabled=bool(row["enabled"]),
    )


def add_student(
    database: Database,
    name: str,
    email: str,
    student_id: str | None = None,
) -> Student:
    """Create a student and default Bahria connection atomically."""

    if not isinstance(name, str):
        raise ValueError("Student name is required.")

    name = " ".join(name.split())

    if not name:
        raise ValueError("Student name is required.")

    email = validate_email(email)

    student_id = student_id or make_student_id(name)

    if not student_id:
        raise ValueError("Could not create student ID")

    validate_student_id(student_id)

    session_path = (
        f"credentials/students/{student_id}/"
        "bahria_storage_state.json"
    )

    now = datetime.now(timezone.utc).isoformat()

    with database._connect() as connection:
        existing = connection.execute(
            "SELECT 1 FROM students WHERE id = ?",
            (student_id,),
        ).fetchone()

        if existing is not None:
            raise ValueError(f"Student ID already exists: {student_id}")

        connection.execute(
            """
            INSERT INTO students (
                id,
                name,
                email,
                enabled,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, 1, ?, ?)
            """,
            (
                student_id,
                name,
                email,
                now,
                now,
            ),
        )

        # The default connection uses this same transaction.
        # If its insertion fails, the student insertion rolls back too.
        _insert_student_integration(
            connection,
            student_id=student_id,
            integration_id="bahria",
            session_path=session_path,
            now=now,
        )

    student = get_student(database, student_id)

    if student is None:
        raise RuntimeError("Student creation did not persist.")

    return student


def get_student(
    database: Database,
    student_id: str,
) -> Student | None:
    with database._connect() as connection:
        row = connection.execute(
            """
            SELECT
                id,
                name,
                email,
                enabled
            FROM students
            WHERE id = ?
            """,
            (student_id,),
        ).fetchone()

    return _student_from_row(row)


def list_students(database: Database) -> list[Student]:
    with database._connect() as connection:
        rows = connection.execute(
            """
            SELECT
                id,
                name,
                email,
                enabled
            FROM students
            ORDER BY name, id
            """
        ).fetchall()

    return [_student_from_row(row) for row in rows]
