"""Opaque Bahria download tokens must not be interpreted as evidence."""

from app.lms.evidence import download_evidence


def test_urlsafe_binary_download_token_is_not_accepted():
    page_url = "https://lms.bahria.edu.pk/Student/Assignments.aspx"

    # Representative URL-safe Base64-shaped opaque token.
    # Its alphabet alone does not establish its decoded meaning.
    key = "A" * 368 + "_"

    href = f"/Student/Download.php?k={key}"
    assert download_evidence(href, page_url) is None


def test_malformed_or_external_download_links_are_not_accepted():
    page_url = "https://lms.bahria.edu.pk/Student/Assignments.aspx"

    assert download_evidence("javascript:submit()", page_url) is None
    assert download_evidence(
        "https://other.example.edu/Student/Download.php?k=opaque",
        page_url
    ) is None
