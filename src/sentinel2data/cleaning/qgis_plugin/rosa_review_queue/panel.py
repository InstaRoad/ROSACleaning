"""The docked review queue panel: one key per decision, over the review
service. It holds no review logic: every key sends one request and the panel
shows the state that comes back. Its road tools edit the labels layer in
QGIS's edit buffer (see ``roads``)."""

from qgis.core import QgsApplication, QgsTolerance
from qgis.PyQt.QtCore import QEvent, Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDockWidget,
    QFormLayout,
    QGridLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from . import roads
from .client import ReviewClient, ServiceError
from .zone import BASEMAPS, LABELS, HandEditsNotSaved, Zone

# Button key -> (label, the item kinds it acts on, what it does).
# What it does is a decision for a flag, "tile", or one of MOVES.
ACTIONS = {
    "A": ("Accept", ("proposal",), "real"),
    "X": ("Reject", ("proposal",), "not_defect"),
    "R": ("Real", ("flag",), "real"),
    "N": ("Not a defect", ("flag",), "not_defect"),
    "Q": ("Needs QGIS", ("proposal", "flag"), "needs_qgis"),
    "T": ("Reviewed", ("tile",), "tile"),
    ",": ("Previous item", ("proposal", "flag", "tile", None), "previous"),
    ".": ("Next item", ("proposal", "flag", "tile"), "next"),
    "B": ("Back to undone", ("proposal", "flag", "tile"), "back"),
    "F": ("Forward to undone", ("proposal", "flag", "tile"), "forward"),
}

# Moves write nothing: previous and next step one item, back and forward
# step to the nearest item not done.
MOVES = ("previous", "next", "back", "forward")

# Turns the Sentinel-2 RGB on or off.
S2_KEY = "S"

# Road tool key -> button label. Cut and pick are map tools; keep and delete
# act on the picked labels rows.
ROAD_KEYS = {
    "C": "Cut road",
    "P": "Pick road",
    "K": "Keep piece",
    "D": "Delete piece",
    "L": "Draw road",
}
MAP_TOOL_KEYS = ("C", "P", "L")
# Road tool key -> (row, column, columns spanned) in the panel's grid.
ROAD_GRID = {
    "C": (0, 0, 1),
    "P": (0, 1, 1),
    "K": (1, 0, 1),
    "D": (1, 1, 1),
    "L": (2, 0, 2),
}


BASEMAP_NAMES = {"cdngi": "CDNGI", "overture": "Overture"}

FILTER_LABELS = {
    "kind": "Any kind",
    "flag_type": "Any flag type",
    "source": "Any source",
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
        self.zone: Zone | None = None
        self.state: dict | None = None

        body = QWidget()
        body.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        layout = QVBoxLayout(body)
        self.zone_label = QLabel()
        self.annotator_label = QLabel()
        self.item_label = QLabel()
        self.item_label.setWordWrap(True)
        self.item_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.position_label = QLabel()
        # What real on the current flag does to the labels, so the annotator
        # checks the fix, highlighted on the map, before pressing R.
        self.fix_label = QLabel()
        self.fix_label.setWordWrap(True)
        self.progress_label = QLabel()
        self.progress_label.setWordWrap(True)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.zone_label)
        # The source the zone's raw labels come from. Switching it moves the
        # project and the queue to the other version of the zone; the work in
        # each version stays where it is.
        self.basemap = QComboBox()
        for basemap in BASEMAPS:
            self.basemap.addItem(BASEMAP_NAMES[basemap], basemap)
        self.basemap.activated.connect(self._switch_basemap)
        basemap_row = QFormLayout()
        basemap_row.addRow("Basemap", self.basemap)
        layout.addLayout(basemap_row)
        for label in (
            self.annotator_label,
            self.item_label,
            self.fix_label,
            self.position_label,
        ):
            layout.addWidget(label)

        # Jump to any item of the queue: pick it from the list, or type part
        # of its name ("#12", "stub") and pick a match.
        self.jump = QComboBox()
        self.jump.setEditable(True)
        self.jump.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.jump.setMaxVisibleItems(20)
        self.jump.lineEdit().setPlaceholderText("Jump to item: #flag number or type")
        completer = self.jump.completer()
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.jump.activated.connect(self._jump)
        self._entries: list = []
        layout.addWidget(self.jump)
        layout.addWidget(self.progress_label)

        buttons = QGridLayout()
        self.buttons = {}
        for n, (key, (text, _, _)) in enumerate(ACTIONS.items()):
            button = QPushButton(f"{text} ({key})")
            button.clicked.connect(lambda _=False, k=key: self.act(k))
            buttons.addWidget(button, n // 2, n % 2)
            self.buttons[key] = button
        layout.addLayout(buttons)

        self.note = QLineEdit()
        self.note.setPlaceholderText(
            "Tile note (optional). Enter marks the tile reviewed"
        )
        self.note.returnPressed.connect(lambda: self.act("T"))
        layout.addWidget(self.note)

        self.show_s2 = QCheckBox(f"Sentinel-2 RGB over the aerial ({S2_KEY})")
        self.show_s2.toggled.connect(lambda _: self._show())
        layout.addWidget(self.show_s2)

        # Road tools: cut a road with one click, pick a piece, keep or delete it.
        layout.addWidget(QLabel("<b>Edit roads</b>"))
        road_buttons = QGridLayout()
        self.road_buttons = {}
        for key, text in ROAD_KEYS.items():
            button = QPushButton(f"{text} ({key})")
            button.clicked.connect(lambda _=False, k=key: self.road(k))
            button.setCheckable(key in MAP_TOOL_KEYS)
            row, column, span = ROAD_GRID[key]
            road_buttons.addWidget(button, row, column, 1, span)
            self.road_buttons[key] = button
        layout.addLayout(road_buttons)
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
        layout.addLayout(reason_rows)
        self.tools = {}
        if canvas is not None:
            self.tools = {
                "C": roads.ClickTool(canvas, self._cut_at),
                "P": roads.ClickTool(canvas, self._pick_at),
            }
            canvas.mapToolSet.connect(self._tool_changed)

        filters = QFormLayout()
        self.filters = {}
        for field, label in FILTER_LABELS.items():
            box = QComboBox()
            box.addItem(label, None)
            box.currentIndexChanged.connect(lambda _: self.refresh())
            filters.addRow(field.replace("_", " ").capitalize(), box)
            self.filters[field] = box
        layout.addLayout(filters)
        self.hidden_label = QLabel()
        self.hidden_label.setWordWrap(True)
        layout.addWidget(self.hidden_label)

        reload_button = QPushButton("Reload queue")
        reload_button.clicked.connect(self.refresh)
        layout.addWidget(reload_button)
        layout.addWidget(self.message)
        layout.addStretch()
        self.body = body
        self.setWidget(body)
        # The keys work while the panel has focus, except in the note field
        # and the jump list, where they are typed.
        for widget in (body, *body.findChildren(QWidget)):
            if widget is not self.note and not (
                widget is self.jump or self.jump.isAncestorOf(widget)
            ):
                widget.installEventFilter(self)
        self.jump.lineEdit().installEventFilter(self)
        self.bind(None)

    def eventFilter(self, watched, event):  # QObject calls it by this name
        """Take the panel's keys before QGIS's own shortcuts see them. QGIS
        binds S, T and R window-wide, and Qt fires neither of two shortcuts
        that match one key, so the panel claims the key instead: accepting the
        ShortcutOverride makes Qt deliver it as a key press.

        In the jump list's text, a click selects the whole entry, so typing
        replaces it, and every key is typed."""
        if watched is self.jump.lineEdit():
            if event.type() == QEvent.Type.FocusIn:
                QTimer.singleShot(0, watched.selectAll)
            return super().eventFilter(watched, event)
        if event.type() not in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            return super().eventFilter(watched, event)
        key = event.text().upper()
        if event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier or (
            key not in ACTIONS and key not in ROAD_KEYS and key != S2_KEY
        ):
            return super().eventFilter(watched, event)
        event.accept()
        if event.type() == QEvent.Type.KeyPress and not event.isAutoRepeat():
            if key == S2_KEY:
                self.show_s2.toggle()
            elif key in ROAD_KEYS:
                self.road(key)
            else:
                self.act(key)
        return True

    @property
    def annotator(self) -> str:
        return QgsApplication.userFullName().strip()

    def bind(self, zone: Zone | None):
        """Work on ``zone``, or show that no zone project is open."""
        if self.zone is not None:
            self.zone.clear_highlights()
        self.zone = zone
        self._watch_labels(zone)
        # A package from before the basemap choice has one version.
        self.basemap.setEnabled(zone is not None and zone.basemap is not None)
        if zone is not None and zone.basemap is not None:
            self.basemap.setCurrentIndex(self.basemap.findData(zone.basemap))
        for box, status in ((self.delete_reason, "deleted"), (self.add_reason, "added")):
            box.blockSignals(True)
            box.clear()
            for reason in zone.reasons(status) if zone else []:
                box.addItem(reason, reason)
            box.blockSignals(False)
        self.state = None
        self.zone_label.setText(
            f"<b>{zone.name}</b>" if zone else "Open a zone project (<zone>.qgs)."
        )
        self._say("")
        if zone is not None:
            zone.outline_selection()
            self.refresh()
        else:
            self._render()

    def refresh(self):
        self._send("state")

    def _switch_basemap(self, index: int):
        """Move the zone to the basemap picked in the list: the zone points
        its layers at that version, the review service restarts on its
        GeoPackage, and the queue is rebuilt from it."""
        basemap = self.basemap.itemData(index)
        if self.zone is None or self.zone.basemap is None or basemap == self.zone.basemap:
            return
        try:
            zone = self.zone.switch_basemap(basemap)
        except HandEditsNotSaved as exc:
            self.basemap.setCurrentIndex(self.basemap.findData(self.zone.basemap))
            self._say(str(exc), error=True)
            return
        self.client.close()
        self.bind(zone)
        self._say(f"Basemap is now {BASEMAP_NAMES[basemap]}.")

    def road(self, key: str):
        """Run road tool ``key``: switch to the cut or pick map tool, or keep
        or delete the picked labels rows."""
        if self.zone is None:
            return
        if key == "L":
            self._draw()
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
        except roads.RoadEditError as exc:
            self._say(str(exc), error=True)
            return
        labels.triggerRepaint()
        self._say(f"{text} Saved with your next decision; Ctrl+Z undoes it.")

    def release_tools(self):
        """Stop using the road map tools, before the plugin unloads."""
        self._watch_labels(None)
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
            "Never trace Overture."
        )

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
                f"Drew road row {fid} as added, {reason}. Press R to close the "
                "flag, or draw another road."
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
            "to keep or delete."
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
        if what == "tile":
            note = self.note.text().strip() or None
            if self._send("review_tile", writes=True, fid=item["fid"], note=note):
                self.note.clear()
        else:
            self._send("decide", writes=True, fid=item["fid"], decision=what)

    def _jump(self, index: int):
        """Go to the item picked in the jump list."""
        if self.zone is None or not 0 <= index < len(self._entries):
            return
        kind, fid, _, _ = self._entries[index]
        self._send("go_to", kind=kind, fid=fid)

    def _send(self, op: str, writes: bool = False, **args) -> bool:
        """Send one request and show the state it answers with. A write saves
        the annotator's open edits first and reloads the layers after."""
        if self.zone is None:
            return False
        if writes:
            if not self.annotator:
                self._say(
                    "Your computer account has no full name, and QGIS records "
                    "it as the annotator. Set the account's full name in your "
                    "operating system and restart QGIS.",
                    error=True,
                )
                return False
            args["annotator"] = self.annotator
        try:
            if writes:
                self.zone.save_hand_edits()
            answer = self.client.ask(op, self.zone.gpkg, filter=self._filter(), **args)
        except (HandEditsNotSaved, ServiceError) as exc:
            self._say(str(exc), error=True)
            return False
        finally:
            if writes:
                self.zone.reload()
        if not answer["ok"]:
            self._say(answer["error"], error=True)
            return False
        self.state = answer["state"]
        if answer.get("moved") is False:
            self._say(
                "No item left to do that way."
                if op in ("back", "forward")
                else "No item that way."
            )
        elif answer.get("deleted"):
            self._say(f"Deleted label rows {', '.join(map(str, answer['deleted']))}.")
        else:
            self._say("")
        self._render()
        self._show()
        return True

    def _filter(self) -> dict:
        return {
            field: box.currentData()
            for field, box in self.filters.items()
            if box.currentData() is not None
        }

    def _show(self):
        if not self.isVisible():
            return
        if self.zone is not None and self.state is not None:
            self.zone.show(self.canvas, self.state["item"], self.show_s2.isChecked())
            fix = self.state.get("fix")
            self.zone.highlight_fix(self.canvas, fix["labels"] if fix else [])
        self.body.setFocus()

    def _render(self):
        state = self.state
        item = state["item"] if state else None
        self.annotator_label.setText(
            f"Annotator: {self.annotator or '(no account full name)'}"
        )
        kind = item["kind"] if item else None
        for key, (_, kinds, _) in ACTIONS.items():
            self.buttons[key].setEnabled(state is not None and kind in kinds)
        self.note.setEnabled(kind == "tile")
        self._render_jump(state)
        for key, button in self.road_buttons.items():
            button.setEnabled(
                self.zone is not None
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
        self.position_label.setText(
            f"Item {state['index'] + 1} of {state['length']}"
            if item
            else f"Every one of the {state['length']} items is done."
        )
        p = state["progress"]
        self.progress_label.setText(
            f"{p['done']}/{p['total']} done, {p['remaining']} remaining: "
            f"flags {p['flags_decided']}/{p['flags_total']} decided, kept tiles "
            f"{p['tiles_reviewed']}/{p['tiles_kept']} reviewed. "
            f"{state['needs_qgis']} flag(s) marked needs_qgis."
        )
        hidden = ", ".join(state["hidden"])
        self.hidden_label.setText(f"Hidden detectors: {hidden}" if hidden else "")
        for field, box in self.filters.items():
            if box.count() == 1:
                box.blockSignals(True)
                for value in state["choices"][field]:
                    box.addItem(value, value)
                box.blockSignals(False)

    def _render_jump(self, state: dict | None):
        """List the queue in the jump list, on the current item. Rewrites
        only the entries that changed, as most answers change one or none."""
        entries = state["items"] if state else []
        self.jump.blockSignals(True)
        if [e[:2] for e in entries] != [e[:2] for e in self._entries]:
            self.jump.clear()
            self.jump.addItems([_entry_text(n, e) for n, e in enumerate(entries)])
        else:
            for n, (new, old) in enumerate(zip(entries, self._entries)):
                if new != old:
                    self.jump.setItemText(n, _entry_text(n, new))
        self._entries = entries
        self.jump.setEnabled(bool(entries))
        self.jump.setCurrentIndex(state["index"] if state and state["item"] else -1)
        self.jump.blockSignals(False)

    def _say(self, text: str, error: bool = False):
        self.message.setStyleSheet("color: #c0392b;" if error else "")
        self.message.setText(text)


def _kind_name(kind: str | None) -> str:
    return {"proposal": "a proposal", "flag": "a flag", "tile": "a tile"}.get(
        kind or "", "an empty queue"
    )


def _describe(item: dict | None) -> str:
    if item is None:
        return "Nothing left in this queue."
    if item["kind"] == "tile":
        reviewed = "reviewed" if item["reviewed"] else "not reviewed"
        return f"<b>Kept tile {item['tile_id']}</b> ({reviewed})"
    what = "Proposal" if item["kind"] == "proposal" else "Flag"
    return (
        f"<b>{what}: {item['type']}</b> from {item['detector']} ({item['source']}), "
        f"flag {item['fid']}, {item['decision']}"
    )


def _entry_text(n: int, entry: list) -> str:
    """A jump list entry, numbered as the panel counts items and named as the
    map labels flags: "3. #12 not_a_road? · real"."""
    kind, fid, name, status = entry
    if kind == "tile":
        text = f"{n + 1}. Tile {name}"
    else:
        text = f"{n + 1}. #{fid} {name}" + (" (proposal)" if kind == "proposal" else "")
    return text + (f" · {status}" if status and status != "pending" else "")


def _ids(fids) -> str:
    return ", ".join(map(str, fids))
