"""First window on every launch: pick the project folder, then Launch the App or Delete the App."""

from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from proteomics_assistant.core import paths
from proteomics_assistant.ui.widgets import reject_project_dir


class StartWindow(QWidget):
    launch_requested = pyqtSignal()
    delete_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Proteomics Assistant")
        self.setObjectName("setupWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.resize(560, 240)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(12)

        title = QLabel("Proteomics Assistant")
        title.setProperty("text-role", "card-title")
        layout.addWidget(title)

        layout.addWidget(self._label("Project folder", "section"))
        hint = self._label(
            "Results you choose to keep (\"Save to project folder\") are copied here. "
            "Everything else stays inside the app.",
            "muted",
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)

        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit(str(paths.project_dir()))
        self.folder_edit.setReadOnly(True)
        choose = QPushButton("Choose…")
        choose.setProperty("variant", "tool")
        choose.clicked.connect(self._choose_folder)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(choose)
        layout.addLayout(folder_row)
        layout.addStretch(1)

        buttons = QHBoxLayout()
        delete_btn = QPushButton("Delete the App")
        delete_btn.setProperty("variant", "stop")
        delete_btn.setToolTip(
            "Removes the app, its models, its Ollama, caches, logs and search results kept inside the app. "
            "Your project folder is kept."
        )
        delete_btn.clicked.connect(self._confirm_delete)
        launch_btn = QPushButton("Launch the App")
        launch_btn.setProperty("variant", "primary")
        launch_btn.setDefault(True)
        launch_btn.clicked.connect(self._launch)
        buttons.addWidget(delete_btn)
        buttons.addStretch(1)
        buttons.addWidget(launch_btn)
        layout.addLayout(buttons)

    @staticmethod
    def _label(text: str, role: str) -> QLabel:
        label = QLabel(text)
        label.setProperty("text-role", role)
        return label

    def _choose_folder(self) -> None:
        current = Path(self.folder_edit.text())
        start = current if current.is_dir() else Path.home()
        folder = QFileDialog.getExistingDirectory(self, "Choose the project folder", str(start))
        if not folder:
            return
        if reject_project_dir(self, folder):
            return
        self.folder_edit.setText(folder)

    def _launch(self) -> None:
        folder = Path(self.folder_edit.text())
        # Also covers a bad value saved in settings.ini by an older version.
        if reject_project_dir(self, folder):
            return
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Project folder", f"Could not create {folder}: {exc}")
            return
        paths.set_project_dir(folder)
        self.launch_requested.emit()

    def _confirm_delete(self) -> None:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Delete the App")
        box.setText("Are you sure about this?")
        box.setInformativeText(
            "This deletes the app and everything it downloaded or created: models, Ollama, the "
            "language model, caches, logs and the results kept inside the app. Your project "
            "folder is not touched."
        )
        yes = box.addButton("Yes", QMessageBox.ButtonRole.DestructiveRole)
        no = box.addButton("No", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(no)
        box.exec()
        if box.clickedButton() is yes:
            self.delete_requested.emit()
