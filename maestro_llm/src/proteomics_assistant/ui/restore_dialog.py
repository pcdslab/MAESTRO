"""Startup dialog: offer to resume analyzing a past search run instead of starting blank.

Kept separate from main.py/app_launcher.py (rather than imported either direction) so both
entry points can call offer_restore() without a circular import - app_launcher.py imports
MainWindow from main.py, so main.py cannot import anything from app_launcher.py back.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout

from proteomics_assistant.core import run_history
from proteomics_assistant.core.run_history import RunEntry


class RestoreResultsDialog(QDialog):
    def __init__(self, runs: list[RunEntry], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Resume a past result?")
        self.resize(520, 420)
        self.selected_run: RunEntry | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)
        title = QLabel("Do you want to restore a previous search result?")
        title.setProperty("text-role", "card-title")
        layout.addWidget(title)
        hint = QLabel("The assistant will summarize the run you pick. Double-click to open it directly.")
        hint.setProperty("text-role", "muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("runList")
        for run in runs:
            item = QListWidgetItem(run.label)
            item.setData(Qt.ItemDataRole.UserRole, run)
            self.list_widget.addItem(item)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self._accept_selected())
        self.list_widget.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.list_widget)

        button_row = QHBoxLayout()
        self.skip_button = QPushButton("Start new chat")
        self.skip_button.clicked.connect(self.reject)
        self.select_button = QPushButton("Select")
        self.select_button.setProperty("variant", "primary")
        self.select_button.setMinimumWidth(96)
        self.select_button.setEnabled(False)
        self.select_button.clicked.connect(self._accept_selected)
        button_row.addWidget(self.skip_button)
        button_row.addStretch(1)
        button_row.addWidget(self.select_button)
        layout.addLayout(button_row)

    def _on_selection_changed(self) -> None:
        self.select_button.setEnabled(bool(self.list_widget.selectedItems()))

    def _accept_selected(self) -> None:
        items = self.list_widget.selectedItems()
        if not items:
            return
        self.selected_run = items[0].data(Qt.ItemDataRole.UserRole)
        self.accept()


def offer_restore(window) -> None:
    """Show the dialog if there is anything to offer, and apply the pick if one is made.

    Never raises - a scan or UI failure here must never block the chat window from opening.
    `window` is a main.MainWindow, untyped here on purpose to avoid the circular import above.
    """
    if window.busy:
        return
    try:
        runs = run_history.list_recent_runs()
    except Exception as exc:  # noqa: BLE001 - this must never block the chat window from opening
        print(f"run_history scan failed: {exc}")
        return
    if not runs:
        return
    dialog = RestoreResultsDialog(runs)
    if dialog.exec() == QDialog.DialogCode.Accepted and dialog.selected_run and not window.busy:
        window.restore_run(dialog.selected_run)
