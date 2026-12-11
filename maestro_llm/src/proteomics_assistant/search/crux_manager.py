"""Finds or installs the Crux binary that Percolator runs through.

Same idea as ollama_manager: the app locates a working crux, and if there is none
it downloads the official release into its own folder, so the user never has to
install anything by hand.

Why the x86_64 build: the arm64 build of Crux 4.3.2 segfaults inside percolator,
while the x86_64 build works. On Apple Silicon the x86_64 build runs under Rosetta 2.
"""

import os
import platform
import shutil
import stat
import subprocess
import zipfile
from collections.abc import Callable
from pathlib import Path

from proteomics_assistant.core import paths
from proteomics_assistant.core import verified_download

CRUX_VERSION = "4.3.2"
_ARCHIVE_NAME = f"crux-{CRUX_VERSION}.Darwin.x86_64"
RELEASE_URL = (
    f"https://github.com/crux-toolkit/crux-toolkit/releases/download/crux-{CRUX_VERSION}/{_ARCHIVE_NAME}.zip"
)
# From the GitHub release's asset digest. A download that does not match is deleted, not used.
ARCHIVE_SHA256 = "13ce5a93ebb1d22ee7dc2e237e3aeca965e4496578189bea237b512680803dc1"
INSTALL_DIR = paths.crux_dir()
LAUNCHER_PATH = INSTALL_DIR / "bin" / "crux"
_VERIFIED_MARKER = INSTALL_DIR / ".verified"

ROSETTA_HINT = "Rosetta 2 is required on Apple Silicon. Install it with: softwareupdate --install-rosetta --agree-to-license"


def _is_apple_silicon() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def _runs(binary: str) -> bool:
    """True if crux starts and prints its usage text (a crashing build fails this)."""
    try:
        completed = subprocess.run([binary, "percolator"], capture_output=True, text=True, timeout=30, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return False
    return completed.returncode >= 0 and "USAGE" in (completed.stdout + completed.stderr)


def find_crux() -> str | None:
    """Return the first crux we can use: CRUX_BIN, then our own install, then PATH."""
    override = os.environ.get("CRUX_BIN")
    if override:
        return override
    if LAUNCHER_PATH.exists() and _is_verified_install():
        return str(LAUNCHER_PATH)
    return shutil.which("crux")


def _check_rosetta() -> None:
    if not _is_apple_silicon():
        return
    result = subprocess.run(["arch", "-x86_64", "/usr/bin/true"], capture_output=True, check=False)  # noqa: S603, S607
    if result.returncode != 0:
        raise RuntimeError(ROSETTA_HINT)


def _write_launcher() -> None:
    """Shell wrapper so the rest of the app calls one path, whatever the architecture."""
    binary = INSTALL_DIR / _ARCHIVE_NAME / "bin" / "crux"
    if _is_apple_silicon():
        body = f'exec arch -x86_64 "{binary}" "$@"\n'
    else:
        body = f'exec "{binary}" "$@"\n'
    LAUNCHER_PATH.parent.mkdir(parents=True, exist_ok=True)
    LAUNCHER_PATH.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    LAUNCHER_PATH.chmod(0o755)


def _is_verified_install() -> bool:
    """True only for an install made from an archive that passed the SHA-256 check. An older
    install (made before the check existed) is replaced by a fresh, verified one."""
    return verified_download.is_verified(_VERIFIED_MARKER, ARCHIVE_SHA256)


def _download_verified(archive: Path) -> None:
    verified_download.download_checked(
        RELEASE_URL,
        archive,
        ARCHIVE_SHA256,
        "The downloaded Crux archive failed the SHA-256 check (got {actual}, "
        "expected {expected}). It was deleted and not installed.",
    )


def _safe_extract(zf: zipfile.ZipFile, dest: Path) -> None:
    """extractall() without trusting the archive: every entry must stay inside `dest`
    (no absolute paths, no "..") and symlink entries are rejected."""
    root = dest.resolve()
    for info in zf.infolist():
        target = (root / info.filename).resolve()
        if target != root and root not in target.parents:
            raise RuntimeError(f"Crux archive entry points outside the install folder: {info.filename!r}")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise RuntimeError(f"Crux archive contains a symlink, which is not expected: {info.filename!r}")
    zf.extractall(root)


def install_crux(log: Callable[[str], None] = print) -> str:
    """Download the official Crux release, check its SHA-256, and install it into INSTALL_DIR."""
    _check_rosetta()

    log(f"Downloading Crux {CRUX_VERSION} (~60 MB)...")
    archive = paths.temp_dir() / "crux.zip"
    try:
        _download_verified(archive)
        log("Unpacking Crux...")
        if INSTALL_DIR.exists():
            shutil.rmtree(INSTALL_DIR)
        INSTALL_DIR.mkdir(parents=True)
        with zipfile.ZipFile(archive) as zf:
            _safe_extract(zf, INSTALL_DIR)
    finally:
        archive.unlink(missing_ok=True)

    binary = INSTALL_DIR / _ARCHIVE_NAME / "bin" / "crux"
    binary.chmod(0o755)
    _write_launcher()

    if not _runs(str(LAUNCHER_PATH)):
        raise RuntimeError("Crux was installed but does not run on this Mac.")
    verified_download.mark_verified(_VERIFIED_MARKER, ARCHIVE_SHA256)
    log(f"Crux {CRUX_VERSION} is ready.")
    return str(LAUNCHER_PATH)


# The crux path ensure_crux() last confirmed works, for the rest of this process: checking it
# starts crux under Rosetta, and it was called before every FDR run. Only success is cached.
_confirmed_path: str | None = None


def forget_confirmed() -> None:
    """Called when running the confirmed crux failed, so the next ensure_crux() checks again."""
    global _confirmed_path
    _confirmed_path = None


def ensure_crux(log: Callable[[str], None] = print) -> str:
    """Return a working crux path, installing it first if none is available."""
    global _confirmed_path
    found = find_crux()
    if found and found == _confirmed_path and Path(found).exists():
        return found
    _confirmed_path = None
    if found and _runs(found):
        _confirmed_path = found
        return found
    log("Crux not found - installing it for Percolator...")
    installed = install_crux(log)
    _confirmed_path = installed
    return installed
