"""Scans past search runs so the startup restore dialog can offer to resume one, instead
of making the user hunt down the folder again through Analyze folder/file every time.

Read-only: this module never writes anything, only looks at what specollate_runner.py and
proteorift_runner.py already created under paths.engine_output_dir(<engine>)/runs/<timestamp>.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from proteomics_assistant.core import engines, paths
from proteomics_assistant.core.json_files import MISSING, read_json

MAX_RUNS = 40
_TIMESTAMP_FORMAT = paths.RUN_TIMESTAMP_FORMAT

_ENGINE_OUTPUT_DIRS = {engine: paths.engine_output_dir(engine) for engine in engines.ENGINE_KEYS}

_ENGINE_DISPLAY_NAMES = engines.DISPLAY_NAMES


@dataclass
class RunEntry:
    engine: str  # "specollate" or "proteorift"
    run_dir: Path
    timestamp: datetime
    has_fdr: bool

    @property
    def label(self) -> str:
        fdr_note = "with FDR" if self.has_fdr else "FDR unavailable"
        return f"{self.timestamp:%b %d, %Y %H:%M} — {_ENGINE_DISPLAY_NAMES[self.engine]} — {fdr_note}"


def _has_fdr(run_dir: Path) -> bool:
    summary_path = run_dir / "fdr_summary.json"
    if not summary_path.is_file():
        return False
    data = read_json(summary_path, MISSING)
    if data is MISSING:
        return False
    return bool(data.get("available"))


def list_recent_runs(limit: int = MAX_RUNS) -> list[RunEntry]:
    """Every past run folder under either engine's output dir, newest first.

    A folder whose name doesn't parse as our own timestamp format is skipped, not guessed
    at - only run_specollate()/run_proteorift() create these folders, with this exact name.
    """
    entries: list[RunEntry] = []
    for engine, output_dir in _ENGINE_OUTPUT_DIRS.items():
        runs_dir = output_dir / "runs"
        if not runs_dir.is_dir():
            continue
        for run_dir in runs_dir.iterdir():
            if not run_dir.is_dir():
                continue
            try:
                timestamp = datetime.strptime(run_dir.name, _TIMESTAMP_FORMAT)
            except ValueError:
                continue
            entries.append(RunEntry(engine=engine, run_dir=run_dir, timestamp=timestamp, has_fdr=_has_fdr(run_dir)))
    entries.sort(key=lambda e: e.timestamp, reverse=True)
    return entries[:limit]
