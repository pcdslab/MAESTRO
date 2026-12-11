"""Chat bubble, inline file-upload card, and result card widgets.

Colors and fonts come from theme.py (the app-wide stylesheet); widgets here only tag
themselves with dynamic properties such as card="upload" or variant="primary".
"""

import csv
import re
from pathlib import Path

from PyQt6.QtCore import QLocale, QUrl, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QGuiApplication,
    QPixmap,
    QSyntaxHighlighter,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextFrameFormat,
    QTextLength,
    QTextTable,
    QTextTableFormat,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from proteomics_assistant.core import paths
from proteomics_assistant.ui import theme
from proteomics_assistant.ui.theme import set_prop

CODE_FRAME_PROPERTY = QTextFormat.Property.UserProperty + 1  # marks a Markdown code-block frame


def mono_font(point_size: float = 12) -> QFont:
    font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
    font.setPointSizeF(point_size)
    return font


def _label(text: str = "", role: str = "body", wrap: bool = False) -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setProperty("text-role", role)
    label.setWordWrap(wrap)
    return label


def picker_start_dir() -> str:
    project = paths.project_dir()
    return str(project if project.is_dir() else Path.home())


def open_local(path: str | Path) -> None:
    """Open a file or folder with its default macOS app (Finder for folders)."""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def reject_project_dir(parent: QWidget, folder: str | Path) -> bool:
    """Warn and return True if `folder` cannot be the project folder (see paths.project_dir_problem)."""
    problem = paths.project_dir_problem(folder)
    if problem:
        QMessageBox.warning(parent, "Project folder", problem)
        return True
    return False


def _button(text: str, variant: str | None = None) -> QPushButton:
    button = QPushButton(text)
    if variant:
        button.setProperty("variant", variant)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _chip(text: str, kind: str) -> QLabel:
    chip = QLabel(text)
    chip.setProperty("chip", kind)
    chip.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
    return chip


# ---------------------------------------------------------------- code highlighting


class PythonHighlighter(QSyntaxHighlighter):
    """Small regex highlighter for Python on a console background. Display only.

    With only_code_fences=True it leaves everything except fenced ``` blocks alone, so it can
    run over a whole rendered Markdown reply.
    """

    _KEYWORDS = (
        "and as assert break class continue def del elif else except False finally for from global if "
        "import in is lambda None nonlocal not or pass raise return True try while with yield"
    ).split()
    _BUILTINS = "print len range open sorted sum min max list dict set tuple int float str enumerate zip abs round".split()

    def __init__(self, document, only_code_fences: bool = False):
        super().__init__(document)
        self.only_code_fences = only_code_fences
        self._rules: list[tuple[re.Pattern, QTextCharFormat]] = []

        def fmt(color: str, bold: bool = False, italic: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(color))
            if bold:
                f.setFontWeight(QFont.Weight.DemiBold)
            f.setFontItalic(italic)
            return f

        self._base = fmt(theme.CONSOLE_INK)
        self._rules.append((re.compile(r"\b(" + "|".join(self._KEYWORDS) + r")\b"), fmt(theme.SYNTAX["keyword"], bold=True)))
        self._rules.append((re.compile(r"\b(" + "|".join(self._BUILTINS) + r")(?=\()"), fmt(theme.SYNTAX["builtin"])))
        self._rules.append((re.compile(r"\b\d+(\.\d+)?\b"), fmt(theme.SYNTAX["number"])))
        self._rules.append((re.compile(r"(?:[rbfu]{0,2})(\"[^\"\n]*\"|'[^'\n]*')"), fmt(theme.SYNTAX["string"])))
        self._comment = (re.compile(r"#[^\n]*"), fmt(theme.SYNTAX["comment"], italic=True))

    def highlightBlock(self, text: str) -> None:  # noqa: N802 - Qt override
        if self.only_code_fences:
            frame = QTextCursor(self.currentBlock()).currentFrame()
            in_code = self.currentBlock().blockFormat().hasProperty(QTextFormat.Property.BlockCodeFence) or (
                frame is not None and frame.frameFormat().boolProperty(CODE_FRAME_PROPERTY)
            )
            if not in_code:
                return
        self.setFormat(0, len(text), self._base)
        for pattern, f in self._rules:
            for match in pattern.finditer(text):
                self.setFormat(match.start(), match.end() - match.start(), f)
        # Comments last, and only when the # is not inside a string.
        pattern, f = self._comment
        for match in pattern.finditer(text):
            before = text[: match.start()]
            if before.count('"') % 2 == 0 and before.count("'") % 2 == 0:
                self.setFormat(match.start(), len(text) - match.start(), f)
                break


# ---------------------------------------------------------------- busy indicator


class BusyIndicator(QLabel):
    """A small animated 'thinking...' label shown while a background call is in flight."""

    _FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("busyIndicator")
        self._base_text = ""
        self._frame = 0
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._advance)
        self.hide()

    def start(self, text: str) -> None:
        self._base_text = text
        self._frame = 0
        self._render()
        self.show()
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def _advance(self) -> None:
        self._frame = (self._frame + 1) % len(self._FRAMES)
        self._render()

    def _render(self) -> None:
        self.setText(f"{self._FRAMES[self._frame]}  {self._base_text}…")


# ---------------------------------------------------------------- markdown


def _hard_line_breaks(text: str) -> str:
    """The model writes plain line breaks and expects them kept; Markdown would join them into
    one paragraph. Turn every newline outside a ``` fence into a hard break."""
    out: list[str] = []
    in_fence = False
    for line in text.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
            out.append(line)
        elif in_fence or not line.strip():
            out.append(line)
        else:
            out.append(line.rstrip() + "  ")
    return "\n".join(out)


class MarkdownView(QTextBrowser):
    """Read-only, auto-height rich text view for one model reply. Rendering only: the text is
    never altered, links open in the default browser, and everything stays selectable."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("markdown", "true")
        self.setOpenExternalLinks(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDocumentMargin(0)
        self._markdown = ""
        self._highlighter = PythonHighlighter(self.document(), only_code_fences=True)

    def set_markdown(self, text: str) -> None:
        self._markdown = text
        self.render()

    def render(self) -> None:
        t = theme.tokens()
        doc = self.document()
        doc.setDefaultFont(self.font())
        doc.setDefaultStyleSheet(f"a {{ color: {t.accent}; }}")
        doc.setMarkdown(
            _hard_line_breaks(self._markdown),
            QTextDocument.MarkdownFeature.MarkdownDialectGitHub | QTextDocument.MarkdownFeature.MarkdownNoHTML,
        )
        self._style_document(t)
        self._update_height()

    def _style_document(self, t) -> None:
        doc = self.document()
        mono_family = mono_font().family()
        base_size = self.font().pointSizeF()
        heading_sizes = {1: base_size + 5, 2: base_size + 3, 3: base_size + 1.5}

        fence_runs: list[tuple[int, int]] = []
        inline_code: list[tuple[int, int]] = []
        links: list[tuple[int, int]] = []
        block = doc.begin()
        while block.isValid():
            fmt = block.blockFormat()
            cursor = QTextCursor(block)
            if fmt.hasProperty(QTextFormat.Property.BlockCodeFence):
                if fence_runs and fence_runs[-1][1] == block.blockNumber() - 1:
                    fence_runs[-1] = (fence_runs[-1][0], block.blockNumber())
                else:
                    fence_runs.append((block.blockNumber(), block.blockNumber()))
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                code = QTextCharFormat()
                code.setFontFamilies([mono_family])
                code.setFontPointSize(base_size - 1)
                code.setForeground(QColor(theme.CONSOLE_INK))
                cursor.mergeCharFormat(code)
                tight = QTextBlockFormat()
                tight.setTopMargin(0)
                tight.setBottomMargin(0)
                QTextCursor(block).mergeBlockFormat(tight)
            elif fmt.headingLevel():
                cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
                heading = QTextCharFormat()
                heading.setFontPointSize(heading_sizes.get(fmt.headingLevel(), base_size))
                heading.setFontWeight(QFont.Weight.DemiBold)
                cursor.mergeCharFormat(heading)
                spacing = QTextBlockFormat()
                spacing.setTopMargin(10)
                spacing.setBottomMargin(4)
                cursor.mergeBlockFormat(spacing)
            else:
                it = block.begin()
                while not it.atEnd():
                    frag = it.fragment()
                    cf = frag.charFormat()
                    span = (frag.position(), frag.position() + frag.length())
                    if cf.fontFixedPitch() or "monospace" in (cf.fontFamilies() or []):
                        inline_code.append(span)
                    if cf.isAnchor():
                        links.append(span)
                    it += 1
            block = block.next()

        # Applied after the walk: merging formats while iterating fragments would split them
        # under the iterator.
        inline = QTextCharFormat()
        inline.setFontFamilies([mono_family])
        inline.setFontPointSize(base_size - 1)
        inline.setBackground(QColor(t.code_bg))
        link = QTextCharFormat()
        link.setForeground(QColor(t.accent))
        for spans, fmt in ((inline_code, inline), (links, link)):
            for start, end in spans:
                c = QTextCursor(doc)
                c.setPosition(start)
                c.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
                c.mergeCharFormat(fmt)

        # Each fenced run goes into one padded, console-colored frame, tagged so the highlighter
        # can find it (inserting the frame drops the fence property from the first block).
        # Back to front, so earlier block numbers stay valid while frames are inserted.
        frame_fmt = QTextFrameFormat()
        frame_fmt.setBackground(QColor(theme.CONSOLE_BG))
        frame_fmt.setPadding(10)
        frame_fmt.setTopMargin(6)
        frame_fmt.setBottomMargin(6)
        frame_fmt.setBorder(0)
        frame_fmt.setProperty(CODE_FRAME_PROPERTY, True)
        for first, last in reversed(fence_runs):
            start = doc.findBlockByNumber(first)
            end = doc.findBlockByNumber(last)
            cursor = QTextCursor(start)
            cursor.setPosition(end.position() + end.length() - 1, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertFrame(frame_fmt)

        for frame in doc.rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                self._style_table(frame, t)
        self._highlighter.rehighlight()

    @staticmethod
    def _style_table(table: QTextTable, t) -> None:
        fmt = QTextTableFormat(table.format())
        fmt.setBorder(1)
        fmt.setBorderBrush(QBrush(QColor(t.border)))
        fmt.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
        fmt.setBorderCollapse(True)
        fmt.setCellPadding(6)
        fmt.setCellSpacing(0)
        fmt.setTopMargin(6)
        fmt.setBottomMargin(6)
        fmt.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
        table.setFormat(fmt)
        for col in range(table.columns()):
            cell = table.cellAt(0, col)
            cf = cell.format()
            cf.setBackground(QColor(t.surface_alt))
            cell.setFormat(cf)
        for row in range(2, table.rows(), 2):
            for col in range(table.columns()):
                cell = table.cellAt(row, col)
                cf = cell.format()
                cf.setBackground(QColor(t.surface_alt))
                cell.setFormat(cf)

    def _update_height(self) -> None:
        doc = self.document()
        doc.setTextWidth(max(1, self.viewport().width()))
        height = int(doc.size().height()) + 2
        if self.height() != height:
            self.setFixedHeight(height)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._update_height()

    def wheelEvent(self, event) -> None:  # noqa: N802 - let the chat scroll, not this view
        event.ignore()


# ---------------------------------------------------------------- chat bubble


class ChatBubble(QFrame):
    """One chat message. Assistant replies render as Markdown; user, system and error
    messages stay plain text."""

    USER_MAX_RATIO = 0.75
    ASSISTANT_MAX_WIDTH = 760

    def __init__(self, role: str, text: str = "", parent=None):
        super().__init__(parent)
        self.role = role
        self._text = text
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 4)

        self.markdown: MarkdownView | None = None
        self.label: QLabel | None = None

        if role == "assistant":
            body = QFrame()
            body.setProperty("bubble", "assistant")
            body.setMaximumWidth(self.ASSISTANT_MAX_WIDTH)
            body_layout = QVBoxLayout(body)
            body_layout.setContentsMargins(16, 10, 16, 10)
            self.markdown = MarkdownView()
            body_layout.addWidget(self.markdown)
            layout.addWidget(body, 1)
            layout.addStretch(0)
            self.body = body
            self._render_timer = QTimer(self)
            self._render_timer.setSingleShot(True)
            self._render_timer.setInterval(40)  # coalesce streamed chunks into one re-render
            self._render_timer.timeout.connect(self._render)
            theme.manager.changed.connect(self._render)
            self._render()
            self.body.setVisible(bool(text))
        else:
            self.label = QLabel(text)
            self.label.setTextFormat(Qt.TextFormat.PlainText)
            self.label.setWordWrap(True)
            self.label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            self.label.setProperty("bubble", role if role in ("user", "system", "error") else "system")
            if role == "user":
                layout.addStretch(1)
                layout.addWidget(self.label)
            else:
                layout.addWidget(self.label, 1)

    def set_text(self, text: str) -> None:
        self._text = text
        self._changed()

    def append_text(self, chunk: str) -> None:
        self._text += chunk
        self._changed()

    def text(self) -> str:
        return self._text

    def _changed(self) -> None:
        if self.markdown is not None:
            self.body.setVisible(bool(self._text))
            self._render_timer.start()
        else:
            self.label.setText(self._text)
            self._fit_user_width()

    def _render(self) -> None:
        if self.markdown is not None:
            self.markdown.set_markdown(self._text)

    def _fit_user_width(self) -> None:
        # A short message gets a short pill; a long one wraps at 75% of the chat width.
        if self.role != "user" or self.label is None:
            return
        metrics = self.label.fontMetrics()
        natural = max((metrics.horizontalAdvance(line) for line in self._text.split("\n")), default=0) + 34
        self.label.setFixedWidth(max(48, min(natural, int(self.width() * self.USER_MAX_RATIO))))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        self._fit_user_width()


# ---------------------------------------------------------------- upload card


class _FileSlot(QFrame):
    """One file input on the upload card: what it is, which file is chosen, and a button."""

    def __init__(self, title: str, extension: str, button_text: str, parent=None):
        super().__init__(parent)
        self.setProperty("card", "slot")
        self.setProperty("filled", "false")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 8, 8)
        layout.setSpacing(12)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(_label(title, "slot-title"))
        title_row.addWidget(_label(extension, "slot-format"))
        title_row.addStretch(1)
        text_col.addLayout(title_row)
        self.value = _label("No file chosen", "slot-value")
        self.value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        text_col.addWidget(self.value)
        layout.addLayout(text_col, 1)

        self.button = _button(button_text, "tool")
        layout.addWidget(self.button)

    def set_file(self, path: str) -> None:
        self.value.setText(Path(path).name)
        self.value.setToolTip(path)
        self.button.setText("Change…")
        set_prop(self, "filled", "true")
        set_prop(self.value, "filled", "true")


class UploadCard(QFrame):
    """Inline chat card with two file slots, shown when SpeCollate intent is detected."""

    run_requested = pyqtSignal(str, str, object)  # mgf_path, peptide_path, search params dict (or None)
    sample_requested = pyqtSignal(object)  # search params dict (or None)

    # ppm only: the installed SpeCollate's per-peptide search mask (dbsearch.get_search_mask)
    # always treats the tolerance as ppm, so a "Da" value (e.g. 0.02) silently became 0.02 ppm and
    # found nothing (verified on the sample data: 0 PSMs).
    TOLERANCE_RANGE = (0.1, 100.0, 7.0, 1)  # low, high, default, decimals

    # (key, label) of the ProteoRift variable modifications, one checkbox each, none checked by
    # default. The keys are the names proteorift_runner.MOD_LETTERS accepts (a test checks this).
    MOD_CHOICES = [
        ("oxidation", "Oxidation (M)"),
        ("acetyl", "Acetyl (N-term)"),
        ("phospho", "Phospho (S/T/Y)"),
    ]
    # ProteoRift always applies this one (pepdataset.load_peps turns every C into Cc), so it is shown
    # checked and disabled, and is not part of search_params.
    FIXED_MOD_LABEL = "Carbamidomethyl (C), fixed"
    MOD_TOOLTIP = (
        "Modifications to search. Carbamidomethyl on C (+57.021464, Unimod #4) is always applied.\n"
        "Variable, any combination (each peptide gets at most one of them):\n"
        "• Oxidation: +15.994915 on M (Unimod #35)\n"
        "• Acetyl: +42.010565 on the peptide N-terminus (Unimod #1)\n"
        "• Phospho: +79.966331 on S/T/Y (Unimod #21)\n"
        "Each one makes the peptide database larger and the search slower;\n"
        "Phospho adds the most, and all three together is the slowest."
    )
    SEVERAL_MODS_WARNING = "Several modifications: much slower search and a lot more memory."
    SAMPLE_MODS_NOTE = "Possible issues with Percolator"
    SAMPLE_MODS_TOOLTIP = (
        "The built-in sample data is small. With modifications, Percolator may fail to train on it\n"
        "(\"cannot find an initial direction with positive training examples\"). Real data is not affected."
    )

    def __init__(
        self,
        engine_name: str = "SpeCollate",
        show_params: bool = False,
        tolerance_default: float | None = None,
        show_charge: bool = True,
        show_mods: bool = False,
        parent=None,
    ):
        """tolerance_default: None = TOLERANCE_RANGE's (SpeCollate's). show_charge=False leaves the
        charge out of the card and of search_params, so the runner's own default is used.
        show_mods=True adds the "Modifications" checkboxes (ProteoRift) and search_params()["mods"]."""
        super().__init__(parent)
        self.mgf_path: str | None = None
        self.peptide_path: str | None = None
        self.show_params = show_params
        self.tolerance_default = tolerance_default
        self.show_charge = show_charge
        self.show_mods = show_mods
        self._running = False
        self._operation_busy = False
        self.mod_checks: dict[str, QCheckBox] = {}  # filled when the card shows the mods

        # Selected by a dynamic property, not a bare "QFrame {...}" rule: that would also hit the
        # QComboBox popup (itself a QFrame), rendering it as a tiny empty rounded box.
        self.setProperty("card", "upload")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        outer.addWidget(_label(f"Run a {engine_name} search", "card-title"))
        outer.addWidget(_label("Choose a peptide database and a spectra file.", "muted"))

        self.peptide_slot = _FileSlot("Peptide database", ".fasta", "Choose file…")
        self.peptide_label = self.peptide_slot.value
        self.peptide_btn = self.peptide_slot.button
        self.peptide_btn.clicked.connect(self._pick_peptide)
        outer.addWidget(self.peptide_slot)

        self.mgf_slot = _FileSlot("Spectra", ".mgf", "Choose file…")
        self.mgf_label = self.mgf_slot.value
        self.mgf_btn = self.mgf_slot.button
        self.mgf_btn.clicked.connect(self._pick_mgf)
        outer.addWidget(self.mgf_slot)

        if show_params:
            outer.addWidget(self._build_params_section())

        self.run_button = _button("Run search", "primary")
        self.run_button.setMinimumHeight(38)
        self.run_button.setEnabled(False)
        self.run_button.setToolTip("Choose both files first.")
        self.run_button.clicked.connect(self._on_run_clicked)
        outer.addWidget(self.run_button)

        sample_row = QHBoxLayout()
        sample_row.setSpacing(4)
        sample_row.addWidget(_label("No files at hand?", "muted"))
        self.sample_btn = _button("Run with sample data instead", "ghost")
        self.sample_btn.clicked.connect(self._on_sample_clicked)
        sample_row.addWidget(self.sample_btn)
        self.sample_mods_note = _label(self.SAMPLE_MODS_NOTE, "warning")
        self.sample_mods_note.setToolTip(self.SAMPLE_MODS_TOOLTIP)
        sample_row.addWidget(self.sample_mods_note)
        sample_row.addStretch(1)
        outer.addLayout(sample_row)
        self._update_mod_notes()

    def _build_params_section(self) -> QFrame:
        section = QFrame()
        section.setProperty("card", "settings")
        grid = QGridLayout(section)
        grid.setContentsMargins(0, 10, 0, 2)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)

        self.tolerance_spin = QDoubleSpinBox()
        # Force "." as the decimal separator: with the system locale it is ",", so typing "7.5" became 75.
        self.tolerance_spin.setLocale(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
        self.tolerance_spin.setToolTip(
            "Precursor mass tolerance in ppm: how far a peptide's mass may differ from the spectrum's."
        )
        low, high, default, decimals = self.TOLERANCE_RANGE
        self.tolerance_spin.setDecimals(decimals)
        self.tolerance_spin.setRange(low, high)
        self.tolerance_spin.setSingleStep(1.0)
        self.tolerance_spin.setValue(default if self.tolerance_default is None else self.tolerance_default)
        self.tolerance_spin.setSuffix(" ppm")

        self.charge_spin = QSpinBox()
        self.charge_spin.setRange(1, 5)  # SpeCollate caps charge at 5 internally; higher values have no effect
        self.charge_spin.setValue(5)
        self.charge_spin.setToolTip("Maximum precursor charge to search (1-5).")

        fields = [("Precursor tolerance", self.tolerance_spin)]
        if self.show_charge:
            fields.append(("Max charge", self.charge_spin))
        grid.addWidget(_label("Search settings", "section"), 0, 0, 1, 4)
        for column, (text, widget) in enumerate(fields):
            grid.addWidget(_label(text, "field"), 1, column)
            grid.addWidget(widget, 2, column)
        grid.setColumnStretch(2, 1)

        if self.show_mods:
            self.mod_checks = {key: QCheckBox(label) for key, label in self.MOD_CHOICES}
            fixed = QCheckBox(self.FIXED_MOD_LABEL)
            fixed.setChecked(True)
            fixed.setEnabled(False)
            mods_row = QHBoxLayout()
            mods_row.setSpacing(16)
            for check in [fixed, *self.mod_checks.values()]:
                check.setToolTip(self.MOD_TOOLTIP)
                mods_row.addWidget(check)
            mods_row.addStretch(1)
            for check in self.mod_checks.values():
                check.toggled.connect(self._update_mod_notes)
            self.several_mods_warning = _label(self.SEVERAL_MODS_WARNING, "warning")
            grid.addWidget(_label("Modifications", "field"), 3, 0, 1, 4)
            grid.addLayout(mods_row, 4, 0, 1, 4)
            grid.addWidget(self.several_mods_warning, 5, 0, 1, 4)
        return section

    def _update_mod_notes(self) -> None:
        checked = sum(check.isChecked() for check in self.mod_checks.values())
        self.sample_mods_note.setVisible(checked > 0)
        if self.mod_checks:
            self.several_mods_warning.setVisible(checked > 1)

    def search_params(self) -> dict | None:
        if not self.show_params:
            return None
        params = {
            "precursor_tolerance": self.tolerance_spin.value(),
            "precursor_tolerance_type": "ppm",
        }
        if self.show_charge:
            params["charge"] = self.charge_spin.value()
        if self.show_mods:
            params["mods"] = [key for key, check in self.mod_checks.items() if check.isChecked()]
        return params

    def _pick_peptide(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Select peptide file", picker_start_dir(), "FASTA (*.fasta)"
        )
        if path:
            self.peptide_path = path
            self.peptide_slot.set_file(path)
            self._update_run_enabled()

    def _pick_mgf(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select MGF file", picker_start_dir(), "MGF (*.mgf)")
        if path:
            self.mgf_path = path
            self.mgf_slot.set_file(path)
            self._update_run_enabled()

    def _update_run_enabled(self) -> None:
        ready = bool(self.mgf_path and self.peptide_path)
        self.run_button.setEnabled(ready and not self._running and not self._operation_busy)
        self.run_button.setToolTip("" if ready else "Choose both files first.")

    def _set_running(self, running: bool) -> None:
        self._running = running
        available = not running and not self._operation_busy
        self.peptide_btn.setEnabled(available)
        self.mgf_btn.setEnabled(available)
        self.sample_btn.setEnabled(available)
        if self.show_params:
            for widget in (self.tolerance_spin, self.charge_spin, *self.mod_checks.values()):
                widget.setEnabled(available)
        self._update_run_enabled()

    def set_operation_busy(self, busy: bool) -> None:
        """Temporarily suspend launch controls without reviving a launched/retired card."""
        self._operation_busy = busy
        self._set_running(self._running)

    def _on_run_clicked(self) -> None:
        if self._operation_busy or self._running or not self.isEnabled() or not (self.mgf_path and self.peptide_path):
            return
        self._set_running(True)
        self.run_button.setText("Running...")
        self.run_requested.emit(self.mgf_path, self.peptide_path, self.search_params())

    def _on_sample_clicked(self) -> None:
        if self._operation_busy or self._running or not self.isEnabled():
            return
        self._set_running(True)
        self.sample_btn.setText("Running...")
        self.sample_requested.emit(self.search_params())


# ---------------------------------------------------------------- results folder card


def _human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    return f"{size / 1024:.1f} KB"


def _workspace_relative(folder: Path) -> Path:
    """Where a workspace folder lands inside the project folder: same relative layout
    (e.g. specollate/runs/<timestamp>), so saving twice merges instead of duplicating."""
    try:
        return folder.resolve().relative_to(paths.workspace_dir().resolve())
    except ValueError:
        return Path(folder.name)


class SaveToProjectRow(QWidget):
    """"Save to project folder" button: copies results out of the app's isolated workspace
    into the project folder the user picked. The workspace itself is never shown as the
    place to keep results - it is deleted together with the app."""

    def __init__(self, folder: str, names: list[str] | None = None, parent=None):
        super().__init__(parent)
        self.folder = Path(folder)
        self.names = names  # None = the whole folder
        self._dest: Path | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)
        self.save_btn = _button("Save to project folder", "tool")
        self.save_btn.setToolTip(f"Copy to {paths.project_dir()}")
        self.save_btn.clicked.connect(self._save)
        self.status = _label("", "caption", wrap=True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.show_btn = _button("Show in Finder", "ghost")
        self.show_btn.clicked.connect(self._show)
        self.show_btn.hide()
        layout.addWidget(self.save_btn)
        layout.addWidget(self.status, 1)
        layout.addWidget(self.show_btn)

    def _save(self) -> None:
        relative = _workspace_relative(self.folder)
        try:
            if self.names is None:
                dest = paths.export_to_project(self.folder, relative)
            else:
                dest = paths.project_dir() / relative
                for name in self.names:
                    source = self.folder / name
                    if source.exists() and not source.is_symlink():
                        paths.export_to_project(source, relative / name)
        except OSError as exc:
            self.status.setText(f"Could not save: {exc}")
            set_prop(self.status, "text-role", "stderr")
            return
        self._dest = dest
        self.save_btn.setText("Saved again" if self.show_btn.isVisible() else "Saved")
        self.status.setText(f"Copied to {dest}")
        set_prop(self.status, "text-role", "caption")
        self.show_btn.show()

    def _show(self) -> None:
        if self._dest is not None:
            open_local(self._dest)


class ResultsFolderCard(QFrame):
    """Shown under the explanation: where this run's files were saved, with a button to open the folder."""

    MAX_LISTED = 15

    def __init__(self, folder: str, files: list[str], parent=None):
        super().__init__(parent)
        self.folder = folder
        self.setProperty("card", "results")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)

        header = QHBoxLayout()
        header.addWidget(_label("Results saved", "card-title"))
        header.addWidget(_chip(f"{len(files)} files", "ok"))
        header.addStretch(1)
        open_btn = _button("Show in Finder", "tool")
        open_btn.clicked.connect(self._open_folder)
        header.addWidget(open_btn)
        layout.addLayout(header)

        path_label = _label(folder, "muted", wrap=True)
        path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(path_label)

        rows = QGridLayout()
        rows.setContentsMargins(0, 4, 0, 0)
        rows.setHorizontalSpacing(16)
        rows.setVerticalSpacing(3)
        for i, name in enumerate(files[: self.MAX_LISTED]):
            name_label, size_label = self._file_row(name)
            rows.addWidget(name_label, i, 0)
            rows.addWidget(size_label, i, 1, alignment=Qt.AlignmentFlag.AlignRight)
        rows.setColumnStretch(0, 1)
        layout.addLayout(rows)
        if len(files) > self.MAX_LISTED:
            layout.addWidget(_label(f"... and {len(files) - self.MAX_LISTED} more", "muted"))
        layout.addWidget(SaveToProjectRow(folder))

    def _file_row(self, relative_name: str) -> tuple[QLabel, QLabel]:
        size = Path(self.folder, relative_name).stat().st_size if Path(self.folder, relative_name).exists() else 0
        name_label = _label(relative_name, "file-row")
        name_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return name_label, _label(_human_size(size), "file-size")

    def _open_folder(self) -> None:
        open_local(self.folder)


# ---------------------------------------------------------------- live output card


class OutputLogCard(QFrame):
    """Compact, scrollable live view of a search's terminal output, shown inside the chat."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._progress_open = False  # last line is a tqdm-style bar that the next update replaces
        self.setProperty("card", "log")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        self.title = _label("Live output", "section")
        self.status = _chip("Running", "running")
        self.toggle_btn = _button("Hide", "ghost")
        self.toggle_btn.clicked.connect(self._toggle)
        header.addWidget(self.title)
        header.addWidget(self.status)
        header.addStretch(1)
        header.addWidget(self.toggle_btn)
        layout.addLayout(header)

        self.view = QPlainTextEdit()
        self.view.setProperty("console", "true")
        self.view.setReadOnly(True)
        self.view.setMaximumBlockCount(2000)
        self.view.setFixedHeight(180)
        self.view.setFont(mono_font(11))
        layout.addWidget(self.view)

    def add_output(self, text: str, progress: bool) -> None:
        bar = self.view.verticalScrollBar()
        follow = bar.value() >= bar.maximum() - 4  # only auto-scroll if the user is at the bottom

        if self._progress_open:
            cursor = self.view.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(text)
        else:
            self.view.appendPlainText(text)
        self._progress_open = progress

        if follow:
            bar.setValue(bar.maximum())

    def finish(self, ok: bool) -> None:
        self._progress_open = False
        self.title.setText("Search output")
        self.status.setText("Finished" if ok else "Failed")
        set_prop(self.status, "chip", "ok" if ok else "failed")
        self._set_expanded(False)

    def _toggle(self) -> None:
        self._set_expanded(not self.view.isVisible())

    def _set_expanded(self, expanded: bool) -> None:
        self.view.setVisible(expanded)
        self.toggle_btn.setText("Hide" if expanded else "Show")


# ---------------------------------------------------------------- analysis card


class _SortItem(QTableWidgetItem):
    """Sorts numerically when both cells are numbers, as text otherwise. The displayed text is
    always exactly what is in the CSV."""

    def __lt__(self, other) -> bool:
        try:
            return float(self.text()) < float(other.text())
        except ValueError:
            return self.text().lower() < other.text().lower()


def _is_number(text: str) -> bool:
    try:
        float(text)
    except ValueError:
        return False
    return True


class ClickableImage(QLabel):
    clicked = pyqtSignal()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt override
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class ImageViewer(QDialog):
    """Full-size view of one generated chart, with a fit/actual-size toggle."""

    def __init__(self, image_path: Path, parent=None):
        super().__init__(parent)
        self.image_path = image_path
        self.setWindowTitle(image_path.name)
        self._pixmap = QPixmap(str(image_path))
        self._fit = True

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.scroll = QScrollArea()
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.setWidgetResizable(False)
        self.image = QLabel()
        self.image.setStyleSheet("background-color: #FFFFFF;")
        self.scroll.setWidget(self.image)
        layout.addWidget(self.scroll, 1)

        buttons = QHBoxLayout()
        self.size_btn = _button("Actual size", "tool")
        self.size_btn.clicked.connect(self._toggle_size)
        open_btn = _button("Open in Preview", "tool")
        open_btn.clicked.connect(lambda: open_local(self.image_path))
        finder_btn = _button("Show in Finder", "tool")
        finder_btn.clicked.connect(lambda: open_local(self.image_path.parent))
        close_btn = _button("Close", "primary")
        close_btn.clicked.connect(self.accept)
        buttons.addWidget(self.size_btn)
        buttons.addWidget(open_btn)
        buttons.addWidget(finder_btn)
        buttons.addStretch(1)
        buttons.addWidget(close_btn)
        layout.addLayout(buttons)

        screen = (parent.screen() if parent else QGuiApplication.primaryScreen()).availableGeometry()
        self.resize(min(self._pixmap.width() + 48, int(screen.width() * 0.85)),
                    min(self._pixmap.height() + 110, int(screen.height() * 0.85)))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().showEvent(event)
        self._show_pixmap()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt override
        super().resizeEvent(event)
        if self._fit:
            self._show_pixmap()

    def _toggle_size(self) -> None:
        self._fit = not self._fit
        self.size_btn.setText("Actual size" if self._fit else "Fit to window")
        self._show_pixmap()

    def _show_pixmap(self) -> None:
        if self._pixmap.isNull():
            return
        if self._fit:
            dpr = self.devicePixelRatioF()
            area = self.scroll.viewport().size()
            scaled = self._pixmap.scaled(
                int((area.width() - 4) * dpr), int((area.height() - 4) * dpr),
                Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            self.image.setPixmap(scaled)
        else:
            self.image.setPixmap(self._pixmap)
        self.image.adjustSize()


class AnalysisCard(QFrame):
    """Shows one run_pandas_code call exactly as it happened: the code and the raw sandbox
    result. Shown independently of the model's own prose summary, which proved unreliable in
    testing (wrong language, or a vague non-answer) - this card is the ground truth: what code
    ran, whether it succeeded, and what it printed or wrote.

    If the code saved a .csv, it is rendered as a real table (QTableWidget), read directly from
    disk - not parsed out of the model's printed text, which is free-form and not reliably
    tabular (pandas' own to_string() wraps/truncates depending on terminal width). If it saved a
    .png (a matplotlib chart), that is rendered as a real image the same way. Both can appear in
    the same card if one call produced both.

    The code itself starts collapsed so the result comes first; the error of a failed call is
    always visible.
    """

    MAX_TABLE_ROWS = 50
    MAX_TABLE_COLUMNS = 256
    MAX_PREVIEW_BYTES = 1024 * 1024
    MAX_IMAGE_WIDTH = 560
    MAX_CODE_HEIGHT = 260

    def __init__(self, code: str, result: dict, run_dir: str | None = None, parent=None):
        super().__init__(parent)
        ok = bool(result.get("ok"))
        self.setProperty("card", "analysis-ok" if ok else "analysis-failed")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.addWidget(_label("Analysis", "card-title"))
        header.addWidget(_chip("Ran successfully" if ok else "Failed", "ok" if ok else "failed"))
        header.addStretch(1)
        self.code_toggle = _button("Show code", "ghost")
        self.code_toggle.clicked.connect(self._toggle_code)
        header.addWidget(self.code_toggle)
        layout.addLayout(header)

        self.code_view = QPlainTextEdit(code)
        self.code_view.setProperty("console", "true")
        self.code_view.setReadOnly(True)
        self.code_view.setFont(mono_font(11))
        self.code_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self._highlighter = PythonHighlighter(self.code_view.document())
        line_height = self.code_view.fontMetrics().lineSpacing()
        lines = max(1, code.count("\n") + 1)
        self.code_view.setFixedHeight(min(self.MAX_CODE_HEIGHT, lines * line_height + 30))
        self.code_view.setVisible(False)
        layout.addWidget(self.code_view)

        output = result.get("stdout") or result.get("error") or result.get("stderr") or "(no output)"
        output_label = _label(output[:1500], "stdout" if ok else "stderr", wrap=True)
        output_label.setFont(mono_font(11))
        output_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(output_label)

        files = result.get("files_written") or []
        if files:
            files_label = _label("Saved: " + ", ".join(files), "caption", wrap=True)
            layout.addWidget(files_label)

        if ok and run_dir:
            shown_table = False
            for name in files:
                lower = name.lower()
                if not shown_table and lower.endswith(".csv"):
                    # One table is enough - a call producing several CSVs at once is not a
                    # real use case here, and stacking raw dumped tables would just be noise.
                    table = self._load_table(Path(run_dir) / name)
                    if table is not None:
                        layout.addWidget(table)
                        shown_table = bool(table.property("table-preview"))
                elif lower.endswith((".png", ".jpg", ".jpeg")):
                    # Every image is shown, not just the first - a single call legitimately
                    # produces several (e.g. multiple MGF spectrum plots at once), and each
                    # one is a distinct result the user asked to see, not noise to collapse.
                    image = self._load_image(Path(run_dir) / name)
                    if image is not None:
                        layout.addWidget(image)
            if files:
                layout.addWidget(SaveToProjectRow(run_dir, files))

    def _toggle_code(self) -> None:
        visible = not self.code_view.isVisible()
        self.code_view.setVisible(visible)
        self.code_toggle.setText("Hide code" if visible else "Show code")

    def _load_table(self, csv_path: Path) -> QWidget | None:
        # Physical lines are only the input iterator; csv.reader still handles quoted
        # multiline cells. Bound bytes as well as rows/columns, without global CSV changes.
        def bounded_lines():
            remaining = self.MAX_PREVIEW_BYTES
            with csv_path.open("rb") as source:
                first = True
                while True:
                    line = source.readline(remaining + 1)
                    if not line:
                        return
                    remaining -= len(line)
                    if remaining < 0:
                        raise ValueError("preview exceeds the 1 MiB input limit")
                    yield line.decode("utf-8-sig" if first else "utf-8")
                    first = False

        try:
            lines = bounded_lines()
            try:
                reader = csv.reader(lines, strict=True)
                header = next(reader, [])
                if len(header) > self.MAX_TABLE_COLUMNS:
                    raise ValueError("preview exceeds the 256-column limit")
                rows = [header] if header else []
                truncated = False
                for row in reader:
                    if len(row) > len(header):
                        raise ValueError("a row has more columns than the header")
                    if len(rows) > self.MAX_TABLE_ROWS:
                        truncated = True
                        break
                    rows.append(row)
            finally:
                lines.close()
        except (OSError, UnicodeError, csv.Error, ValueError) as exc:
            return self._table_notice(csv_path, f"Preview unavailable: {exc}. "
                                      "Preview requires UTF-8 (BOM supported); the original file is unchanged.")
        if not header:
            return self._table_notice(csv_path, "Empty CSV: no table to preview.")

        header, data_rows = rows[0], rows[1:]
        shown_rows = data_rows[: self.MAX_TABLE_ROWS]

        table = QTableWidget(len(shown_rows), len(header))
        table.setHorizontalHeaderLabels(header)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(26)
        table.setAlternatingRowColors(True)
        table.setShowGrid(False)
        table.setWordWrap(False)
        for r, row in enumerate(shown_rows):
            for c in range(len(header)):
                value = row[c] if c < len(row) else ""
                item = _SortItem(value)
                item.setToolTip(value if len(value) > 40 else "")
                if _is_number(value):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                table.setItem(r, c, item)
        table.resizeColumnsToContents()
        for c in range(len(header)):
            table.setColumnWidth(c, min(table.columnWidth(c) + 12, 280))
        table.horizontalHeader().setStretchLastSection(True)
        # Sorting only starts when the user clicks a header: the rows first appear in the
        # file's own order, which is often meaningful (e.g. ranked by score).
        table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        table.setSortingEnabled(True)
        table.horizontalHeader().setSortIndicatorShown(True)
        table.setMaximumHeight(min(320, 34 + 26 * (len(shown_rows) + 1)))
        table.setMinimumHeight(min(320, 34 + 26 * (len(shown_rows) + 1)))

        box = QWidget()
        box.setProperty("table-preview", True)
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(0, 4, 0, 0)
        box_layout.setSpacing(6)

        bar = QHBoxLayout()
        bar.addWidget(_label(csv_path.name, "section"))
        total = len(data_rows)
        count_text = f"first {self.MAX_TABLE_ROWS} rows (more in file)" if truncated else f"{total} rows"
        bar.addWidget(_chip(count_text, "neutral"))
        bar.addStretch(1)
        copy_btn = _button("Copy preview", "tool")
        copy_btn.setToolTip("Copy only the displayed preview rows and header, tab-separated.")
        copy_btn.clicked.connect(lambda: self._copy_rows(rows, copy_btn))
        open_btn = _button("Open file", "tool")
        open_btn.clicked.connect(lambda: open_local(csv_path))
        bar.addWidget(copy_btn)
        bar.addWidget(open_btn)
        box_layout.addLayout(bar)
        box_layout.addWidget(table)
        if total > 1:
            box_layout.addWidget(_label("Click a column header to sort.", "caption"))
        return box

    def _table_notice(self, csv_path: Path, text: str) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.addWidget(_label(f"{csv_path.name}: {text}", "stderr", wrap=True))
        button = _button("Open file", "tool")
        button.setEnabled(csv_path.is_file())
        button.clicked.connect(lambda: open_local(csv_path))
        layout.addWidget(button)
        return box

    @staticmethod
    def _copy_rows(rows: list[list[str]], button: QPushButton) -> None:
        QGuiApplication.clipboard().setText("\n".join("\t".join(row) for row in rows))
        button.setText("Copied")
        QTimer.singleShot(1500, lambda: button.setText("Copy preview"))

    def _load_image(self, image_path: Path) -> QLabel | None:
        pixmap = QPixmap(str(image_path))
        if pixmap.isNull():
            return None
        # Scaled at the screen's pixel density so charts stay sharp on Retina displays.
        dpr = self.devicePixelRatioF() or 1.0
        target = int(self.MAX_IMAGE_WIDTH * dpr)
        if pixmap.width() > target:
            pixmap = pixmap.scaledToWidth(target, Qt.TransformationMode.SmoothTransformation)
        pixmap.setDevicePixelRatio(dpr)
        label = ClickableImage()
        label.setProperty("text-role", "image")
        label.setPixmap(pixmap)
        label.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        label.setCursor(Qt.CursorShape.PointingHandCursor)
        label.setToolTip(f"{image_path.name}: click to enlarge")
        label.clicked.connect(lambda: ImageViewer(image_path, self.window()).exec())
        return label
