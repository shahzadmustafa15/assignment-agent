
"""Provider-neutral lifecycle event reporting."""

import json
from datetime import datetime, timezone


def event(name, **counts):
    """Emit a structured lifecycle event as one JSON line."""
    print(
        json.dumps(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "event": name,
                **counts,
            }
        ),
        flush=True,
    )
