
"""Shared orchestration for bounded, noninteractive LMS background scans.

Provider-specific browser behavior is delegated to a registered integration
runtime. Shared responsibilities include locking, cooldowns, notifications,
integration status, scan lifecycle events, and report delivery.
"""

import fcntl
import hashlib
import json
import os
import sqlite3
import time

from contextlib import contextmanager
from datetime import datetime, timezone

from app.lms.events import event
from app.lms.base import LMSError
from app.lms.integrations import registry
from app.lms.extraction import read_assignment_table
from app.lms.integrations.runtime import AuthExpired
from app.lms.session import (
    has_session,
    private_directory,
    read_state,
    save_state,
    browser_context,
    playwright_session,
    login_page,
)
from app.notifier import DesktopNotifier, NotificationError


AUTH_COOLDOWN = 24 * 60 * 60


def _runtime(integration_id="bahria"):
    """Resolve the registered background runtime."""
    return registry.get(integration_id).create_background_runtime()


# Compatibility wrappers retained for existing Bahria callers.


def target_path(settings):
    return _runtime("bahria").target_path(settings)


def recover_session(context, settings):
    return _runtime("bahria").recover_session(context, settings)


def check_auth(page, response=None):
    return _runtime("bahria").check_auth(
        page,
        response,
        login_page_fn=login_page,
    )


def load_target(settings):
    return _runtime("bahria").load_target(settings)


def fetch_table(context, target):
    return _runtime("bahria").fetch_table(context, target)


def configure_target(settings, context, page, table):
    return _runtime("bahria").configure_target(
        settings,
        context,
        page,
        table,
    )


def auth_notice_path(local_settings, student_id=None):
    directory = local_settings.data_dir

    if student_id:
        directory = directory / "students" / student_id

    return directory / "lms-auth-notice.json"


def clear_auth_notice(local_settings, student_id=None):
    """Explicit reset, even when reauthentication returns identical cookies."""
    save_state(auth_notice_path(local_settings, student_id), {})


def private_json(path):
    """Read a private JSON object without exposing its contents."""
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise LMSError("LMS background configuration must be private.")

    value = json.loads(path.read_text())

    if not isinstance(value, dict):
        raise LMSError("Invalid LMS background configuration.")

    return value


@contextmanager
def scan_lock(directory):
    """Acquire a nonblocking, process-wide scan lock."""
    private_directory(directory)

    fd = os.open(
        directory / "lms-scan.lock",
        os.O_CREAT | os.O_APPEND | os.O_WRONLY | os.O_NOFOLLOW,
        0o600,
    )

    with os.fdopen(fd, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return

        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def run_background(
    settings,
    local_settings,
    *,
    dry_run=False,
    notifier=None,
    playwright_factory=None,
    clock=time.time,
    multi_course=False,
    discover_only=False,
    verbose=False,
    report_email=False,
    student_id=None,
    integration_id="bahria",
):
    """Run one bounded scan using the selected integration runtime."""
    from playwright.sync_api import sync_playwright, Error

    notifier = notifier or DesktopNotifier()

    integration = registry.get(integration_id)
    canonical_integration_id = integration.integration_id
    runtime = integration.create_background_runtime()

    state_file = auth_notice_path(local_settings, student_id)

    result_code = 1
    event("scan_started", dry_run=dry_run)

    try:
        lock_directory = (
            settings.state_path.parent
            if student_id
            else local_settings.data_dir
        )

        with scan_lock(lock_directory) as acquired:
            if not acquired:
                event("scan_skipped_already_running")
                result_code = 1 if report_email or student_id else 0
                return result_code

            notice = private_json(state_file) if state_file.exists() else {}

            fingerprint = (
                hashlib.sha256(settings.state_path.read_bytes()).hexdigest()
                if settings.state_path.exists()
                else "missing"
            )

            now = clock()

            if (
                not dry_run
                and notice.get("fingerprint") == fingerprint
                and now < notice.get("retry_after", 0)
            ):
                event("authentication_required_cooldown")
                result_code = 1 if report_email or student_id else 0
                return result_code

            try:
                if not has_session(settings):
                    raise AuthExpired("LMS session absent.")

                state = read_state(settings.state_path)
                target = runtime.load_target(settings)

                with playwright_session(
                    playwright_factory or sync_playwright
                ) as playwright:
                    with browser_context(
                        playwright,
                        settings,
                        headless=True,
                        state=state,
                    ) as context:
                        context.set_default_timeout(15000)

                        for attempt in range(2):
                            try:
                                result = runtime.scan(
                                    context,
                                    target,
                                    local_settings,
                                    notifier,
                                    dry_run=dry_run,
                                    multi_course=multi_course,
                                    discover_only=discover_only,
                                    verbose=verbose,
                                    report_email=report_email,
                                    student_id=student_id,
                                )
                                break

                            except AuthExpired:
                                if (
                                    attempt
                                    or not settings.profile_path
                                    or not recover_session(context, settings)
                                ):
                                    raise

                                event("authentication_recovery_attempted")

                        if not dry_run:
                            save_state(
                                settings.state_path,
                                context.storage_state(indexed_db=True),
                            )

                        if not dry_run and notice:
                            save_state(state_file, {})

                        if not dry_run and student_id:
                            from app.database import Database
                            from app.student_integrations import (
                                set_student_integration_auth_status,
                                set_student_integration_last_scan,
                            )

                            database = Database(local_settings.database_path)

                            # The scan reached the provider successfully,
                            # even if some individual records had errors.
                            set_student_integration_auth_status(
                                database,
                                student_id,
                                canonical_integration_id,
                                "ACTIVE",
                            )

                            # Only a fully error-free scan advances the
                            # last-successful-scan timestamp.
                            if not result["errors"]:
                                scanned_at = datetime.fromtimestamp(
                                    clock(),
                                    timezone.utc,
                                ).isoformat()

                                set_student_integration_last_scan(
                                    database,
                                    student_id,
                                    canonical_integration_id,
                                    scanned_at,
                                )

                        event(
                            "scan_result",
                            parsed=result["parsed"],
                            new=result["new"],
                            existing=result["existing"],
                            updated=result["updated"],
                            requiring_review=result["review"],
                            errors=len(result["errors"]),
                            notified=result["notified"],
                        )

                        if report_email:
                            from app.assignment_report import (
                                send_assignment_report,
                            )

                            send_assignment_report(result)

                        result_code = int(bool(result["errors"]))

            except AuthExpired:
                event("authentication_required")

                if not dry_run and student_id:
                    from app.database import Database
                    from app.student_integrations import (
                        set_student_integration_auth_status,
                    )

                    set_student_integration_auth_status(
                        Database(local_settings.database_path),
                        student_id,
                        canonical_integration_id,
                        "LOGIN_REQUIRED",
                    )

                if report_email:
                    print(
                        "Report not sent: run "
                        f"python -m app.main "
                        f"{runtime.authentication_command(student_id)}."
                    )
                    result_code = 1
                    return result_code

                if not dry_run:
                    last = notice.get("notified_at", 0)

                    if not last or now - last >= AUTH_COOLDOWN:
                        try:
                            command = runtime.authentication_command(student_id)

                            notifier.send(
                                f"{runtime.display_name} login required",
                                (
                                    "Your saved LMS session expired. Run: "
                                    f"python -m app.main {command}"
                                ),
                            )
                            last = now

                        except NotificationError:
                            event("authentication_notification_failed")

                    from app.email_notifications import notify_auth_expired

                    notify_auth_expired(
                        local_settings.database_path,
                        fingerprint,
                        now,
                        student_id=student_id,
                    )

                    save_state(
                        state_file,
                        {
                            "fingerprint": fingerprint,
                            "retry_after": now + AUTH_COOLDOWN,
                            "notified_at": last,
                        },
                    )

                result_code = 1 if student_id else 0

    except (
        LMSError,
        Error,
        OSError,
        sqlite3.Error,
        ValueError,
        KeyError,
        TypeError,
    ) as exc:
        # Log only the exception class; browser errors may contain private URLs.
        event(
            "scan_error",
            errors=1,
            error_type=type(exc).__name__,
            error_message=(
                str(exc) if isinstance(exc, LMSError) else None
            ),
            missing_file=(
                os.path.basename(exc.filename)
                if isinstance(exc, FileNotFoundError) and exc.filename
                else None
            ),
        )

    finally:
        event("scan_completed", exit_code=result_code)

    return result_code
