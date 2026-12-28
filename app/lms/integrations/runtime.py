
"""Contracts shared by LMS background runtimes."""

from typing import Any, Protocol

from app.lms.base import LMSError


class AuthExpired(LMSError):
    """Raised when an integration requires the user to authenticate again."""


class BackgroundRuntime(Protocol):
    """Provider-specific operations required by shared background orchestration."""

    display_name: str

    def target_path(self, settings):
        ...

    def load_target(self, settings):
        ...

    def fetch_table(self, context, target):
        ...

    def recover_session(self, context, settings) -> bool:
        ...

    def configure_target(self, settings, context, page, table):
        ...

    def scan(
        self,
        context,
        target,
        local_settings,
        notifier,
        *,
        dry_run=False,
        multi_course=False,
        discover_only=False,
        verbose=False,
        report_email=False,
        student_id=None,
    ) -> dict[str, Any]:
        ...

    def authentication_command(self, student_id=None) -> str:
        ...
