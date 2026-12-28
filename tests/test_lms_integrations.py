
"""Integration identity and isolation tests for LMS assignment storage."""

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from app.lms.extraction import HEADERS
from app.lms.parser import parse_assignment_table
from app.lms.storage import LMSStorage
from app.models import Source


@pytest.fixture
def table():
    values = [
        "2",
        "Assignment 2",
        "Individual work",
        "Not submitted",
        "",
        "",
        "Submit",
        "September 22, 2026 at 11:59 PM",
    ]
    return {
        "headers": list(HEADERS),
        "rows": [[
            {
                "text": value,
                "colspan": 1,
                "rowspan": 1,
                "links": [],
                "buttons": [],
            }
            for value in values
        ]],
        "course": "Artificial Intelligence",
        "semester": "Fall 2026",
        "page_url": "https://lms.example.edu/assignments",
    }


def _parsed_record(table, integration_id="bahria"):
    snapshot = deepcopy(table)
    records, errors = parse_assignment_table(
        snapshot,
        now=datetime(2026, 9, 18, tzinfo=timezone.utc),
    )
    assert not errors
    assert len(records) == 1

    record = records[0]
    return replace(
        record,
        assignment=replace(
            record.assignment,
            integration_id=integration_id,
        ),
    )


def test_same_external_id_is_isolated_between_integrations(database, table):
    """Two LMS providers may legitimately reuse the same external ID."""
    bahria_record = _parsed_record(table, "bahria")
    canvas_record = _parsed_record(table, "canvas")

    store = LMSStorage(database.path)

    bahria_assignment, bahria_new = store.import_record(bahria_record)
    canvas_assignment, canvas_new = store.import_record(canvas_record)

    assert bahria_new
    assert canvas_new
    assert bahria_assignment.id != canvas_assignment.id
    assert len(database.list_assignments()) == 2

    with database._connect() as connection:
        rows = connection.execute(
            """
            SELECT integration_id, external_id, assignment_id
            FROM lms_records
            WHERE student_id = ?
            ORDER BY integration_id
            """,
            (bahria_assignment.student_id,),
        ).fetchall()

    assert len(rows) == 2
    assert {
        (row["integration_id"], row["assignment_id"])
        for row in rows
    } == {
        ("bahria", bahria_assignment.id),
        ("canvas", canvas_assignment.id),
    }

    bahria_again, bahria_again_new = store.import_record(bahria_record)
    canvas_again, canvas_again_new = store.import_record(canvas_record)

    assert not bahria_again_new
    assert not canvas_again_new
    assert bahria_again.id == bahria_assignment.id
    assert canvas_again.id == canvas_assignment.id


def test_same_natural_identity_is_isolated_between_integrations(database, table):
    """Matching title, course and deadline must not merge different LMS providers."""
    bahria_record = _parsed_record(table, "bahria")
    canvas_record = _parsed_record(table, "canvas")

    canvas_record = replace(
        canvas_record,
        assignment=replace(
            canvas_record.assignment,
            external_message_id="canvas-assignment-42",
        ),
    )

    store = LMSStorage(database.path)

    bahria_assignment, bahria_new = store.import_record(bahria_record)
    canvas_assignment, canvas_new = store.import_record(canvas_record)

    assert bahria_new
    assert canvas_new
    assert bahria_assignment.id != canvas_assignment.id
    assert len(database.list_assignments()) == 2

    with database._connect() as connection:
        rows = connection.execute(
            """
            SELECT integration_id, assignment_id
            FROM lms_records
            WHERE student_id = ?
            ORDER BY integration_id
            """,
            (bahria_assignment.student_id,),
        ).fetchall()

    assert {
        (row["integration_id"], row["assignment_id"])
        for row in rows
    } == {
        ("bahria", bahria_assignment.id),
        ("canvas", canvas_assignment.id),
    }


def test_gmail_assignment_can_be_associated_with_one_lms_integration(database, table):
    """A matching Gmail assignment remains the canonical assignment."""
    record = _parsed_record(table, "bahria")

    gmail_assignment = database.create_assignment(
        replace(
            record.assignment,
            source=Source.GMAIL,
            integration_id=None,
            external_message_id="gmail-message-42",
            description="Original Gmail description",
        )
    )

    imported, new = LMSStorage(database.path).import_record(record)

    assert not new
    assert imported.id == gmail_assignment.id
    assert imported.source is Source.GMAIL
    assert imported.integration_id is None
    assert imported.external_message_id == "gmail-message-42"
    assert imported.description == "Original Gmail description"

    with database._connect() as connection:
        rows = connection.execute(
            """
            SELECT integration_id, assignment_id
            FROM lms_records
            WHERE student_id = ?
            """,
            (gmail_assignment.student_id,),
        ).fetchall()

    assert len(rows) == 1
    assert rows[0]["integration_id"] == "bahria"
    assert rows[0]["assignment_id"] == gmail_assignment.id
