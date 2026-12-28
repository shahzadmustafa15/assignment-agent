"""Explicit capability declarations for LMS integrations."""

from dataclasses import dataclass


@dataclass(frozen=True)
class IntegrationCapabilities:
    """Features an integration actually supports."""

    authentication: bool = False
    session_status: bool = False
    manual_scan: bool = False
    background_scan: bool = False
    course_discovery: bool = False
    assignment_scan: bool = False
    inspection: bool = False
    