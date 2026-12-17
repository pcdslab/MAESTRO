"""SHA-256-checked downloads and the ".verified" marker files, shared by crux_manager.py,
ollama_manager.py and prepare_bundle_assets.py.

A download that does not match its expected SHA-256 is deleted, never used. A marker file
holds the SHA-256 of the archive an install was made from, so an install is only trusted
when its marker names exactly the archive we expect.
"""

import hashlib
import ssl
import urllib.request
from collections.abc import Callable
from pathlib import Path

import certifi

_CHUNK = 1024 * 1024
# The frozen app and python.org Python have no usable system CA path, so HTTPS would fail
# with CERTIFICATE_VERIFY_FAILED; certifi's bundle is shipped inside the app.
_SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())


class ChecksumMismatch(RuntimeError):
    """The downloaded file did not match; it has already been deleted. `actual` is its SHA-256."""

    def __init__(self, actual: str):
        super().__init__(actual)
        self.actual = actual


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as f:
        while chunk := f.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path, expected_sha256: str, progress: Callable[[int, int], None] | None = None) -> None:
    """Download `url` to `dest`, hashing it on the way. On a mismatch `dest` is deleted and
    ChecksumMismatch is raised (callers turn it into their own user-facing message).
    `progress(done, total)` is called after every chunk; total is 0 when the size is unknown."""
    digest = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=60, context=_SSL_CONTEXT) as response, Path(dest).open("wb") as out:  # noqa: S310 - fixed https URLs
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while chunk := response.read(_CHUNK):
            out.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    if digest.hexdigest() != expected_sha256:
        Path(dest).unlink(missing_ok=True)
        raise ChecksumMismatch(digest.hexdigest())


def download_checked(
    url: str,
    dest: Path,
    expected_sha256: str,
    mismatch_message: str,
    progress: Callable[[int, int], None] | None = None,
) -> None:
    """download(), with a mismatch turned into RuntimeError(mismatch_message). The message may use
    {actual} (the downloaded file's SHA-256) and {expected} placeholders."""
    try:
        download(url, dest, expected_sha256, progress)
    except ChecksumMismatch as exc:
        raise RuntimeError(mismatch_message.format(actual=exc.actual, expected=expected_sha256)) from None


def is_verified(marker_path: Path, sha: str) -> bool:
    try:
        return Path(marker_path).read_text().strip() == sha
    except OSError:
        return False


def mark_verified(marker_path: Path, sha: str) -> None:
    Path(marker_path).write_text(sha)
