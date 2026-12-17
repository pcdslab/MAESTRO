"""Desktop chat app: local Qwen (via Ollama) + a deterministic SpeCollate tool.

The LLM only chats and classifies intent (router.classify_search_intent: chat,
SpeCollate, or ProteoRift). It never generates the code that runs a search or the
upload UI — that flow is fixed Python, wired up below.
"""

import json
import os
import random
import re
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from proteomics_assistant.llm.ollama_client import (
    ANALYSIS_ADDENDUM_BASE,
    ANALYSIS_ADDENDUM_MGF,
    ANALYSIS_DEFAULT_FILES,
    CHAT_SYSTEM_PROMPT,
    MGF_ADDENDUM,
    PSM_ADDENDUM,
    PSM_UNAVAILABLE_NOTE,
    RESULT_EXPLAIN_SYSTEM_PROMPTS,
    unload_model,
)
from proteomics_assistant.search.proteorift_runner import DEFAULT_SEARCH_PARAMS as PROTEORIFT_DEFAULT_PARAMS
from proteomics_assistant.search.proteorift_runner import run_proteorift, run_proteorift_sample
from proteomics_assistant.ui.restore_dialog import offer_restore
from proteomics_assistant.llm.router import classify_search_intent
from proteomics_assistant.search.specollate_runner import estimate_runtime_bucket, pick_device, run_specollate, run_specollate_sample
from proteomics_assistant.search.output_capture import LogStream, run_captured
from proteomics_assistant.llm.workers import ATTACHMENT_NOTE_PREFIX, CallableWorker, StreamChatWorker, ToolChatWorker
from proteomics_assistant.sandbox import code_sandbox, mgf_spectra, psm_spectra
from proteomics_assistant.llm import ollama_manager
from proteomics_assistant.core import engines, paths
from proteomics_assistant.core.json_files import MISSING, read_json
from proteomics_assistant.search import percolator_runner
from proteomics_assistant.search import search_common
from proteomics_assistant.ui import theme
from proteomics_assistant.ui.widgets import (
    AnalysisCard,
    BusyIndicator,
    ChatBubble,
    OutputLogCard,
    ResultsFolderCard,
    UploadCard,
    picker_start_dir,
    reject_project_dir,
)

ENGINE_NAMES = engines.DISPLAY_NAMES
# Per engine: (run on the user's files, run on the built-in sample) and extra UploadCard options.
_SEARCH_FUNCTIONS = {
    "specollate": (run_specollate, run_specollate_sample),
    "proteorift": (run_proteorift, run_proteorift_sample),
}
_UPLOAD_CARD_OPTIONS = {
    # Tolerance and the modification checkboxes (none checked by default); no charge: ProteoRift's
    # charge does not filter spectra (see proteorift_runner).
    "proteorift": {
        "tolerance_default": PROTEORIFT_DEFAULT_PARAMS["precursor_tolerance"],
        "show_charge": False,
        "show_mods": True,
    },
}
CHAT_COLUMN_MAX_WIDTH = 900

# "Pick random spectra" requests on an .mgf file. Without a number: 1 scan.
MAX_RANDOM_SPECTRA = 20  # same cap as code_sandbox.MAX_IMAGES_PER_CALL
_RANDOM_REQUEST = re.compile(r"random", re.IGNORECASE)
_NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def _requested_count(text: str) -> int:
    match = re.search(r"\d+", text)
    if match:
        return max(1, int(match.group()))
    for word in re.findall(r"\w+", text.lower()):
        if word in _NUMBER_WORDS:
            return _NUMBER_WORDS[word]
    return 1


_MGF_READ_ERROR = ("Could not read the MGF file as UTF-8 (BOM supported): {}. "
                   "No spectra were selected. Choose a readable UTF-8 file and retry.")


# Persists which file/folder the user pointed the chat's analysis at, across app restarts -
# in-memory context alone forgets it the moment the app closes.
ANALYSIS_STATE_PATH = paths.data_dir() / "analysis_target.json"


def _save_analysis_target(analysis_dir: str | None, analysis_file: str | None) -> None:
    try:
        if not analysis_dir:
            ANALYSIS_STATE_PATH.unlink(missing_ok=True)
            return
        ANALYSIS_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        ANALYSIS_STATE_PATH.write_text(
            json.dumps({"analysis_dir": analysis_dir, "analysis_file": analysis_file}), encoding="utf-8"
        )
    except OSError:
        pass  # remembering the target is a convenience, never a reason to fail


def _load_analysis_target() -> tuple[str | None, str | None]:
    saved = read_json(ANALYSIS_STATE_PATH, MISSING)
    if saved is MISSING:
        return None, None
    analysis_dir = saved.get("analysis_dir")
    analysis_file = saved.get("analysis_file")
    # The folder (or the file inside it) may have been moved or deleted since - only restore
    # what still actually exists, rather than pointing the model at a dead path.
    if not analysis_dir or not Path(analysis_dir).is_dir():
        return None, None
    if analysis_file and not (Path(analysis_dir) / analysis_file).is_file():
        return None, None
    return analysis_dir, analysis_file


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Proteomics Assistant SaeedLab")
        self.resize(760, 880)

        self.history: list[dict] = []
        self.context: dict = {
            "pending_engine": None,  # engine whose upload card is open, waiting for files
            "running_engine": None,  # engine whose search is running right now
            "last_result": None,
            "analysis_dir": None,  # manual override, in case the auto-picked last run is not what the user means
            "analysis_file": None,  # set when the override is one specific file, not a whole folder
            "mgf_output_dir": None,  # one dated folder per .mgf pick, under workspace/spectra_graphs
        }
        restored_dir, restored_file = _load_analysis_target()
        if restored_dir:
            self.context["analysis_dir"] = restored_dir
            self.context["analysis_file"] = restored_file
        self.active_card: UploadCard | None = None
        self.busy = False
        self._phase = "idle"
        self._owned_worker = None
        self._live_workers = []
        self._release_pending = False

        self._router_thread: CallableWorker | None = None
        self._chat_thread: StreamChatWorker | None = None
        self._estimate_thread: CallableWorker | None = None
        self._search_thread: CallableWorker | None = None
        self._explain_thread: StreamChatWorker | None = None
        self._streaming_bubble: ChatBubble | None = None
        # Cancel bookkeeping: what this turn added, so Stop can undo it, and cancelled threads
        # still waiting on Ollama (a QThread must not be garbage-collected while running).
        self._turn_history_len: int | None = None
        self._turn_target_note: str | None = None
        self._cancelled_threads: list = []
        # Set by app_launcher (not when run as `python3 main.py`); used by _quit_during_search.
        self.release_instance_lock = None
        self.app_log = None

        self.log_stream = LogStream(self)
        self.log_stream.line_written.connect(self._on_log_line)
        self._active_log: OutputLogCard | None = None
        self._pending_results: dict | None = None

        self._build_ui()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame()
        header.setObjectName("header")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(20, 10, 16, 10)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        app_title = QLabel("Proteomics Assistant SaeedLab")
        app_title.setObjectName("appTitle")
        app_subtitle = QLabel("SpeCollate and ProteoRift peptide search with a local LLM")
        app_subtitle.setObjectName("appSubtitle")
        titles.addWidget(app_title)
        titles.addWidget(app_subtitle)
        header_layout.addLayout(titles)
        header_layout.addStretch(1)
        self.results_button = QPushButton("Past results…")
        self.results_button.setProperty("variant", "tool")
        self.results_button.setToolTip(
            "Pick any past SpeCollate/ProteoRift run (any day) and have the model summarize it,"
            " same as the startup restore dialog."
        )
        self.results_button.clicked.connect(lambda: offer_restore(self))
        self.project_button = QPushButton("Project folder…")
        self.project_button.setProperty("variant", "tool")
        self.project_button.clicked.connect(self._on_change_project_folder)
        self._refresh_project_tooltip()
        header_layout.addWidget(self.project_button)
        header_layout.addWidget(self.results_button)
        root.addWidget(header)

        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("chatScroll")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # The conversation sits in a centered column so lines stay readable on a wide window.
        viewport = QWidget()
        viewport.setObjectName("chatViewport")
        viewport_layout = QHBoxLayout(viewport)
        viewport_layout.setContentsMargins(16, 12, 16, 12)
        self.chat_container = QWidget()
        self.chat_container.setObjectName("chatColumn")
        self.chat_container.setMaximumWidth(CHAT_COLUMN_MAX_WIDTH)
        self.chat_layout = QVBoxLayout(self.chat_container)
        self.chat_layout.setContentsMargins(0, 0, 0, 0)
        self.chat_layout.setSpacing(6)
        self.chat_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.chat_layout.addStretch(1)
        viewport_layout.addStretch(0)
        viewport_layout.addWidget(self.chat_container, 1)
        viewport_layout.addStretch(0)
        self.scroll_area.setWidget(viewport)
        root.addWidget(self.scroll_area, 1)

        composer = QFrame()
        composer.setObjectName("composer")
        composer_layout = QVBoxLayout(composer)
        composer_layout.setContentsMargins(16, 8, 16, 12)
        composer_layout.setSpacing(8)

        status_row = QHBoxLayout()
        self.busy_indicator = BusyIndicator()
        self.target_chip = QLabel()
        self.target_chip.setObjectName("targetChip")
        self.target_chip.setTextFormat(Qt.TextFormat.PlainText)
        status_row.addWidget(self.busy_indicator)
        status_row.addStretch(1)
        status_row.addWidget(self.target_chip)
        composer_layout.addLayout(status_row)

        input_row = QHBoxLayout()
        input_row.setSpacing(8)
        self.input_line = QLineEdit()
        self.input_line.setObjectName("composerInput")
        self.input_line.setPlaceholderText("Ask a question, or ask to run a search…")
        self.input_line.returnPressed.connect(self._on_send_clicked)
        self.input_line.setMinimumHeight(44)

        self.send_button = QPushButton("Send")
        self.send_button.setProperty("variant", "primary")
        self.send_button.clicked.connect(self._on_send_clicked)
        self.send_button.setMinimumHeight(44)
        self.send_button.setMinimumWidth(96)

        self.folder_button = QPushButton("Analyze folder…")
        self.folder_button.setProperty("variant", "tool")
        self.folder_button.setToolTip(
            "Point the chat at a specific results folder, instead of relying on the last search run."
        )
        self.folder_button.clicked.connect(self._on_pick_analysis_folder)

        self.file_button = QPushButton("Analyze file…")
        self.file_button.setProperty("variant", "tool")
        self.file_button.setToolTip("Point the chat at one specific .txt, .csv or .mgf file.")
        self.file_button.clicked.connect(self._on_pick_analysis_file)

        # Takes the Send button's place while the model is working on a reply.
        self.cancel_button = QPushButton("✕  Stop")
        self.cancel_button.setProperty("variant", "stop")
        self.cancel_button.setToolTip("Stop the model's current reply (Esc)")
        self.cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.cancel_button.clicked.connect(self._on_cancel_clicked)
        self.cancel_button.setMinimumHeight(44)
        self.cancel_button.setMinimumWidth(96)
        self.cancel_button.hide()
        self._cancel_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._cancel_shortcut.activated.connect(self._on_cancel_clicked)

        input_row.addWidget(self.input_line, 1)
        input_row.addWidget(self.send_button)
        input_row.addWidget(self.cancel_button)
        composer_layout.addLayout(input_row)

        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)
        tools_row.addWidget(self.folder_button)
        tools_row.addWidget(self.file_button)
        tools_row.addStretch(1)
        composer_layout.addLayout(tools_row)
        root.addWidget(composer)
        self._refresh_target_chip()

        self._add_bubble(
            "assistant",
            "Hi! I'm Proteomics Assistant SaeedLab, a proteomics lab assistant. Ask me anything.\n\n"
            "I can run these peptide search engines for you:\n"
            "• SpeCollate — matches spectra to peptides by nearest-neighbour search in a learned embedding space.\n"
            "• ProteoRift — predicts peptide properties from each spectrum to narrow the candidates before matching.\n\n"
            "Just tell me which one you want to run, or ask me to pick one.",
        )

    def _after_analysis_target_picked(self, confirmation: str) -> None:
        # The confirmation (which file, and whether it is empty) is always shown - silently
        # skipping it when the user already typed a question hid the empty-file warning exactly
        # when it mattered most. Works both orders: if there is already a question typed, send it
        # right after, as one action - like attaching a file next to a message in a normal chat app.
        self._add_bubble("system", confirmation)
        # The bubble alone is UI-only - the model never saw the switch, so it kept repeating its own
        # earlier "the MGF file is not accessible" reply from history even after the file was picked.
        # Prepended to the next user message rather than added as a separate mid-history system
        # message: tested live, qwen3 ignored the system-message version and refused again 2/2.
        self.context["pending_target_note"] = (
            f"{ATTACHMENT_NOTE_PREFIX} {confirmation.splitlines()[0].removeprefix('Now analyzing: ')}. "
            "Any earlier reply in this conversation saying a file is missing or not accessible is outdated - "
            "it is accessible now through run_pandas_code, as described in the system instructions.]"
        )
        if self.input_line.text().strip():
            self._on_send_clicked()
        else:
            self.input_line.setFocus()

    def _on_pick_analysis_folder(self) -> None:
        if self.busy:
            return
        # Explicit override: the model otherwise only sees the folder from the most recent search,
        # which is wrong if the user actually means an older run or one from a previous session.
        folder = QFileDialog.getExistingDirectory(
            self, "Choose a results folder to analyze", picker_start_dir()
        )
        if not folder or self.busy:
            return
        self._set_analysis_target(folder, None)  # a whole folder, not one named file
        self._after_analysis_target_picked(f"Now analyzing: {folder}\nAsk a question about its files.")

    def _on_pick_analysis_file(self) -> None:
        if self.busy:
            return
        # Same idea as the folder picker, but for one specific file the user names directly -
        # it does not have to be one of the files our own searches produce.
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a file to analyze",
            picker_start_dir(),
            "Text, CSV and MGF files (*.txt *.csv *.mgf)",
        )
        if not path or self.busy:
            return
        file_path = Path(path)
        try:
            is_empty = file_path.stat().st_size == 0
        except OSError as exc:
            self._add_bubble("error", f"Could not read the selected file: {exc}")
            return
        if file_path.suffix.lower() == ".mgf":
            # Indexed once here (scan -> position in the file), so later read_spectra() calls in
            # the sandbox and random picks read only the requested blocks. A file that cannot be
            # indexed is not selected at all, rather than failing on every later question.
            try:
                mgf_spectra.ensure_index(file_path)
            except (OSError, UnicodeError) as exc:
                self._add_bubble("error", _MGF_READ_ERROR.format(exc))
                return
        # One dated folder per pick, not per question - every drawing question asked about
        # this same file during this session lands together, like a run's own runs/<timestamp>
        # folder already groups a search's output.
        self._set_analysis_target(
            str(file_path.parent), file_path.name, new_spectra_dir=file_path.suffix.lower() == ".mgf"
        )
        # Show the full path, not just the filename: many run folders share the same filename
        # (percolator.target.peptides.txt), differing only by the run's timestamp in the path -
        # the bare name alone does not let the user catch picking the wrong (e.g. stale/empty) run.
        # Also catch a genuinely empty file right here - a stale/failed run's output is 0 bytes,
        # and finding that out immediately beats discovering it several chat turns later through
        # a confusing "No columns to parse from file" error from the model's own code.
        note = " ⚠️ This file is empty (0 bytes) - likely a stale or failed run." if is_empty else ""
        self._after_analysis_target_picked(f"Now analyzing: {path}{note}\nAsk a question about it.")

    def _set_analysis_target(
        self, analysis_dir: str | None, analysis_file: str | None, new_spectra_dir: bool = False
    ) -> None:
        """Point the chat's analysis at a folder (or one file in it), or back at the last run with None.
        Remembered across restarts. new_spectra_dir: give a picked .mgf its own dated image folder."""
        if self.busy:
            return
        self._apply_analysis_target(analysis_dir, analysis_file, new_spectra_dir)

    def _apply_analysis_target(self, analysis_dir, analysis_file, new_spectra_dir=False) -> None:
        """Owned internal transition; public target changes go through the idle gate above."""
        self.context["analysis_dir"] = analysis_dir
        self.context["analysis_file"] = analysis_file
        _save_analysis_target(analysis_dir, analysis_file)
        self.context["mgf_output_dir"] = str(paths.new_spectra_dir()) if new_spectra_dir else None
        self._refresh_target_chip()

    def _refresh_target_chip(self) -> None:
        """Small label above the input: which file/folder questions are about right now.
        Display only - it reads the same context the send flow uses, never changes it."""
        analysis_dir = self.context.get("analysis_dir")
        analysis_file = self.context.get("analysis_file")
        last_dir = (self.context.get("last_result") or {}).get("output_dir")
        if analysis_dir and analysis_file:
            text, tip = f"Analyzing: {analysis_file}", str(Path(analysis_dir) / analysis_file)
        elif analysis_dir:
            text, tip = f"Analyzing folder: {Path(analysis_dir).name}", analysis_dir
        elif last_dir:
            text, tip = "Analyzing: latest search results", last_dir
        else:
            self.target_chip.hide()
            return
        self.target_chip.setText(text)
        self.target_chip.setToolTip(tip)
        self.target_chip.show()

    # ---------- chat log helpers ----------

    def _append_to_chat(self, widget: QWidget) -> QWidget:
        # The last item of chat_layout is the stretch that keeps messages at the top.
        self.chat_layout.insertWidget(self.chat_layout.count() - 1, widget)
        self._scroll_to_bottom()
        return widget

    def _add_bubble(self, role: str, text: str) -> ChatBubble:
        return self._append_to_chat(ChatBubble(role, text))

    def _add_card(self, engine: str) -> UploadCard:
        card = UploadCard(ENGINE_NAMES[engine], show_params=True, **_UPLOAD_CARD_OPTIONS.get(engine, {}))
        card.run_requested.connect(self._on_run_requested)
        card.sample_requested.connect(self._on_sample_requested)
        return self._append_to_chat(card)

    def _add_log(self) -> OutputLogCard:
        log = OutputLogCard()
        self._active_log = log
        return self._append_to_chat(log)

    def _on_log_line(self, text: str, progress: bool) -> None:
        if self._active_log is not None:
            self._active_log.add_output(text, progress)

    def _scroll_to_bottom(self) -> None:
        bar = self.scroll_area.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _set_busy(self, busy: bool) -> None:
        if not busy:
            self._release_pending = True
            # A result signal precedes QThread.finished. Do not permit overlapping
            # model/sandbox/search work, including after cooperative Stop.
            busy = bool(self._live_workers)
        else:
            self._release_pending = False
        self.busy = busy
        self.send_button.setEnabled(not busy)
        self.input_line.setEnabled(not busy)
        for button in (self.results_button, self.folder_button, self.file_button):
            button.setEnabled(not busy)
        if self.active_card is not None:
            self.active_card.set_operation_busy(busy)
        if not busy:
            self._phase = "idle"
            self._owned_worker = None
            self._show_stop(False)

    def _end_busy(self) -> None:
        """Release the input (once no worker is still running) and stop the busy indicator."""
        self._set_busy(False)
        self.busy_indicator.stop()

    def _drop_streaming_bubble(self, only_if_empty: bool = True) -> None:
        """Forget the reply bubble being streamed into; remove it from the chat if it stayed empty
        (or always, with only_if_empty=False)."""
        if self._streaming_bubble is not None and (not only_if_empty or not self._streaming_bubble.text()):
            self._streaming_bubble.deleteLater()
        self._streaming_bubble = None

    def _own_worker(self, worker, phase: str, **handlers) -> None:
        """One owner for all UI-affecting signals; retain every worker until finished.

        Result callbacks may transfer ownership to the next phase before the old
        thread emits finished. Stale signals cannot release or mutate that phase.
        """
        self._owned_worker = worker
        self._phase = phase
        self._set_busy(True)
        self._live_workers.append(worker)
        for signal_name, handler in handlers.items():
            def deliver(*args, owner=worker, callback=handler):
                if self._owned_worker is owner and not owner.cancelled and not self._release_pending:
                    callback(*args)
            getattr(worker, signal_name).connect(deliver)
        worker.finished.connect(lambda owner=worker: self._worker_finished(owner))

    def _worker_finished(self, worker) -> None:
        if worker in self._live_workers:
            self._live_workers.remove(worker)
        if worker in self._cancelled_threads:
            self._cancelled_threads.remove(worker)
        if self._release_pending and not self._live_workers:
            self._end_busy()

    def _show_stop(self, show: bool) -> None:
        # Only for model replies: a running search is a separate process flow with no safe
        # mid-run stop, so it never shows this button.
        self.cancel_button.setVisible(show)
        self.send_button.setVisible(not show)

    def _begin_llm_turn(self, history_len: int, target_note: str | None = None) -> None:
        self._turn_history_len = history_len
        self._turn_target_note = target_note
        self._show_stop(True)

    def _on_cancel_clicked(self) -> None:
        if not self.cancel_button.isVisible():
            return
        threads = [t for t in (self._router_thread, self._chat_thread, self._explain_thread) if t and t.isRunning()]
        for thread in threads:
            # cancel() aborts the in-flight Ollama request (and a running sandbox call), so the
            # thread returns within about a second and drops its result. Kept referenced until it
            # finishes (_worker_finished drops it; the thread can now finish before this line).
            thread.cancel()
            self._cancelled_threads.append(thread)
        explaining = self._explain_thread in threads

        # Undo this turn's bookkeeping so the next message starts clean: the unanswered question
        # leaves the model's history, and a pending "new analysis target" note is put back.
        if self._turn_history_len is not None:
            del self.history[self._turn_history_len:]
        if self._turn_target_note and "pending_target_note" not in self.context:
            self.context["pending_target_note"] = self._turn_target_note
        self._turn_history_len = None
        self._turn_target_note = None

        self._drop_streaming_bubble()
        self._owned_worker = None
        self._phase = "cancelling"
        self._end_busy()
        self._show_stop(False)
        if self.busy:
            self.busy_indicator.start("Stopping — waiting for active work to finish")
        self._add_bubble("system", "Stopped. The model's reply was cancelled.")
        if explaining:
            # The search itself finished fine; only its explanation was cancelled.
            self._add_results_card()
        self.input_line.setFocus()

    # ---------- send flow ----------

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt's required override name
        # A stray key combo (e.g. Cmd+Q) must not silently drop an in-progress search or chat.
        if self._search_thread is not None and self._search_thread.isRunning():
            reply = QMessageBox.question(
                self,
                "Quit Proteomics Assistant?",
                "A search is running. Quit anyway? The search will be stopped and its unfinished results deleted.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._quit_during_search()
            event.ignore()
            return
        reply = QMessageBox.question(
            self,
            "Quit Proteomics Assistant?",
            "Are you sure you want to close the app? Any search in progress will be stopped.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            # Qt aborts the process if a running QThread is destroyed: stop the model workers
            # (including ones still finishing after Stop) and give them a moment to return.
            for worker in list(self._live_workers):
                if worker.isRunning():
                    worker.cancel()
                    worker.wait(3000)
            event.accept()
        else:
            event.ignore()

    def _quit_during_search(self) -> None:
        """Exit at once, without waiting for the search thread: PyTorch work cannot be cancelled,
        and Qt aborts the process if a running QThread is destroyed on a normal exit. os._exit
        skips aboutToQuit and the launcher's unlock, so their cleanup is done here."""
        # Read first: once crux is killed, the search thread may finish and clear it.
        run_dir = search_common.current_run_dir
        percolator_runner.kill_running_crux()
        discarded = search_common.discard_run_dir(run_dir)
        ollama_manager.stop_server()
        if self.release_instance_lock is not None:
            self.release_instance_lock()
        if self.app_log is not None:
            self.app_log(f"quit during a search; unfinished run folder deleted: {discarded or '(none yet)'}")
        os._exit(0)

    def _on_send_clicked(self) -> None:
        if self.busy:
            return
        text = self.input_line.text().strip()
        if not text:
            return
        # Validate before consuming the attachment note or changing history/UI state.
        try:
            random_note = self._random_scan_note(text)
        except (OSError, UnicodeError) as exc:
            self._add_bubble("error", _MGF_READ_ERROR.format(exc))
            return
        self.input_line.clear()
        self._add_bubble("user", text)
        history_len = len(self.history)
        note = self.context.pop("pending_target_note", None)
        content = f"{note}\n\n{text}" if note else text
        if random_note:
            content = f"{content}\n\n{random_note}"
        self.history.append({"role": "user", "content": content})

        # Questions still go to the chat while the upload card is open; only a new run request is held back.
        self._set_busy(True)
        self._begin_llm_turn(history_len, note)
        self.busy_indicator.start("Thinking")
        self._router_thread = CallableWorker(classify_search_intent, text, self.history, pass_should_stop=True)
        self._own_worker(self._router_thread, "routing", finished_ok=self._on_router_result, failed=self._on_router_failed)
        self._router_thread.start()

    def _random_scan_note(self, text: str) -> str | None:
        """For "pick N random spectra" on an active .mgf: the scans are picked here, from the real
        file, not by the model - it would otherwise invent scan numbers that may not exist."""
        active_file = self.context.get("analysis_file")
        analysis_dir = self.context.get("analysis_dir")
        if not (active_file and analysis_dir and active_file.lower().endswith(".mgf")):
            return None
        if not _RANDOM_REQUEST.search(text):
            return None
        count = _requested_count(text)
        capped = min(count, MAX_RANDOM_SPECTRA)
        scans = mgf_spectra.scan_numbers(Path(analysis_dir) / active_file)
        if not scans:
            return None
        picked = sorted(random.sample(scans, min(capped, len(scans))))
        note = (
            f"[Randomly picked scans (chosen by the app from the real file, as the user asked): "
            f"{', '.join(map(str, picked))}. Plot exactly these scans, one image each.]"
        )
        if count > capped:
            note += f" [The user asked for {count}, but at most {MAX_RANDOM_SPECTRA} are allowed - tell them.]"
        return note

    def _on_router_failed(self, error: str) -> None:
        if self._from_cancelled_worker():
            return
        self._end_busy()
        self._add_bubble("error", ollama_manager.describe_failure(error) or f"Could not reach the model: {error}")

    def _on_router_result(self, intent: str) -> None:
        if self._from_cancelled_worker():
            return
        if (
            intent in ENGINE_NAMES
            and self.context["running_engine"] is None
            and self.context["pending_engine"] not in (None, intent)
            and self.active_card is not None
        ):
            # The open card is still waiting for files and the user now wants the other engine:
            # switch instead of making them run (or wait out) a search they no longer want.
            # The old card stays in the chat but greyed out, so it can no longer start anything.
            self.active_card.setEnabled(False)
            self.active_card = None
            self._add_bubble(
                "system",
                f"Closed the {ENGINE_NAMES[self.context['pending_engine']]} card above — switching to {ENGINE_NAMES[intent]}.",
            )
            self.context["pending_engine"] = None
        if intent in ENGINE_NAMES and self._search_in_progress():
            self._end_busy()
            self._add_bubble("system", "Waiting for files in the card above — fill in both fields and click \"Run search\".")
            return
        if intent in ENGINE_NAMES:
            self._end_busy()
            self.context["pending_engine"] = intent
            self._add_bubble(
                "assistant",
                f"Sure, to run the search with {ENGINE_NAMES[intent]} I need two files — upload them in the card below.",
            )
            self.active_card = self._add_card(intent)
            self.active_card.set_operation_busy(self.busy)
            return

        # Normal conversation turn. If a completed run exists, the model can also analyze its
        # result files via the run_pandas_code tool instead of just chatting about them.
        run_dir = self.context.get("analysis_dir") or (self.context.get("last_result") or {}).get("output_dir")
        self._streaming_bubble = self._add_bubble("assistant", "")
        if run_dir:
            turn = self._analysis_turn(run_dir)
            if turn is None:
                return
            system_prompt, work_dir, read_paths, is_mgf, code_prelude = turn
            messages = [{"role": "system", "content": system_prompt}, *self.history]
            active_file = self.context.get("analysis_file")
            analysis_file = str(Path(run_dir) / active_file) if active_file else None
            self._start_tool_chat(messages, work_dir, require_explicit_selection=is_mgf, read_paths=read_paths,
                                  analysis_file=analysis_file, code_prelude=code_prelude)
        else:
            messages = [{"role": "system", "content": CHAT_SYSTEM_PROMPT}, *self.history]
            self._chat_thread = StreamChatWorker(messages)
            self._own_worker(self._chat_thread, "chatting", chunk_received=self._on_chat_chunk,
                             finished_ok=self._on_chat_finished, failed=self._on_chat_failed)
            self._chat_thread.start()

    def _analysis_turn(self, run_dir: str) -> tuple[str, str, list[str], bool, str] | None:
        """System prompt and sandbox folder for a chat turn about run_dir (or the file picked in it).
        Returns (system_prompt, work_dir, read_paths, is_mgf, code_prelude), or None if the turn
        was ended with an error."""
        active_file = self.context.get("analysis_file")
        is_mgf = bool(active_file) and active_file.lower().endswith(".mgf")
        system_prompt = f"{CHAT_SYSTEM_PROMPT}\n\n{ANALYSIS_ADDENDUM_MGF if is_mgf else ANALYSIS_ADDENDUM_BASE}"
        read_paths: list[str] = []
        code_prelude = ""
        if active_file:
            if is_mgf:
                # Generated spectrum images go to their own folder, not wherever the source
                # .mgf happens to sit (often just a Desktop/Downloads dump, not a sensible
                # place for output). cwd for this turn becomes that output folder, so the
                # source file can no longer be named by a bare relative filename - it needs
                # its real absolute path instead.
                mgf_absolute_path = str(Path(run_dir) / active_file)
                spectra_dir = self.context.get("mgf_output_dir")
                if not spectra_dir:
                    # Lazy fallback (e.g. the file was restored from disk on a previous
                    # session rather than freshly picked just now) - still one dated folder,
                    # just created on first use instead of at pick time.
                    spectra_dir = str(paths.new_spectra_dir())
                    self.context["mgf_output_dir"] = spectra_dir
                Path(spectra_dir).mkdir(parents=True, exist_ok=True)
                run_dir = spectra_dir
                try:
                    index_path = mgf_spectra.ensure_index(mgf_absolute_path)  # cached; rebuilt if the file changed
                except (OSError, UnicodeError) as exc:
                    self._drop_streaming_bubble(only_if_empty=False)
                    self._end_busy()
                    self._add_bubble("error", _MGF_READ_ERROR.format(exc))
                    return None
                code_prelude = mgf_spectra.sandbox_prelude(mgf_absolute_path, index_path)
                # The sandbox may read the source .mgf and its index, never write to them. Also
                # needed for an .mgf inside the workspace: only the run dir itself is readable.
                read_paths = [mgf_absolute_path, str(index_path)]
                try:
                    psm = psm_spectra.ensure_psm_file(mgf_absolute_path)
                except (OSError, UnicodeError, ValueError, KeyError) as exc:
                    psm = None
                    if self.app_log is not None:
                        self.app_log(f"peptide matches for {mgf_absolute_path} not loaded: {exc}")
                if psm is not None:
                    psm_path, psm_run = psm
                    code_prelude += psm_spectra.sandbox_prelude(psm_path)
                    read_paths.append(str(psm_path))
                    # Only a name, not the path: given the full path, the model opened the run's
                    # files itself (sandbox-denied) instead of calling read_annotated_spectra.
                    psm_note = PSM_ADDENDUM.replace("{run_dir}", f"{psm_run.parent.parent.name} {psm_run.name}")
                else:
                    psm_note = PSM_UNAVAILABLE_NOTE
                system_prompt += (
                    f'\n\nThe file for this conversation is "{mgf_absolute_path}"; the user pointed '
                    "you at it directly. Read spectra from it only with read_spectra(...), as shown "
                    "below. Save any image you generate by a plain relative filename - the current "
                    "folder is a separate output folder for generated spectra images, not the "
                    "folder the source file lives in."
                )
                system_prompt += f"\n\n{MGF_ADDENDUM}\n\n{psm_note}"
            else:
                # The default two filenames are left out entirely here, not just overridden by
                # adding more text - a prior version appended this note on top of the unconditional
                # default-path paragraph, and the model sometimes followed the default instead of
                # the real file, reading a path that does not exist where the user's file actually
                # is (e.g. a file picked directly inside a run's percolator/ subfolder). Only one
                # file-location instruction reaches the model now, never two conflicting ones.
                system_prompt += (
                    f'\n\nRead exactly this file, by this exact relative name: "{active_file}". '
                    "This is the only file for this conversation; the user pointed you at it directly."
                )
                run_dir, read_paths = self._sandbox_dir_for(run_dir, active_file)
        else:
            system_prompt += f"\n\n{ANALYSIS_DEFAULT_FILES}"
            run_dir, read_paths = self._sandbox_dir_for(run_dir)
        if run_dir is None:
            return None
        return system_prompt, run_dir, read_paths, is_mgf, code_prelude

    def _start_tool_chat(self, messages: list[dict], work_dir: str, **worker_kwargs) -> None:
        if self._phase not in ("routing", "restoring"):
            return
        self._chat_thread = ToolChatWorker(messages, work_dir, **worker_kwargs)
        self._own_worker(self._chat_thread, "analyzing", tool_ran=self._on_tool_ran,
                         status_changed=self._on_status_changed, finished_ok=self._on_chat_finished,
                         failed=self._on_chat_failed)
        self._chat_thread.start()

    def _sandbox_dir_for(self, source_dir: str, source_file: str | None = None) -> tuple[str | None, list[str]]:
        """Workspace folder the sandbox runs in for `source_dir` (see code_sandbox.working_dir_for).
        On failure the turn is ended with an error and (None, []) is returned."""
        try:
            return code_sandbox.working_dir_for(source_dir, source_file)
        except OSError as exc:
            self._drop_streaming_bubble(only_if_empty=False)
            self._end_busy()
            self._add_bubble("error", f"Could not prepare a working folder for {source_dir}: {exc}")
            return None, []

    def _refresh_project_tooltip(self) -> None:
        self.project_button.setToolTip(
            f"Where \"Save to project folder\" copies results:\n{paths.project_dir()}\nClick to change it."
        )

    def _on_change_project_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose the project folder", picker_start_dir())
        if not folder:
            return
        if reject_project_dir(self, folder):
            return
        paths.set_project_dir(folder)
        self._refresh_project_tooltip()
        self._add_bubble("system", f"Project folder: {folder}\n\"Save to project folder\" now copies results here.")

    def _from_cancelled_worker(self) -> bool:
        # A signal the worker emitted just before Stop may still be queued; drop it.
        sender = self.sender()
        return bool(getattr(sender, "cancelled", False))

    def _on_status_changed(self, text: str) -> None:
        if not self._from_cancelled_worker():
            self.busy_indicator.start(text)

    def _on_tool_ran(self, code: str, result: dict, run_dir: str) -> None:
        if self._from_cancelled_worker():
            return
        self.busy_indicator.stop()
        self._append_to_chat(AnalysisCard(code, result, run_dir))

    def _on_chat_chunk(self, chunk: str) -> None:
        if self._from_cancelled_worker():
            return
        self.busy_indicator.stop()
        if self._streaming_bubble:
            self._streaming_bubble.append_text(chunk)
            self._scroll_to_bottom()

    def _on_chat_finished(self, full_text: str, history_additions: list | None = None) -> None:
        if self._from_cancelled_worker():
            return
        self._end_busy()
        if self._streaming_bubble:
            # Set directly (not just appended): ToolChatWorker never streams chunks, so
            # without this its bubble would stay empty until this point.
            self._streaming_bubble.set_text(full_text)
        if history_additions:
            # The real code tried this turn and its real tool results (ToolChatWorker only) -
            # kept in history so a later question can build on what was already tried, instead
            # of the model re-discovering the same mistakes from a blank slate every turn.
            self.history.extend(history_additions)
        self.history.append({"role": "assistant", "content": full_text})
        self._streaming_bubble = None

    def _on_chat_failed(self, error: str) -> None:
        if self._from_cancelled_worker():
            return
        self._end_busy()
        # Workers emit the raw exception text; a crashed/unreachable model server is worded here.
        self._add_bubble("error", ollama_manager.describe_failure(error) or f"Model error: {error}")
        self._drop_streaming_bubble()
        self._add_results_card()

    # ---------- SpeCollate flow ----------

    def _on_run_requested(self, mgf_path: str, peptide_path: str, search_params: dict | None = None) -> None:
        if not self._can_launch_card() or not (mgf_path and peptide_path):
            return
        self.active_card._set_running(True)
        self._set_busy(True)
        self.busy_indicator.start("Sizing up the dataset")
        device = pick_device()
        self._estimate_thread = CallableWorker(estimate_runtime_bucket, mgf_path, peptide_path)
        self._own_worker(self._estimate_thread, "estimating",
                         finished_ok=lambda bucket: self._start_search(mgf_path, peptide_path, device, bucket, search_params),
                         failed=lambda _err: self._start_search(mgf_path, peptide_path, device, "size unknown", search_params))
        self._estimate_thread.start()

    def _can_launch_card(self) -> bool:
        sender = self.sender()
        return (not self.busy and self.active_card is not None and self.active_card.isEnabled()
                and self.context["pending_engine"] in ENGINE_NAMES
                and (sender is None or sender is self.active_card))

    def _search_in_progress(self) -> bool:
        # True from the moment an engine's upload card opens until its search finishes or fails.
        return self.context["pending_engine"] is not None or self.context["running_engine"] is not None

    def _take_pending_engine(self) -> str:
        # The card's engine becomes the running one: exactly the engine that was launched.
        engine = self.context["pending_engine"] or engines.DEFAULT_ENGINE
        self.context["pending_engine"] = None
        self.context["running_engine"] = engine
        return engine

    def _start_search(
        self, mgf_path: str, peptide_path: str, device: str, size_bucket: str, search_params: dict | None = None
    ) -> None:
        if self._phase != "estimating":
            return
        self._phase = "launching"
        engine = self._take_pending_engine()
        self._launch_search(
            f"Running {ENGINE_NAMES[engine]} search",
            f"Running {ENGINE_NAMES[engine]} locally on {device} — {size_bucket}. This is an unbenchmarked "
            "guess based on file size, not a measurement; actual time depends on your hardware "
            "and dataset.",
            _SEARCH_FUNCTIONS[engine][0], mgf_path, peptide_path, search_params,
        )

    def _on_sample_requested(self, search_params: dict | None = None) -> None:
        if not self._can_launch_card():
            return
        self.active_card._set_running(True)
        engine = self._take_pending_engine()
        self._set_busy(True)
        self._phase = "launching"
        self._launch_search(
            f"Running {ENGINE_NAMES[engine]} with sample data",
            f"No files provided — running {ENGINE_NAMES[engine]}'s built-in sample dataset. Time varies, "
            "and it may need to download the sample dataset and model weights first...",
            _SEARCH_FUNCTIONS[engine][1],
            search_params,
        )

    def _launch_search(self, status: str, message: str, search_fn, *args) -> None:
        if self._phase != "launching":
            return
        self.busy_indicator.start(status)
        self._add_bubble("system", message)
        self._add_log()
        # A runner that raised before build_result leaves its folder set; this search starts clean.
        search_common.current_run_dir = None
        self._search_thread = CallableWorker(run_captured, self.log_stream, search_fn, *args, before=unload_model)
        self._own_worker(self._search_thread, "searching", finished_ok=self._on_search_finished,
                         failed=self._on_search_failed)
        self._search_thread.start()

    def _on_search_failed(self, error: str) -> None:
        self._end_busy()
        engine = self.context["running_engine"] or engines.DEFAULT_ENGINE
        self.context["running_engine"] = None
        self._finish_log(False)
        self._add_bubble("error", f"Failed to run {ENGINE_NAMES[engine]}: {error}")

    def _finish_log(self, ok: bool) -> None:
        if self._active_log is not None:
            self._active_log.finish(ok)
            self._active_log = None

    def _on_search_finished(self, result: dict) -> None:
        self._finish_log(bool(result.get("success")))
        engine = self.context["running_engine"] or engines.DEFAULT_ENGINE
        result["engine"] = engine  # added here, right before the result goes to the LLM
        if self.app_log is not None:
            self.app_log(
                f"{engine} search finished: success={result.get('success')} device={result.get('device')} "
                f"time={result.get('execution_time')} note={result.get('note')} params={result.get('search_params')}"
            )
        self.context["running_engine"] = None
        self.context["last_result"] = result
        self._apply_analysis_target(None, None)  # owned search completion, not a public target switch
        self._pending_results = result
        # Real files are available independently of whether the model ever explains them.
        self._add_results_card()
        self.active_card = None
        self.busy_indicator.start("Preparing explanation")

        prompt = f"{ENGINE_NAMES[engine]} search result as JSON:\n{json.dumps(result, ensure_ascii=False, indent=2)}"
        messages = [
            {"role": "system", "content": RESULT_EXPLAIN_SYSTEM_PROMPTS[engine]},
            {"role": "user", "content": prompt},
        ]
        self._streaming_bubble = self._add_bubble("assistant", "")
        self._begin_llm_turn(len(self.history))
        self._explain_thread = StreamChatWorker(messages)
        self._own_worker(self._explain_thread, "explaining", chunk_received=self._on_chat_chunk,
                         finished_ok=self._on_explain_finished, failed=self._on_chat_failed)
        self._explain_thread.start()

    def _on_explain_finished(self, full_text: str) -> None:
        if self._from_cancelled_worker():
            return
        self._end_busy()
        if self._streaming_bubble is not None:
            self._streaming_bubble.set_text(full_text)
        self.history.append({"role": "assistant", "content": full_text})
        self._streaming_bubble = None
        self._add_results_card()

    # ---------- restore-a-past-run flow (startup dialog) ----------

    def restore_run(self, run) -> None:
        """Apply a run picked from the startup restore dialog: same effect as manually
        pointing "Analyze folder" at it, plus one automatic summary so the user does not
        have to ask the first question themselves. `run` is a run_history.RunEntry.
        """
        if self.busy:
            return
        run_dir = str(run.run_dir)
        if not Path(run_dir).is_dir():
            self._add_bubble("error", f"That result folder no longer exists: {run_dir}")
            return
        self._set_analysis_target(run_dir, None)
        self._add_bubble("system", f"Restored: {run_dir}\nAsking the model for a summary...")
        history_len = len(self.history)

        # Not shown as a user bubble - the user did not type this, the restore dialog did.
        # Still added to history so later questions in this session have it as context,
        # same as any other turn.
        # The switch note + this run's real fdr_summary.json: tested live, without them qwen3 just
        # repeated its earlier reply about a different (failed) run from history, 3/3, with no tool
        # call. Same "[I just attached ...]" prefix as the Analyze file/folder note, so workers.py's
        # scan-number gate strips it (the summary's numbers must not count as a named scan).
        summary = read_json(Path(run_dir) / "fdr_summary.json", MISSING)
        if summary is MISSING:
            fdr_summary = "(fdr_summary.json is missing or unreadable for this run)"
        else:
            fdr_summary = json.dumps(summary, ensure_ascii=False)
        note = (
            f"{ATTACHMENT_NOTE_PREFIX} {run_dir} (a past {run.engine} run from "
            f"{run.timestamp:%Y-%m-%d %H:%M}). Any earlier reply in this conversation about a different "
            "run, including any FDR failure, is about that other run and does not apply here. "
            f"This run's real fdr_summary.json: {fdr_summary}]"
        )
        self.history.append({"role": "user", "content": f"{note}\n\nGive me a short summary of these results."})
        system_prompt = f"{CHAT_SYSTEM_PROMPT}\n\n{ANALYSIS_ADDENDUM_BASE}\n\n{ANALYSIS_DEFAULT_FILES}"
        messages = [{"role": "system", "content": system_prompt}, *self.history]
        work_dir, read_paths = self._sandbox_dir_for(run_dir)
        if work_dir is None:
            del self.history[history_len:]
            return

        self._streaming_bubble = self._add_bubble("assistant", "")
        self._set_busy(True)
        self._phase = "restoring"
        self._begin_llm_turn(history_len)
        self.busy_indicator.start("Thinking")
        self._start_tool_chat(messages, work_dir, read_paths=read_paths)

    def _add_results_card(self) -> None:
        # Built from the run's result dict by code, never from the model's text.
        result, self._pending_results = self._pending_results, None
        if not result or not result.get("output_dir") or not result.get("generated_files"):
            return
        self._append_to_chat(ResultsFolderCard(result["output_dir"], result["generated_files"]))


def main() -> None:
    app = QApplication(sys.argv)
    theme.install(app)
    window = MainWindow()
    offer_restore(window)
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
