"""The one place that decides where the app keeps things on disk.

Everything the app itself owns lives in its own isolated folders (found through
QStandardPaths), so "Delete the App" can remove all of it in one go:

- data_dir():      ~/Library/Application Support/ProteomicsAssistant
    workspace/       every search run and every file the code sandbox writes
    crux/            the verified Crux install
    ollama/          the app's private Ollama (only when the user's own one is not usable)
    settings.ini     the app's settings (project folder, ...)
- cache_dir():     ~/Library/Caches/ProteomicsAssistant (temp files, sandbox scratch)
- logs_dir():      ~/Library/Logs/ProteomicsAssistant

The only place outside these folders that the app writes to is the project folder the user
picks. Files get there only when the user clicks "Save to project folder".
"""

import shutil
import sys
from datetime import datetime
from pathlib import Path

from PyQt6.QtCore import QCoreApplication, QSettings, QStandardPaths

APP_NAME = "ProteomicsAssistant"

# QStandardPaths builds its folder names from these. The organization is left empty on
# purpose: otherwise the folders become .../Application Support/<org>/ProteomicsAssistant
# and existing installs would lose their data.
QCoreApplication.setApplicationName(APP_NAME)
QCoreApplication.setOrganizationName("")

# Name of every dated folder the app creates (runs/<timestamp>, spectra_graphs/<timestamp>).
# run_history parses run folder names back with this same format.
RUN_TIMESTAMP_FORMAT = "%Y-%m-%d_%H-%M-%S"


def _location(kind: QStandardPaths.StandardLocation) -> Path:
    return Path(QStandardPaths.writableLocation(kind))


def _ensure(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def data_dir() -> Path:
    return _ensure(_location(QStandardPaths.StandardLocation.AppDataLocation))


def cache_dir() -> Path:
    return _ensure(_location(QStandardPaths.StandardLocation.CacheLocation))


def logs_dir() -> Path:
    # Qt has no "logs" location; ~/Library/Logs/<app> is the macOS convention.
    home = _location(QStandardPaths.StandardLocation.HomeLocation)
    return _ensure(home / "Library" / "Logs" / APP_NAME)


def workspace_dir() -> Path:
    return _ensure(data_dir() / "workspace")


def is_inside_workspace(path: str | Path, include_root: bool = True) -> bool:
    """Whether `path` (symlinks resolved) is inside the workspace. With include_root=False the
    workspace folder itself does not count, only something below it."""
    workspace = workspace_dir().resolve()
    resolved = Path(path).resolve()
    return workspace in resolved.parents or (include_root and resolved == workspace)


def engine_output_dir(engine: str) -> Path:
    """Parent of runs/<timestamp>/ for one search engine ("specollate" or "proteorift")."""
    return workspace_dir() / engine


def new_run_dir(engine: str) -> Path:
    return _ensure(engine_output_dir(engine) / "runs" / datetime.now().strftime(RUN_TIMESTAMP_FORMAT))


def new_spectra_dir() -> Path:
    """One dated folder per picked .mgf file, for the spectrum images drawn from it."""
    return _ensure(workspace_dir() / "spectra_graphs" / datetime.now().strftime(RUN_TIMESTAMP_FORMAT))


def analysis_mirrors_dir() -> Path:
    """Sandbox working folders for result folders that live outside the workspace."""
    return _ensure(workspace_dir() / "analyses")


def crux_dir() -> Path:
    return data_dir() / "crux"


def ollama_dir() -> Path:
    return data_dir() / "ollama"


def temp_dir() -> Path:
    return _ensure(cache_dir() / "tmp")


def remove_stale_search_temp() -> list[Path]:
    """Delete the per-search folders a search left in temp_dir() when the app quit mid-search
    (their finally never ran). Call only while holding the single-instance lock, so no running
    search owns them. Nothing else in temp_dir() is touched (crux.zip, ollama-darwin.tgz, ...).
    The staging folders hold symlinks to the user's files; rmtree removes the links, not them."""
    removed = []
    for folder in temp_dir().iterdir():
        if folder.is_dir() and not folder.is_symlink() and folder.name.startswith(("specollate_stage_", "specollate_patch_")):
            shutil.rmtree(folder, ignore_errors=True)
            removed.append(folder)
    return removed


def sandbox_scratch_dir() -> Path:
    return _ensure(cache_dir() / "sandbox")


def lock_file_path() -> Path:
    return data_dir() / "app.lock"


def app_log_path() -> Path:
    return logs_dir() / "app.log"


def ollama_serve_log_path() -> Path:
    return logs_dir() / "ollama_serve.log"


def resources_dir() -> Path:
    """Read-only files shipped with the app: the model weights and the sample dataset."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    # desktop_app/src/proteomics_assistant/core/paths.py -> desktop_app/resources
    return Path(__file__).resolve().parents[3] / "resources"


def app_bundle_path() -> Path | None:
    """The .app folder when running packaged (Contents/MacOS/<binary> -> the .app), else None."""
    if not getattr(sys, "frozen", False):
        return None
    bundle = Path(sys.executable).resolve().parents[2]
    return bundle if bundle.suffix == ".app" else None


def legacy_paths() -> list[Path]:
    """Folders earlier versions of the app wrote to, outside the isolated folders."""
    home = _location(QStandardPaths.StandardLocation.HomeLocation)
    downloads = home / "Downloads"
    return [
        downloads / "specollate_test",
        downloads / "proteorift_test",
        downloads / "spectra_graphs",
        home / ".cache" / "proteorift",  # ProteoRift/SpeCollate weights downloaded from HuggingFace
    ]


# ---------------------------------------------------------------- settings and project folder


def settings() -> QSettings:
    # An .ini inside data_dir() rather than the macOS plist, so the settings are removed
    # together with everything else the app owns.
    return QSettings(str(data_dir() / "settings.ini"), QSettings.Format.IniFormat)


def default_project_dir() -> Path:
    return _location(QStandardPaths.StandardLocation.DocumentsLocation) / APP_NAME


def project_dir() -> Path:
    value = settings().value("project_dir", "", type=str)
    return Path(value) if value else default_project_dir()


def project_dir_problem(path: str | Path) -> str | None:
    """Why `path` cannot be the project folder, or None if it can. It must not be one of the
    app's own folders or inside one: "Delete the App" removes those, and the project folder is
    what it promises to keep. A folder that merely contains them (~, ~/Library) is allowed.

    The path is resolve()d (symlinks, ".."), then each existing folder on the way up is compared
    by device and inode, which also catches a differently-cased name on macOS's case-insensitive
    disk; parts that do not exist yet (the folder is created on Launch) are skipped."""
    app_folders = {"the app's data folder": data_dir(), "the app's cache folder": cache_dir(), "the app's logs folder": logs_dir()}
    app_ids = {}
    for label, folder in app_folders.items():
        st = folder.stat()
        app_ids[(st.st_dev, st.st_ino)] = (label, folder)
    candidate = Path(path).expanduser().resolve()
    for folder in (candidate, *candidate.parents):
        try:
            st = folder.stat()
        except OSError:
            continue
        hit = app_ids.get((st.st_dev, st.st_ino))
        if hit is not None:
            label, app_folder = hit
            return (
                f"{path} is inside {label} ({app_folder}). \"Delete the App\" removes that folder, "
                "so your saved results would be deleted with it. Please choose a folder outside it."
            )
    return None


def set_setting(key: str, value) -> None:
    """Store one setting and write it to disk right away."""
    s = settings()
    s.setValue(key, value)
    s.sync()


def set_project_dir(path: str | Path) -> None:
    set_setting("project_dir", str(path))


def export_to_project(source: Path, relative_dest: Path) -> Path:
    """Copy a file or folder from the workspace into the project folder; returns the copy's path.

    Symlinks are not copied: in sandbox working folders they point at the user's own files,
    which are already outside the app.
    """
    dest = project_dir() / relative_dest
    dest.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(
            source,
            dest,
            dirs_exist_ok=True,
            ignore=lambda folder, names: [n for n in names if (Path(folder) / n).is_symlink()],
        )
    else:
        shutil.copy2(source, dest)
    return dest
