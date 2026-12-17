"""First-run setup screen: starts the Ollama server and pulls the required
model with a visible progress bar, before the chat window ever opens.
"""

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import QLabel, QProgressBar, QPushButton, QVBoxLayout, QWidget

from proteomics_assistant.search import crux_manager
from proteomics_assistant.llm import ollama_manager
from proteomics_assistant.core import paths
from proteomics_assistant.search import proteorift_runner


class SetupWorker(QThread):
    status_update = pyqtSignal(str)
    # what is downloading (for the label), completed, total (bytes); total=0 -> indeterminate
    progress_update = pyqtSignal(str, int, int)
    finished_ok = pyqtSignal()
    failed = pyqtSignal(str)

    def run(self) -> None:
        try:
            self.status_update.emit("Starting Ollama server...")
            ollama_manager.ensure_server_running(
                log=self.status_update.emit, progress=lambda done, total: self.progress_update.emit("Ollama", done, total)
            )

            if ollama_manager.is_model_present():
                self.status_update.emit(f"Model {ollama_manager.REQUIRED_MODEL} already downloaded.")
            else:
                self.status_update.emit(f"Downloading {ollama_manager.REQUIRED_MODEL} (~9 GB)...")
                for chunk in ollama_manager.pull_model_with_progress():
                    self.status_update.emit(chunk["status"])
                    self.progress_update.emit(ollama_manager.REQUIRED_MODEL, chunk["completed"], chunk["total"])

            # Crux is only needed for the FDR step, so a failure here must not block chat.
            self.status_update.emit("Checking Crux (needed for FDR analysis)...")
            try:
                crux_manager.ensure_crux(log=self.status_update.emit)
            except (RuntimeError, OSError) as exc:
                self.status_update.emit(f"Crux unavailable, FDR analysis will report this: {exc}")

            # ProteoRift weights are only needed for the ProteoRift engine, so a failure here is reported, not fatal.
            try:
                proteorift_runner.ensure_proteorift_weights(log=self.status_update.emit)
            except Exception as exc:  # noqa: BLE001 - reported in the status line
                self.status_update.emit(f"ProteoRift unavailable: {exc}")

            self.finished_ok.emit()
        except Exception as exc:  # noqa: BLE001 - surfaced to the setup window
            message = ollama_manager.describe_failure(str(exc)) or str(exc)
            if "Log:" not in message and "log:" not in message:
                message += f"\nLog: {paths.app_log_path()}"
            self.failed.emit(message)


class SetupWindow(QWidget):
    setup_complete = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Setting Up Proteomics Assistant")
        self.setObjectName("setupWindow")
        # Needed for a top-level plain QWidget to paint its stylesheet background.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.resize(500, 170)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)

        title = QLabel("Setting things up...")
        title.setProperty("text-role", "card-title")
        layout.addWidget(title)

        self.status_label = QLabel("Starting...")
        self.status_label.setProperty("text-role", "muted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 0)  # indeterminate until a real total is known
        layout.addWidget(self.progress_bar)

        self.retry_button = QPushButton("Retry")
        self.retry_button.setProperty("variant", "primary")
        self.retry_button.setVisible(False)
        self.retry_button.clicked.connect(self.start)
        layout.addWidget(self.retry_button)

        self.worker: SetupWorker | None = None
        self.start()

    def start(self) -> None:
        self.retry_button.setVisible(False)
        self.progress_bar.setRange(0, 0)
        self.status_label.setText("Starting...")
        self.worker = SetupWorker()
        self.worker.status_update.connect(self.status_label.setText)
        self.worker.progress_update.connect(self._on_progress)
        self.worker.finished_ok.connect(self._on_finished)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_progress(self, what: str, completed: int, total: int) -> None:
        if total > 0:
            # Ollama can briefly report completed > total while resuming an
            # interrupted layer download (e.g. after a network hiccup) - clamp
            # so the bar/label never show a nonsensical >100% fraction.
            completed = min(completed, total)
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(completed)
            self.status_label.setText(f"Downloading {what}: {completed / 1e9:.2f} / {total / 1e9:.2f} GB")
        else:
            self.progress_bar.setRange(0, 0)

    def _on_finished(self) -> None:
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(1)
        self.status_label.setText("Ready.")
        self.setup_complete.emit()

    def _on_failed(self, error: str) -> None:
        self.status_label.setText(f"Setup failed: {error}")
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.adjustSize()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.retry_button.setVisible(True)
