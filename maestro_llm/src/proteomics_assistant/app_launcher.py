"""Packaged-app entry point: start window (project folder, Launch / Delete the App), then
the setup screen (start Ollama, pull the model), then the chat window (main.MainWindow).
Only one copy runs at a time (QLockFile).

The packaged app runs windowed (no terminal), so any startup error would be invisible.
Everything below the logging block goes to ~/Library/Logs/ProteomicsAssistant/app.log.
"""

import atexit
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

# In a packaged (frozen) app, sys.executable is this same bundled binary, not a real "python"
# interpreter - there is no separate standalone interpreter to invoke. code_sandbox.py needs
# to run short, isolated scripts in a subprocess, so it re-invokes this same binary with
# this flag. Intercepted here, before any Qt/Ollama imports, so it stays fast and does not
# open a second GUI window. Order matters: this must run before "if __name__" at the bottom
# would otherwise matter, and before the heavy imports below.
if len(sys.argv) >= 3 and sys.argv[1] == "--run-sandbox-script":
    with open(sys.argv[2], encoding="utf-8") as _f:
        _source = _f.read()
    exec(compile(_source, sys.argv[2], "exec"), {"__name__": "__main__"})  # noqa: S102
    sys.exit(0)

# Set up logging before the other project imports: an import error there is exactly the kind
# of startup failure this file is meant to record. paths only needs PyQt6.QtCore.
from proteomics_assistant.core import paths  # noqa: E402

APP_LOG_PATH = paths.app_log_path()

# Set once "Delete the App" has run: from then on nothing may be written (it would recreate
# the log folder that was just deleted).
_logging_disabled = False


def _log(message: str) -> None:
    if _logging_disabled:
        return
    try:
        APP_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with APP_LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} pid={os.getpid()} {message}\n")
    except OSError:
        pass  # logging must never be the reason the app fails


def _log_uncaught(exc_type, exc, tb) -> None:
    _log("UNCAUGHT EXCEPTION:\n" + "".join(traceback.format_exception(exc_type, exc, tb)))


_log(f"start frozen={getattr(sys, 'frozen', False)} python={sys.version.split()[0]} argv={sys.argv}")
sys.excepthook = _log_uncaught
atexit.register(_log, "process exiting")

# A Finder launch starts in "/", which is read-only on macOS. Some libraries create folders
# relative to the working directory on import (proteorift does: os.mkdir("output_dir")),
# so move the working directory to a writable app folder when packaged.
if getattr(sys, "frozen", False):
    APP_SUPPORT_DIR = paths.data_dir()
    os.chdir(APP_SUPPORT_DIR)
    _log(f"working directory set to {APP_SUPPORT_DIR}")

from PyQt6.QtCore import QLockFile, QThread, pyqtSignal  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox, QProgressDialog  # noqa: E402

from proteomics_assistant.llm import ollama_manager  # noqa: E402
from proteomics_assistant.ui import theme  # noqa: E402
from proteomics_assistant.core import uninstaller  # noqa: E402
from proteomics_assistant.ui.main import MainWindow  # noqa: E402
from proteomics_assistant.ui.restore_dialog import offer_restore  # noqa: E402
from proteomics_assistant.ui.setup_window import SetupWindow  # noqa: E402
from proteomics_assistant.ui.start_window import StartWindow  # noqa: E402


class _UninstallWorker(QThread):
    status = pyqtSignal(str)
    done = pyqtSignal(list)  # problems

    def run(self) -> None:
        try:
            problems = uninstaller.uninstall(log=self.status.emit)
        except Exception as exc:  # noqa: BLE001 - shown to the user
            problems = [f"Uninstall stopped: {exc}"]
        self.done.emit(problems)


def _acquire_single_instance_lock() -> QLockFile | None:
    """The lock is held for the whole run; None if another copy of the app already holds it."""
    lock = QLockFile(str(paths.lock_file_path()))
    # 0 = never treat a live holder's lock as stale; a crashed holder's lock is still detected
    # (QLockFile checks whether the recorded PID is alive) and taken over.
    lock.setStaleLockTime(0)
    if lock.tryLock(100):
        return lock
    return None


def main() -> None:
    app = QApplication(sys.argv)
    theme.install(app)

    lock = _acquire_single_instance_lock()
    if lock is None:
        _log("another instance is already running, exiting")
        QMessageBox.information(
            None,
            "Proteomics Assistant",
            "Proteomics Assistant is already running. Switch to its window (check the Dock).",
        )
        sys.exit(0)

    # Only now, holding the lock: no other instance can be using these.
    for leftover in paths.remove_stale_search_temp():
        _log(f"removed leftover search temp folder {leftover}")

    app.aboutToQuit.connect(ollama_manager.stop_server)
    app.aboutToQuit.connect(lambda: _log("qt aboutToQuit"))

    windows: dict[str, object] = {}  # keep references so windows aren't garbage-collected

    def on_setup_complete() -> None:
        _log("setup complete, opening chat window")
        window = MainWindow()
        # Quitting during a search ends with os._exit (no aboutToQuit, no unlock below), so the
        # window releases the lock and logs through these itself.
        window.release_instance_lock = lock.unlock
        window.app_log = _log
        windows["main"] = window
        windows["setup"].close()
        offer_restore(window)
        window.show()

    def on_launch() -> None:
        _log("launch chosen, building setup window")
        setup = SetupWindow()
        windows["setup"] = setup
        setup.setup_complete.connect(on_setup_complete)
        setup.show()  # before closing the start window, so there is never zero windows open
        start.close()

    def on_delete() -> None:
        _log("delete chosen, uninstalling")
        start.setEnabled(False)
        progress = QProgressDialog("Deleting the app...", None, 0, 0, start)
        progress.setWindowTitle("Delete the App")
        progress.setMinimumDuration(0)
        progress.show()
        worker = _UninstallWorker()
        windows["uninstall"] = worker
        worker.status.connect(progress.setLabelText)

        def finished(problems: list) -> None:
            global _logging_disabled
            _logging_disabled = True
            progress.close()
            lock.unlock()
            if problems:
                QMessageBox.warning(
                    start, "Delete the App", "The app was deleted, except:\n\n" + "\n".join(problems)
                )
            else:
                QMessageBox.information(start, "Delete the App", "Proteomics Assistant was deleted from this Mac.")
            app.quit()

        worker.done.connect(finished)
        worker.start()

    start = StartWindow()
    start.launch_requested.connect(on_launch)
    start.delete_requested.connect(on_delete)
    start.show()
    _log("start window shown, entering event loop")

    code = app.exec()
    _log(f"event loop ended with code {code}")
    if not _logging_disabled:
        lock.unlock()
    sys.exit(code)


if __name__ == "__main__":
    main()
