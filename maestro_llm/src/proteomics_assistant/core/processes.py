"""Small helpers for child processes the app starts itself (Ollama server, crux)."""

import subprocess


def terminate_then_kill(process: subprocess.Popen, grace: float, kill_wait: float | None = None) -> None:
    """Ask `process` to exit (SIGTERM); if it is still running after `grace` seconds, SIGKILL it.
    With `kill_wait`, also wait up to that long for the killed process to be reaped."""
    process.terminate()
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        process.kill()
        if kill_wait is not None:
            process.wait(timeout=kill_wait)
