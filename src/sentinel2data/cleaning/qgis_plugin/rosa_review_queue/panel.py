"""The docked review queue panel: one key per action, over the review
service. It holds no review logic: every key sends one request and the panel
shows the state that comes back. Its road tools edit the labels layer in
QGIS's edit buffer (see ``roads``)."""

from contextlib import contextmanager

from qgis.core import (
    QgsApplication,
    QgsFeatureRequest,
    QgsSettings,
    QgsTolerance,
)
from qgis.PyQt.QtCore import QEvent, Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDockWidget,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from . import docks, hints, roads
from .client import ReviewClient, ServiceError
from .search import parse as parse_fids
from .status import (
    FOCUS_IN,
    FOCUS_OUT,
    FOCUS_TYPING,
    ReviewStatusBar,
)
from .zone import (
    FLAG_LAYERS,
    LABEL_BASES,
    LABELS,
    MAP_THEMES,
    REFERENCE,
    HandEditsNotSaved,
    Zone,
)

# Button key -> (label, the item kinds it acts on, what it does).
# What it does is one of FLAG_OPS or one of MOVES.
ACTIONS = {
    "A": ("Apply fix", ("proposal", "flag"), "apply_fix"),
    "X": ("Reject", ("proposal",), "reject"),
    "V": ("Mark reviewed", ("proposal", "flag"), "mark_reviewed"),
    ",": ("Previous flag", ("proposal", "flag", None), "previous_flag"),
    ".": ("Next flag", ("proposal", "flag"), "next_flag"),
}

# Moves write nothing: they step one flag back or on in the flag list.
MOVES = ("previous_flag", "next_flag")

# The review service's actions on a flag. Undo fix has a button but no key.
FLAG_OPS = ("apply_fix", "reject", "mark_reviewed", "undo_fix")

# History key -> the review service op it sends. Ctrl+Z is left to QGIS.
HISTORY_KEYS = {"Z": "undo", "Shift+Z": "redo"}

# View key -> the map theme it applies.
VIEW_KEYS = {str(n + 1): theme for n, theme in enumerate(MAP_THEMES)}

# Chip key -> button label.
CHIP_KEYS = {
    "[": "Previous chip",
    "H": "Mark chip reviewed",
    "]": "Next chip",
}

# Road tool key -> button label. Cut and pick are map tools; keep and delete
# act on the picked labels rows.
ROAD_KEYS = {
    "C": "Cut road",
    "P": "Pick road",
    "K": "Keep piece",
    "D": "Delete piece",
    "L": "Draw road",
    "O": "Copy to labels",
}
MAP_TOOL_KEYS = ("C", "P", "L")
# Road tool key -> (row, column, columns spanned) in the panel's grid.
ROAD_GRID = {
    "C": (0, 0, 1),
    "P": (0, 1, 1),
    "K": (1, 0, 1),
    "D": (1, 1, 1),
    "L": (2, 0, 2),
    "O": (3, 0, 2),
}


# The annotator's own QGIS setting for the panel's layout, Tabs or Split.
LAYOUT_SETTING = "rosa_review_queue/layout"

LABEL_BASE_NAMES = {"cdngi": "CDNGI", "overture": "Overture"}

# The flag list's scope and type filters: the field, its label, and the
# entry that keeps every flag.
FILTER_LABELS = {
    "scope": ("Scope", "Zone"),
    "flag_type": ("Type", "Any flag type"),
}
SCOPE_NAMES = {"chip": "Current chip"}

# The chip orders the review service takes, as the chip row lists them, and
# the annotator's own QGIS setting that remembers the one chosen. It is sent
# with each request and never stored in the zone.
CHIP_ORDER_NAMES = {
    "rows": "Rows",
    "snake_rows": "Snake rows",
    "columns": "Columns",
    "snake_columns": "Snake columns",
}
DEFAULT_CHIP_ORDER = "snake_rows"
CHIP_ORDER_SETTING = "rosa_review_queue/chip_order"

# How the flag list marks a reviewed flag: a tick and greyed text.
REVIEWED_MARK = "\u2713"
REVIEWED_COLOUR = QColor("#9e9e9e")


class ReviewPanel(QDockWidget):
    def __init__(self, canvas, client: ReviewClient, parent=None, iface=None):
        super().__init__("ROSA review queue", parent)
        self.setObjectName("RosaReviewQueuePanel")
        self.canvas = canvas
        self.client = client
        # QGIS's interface, for its Add Line Feature tool. None in tests.
        self.iface = iface
        # The labels layer whose added roads the panel watches, and whether
        # the annotator is drawing with the panel's Draw road.
        self._labels = None
        self._drawing = False
        self._draw_tool = None
        self._flag_watchers: list = []
        self._syncing_selection = 0
        self.zone: Zone | None = None
        self.state: dict | None = None

        # The panel's sections, top to bottom.
        body = QWidget()
        body.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QVBoxLayout(body)
        self.body = body
        self.zone_label = QLabel()
        self.annotator_label = QLabel()
        self.item_label = QLabel()
        self.item_label.setWordWrap(True)
        self.item_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.position_label = QLabel()
        # What Apply fix on the current flag does to the labels, so the
        # annotator checks the fix, highlighted on the map, before pressing A.
        self.fix_label = QLabel()
        self.fix_label.setWordWrap(True)
        self.progress_label = QLabel()
        self.progress_label.setWordWrap(True)

        # Zone header: the zone, the annotator, and the source the zone's raw
        # labels come from. Switching it moves the project and the queue to
        # the other version of the zone; the work in each version stays where
        # it is.
        zone_box = _section(layout, "Zone")
        zone_box.addWidget(self.zone_label)
        zone_box.addWidget(self.annotator_label)
        self.label_base = QComboBox()
        for label_base in LABEL_BASES:
            self.label_base.addItem(LABEL_BASE_NAMES[label_base], label_base)
        self.label_base.activated.connect(self._switch_label_base)
        label_base_row = QFormLayout()
        label_base_row.addRow("Road label base", self.label_base)
        zone_box.addLayout(label_base_row)

        # Chips: step through every kept tile's 16 chips and mark them reviewed.
        chip_box = _section(layout, "Chips")
        self.chip_label = QLabel()
        self.chip_label.setWordWrap(True)
        chip_box.addWidget(self.chip_label)
        chip_buttons = QGridLayout()
        self.chip_buttons = {}
        for n, (key, text) in enumerate(CHIP_KEYS.items()):
            button = QPushButton(f"{text} ({key})")
            button.clicked.connect(lambda _=False, k=key: self.chip_key(k))
            chip_buttons.addWidget(button, 0, n)
            self.chip_buttons[key] = button
        chip_box.addLayout(chip_buttons)
        # The order [ and ] follow across the zone's chips.
        self.chip_order = QComboBox()
        for order, name in CHIP_ORDER_NAMES.items():
            self.chip_order.addItem(name, order)
        saved_order = QgsSettings().value(CHIP_ORDER_SETTING)
        self.chip_order.setCurrentIndex(
            self.chip_order.findData(
                saved_order if saved_order in CHIP_ORDER_NAMES else DEFAULT_CHIP_ORDER
            )
        )
        self.chip_order.activated.connect(self._chip_order_picked)
        order_row = QFormLayout()
        order_row.addRow("Chip order", self.chip_order)
        chip_box.addLayout(order_row)

        # Flag list: the filters, the list to jump in, and the moves through it.
        list_box = _section(layout, "Flags")
        filters = QFormLayout()
        self.filters = {}
        for field, (label, every) in FILTER_LABELS.items():
            box = QComboBox()
            box.addItem(every, None)
            box.currentIndexChanged.connect(lambda _: self.refresh())
            filters.addRow(label, box)
            self.filters[field] = box
        self.filters["scope"].addItem(SCOPE_NAMES["chip"], "chip")
        self.hide_reviewed = QCheckBox("Hide reviewed")
        self.hide_reviewed.toggled.connect(lambda _: self.refresh())
        filters.addRow("", self.hide_reviewed)
        list_box.addLayout(filters)
        self.hidden_label = QLabel()
        self.hidden_label.setWordWrap(True)
        list_box.addWidget(self.hidden_label)
        # Jump to any flag of the list: pick it, or type part of its name
        # ("#12", "stub") and pick a match.
        self.jump = QComboBox()
        self.jump.setEditable(True)
        self.jump.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.jump.setMaxVisibleItems(20)
        self.jump.lineEdit().setPlaceholderText("Jump to flag: #number or type")
        completer = self.jump.completer()
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.jump.activated.connect(self._jump)
        # In the jump list's text, a click selects the whole entry, so typing
        # replaces it.
        self.jump.lineEdit().installEventFilter(self)
        self._entries: list = []
        list_box.addWidget(self.jump)
        list_box.addWidget(self.position_label)
        list_box.addWidget(self.progress_label)
        self.buttons = {}
        list_box.addLayout(self._action_buttons(MOVES))
        self.reload_button = QPushButton("Reload queue")
        self.reload_button.clicked.connect(lambda: self.refresh(announce=True))
        list_box.addWidget(self.reload_button)

        # Selected flag: the current item, its fix, and its actions.
        flag_box = _section(layout, "Selected flag")
        flag_box.addWidget(self.item_label)
        flag_box.addWidget(self.fix_label)
        flag_box.addLayout(
            self._action_buttons(
                tuple(what for _, _, what in ACTIONS.values() if what not in MOVES)
            )
        )
        self.undo_fix_button = QPushButton("Undo fix")
        self.undo_fix_button.clicked.connect(lambda _=False: self.undo_fix())
        flag_box.addWidget(self.undo_fix_button)

        # Selected roads: cut a road with one click, pick a piece, keep or
        # delete it, or draw one.
        road_box = _section(layout, "Selected roads")
        road_buttons = QGridLayout()
        self.road_buttons = {}
        for key, text in ROAD_KEYS.items():
            button = QPushButton(f"{text} ({key})")
            button.clicked.connect(lambda _=False, k=key: self.road(k))
            button.setCheckable(key in MAP_TOOL_KEYS)
            row, column, span = ROAD_GRID[key]
            road_buttons.addWidget(button, row, column, 1, span)
            self.road_buttons[key] = button
        road_box.addLayout(road_buttons)
        # Delete piece takes a deleted reason, and Keep piece on a road with no
        # raw road and Draw road take an added one. Both lists come from the
        # zone's label_reasons table. On a flag whose type is one of the
        # reasons, that reason is chosen first.
        self.delete_reason = QComboBox()
        self.add_reason = QComboBox()
        self.add_reason.currentIndexChanged.connect(lambda _: self._draw_default())
        reason_rows = QFormLayout()
        reason_rows.addRow("Delete reason", self.delete_reason)
        reason_rows.addRow("Add reason", self.add_reason)
        road_box.addLayout(reason_rows)
        self.tools = {}
        if canvas is not None:
            self.tools = {
                "C": roads.ClickTool(canvas, self._cut_at),
                "P": roads.ClickTool(canvas, self._pick_at),
            }
            canvas.mapToolSet.connect(self._tool_changed)
            canvas.contextMenuAboutToShow.connect(self._populate_context_menu)

        # Search: go to one label, raw label or flag by its number, or step
        # through a pasted list of them, such as a report's (see ``search``).
        search_box = _section(layout, "Search")
        self.search = QLineEdit()
        self.search.setPlaceholderText("label 123, raw 55 or flag 12, then Enter")
        self.search.returnPressed.connect(self.find_typed)
        search_box.addWidget(self.search)
        self.paste = QPlainTextEdit()
        self.paste.setPlaceholderText(
            "Paste fids, or the lines of a migrate-zones or check-zones report"
        )
        self.paste.setMaximumHeight(72)
        search_box.addWidget(self.paste)
        self.load_list = QPushButton("Step through the list")
        self.load_list.clicked.connect(lambda _=False: self.load_fid_list())
        search_box.addWidget(self.load_list)
        list_row = QHBoxLayout()
        self.list_buttons = {}
        for name, text, step in (("previous", "Previous", -1), ("next", "Next", 1)):
            button = QPushButton(text)
            button.clicked.connect(
                lambda _=False, s=step: self._go_fid(self.fid_at + s)
            )
            self.list_buttons[name] = button
        self.fid_place = QLabel()
        self.clear_list = QPushButton("Clear")
        self.clear_list.clicked.connect(lambda _=False: self.clear_fid_list())
        list_row.addWidget(self.list_buttons["previous"])
        list_row.addWidget(self.fid_place, 1)
        list_row.addWidget(self.list_buttons["next"])
        list_row.addWidget(self.clear_list)
        search_box.addLayout(list_row)
        # The pasted list as (kind, fid) pairs, and the place in it.
        self.fid_list: list[tuple[str, int]] = []
        self.fid_at = 0

        # View modes: the zone project's map themes. The view stays as the
        # annotator leaves it; moving between flags never changes it.
        view_box = _section(layout, "View")
        views = QGridLayout()
        self.view_buttons = {}
        for n, (key, theme) in enumerate(VIEW_KEYS.items()):
            button = QPushButton(f"{theme} ({key})")
            button.clicked.connect(lambda _=False, t=theme: self.view(t))
            views.addWidget(button, n // 2, n % 2)
            self.view_buttons[theme] = button
        view_box.addLayout(views)

        # Snapping: the project's own snapping switch, which QGIS's Snapping
        # toolbar also turns on and off.
        snapping_box = _section(layout, "Snapping")
        self.snapping = QPushButton("Snapping")
        self.snapping.setCheckable(True)
        self.snapping.toggled.connect(self._set_snapping)
        snapping_box.addWidget(self.snapping)
        self._snapping_project = None

        # Undo and redo: the review service's history of the panel's writes.
        # Ctrl+Z stays QGIS's undo of hand edits.
        undo_box = _section(layout, "Undo", QHBoxLayout)
        self.undo_button = QPushButton()
        self.redo_button = QPushButton()
        for button, op in ((self.undo_button, "undo"), (self.redo_button, "redo")):
            button.clicked.connect(lambda _=False, o=op: self.history(o))
            undo_box.addWidget(button)

        # Layout: the panel as one tab of the right dock area, or above a
        # docked Labels attribute table.
        layout_box = _section(layout, "Layout", QHBoxLayout)
        self.layout_buttons = {}
        group = QButtonGroup(self)
        for mode in docks.LAYOUTS:
            button = QPushButton(mode.capitalize())
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, m=mode: self.set_layout(m))
            group.addButton(button)
            layout_box.addWidget(button)
            self.layout_buttons[mode] = button
        saved = QgsSettings().value(LAYOUT_SETTING)
        self.layout_mode = saved if saved in docks.LAYOUTS else docks.TABS
        self.layout_buttons[self.layout_mode].setChecked(True)
        self.table_dock: QDockWidget | None = None
        layout.addStretch()

        # Status bar: focus badge at the far right and styled action feedback.
        self.status = ReviewStatusBar(on_focus_click=self.focus_panel)
        self.status.attach(_status_bar_of(parent, iface))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        # Scroll up and down only: the dock is never narrower than the sections.
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(
            body.minimumSizeHint().width()
            + scroll.verticalScrollBar().sizeHint().width()
        )
        self.setWidget(scroll)
        self._explain_buttons()
        QApplication.instance().focusChanged.connect(self._focus_changed)
        self._focus_changed(None, QApplication.focusWidget())
        self.bind(None)

    @property
    def focus_badge(self):
        return self.status.focus_badge

    @property
    def status_message(self):
        return self.status.message_label

    def focus_panel(self):
        """Show and focus the review panel so review shortcuts take over."""
        if not self.isVisible():
            self.show()
        self.raise_()
        self.body.setFocus()

    def show_success(self, text: str):
        """Report a completed change in the status bar with green styling."""
        self.status.show_success(text)

    def show_error(self, text: str):
        """Report a failure in the status bar with red styling until the next action."""
        self.status.show_error(text)

    def show_info(self, text: str):
        """Report navigation, tool activation, or status info in neutral styling."""
        self.status.show_info(text)

    def register_hover(self, widget: QWidget, hint):
        """Show ``hint`` in the status bar while hovering ``widget``."""
        self.status.register_hover(widget, hint)

    def _explain_buttons(self):
        """Give each button its tooltip and show it in the status bar while
        the pointer is over the button."""
        explained = [
            *((self.buttons[k], hint) for k, hint in hints.ACTIONS.items()),
            *((self.chip_buttons[k], hint) for k, hint in hints.CHIPS.items()),
            *((self.road_buttons[k], hint) for k, hint in hints.ROADS.items()),
            *((self.layout_buttons[m], hint) for m, hint in hints.LAYOUTS.items()),
            *((self.list_buttons[n], hint) for n, hint in hints.LIST_STEPS.items()),
            *(
                (self.view_buttons[theme], hints.view(theme, key))
                for key, theme in VIEW_KEYS.items()
            ),
            (self.reload_button, hints.RELOAD),
            (self.undo_fix_button, hints.UNDO_FIX),
            (self.snapping, hints.SNAPPING),
            (self.load_list, hints.LOAD_LIST),
            (self.clear_list, hints.CLEAR_LIST),
        ]
        for button, hint in explained:
            button.setToolTip(hint)
        # Undo and redo name the write they undo in their tooltip as it changes.
        for button in (*(b for b, _ in explained), self.undo_button, self.redo_button):
            self.register_hover(button, button.toolTip)

    def _action_buttons(self, whats) -> QGridLayout:
        """A grid of the ACTIONS buttons that do one of ``whats``."""
        grid = QGridLayout()
        keys = [key for key, (_, _, what) in ACTIONS.items() if what in whats]
        for n, key in enumerate(keys):
            button = QPushButton(f"{ACTIONS[key][0]} ({key})")
            button.clicked.connect(lambda _=False, k=key: self.act(k))
            grid.addWidget(button, n // 2, n % 2)
            self.buttons[key] = button
        return grid

    def _focus_changed(self, _old, new):
        """Show in the status bar whether review shortcuts own keys, a text
        field owns keystrokes, or focus is outside the panel, and arm the
        focused non-text widget inside the panel for shortcuts."""
        inside = new is not None and (new is self or self.isAncestorOf(new))
        if not inside:
            self.status.set_focus_state(FOCUS_OUT)
        elif _takes_text(new):
            self.status.set_focus_state(FOCUS_TYPING)
        else:
            self.status.set_focus_state(FOCUS_IN)
            new.installEventFilter(self)

    def eventFilter(self, watched, event):  # QObject calls it by this name
        """Take the panel's keys before QGIS's own shortcuts see them. QGIS
        binds S, T and R window-wide, and Qt fires neither of two shortcuts
        that match one key, so the panel claims the key instead: accepting the
        ShortcutOverride makes Qt deliver it as a key press.

        Only a widget that took focus inside the panel is watched, so the keys
        work only while the panel has focus. Text fields are never watched,
        so typed letters stay letters there."""
        if watched is self.jump.lineEdit():
            if event.type() == QEvent.Type.FocusIn:
                QTimer.singleShot(0, watched.selectAll)
            return super().eventFilter(watched, event)
        if event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return super().eventFilter(watched, event)
        run = self._key_action(_key_name(event))
        if run is None or _takes_text(watched) or not self.isAncestorOf(watched):
            return super().eventFilter(watched, event)
        event.accept()
        if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
            run()
        return True

    def _key_action(self, key: str):
        """What the panel's key ``key`` does, or None if it is not one."""
        if key in VIEW_KEYS:
            return lambda: self.view(VIEW_KEYS[key])
        if key in CHIP_KEYS:
            return lambda: self.chip_key(key)
        if key in ROAD_KEYS:
            return lambda: self.road(key)
        if key in ACTIONS:
            return lambda: self.act(key)
        if key in HISTORY_KEYS:
            return lambda: self.history(HISTORY_KEYS[key])
        return None

    def set_layout(self, mode: str):
        """Arrange the panel in its main window: one tab of the right dock
        area, or above a docked Labels attribute table that shows the
        selected roads. The choice is the annotator's own QGIS setting, so
        the panel opens in it next time."""
        self.layout_mode = mode
        self.layout_buttons[mode].setChecked(True)
        QgsSettings().setValue(LAYOUT_SETTING, mode)
        self.apply_layout()
        self.show_info(f"Using the {self.layout_buttons[mode].text()} layout.")

    def apply_layout(self):
        """Arrange the panel in the layout chosen last, once it is docked."""
        window = self.parentWidget()
        if not isinstance(window, QMainWindow):
            return
        if self.layout_mode == docks.TABS:
            docks.tabs(window, self)
            return
        # Split waits for a zone project, whose Labels the table shows.
        labels = self.zone.project.mapLayer(LABELS) if self.zone else None
        if labels is None:
            return
        if not docks.is_open(self.table_dock, window):
            self.table_dock = docks.labels_table(
                window, labels, self.canvas, self.iface
            )
        docks.split(window, self, self.table_dock)

    def view(self, theme: str):
        """Show the zone project's map theme ``theme``."""
        if self.zone is None:
            return
        if not self.zone.apply_theme(theme):
            self._say(
                f"This project has no {theme} map theme. Migrate the zone, "
                "or rewrite its project with rewrite-qgis-project.",
                error=True,
            )
        else:
            self.show_info(f"Showing {theme}.")

    def _follow_snapping(self, zone: Zone | None):
        """Show the snapping switch of ``zone``'s project, and keep showing
        it as QGIS changes it."""
        project = zone.project if zone else None
        if self._snapping_project is not None and self._snapping_project is not project:
            self._snapping_project.snappingConfigChanged.disconnect(self._show_snapping)
            self._snapping_project = None
        if project is not None and self._snapping_project is None:
            project.snappingConfigChanged.connect(self._show_snapping)
            self._snapping_project = project
        self.snapping.setEnabled(project is not None)
        self._show_snapping()

    def _show_snapping(self, *_):
        on = (
            self._snapping_project is not None
            and self._snapping_project.snappingConfig().enabled()
        )
        self.snapping.blockSignals(True)
        self.snapping.setChecked(on)
        self.snapping.blockSignals(False)
        self.snapping.setText(f"Snapping {'on' if on else 'off'}")

    def _set_snapping(self, on: bool):
        """Turn the project's snapping on or off, keeping its layer settings."""
        if self._snapping_project is None:
            return
        config = self._snapping_project.snappingConfig()
        config.setEnabled(on)
        self._snapping_project.setSnappingConfig(config)
        self._show_snapping()
        self.show_success(f"Snapping is {'on' if on else 'off'}.")

    @property
    def annotator(self) -> str:
        return QgsApplication.userFullName().strip()

    def bind(self, zone: Zone | None):
        """Work on ``zone``, or show that no zone project is open."""
        if self.zone is not None:
            self.zone.clear_highlights()
        self.zone = zone
        self._shown_flag: int | None = None
        self._watch_labels(zone)
        self._watch_flags(zone)
        self._follow_snapping(zone)
        # A package from before the road label base choice has one version.
        self.label_base.setEnabled(zone is not None and zone.label_base is not None)
        if zone is not None and zone.label_base is not None:
            self.label_base.setCurrentIndex(self.label_base.findData(zone.label_base))
        for box, status in (
            (self.delete_reason, "deleted"),
            (self.add_reason, "added"),
        ):
            box.blockSignals(True)
            box.clear()
            for reason in zone.reasons(status) if zone else []:
                box.addItem(reason, reason)
            box.blockSignals(False)
        self.state = None
        # A pasted list names fids of the zone it was pasted for.
        self.clear_fid_list()
        self.zone_label.setText(
            f"<b>{zone.name}</b>" if zone else "Open a zone project (<zone>.qgs)."
        )
        self._say("")
        if zone is not None:
            zone.outline_selection()
            self.refresh()
        else:
            self._render()
        # Split's table opens with the first zone project, and again after
        # the annotator closes it and opens another zone.
        if (
            zone is not None
            and self.layout_mode == docks.SPLIT
            and not docks.is_open(self.table_dock, self.parentWidget())
        ):
            self.apply_layout()

    def refresh(self, *, announce: bool = False):
        if self._send("state") and announce:
            self.show_info("Reloaded the flag list.")

    def _switch_label_base(self, index: int):
        """Move the zone to the road label base picked in the list: the zone points
        its layers at that version, the review service restarts on its
        GeoPackage, and the queue is rebuilt from it."""
        label_base = self.label_base.itemData(index)
        if (
            self.zone is None
            or self.zone.label_base is None
            or label_base == self.zone.label_base
        ):
            return
        try:
            with self._ignoring_flag_selection():
                zone = self.zone.switch_label_base(label_base)
        except HandEditsNotSaved as exc:
            self.label_base.setCurrentIndex(
                self.label_base.findData(self.zone.label_base)
            )
            self._say(str(exc), error=True)
            return
        self.client.close()
        self.bind(zone)
        self._say(f"Road label base is now {LABEL_BASE_NAMES[label_base]}.", done=True)

    def _populate_context_menu(self, menu: QMenu, event):
        """List the flag and the reference road nearest the cursor within QGIS's
        search radius and their quick actions in the map canvas's right-click
        menu, whatever layer is active."""
        if self.zone is None or self.state is None:
            return
        point, tolerance = self.zone.identify_radius(self.canvas, event.mapPoint())
        fid = self.zone.flag_at(point, tolerance)
        entry = next((e for e in self._entries if e[0] == fid), None)
        if fid is not None and entry is not None:
            kind = "proposal" if fid in self.state["proposal_fids"] else "flag"
            reviewed = entry[3]
            if menu.actions():
                menu.addSeparator()
            select_action = menu.addAction(f"Select flag #{fid}")
            select_action.triggered.connect(
                lambda _=False, f=fid: self._send("select_flag", zoom=False, fid=f)
            )
            for key, (label, kinds, op) in ACTIONS.items():
                if op in MOVES or kind not in kinds:
                    continue
                args = {}
                if op == "mark_reviewed":
                    if reviewed:
                        label = "Unmark reviewed"
                    args = {"reviewed": not reviewed}
                action = menu.addAction(f"{label} ({key})")
                action.triggered.connect(
                    lambda _=False, f=fid, operation=op, fields=args: self._context_act(
                        operation, f, **fields
                    )
                )
        ref_fid = self.zone.reference_at(point, tolerance)
        if ref_fid is not None:
            if menu.actions():
                menu.addSeparator()
            copy_action = menu.addAction("Copy this road")
            copy_action.triggered.connect(
                lambda _=False, f=ref_fid: self._copy_reference([f])
            )

    def _context_act(self, op: str, fid: int, **args):
        """Run a right-click action on flag ``fid`` with ``stay`` so the panel
        stays on it and the map does not move."""
        self._send(op, writes=True, zoom=False, fid=fid, stay=True, **args)

    def _copy_reference(self, fids: list[int]):
        """Copy reference roads ``fids`` into labels through the review service,
        without moving the map or changing the current flag."""
        if not fids:
            self._say(
                "Select one or more roads on Reference roads first, then press O.",
                error=True,
            )
            return
        self._send(
            "copy_reference",
            writes=True,
            zoom=False,
            reference_fids=sorted(fids),
        )

    def _chip_order_picked(self, _index: int):
        """Remember the chip order picked as the annotator's own setting, and
        rebuild the flag list in it."""
        QgsSettings().setValue(CHIP_ORDER_SETTING, self.chip_order.currentData())
        self.refresh()

    def chip_key(self, key: str):
        """Run chip key ``key``: ``[`` / ``]`` step between chips in order,
        ``H`` marks the current chip reviewed (or unmarks it)."""
        if self.zone is None or self.state is None:
            return
        if key == "[":
            self._send_chip("previous_chip", zoom=True)
        elif key == "]":
            self._send_chip("next_chip", zoom=True)
        elif key == "H":
            chip = self.state.get("chip")
            if chip is None:
                return
            self._send_chip(
                "set_chip_reviewed",
                writes=True,
                zoom=False,
                fid=chip["fid"],
                reviewed=not chip["reviewed"],
            )

    def _send_chip(
        self, op: str, writes: bool = False, zoom: bool = True, **args
    ) -> bool:
        """Send one chip request, update the state, and show the current chip."""
        answer = self._request(op, writes=writes, **args)
        if answer is None:
            return False
        self.state = answer["state"]
        if answer.get("moved") is False:
            self._say(
                "That is the zone's first chip."
                if op == "previous_chip"
                else "That is the zone's last chip."
            )
        elif review := answer.get("chip_review"):
            if review["reviewed"]:
                flags = review["flags_reviewed"]
                proposals = review["proposals_rejected"]
                self._say(
                    f"Chip {review['chip']} reviewed: "
                    f"{flags} flag{'s' if flags != 1 else ''}, "
                    f"{proposals} proposal{'s' if proposals != 1 else ''} rejected",
                    done=True,
                )
            else:
                self._say(f"Chip {review['chip']} unmarked.", done=True)
        elif (chip := answer["state"].get("chip")) is not None:
            self._say(f"Chip {chip['chip']} of tile {chip['tile_id']}.")
        else:
            self._say("")
        self._render()
        self._show_chip(zoom=zoom)
        return True

    def _show_chip(self, zoom: bool = True):
        if not self.isVisible():
            return
        if self.zone is not None and self.state is not None:
            self._show_flag(self.zone, self.state, zoom=False)
            self.zone.show_chip(self.canvas, self.state.get("chip"), zoom=zoom)
        self.body.setFocus()

    def _render_chip(self):
        chip = self.state.get("chip") if self.state else None
        for button in self.chip_buttons.values():
            button.setEnabled(chip is not None)
        self.chip_buttons["H"].setText(
            "Unmark chip (H)" if chip and chip["reviewed"] else "Mark chip reviewed (H)"
        )
        if self.zone is None or self.state is None:
            self.chip_label.setText("")
            return
        if chip is None:
            self.chip_label.setText("This zone has no kept tiles.")
            return
        mark = "reviewed" if chip["reviewed"] else "not reviewed"
        p = self.state["progress"]
        self.chip_label.setText(
            f"Tile {chip['tile_id']}, chip {chip['chip']} of 16 ({mark}). "
            f"{p['chips_reviewed']}/{p['chips_total']} chips reviewed."
        )

    def road(self, key: str):
        """Run road tool ``key``: switch to the cut or pick map tool, or keep
        or delete the picked labels rows."""
        if self.zone is None:
            return
        if key == "L":
            self._draw()
            return
        if key == "O":
            reference = self.zone.project.mapLayer(REFERENCE)
            if reference is None:
                self._say("This project has no Reference roads layer.", error=True)
                return
            self._copy_reference(reference.selectedFeatureIds())
            return
        if key in MAP_TOOL_KEYS:
            if key in self.tools:
                self.canvas.setMapTool(self.tools[key])
                self._say(
                    "Click a road to cut it there."
                    if key == "C"
                    else "Click a road piece to pick it."
                )
            return
        labels = self.zone.project.mapLayer(LABELS)
        picked = labels.selectedFeatureIds()
        try:
            if key == "D":
                reason = self.delete_reason.currentData()
                roads.mark_deleted(labels, picked, reason, self.annotator)
                text = f"Deleted road row(s) {_ids(picked)} as {reason}."
                done = True
            else:
                changed = roads.mark_kept(
                    labels, picked, self.add_reason.currentData(), self.annotator
                )
                text = (
                    "Kept: "
                    + ", ".join(f"row {f} is {s}" for f, s in changed.items())
                    + "."
                    if changed
                    else f"Road row(s) {_ids(picked)} are already roads."
                )
                done = bool(changed)
        except roads.RoadEditError as exc:
            self._say(str(exc), error=True)
            return
        labels.triggerRepaint()
        self._say(f"{text} Saved with your next action; Ctrl+Z undoes it.", done=done)

    def release_tools(self):
        """Stop using the road map tools, canvas hooks, and status bar, before unloading."""
        app = QApplication.instance()
        if isinstance(app, QApplication):
            try:
                app.focusChanged.disconnect(self._focus_changed)
            except (TypeError, RuntimeError):
                pass
        self.status.detach()
        self._watch_labels(None)
        self._watch_flags(None)
        if self.canvas is not None:
            try:
                self.canvas.contextMenuAboutToShow.disconnect(
                    self._populate_context_menu
                )
            except (TypeError, RuntimeError):
                pass
        if not self.tools:
            return
        self.canvas.mapToolSet.disconnect(self._tool_changed)
        if self.canvas.mapTool() in self.tools.values():
            self.canvas.unsetMapTool(self.canvas.mapTool())

    def _tool_changed(self, tool, *_):
        for key, own in self.tools.items():
            self.road_buttons[key].setChecked(tool is own)
        if tool is not self._draw_tool or tool is None:
            self._drawing = False
        self.road_buttons["L"].setChecked(self._drawing)
        self._draw_default()

    def _draw_default(self):
        """While drawing, a new road's form starts on the panel's add reason."""
        if self._labels is not None:
            roads.set_default_reason(
                self._labels, self.add_reason.currentData() if self._drawing else None
            )

    def _draw(self):
        """Start QGIS's Add Line Feature on the labels layer. The road the
        annotator finishes gets the panel's add reason if its form left it empty."""
        labels = self.zone.project.mapLayer(LABELS)
        if self.iface is None or labels is None:
            return
        try:
            roads.start_editing(labels)
        except roads.RoadEditError as exc:
            self._say(str(exc), error=True)
            return
        self.iface.setActiveLayer(labels)
        self.iface.actionAddFeature().trigger()
        self._draw_tool = self.canvas.mapTool()
        self._drawing = True
        self.road_buttons["L"].setChecked(True)
        self._draw_default()
        self._say(
            "Draw the road from the aerial imagery: click each vertex, right-click "
            f"to finish, then OK. It is saved as added, {self.add_reason.currentData()}. "
            "Never trace the reference roads; copy them with O instead."
        )

    @contextmanager
    def _ignoring_flag_selection(self):
        """Suppress selection-following while the plugin itself updates
        layer selections or reloads layers."""
        self._syncing_selection += 1
        try:
            yield
        finally:
            self._syncing_selection -= 1

    def _watch_flags(self, zone: Zone | None):
        """Follow single-flag selections on the Flags layers."""
        for layer, slot in self._flag_watchers:
            try:
                layer.selectionChanged.disconnect(slot)
            except (TypeError, RuntimeError):  # gone with the old project
                pass
        self._flag_watchers = []
        if zone is None:
            return
        for layer_id in FLAG_LAYERS:
            layer = zone.project.mapLayer(layer_id)
            if layer is None:
                continue

            def on_change(*_, lyr=layer):
                self._flag_selection_changed(lyr)

            layer.selectionChanged.connect(on_change)
            self._flag_watchers.append((layer, on_change))

    def _flag_selection_changed(self, changed_layer):
        """Make a single flag selected on the Flags layers the panel's
        selected flag, without moving the map. Selecting several flags or
        none leaves the selected flag as it was."""
        if (
            self._syncing_selection
            or self.zone is None
            or self.state is None
            or not self.isVisible()
        ):
            return
        item = self.state["item"]
        current_fid = item["fid"] if item is not None else None
        ids = changed_layer.selectedFeatureIds()
        other_ids = [
            fid
            for layer, _ in self._flag_watchers
            if layer is not changed_layer
            for fid in layer.selectedFeatureIds()
        ]
        if len(ids) == 1 and (not other_ids or other_ids == [current_fid]):
            target = ids[0]
        elif not ids and len(other_ids) == 1:
            target = other_ids[0]
        else:
            return
        if target == current_fid:
            return
        self._send("select_flag", zoom=False, focus=False, fid=target)

    def _watch_labels(self, zone):
        """Watch the zone's labels layer for roads added while drawing."""
        if self._labels is not None:
            try:
                self._labels.featureAdded.disconnect(self._feature_added)
                roads.set_default_reason(self._labels, None)
            except (TypeError, RuntimeError):  # gone with the old project
                pass
        self._labels = zone.project.mapLayer(LABELS) if zone else None
        if self._labels is not None:
            self._labels.featureAdded.connect(self._feature_added)
        self._drawing = False

    def _feature_added(self, fid):
        if self._drawing:
            # After QGIS has finished adding it, form values included.
            QTimer.singleShot(0, lambda: self._fill_drawn(fid))

    def _fill_drawn(self, fid):
        labels = self._labels
        if labels is None:
            return
        reason = self.add_reason.currentData()
        if roads.fill_drawn(labels, fid, reason, self.annotator):
            labels.triggerRepaint()
            self._say(
                f"Drew road row {fid} as added, {reason}. Press A to close the "
                "flag, or draw another road.",
                done=True,
            )

    def _click_road(self, key, map_point, statuses):
        """The labels layer, the click in its coordinates, the search
        tolerance there, and the road row nearest the click, if any."""
        labels = self.zone.project.mapLayer(LABELS) if self.zone else None
        if labels is None:
            return None
        point = self.tools[key].toLayerCoordinates(labels, map_point)
        tolerance = QgsTolerance.vertexSearchRadius(labels, self.canvas.mapSettings())
        road = roads.road_at(labels, point, tolerance, statuses)
        return labels, point, tolerance, road

    def _cut_at(self, map_point):
        clicked = self._click_road("C", map_point, roads.ROAD_STATUSES)
        if clicked is None:
            return
        labels, point, tolerance, road = clicked
        if road is None:
            self._say("No road there. Click on a road to cut it.", error=True)
            return
        try:
            pieces = roads.cut(labels, road, point, tolerance)
        except roads.RoadEditError as exc:
            self._say(str(exc), error=True)
            return
        labels.triggerRepaint()
        # Next, the annotator picks a piece to keep or delete.
        self.canvas.setMapTool(self.tools["P"])
        self._say(
            f"Cut road row {road.id()} into rows {_ids(pieces)}. Click the piece "
            "to keep or delete.",
            done=True,
        )

    def _pick_at(self, map_point):
        clicked = self._click_road("P", map_point, None)
        if clicked is None:
            return
        labels, _, _, road = clicked
        if road is None:
            labels.removeSelection()
            self._say("No road there. Click on a road piece to pick it.", error=True)
            return
        labels.selectByIds([road.id()])
        raw = (
            "added road"
            if roads.is_null(road["raw_id"])
            else f"raw_id {road['raw_id']}"
        )
        self._say(
            f"Picked road row {road.id()} ({raw}, {road['status']}). "
            f"K keeps it, D deletes it as {self.delete_reason.currentData()}."
        )
        # So K and D work straight away, without clicking the panel.
        self.body.setFocus()

    def act(self, key: str):
        if self.zone is None or self.state is None:
            return
        _, kinds, what = ACTIONS[key]
        item = self.state["item"]
        kind = item["kind"] if item else None
        if kind not in kinds:
            self._say(f"{key} does not apply to {_kind_name(kind)}.", error=True)
            return
        if what in MOVES:
            self._send(what)
            return
        assert item is not None  # only previous acts with no item
        self._act_on_flag(what, item)

    def undo_fix(self):
        """Put back what Apply fix or Reject did on the current flag."""
        if self.zone is None or self.state is None:
            return
        item = self.state["item"]
        if item is None:
            self._say(
                f"Undo fix does not apply to {_kind_name(None)}.",
                error=True,
            )
            return
        self._act_on_flag("undo_fix", item)

    def history(self, op: str):
        """Undo the panel's last write, or redo the last one undone."""
        if self.zone is None or self.state is None:
            return
        name = self.state.get(op)
        if name is None:
            self._say(f"Nothing to {op}.")
            return
        if self._send(op, writes=True):
            self._say(f"{'Undid' if op == 'undo' else 'Redid'} {name}.", done=True)

    def _act_on_flag(self, op: str, item: dict) -> bool:
        """Send flag action ``op`` on ``item``. Mark reviewed toggles it."""
        args = {"reviewed": not item["reviewed"]} if op == "mark_reviewed" else {}
        return self._send(op, writes=True, fid=item["fid"], **args)

    def _jump(self, index: int):
        """Go to the flag picked in the flag list."""
        if self.zone is None or not 0 <= index < len(self._entries):
            return
        self._send("select_flag", fid=self._entries[index][0])

    def _request(self, op: str, writes: bool = False, **args) -> dict | None:
        """Send one request to the review service; return the answer or None
        when refused or failed. A write saves open edits first and reloads
        the zone's layers after."""
        if self.zone is None:
            return None
        if writes:
            if not self.annotator:
                self._say(
                    "Your computer account has no full name, and QGIS records "
                    "it as the annotator. Set the account's full name in your "
                    "operating system and restart QGIS.",
                    error=True,
                )
                return None
            args["annotator"] = self.annotator
        labels = self._labels if writes else None
        selected_labels = labels.selectedFeatureIds() if labels is not None else []
        try:
            if writes:
                self.zone.save_hand_edits()
            answer = self.client.ask(
                op,
                self.zone.gpkg,
                filter=self._filter(),
                chip_order=self.chip_order.currentData(),
                active_fid=self.state.get("active_fid") if self.state else None,
                **args,
            )
        except (HandEditsNotSaved, ServiceError) as exc:
            self._say(str(exc), error=True)
            return None
        finally:
            if writes:
                with self._ignoring_flag_selection():
                    self.zone.reload()
                    if labels is not None and selected_labels:
                        request = QgsFeatureRequest().setFilterFids(selected_labels)
                        labels.selectByIds(
                            [f.id() for f in labels.getFeatures(request)]
                        )
        if not answer["ok"]:
            self._say(answer["error"], error=True)
            return None
        return answer

    def _send(
        self,
        op: str,
        writes: bool = False,
        zoom: bool = True,
        focus: bool = True,
        **args,
    ) -> bool:
        """Send one queue request and show the state it answers with, zooming
        to the current flag unless ``zoom`` is False."""
        answer = self._request(op, writes=writes, **args)
        if answer is None:
            return False
        self.state = answer["state"]
        self._render()
        deleted = answer.get("deleted")
        deleted = (
            f"Deleted label rows {', '.join(map(str, deleted))}." if deleted else ""
        )
        if answer.get("moved") is False:
            self._say(
                "That is the list's first flag."
                if op == "previous_flag"
                else "That is the list's last flag."
            )
        elif op in DONE:
            done = DONE[op] if args.get("reviewed", True) else "marked unreviewed"
            self._say(f"#{args['fid']}: {done}. {deleted}".strip(), done=True)
        elif deleted:
            self._say(deleted, done=True)
        elif answer.get("copied"):
            copied = answer["copied"]
            noun = "road" if len(copied) == 1 else "roads"
            rows = "row" if len(copied) == 1 else "rows"
            self._say(
                f"Copied {len(copied)} reference {noun} into labels ({rows} {_ids(copied)}).",
                done=True,
            )
        elif op in (*MOVES, "select_flag", "select_found_flag") and (
            item := answer["state"]["item"]
        ):
            place = self.position_label.text().rstrip(".")
            self._say(f"{place}: #{item['fid']} {item['type']}.")
        else:
            self._say("")
        self._show(zoom, focus)
        return True

    def _filter(self) -> dict:
        chosen = {
            field: box.currentData()
            for field, box in self.filters.items()
            if box.currentData() is not None
        }
        return chosen | (
            {"hide_reviewed": True} if self.hide_reviewed.isChecked() else {}
        )

    def _show(self, zoom: bool = True, focus: bool = True):
        if not self.isVisible():
            return
        if self.zone is not None and self.state is not None:
            self._show_flag(self.zone, self.state, zoom)
            self.zone.show_chip(self.canvas, self.state.get("chip"), zoom=False)
        if focus:
            self.body.setFocus()

    def _show_flag(self, zone: Zone, state: dict, zoom: bool):
        item = state["item"]
        fid = item["fid"] if item is not None else None
        roads = state["roads"] if fid != self._shown_flag else None
        with self._ignoring_flag_selection():
            zone.show(self.canvas, item, zoom, roads=roads)
        self._shown_flag = fid
        fix = state.get("fix")
        zone.highlight_fix(self.canvas, fix["labels"] if fix else [])

    def _render(self):
        state = self.state
        item = state["item"] if state else None
        self.annotator_label.setText(
            f"Annotator: {self.annotator or '(no account full name)'}"
        )
        kind = item["kind"] if item else None
        for key, (_, kinds, _) in ACTIONS.items():
            self.buttons[key].setEnabled(state is not None and kind in kinds)
        self.buttons["V"].setText(
            "Unmark reviewed (V)"
            if item and item.get("reviewed")
            else "Mark reviewed (V)"
        )
        self.undo_fix_button.setEnabled(
            bool(item and (item.get("fix_applied") or item.get("rejected")))
        )
        for button, op, key in (
            (self.undo_button, "undo", "Z"),
            (self.redo_button, "redo", "Shift+Z"),
        ):
            name = state.get(op) if state else None
            button.setText(
                f"{op.capitalize()}: {name}" if name else f"{op.capitalize()} ({key})"
            )
            button.setToolTip(f"{op.capitalize()} the panel's last write ({key})")
            button.setEnabled(name is not None)
        self._render_chip()
        self._render_jump(state)
        for key, button in self.road_buttons.items():
            button.setEnabled(
                self.zone is not None
                and (key != "O" or self.zone.project.mapLayer(REFERENCE) is not None)
                and (
                    key not in MAP_TOOL_KEYS
                    or key in self.tools
                    or (key == "L" and self.iface is not None)
                )
            )
        if item is not None:
            for box in (self.delete_reason, self.add_reason):
                if (index := box.findData(item.get("type"))) >= 0:
                    box.setCurrentIndex(index)
        fix = state.get("fix") if state else None
        self.fix_label.setText(f"<i>Fix:</i> {fix['text']}" if fix else "")
        if state is None:
            for label in (self.item_label, self.position_label, self.progress_label):
                label.setText("")
            self.hidden_label.setText("")
            return
        self.item_label.setText(_describe(item))
        if item is None:
            position = f"Every one of the {state['length']} flags listed is reviewed."
        elif state["index"] < state["length"]:
            position = f"Flag {state['index'] + 1} of {state['length']}"
        else:
            position = "Outside the filtered list."
        self.position_label.setText(position)
        p = state["progress"]
        self.progress_label.setText(
            f"{p['chips_reviewed']}/{p['chips_total']} chips reviewed, "
            f"{p['remaining']} remaining "
            f"(flags {p['flags_reviewed']}/{p['flags_total']} reviewed)."
        )
        hidden = ", ".join(state["hidden"])
        self.hidden_label.setText(f"Hidden detectors: {hidden}" if hidden else "")
        types = self.filters["flag_type"]
        if types.count() == 1:
            types.blockSignals(True)
            for value in state["choices"]["flag_type"]:
                types.addItem(value, value)
            types.blockSignals(False)

    def _render_jump(self, state: dict | None):
        """Show the flag list, on the current flag, with reviewed flags ticked
        and greyed. Rewrites only the entries that changed, as most answers
        change one or none."""
        entries = state["items"] if state else []
        self.jump.blockSignals(True)
        if [e[0] for e in entries] != [e[0] for e in self._entries]:
            self.jump.clear()
            self.jump.addItems([_entry_text(n, e) for n, e in enumerate(entries)])
            changed = range(len(entries))
        else:
            changed = [
                n
                for n, (new, old) in enumerate(zip(entries, self._entries))
                if new != old
            ]
        for n in changed:
            self.jump.setItemText(n, _entry_text(n, entries[n]))
            self.jump.setItemData(
                n,
                REVIEWED_COLOUR if entries[n][3] else None,
                Qt.ItemDataRole.ForegroundRole,
            )
        self._entries = entries
        self.jump.setEnabled(bool(entries))
        index = state["index"] if state else len(entries)
        self.jump.setCurrentIndex(index if index < len(entries) else -1)
        self.jump.blockSignals(False)

    def _say(self, text: str, error: bool = False, done: bool = False):
        """Show ``text`` in the status bar: red for a failure, green for a
        completed change, neutral otherwise."""
        if error:
            self.show_error(text)
        elif done:
            self.show_success(text)
        elif text:
            self.show_info(text)
        else:
            self.status.clear()

    def find_typed(self):
        """Go to the label, raw label or flag typed in the search box."""
        pairs = parse_fids(self.search.text())
        if not pairs:
            self._say("Type label 123, raw 55 or flag 12.", error=True)
            return
        self.find(*pairs[0])

    def load_fid_list(self):
        """Read the pasted fids into a list and go to the first."""
        self.fid_list, self.fid_at = parse_fids(self.paste.toPlainText()), 0
        self._render_fid_list()
        if not self.fid_list:
            self._say("The pasted text names no label, raw label or flag.", error=True)
            return
        self._go_fid(0)

    def clear_fid_list(self):
        self.paste.clear()
        self.fid_list, self.fid_at = [], 0
        self._render_fid_list()

    def _go_fid(self, at: int):
        """Go to the pasted list's entry ``at``."""
        if not 0 <= at < len(self.fid_list):
            return
        self.fid_at = at
        self._render_fid_list()
        self.find(*self.fid_list[at])

    def _render_fid_list(self):
        n = len(self.fid_list)
        kind, fid = self.fid_list[self.fid_at] if n else (None, None)
        self.fid_place.setText(f"{self.fid_at + 1} of {n}: {kind} {fid}" if n else "")
        self.list_buttons["previous"].setEnabled(self.fid_at > 0)
        self.list_buttons["next"].setEnabled(self.fid_at < n - 1)
        self.clear_list.setEnabled(n > 0)

    def find(self, kind: str, fid: int) -> bool:
        """Zoom to and select the ``kind`` (label, raw or flag) numbered
        ``fid``, or say it is not in the zone and leave the map. A flag
        found also becomes the selected flag."""
        if self.zone is None:
            return False
        if kind == "flag":
            return self._send("select_found_flag", fid=fid)
        try:
            answer = self.client.ask("find", self.zone.gpkg, kind=kind, fid=fid)
        except ServiceError as exc:
            self._say(str(exc), error=True)
            return False
        if not answer["ok"]:
            self._say(answer["error"], error=True)
            return False
        found = answer["found"]
        with self._ignoring_flag_selection():
            self.zone.show_found(self.canvas, kind, found["feature"], found["extent"])
        feature = "raw label" if kind == "raw" else kind
        self.show_info(f"Selected {feature} {fid}.")
        return True


def _status_bar_of(parent, iface):
    """The QGIS status bar when running inside QGIS, or the main window's
    status bar in headless tests, or None."""
    if iface is not None and hasattr(iface, "statusBarIface"):
        bar = iface.statusBarIface()
        if bar is not None:
            return bar
    if isinstance(parent, QMainWindow):
        return parent.statusBar()
    return None


def _section(layout: QVBoxLayout, title: str, kind=QVBoxLayout):
    """Add a titled section to ``layout`` and return the section's own layout."""
    box = QGroupBox(title)
    layout.addWidget(box)
    return kind(box)


def _takes_text(widget) -> bool:
    """Whether ``widget`` is a text field, where keys are typed, not run."""
    return isinstance(
        widget, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)
    ) or (isinstance(widget, QComboBox) and widget.isEditable())


def _key_name(event) -> str:
    """The key pressed as the panel names it: "Z", "Shift+Z", ",", "[". Ctrl,
    Alt or Meta makes it a name no panel key has, so QGIS keeps those."""
    modifiers = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    if modifiers & ~Qt.KeyboardModifier.ShiftModifier:
        return ""
    text = event.text().upper()
    if not text.strip():
        return ""
    shifted = bool(modifiers & Qt.KeyboardModifier.ShiftModifier) and text.isalpha()
    return f"Shift+{text}" if shifted else text


# What each right-click action did, for the message line after it.
DONE = {
    "apply_fix": "fix applied, marked reviewed",
    "reject": "rejected, marked reviewed",
    "mark_reviewed": "marked reviewed",
    "undo_fix": "fix undone",
}


def _kind_name(kind: str | None) -> str:
    return {"proposal": "a proposal", "flag": "a flag"}.get(
        kind or "", "an empty queue"
    )


def _describe(item: dict | None) -> str:
    if item is None:
        return "Nothing left in this queue."
    what = "Proposal" if item["kind"] == "proposal" else "Flag"
    status = "reviewed" if item["reviewed"] else "not reviewed"
    if item["fix_applied"]:
        status += ", fix applied"
    elif item["rejected"]:
        status += ", rejected"
    return (
        f"<b>{what}: {item['type']}</b> from {item['detector']} ({item['source']}), "
        f"flag {item['fid']}, {status}"
    )


def _entry_text(n: int, entry: list) -> str:
    """A flag list entry, numbered as the panel counts flags, with its chip
    and a tick once reviewed: "3. #12 stub, chip 7 ✓"."""
    _, name, _, reviewed, chip = entry
    text = f"{n + 1}. {name}" + (f", chip {chip}" if chip is not None else "")
    return text + (f" {REVIEWED_MARK}" if reviewed else "")


def _ids(fids) -> str:
    return ", ".join(map(str, fids))
