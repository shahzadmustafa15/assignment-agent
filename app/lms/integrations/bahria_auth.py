
"""Bahria LMS authentication-state detection."""

from app.lms.base import LMSError
from app.lms.integrations.runtime import AuthExpired
from app.lms.session import login_page


def check_auth(page, response=None, *, login_page_fn=None):
    """Raise a safe error when the Bahria LMS session is no longer valid."""
    if login_page_fn is None:
        login_page_fn = login_page

    if response is not None and response.status in (401, 403):
        raise AuthExpired("LMS login required.")

    if login_page_fn(page):
        raise AuthExpired("LMS login required.")

    signin = page.get_by_role("link", name="Sign In", exact=True)

    if signin.count() and signin.first.is_visible():
        raise AuthExpired("LMS login required.")

    if response is not None and response.status >= 400:
        raise LMSError(
            "LMS returned an HTTP error; no retry this run."
        )
