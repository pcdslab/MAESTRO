"""Reading small JSON files the app wrote itself (fdr_summary.json, the analysis-target state)."""

import json
from pathlib import Path

MISSING = object()


def read_json(path: str | Path, default=None):
    """The parsed content of `path`, or `default` when it is missing, unreadable or not JSON.
    Pass default=MISSING to tell a missing file apart from one that holds null."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
