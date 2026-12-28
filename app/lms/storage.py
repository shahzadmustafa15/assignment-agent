
"""Transactional, integration-aware LMS provenance and assignment matching."""

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from app.database import Database
from app.models import Source, Status, normalized, utc_now


SCHEMA = """
CREATE TABLE IF NOT EXISTS lms_records (
    student_id TEXT NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    integration_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    assignment_id INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    metadata TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    notify_pending INTEGER NOT NULL DEFAULT 0 CHECK(notify_pending IN (0, 1)),
    notified_at TEXT,
    PRIMARY KEY(student_id, integration_id, external_id)
)
"""


def _integration_id(assignment):
    """Resolve the provider identity, retaining compatibility with Bahria."""
    integration_id = getattr(assignment, "integration_id", None)

    if integration_id is None:
        integration_id = "bahria"

    if not isinstance(integration_id, str) or not integration_id.strip():
        raise ValueError("LMS integration_id must be a non-empty string")

    return integration_id.strip()


def _has_provenance_table(connection):
    return connection.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name = 'lms_records'
        """
    ).fetchone() is not None


def _provenance_columns(connection):
    if not _has_provenance_table(connection):
        return set()

    return {
        row["name"]
        for row in connection.execute("PRAGMA table_info(lms_records)")
    }


def _has_other_integration(connection, assignment_id, integration_id):
    """Whether another LMS provider already owns provenance for this assignment."""
    columns = _provenance_columns(connection)

    if not columns:
        return False

    if "integration_id" not in columns:
        raise RuntimeError(
            "LMS provenance schema is outdated; run "
            "'database-upgrade-integrations' before scanning."
        )

    row = connection.execute(
        """
        SELECT 1
        FROM lms_records
        WHERE assignment_id = ?
          AND integration_id != ?
        LIMIT 1
        """,
        (assignment_id, integration_id),
    ).fetchone()

    return row is not None


def _is_legacy_bahria_assignment(row, integration_id):
    """Allow untagged legacy LMS assignments only for the Bahria adapter."""
    return (
        integration_id == "bahria"
        and row["integration_id"] is None
    )


@contextmanager
def readonly_connection(path):
    path = Path(path)

    if not path.exists():
        yield None
        return

    connection = sqlite3.connect(
        path.resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=10,
    )
    connection.row_factory = sqlite3.Row

    try:
        connection.execute("PRAGMA query_only = ON")
        yield connection
    finally:
        connection.close()


def match_assignment(
    connection,
    incoming,
    *,
    metadata=None,
    allow_unknown_course=False,
):
    """
    Find an existing canonical assignment for an incoming LMS observation.

    Provider identity is kept separate from assignment equivalence:
    - LMS external IDs are scoped to student + integration.
    - Different LMS integrations never merge with each other.
    - Legacy untagged LMS assignments are recognized as Bahria records.
    - Gmail/manual assignments may match when no conflicting LMS provider
      provenance exists.
    - Exact natural-key matching requires a known deadline and course.
    """
    if connection is None:
        return None

    integration_id = _integration_id(incoming)
    columns = _provenance_columns(connection)

    if columns and "integration_id" not in columns:
        raise RuntimeError(
            "LMS provenance schema is outdated; run "
            "'database-upgrade-integrations' before scanning."
        )

    has_provenance = bool(columns)

    # 1. Match the exact provider-scoped external identity.
    if has_provenance:
        row = connection.execute(
            """
            SELECT a.*
            FROM assignments AS a
            JOIN lms_records AS l
              ON l.assignment_id = a.id
            WHERE l.student_id = ?
              AND l.integration_id = ?
              AND l.external_id = ?
              AND a.student_id = l.student_id
            """,
            (
                incoming.student_id,
                integration_id,
                incoming.external_message_id,
            ),
        ).fetchone()

        if row is not None:
            return Database._record(row)

    # 2. Compatibility fallback for LMS assignments whose provenance
    #    row is absent. Untagged assignments belong to legacy Bahria data.
    rows = connection.execute(
        """
        SELECT *
        FROM assignments
        WHERE student_id = ?
          AND source = 'lms'
          AND external_message_id = ?
        """,
        (
            incoming.student_id,
            incoming.external_message_id,
        ),
    ).fetchall()

    eligible = []

    for row in rows:
        row_integration = row["integration_id"]

        if row_integration == integration_id:
            pass
        elif not _is_legacy_bahria_assignment(row, integration_id):
            continue

        if _has_other_integration(
            connection,
            row["id"],
            integration_id,
        ):
            continue

        eligible.append(row)

    if len(eligible) > 1:
        raise ValueError(
            "Provider external identity is ambiguous; "
            "no automatic merge permitted"
        )

    if eligible:
        return Database._record(eligible[0])

    # 3. Exact natural-key matching.
    if (
        incoming.deadline is not None
        and normalized(incoming.course) != "unknown course"
    ):
        rows = connection.execute(
            """
            SELECT *
            FROM assignments
            WHERE student_id = ?
              AND course_key = ?
              AND title_key = ?
              AND deadline_key = ?
            """,
            (
                incoming.student_id,
                normalized(incoming.course),
                normalized(incoming.title),
                incoming.deadline.isoformat(timespec="microseconds"),
            ),
        ).fetchall()

        eligible = []

        for row in rows:
            if row["source"] == Source.LMS.value:
                row_integration = row["integration_id"]

                if (
                    row_integration != integration_id
                    and not _is_legacy_bahria_assignment(
                        row,
                        integration_id,
                    )
                ):
                    continue

            if _has_other_integration(
                connection,
                row["id"],
                integration_id,
            ):
                continue

            eligible.append(row)

        if len(eligible) > 1:
            raise ValueError(
                "Assignment identity is ambiguous; no automatic merge permitted"
            )

        if len(eligible) == 1:
            return Database._record(eligible[0])

    # 4. Unknown-course enrichment.
    if metadata is not None and normalized(incoming.course) != "unknown course":
        if has_provenance:
            unknown = connection.execute(
                """
                SELECT *
                FROM assignments
                WHERE student_id = ?
                  AND source = 'lms'
                  AND (
                      integration_id = ?
                      OR (? = 'bahria' AND integration_id IS NULL)
                  )
                  AND course_key = 'unknown course'
                  AND title_key = ?
                """,
                (
                    incoming.student_id,
                    integration_id,
                    integration_id,
                    normalized(incoming.title),
                ),
            ).fetchall()
        else:
            unknown = connection.execute(
                """
                SELECT *
                FROM assignments
                WHERE student_id = ?
                  AND source = 'lms'
                  AND (
                      integration_id = ?
                      OR (? = 'bahria' AND integration_id IS NULL)
                  )
                  AND course_key = 'unknown course'
                  AND title_key = ?
                """,
                (
                    incoming.student_id,
                    integration_id,
                    integration_id,
                    normalized(incoming.title),
                ),
            ).fetchall()

        matches = []
        ambiguous = False

        for row in unknown:
            if _has_other_integration(
                connection,
                row["id"],
                integration_id,
            ):
                continue

            old = Database._record(row)

            old_metadata = []

            if has_provenance:
                entries = connection.execute(
                    """
                    SELECT metadata
                    FROM lms_records
                    WHERE student_id = ?
                      AND integration_id = ?
                      AND assignment_id = ?
                    """,
                    (
                        incoming.student_id,
                        integration_id,
                        old.id,
                    ),
                ).fetchall()

                for entry in entries:
                    try:
                        old_metadata.append(json.loads(entry["metadata"]))
                    except (TypeError, ValueError):
                        ambiguous = True

            incoming_course_id = (
                metadata.get("course_context", {}).get("id")
            )

            recorded_ids = {
                item.get("course_context", {}).get("id")
                for item in old_metadata
            } - {None, ""}

            if (
                incoming_course_id
                and recorded_ids
                and incoming_course_id not in recorded_ids
            ):
                continue

            confirmed = False

            for prior in old_metadata:
                number = normalized(
                    metadata.get("assignment_number", "")
                )
                term = normalized(metadata.get("semester", ""))

                if (
                    incoming.deadline is not None
                    and old.deadline == incoming.deadline
                    and number
                    and number == normalized(
                        prior.get("assignment_number", "")
                    )
                    and term
                    and term == normalized(prior.get("semester", ""))
                    and (
                        allow_unknown_course
                        or (
                            incoming_course_id
                            and recorded_ids == {incoming_course_id}
                        )
                    )
                ):
                    confirmed = True
                    break

            if confirmed:
                matches.append(old)
            else:
                ambiguous = True

        if ambiguous or len(matches) > 1:
            raise ValueError(
                "Unknown-course identity is ambiguous; "
                "no duplicate or cross-course merge permitted"
            )

        if matches:
            return matches[0]

    # 5. Detect uncertain reschedules.
    conflicts = connection.execute(
        """
        SELECT *
        FROM assignments
        WHERE student_id = ?
          AND course_key = ?
          AND title_key = ?
        """,
        (
            incoming.student_id,
            normalized(incoming.course),
            normalized(incoming.title),
        ),
    ).fetchall()

    for row in conflicts:
        if row["source"] == Source.LMS.value:
            row_integration = row["integration_id"]

            if (
                row_integration != integration_id
                and not _is_legacy_bahria_assignment(
                    row,
                    integration_id,
                )
            ):
                continue

        if _has_other_integration(
            connection,
            row["id"],
            integration_id,
        ):
            continue

        raise ValueError(
            "Same course/title has uncertain identity or a different "
            "deadline; manual review required"
        )

    return None


class LMSStorage:
    def __init__(self, path):
        self.database = Database(path)

        with self.database._connect() as connection:
            columns = _provenance_columns(connection)

            if columns and "integration_id" not in columns:
                raise RuntimeError(
                    "LMS provenance schema is outdated. "
                    "Run 'database-upgrade-integrations' before scanning."
                )

            connection.execute(SCHEMA)

    def import_record(
        self,
        record,
        *,
        include_updated=False,
        allow_unknown_course=False,
    ):
        incoming = record.assignment

        if incoming.source is not Source.LMS:
            raise ValueError(
                "LMSStorage.import_record only accepts LMS assignments"
            )

        integration_id = _integration_id(incoming)

        incoming = replace(
            incoming,
            integration_id=integration_id,
        )

        now = utc_now()

        with self.database._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")

            current = match_assignment(
                connection,
                incoming,
                metadata=record.metadata,
                allow_unknown_course=allow_unknown_course,
            )

            if current:
                status = current.status

                if incoming.status is Status.SUBMITTED:
                    status = Status.SUBMITTED
                elif status in (Status.NEW, Status.OVERDUE):
                    status = incoming.status

                updated = replace(
                    current,
                    course=(
                        incoming.course
                        if normalized(current.course) == "unknown course"
                        else current.course
                    ),
                    deadline=incoming.deadline or current.deadline,
                    lms_url=incoming.lms_url or current.lms_url,
                    teacher=incoming.teacher or current.teacher,
                    description=current.description or incoming.description,
                    uploaded_at=incoming.uploaded_at or current.uploaded_at,
                    status=status,
                    needs_review=(
                        incoming.needs_review
                        if current.source is Source.LMS
                        else current.needs_review or incoming.needs_review
                    ),
                    updated_at=now,
                )

                values = Database._values(updated)

                connection.execute(
                    f"""
                    UPDATE assignments
                    SET {", ".join(key + " = ?" for key in values)}
                    WHERE id = ?
                    """,
                    (*values.values(), current.id),
                )

                assignment_id = current.id
                created = False

            else:
                updated = replace(
                    incoming,
                    created_at=now,
                    updated_at=now,
                )

                values = Database._values(updated)

                cursor = connection.execute(
                    f"""
                    INSERT INTO assignments (
                        {", ".join(values)}
                    )
                    VALUES (
                        {", ".join("?" for _ in values)}
                    )
                    """,
                    tuple(values.values()),
                )

                assignment_id = cursor.lastrowid
                updated = replace(updated, id=assignment_id)
                created = True

            from app.email_notifications import enqueue_assignment

            if created and updated.status is not Status.SUBMITTED:
                enqueue_assignment(
                    connection,
                    updated,
                    "NEW_ASSIGNMENT",
                )

            elif (
                current is not None
                and current.status is not Status.SUBMITTED
                and current.deadline is not None
                and updated.deadline is not None
                and current.deadline != updated.deadline
            ):
                if updated.deadline > current.deadline:
                    deadline_event = "DEADLINE_EXTENDED"
                else:
                    deadline_event = "DEADLINE_SHORTENED"

                enqueue_assignment(
                    connection,
                    updated,
                    deadline_event,
                    previous_deadline=current.deadline,
                )

            previous = connection.execute(
                """
                SELECT metadata
                FROM lms_records
                WHERE student_id = ?
                  AND integration_id = ?
                  AND external_id = ?
                """,
                (
                    incoming.student_id,
                    integration_id,
                    incoming.external_message_id,
                ),
            ).fetchone()

            stored_metadata = (
                json.loads(previous["metadata"])
                if previous
                else {}
            )

            prior_metadata = stored_metadata.copy()

            for key, value in record.metadata.items():
                if key == "review_reasons" or value not in ("", None, [], {}):
                    stored_metadata[key] = value

            connection.execute(
                """
                INSERT INTO lms_records (
                    student_id,
                    integration_id,
                    external_id,
                    assignment_id,
                    metadata,
                    observed_at,
                    notify_pending
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(student_id, integration_id, external_id)
                DO UPDATE SET
                    assignment_id = excluded.assignment_id,
                    metadata = excluded.metadata,
                    observed_at = excluded.observed_at
                """,
                (
                    incoming.student_id,
                    integration_id,
                    incoming.external_message_id,
                    assignment_id,
                    json.dumps(stored_metadata, ensure_ascii=True),
                    now.isoformat(),
                    int(
                        created
                        and updated.status is not Status.SUBMITTED
                    ),
                ),
            )

            changed = bool(
                current
                and (
                    replace(
                        updated,
                        updated_at=current.updated_at,
                    ) != current
                    or stored_metadata != prior_metadata
                )
            )

            return (
                (updated, created, changed)
                if include_updated
                else (updated, created)
            )

    def notify_pending(self, send, student_id=None):
        sent = 0
        errors = []

        with self.database._connect() as connection:
            if student_id:
                rows = connection.execute(
                    """
                    SELECT integration_id, external_id
                    FROM lms_records
                    WHERE student_id = ?
                      AND notify_pending = 1
                    ORDER BY observed_at, integration_id, external_id
                    """,
                    (student_id,),
                ).fetchall()
            else:
                rows = connection.execute(
                    """
                    SELECT student_id, integration_id, external_id
                    FROM lms_records
                    WHERE notify_pending = 1
                    ORDER BY observed_at, student_id, integration_id, external_id
                    """
                ).fetchall()

        for pending in rows:
            owner_id = (
                student_id
                if student_id
                else pending["student_id"]
            )

            integration_id = pending["integration_id"]
            external_id = pending["external_id"]

            try:
                with self.database._connect() as connection:
                    connection.execute("BEGIN IMMEDIATE")

                    row = connection.execute(
                        """
                        SELECT a.*
                        FROM assignments AS a
                        JOIN lms_records AS l
                          ON a.id = l.assignment_id
                        WHERE l.student_id = ?
                          AND l.integration_id = ?
                          AND l.external_id = ?
                          AND l.notify_pending = 1
                        """,
                        (
                            owner_id,
                            integration_id,
                            external_id,
                        ),
                    ).fetchone()

                    if row is None:
                        continue

                    assignment = Database._record(row)

                    if assignment.status is not Status.SUBMITTED:
                        send(assignment)
                        sent += 1

                    connection.execute(
                        """
                        UPDATE lms_records
                        SET notify_pending = 0,
                            notified_at = ?
                        WHERE student_id = ?
                          AND integration_id = ?
                          AND external_id = ?
                        """,
                        (
                            utc_now().isoformat(),
                            owner_id,
                            integration_id,
                            external_id,
                        ),
                    )

            except Exception as exc:
                from app.notifier import NotificationError

                if not isinstance(
                    exc,
                    (NotificationError, OSError, sqlite3.Error),
                ):
                    raise

                errors.append(
                    "New assignment notification failed; "
                    "queued for the next manual scan."
                )

        return sent, errors
