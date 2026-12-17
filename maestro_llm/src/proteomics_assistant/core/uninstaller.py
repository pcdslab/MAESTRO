""""Delete the App": removes everything the app put on this Mac.

- the app's data folder (workspace with all runs, Crux, the private Ollama and its models,
  settings), its caches and its logs
- qwen3:14b from the user's own Ollama - only if this app downloaded it there
- folders earlier versions wrote outside the isolated folders (~/Downloads/specollate_test, ...)
- the .app itself (moved to the Trash)

The project folder is NOT deleted: those are the user's own saved results.
"""

import shutil
from pathlib import Path

from PyQt6.QtCore import QFile

from proteomics_assistant.llm import ollama_manager
from proteomics_assistant.core import paths


def planned_removals() -> list[Path]:
    """Everything that will be deleted, computed before deleting anything: paths.*() create
    their folders on access, so they must not be called again once deletion has started."""
    targets = [paths.data_dir(), paths.cache_dir(), paths.logs_dir(), *paths.legacy_paths()]
    project = paths.project_dir().resolve()
    # Never delete the user's project folder, even if they pointed it inside one of these.
    return [t for t in targets if t.exists() and not (t.resolve() == project or t.resolve() in project.parents)]


def uninstall(log=print) -> list[str]:
    """Remove everything. Returns the problems hit along the way (empty = all removed)."""
    problems: list[str] = []
    removals = planned_removals()
    bundle = paths.app_bundle_path()
    remove_model = ollama_manager.pulled_model_into_user_ollama()

    log("Stopping the model server...")
    ollama_manager.stop_server()
    ollama_manager.kill_leftover_private_server()

    if remove_model:
        log(f"Removing {ollama_manager.REQUIRED_MODEL} from your Ollama...")
        status = ollama_manager.remove_model_from_user_ollama()
        if not status.startswith("Removed"):
            problems.append(status)

    for target in removals:
        log(f"Deleting {target}...")
        try:
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError as exc:
            problems.append(f"Could not delete {target}: {exc}")

    if bundle is not None:
        log(f"Moving {bundle.name} to the Trash...")
        ok, _ = QFile.moveToTrash(str(bundle))
        if not ok:
            problems.append(f"Could not move {bundle} to the Trash; drag it there yourself.")
    return problems
