"""The docked review queue panel: one key per action, over the review
service. It holds no review logic: every key sends one request and the panel
shows the state that comes back. Its road tools edit the labels layer in
QGIS's edit buffer (see ``roads``)."""

from collections import Counter
from contextlib import contextmanager

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsFeatureRequest,
    QgsSettings,
    QgsTolerance,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QEvent, QPoint, Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (
    QAbstractSpinBox,
    QAction,
    QApplication,
    QBoxLayout,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDockWidget,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from . import docks, hints, roads
from .client import ReviewClient, ServiceError
from .graph import GRAPH_PREVIEW, ROAD_WRITES, GraphPreview
from .search import parse as parse_fids
from .status import (
    FOCUS_IN,
    FOCUS_OUT,
    FOCUS_TYPING,
    ReviewStatusBar,
)
from .zone import (
    FINAL_PREVIEW_THEME,
    FLAG_LAYERS,
    LABEL_BASES,
    LABELS,
    REFERENCE,
    REFERENCE_LAYERS,
    REVIEW_THEMES,
    ROAD_CATEGORIES_THEME,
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

# View key -> the review view or preview it opens.
VIEW_KEYS = {
    str(n + 1): theme
    for n, theme in enumerate(
        (*REVIEW_THEMES, FINAL_PREVIEW_THEME, GRAPH_PREVIEW, ROAD_CATEGORIES_THEME)
    )
}

# Category key -> the scale it reclassifies the picked roads to.
CATEGORY_KEYS = {"Shift+1": "large", "Shift+2": "medium", "Shift+3": "small"}
# What Shift and a digit type on common keyboard layouts, so Shift+1 works
# whatever the layout sends.
SHIFTED_DIGITS = {"!": "1", "@": "2", '"': "2", "#": "3", "\u00a3": "3"}
# Shown once a session per zone version when the chip sweep starts before
# the category pass is done.
CATEGORIES_WARNING = (
    "Warning: the category pass of this road label base is not done. Check "
    "categories first: Road categories (6), Shift+1, 2 or 3 on each wrong "
    "road, then Categories done."
)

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
    "B": "Replace area",
}
MAP_TOOL_KEYS = ("C", "P", "L", "B")
# Road tools that need the Reference roads layer.
REFERENCE_KEYS = ("O", "B")
# Road tool key -> (row, column, columns spanned) in the panel's grid.
ROAD_GRID = {
    "C": (0, 0, 1),
    "P": (0, 1, 1),
    "K": (1, 0, 1),
    "D": (1, 1, 1),
    "L": (2, 0, 2),
    "O": (3, 0, 2),
    "B": (4, 0, 2),
}


# What the status bar says when a road map tool is armed.
TOOL_PROMPTS = {
    "C": "Click a road to cut it there.",
    "P": "Click a road piece to pick it.",
    "B": (
        "Drag a box on the map: label roads touching it are replaced with the "
        "Reference roads touching it or running along them. A click does nothing."
    ),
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

# The annotator's own QGIS setting for whether Apply fix, Reject, Mark
# reviewed and Undo fix go to the next flag (on, the default) or stay.
NEXT_FLAG_SETTING = "rosa_review_queue/next_flag_after_action"

# How the flag list marks a reviewed flag: a tick and greyed text.
REVIEWED_MARK = "\u2713"
REVIEWED_COLOUR = QColor("#9e9e9e")


# Clickable help text shown in each section's popover.
SECTION_HELP = {
    "Zone": (
        "Shows the open zone, your annotator name, and the active road label "
        "base (CDNGI or Overture). Switching the road label base saves open "
        "edits in the current version and switches every zone layer to the "
        "other version without losing work in either."
    ),
    "Chips": (
        "Steps through each kept tile's 16 chips with [ and ] in the chosen "
        "chip order. Marking a chip reviewed (H) marks every unreviewed flag "
        "in that chip reviewed and rejects every pending proposal in that "
        "chip. Pressing H again unmarks only the chip; press Z straight after "
        "to undo the whole chip review. A chip is named like a square on a "
        "chess board: K17 is column K from the west, row 17 from the north, "
        "counted over the zone's whole tile grid."
    ),
    "Flags": (
        "Filters the flag list by scope (whole zone or current chip), flag "
        "type, and reviewed state. Step through listed flags with , and ., or "
        "pick or type a #number or flag type in the list to jump directly. "
        "Clear Go to next flag after an action to stay on a flag after Apply "
        "fix, Reject, Mark reviewed or Undo fix. "
        "Reload queue refreshes the list after external changes to the zone."
    ),
    "Selected flag": (
        "Shows the current flag's details and what Apply fix (A) changes on "
        "the map, highlighted in cyan. Apply fix (A) accepts a proposal or "
        "deletes the flag's named roads, Reject (X) removes a proposal, Mark "
        "reviewed (V) toggles reviewed without changing roads, and Undo fix "
        "puts back a flag's earlier fix or rejection. Select flags starts "
        "QGIS's Select tool on the current flag's layer, so a drag on the map "
        "selects flags and not roads. Apply fix to selected "
        "shows what fixing every flag of one type selected on the map changes, "
        "with the roads in cyan. Confirm to write it, and Z undoes it all."
    ),
    "Selected roads": (
        "Shows details for the roads currently selected on Labels and edits "
        "them in QGIS's edit buffer (saved before your next panel action; "
        "Ctrl+Z undoes hand edits). Cut (C) splits a road, Pick (P) selects a "
        "piece, Delete (D) and Keep (K) set its status with the chosen "
        "reason, Draw (L) starts Add Line Feature, and Copy (O) copies "
        "selected Reference roads into Labels. Replace area (B) takes a box "
        "you drag on the map: label roads touching it are deleted and "
        "Reference roads touching it or running along a deleted road are "
        "copied in, all as replaced; Z undoes the whole box."
    ),
    "Categories": (
        "The category pass, done before the chip sweep. Road categories (6) "
        "draws large and medium roads bold and small roads faded. Pick or "
        "select roads on Labels and press Shift+1, Shift+2 or Shift+3 to make "
        "them the road label base's large, medium or small class; scale_class "
        "and buffer follow. A kept road becomes modified, reclassified. Press "
        "Categories done when the pass is finished. Each road label base keeps "
        "its own."
    ),
    "Search": (
        "Jump to a feature by typing label 123, raw 55, flag 12 or a chip "
        "name such as K17 (a bare number searches Labels) and pressing Enter. "
        "Paste lines from a "
        "migrate-zones or check-zones report to step through every named "
        "feature with Previous and Next."
    ),
    "View": (
        "Keys 1 to 3 switch imagery. Roads and Flags control the review "
        "overlays, and Show selection highlight controls how selected "
        "features are drawn. Final preview (4) draws saved roads at training "
        "mask width. Graph preview (5) shows the training road graph for the "
        "current chip's parent tile. Road categories (6) draws the labels by "
        "category. Your review overlays return when you leave a preview."
    ),
    "Snapping": (
        "Toggles QGIS's project snapping on or off while keeping the "
        "project's per-layer snapping settings. Follows changes made with "
        "QGIS's own snapping toolbar or the S key."
    ),
    "Undo": (
        "Undo (Z) and Redo (Shift+Z) take back or replay the panel's writes "
        "through the review service during this session. Hand edits in QGIS's "
        "edit buffer still use Ctrl+Z."
    ),
    "Layout": (
        "Tabs places this panel as a full-height tab in the right dock area. "
        "Split docks the Labels attribute table below the panel, filtered to "
        "the currently selected roads. Your choice is saved in QGIS settings."
    ),
}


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
        # The map tool in use when B armed the box tool, put back after a box.
        self._tool_before_box = None
        self._flag_watchers: list = []
        self._syncing_selection = 0
        # The flags the open bulk fix confirmation is about: flag type -> fids.
        self._bulk_flags: dict[str, list[int]] = {}
        self._layer_tree_root = None
        self._syncing_overlays = 0
        self._saving_hand_edits = 0
        self.zone: Zone | None = None
        self.state: dict | None = None
        self._graph = GraphPreview(canvas, client, self._say)

        # The panel's sections, top to bottom.
        body = QWidget()
        body.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QVBoxLayout(body)
        self.body = body
        self.sections: dict[str, QFrame] = {}
        self.help_buttons: dict[str, QToolButton] = {}
        self.help_popover = HelpPopover(self)

        # Zone header: the zone, the annotator, and the source the zone's raw
        # labels come from. Switching it moves the project and the queue to
        # the other version of the zone; the work in each version stays where
        # it is.
        zone_box = self._section(layout, "Zone")
        zone_form, self.zone_details = _detail_rows(
            zone_box,
            (("zone", "Zone"), ("annotator", "Annotator")),
            identifiers=("zone",),
        )
        self.zone_label = self.zone_details["zone"]
        self.annotator_label = self.zone_details["annotator"]
        self.label_base = SafeComboBox()
        for label_base in LABEL_BASES:
            self.label_base.addItem(LABEL_BASE_NAMES[label_base], label_base)
        self.label_base.activated.connect(self._switch_label_base)
        zone_form.addRow("Road label base", self.label_base)

        # Categories: the category pass, before the chip sweep.
        category_box = self._section(layout, "Categories")
        category_buttons = QHBoxLayout()
        self.category_buttons = {}
        for key, scale in CATEGORY_KEYS.items():
            button = QPushButton(f"{scale.capitalize()} ({key})")
            button.clicked.connect(lambda _=False, s=scale: self.reclassify(s))
            category_buttons.addWidget(button)
            self.category_buttons[scale] = button
        category_box.addLayout(category_buttons)
        self.categories_done_button = QPushButton("Categories done")
        self.categories_done_button.clicked.connect(
            lambda _=False: self.toggle_categories_done()
        )
        category_box.addWidget(self.categories_done_button)
        # The zone versions the chip sweep has warned about this session.
        self._categories_warned: set[str] = set()

        # Chips: step through every kept tile's 16 chips and mark them reviewed.
        chip_box = self._section(layout, "Chips")
        _, self.chip_details = _detail_rows(
            chip_box,
            (("tile", "Tile"), ("chip", "Chip"), ("status", "Status")),
            identifiers=("tile",),
        )
        self.progress_label = _callout(chip_box, "Progress")
        chip_buttons = QGridLayout()
        self.chip_buttons = {}
        chip_grid = {"[": (0, 0, 1), "]": (0, 1, 1), "H": (1, 0, 2)}
        for key, text in CHIP_KEYS.items():
            button = QPushButton(f"{text} ({key})")
            button.clicked.connect(lambda _=False, k=key: self.chip_key(k))
            row, column, span = chip_grid[key]
            chip_buttons.addWidget(button, row, column, 1, span)
            self.chip_buttons[key] = button
        chip_box.addLayout(chip_buttons)
        # The order [ and ] follow across the zone's chips.
        self.chip_order = SafeComboBox()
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
        list_box = self._section(layout, "Flags")
        filters = QFormLayout()
        self.filters = {}
        for field, (label, every) in FILTER_LABELS.items():
            box = SafeComboBox()
            box.addItem(every, None)
            box.currentIndexChanged.connect(lambda _: self.refresh())
            filters.addRow(label, box)
            self.filters[field] = box
        self.filters["scope"].addItem(SCOPE_NAMES["chip"], "chip")
        self.hide_reviewed = QCheckBox("Hide reviewed")
        self.hide_reviewed.toggled.connect(lambda _: self.refresh())
        filters.addRow("", self.hide_reviewed)
        self.next_flag_after_action = QCheckBox("Go to next flag after an action")
        self.next_flag_after_action.setChecked(
            QgsSettings().value(NEXT_FLAG_SETTING, True, type=bool)
        )
        self.next_flag_after_action.toggled.connect(
            lambda on: QgsSettings().setValue(NEXT_FLAG_SETTING, on)
        )
        filters.addRow("", self.next_flag_after_action)
        list_box.addLayout(filters)
        self.hidden_label = QLabel()
        self.hidden_label.setWordWrap(True)
        list_box.addWidget(self.hidden_label)
        # Jump to any flag of the list: pick it, or type part of its name
        # ("#12", "stub") and pick a match.
        self.jump = SafeComboBox()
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
        _, flag_list_rows = _detail_rows(list_box, (("position", "Position"),))
        self.position_label = flag_list_rows["position"]
        self.buttons = {}
        list_box.addLayout(self._action_buttons(MOVES))
        self.reload_button = QPushButton("Reload queue")
        self.reload_button.clicked.connect(lambda: self.refresh(announce=True))
        list_box.addWidget(self.reload_button)

        # Selected flag: the current item, its fix, and its actions.
        flag_box = self._section(layout, "Selected flag")
        _, self.flag_details = _detail_rows(
            flag_box,
            (
                ("flag", "Flag"),
                ("type", "Type"),
                ("status", "Status"),
                ("detector", "Detector"),
                ("chip", "Chip"),
            ),
        )
        # What Apply fix on the current flag does to the labels, so the
        # annotator checks the fix, highlighted on the map, before pressing A.
        self.fix_label = _callout(flag_box, "Proposed fix")
        flag_actions = self._action_buttons(
            tuple(what for _, _, what in ACTIONS.values() if what not in MOVES)
        )
        self.undo_fix_button = QPushButton("Undo fix")
        self.undo_fix_button.clicked.connect(lambda _=False: self.undo_fix())
        flag_actions.addWidget(self.undo_fix_button, 1, 1)
        self.select_flags_button = QPushButton("Select flags")
        self.select_flags_button.clicked.connect(lambda _=False: self.select_flags())
        flag_actions.addWidget(self.select_flags_button, 2, 0, 1, 2)
        flag_box.addLayout(flag_actions)
        # Acts on the flags selected on the map, not on the current flag. No
        # key, so one keypress never changes many roads.
        self.bulk_fix_button = QPushButton()
        self.bulk_fix_button.clicked.connect(lambda _=False: self.bulk_apply_fix())
        flag_box.addWidget(self.bulk_fix_button)
        self._build_bulk_confirmation(flag_box)

        # Selected roads: details of selected Labels rows, plus road tools.
        road_box = self._section(layout, "Selected roads")
        _, self.road_details = _detail_rows(
            road_box,
            (
                ("selected", "Selected"),
                ("status", "Status"),
                ("reason", "Reason"),
                ("road_class", "Class"),
            ),
        )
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
        self.delete_reason = SafeComboBox()
        self.add_reason = SafeComboBox()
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
                "B": roads.BoxTool(canvas, self._replace_box),
            }
            canvas.mapToolSet.connect(self._tool_changed)
            canvas.contextMenuAboutToShow.connect(self._populate_context_menu)

        # Search: go to one label, raw label or flag by its number, or a chip
        # by its name, or step
        # through a pasted list of them, such as a report's (see ``search``).
        search_box = self._section(layout, "Search")
        self.search = QLineEdit()
        self.search.setPlaceholderText("label 123, raw 55, flag 12 or K17, then Enter")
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
        self.fid_list: list[tuple[str, int | str]] = []
        self.fid_at = 0

        # View modes: the zone project's map themes. The view stays as the
        # annotator leaves it; moving between flags never changes it.
        view_box = self._section(layout, "View")
        views = QGridLayout()
        self.view_buttons = {}
        for n, (key, theme) in enumerate(VIEW_KEYS.items()):
            button = QPushButton(f"{theme} ({key})")
            button.clicked.connect(lambda _=False, t=theme: self.view(t))
            views.addWidget(button, n // 2, n % 2)
            self.view_buttons[theme] = button
        view_box.addLayout(views)
        overlays = QHBoxLayout()
        self.roads_toggle = QCheckBox("Roads")
        self.roads_toggle.toggled.connect(self._toggle_roads)
        self.flags_toggle = QCheckBox("Flags")
        self.flags_toggle.toggled.connect(self._toggle_flags)
        overlays.addWidget(self.roads_toggle)
        overlays.addWidget(self.flags_toggle)
        overlays.addStretch()
        view_box.addLayout(overlays)
        self.show_selection_highlight = QCheckBox("Show selection highlight")
        self.show_selection_highlight.setChecked(True)
        self.show_selection_highlight.toggled.connect(self._set_selection_highlight)
        view_box.addWidget(self.show_selection_highlight)
        self._prior_draw_selection: bool | None = None

        # Snapping: the project's own snapping switch, which QGIS's Snapping
        # toolbar also turns on and off.
        snapping_box = self._section(layout, "Snapping")
        self.snapping = QPushButton("Snapping")
        self.snapping.setCheckable(True)
        self.snapping.toggled.connect(self._set_snapping)
        snapping_box.addWidget(self.snapping)
        self._snapping_project = None

        # Undo and redo: the review service's history of the panel's writes.
        # Ctrl+Z stays QGIS's undo of hand edits.
        undo_box = self._section(layout, "Undo", QHBoxLayout)
        self.undo_button = QPushButton()
        self.redo_button = QPushButton()
        for button, op in ((self.undo_button, "undo"), (self.redo_button, "redo")):
            button.clicked.connect(lambda _=False, o=op: self.history(o))
            undo_box.addWidget(button)

        # Layout: the panel as one tab of the right dock area, or above a
        # docked Labels attribute table.
        layout_box = self._section(layout, "Layout", QHBoxLayout)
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
        self.scroll_area = scroll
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
            *((self.category_buttons[s], hint) for s, hint in hints.CATEGORIES.items()),
            (self.categories_done_button, hints.CATEGORIES_DONE),
            *((self.layout_buttons[m], hint) for m, hint in hints.LAYOUTS.items()),
            *((self.list_buttons[n], hint) for n, hint in hints.LIST_STEPS.items()),
            *(
                (self.view_buttons[theme], hints.view(theme, key))
                for key, theme in VIEW_KEYS.items()
                if theme not in (GRAPH_PREVIEW, ROAD_CATEGORIES_THEME)
            ),
            (self.view_buttons[GRAPH_PREVIEW], hints.GRAPH_PREVIEW),
            (self.view_buttons[ROAD_CATEGORIES_THEME], hints.ROAD_CATEGORIES),
            (self.reload_button, hints.RELOAD),
            (self.undo_fix_button, hints.UNDO_FIX),
            (self.select_flags_button, hints.SELECT_FLAGS),
            (self.bulk_fix_button, hints.BULK_FIX),
            (self.snapping, hints.SNAPPING),
            (self.load_list, hints.LOAD_LIST),
            (self.clear_list, hints.CLEAR_LIST),
            (self.roads_toggle, hints.ROADS_OVERLAY),
            (self.flags_toggle, hints.FLAGS_OVERLAY),
            (self.show_selection_highlight, hints.SELECTION_HIGHLIGHT),
            (self.next_flag_after_action, hints.NEXT_FLAG_AFTER_ACTION),
            *(
                (button, f"Open help for {section}.")
                for section, button in self.help_buttons.items()
            ),
        ]
        for button, hint in explained:
            button.setToolTip(hint)
        # Undo and redo name the write they undo in their tooltip as it changes.
        for button in (*(b for b, _ in explained), self.undo_button, self.redo_button):
            self.register_hover(button, button.toolTip)

    def _section(
        self,
        layout: QVBoxLayout,
        title: str,
        kind: type[QVBoxLayout | QHBoxLayout] = QVBoxLayout,
    ) -> QBoxLayout:
        """Add a titled section with a ? help button to ``layout`` and return
        the section's own layout."""
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.StyledPanel)
        outer = QVBoxLayout(frame)
        header = QHBoxLayout()
        heading = QLabel(title)
        font = heading.font()
        font.setBold(True)
        heading.setFont(font)
        header.addWidget(heading, 1)
        help_button = QToolButton()
        help_button.setText("?")
        help_button.setAutoRaise(True)
        help_button.setToolTip(f"What {title} does")
        help_button.clicked.connect(
            lambda _=False, b=help_button: self._toggle_help(title, b)
        )
        header.addWidget(help_button)
        outer.addLayout(header)
        content = kind()
        outer.addLayout(content)
        layout.addWidget(frame)
        self.sections[title] = frame
        self.help_buttons[title] = help_button
        return content

    def _toggle_help(self, title: str, anchor: QWidget):
        """Show the help popover for ``title``, or hide it when toggled again."""
        if self.help_popover.isVisible() and self.help_popover.section == title:
            self.help_popover.hide()
        else:
            self.help_popover.show_for(title, anchor)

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
        if key in CATEGORY_KEYS:
            return lambda: self.reclassify(CATEGORY_KEYS[key])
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

    @contextmanager
    def _ignoring_overlay_sync(self):
        """Suppress layer-tree sync while the plugin updates overlay visibility."""
        self._syncing_overlays += 1
        try:
            yield
        finally:
            self._syncing_overlays -= 1

    def _watch_layer_tree(self, zone: Zone | None):
        """Keep the Roads and Flags toggles and cyan fix highlight in sync with
        manual visibility changes in QGIS's Layers panel."""
        root = zone.project.layerTreeRoot() if zone else None
        if self._layer_tree_root is not None and self._layer_tree_root is not root:
            try:
                self._layer_tree_root.visibilityChanged.disconnect(
                    self._layer_visibility_changed
                )
            except (TypeError, RuntimeError):
                pass
            self._layer_tree_root = None
        if root is not None and self._layer_tree_root is None:
            root.visibilityChanged.connect(self._layer_visibility_changed)
            self._layer_tree_root = root

    def _layer_visibility_changed(self, *_):
        if self._syncing_overlays or self.zone is None:
            return
        self.zone.sync_review_overlays_from_tree()
        self._render_overlays()

    def _render_overlays(self):
        in_review = self.zone is not None and self.zone.active_preview is None
        roads_on = self.zone.review_roads_on() if self.zone else False
        flags_on = self.zone.review_flags_on() if self.zone else False
        for toggle, checked in (
            (self.roads_toggle, roads_on),
            (self.flags_toggle, flags_on),
        ):
            toggle.blockSignals(True)
            toggle.setChecked(checked)
            toggle.setEnabled(in_review)
            toggle.blockSignals(False)

    def _toggle_roads(self, checked: bool):
        if self.zone is None:
            return
        with self._ignoring_overlay_sync():
            self.zone.set_roads_visible(checked)
        self._render_overlays()
        if self.canvas is not None:
            self.canvas.refresh()
        self.show_info(f"Roads are {'visible' if checked else 'hidden'}.")

    def _toggle_flags(self, checked: bool):
        if self.zone is None:
            return
        with self._ignoring_overlay_sync():
            self.zone.set_flags_visible(checked)
        self._render_overlays()
        if self.canvas is not None:
            self.canvas.refresh()
        self.show_info(f"Flags are {'visible' if checked else 'hidden'}.")

    def enter_preview(self, name: str, activate, cleanup=None) -> bool:
        """Activate preview ``name`` using ``activate()``, preserving review
        overlay settings until a review view is chosen again."""
        if self.zone is None:
            return False
        with self._ignoring_overlay_sync():
            entered = self.zone.enter_preview(name, activate, cleanup=cleanup)
        if not entered:
            return False
        self._render_overlays()
        if self.canvas is not None:
            self.canvas.refresh()
        return True

    def view(self, theme: str):
        """Show a review map theme or a preview."""
        if theme == GRAPH_PREVIEW:
            chip = self.state.get("chip") if self.state else None
            self._graph.activate(self.zone, chip, self.enter_preview)
            return
        if self.zone is None:
            return
        with self._ignoring_overlay_sync():
            applied = self.zone.apply_theme(theme, self.canvas)
        if not applied:
            self._say(
                f"This project has no {theme} map theme. Migrate the zone, "
                "or rewrite its project with rewrite-qgis-project.",
                error=True,
            )
            return
        self._render_overlays()
        if self.canvas is not None:
            self.canvas.refresh()
        self.show_info(f"Showing {theme}.")

    def _set_selection_highlight(self, show: bool):
        """Show or hide selection styling on the canvas while keeping QGIS
        selections, attribute tables and editing tools intact."""
        if self.zone is None:
            return
        self._apply_draw_selection(show)
        self.show_info(f"Selection highlights are {'visible' if show else 'hidden'}.")

    def _reset_selection_highlight(self, zone: Zone | None):
        """Start each newly opened zone with selection highlights on,
        remembering the canvas's prior setting once and restoring it when
        leaving ROSA review. A road label base switch keeps the setting."""
        if zone is None:
            self._restore_selection_highlight()
            self.show_selection_highlight.blockSignals(True)
            self.show_selection_highlight.setChecked(True)
            self.show_selection_highlight.setEnabled(False)
            self.show_selection_highlight.blockSignals(False)
            return
        if self._prior_draw_selection is None and self.canvas is not None:
            self._prior_draw_selection = self.canvas.mapSettings().testFlag(
                Qgis.MapSettingsFlag.DrawSelection
            )
        self.show_selection_highlight.blockSignals(True)
        self.show_selection_highlight.setChecked(True)
        self.show_selection_highlight.setEnabled(self.canvas is not None)
        self.show_selection_highlight.blockSignals(False)
        self._apply_draw_selection(True)

    def _restore_selection_highlight(self):
        """Put back the canvas's DrawSelection flag from before ROSA review."""
        if self._prior_draw_selection is None:
            return
        prior = self._prior_draw_selection
        self._prior_draw_selection = None
        self._apply_draw_selection(prior)

    def _apply_draw_selection(self, show: bool):
        """Set QGIS's DrawSelection flag on the canvas and redraw cached layers."""
        if self.canvas is None:
            return
        try:
            flag = Qgis.MapSettingsFlag.DrawSelection
            if self.canvas.mapSettings().testFlag(flag) == show:
                return
            flags = self.canvas.mapSettings().flags()
            updated = (flags | flag) if show else (flags & ~flag)
            self.canvas.setMapSettingsFlags(updated)
            self.canvas.clearCache()
            self.canvas.refresh()
        except RuntimeError:  # canvas deleted during shutdown
            pass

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
        same_zone = (
            self.zone is not None and zone is not None and zone.root == self.zone.root
        )
        self._close_bulk_confirmation()
        if self.zone is not None:
            self.zone.clear_highlights()
            if not same_zone:
                self.zone.leave_preview()
        self.zone = zone
        self._shown_flag: int | None = None
        self._watch_labels(zone)
        self._watch_flags(zone)
        self._watch_layer_tree(zone)
        self._follow_snapping(zone)
        self._render_overlays()
        if not same_zone:
            self._reset_selection_highlight(zone)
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
            with self._ignoring_flag_selection(), self._ignoring_labels_commit():
                zone = self.zone.switch_label_base(label_base)
        except HandEditsNotSaved as exc:
            self.label_base.setCurrentIndex(
                self.label_base.findData(self.zone.label_base)
            )
            self._say(str(exc), error=True)
            self._refresh_graph()
            return
        self.client.close()
        self.bind(zone)
        if not self._graph.unavailable:
            self._say(
                f"Road label base is now {LABEL_BASE_NAMES[label_base]}.", done=True
            )

    def _populate_context_menu(self, menu: QMenu, event):
        """List every visible flag and the nearest reference road within QGIS's
        Identify radius, and the chip under the cursor, in the map canvas's
        right-click menu, whatever layer is active."""
        if (
            self.zone is None
            or self.state is None
            or self.zone.active_preview == GRAPH_PREVIEW
        ):
            return
        point, tolerance = self.zone.identify_radius(self.canvas, event.mapPoint())
        hits = self.zone.flags_at(self.canvas, point, tolerance)
        if len(hits) == 1:
            hit = hits[0]
            kind = "proposal" if hit.is_proposal else "flag"
            if menu.actions():
                menu.addSeparator()
            select_action = menu.addAction(f"Select flag #{hit.fid}")
            select_action.setProperty(hints.MENU_HINT, hints.SELECT_FLAG)
            select_action.triggered.connect(
                lambda _=False, f=hit.fid: self._send(
                    "select_found_flag", zoom=False, fid=f
                )
            )
            for key, (label, kinds, op) in ACTIONS.items():
                if op in MOVES or kind not in kinds:
                    continue
                args = {}
                if op == "mark_reviewed":
                    if hit.reviewed:
                        label = "Unmark reviewed"
                    args = {"reviewed": not hit.reviewed}
                action = menu.addAction(f"{label} ({key})")
                action.setProperty(hints.MENU_HINT, hints.ACTIONS[key])
                action.triggered.connect(
                    lambda _=False, f=hit.fid, operation=op, fields=args: (
                        self._context_act(operation, f, **fields)
                    )
                )
        elif len(hits) > 1:
            if menu.actions():
                menu.addSeparator()
            for hit in hits:
                action = menu.addAction(_context_choice_label(hit))
                action.setProperty(hints.MENU_HINT, hints.SELECT_FLAG)
                action.triggered.connect(
                    lambda _=False, f=hit.fid: self._send(
                        "select_found_flag", zoom=False, fid=f
                    )
                )
        ref = self.zone.reference_at(point, tolerance)
        if ref is not None:
            if menu.actions():
                menu.addSeparator()
            copy_action = menu.addAction("Copy this road")
            copy_action.setProperty(hints.MENU_HINT, hints.COPY_ROAD)
            copy_action.triggered.connect(
                lambda _=False, r=ref: self._copy_reference(r[0], [r[1]])
            )
        chip = self.zone.chip_at(self.canvas, point)
        if chip is not None:
            if menu.actions():
                menu.addSeparator()
            chip_action = menu.addAction(f"Go to chip {chip[1]}")
            chip_action.setProperty(hints.MENU_HINT, hints.GO_TO_CHIP)
            chip_action.triggered.connect(
                lambda _=False, f=chip[0]: self._send_chip(
                    "go_to_chip", zoom=False, fid=f
                )
            )
        if hits or ref is not None or chip is not None:
            self.status.register_menu(menu)

    def _context_act(self, op: str, fid: int, **args):
        """Run a right-click action on flag ``fid`` with ``stay`` so the panel
        stays on it and the map does not move."""
        self._send(op, writes=True, zoom=False, fid=fid, stay=True, **args)

    def _copy_reference(self, layer_id: str, fids: list[int]):
        """Copy roads ``fids`` of reference layer ``layer_id`` into labels
        through the review service, without moving the map or changing the
        current flag."""
        self._send(
            "copy_reference",
            writes=True,
            zoom=False,
            reference_fids=sorted(fids),
            layer=REFERENCE_LAYERS[layer_id],
        )

    def _copy_selected_reference(self, project):
        """Copy the roads selected on one reference layer of ``project`` (O)."""
        selected = {}
        for layer_id in REFERENCE_LAYERS:
            layer = project.mapLayer(layer_id)
            if isinstance(layer, QgsVectorLayer) and layer.selectedFeatureIds():
                selected[layer_id] = layer.selectedFeatureIds()
        if not selected:
            self._say(
                "Select one or more roads on Reference roads or Reference roads "
                "(all classes) first, then press O.",
                error=True,
            )
            return
        if len(selected) > 1:
            self._say(
                "Roads are selected on both reference layers. Select on one reference "
                "layer at a time, then press O.",
                error=True,
            )
            return
        ((layer_id, fids),) = selected.items()
        self._copy_reference(layer_id, fids)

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
            sent = self._send_chip("previous_chip", zoom=True)
        elif key == "]":
            sent = self._send_chip("next_chip", zoom=True)
        else:
            chip = self.state.get("chip")
            if chip is None:
                return
            sent = self._send_chip(
                "set_chip_reviewed",
                writes=True,
                zoom=False,
                fid=chip["fid"],
                reviewed=not chip["reviewed"],
            )
        if sent:
            self._warn_categories_not_done()

    def _warn_categories_not_done(self):
        """Once a session per zone version, warn that the chip sweep started
        before the category pass was done. The sweep goes on."""
        assert self.zone is not None and self.state is not None
        if (
            self.state["progress"]["categories_done"]
            or self.zone.gpkg in self._categories_warned
        ):
            return
        self._categories_warned.add(self.zone.gpkg)
        # After the chip action's own message, so the annotator still sees it.
        self._say(f"{self.status.text} {CATEGORIES_WARNING}".strip(), error=True)

    def reclassify(self, scale: str):
        """Make the roads picked or selected on Labels the road label base's
        ``scale`` class, in one undo step (Shift+1, Shift+2, Shift+3)."""
        if self.zone is None or self.state is None:
            return
        labels = self.zone.project.mapLayer(LABELS)
        fids = sorted(labels.selectedFeatureIds()) if labels is not None else []
        if not fids:
            self._say(
                "Pick (P) or select one or more roads on Labels first, then "
                "press Shift+1, Shift+2 or Shift+3.",
                error=True,
            )
            return
        self._send("reclassify", writes=True, zoom=False, fids=fids, scale=scale)

    def toggle_categories_done(self):
        """Record the category pass as done, or clear it."""
        if self.zone is None or self.state is None:
            return
        done = not self.state["progress"]["categories_done"]
        self._send("set_categories_done", writes=True, zoom=False, done=done)

    def _send_chip(
        self, op: str, writes: bool = False, zoom: bool = True, **args
    ) -> bool:
        """Send one chip request, update the state, and show the current chip."""
        answer = self._request(op, writes=writes, **args)
        if answer is None:
            self._refresh_graph()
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
        self._refresh_graph()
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
            for label in (*self.chip_details.values(), self.progress_label):
                label.setText("")
            return
        p = self.state["progress"]
        self.progress_label.setText(
            f"{p['chips_reviewed']}/{p['chips_total']} chips reviewed, "
            f"{p['remaining']} remaining\n"
            f"{p['flags_reviewed']}/{p['flags_total']} flags reviewed\n"
            f"{'Categories done' if p['categories_done'] else 'Categories not done'}"
        )
        if chip is None:
            self.chip_details["tile"].setText("This zone has no kept tiles.")
            self.chip_details["chip"].setText("")
            self.chip_details["status"].setText("")
            return
        self.chip_details["tile"].setText(str(chip["tile_id"]))
        self.chip_details["chip"].setText(chip["chip"])
        self.chip_details["status"].setText(
            "Reviewed" if chip["reviewed"] else "Not reviewed"
        )

    def _render_categories(self):
        done = bool(self.state and self.state["progress"]["categories_done"])
        for button in (*self.category_buttons.values(), self.categories_done_button):
            button.setEnabled(self.state is not None)
        self.categories_done_button.setText(
            "Clear categories done" if done else "Categories done"
        )

    def road(self, key: str):
        """Run road tool ``key``: switch to the cut or pick map tool, or keep
        or delete the picked labels rows."""
        if self.zone is None:
            return
        if key == "L":
            self._draw()
            return
        if key in REFERENCE_KEYS and self.zone.project.mapLayer(REFERENCE) is None:
            self._say("This project has no Reference roads layer.", error=True)
            return
        if key == "O":
            self._copy_selected_reference(self.zone.project)
            return
        if key in MAP_TOOL_KEYS:
            tool = self.tools.get(key)
            if tool is None:
                return
            if self._roads_shown():
                if key == "B" and self.canvas.mapTool() is not tool:
                    self._tool_before_box = self.canvas.mapTool()
                self.canvas.setMapTool(tool)
                self._say(TOOL_PROMPTS[key])
            self.road_buttons[key].setChecked(self.canvas.mapTool() is tool)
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
        if self.zone is not None and self.zone.active_preview == GRAPH_PREVIEW:
            self.zone.leave_preview()
        self._graph.dispose()
        app = QApplication.instance()
        if isinstance(app, QApplication):
            try:
                app.focusChanged.disconnect(self._focus_changed)
            except (TypeError, RuntimeError):
                pass
        self.status.detach()
        self._restore_selection_highlight()
        self.help_popover.hide()
        self._watch_labels(None)
        self._watch_flags(None)
        self._watch_layer_tree(None)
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

    def select_flags(self):
        """Start QGIS's Select tool on the flags layer that shows the current
        flag, so a drag on the map selects flags and not roads."""
        if self.iface is None or self.zone is None:
            return
        layer = self.zone.flags_layer(self.state["item"] if self.state else None)
        if layer is None:
            return
        self.iface.setActiveLayer(layer)
        self.iface.actionSelect().trigger()
        self._say(f"Drag over flags on the map to select them on {layer.name()}.")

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
        """Follow single-flag selections on the Flags layers, count the flags
        selected, and close the bulk fix confirmation when flags are edited."""
        for layer, slot in self._flag_watchers:
            try:
                layer.selectionChanged.disconnect(slot)
                layer.layerModified.disconnect(self._close_bulk_confirmation)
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
                if not self._syncing_selection:
                    self._close_bulk_confirmation()
                self._render_bulk_fix()
                self._flag_selection_changed(lyr)

            layer.selectionChanged.connect(on_change)
            layer.layerModified.connect(self._close_bulk_confirmation)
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

    @contextmanager
    def _ignoring_labels_commit(self):
        """Suppress the Final preview commit hook while the plugin saves
        hand edits right before a review-service write, which reloads all
        layers afterwards."""
        self._saving_hand_edits += 1
        try:
            yield
        finally:
            self._saving_hand_edits -= 1

    def _watch_labels(self, zone):
        """Follow edits and selection on the current Labels layer."""
        if self._labels is not None:
            try:
                for signal, slot in self._label_hooks(self._labels):
                    signal.disconnect(slot)
                roads.set_default_reason(self._labels, None)
            except (TypeError, RuntimeError):  # gone with the old project
                pass
        self._labels = zone.project.mapLayer(LABELS) if zone else None
        if self._labels is not None:
            for signal, slot in self._label_hooks(self._labels):
                signal.connect(slot)
        self._drawing = False

    def _label_hooks(self, labels):
        return (
            (labels.featureAdded, self._feature_added),
            (labels.selectionChanged, self._render_selected_roads),
            (labels.attributeValueChanged, self._render_selected_roads),
            (labels.afterRollBack, self._render_selected_roads),
            (labels.afterCommitChanges, self._labels_committed),
            # An edit can change what the bulk fix would do.
            (labels.layerModified, self._close_bulk_confirmation),
        )

    def _labels_committed(self):
        """Refresh saved previews and the selected road details after a QGIS save."""
        self._graph.invalidate()
        if self._saving_hand_edits or self.zone is None:
            return
        self._render_selected_roads()
        self.zone.refresh_final_preview(self.canvas)
        self._refresh_graph()

    def _refresh_graph(self):
        chip = self.state.get("chip") if self.state else None
        self._graph.refresh(self.zone, chip)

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
        if labels is None or not self._roads_shown():
            return None
        point = self.tools[key].toLayerCoordinates(labels, map_point)
        tolerance = QgsTolerance.vertexSearchRadius(labels, self.canvas.mapSettings())
        road = roads.road_at(labels, point, tolerance, statuses)
        return labels, point, tolerance, road

    def _replace_box(self, box):
        """Replace the label roads in ``box`` (map coordinates), dragged with
        the box tool, with the Reference roads in it, then put back the map
        tool in use before B."""
        labels = self.zone.project.mapLayer(LABELS) if self.zone else None
        if labels is None or not self._roads_shown():
            return
        box = self.tools["B"].toLayerCoordinates(labels, box)
        before, self._tool_before_box = self._tool_before_box, None
        if before is not None:
            self.canvas.setMapTool(before)
        else:
            self.canvas.unsetMapTool(self.tools["B"])
        self._send(
            "replace_area",
            writes=True,
            zoom=False,
            box=[
                box.xMinimum(),
                box.yMinimum(),
                box.xMaximum(),
                box.yMaximum(),
            ],
        )

    def _roads_shown(self) -> bool:
        """Whether Labels is on the map, so Pick and Cut act on roads the
        annotator can see. If not, say how to show them."""
        assert self.zone is not None
        if self.zone.active_preview != GRAPH_PREVIEW and self.zone.layer_visible(
            LABELS
        ):
            return True
        self._say(
            "Roads are hidden. Pick a review view and turn on Roads in View "
            "to pick or cut a road.",
            error=True,
        )
        return False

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

    def _flag_layers(self) -> list[QgsVectorLayer]:
        """The open zone's Flags layers, points and areas."""
        if self.zone is None:
            return []
        layers = [self.zone.project.mapLayer(layer_id) for layer_id in FLAG_LAYERS]
        return [layer for layer in layers if isinstance(layer, QgsVectorLayer)]

    def _build_bulk_confirmation(self, layout: QBoxLayout):
        """Add the box that shows what Apply fix to selected would change,
        until the annotator confirms or cancels. It is part of the panel, not
        a dialog, so the map stays free to pan and zoom."""
        self.bulk_confirm = QFrame()
        self.bulk_confirm.setFrameShape(QFrame.Shape.StyledPanel)
        box = QVBoxLayout(self.bulk_confirm)
        self.bulk_type = SafeComboBox()
        self.bulk_type.setToolTip(hints.BULK_TYPE)
        self.bulk_type.currentIndexChanged.connect(lambda _: self._preview_bulk_fix())
        box.addWidget(self.bulk_type)
        self.bulk_confirm_text = _value_label()
        box.addWidget(self.bulk_confirm_text)
        buttons = QHBoxLayout()
        self.bulk_confirm_button = QPushButton()
        self.bulk_confirm_button.clicked.connect(
            lambda _=False: self._confirm_bulk_fix()
        )
        self.bulk_cancel_button = QPushButton("Cancel")
        self.bulk_cancel_button.clicked.connect(lambda _=False: self._cancel_bulk_fix())
        buttons.addWidget(self.bulk_confirm_button)
        buttons.addWidget(self.bulk_cancel_button)
        box.addLayout(buttons)
        self.bulk_confirm.hide()
        layout.addWidget(self.bulk_confirm)

    def bulk_apply_fix(self):
        """Show what fixing the flags selected on the Flags layers changes, one
        flag type at a time, and write nothing until the annotator confirms."""
        if self.zone is None or self.state is None:
            return
        self._close_bulk_confirmation()
        # Saved first, so the preview sees them. Nothing is written after, so
        # the layers need no reload, which would drop the flag selection.
        try:
            self.zone.save_hand_edits()
        except HandEditsNotSaved as exc:
            self._say(str(exc), error=True)
            return
        flags: dict[str, list[int]] = {}
        for layer in self._flag_layers():
            for flag in layer.selectedFeatures():
                flags.setdefault(str(flag["type"]), []).append(flag.id())
        if sum(map(len, flags.values())) < 2:
            return
        types = sorted(flags, key=lambda t: (-len(flags[t]), t))
        item = self.state["item"]
        current = item["type"] if item is not None else None
        self._bulk_flags = flags
        self.bulk_type.blockSignals(True)
        self.bulk_type.clear()
        for flag_type in types:
            self.bulk_type.addItem(f"{flag_type} ({len(flags[flag_type])})", flag_type)
        self.bulk_type.setCurrentIndex(types.index(current) if current in flags else 0)
        self.bulk_type.blockSignals(False)
        self.bulk_type.setVisible(len(types) > 1)
        self._preview_bulk_fix()

    def _preview_bulk_fix(self):
        """Load the picked flag type's preview into the confirmation, and
        highlight every road it adds or deletes."""
        flag_type = self.bulk_type.currentData()
        answer = self._request(
            "preview_bulk_fix",
            fids=sorted(self._bulk_flags[flag_type]),
            flag_type=flag_type,
        )
        if answer is None:
            self._close_bulk_confirmation()
            return
        assert self.zone is not None
        self.state = answer["state"]
        self._say("")
        self._render()
        fixed = len(answer["fixed"])
        summary = (
            f"{_count(fixed, f'{flag_type} flag')} will be fixed: {_road_counts(answer)}."
            if fixed
            else f"No {flag_type} flag can be fixed."
        )
        self.bulk_confirm_text.setText("\n".join([summary, *_left_out(answer)]))
        self.bulk_confirm_button.setText(f"Fix {_count(fixed, 'flag')}")
        self.bulk_confirm_button.setEnabled(fixed > 0)
        self.zone.highlight_fix(self.canvas, answer["added"] + answer["deleted"])
        self.bulk_confirm.show()
        # Once the panel has made room for it.
        QTimer.singleShot(0, self._scroll_to_bulk_confirmation)

    def _scroll_to_bulk_confirmation(self):
        if self.bulk_confirm.isVisible():
            self.scroll_area.ensureWidgetVisible(self.bulk_confirm)

    def _confirm_bulk_fix(self):
        """Apply the fixes the confirmation shows, in one undo step."""
        flag_type = self.bulk_type.currentData()
        self._send(
            "bulk_apply_fix",
            writes=True,
            zoom=False,
            fids=sorted(self._bulk_flags[flag_type]),
            flag_type=flag_type,
        )

    def _cancel_bulk_fix(self):
        self._close_bulk_confirmation()
        self._say("Cancelled. No flag was fixed.")
        self.body.setFocus()

    def _close_bulk_confirmation(self):
        """Close the bulk fix confirmation, if open, and put back the current
        flag's highlight."""
        if not self._bulk_flags:
            return
        self._bulk_flags = {}
        self.bulk_confirm.hide()
        self._highlight_current_fix()

    def _bulk_fix_position(self) -> dict:
        """What the service needs to choose the flag to show after a batch:
        the current flag, and whether to stay on it."""
        item = self.state["item"] if self.state else None
        return {
            "current_fid": item["fid"] if item else None,
            "stay": not self.next_flag_after_action.isChecked(),
        }

    def _render_bulk_fix(self):
        """Show how many flags are selected, and offer the bulk fix for two
        or more."""
        n = sum(layer.selectedFeatureCount() for layer in self._flag_layers())
        self.bulk_fix_button.setText(f"Apply fix to selected ({_count(n, 'flag')})")
        self.bulk_fix_button.setEnabled(self.state is not None and n > 1)

    def history(self, op: str):
        """Undo the panel's last write, or redo the last one undone."""
        if self.zone is None or self.state is None:
            return
        name = self.state.get(op)
        if name is None:
            self._say(f"Nothing to {op}.")
            return
        if self._send(op, writes=True) and not self._graph.unavailable:
            self._say(f"{'Undid' if op == 'undo' else 'Redid'} {name}.", done=True)

    def _act_on_flag(self, op: str, item: dict) -> bool:
        """Send flag action ``op`` on ``item``. Mark reviewed toggles it. With
        Go to next flag after an action off, the panel stays on ``item``."""
        args = {"reviewed": not item["reviewed"]} if op == "mark_reviewed" else {}
        if not self.next_flag_after_action.isChecked():
            args["stay"] = True
        return self._send(op, writes=True, fid=item["fid"], **args)

    def _jump(self, index: int):
        """Go to the flag picked in the flag list."""
        if self.zone is None or not 0 <= index < len(self._entries):
            return
        self._send("select_flag", fid=self._entries[index][0])

    def _request(self, op: str, writes: bool = False, **args) -> dict | None:
        """Send one request to the review service; return the answer or None
        when refused or failed. A write saves open edits first and reloads
        the zone's layers after. Any request but its own preview closes the
        bulk fix confirmation."""
        if op != "preview_bulk_fix":
            self._close_bulk_confirmation()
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
                with self._ignoring_labels_commit():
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
        if writes and op in ROAD_WRITES:
            self._graph.invalidate()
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
        if op == "bulk_apply_fix":
            args |= self._bulk_fix_position()
        answer = self._request(op, writes=writes, **args)
        if answer is None:
            self._refresh_graph()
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
        elif op == "bulk_apply_fix":
            fixed = bool(answer["fixed"])
            self._say(
                _bulk_fix_text(answer, args["flag_type"]), error=not fixed, done=fixed
            )
        elif op == "replace_area":
            self._say(_replaced_text(answer), done=True)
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
        elif op == "reclassify":
            changed = answer["reclassified"]
            scale = args["scale"]
            self._say(
                f"Made road row(s) {_ids(changed)} {scale}."
                if changed
                else f"The selected roads are already {scale}.",
                done=bool(changed),
            )
        elif op == "set_categories_done":
            self._say(
                "Categories done." if args["done"] else "Categories done cleared.",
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
        if op == "bulk_apply_fix" and answer["refused"] and self.zone is not None:
            # Left selected in place of the current flag, to handle by hand.
            with self._ignoring_flag_selection():
                self.zone.select_flags([flag["fid"] for flag in answer["refused"]])
        self._refresh_graph()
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
        self._highlight_current_fix()

    def _highlight_current_fix(self):
        """Highlight the roads the current flag's fix changes."""
        if self.zone is None:
            return
        fix = self.state.get("fix") if self.state else None
        self.zone.highlight_fix(self.canvas, fix["labels"] if fix else [])

    def _render(self):
        state = self.state
        item = state["item"] if state else None
        self.annotator_label.setText(self.annotator or "(no account full name)")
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
        self.select_flags_button.setEnabled(
            self.zone is not None and self.iface is not None
        )
        self._render_bulk_fix()
        self._render_chip()
        self._render_categories()
        self._render_jump(state)
        self._render_selected_roads()
        for key, button in self.road_buttons.items():
            button.setEnabled(
                self.zone is not None
                and (
                    key not in REFERENCE_KEYS
                    or self.zone.project.mapLayer(REFERENCE) is not None
                )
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
        self.fix_label.setText(fix["text"] if fix else "")
        if state is None:
            for label in self.flag_details.values():
                label.setText("")
            self.position_label.setText("")
            self.hidden_label.setText("")
            return
        self._render_flag_details(item)
        if item is None:
            position = f"Every one of the {state['length']} flags listed is reviewed."
        elif state["index"] < state["length"]:
            position = f"Flag {state['index'] + 1} of {state['length']}"
        else:
            position = "Outside the filtered list."
        self.position_label.setText(position)
        hidden = ", ".join(state["hidden"])
        self.hidden_label.setText(f"Hidden detectors: {hidden}" if hidden else "")
        types = self.filters["flag_type"]
        if types.count() == 1:
            types.blockSignals(True)
            for value in state["choices"]["flag_type"]:
                types.addItem(value, value)
            types.blockSignals(False)

    def _render_flag_details(self, item: dict | None):
        if item is None:
            self.flag_details["flag"].setText("Nothing left in this queue.")
            for key in ("type", "status", "detector", "chip"):
                self.flag_details[key].setText("—")
            return
        kind = "Proposal" if item["kind"] == "proposal" else "Flag"
        status = "Reviewed" if item["reviewed"] else "Not reviewed"
        if item["fix_applied"]:
            status += ", fix applied"
        elif item["rejected"]:
            status += ", rejected"
        self.flag_details["flag"].setText(f"#{item['fid']} ({kind})")
        self.flag_details["type"].setText(str(item["type"]))
        self.flag_details["status"].setText(status)
        self.flag_details["detector"].setText(f"{item['detector']} ({item['source']})")
        chip = item.get("chip")
        self.flag_details["chip"].setText(str(chip) if chip is not None else "—")

    def _render_selected_roads(self, *_):
        """Show the roads selected on Labels: which ones, and their status,
        reason and class, with a count for each value when they differ."""
        if self._labels is None:
            for label in self.road_details.values():
                label.setText("")
            return
        request = QgsFeatureRequest().setFilterFids(self._labels.selectedFeatureIds())
        features = sorted(self._labels.getFeatures(request), key=lambda f: f.id())
        if len(features) == 1:
            (road,) = features
            raw = road["raw_id"]
            source = "added road" if roads.is_null(raw) else f"raw_id {raw}"
            selected = f"#{road.id()} ({source})"
        else:
            shown = ", ".join(f"#{f.id()}" for f in features[:4])
            more = f", +{len(features) - 4} more" if len(features) > 4 else ""
            selected = f"{len(features)} roads: {shown}{more}" if features else "None"
        self.road_details["selected"].setText(selected)
        for field in ("status", "reason", "road_class"):
            self.road_details[field].setText(_tally(f[field] for f in features))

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
        """Go to the label, raw label, flag or chip typed in the search box."""
        pairs = parse_fids(self.search.text())
        if not pairs:
            self._say(
                "Type label 123, raw 55, flag 12 or a chip name such as K17.",
                error=True,
            )
            return
        self.find(*pairs[0])

    def load_fid_list(self):
        """Read the pasted fids into a list and go to the first."""
        self.fid_list, self.fid_at = parse_fids(self.paste.toPlainText()), 0
        self._render_fid_list()
        if not self.fid_list:
            self._say(
                "The pasted text names no label, raw label, flag or chip.", error=True
            )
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

    def find(self, kind: str, fid: int | str) -> bool:
        """Zoom to and select the ``kind`` (label, raw or flag) numbered
        ``fid``, or say it is not in the zone and leave the map. A flag
        found also becomes the selected flag. A ``chip``'s ``fid`` is its
        name, and the chip found becomes the current chip."""
        if self.zone is None:
            return False
        if kind == "flag":
            return self._send("select_found_flag", fid=fid)
        if kind == "chip":
            return self._send_chip("go_to_chip", name=fid)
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


class SafeComboBox(QComboBox):
    """A dropdown the mouse wheel never changes while it is closed, even with
    focus: the wheel scrolls the panel instead. An open list is its own
    window, so it still scrolls, and keys still move the choice."""

    def __init__(self):
        super().__init__()
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # Long reasons and flag names must not widen the narrow dock.
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.setMinimumContentsLength(10)

    def wheelEvent(self, e):
        area = self.parentWidget()
        while area is not None and not isinstance(area, QScrollArea):
            area = area.parentWidget()
        if area is not None:
            QApplication.sendEvent(area.viewport(), e)


class HelpPopover(QFrame):
    """A section's help text in a popup under its ? button. A click anywhere
    else, or Escape, closes it."""

    def __init__(self, parent):
        super().__init__(parent, Qt.WindowType.Popup)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        # The click that closes the popup must not reach the ? button under
        # it, or that button would open the popup again at once.
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
        self.section: str | None = None
        layout = QVBoxLayout(self)
        self.title_label = QLabel()
        font = self.title_label.font()
        font.setBold(True)
        self.title_label.setFont(font)
        self.body_label = QLabel()
        self.body_label.setWordWrap(True)
        self.body_label.setFixedWidth(280)
        layout.addWidget(self.title_label)
        layout.addWidget(self.body_label)

    def show_for(self, title: str, anchor: QWidget):
        self.section = title
        self.title_label.setText(title)
        self.body_label.setText(SECTION_HELP[title])
        self.adjustSize()
        corner = anchor.mapToGlobal(QPoint(anchor.width(), anchor.height()))
        self.move(corner.x() - self.width(), corner.y())
        self.show()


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
    shift = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
    if shift and (text.isdigit() or text in SHIFTED_DIGITS):
        return f"Shift+{SHIFTED_DIGITS.get(text, text)}"
    shifted = shift and text.isalpha()
    return f"Shift+{text}" if shifted else text


# Completed flag actions shown in the status bar.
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


class IdentifierLabel(QLabel):
    """Keep an identifier's suffix readable and offer the full text to copy."""

    def __init__(self):
        super().__init__()
        self._identifier = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._copy = QAction("Copy full identifier", self)
        self._copy.triggered.connect(self._copy_identifier)
        self.addAction(self._copy)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)

    def setText(self, text):
        self._identifier = text
        self.setAccessibleName(text)
        self._copy.setEnabled(bool(text))
        self._render()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render()

    def _render(self):
        shown = self.fontMetrics().elidedText(
            self._identifier, Qt.TextElideMode.ElideMiddle, self.contentsRect().width()
        )
        super().setText(shown)
        self.setToolTip(self._identifier if shown != self._identifier else "")

    def _copy_identifier(self):
        QApplication.clipboard().setText(self._identifier)


def _value_label() -> QLabel:
    """A wrapped, selectable value. Its text never widens the dock: a long
    value wraps instead of pushing the map aside."""
    label = QLabel()
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    return label


def _detail_rows(
    layout: QBoxLayout,
    fields: tuple[tuple[str, str], ...],
    *,
    identifiers: tuple[str, ...] = (),
) -> tuple[QFormLayout, dict[str, QLabel]]:
    """Add one label-value row per (key, caption) of ``fields`` to ``layout``.
    Returns the form and each row's value label by key."""
    form = QFormLayout()
    labels = {}
    for key, caption in fields:
        labels[key] = IdentifierLabel() if key in identifiers else _value_label()
        form.addRow(caption, labels[key])
    layout.addLayout(form)
    return form, labels


def _callout(layout: QBoxLayout, title: str) -> QLabel:
    """Add a framed, titled box to ``layout`` and return its value label."""
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    frame.setFrameShadow(QFrame.Shadow.Sunken)
    box = QVBoxLayout(frame)
    heading = QLabel(f"<b>{title}</b>")
    value = _value_label()
    box.addWidget(heading)
    box.addWidget(value)
    layout.addWidget(frame)
    return value


def _tally(values) -> str:
    """One field's values over the selected roads: the value when they all
    agree, else each value with its count. NULLs are left out."""
    counts = Counter(str(v) for v in values if not roads.is_null(v) and str(v))
    if len(counts) <= 1:
        return next(iter(counts), "\u2014")
    return ", ".join(f"{value} ({n})" for value, n in counts.items())


def _entry_text(n: int, entry: list) -> str:
    """A flag list entry, numbered as the panel counts flags, with its chip
    and a tick once reviewed: "3. #12 stub, chip K17 ✓"."""
    _, name, _, reviewed, chip = entry
    text = f"{n + 1}. {name}" + (f", chip {chip}" if chip is not None else "")
    return text + (f" {REVIEWED_MARK}" if reviewed else "")


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _road_counts(answer: dict) -> str:
    """How many roads a bulk Apply fix, or its preview, adds and deletes."""
    return (
        f"{_count(len(answer['added']), 'road')} added, "
        f"{_count(len(answer['deleted']), 'road')} deleted"
    )


def _left_out(answer: dict) -> list[str]:
    """One sentence each for the flags a bulk Apply fix, or its preview, skips
    and refuses, with the reasons."""
    return [
        f"{_count(len(left), 'flag')} {what}: "
        f"{_tally(flag['reason'] for flag in left)}."
        for what in ("skipped", "refused")
        if (left := answer[what])
    ]


def _bulk_fix_text(answer: dict, flag_type: str) -> str:
    """The status bar's report of what a bulk Apply fix did, and why it left
    flags out."""
    fixed = len(answer["fixed"])
    done = (
        f"Fixed {_count(fixed, f'{flag_type} flag')}: {_road_counts(answer)}."
        if fixed
        else f"No {flag_type} flag was fixed."
    )
    return " ".join([done, *_left_out(answer), *(["Z undoes it."] if fixed else [])])


def _ids(fids) -> str:
    return ", ".join(map(str, fids))


def _context_choice_label(hit) -> str:
    """Selection-only right-click entry for one overlapping flag."""
    flag_type = hit.type or "flag"
    suffix = " (Reviewed)" if hit.reviewed else ""
    return f"Select {flag_type} #{hit.fid}{suffix}"


def _replaced_text(answer: dict) -> str:
    """The status bar's report of what a Replace area did."""

    def roads(n: int, kind: str) -> str:
        return f"{n} {kind} road{'' if n == 1 else 's'}"

    text = (
        f"Replaced the area: deleted {roads(len(answer['deleted']), 'label')}, "
        f"added {roads(len(answer['added']), 'reference')}"
    )
    if skipped := answer["skipped"]:
        text += f", skipped {roads(len(skipped), 'reference')} already copied"
    return text + ". Z undoes it."
