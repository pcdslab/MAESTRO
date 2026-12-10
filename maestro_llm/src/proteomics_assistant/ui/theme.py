"""App-wide look: color tokens, the Qt stylesheet built from them, and light/dark switching.

Widgets only tag themselves with an objectName or a dynamic property (e.g. card="upload",
variant="primary"); every color lives here, so the two themes cannot drift apart. The theme
follows the macOS appearance setting and switches live when it changes.
"""

from dataclasses import dataclass

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication


@dataclass(frozen=True)
class Tokens:
    window: str  # app background
    surface: str  # cards, composer, assistant replies
    surface_alt: str  # inset areas, table stripes, system notes
    border: str
    border_strong: str
    ink: str  # primary text
    muted: str  # secondary text
    accent: str
    accent_hover: str
    accent_ink: str  # text on an accent background
    accent_soft: str
    success: str
    success_soft: str
    danger: str
    danger_soft: str
    warning: str
    warning_soft: str
    code_bg: str  # inline/fenced code inside replies


LIGHT = Tokens(
    window="#F1F4F5",
    surface="#FFFFFF",
    surface_alt="#F6F8F9",
    border="#DCE2E6",
    border_strong="#C3CDD4",
    ink="#18212B",
    muted="#5D6875",
    accent="#0E7C72",
    accent_hover="#0A665E",
    accent_ink="#FFFFFF",
    accent_soft="#E2F0EE",
    success="#1F7A3D",
    success_soft="#E7F3EB",
    danger="#B42318",
    danger_soft="#FBEBE9",
    warning="#8F5300",
    warning_soft="#FCF2E0",
    code_bg="#EDF1F3",
)

DARK = Tokens(
    window="#14181C",
    surface="#1C2126",
    surface_alt="#222930",
    border="#2F373F",
    border_strong="#3F4953",
    ink="#E4E9ED",
    muted="#97A2AD",
    accent="#38B6A7",
    accent_hover="#52C7B9",
    accent_ink="#0A1F1C",
    accent_soft="#173230",
    success="#5DC287",
    success_soft="#182A20",
    danger="#F07B6F",
    danger_soft="#35201E",
    warning="#E2A548",
    warning_soft="#302716",
    code_bg="#272E36",
)

# Terminal output and analysis code stay dark in both themes, like a real console.
CONSOLE_BG = "#12171C"
CONSOLE_INK = "#D3DAE0"
CONSOLE_BORDER = "#252D35"
SYNTAX = {
    "keyword": "#7CCFC2",
    "builtin": "#9CC4FF",
    "string": "#E6C07B",
    "number": "#F0A27A",
    "comment": "#76818C",
}


class _ThemeManager(QObject):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.tokens = LIGHT
        self.dark = False


manager = _ThemeManager()


def tokens() -> Tokens:
    return manager.tokens


def set_prop(widget, name: str, value) -> None:
    """Set a dynamic property that the stylesheet selects on, and re-polish so it takes effect
    immediately (Qt only re-evaluates property selectors on polish)."""
    widget.setProperty(name, value)
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def install(app: QApplication) -> None:
    """Call once, right after creating the QApplication."""
    # Fusion draws every control from the palette and stylesheet alone, so the result is the
    # same in light and dark mode; the native macOS style ignores parts of a stylesheet.
    app.setStyle("Fusion")
    apply(app)
    app.styleHints().colorSchemeChanged.connect(lambda _scheme: apply(app))


def apply(app: QApplication, dark: bool | None = None) -> None:
    """Apply the theme matching the system appearance (or the forced one, for testing)."""
    if dark is None:
        dark = app.styleHints().colorScheme() == Qt.ColorScheme.Dark
    manager.dark = dark
    manager.tokens = DARK if dark else LIGHT
    app.setPalette(_palette(manager.tokens))
    app.setStyleSheet(stylesheet(manager.tokens))
    manager.changed.emit()


def _palette(t: Tokens) -> QPalette:
    p = QPalette()
    roles = {
        QPalette.ColorRole.Window: t.window,
        QPalette.ColorRole.WindowText: t.ink,
        QPalette.ColorRole.Base: t.surface,
        QPalette.ColorRole.AlternateBase: t.surface_alt,
        QPalette.ColorRole.Text: t.ink,
        QPalette.ColorRole.Button: t.surface,
        QPalette.ColorRole.ButtonText: t.ink,
        QPalette.ColorRole.Highlight: t.accent,
        QPalette.ColorRole.HighlightedText: t.accent_ink,
        QPalette.ColorRole.ToolTipBase: t.surface,
        QPalette.ColorRole.ToolTipText: t.ink,
        QPalette.ColorRole.PlaceholderText: t.muted,
        QPalette.ColorRole.Link: t.accent,
        QPalette.ColorRole.Light: t.surface,
        QPalette.ColorRole.Midlight: t.surface_alt,
        QPalette.ColorRole.Mid: t.border,
        QPalette.ColorRole.Dark: t.border_strong,
        QPalette.ColorRole.Shadow: t.border_strong,
        QPalette.ColorRole.BrightText: t.accent_ink,
    }
    for role, color in roles.items():
        p.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        p.setColor(QPalette.ColorGroup.Disabled, role, QColor(t.muted))
    return p


def stylesheet(t: Tokens) -> str:
    c = CONSOLE_BG
    return f"""
QMainWindow, QDialog, QWidget#setupWindow {{ background-color: {t.window}; }}
QToolTip {{ background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border}; padding: 4px 8px; }}

/* ---------- header and chat area ---------- */
QFrame#header {{ background-color: {t.surface}; border: none; border-bottom: 1px solid {t.border}; }}
QLabel#appTitle {{ color: {t.ink}; font-size: 15px; font-weight: 600; }}
QLabel#appSubtitle {{ color: {t.muted}; font-size: 12px; }}
QScrollArea#chatScroll {{ background-color: {t.window}; border: none; }}
QWidget#chatViewport, QWidget#chatColumn {{ background-color: {t.window}; }}

QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {t.border_strong}; border-radius: 3px; min-height: 32px; }}
QScrollBar::handle:vertical:hover {{ background: {t.muted}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{ background: {t.border_strong}; border-radius: 3px; min-width: 32px; }}
QScrollBar::handle:horizontal:hover {{ background: {t.muted}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------- chat messages ---------- */
QFrame[bubble="assistant"] {{
    background-color: {t.surface}; border: 1px solid {t.border}; border-radius: 14px;
}}
QTextBrowser[markdown="true"] {{ background: transparent; border: none; color: {t.ink}; }}
QLabel[bubble="user"] {{
    background-color: {t.accent}; color: {t.accent_ink};
    border-radius: 14px; padding: 8px 14px; font-size: 14px;
}}
QLabel[bubble="assistant"] {{
    background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border};
    border-radius: 14px; padding: 10px 16px; font-size: 14px;
}}
QLabel[bubble="system"] {{
    background-color: {t.surface_alt}; color: {t.muted}; border: none; border-left: 3px solid {t.border_strong};
    border-radius: 4px; padding: 6px 12px; font-size: 12px;
}}
QLabel[bubble="error"] {{
    background-color: {t.danger_soft}; color: {t.danger}; border: none; border-left: 3px solid {t.danger};
    border-radius: 4px; padding: 8px 12px; font-size: 13px;
}}
QLabel#busyIndicator {{ color: {t.muted}; font-size: 12px; padding: 2px 4px; }}

/* ---------- cards ---------- */
QFrame[card="upload"] {{ background-color: {t.surface}; border: 1px solid {t.border}; border-top: 3px solid {t.accent}; border-radius: 12px; }}
QFrame[card="results"] {{ background-color: {t.surface}; border: 1px solid {t.border}; border-top: 3px solid {t.success}; border-radius: 12px; }}
QFrame[card="analysis-ok"] {{ background-color: {t.surface}; border: 1px solid {t.border}; border-radius: 12px; }}
QFrame[card="analysis-failed"] {{ background-color: {t.surface}; border: 1px solid {t.danger}; border-radius: 12px; }}
QFrame[card="log"] {{ background-color: {t.surface}; border: 1px solid {t.border}; border-radius: 12px; }}
QFrame[card="slot"] {{ background-color: {t.surface_alt}; border: 1px solid {t.border}; border-radius: 8px; }}
QFrame[card="slot"][filled="true"] {{ background-color: {t.accent_soft}; border: 1px solid {t.accent}; }}
QFrame[card="settings"] {{ background-color: transparent; border: none; border-top: 1px solid {t.border}; border-radius: 0; }}

QLabel[text-role="card-title"] {{ color: {t.ink}; font-size: 15px; font-weight: 600; }}
QLabel[text-role="section"] {{ color: {t.ink}; font-size: 13px; font-weight: 600; }}
QLabel[text-role="body"] {{ color: {t.ink}; font-size: 13px; }}
QLabel[text-role="muted"] {{ color: {t.muted}; font-size: 12px; }}
QLabel[text-role="field"] {{ color: {t.muted}; font-size: 12px; }}
QLabel[text-role="slot-title"] {{ color: {t.ink}; font-size: 13px; font-weight: 600; }}
QLabel[text-role="slot-format"] {{ color: {t.muted}; background-color: {t.surface}; border: 1px solid {t.border}; border-radius: 4px; padding: 0px 6px; font-size: 11px; }}
QLabel[text-role="slot-value"] {{ color: {t.muted}; font-size: 12px; }}
QLabel[text-role="slot-value"][filled="true"] {{ color: {t.accent}; font-weight: 600; }}
QLabel[text-role="file-row"] {{ color: {t.ink}; font-size: 12px; }}
QLabel[text-role="file-size"] {{ color: {t.muted}; font-size: 12px; }}
QLabel[text-role="caption"] {{ color: {t.muted}; font-size: 11px; }}
QLabel[text-role="warning"] {{ color: {t.warning}; font-size: 12px; }}

QLabel[chip="ok"] {{ background-color: {t.success_soft}; color: {t.success}; border-radius: 9px; padding: 2px 10px; font-size: 11px; font-weight: 600; }}
QLabel[chip="failed"] {{ background-color: {t.danger_soft}; color: {t.danger}; border-radius: 9px; padding: 2px 10px; font-size: 11px; font-weight: 600; }}
QLabel[chip="running"] {{ background-color: {t.accent_soft}; color: {t.accent}; border-radius: 9px; padding: 2px 10px; font-size: 11px; font-weight: 600; }}
QLabel[chip="neutral"] {{ background-color: {t.surface_alt}; color: {t.muted}; border: 1px solid {t.border}; border-radius: 9px; padding: 2px 10px; font-size: 11px; }}
QLabel[chip="warning"] {{ background-color: {t.warning_soft}; color: {t.warning}; border-radius: 9px; padding: 2px 10px; font-size: 11px; font-weight: 600; }}

QLabel[text-role="stdout"] {{
    background-color: {t.surface_alt}; color: {t.ink}; border: 1px solid {t.border};
    border-radius: 8px; padding: 8px 10px; font-size: 12px;
}}
QLabel[text-role="stderr"] {{
    background-color: {t.danger_soft}; color: {t.danger}; border: none;
    border-radius: 8px; padding: 8px 10px; font-size: 12px;
}}

QLabel[text-role="image"] {{ background-color: #FFFFFF; border: 1px solid {t.border}; border-radius: 8px; padding: 4px; }}
QLabel[text-role="image"]:hover {{ border: 1px solid {t.accent}; }}

/* Console-like views: dark in both themes. */
QPlainTextEdit[console="true"] {{
    background-color: {c}; color: {CONSOLE_INK}; border: 1px solid {CONSOLE_BORDER};
    border-radius: 8px; padding: 6px 8px; font-size: 12px;
    selection-background-color: #2F5F59; selection-color: #FFFFFF;
}}

/* ---------- buttons ---------- */
QPushButton {{
    background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border_strong};
    border-radius: 8px; padding: 6px 14px; font-size: 13px;
}}
QPushButton:hover {{ background-color: {t.surface_alt}; border-color: {t.muted}; }}
QPushButton:pressed {{ background-color: {t.border}; }}
QPushButton:focus {{ border: 1px solid {t.accent}; }}
QPushButton:disabled {{ color: {t.muted}; background-color: {t.surface_alt}; border-color: {t.border}; }}

QPushButton[variant="primary"] {{ background-color: {t.accent}; color: {t.accent_ink}; border: 1px solid {t.accent}; font-weight: 600; }}
QPushButton[variant="primary"]:hover {{ background-color: {t.accent_hover}; border-color: {t.accent_hover}; }}
QPushButton[variant="primary"]:pressed {{ background-color: {t.accent_hover}; }}
QPushButton[variant="primary"]:focus {{ border: 2px solid {t.accent_soft}; }}
QPushButton[variant="primary"]:disabled {{ background-color: {t.border}; color: {t.muted}; border-color: {t.border}; }}

QPushButton[variant="stop"] {{ background-color: {t.danger_soft}; color: {t.danger}; border: 1px solid {t.danger}; font-weight: 600; }}
QPushButton[variant="stop"]:hover {{ background-color: {t.danger}; color: {t.surface}; }}
QPushButton[variant="stop"]:pressed {{ background-color: {t.danger}; color: {t.surface}; }}

QPushButton[variant="ghost"] {{ background-color: transparent; color: {t.accent}; border: 1px solid transparent; padding: 4px 10px; font-weight: 600; }}
QPushButton[variant="ghost"]:hover {{ background-color: {t.accent_soft}; }}
QPushButton[variant="ghost"]:pressed {{ background-color: {t.accent_soft}; }}
QPushButton[variant="ghost"]:focus {{ border: 1px solid {t.accent}; }}
QPushButton[variant="ghost"]:disabled {{ color: {t.muted}; background-color: transparent; }}

QPushButton[variant="tool"] {{ background-color: transparent; color: {t.ink}; border: 1px solid {t.border}; border-radius: 8px; padding: 5px 12px; font-size: 12px; }}
QPushButton[variant="tool"]:hover {{ background-color: {t.surface_alt}; border-color: {t.border_strong}; }}
QPushButton[variant="tool"]:pressed {{ background-color: {t.border}; }}
QPushButton[variant="tool"]:focus {{ border: 1px solid {t.accent}; }}
QPushButton[variant="tool"]:disabled {{ color: {t.muted}; }}

/* ---------- composer ---------- */
QFrame#composer {{ background-color: {t.surface}; border: none; border-top: 1px solid {t.border}; }}
QLineEdit {{
    background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border_strong};
    border-radius: 10px; padding: 6px 12px; font-size: 14px;
    selection-background-color: {t.accent}; selection-color: {t.accent_ink};
}}
QLineEdit:focus {{ border: 1px solid {t.accent}; }}
QLineEdit:disabled {{ background-color: {t.surface_alt}; color: {t.muted}; }}
QLineEdit#composerInput {{ background-color: {t.window}; font-size: 15px; padding: 8px 14px; border-radius: 12px; }}
QLineEdit#composerInput:focus {{ background-color: {t.surface}; }}
QLabel#targetChip {{
    background-color: {t.accent_soft}; color: {t.accent}; border-radius: 10px;
    padding: 3px 10px; font-size: 12px;
}}

QSpinBox, QDoubleSpinBox, QComboBox {{
    background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border_strong};
    border-radius: 6px; padding: 3px 8px; min-height: 22px; min-width: 64px; font-size: 13px;
    selection-background-color: {t.accent}; selection-color: {t.accent_ink};
}}
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border: 1px solid {t.accent}; }}
QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{ background-color: {t.surface_alt}; color: {t.muted}; }}
QComboBox QAbstractItemView {{
    background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border};
    selection-background-color: {t.accent_soft}; selection-color: {t.ink}; outline: none;
}}

/* ---------- tables, lists, progress ---------- */
QTableWidget {{
    background-color: {t.surface}; alternate-background-color: {t.surface_alt}; color: {t.ink};
    gridline-color: {t.border}; border: 1px solid {t.border}; border-radius: 8px; font-size: 12px;
    selection-background-color: {t.accent_soft}; selection-color: {t.ink};
}}
QTableWidget::item {{ padding: 2px 8px; }}
QTableWidget::item:selected {{ background-color: {t.accent_soft}; color: {t.ink}; }}
QHeaderView::section {{
    background-color: {t.surface_alt}; color: {t.ink}; font-weight: 600; font-size: 12px;
    padding: 5px 8px; border: none; border-right: 1px solid {t.border}; border-bottom: 1px solid {t.border_strong};
}}
QHeaderView::section:hover {{ background-color: {t.accent_soft}; }}
QTableCornerButton::section {{ background-color: {t.surface_alt}; border: none; }}

QListWidget#runList {{
    background-color: {t.surface}; color: {t.ink}; border: 1px solid {t.border}; border-radius: 10px;
    padding: 4px; font-size: 13px; outline: none;
}}
QListWidget#runList::item {{ padding: 9px 10px; border-radius: 6px; }}
QListWidget#runList::item:hover {{ background-color: {t.surface_alt}; }}
QListWidget#runList::item:selected {{ background-color: {t.accent_soft}; color: {t.ink}; }}

QProgressBar {{
    background-color: {t.surface_alt}; border: 1px solid {t.border}; border-radius: 5px;
    min-height: 10px; max-height: 10px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background-color: {t.accent}; border-radius: 4px; }}
"""
