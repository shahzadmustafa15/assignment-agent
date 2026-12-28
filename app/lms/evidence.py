"""Conservative LMS evidence handling.

Bahria Download.php tokens are opaque binary envelopes. Their contents have
not been verified, so they must never establish submission or attachment data.
"""
import re


def download_evidence(href: str, page_url: str) -> dict | None:
    """Reject opaque download links as unverified evidence.

    Kept for compatibility with existing parser callers. Do not decode,
    follow, store, or interpret the Download.php token.
    """
    return None


def submission_evidence(cell, page_url):
    """Determine submission only from an explicit textual status."""
    if not isinstance(cell, dict):
        return False, 'Malformed submission cell; status cannot be verified', True

    text = ' '.join(str(cell.get('text', '')).split())

    negative = bool(
        re.search(r'\b(?:no submission|not submitted)\b', text, re.I)
    )
    explicit = bool(
        re.fullmatch(
            r'(?:submitted|submission received|successfully submitted)'
            r'(?:\s+on\s+.+)?',
            text,
            re.I
        )
    )

    if negative:
        return False, 'Explicit no-submission text', False

    if explicit:
        return True, 'Explicit affirmative submission status', False

    return (
        False,
        'No verified submission; label or filename text alone is insufficient',
        True
    )


def action_evidence(cell, page_url):
    if not isinstance(cell, dict):
        return {'type': 'malformed', 'url': None, 'id': None, 'verified': False}
    links = cell.get('links', [])
    buttons = cell.get('buttons', [])
    forms = cell.get('forms', [])
    if not isinstance(links, list) or not isinstance(buttons, list) or not isinstance(forms, list):
        return {'type': 'malformed', 'url': None, 'id': None, 'verified': False}
    kind = 'text'
    if forms:
        kind = 'form (not executed)'
    elif buttons:
        kind = 'button (not clicked)'
    elif links:
        if any(not isinstance(link, dict) for link in links):
            return {'type': 'malformed', 'url': None, 'id': None, 'verified': False}
        kind = 'JavaScript (not executed)' if any(link.get('has_handler') or str(link.get('href', '')).lower().startswith('javascript:') for link in links) else 'anchor (unverified; not followed)'
    verified = kind == 'text' and cell.get('text', '').strip().casefold() == 'deadline exceeded'
    # Real inspected Action cells are plain text, without IDs or detail links.
    # Never reinterpret a download key as an assignment ID or detail URL.
    return {'type': kind, 'url': None, 'id': None, 'verified': verified}
