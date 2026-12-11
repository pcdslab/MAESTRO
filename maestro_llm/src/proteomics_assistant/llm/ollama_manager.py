"""Finds or starts the Ollama server the app talks to, and pulls the required model.

Two cases:

1. The user already has their own Ollama, new enough for our model (MIN_OLLAMA_VERSION):
   it is reused as-is on its normal port 11434, with the user's own models folder. If it is
   installed but not running, its own binary is started.
2. Otherwise (no Ollama, or an older one): the app downloads its own Ollama release
   (pinned version, SHA-256 checked) into its isolated folder and runs it on a separate port
   (OLLAMA_HOST=127.0.0.1:11435) with its own models folder (OLLAMA_MODELS), so the user's
   install, models and settings are never touched.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import tarfile
import time
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import ollama

from proteomics_assistant.llm import ollama_client
from proteomics_assistant.core import paths
from proteomics_assistant.core import processes
from proteomics_assistant.core import verified_download
from proteomics_assistant.llm.ollama_client import MODEL_NAME as REQUIRED_MODEL

USER_HOST = "http://127.0.0.1:11434"
PRIVATE_PORT = 11435
PRIVATE_HOST = f"http://127.0.0.1:{PRIVATE_PORT}"

# qwen3 itself needs Ollama 0.6.6+, and the `think` parameter ollama_client sends on every
# call needs 0.9.0+. Older servers get our private Ollama instead.
MIN_OLLAMA_VERSION = (0, 9, 0)

PRIVATE_OLLAMA_VERSION = "0.34.4"
PRIVATE_OLLAMA_URL = f"https://github.com/ollama/ollama/releases/download/v{PRIVATE_OLLAMA_VERSION}/ollama-darwin.tgz"
# From the GitHub release's asset digest, checked again locally after download.
PRIVATE_OLLAMA_SHA256 = "e9c8fddaab5f48f47f2c4ae3d23d0732f5182417125353faeed2188e34a22799"

_STARTUP_TIMEOUT_SECONDS = 30
_SETTINGS_PULLED_INTO_USER = "ollama/pulled_model_into_user_ollama"

_server_process: subprocess.Popen | None = None
_active_host: str = USER_HOST
_active_is_private = False

ProgressFn = Callable[[int, int], None]


# ---------------------------------------------------------------- small helpers


def _parse_version(text: str) -> tuple[int, ...] | None:
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(x) for x in match.groups()) if match else None


def _server_version(host: str) -> tuple[int, ...] | None:
    """Version reported by the server on `host`, or None if nothing (or not Ollama) answers."""
    try:
        return _parse_version(_get_local_json(host, "/api/version").get("version", ""))
    except Exception:  # noqa: BLE001 - any failure just means "not usable"
        return None


def _get_local_json(host: str, endpoint: str) -> dict:
    """GET a JSON object from a local Ollama server (2 s timeout). Raises on any failure."""
    with urllib.request.urlopen(f"{host}{endpoint}", timeout=2) as response:  # noqa: S310 - localhost only
        return json.loads(response.read())


def _binary_version(binary: Path) -> tuple[int, ...] | None:
    try:
        completed = subprocess.run(  # noqa: S603
            [str(binary), "--version"], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    # Prints "ollama version is X" for a running server and "client version is Y" for itself.
    client = re.search(r"client version is (\S+)", completed.stdout + completed.stderr)
    if client:
        return _parse_version(client.group(1))
    return _parse_version(completed.stdout + completed.stderr)


def _supported(version: tuple[int, ...] | None) -> bool:
    return version is not None and version >= MIN_OLLAMA_VERSION


def _fmt(version: tuple[int, ...] | None) -> str:
    return ".".join(map(str, version)) if version else "unknown"


def _use(host: str, private: bool) -> None:
    global _active_host, _active_is_private
    _active_host = host
    _active_is_private = private
    ollama_client.set_host(host)


def _client() -> ollama.Client:
    return ollama.Client(host=_active_host)


def _user_ollama_binary() -> Path | None:
    found = shutil.which("ollama")
    if found:
        return Path(found)
    app_binary = Path("/Applications/Ollama.app/Contents/Resources/ollama")
    return app_binary if app_binary.exists() else None


# ---------------------------------------------------------------- private Ollama install


def private_install_dir() -> Path:
    return paths.ollama_dir() / "bin"


def private_models_dir() -> Path:
    return paths.ollama_dir() / "models"


def _private_binary() -> Path:
    return private_install_dir() / "ollama"


def _private_pid_file() -> Path:
    return paths.ollama_dir() / "serve.pid"


def _private_installed() -> bool:
    marker = private_install_dir() / ".verified"
    return _private_binary().exists() and verified_download.is_verified(marker, PRIVATE_OLLAMA_SHA256)


def _download_verified(url: str, dest: Path, expected_sha256: str, progress: ProgressFn | None) -> None:
    verified_download.download_checked(
        url,
        dest,
        expected_sha256,
        f"Downloaded file from {url} failed the SHA-256 check (got {{actual}}, "
        "expected {expected}). It was deleted and not used.",
        progress,
    )


def install_private_ollama(log=print, progress: ProgressFn | None = None) -> Path:
    log(f"Downloading Ollama {PRIVATE_OLLAMA_VERSION} into the app's own folder (~160 MB)...")
    paths.ollama_dir().mkdir(parents=True, exist_ok=True)
    staging = paths.ollama_dir() / "bin.partial"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    archive = paths.temp_dir() / "ollama-darwin.tgz"
    try:
        _download_verified(PRIVATE_OLLAMA_URL, archive, PRIVATE_OLLAMA_SHA256, progress)
        log("Unpacking Ollama...")
        with tarfile.open(archive, "r:gz") as tf:
            # "data" filter: rejects absolute paths, "..", links pointing outside, and device files.
            tf.extractall(staging, filter="data")
        verified_download.mark_verified(staging / ".verified", PRIVATE_OLLAMA_SHA256)
        shutil.rmtree(private_install_dir(), ignore_errors=True)
        staging.rename(private_install_dir())
    finally:
        archive.unlink(missing_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
    _private_binary().chmod(0o755)
    log(f"Ollama {PRIVATE_OLLAMA_VERSION} is installed.")
    return _private_binary()


# ---------------------------------------------------------------- starting a server


def _spawn_serve(binary: Path, env: dict) -> subprocess.Popen:
    # ollama serve's stderr is where a crashing llama-server prints its last words before
    # dying, so it goes to a file the user can be pointed at (see describe_failure).
    log_file = paths.ollama_serve_log_path().open("a", encoding="utf-8")
    return subprocess.Popen([str(binary), "serve"], env=env, stdout=log_file, stderr=log_file)  # noqa: S603


def _wait_ready(host: str, proc: subprocess.Popen, timeout: float) -> bool:
    """Poll `host` every 0.5 s until it answers (True) or `timeout` runs out (False).
    Raises RuntimeError if `proc` exits while waiting."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _server_version(host) is not None:
            return True
        if proc.poll() is not None:
            raise RuntimeError(
                f"Ollama server process exited early (code {proc.returncode}). "
                f"Details are in the log: {paths.ollama_serve_log_path()}"
            )
        time.sleep(0.5)
    return False


def _user_env() -> dict:
    """The environment for the user's own Ollama: everything except OLLAMA_HOST."""
    return {k: v for k, v in os.environ.items() if k != "OLLAMA_HOST"}


def _start_serve(binary: Path, env: dict, host: str) -> None:
    global _server_process
    _server_process = _spawn_serve(binary, env)
    if host == PRIVATE_HOST:
        _private_pid_file().write_text(str(_server_process.pid))
    if not _wait_ready(host, _server_process, _STARTUP_TIMEOUT_SECONDS):
        raise RuntimeError(
            f"Ollama server did not become ready in time. Details are in the log: {paths.ollama_serve_log_path()}"
        )


def _private_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("OLLAMA_")}
    home = paths.ollama_dir() / "home"  # ollama serve writes its key pair under $HOME/.ollama
    home.mkdir(parents=True, exist_ok=True)
    private_models_dir().mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "OLLAMA_HOST": f"127.0.0.1:{PRIVATE_PORT}",
            "OLLAMA_MODELS": str(private_models_dir()),
            "HOME": str(home),
        }
    )
    return env


def ensure_server_running(log=print, progress: ProgressFn | None = None) -> None:
    """Pick the user's Ollama if it is new enough, otherwise run the app's private one."""
    user_version = _server_version(USER_HOST)
    if user_version is not None:
        if _supported(user_version):
            log(f"Using your Ollama {_fmt(user_version)} (already running).")
            _use(USER_HOST, private=False)
            return
        log(f"Your Ollama {_fmt(user_version)} is older than {_fmt(MIN_OLLAMA_VERSION)} - using the app's own Ollama instead.")
    else:
        binary = _user_ollama_binary()
        binary_version = _binary_version(binary) if binary else None
        if binary and _supported(binary_version):
            log(f"Starting your Ollama {_fmt(binary_version)}...")
            _start_serve(binary, _user_env(), USER_HOST)
            _use(USER_HOST, private=False)
            log("Ollama server is up.")
            return
        if binary:
            log(f"Your Ollama {_fmt(binary_version)} is too old for {REQUIRED_MODEL} - using the app's own Ollama.")

    # Private Ollama. It may still be running from a previous session that did not exit cleanly.
    if _supported(_server_version(PRIVATE_HOST)) and _private_installed():
        log("The app's own Ollama is already running - reusing it.")
        _use(PRIVATE_HOST, private=True)
        return
    if not _private_installed():
        install_private_ollama(log, progress)
    log("Starting the app's own Ollama...")
    _start_serve(_private_binary(), _private_env(), PRIVATE_HOST)
    _use(PRIVATE_HOST, private=True)
    log("Ollama server is up.")


def models_in_gpu(wait_seconds: float = 0.0) -> list[str]:
    """Models any reachable Ollama (the user's on 11434 and the private one on 11435) holds in GPU
    memory. Waits up to wait_seconds for the list to empty, since unload_model() only asks Ollama
    to unload and it frees the memory a moment later. An unreachable server counts as empty."""
    deadline = time.time() + wait_seconds
    while True:
        loaded = []
        for host in (USER_HOST, PRIVATE_HOST):
            try:
                models = _get_local_json(host, "/api/ps").get("models", [])
            except Exception:  # noqa: BLE001 - nothing answering means nothing loaded there
                continue
            loaded += [m.get("name", "?") for m in models if m.get("size_vram", 0) > 0]
        if not loaded or time.time() >= deadline:
            return loaded
        time.sleep(0.25)


def stop_server() -> None:
    """Stop the server only if this process started it."""
    global _server_process
    if _server_process is not None and _server_process.poll() is None:
        processes.terminate_then_kill(_server_process, grace=5)
    if _server_process is not None:
        _private_pid_file().unlink(missing_ok=True)
    _server_process = None


def kill_leftover_private_server() -> None:
    """Used by the uninstaller: stop a private server left over from a crashed session."""
    pid_file = _private_pid_file()
    try:
        pid = int(pid_file.read_text().strip())
    except (OSError, ValueError):
        return
    try:
        command = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, check=False)  # noqa: S603, S607
        if command.stdout.strip().endswith("ollama"):
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


# ---------------------------------------------------------------- model


def is_model_present(model: str = REQUIRED_MODEL) -> bool:
    try:
        response = _client().list()
    except Exception:  # noqa: BLE001
        return False
    return any(m.model == model for m in response.models)


def pull_model_with_progress(model: str = REQUIRED_MODEL) -> Iterator[dict[str, Any]]:
    """Yield {"status", "completed", "total"} dicts as the model downloads."""
    if not _active_is_private:
        # Remembered so "Delete the App" removes only a model the app itself added to the
        # user's Ollama, never one the user already had.
        paths.set_setting(_SETTINGS_PULLED_INTO_USER, True)
    for chunk in _client().pull(model, stream=True):
        yield {"status": chunk.status or "", "completed": chunk.completed or 0, "total": chunk.total or 0}


def pulled_model_into_user_ollama() -> bool:
    return paths.settings().value(_SETTINGS_PULLED_INTO_USER, False, type=bool)


def remove_model_from_user_ollama(model: str = REQUIRED_MODEL) -> str:
    """Delete `model` from the user's own Ollama (uninstall). Returns a short status line."""
    started = None
    if _server_version(USER_HOST) is None:
        binary = _user_ollama_binary()
        if binary is None:
            return f"Your Ollama is not installed any more; {model} was not removed."
        # Not the module's _server_process: this temporary server is only for the delete below.
        started = _spawn_serve(binary, _user_env())
        # Attempt-counted (not _wait_ready's deadline), and on timeout the delete is still tried.
        for _ in range(40):
            if _server_version(USER_HOST) is not None:
                break
            time.sleep(0.5)
    try:
        ollama.Client(host=USER_HOST).delete(model)
        return f"Removed {model} from your Ollama."
    except Exception as exc:  # noqa: BLE001
        return f"Could not remove {model} from your Ollama: {exc}"
    finally:
        if started is not None:
            started.terminate()


# ---------------------------------------------------------------- readable crash messages

_CRASH_MARKERS = (
    "llama runner process has terminated",
    "runner process has terminated",
    "model runner has unexpectedly stopped",
    "llama-server",
    "exit status",
    "signal: abort",
    "signal: killed",
    "segmentation fault",
)
_CONNECTION_MARKERS = ("connection refused", "failed to connect", "connecterror", "server disconnected")
_TIMEOUT_MARKER = "model request timed out"  # ollama_client.ModelTimeout


def _latest_crash_report() -> Path | None:
    reports = Path.home() / "Library" / "Logs" / "DiagnosticReports"
    try:
        candidates = [p for p in reports.glob("*.ips") if p.name.startswith(("llama-server", "ollama"))]
    except OSError:
        return None
    recent = [p for p in candidates if time.time() - p.stat().st_mtime < 3600]
    return max(recent, key=lambda p: p.stat().st_mtime) if recent else None


def server_log_hint() -> str:
    if _active_is_private or _server_process is not None:
        return str(paths.ollama_serve_log_path())
    # The user's own Ollama.app writes its log here; a CLI `ollama serve` prints to its terminal.
    return f"{Path.home() / '.ollama' / 'logs' / 'server.log'} (your own Ollama's log)"


def describe_failure(error: str) -> str | None:
    """A plain-language message for a crashed or unreachable model server, or None if `error`
    is something else (then the caller shows it as it is)."""
    lowered = (error or "").lower()
    server_died = _server_process is not None and _server_process.poll() is not None
    timed_out = _TIMEOUT_MARKER in lowered
    if not server_died and not timed_out and not any(m in lowered for m in _CRASH_MARKERS + _CONNECTION_MARKERS):
        return None
    if timed_out and not server_died:
        headline = "The local model server (Ollama) did not answer in time, so the request was ended."
    elif server_died or any(m in lowered for m in _CONNECTION_MARKERS):
        headline = "The local model server (Ollama) stopped responding."
    else:
        headline = "The local language model (llama-server) crashed while answering."
    lines = [
        headline,
        "Your data and search results are not affected. Try sending the message again; if it keeps "
        "happening, restart the app. Closing other memory-heavy apps can help.",
        f"Log: {server_log_hint()}",
    ]
    report = _latest_crash_report()
    if report:
        lines.append(f"macOS crash report: {report}")
    lines.append(f"Technical detail: {error}")
    return "\n".join(lines)
