"""Status-bar focus badge and action feedback for the ROSA review plugin.

Places a compact clickable focus badge at the far right of QGIS's status bar
and a styled feedback label beside it, supporting both ``QgsStatusBar`` (in
desktop QGIS via ``iface.statusBarIface()``) and ``QStatusBar`` (in headless
QGIS tests).
"""

from collections.abc import Callable

from qgis.gui import QgsStatusBar
from qgis.PyQt.QtCore import QEvent, QObject, QSize, Qt
from qgis.PyQt.QtGui import QPainter
from qgis.PyQt.QtWidgets import (
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOption,
    QWidget,
)

from .hints import MENU_HINT

FOCUS_IN = "in_focus"
FOCUS_OUT = "out_of_focus"
FOCUS_TYPING = "typing"

KIND_SUCCESS = "success"
KIND_ERROR = "error"
KIND_INFO = "info"
KIND_HINT = "hint"


def _badge_style(background: str, colour: str, border: str) -> str:
    return (
        f"QPushButton {{ background: {background}; color: {colour};"
        f" border: 1px solid {border}; border-radius: 3px; padding: 1px 8px;"
        " font-weight: bold; }"
    )


_FOCUS_SPECS = {
    FOCUS_IN: (
        "In Focus",
        _badge_style("#2e7d32", "#ffffff", "#1b5e20"),
        "ROSA review shortcuts are active. Click to keep focus in the review panel.",
    ),
    FOCUS_OUT: (
        "Out of Focus",
        _badge_style("#6e7781", "#ffffff", "#57606a"),
        "Click to focus the ROSA review panel and enable review shortcuts.",
    ),
    FOCUS_TYPING: (
        "Typing",
        _badge_style("#e8edf2", "#1f2937", "#94a3b8"),
        "A panel text field owns keystrokes. Click to return focus to panel shortcuts.",
    ),
}

_MESSAGE_STYLES = {
    "": "QLabel { background: transparent; border: none; padding: 0px; }",
    KIND_SUCCESS: (
        "QLabel { background: #e8f5e9; color: #1b5e20; border: 1px solid #a5d6a7;"
        " border-radius: 3px; padding: 1px 6px; }"
    ),
    KIND_ERROR: (
        "QLabel { background: #ffebee; color: #b71c1c; border: 1px solid #ef9a9a;"
        " border-radius: 3px; padding: 1px 6px; font-weight: bold; }"
    ),
    KIND_INFO: "QLabel { background: transparent; border: none; padding: 1px 6px; }",
    KIND_HINT: (
        "QLabel { background: transparent; border: none; padding: 1px 6px;"
        " font-style: italic; }"
    ),
}


def _single_line(text: str) -> str:
    return " ".join(part.strip() for part in text.splitlines() if part.strip())


class FocusBadge(QPushButton):
    """Compact clickable badge showing whether review shortcuts own keys."""

    def __init__(self):
        super().__init__()
        self.setObjectName("RosaFocusBadge")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.state = FOCUS_OUT
        self.set_state(FOCUS_OUT)

    def set_state(self, state: str):
        label, stylesheet, tooltip = _FOCUS_SPECS[state]
        self.state = state
        self.setText(label)
        self.setStyleSheet(stylesheet)
        self.setToolTip(tooltip)


class StatusMessageLabel(QLabel):
    """Single-line status label that elides long messages without widening the
    main window, while keeping ``text()`` exact."""

    def __init__(self):
        super().__init__()
        self.setObjectName("RosaStatusMessage")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(120)
        self.kind = ""
        self.set_message("", "")

    def set_message(self, text: str, kind: str = KIND_INFO):
        flat = _single_line(text)
        effective_kind = kind if flat else ""
        self.kind = effective_kind
        self.setText(flat)
        self.setToolTip(text.strip())
        self.setStyleSheet(_MESSAGE_STYLES[effective_kind])

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), 120), hint.height())

    def paintEvent(self, a0):
        style = self.style()
        if style is None:
            return
        painter = QPainter(self)
        opt = QStyleOption()
        opt.initFrom(self)
        style.drawPrimitive(QStyle.PrimitiveElement.PE_Widget, opt, painter, self)
        text = self.text()
        if not text:
            return
        rect = self.contentsRect()
        elided = self.fontMetrics().elidedText(
            text, Qt.TextElideMode.ElideRight, rect.width()
        )
        style.drawItemText(
            painter,
            rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            self.palette(),
            self.isEnabled(),
            elided,
            self.foregroundRole(),
        )


class ReviewStatusBar(QObject):
    """Manages the review focus badge, styled action feedback, and button/tool
    hover hints in QGIS's status bar."""

    def __init__(self, on_focus_click=None):
        super().__init__()
        self._bar = None
        self.message_label = StatusMessageLabel()
        self.focus_badge = FocusBadge()
        if on_focus_click is not None:
            self.focus_badge.clicked.connect(lambda _=False: on_focus_click())
        self._base_text = ""
        self._base_kind = ""
        self._hover_hints: dict[QWidget, str | Callable[[], str]] = {}
        self._hovered: QWidget | None = None

    @property
    def focus_state(self) -> str:
        return self.focus_badge.state

    @property
    def text(self) -> str:
        return self.message_label.text()

    @property
    def kind(self) -> str:
        return self.message_label.kind

    @property
    def has_error(self) -> bool:
        return self._base_kind == KIND_ERROR and bool(self._base_text)

    def attach(self, bar):
        """Attach the feedback label and focus badge to ``bar`` (``QgsStatusBar``
        or ``QStatusBar``)."""
        if self._bar is bar:
            return
        self.detach()
        if bar is None:
            return
        self._bar = bar
        if isinstance(bar, QgsStatusBar):
            bar.addPermanentWidget(
                self.message_label, 20, QgsStatusBar.Anchor.AnchorRight
            )
            bar.addPermanentWidget(self.focus_badge, 0, QgsStatusBar.Anchor.AnchorRight)
        else:
            bar.addWidget(self.message_label, 1)
            bar.addPermanentWidget(self.focus_badge, 0)
        self.message_label.show()
        self.focus_badge.show()

    def detach(self):
        """Remove our widgets from the attached status bar and uninstall hover
        filters without leaving orphans behind."""
        for widget in list(self._hover_hints):
            try:
                widget.removeEventFilter(self)
            except RuntimeError:
                pass
        self._hover_hints.clear()
        self._hovered = None
        if self._bar is None:
            return
        bar, self._bar = self._bar, None
        for widget in (self.message_label, self.focus_badge):
            try:
                bar.removeWidget(widget)
                widget.hide()
                widget.setParent(None)
            except RuntimeError:
                pass

    def set_focus_state(self, state: str):
        self.focus_badge.set_state(state)

    def show_message(self, text: str, kind: str = KIND_INFO):
        """Record an action outcome and display it, replacing any active hover
        hint or previous error."""
        self._base_text = text
        self._base_kind = kind if _single_line(text) else ""
        self._hovered = None
        self.message_label.set_message(self._base_text, self._base_kind)

    def show_success(self, text: str):
        self.show_message(text, KIND_SUCCESS)

    def show_error(self, text: str):
        self.show_message(text, KIND_ERROR)

    def show_info(self, text: str):
        self.show_message(text, KIND_INFO)

    def clear(self):
        self.show_message("", "")

    def register_hover(self, widget: QWidget, hint: str | Callable[[], str]):
        """Show ``hint`` in the status bar while the pointer is over ``widget``,
        restoring routine feedback on exit. Errors remain visible."""
        if widget not in self._hover_hints:
            widget.installEventFilter(self)
        self._hover_hints[widget] = hint

    def register_menu(self, menu: QMenu):
        menu.hovered.connect(self._menu_hovered)
        menu.installEventFilter(self)

    def _menu_hovered(self, action):
        if self._bar is not None and (menu := self.sender()) is not None:
            self._show_hover(menu, action.property(MENU_HINT))

    def _show_hover(self, widget: QWidget, text: str | None):
        self._hovered = widget
        if self.has_error:
            return
        if text:
            self.message_label.set_message(text, KIND_HINT)
        else:
            self.message_label.set_message(self._base_text, self._base_kind)

    def eventFilter(self, watched, event):  # QObject calls it by this name
        etype = event.type()
        if etype == QEvent.Type.Enter:
            if (hint := self._hover_hints.get(watched)) is not None:
                self._show_hover(watched, hint() if callable(hint) else hint)
        elif (
            etype in (QEvent.Type.Leave, QEvent.Type.Hide) and self._hovered is watched
        ):
            self._hovered = None
            self.message_label.set_message(self._base_text, self._base_kind)
        return super().eventFilter(watched, event)
