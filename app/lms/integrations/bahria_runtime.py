
"""Bahria-specific implementation of the LMS background runtime."""

import json
import re
from urllib.parse import urljoin, urlsplit
from app.lms.integrations.bahria_auth import check_auth as check_bahria_auth
from app.lms.base import LMSError, validate_url
from app.lms.integrations.runtime import AuthExpired
from app.lms.parser import public_link
from app.lms.session import save_state


class BahriaBackgroundRuntime:
    """Background operations for Bahria University's LMS."""

    display_name = "Bahria LMS"

    def target_path(self, settings):
        return settings.state_path.with_name("bahria_scan_target.json")

    def private_json(self, path):
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise LMSError("LMS background configuration must be private.")

        value = json.loads(path.read_text())

        if not isinstance(value, dict):
            raise LMSError("Invalid LMS background configuration.")

        return value

    def check_auth(self, page, response=None, *, login_page_fn=None):
      return check_bahria_auth(
        page,
        response,
        login_page_fn=login_page_fn,
    )

    def load_target(self, settings):
        target = self.private_json(self.target_path(settings))
        url = validate_url(target["url"])

        if (
            urlsplit(url).hostname != "lms.bahria.edu.pk"
            or public_link(url, url) != url
        ):
            raise LMSError("Unverified LMS background target.")

        if not target.get("course") or not target.get("semester"):
            raise LMSError(
                "LMS background target requires a verified course and semester."
            )

        return target

    def fetch_table(self, context, target):
        """Replay only a verified read-only page URL."""
        from app.lms import background

        page = context.new_page()

        try:
            response = page.goto(
                target["url"],
                wait_until="domcontentloaded",
                timeout=45000,
            )
            background.check_auth(page, response)

            if urlsplit(page.url).netloc != urlsplit(target["url"]).netloc:
                raise AuthExpired(
                    "LMS session redirected outside the configured origin."
                )

            table = background.read_assignment_table(page)

            if (
                table["course"] != target["course"]
                or table["semester"] != target["semester"]
            ):
                raise LMSError(
                    "Saved LMS URL no longer selects the verified "
                    "course/semester; reconfigure it."
                )

            return table
        finally:
            page.close()

    def configure_target(self, settings, context, page, table):
        """Verify URL replay before storing a background target."""
        from app.lms import background

        url = page.url

        if (
            urlsplit(url).hostname != "lms.bahria.edu.pk"
            or public_link(url, url) != url
            or not table["course"]
            or not table["semester"]
        ):
            raise LMSError(
                "Selected LMS page is not a safe replayable course URL."
            )

        target = {
            "url": url,
            "course": table["course"],
            "semester": table["semester"],
        }

        save_state(
            settings.state_path,
            context.storage_state(indexed_db=True),
        )

        background.fetch_table(context, target)
        save_state(self.target_path(settings), target)

        print(
            "Private background course target saved and replay verified. "
            "No timer was installed or enabled."
        )

    def recover_session(self, context, settings):
        """Attempt one safe CMS-to-LMS handoff using the actual portal link."""
        portal = urlsplit(settings.portal_url)

        if (
            portal.scheme != "https"
            or not (portal.hostname or "").endswith(".bahria.edu.pk")
        ):
            return False

        page = context.new_page()

        try:
            response = page.goto(
                settings.portal_url,
                wait_until="domcontentloaded",
                timeout=45000,
            )
            self.check_auth(page, response)

            if urlsplit(page.url).netloc != portal.netloc:
                return False

            links = page.get_by_role(
                "link",
                name=re.compile(r"^\s*Go To LMS\s*$", re.I),
            )

            visible = [
                links.nth(index)
                for index in range(links.count())
                if links.nth(index).is_visible()
            ]

            if len(visible) != 1:
                return False

            href = visible[0].get_attribute("href")

            if not href:
                return False

            url = urljoin(page.url, href)
            destination = urlsplit(url)

            if (
                destination.scheme != "https"
                or destination.username
                or destination.password
                or not (destination.hostname or "").endswith(
                    ".bahria.edu.pk"
                )
            ):
                return False

            response = page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=45000,
            )
            self.check_auth(page, response)

            return urlsplit(page.url).hostname == "lms.bahria.edu.pk"

        except AuthExpired:
            return False
        finally:
            page.close()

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
    ):
        from app.lms.scan import scan_table

        if multi_course or report_email:
            from app.lms.courses import scan_courses

            report_options = (
                {
                    "include": "",
                    "exclude": "",
                    "notify": False,
                    "report_details": True,
                }
                if report_email
                else {}
            )

            result = scan_courses(
                context,
                target,
                local_settings.database_path,
                notifier,
                dry_run=dry_run,
                verbose=verbose,
                discover_only=discover_only,
                student_id=student_id or "shahzad",
                **report_options,
            )

            if result.get("auth_expired"):
                raise AuthExpired(
                    "LMS session expired during course navigation."
                )

            return result

        from app.lms import background

        table = background.fetch_table(context, target)

        background.event("authentication_valid")

        return scan_table(
            table,
            local_settings.database_path,
            notifier,
            dry_run=dry_run,
            verbose=verbose,
            student_id=student_id or "shahzad",
        )

    def authentication_command(self, student_id=None):
        if student_id:
            return f"python -m app.main student-auth {student_id}"

        return "python -m app.main lms-auth"
