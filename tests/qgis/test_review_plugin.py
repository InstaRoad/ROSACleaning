"""The review queue plugin's zone layer, panel and client in QGIS, on a copy
of the train zone after ``detect``, with a real review service behind them."""

import os
import pickle
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from qgis.core import (
    Qgis,
    QgsFeature,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsRasterLayer,
    QgsRectangle,
    QgsSettings,
    QgsVector,
    QgsVectorLayer,
    QgsVectorLayerUtils,
)
from qgis.gui import (
    QgsDualView,
    QgsLayerTreeMapCanvasBridge,
    QgsMapCanvas,
    QgsMapMouseEvent,
    QgsMapTool,
)
from qgis.PyQt.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from qgis.PyQt.QtGui import QColor, QImage, QMouseEvent, QPainter, QWheelEvent
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import (
    QAction,
    QApplication,
    QCheckBox,
    QDockWidget,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QPushButton,
)
from rosa_review_queue.client import ReviewClient
from rosa_review_queue.panel import (
    CHIP_ORDER_SETTING,
    LAYOUT_SETTING,
    NEXT_FLAG_SETTING,
    REVIEWED_COLOUR,
    ReviewPanel,
)
from rosa_review_queue.status import (
    FOCUS_IN,
    FOCUS_OUT,
    FOCUS_TYPING,
    KIND_ERROR,
    KIND_HINT,
    KIND_INFO,
    KIND_SUCCESS,
)
from rosa_review_queue.zone import (
    CHIPS,
    FLAG_AREAS,
    FLAG_LAYERS,
    FLAG_POINTS,
    LABELS,
    RAW_LABELS,
    REFERENCE,
    REFERENCE_ALL,
    S2_RGB,
    TILES,
    Zone,
)

from tests.qgis.conftest import only_dir, open_copy
from tests.sentinel2data.zone_expectations import MAP_THEMES, THEME_KEYS


def plain(value):
    """An attribute value, with QGIS's NULL as None."""
    return (
        None
        if value is None or (hasattr(value, "isNull") and value.isNull())
        else value
    )


@pytest.fixture
def project(built, tmp_path):
    return open_copy(only_dir(built / "zones"), tmp_path / "zone")


@pytest.fixture
def zone(project):
    return Zone.of(project)


@pytest.fixture
def labels(project) -> QgsVectorLayer:
    return project.mapLayer(LABELS)


@pytest.fixture
def canvas(project):
    canvas = QgsMapCanvas()
    canvas.setDestinationCrs(project.crs())
    return canvas


@pytest.fixture
def client(repo_python):
    with ReviewClient(repo_python) as c:
        yield c


def stored(zone, sql, *args):
    with sqlite3.connect(zone.gpkg) as con:
        return con.execute(sql, args).fetchall()


@pytest.fixture
def accepted(project, zone, labels, canvas, client):
    """Accept the first proposal through the service while QGIS holds an
    unsaved hand edit on another road and an unsaved edit on the flag."""
    item = client.ask("state", zone.gpkg)["state"]["item"]
    (proposal_fid,) = stored(
        zone, "SELECT proposal_fid FROM flags WHERE fid = ?", item["fid"]
    )[0]
    kept = next(
        f.id()
        for f in labels.getFeatures()
        if f["status"] == "kept" and f.id() != proposal_fid
    )
    labels.startEditing()
    labels.changeAttributeValue(kept, labels.fields().indexOf("reason"), "misalignment")
    labels.changeAttributeValue(kept, labels.fields().indexOf("status"), "modified")
    # Saved only after the accept, this edit would write its own annotator
    # over the accept's.
    flag_points = project.mapLayer(FLAG_POINTS)
    flag_points.startEditing()
    flag_points.changeAttributeValue(
        item["fid"], flag_points.fields().indexOf("reviewed"), True
    )
    buffer_modified = labels.isModified() and flag_points.isModified()

    zone.save_hand_edits()
    answer = client.ask("apply_fix", zone.gpkg, fid=item["fid"], annotator="Thandi")
    zone.reload()
    zone.show(canvas, answer["state"]["item"])
    return {
        "first": item,
        "next": answer["state"]["item"],
        "decided": answer["ok"],
        "buffer_modified": buffer_modified,
        "proposal_fid": proposal_fid,
        "kept": kept,
    }


def test_accepting_in_qgis_shows_the_road_and_keeps_an_unsaved_hand_edit(
    project, zone, labels, accepted
):
    assert accepted["first"]["kind"] == "proposal"
    assert accepted["buffer_modified"] and accepted["decided"]
    shown = {f.id(): f["status"] for f in labels.getFeatures()}
    assert shown[accepted["proposal_fid"]] == "added"
    assert shown[accepted["kept"]] == "modified"
    assert labels.isEditable()
    # Closing QGIS saves what is left in the buffer: nothing may undo the accept.
    assert labels.commitChanges() and project.mapLayer(FLAG_POINTS).commitChanges()
    assert stored(
        zone,
        "SELECT status, reason, annotator FROM labels WHERE fid = ?",
        accepted["proposal_fid"],
    ) == [("added", "gap", "Thandi")]
    assert stored(
        zone, "SELECT status, reason FROM labels WHERE fid = ?", accepted["kept"]
    ) == [("modified", "misalignment")]
    assert stored(
        zone,
        "SELECT reviewed, annotator FROM flags WHERE fid = ?",
        accepted["first"]["fid"],
    ) == [(1, "Thandi")]


def test_qgis_zooms_to_and_selects_the_next_item(project, canvas, accepted):
    following = accepted["next"]
    assert canvas.extent().contains(QgsPointXY(*following["location"]))
    selected = sorted(
        project.mapLayer(lid).selectedFeatureIds()[0]
        for lid in FLAG_LAYERS
        if project.mapLayer(lid).selectedFeatureIds()
    )
    assert selected == [following["fid"]]


def test_a_selected_area_flag_or_chip_is_outlined_not_filled(project, zone):
    def inside_pixel(extent, *layers):
        """The colour inside the middle of ``extent``, drawn from ``layers``
        over the Sentinel-2 RGB, as an annotator sees it."""
        settings = QgsMapSettings()
        settings.setLayers([*layers, project.mapLayer(S2_RGB)])
        settings.setDestinationCrs(project.crs())
        settings.setSelectionColor(project.selectionColor())
        settings.setExtent(extent)
        settings.setOutputSize(QSize(100, 100))
        job = QgsMapRendererParallelJob(settings)
        job.start()
        job.waitForFinished()
        return job.renderedImage().pixelColor(50, 75).getRgb()  # below the label

    # QGIS fills a selected polygon with the project's selection colour,
    # opaque white here, which would hide what lies inside the flag or chip.
    areas = project.mapLayer(FLAG_AREAS)
    tile = next(project.mapLayer(TILES).getFeatures())
    area = QgsFeature(areas.fields())
    area.setGeometry(QgsGeometry.fromRect(tile.geometry().boundingBox().buffered(-100)))
    area["type"], area["reviewed"] = "missing_reference_road", False
    areas.dataProvider().addFeatures([area])
    view = tile.geometry().boundingBox()
    imagery = inside_pixel(view)
    areas.selectByIds([max(f.id() for f in areas.getFeatures())])
    assert inside_pixel(view, areas) != imagery
    chips = project.mapLayer(CHIPS)
    chip = next(chips.getFeatures())
    chip_view = chip.geometry().boundingBox()
    chip_imagery = inside_pixel(chip_view)
    chips.selectByIds([chip.id()])
    assert inside_pixel(chip_view, chips) != chip_imagery

    zone.outline_selection()
    assert inside_pixel(view, areas) == imagery
    assert inside_pixel(chip_view, chips) == chip_imagery


@pytest.fixture
def window(canvas):
    window = QMainWindow()
    window.setCentralWidget(canvas)
    yield window
    window.close()


@pytest.fixture
def panel(zone, canvas, client, window, qgis_app):
    """The panel docked in a main window, bound to the zone."""
    panel = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, panel)
    window.show()
    panel.bind(zone)
    qgis_app.processEvents()
    yield panel
    panel.release_tools()


def test_the_panel_keys_win_over_qgis_window_shortcuts_but_not_in_text_fields(
    accepted, window, panel, qgis_app
):
    # The window binds the panel's keys window-wide, as QGIS binds T and R.
    fired = []
    for key in "3RTB":
        action = QAction(key, window)
        action.setShortcut(key)
        action.triggered.connect(lambda _=False, k=key: fired.append(k))
        window.addAction(action)
    panel.body.setFocus()
    qgis_app.processEvents()
    before = panel.state["index"]
    for key in (Qt.Key.Key_3, Qt.Key.Key_Comma):
        QTest.keyClick(QApplication.focusWidget(), key)
        qgis_app.processEvents()
    assert shown(panel.zone.project) == sorted(MAP_THEMES["Sentinel-2 false colour"])
    assert panel.state["index"] == before - 1
    assert fired == []
    panel.search.setFocus()
    QTest.keyClicks(panel.search, "SRTB")
    assert panel.search.text() == "SRTB"


def shown(project):
    """The names of the layers the layer tree shows, sorted."""
    return sorted(
        n.name() for n in project.layerTreeRoot().findLayers() if n.isVisible()
    )


def window_shortcuts(window, keys):
    """Bind ``keys`` window-wide, as QGIS binds S, T and R, and list the
    ones that fire."""
    fired = []
    for key in keys:
        action = QAction(key, window)
        action.setShortcut(key)
        action.triggered.connect(lambda _=False, k=key: fired.append(k))
        window.addAction(action)
    return fired


def test_the_status_bar_focus_badge_tracks_focus_and_replaces_the_dock_strip(
    canvas, window, panel, qgis_app
):
    assert not hasattr(panel, "focus_bar")
    assert not hasattr(panel, "message")
    assert panel.focus_badge.parentWidget() is window.statusBar()
    assert panel.status_message.parentWidget() is window.statusBar()
    assert not panel.isAncestorOf(panel.focus_badge)
    assert not panel.isAncestorOf(panel.status_message)
    assert (
        panel.focus_badge.geometry().right() > panel.status_message.geometry().right()
    )

    fired = window_shortcuts(window, "1")
    start = shown(panel.zone.project)
    canvas.setFocus()
    qgis_app.processEvents()
    assert panel.focus_badge.state == FOCUS_OUT
    assert panel.focus_badge.text() == "Out of Focus"
    QTest.keyClick(canvas, Qt.Key.Key_1)
    qgis_app.processEvents()
    assert fired == ["1"] and shown(panel.zone.project) == start

    # Clicking the status-bar badge restores panel focus so shortcuts run.
    QTest.mouseClick(panel.focus_badge, Qt.MouseButton.LeftButton)
    qgis_app.processEvents()
    assert panel.focus_badge.state == FOCUS_IN
    assert panel.focus_badge.text() == "In Focus"
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_1)
    qgis_app.processEvents()
    assert fired == ["1"]
    assert shown(panel.zone.project) == sorted(MAP_THEMES["Sentinel-2 RGB"])
    assert (panel.status.kind, panel.status.text) == (
        KIND_INFO,
        "Showing Sentinel-2 RGB.",
    )

    # Focusing a panel text input shows Typing; clicking the badge restores In Focus.
    panel.search.setFocus()
    qgis_app.processEvents()
    assert panel.focus_badge.state == FOCUS_TYPING
    assert panel.focus_badge.text() == "Typing"
    QTest.mouseClick(panel.focus_badge, Qt.MouseButton.LeftButton)
    qgis_app.processEvents()
    assert panel.focus_badge.state == FOCUS_IN
    assert panel.focus_badge.text() == "In Focus"

    canvas.setFocus()
    qgis_app.processEvents()
    assert panel.focus_badge.state == FOCUS_OUT
    assert panel.focus_badge.text() == "Out of Focus"


def test_the_status_bar_reports_done_failed_and_neutral_outcomes(
    labels, panel, qgis_app
):
    def press(key):
        panel.body.setFocus()
        qgis_app.processEvents()
        QTest.keyClick(QApplication.focusWidget(), key)
        qgis_app.processEvents()

    # A key that completes a change: green, saying what it changed.
    panel._jump(first_proposal(panel))
    proposal = panel.state["item"]["fid"]
    press(Qt.Key.Key_A)
    assert panel.status.kind == KIND_SUCCESS
    assert panel.status.text.startswith(f"#{proposal}: fix applied")

    # Navigation: neutral, saying where it went.
    press(Qt.Key.Key_Period)
    assert panel.status.kind == KIND_INFO
    item = panel.state["item"]
    assert panel.status.text == (
        f"Flag {panel.state['index'] + 1} of {panel.state['length']}: "
        f"#{item['fid']} {item['type']}."
    )

    # A refused key: red, and it stays through a hover until the next action.
    flag = next(
        n
        for n, e in enumerate(panel.state["items"])
        if not e[1].endswith(" (proposal)")
    )
    panel._jump(flag)
    press(Qt.Key.Key_X)
    assert panel.status.kind == KIND_ERROR
    assert panel.status.text == "X does not apply to a flag."
    QApplication.sendEvent(panel.buttons["A"], QEvent(QEvent.Type.Enter))
    QApplication.sendEvent(panel.buttons["A"], QEvent(QEvent.Type.Leave))
    assert panel.status.kind == KIND_ERROR

    # A map tool button: neutral prompt; its click on a road: green result.
    road = long_kept_road(labels)
    line = road.geometry()
    panel.road_buttons["C"].click()
    assert panel.status.kind == KIND_INFO
    assert panel.status.text == "Click a road to cut it there."
    panel._cut_at(line.interpolate(line.length() / 2).asPoint())
    assert panel.status.kind == KIND_SUCCESS
    assert panel.status.text.startswith(f"Cut road row {road.id()} into rows ")
    panel._pick_at(line.interpolate(line.length() / 4).asPoint())
    assert panel.status.kind == KIND_INFO
    press(Qt.Key.Key_D)
    assert panel.status.kind == KIND_SUCCESS
    assert panel.status.text.startswith("Deleted road row(s) ")
    labels.rollBack()


def test_hovering_a_panel_button_or_tool_explains_it_then_restores_feedback(
    panel, qgis_app
):
    panel.road_buttons["C"].click()
    routine = panel.status.text
    hovered = [
        panel.buttons["A"],
        panel.buttons["."],
        panel.chip_buttons["H"],
        panel.road_buttons["C"],
        panel.road_buttons["O"],
        panel.road_buttons["B"],
        panel.view_buttons["Sentinel-2 RGB"],
        panel.roads_toggle,
        panel.flags_toggle,
        panel.show_selection_highlight,
        panel.help_buttons["Chips"],
        panel.undo_button,
        panel.reload_button,
        panel.select_flags_button,
        panel.snapping,
    ]
    hints = []
    for button in hovered:
        QApplication.sendEvent(button, QEvent(QEvent.Type.Enter))
        assert panel.status.kind == KIND_HINT
        hints.append(panel.status.text)
        QApplication.sendEvent(button, QEvent(QEvent.Type.Leave))
        assert (panel.status.kind, panel.status.text) == (KIND_INFO, routine)
    # Each says something of its own, not just the button's label.
    assert len(set(hints)) == len(hovered)
    assert all(hint != button.text() for hint, button in zip(hints, hovered))
    panel.roads_toggle.click()
    assert (panel.status.kind, panel.status.text) == (KIND_INFO, "Roads are hidden.")


def test_keys_reach_widgets_added_to_the_panel_later_but_not_text_fields(
    window, panel, qgis_app
):
    fired = window_shortcuts(window, "4")
    button, field = QPushButton("Later"), QLineEdit()
    panel.body.layout().addWidget(button)
    panel.body.layout().addWidget(field)
    button.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(button, Qt.Key.Key_4)
    qgis_app.processEvents()
    preview = sorted(MAP_THEMES["Final preview"])
    assert shown(panel.zone.project) == preview and fired == []
    field.setFocus()
    qgis_app.processEvents()
    assert panel.focus_badge.text() == "Typing"
    assert panel.focus_badge.state == FOCUS_TYPING
    QTest.keyClicks(field, "2,")
    assert field.text() == "2," and shown(panel.zone.project) == preview


@pytest.fixture
def browser(window):
    """Another dock in the right area, as QGIS has its Browser there."""
    dock = QDockWidget("Browser", window)
    dock.setObjectName("Browser")
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
    dock.show()
    window.resize(1400, 1000)
    return dock


def test_split_shows_a_docked_labels_table_of_the_selected_roads_below_the_panel(
    window, panel, browser, labels, qgis_app
):
    panel.layout_buttons["split"].click()
    qgis_app.processEvents()
    table = panel.table_dock
    right = Qt.DockWidgetArea.RightDockWidgetArea
    assert window.dockWidgetArea(table) == right and table.isVisible()
    assert window.tabifiedDockWidgets(panel) == [browser]
    assert browser.visibleRegion().isEmpty()
    assert table.geometry().top() >= panel.geometry().bottom()
    assert table.geometry().left() == panel.geometry().left()
    view = table.findChild(QgsDualView)
    assert view.masterModel().layer() is labels
    some = [f.id() for f in labels.getFeatures()][:3]
    labels.selectByIds(some)
    qgis_app.processEvents()
    assert view.filteredFeatureCount() == len(some)

    # A second Split reuses the table instead of opening another.
    panel.layout_buttons["split"].click()
    assert panel.table_dock is table


def test_tabs_makes_the_panel_one_full_height_tab_of_the_right_dock_area(
    window, panel, browser, qgis_app
):
    panel.layout_buttons["split"].click()
    panel.layout_buttons["tabs"].click()
    qgis_app.processEvents()
    tabbed = window.tabifiedDockWidgets(panel)
    assert browser in tabbed and panel.table_dock in tabbed
    # Qt keeps the tabs behind the current one "visible", moved off screen.
    assert not panel.visibleRegion().isEmpty()
    assert browser.visibleRegion().isEmpty()
    assert panel.height() > 0.9 * window.height()
    assert panel.layout_buttons["tabs"].isChecked()


@pytest.fixture(autouse=True)
def layout_setting():
    """The annotator's remembered layout, put back after each test, so a
    layout one test picks is not the next panel's."""
    settings = QgsSettings()
    saved = settings.value(LAYOUT_SETTING)
    yield settings
    if saved is None:
        settings.remove(LAYOUT_SETTING)
    else:
        settings.setValue(LAYOUT_SETTING, saved)


def test_the_layout_chosen_is_remembered_and_reapplied_when_the_panel_opens(
    zone, canvas, client, window, browser, layout_setting, qgis_app
):
    first = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, first)
    first.bind(zone)
    first.layout_buttons["split"].click()
    assert layout_setting.value(LAYOUT_SETTING) == "split"
    first.release_tools()
    window.removeDockWidget(first.table_dock)
    window.removeDockWidget(first)

    # The panel opens with no zone, as when QGIS starts, and lays itself out
    # once a zone project opens.
    reopened = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, reopened)
    reopened.bind(None)
    reopened.bind(zone)
    qgis_app.processEvents()
    assert reopened.layout_buttons["split"].isChecked()
    table = reopened.table_dock
    assert table is not None and table.geometry().top() >= reopened.geometry().bottom()

    reopened.layout_buttons["tabs"].click()
    assert layout_setting.value(LAYOUT_SETTING) == "tabs"
    reopened.release_tools()


def test_the_panel_shows_and_highlights_the_fix_of_the_current_flag(
    accepted, panel, qgis_app
):
    # Back one item, to the accepted proposal.
    panel.body.setFocus()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Comma)
    qgis_app.processEvents()
    fix = panel.state["fix"]
    assert fix["labels"], "the current item is the accepted proposal"
    assert sorted(panel.zone.highlighted) == sorted(fix["labels"])
    assert fix["text"] in panel.fix_label.text()


def same_raw(labels, raw_id):
    return [f for f in labels.getFeatures() if f["raw_id"] == raw_id]


def long_kept_road(labels):
    """A kept road over 100 m long that is still in one piece."""
    return next(
        f
        for f in labels.getFeatures()
        if f["status"] == "kept"
        and f.geometry().length() > 100
        and len(same_raw(labels, f["raw_id"])) == 1
    )


def test_the_road_tools_cut_with_one_click_then_delete_and_keep_a_piece(
    zone, labels, canvas, panel
):
    road = long_kept_road(labels)
    line, raw_id = road.geometry(), road["raw_id"]

    def pieces():
        return sorted(
            (f["status"], plain(f["reason"])) for f in same_raw(labels, raw_id)
        )

    canvas.setExtent(line.boundingBox().buffered(50))
    panel.road("C")
    assert canvas.mapTool() is panel.tools["C"]
    panel._cut_at(line.interpolate(line.length() / 2).asPoint())
    cut = same_raw(labels, raw_id)
    assert len(cut) == 2
    assert abs(sum(f.geometry().length() for f in cut) - line.length()) < 1e-6
    assert canvas.mapTool() is panel.tools["P"]
    panel._pick_at(line.interpolate(line.length() / 4).asPoint())
    picked = labels.selectedFeatureIds()
    assert len(picked) == 1 and picked[0] in {f.id() for f in cut}
    assert [
        panel.delete_reason.itemData(i) for i in range(panel.delete_reason.count())
    ] == [
        "stub",
        "missing_reference_road",
        "invalid_car_reference_road",
        "identified_satellite_no_road",
        "duplicate",
        "replaced",
    ]
    assert [panel.add_reason.itemData(i) for i in range(panel.add_reason.count())] == [
        "gap",
        "additional_reference_road",
        "identified_satellite_road",
        "replaced",
    ]
    panel.delete_reason.setCurrentText("stub")
    panel.road("D")
    # The deleted piece takes the delete reason; the rest of the raw road still
    # lies on it, so it stays kept.
    assert pieces() == [("deleted", "stub"), ("kept", None)]
    panel.road("K")
    # Kept again, the piece is kept with no reason.
    assert pieces() == [("kept", None), ("kept", None)]
    labels.undoStack().undo()
    assert pieces() == [("deleted", "stub"), ("kept", None)]
    assert labels.commitChanges()
    assert sorted(
        stored(zone, "SELECT status, reason FROM labels WHERE raw_id = ?", raw_id)
    ) == [("deleted", "stub"), ("kept", None)]


def test_a_road_drawn_from_the_panel_takes_the_panels_add_reason(
    labels, panel, qgis_app
):
    """A road finished while drawing gets the panel's add reason when its form
    left it empty; one added otherwise is left alone."""
    ends = long_kept_road(labels).geometry().asPolyline()

    def drawn(reason=None):
        road = QgsFeature(labels.fields())
        road.setGeometry(QgsGeometry.fromPolylineXY([ends[0], ends[-1]]))
        road["status"], road["reason"] = "added", reason
        road["road_class"] = "Other Road"
        labels.addFeature(road)
        qgis_app.processEvents()
        return plain(labels.getFeature(road.id())["reason"])

    def new_road_reason():
        """The reason a new road's form starts on."""
        feat = QgsVectorLayerUtils.createFeature(
            labels, context=labels.createExpressionContext()
        )
        return plain(feat["reason"])

    # With no QGIS interface, as here, the Draw road button is off.
    assert not panel.road_buttons["L"].isEnabled()
    labels.startEditing()
    panel.add_reason.setCurrentText("additional_reference_road")
    panel._drawing = True
    panel._draw_default()
    # The form refuses an added road with no reason, so it starts on one.
    assert new_road_reason() == "additional_reference_road"
    assert drawn() == "additional_reference_road"
    assert drawn("identified_satellite_road") == "identified_satellite_road"
    panel._drawing = False
    panel._draw_default()
    assert new_road_reason() is None
    assert drawn() is None
    labels.rollBack()


# --- the Selected flag actions ----------------------------------------------


def first_proposal(panel) -> int:
    """Where the first proposal is in the panel's flag list."""
    return next(
        n for n, e in enumerate(panel.state["items"]) if e[1].endswith(" (proposal)")
    )


def test_the_selected_flag_keys_and_buttons_act_and_r_n_q_t_g_j_do_nothing(
    zone, panel, qgis_app
):
    def press(key):
        panel.body.setFocus()
        qgis_app.processEvents()
        QTest.keyClick(QApplication.focusWidget(), key)
        qgis_app.processEvents()

    def flags():
        return stored(zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid")

    def status(row):
        return stored(zone, "SELECT status FROM labels WHERE fid = ?", row)

    start = first_proposal(panel)
    panel._jump(start)
    proposal = panel.state["item"]
    assert proposal["kind"] == "proposal" and panel.state["index"] == start
    (row,) = stored(
        zone, "SELECT proposal_fid FROM flags WHERE fid = ?", proposal["fid"]
    )[0]
    before = flags()
    chip_before = panel.state["chip"]
    for key in (
        Qt.Key.Key_R,
        Qt.Key.Key_N,
        Qt.Key.Key_Q,
        Qt.Key.Key_T,
        Qt.Key.Key_G,
        Qt.Key.Key_J,
    ):
        press(key)
    assert flags() == before and panel.state["item"]["fid"] == proposal["fid"]
    assert panel.state["chip"] == chip_before
    assert not panel.undo_fix_button.isEnabled()

    # A accepts the proposal, marks it reviewed and moves on.
    press(Qt.Key.Key_A)
    assert status(row) == [("added",)]
    assert (proposal["fid"], 1, panel.annotator) in flags()
    assert panel.state["index"] == start + 1
    # Undo fix makes it a proposal again; X then rejects it.
    press(Qt.Key.Key_Comma)
    assert panel.undo_fix_button.isEnabled()
    panel.undo_fix_button.click()
    qgis_app.processEvents()
    assert status(row) == [("proposed",)]
    press(Qt.Key.Key_Comma)
    press(Qt.Key.Key_X)
    assert status(row) == []

    # V toggles a flag reviewed; the button says which way it goes.
    at = next(
        n
        for n, e in enumerate(panel.state["items"])
        if not e[1].endswith(" (proposal)")
    )
    fid = panel.state["items"][at][0]
    panel._jump(at)
    assert panel.buttons["V"].text() == "Mark reviewed (V)"
    press(Qt.Key.Key_V)
    assert (fid, 1, panel.annotator) in flags()
    panel._jump(at)
    assert panel.buttons["V"].text() == "Unmark reviewed (V)"
    panel.buttons["V"].click()
    qgis_app.processEvents()
    assert (fid, 0, panel.annotator) in flags()
    # The Apply fix button acts like A.
    panel._jump(at)
    panel.buttons["A"].click()
    qgis_app.processEvents()
    assert (fid, 1, panel.annotator) in flags()


# --- undo and redo -----------------------------------------------------------


def test_z_and_shift_z_undo_and_redo_the_panels_writes_only_with_panel_focus(
    zone, canvas, window, panel, qgis_app
):
    def press(widget, key, modifier=Qt.KeyboardModifier.NoModifier):
        QTest.keyClick(widget, key, modifier)
        qgis_app.processEvents()

    def status(row):
        return stored(zone, "SELECT status FROM labels WHERE fid = ?", row)

    undo, redo = panel.undo_button, panel.redo_button
    assert (undo.text(), undo.isEnabled()) == ("Undo (Z)", False)
    assert (redo.text(), redo.isEnabled()) == ("Redo (Shift+Z)", False)
    fired = window_shortcuts(window, ["Z", "Shift+Z"])
    proposal = panel.state["item"]
    (row,) = stored(
        zone, "SELECT proposal_fid FROM flags WHERE fid = ?", proposal["fid"]
    )[0]
    panel.body.setFocus()
    qgis_app.processEvents()
    press(QApplication.focusWidget(), Qt.Key.Key_A)
    assert status(row) == [("added",)]
    assert (undo.text(), undo.isEnabled()) == (
        f"Undo: apply fix on #{proposal['fid']}",
        True,
    )

    # With the map focused, Z is QGIS's, and the panel's history is untouched.
    canvas.setFocus()
    qgis_app.processEvents()
    press(canvas, Qt.Key.Key_Z)
    assert fired == ["Z"] and status(row) == [("added",)]

    panel.body.setFocus()
    qgis_app.processEvents()
    press(QApplication.focusWidget(), Qt.Key.Key_Z)
    assert status(row) == [("proposed",)]
    assert panel.state["item"]["fid"] == proposal["fid"]
    assert (undo.text(), undo.isEnabled()) == ("Undo (Z)", False)
    assert (redo.text(), redo.isEnabled()) == (
        f"Redo: apply fix on #{proposal['fid']}",
        True,
    )
    press(QApplication.focusWidget(), Qt.Key.Key_Z, Qt.KeyboardModifier.ShiftModifier)
    assert status(row) == [("added",)]
    assert undo.text() == f"Undo: apply fix on #{proposal['fid']}"
    assert not redo.isEnabled()

    # The buttons do the same as the keys.
    undo.click()
    qgis_app.processEvents()
    assert status(row) == [("proposed",)]
    redo.click()
    qgis_app.processEvents()
    assert status(row) == [("added",)]
    assert fired == ["Z"]


def test_ctrl_z_still_undoes_a_hand_edit_in_labels_with_panel_focus(
    zone, labels, window, panel, qgis_app
):
    # QGIS binds Ctrl+Z window-wide to the active layer's own undo.
    ctrl_z = QAction("Undo", window)
    ctrl_z.setShortcut("Ctrl+Z")
    ctrl_z.triggered.connect(labels.undoStack().undo)
    window.addAction(ctrl_z)
    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_V)
    qgis_app.processEvents()
    label = panel.undo_button.text()
    assert label.startswith("Undo: #")
    road = long_kept_road(labels)
    labels.startEditing()
    # One edit, as the attribute form makes it, with the defaults it sets.
    labels.beginEditCommand("hand edit")
    labels.changeAttributeValue(
        road.id(), labels.fields().indexOf("status"), "modified"
    )
    labels.endEditCommand()
    assert labels.getFeature(road.id())["status"] == "modified"

    QTest.keyClick(
        QApplication.focusWidget(), Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier
    )
    qgis_app.processEvents()

    assert labels.getFeature(road.id())["status"] == "kept"
    assert panel.undo_button.text() == label
    labels.rollBack()


def test_an_undo_refused_after_a_hand_edit_says_which_rows_changed(
    zone, labels, panel, qgis_app
):
    proposal = panel.state["item"]
    (row,) = stored(
        zone, "SELECT proposal_fid FROM flags WHERE fid = ?", proposal["fid"]
    )[0]
    panel.buttons["A"].click()
    qgis_app.processEvents()
    # A hand edit on the accepted road, saved by the undo's request.
    labels.startEditing()
    labels.changeAttributeValue(row, labels.fields().indexOf("reason"), "misalignment")

    panel.undo_button.click()
    qgis_app.processEvents()

    assert f"label {row}" in panel.status.text
    assert stored(zone, "SELECT status, reason FROM labels WHERE fid = ?", row) == [
        ("added", "misalignment")
    ]
    assert panel.undo_button.text() == f"Undo: apply fix on #{proposal['fid']}"


# --- chips ------------------------------------------------------------------


def test_chip_keys_step_through_zone_chips_zoom_outline_and_mark_reviews_flags(
    project, zone, canvas, panel, qgis_app
):
    def press(key):
        panel.body.setFocus()
        qgis_app.processEvents()
        QTest.keyClick(QApplication.focusWidget(), key)
        qgis_app.processEvents()

    tiles = project.mapLayer(TILES)
    chips_layer = project.mapLayer(CHIPS)
    kept = sorted(
        (f for f in tiles.getFeatures() if f["status"] == "kept"),
        key=lambda f: (f["row"], f["col"]),
    )
    tile_id = kept[0]["tile_id"]
    total_chips = 16 * len(kept)

    # Starts on the zone's north-west chip, outlined on the Chips layer.
    assert panel.state["chip"]["tile_id"] == tile_id
    assert panel.state["chip"]["chip"] == "A1"
    assert panel.state["progress"]["chips_total"] == total_chips
    assert panel.state["progress"]["chips_reviewed"] == 0
    assert chips_layer.selectedFeatureIds() == [panel.state["chip"]["fid"]]
    assert f"0/{total_chips} chips reviewed" in panel.progress_label.text()

    # ] steps forward and [ steps back through the service, zooming and outlining.
    press(Qt.Key.Key_BracketRight)
    assert panel.state["chip"]["chip"] == "B1"
    # The chip message leads; a warning that categories are not done follows.
    assert panel.status.text.startswith(f"Chip B1 of tile {tile_id}.")
    assert chips_layer.selectedFeatureIds() == [panel.state["chip"]["fid"]]
    assert canvas.extent().contains(QgsRectangle(*panel.state["chip"]["extent"]))
    press(Qt.Key.Key_BracketLeft)
    assert panel.state["chip"]["chip"] == "A1"
    assert chips_layer.selectedFeatureIds() == [panel.state["chip"]["fid"]]
    press(Qt.Key.Key_BracketLeft)
    assert panel.state["chip"]["chip"] == "A1"
    assert panel.status.text == "That is the zone's first chip."

    # Find a chip that holds an unreviewed flag (or proposal) and step to it.
    target_chip = None
    for step in range(total_chips):
        chip = panel.state["chip"]
        geom = chips_layer.getFeature(chip["fid"]).geometry()
        in_chip = [
            f.id()
            for lid in FLAG_LAYERS
            for f in project.mapLayer(lid).getFeatures()
            if not f["reviewed"] and geom.contains(f.geometry().pointOnSurface())
        ]
        if in_chip:
            target_chip = chip
            break
        press(Qt.Key.Key_BracketRight)
    assert target_chip is not None

    # H marks the chip reviewed, marks its unreviewed flags reviewed, rejects
    # pending proposals, and reports the counts.
    assert panel.chip_buttons["H"].text() == "Mark chip reviewed (H)"
    press(Qt.Key.Key_H)
    assert panel.state["chip"]["reviewed"] is True
    assert panel.state["progress"]["chips_reviewed"] == 1
    assert panel.chip_buttons["H"].text() == "Unmark chip (H)"
    assert panel.status.text.startswith(f"Chip {target_chip['chip']} reviewed: ")
    assert "flag" in panel.status.text and "proposal" in panel.status.text
    flags_after_mark = stored(
        zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid"
    )
    assert stored(
        zone,
        "SELECT reviewed, annotator FROM chips WHERE fid = ?",
        target_chip["fid"],
    ) == [(1, panel.annotator)]

    # Pressing H again unmarks only the chip; flags stay reviewed.
    press(Qt.Key.Key_H)
    assert panel.state["chip"]["reviewed"] is False
    assert panel.state["progress"]["chips_reviewed"] == 0
    assert panel.status.text == f"Chip {target_chip['chip']} unmarked."
    assert (
        stored(zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid")
        == flags_after_mark
    )

    # No <zone>_chips.gpkg side file is ever written.
    assert list(Path(zone.root).rglob("*_chips.gpkg")) == []


# --- the flag list ------------------------------------------------------------


def press_in(panel, qgis_app, key, modifier=Qt.KeyboardModifier.NoModifier):
    """Press ``key`` with focus in the panel, as an annotator does."""
    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), key, modifier)
    qgis_app.processEvents()


def pick(box, qgis_app, value):
    """Pick ``value`` in the panel's list ``box``, as an annotator does."""
    index = box.findData(value)
    box.setCurrentIndex(index)
    box.activated.emit(index)
    qgis_app.processEvents()


@pytest.fixture(autouse=True)
def chip_order_setting():
    """The annotator's remembered chip order, put back after each test."""
    settings = QgsSettings()
    saved = settings.value(CHIP_ORDER_SETTING)
    settings.remove(CHIP_ORDER_SETTING)
    yield settings
    if saved is None:
        settings.remove(CHIP_ORDER_SETTING)
    else:
        settings.setValue(CHIP_ORDER_SETTING, saved)


def test_the_flag_list_ticks_and_greys_reviewed_flags(panel, qgis_app):
    first = panel.state["items"][0]
    assert not panel.jump.itemText(0).endswith("✓")

    panel.buttons["V"].click()
    qgis_app.processEvents()

    fids = [e[0] for e in panel.state["items"]]
    at = fids.index(first[0])
    assert panel.state["items"][at][3] is True
    assert panel.jump.itemText(at) == f"1. {first[1]}, chip {first[4]} ✓"
    grey = panel.jump.itemData(at, Qt.ItemDataRole.ForegroundRole)
    assert QColor(grey) == REVIEWED_COLOUR
    assert panel.jump.itemData(1, Qt.ItemDataRole.ForegroundRole) is None
    assert not panel.jump.itemText(1).endswith("✓")


def test_the_scope_type_and_hide_reviewed_filters_narrow_the_flag_list(panel, qgis_app):
    everything = [e[0] for e in panel.state["items"]]
    panel.buttons["V"].click()
    qgis_app.processEvents()

    types = panel.filters["flag_type"]
    types.setCurrentIndex(types.findData("stub"))
    qgis_app.processEvents()
    stubs = panel.state["items"]
    assert stubs and all(e[2] == "stub" for e in stubs)
    assert panel.jump.count() == len(stubs) < len(everything)
    types.setCurrentIndex(0)

    panel.hide_reviewed.setChecked(True)
    qgis_app.processEvents()
    assert [e[0] for e in panel.state["items"]] == everything[1:]
    panel.hide_reviewed.setChecked(False)

    panel._send_chip("go_to_chip", fid=panel.state["item"]["chip_fid"])
    scope = panel.filters["scope"]
    scope.setCurrentIndex(scope.findData("chip"))
    qgis_app.processEvents()
    chip = panel.state["chip"]["chip"]
    in_chip = panel.state["items"]
    assert in_chip and all(e[4] == chip for e in in_chip)
    assert len(in_chip) < len(everything)
    assert panel.jump.count() == len(in_chip)


def test_comma_and_period_step_the_flag_list_and_brackets_follow_the_chip_order(
    panel, qgis_app
):
    listed = [e[0] for e in panel.state["items"]]
    press_in(panel, qgis_app, Qt.Key.Key_Period)
    assert panel.state["item"]["fid"] == listed[1]
    assert panel.jump.currentIndex() == 1
    press_in(panel, qgis_app, Qt.Key.Key_Comma)
    assert panel.state["item"]["fid"] == listed[0]
    press_in(panel, qgis_app, Qt.Key.Key_Comma)
    assert panel.status.text == "That is the list's first flag."
    # F is gone.
    press_in(panel, qgis_app, Qt.Key.Key_F)
    assert panel.state["item"]["fid"] == listed[0]

    # Snake rows by default: ] goes east along the zone's top row of chips.
    assert panel.chip_order.currentData() == "snake_rows"
    press_in(panel, qgis_app, Qt.Key.Key_BracketRight)
    assert panel.state["chip"]["chip"] == "B1"
    pick(panel.chip_order, qgis_app, "columns")
    while panel.status.text != "That is the zone's first chip.":
        press_in(panel, qgis_app, Qt.Key.Key_BracketLeft)
    assert panel.state["chip"]["chip"] == "A1"
    # Columns: ] goes south down the zone's first column of chips.
    press_in(panel, qgis_app, Qt.Key.Key_BracketRight)
    assert panel.state["chip"]["chip"] == "A2"


def test_the_chip_order_is_the_annotators_setting_and_survives_a_plugin_reload(
    zone, canvas, client, window, chip_order_setting, qgis_app
):
    first = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, first)
    first.bind(zone)
    pick(first.chip_order, qgis_app, "snake_columns")
    assert chip_order_setting.value(CHIP_ORDER_SETTING) == "snake_columns"
    # Never stored in the zone.
    assert b"snake_columns" not in Path(zone.gpkg).read_bytes()
    first.release_tools()
    window.removeDockWidget(first)

    reloaded = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, reloaded)
    reloaded.bind(zone)
    qgis_app.processEvents()
    try:
        assert reloaded.chip_order.currentData() == "snake_columns"
        reloaded.chip_key("]")
        assert reloaded.state["chip"]["chip"] == "A2"
    finally:
        reloaded.release_tools()


def test_go_to_chip_in_the_right_click_menu_makes_that_chip_current_and_leaves_the_map(
    project, canvas, panel, qgis_app
):
    chips_layer = project.mapLayer(CHIPS)
    assert panel.state["chip"]["chip"] == "A1"
    c1 = next(f for f in chips_layer.getFeatures() if f["chip"] == "C1")
    middle = c1.geometry().centroid().asPoint()
    canvas.setExtent(
        QgsRectangle(
            middle.x() - 300, middle.y() - 300, middle.x() + 300, middle.y() + 300
        )
    )
    qgis_app.processEvents()
    view = canvas.extent()

    menu = context_menu_at(canvas, middle)
    assert menu_labels(menu)[-1] == "Go to chip C1"
    panel.view_buttons["NGI aerial"].click()
    routine = panel.status.text
    menu.hovered.emit(menu.actions()[-1])
    assert (panel.status.kind, panel.status.text) == (
        KIND_HINT,
        (
            "Make this chip the current chip in the review panel and keep the map "
            "in place."
        ),
    )
    QApplication.sendEvent(menu, QEvent(QEvent.Type.Leave))
    assert (panel.status.kind, panel.status.text) == (KIND_INFO, routine)

    trigger_menu(canvas, middle, "Go to chip C1", qgis_app)
    assert panel.state["chip"]["chip"] == "C1"
    assert panel.chip_details["chip"].text() == "C1"
    assert chips_layer.selectedFeatureIds() == [c1.id()]
    assert canvas.extent() == view

    # ] and [ step from the chip picked, in the chip order (snake rows).
    panel.chip_key("]")
    assert panel.state["chip"]["chip"] == "D1"
    trigger_menu(canvas, middle, "Go to chip C1", qgis_app)
    panel.chip_key("[")
    assert panel.state["chip"]["chip"] == "B1"
    # H marks the chip picked.
    trigger_menu(canvas, middle, "Go to chip C1", qgis_app)
    panel.chip_key("H")
    assert panel.state["chip"]["chip"] == "C1"
    assert panel.state["chip"]["reviewed"] is True

    # With the chip outlines hidden there is no chip under the cursor.
    chips_node = project.layerTreeRoot().findLayer(CHIPS)
    chips_node.setItemVisibilityChecked(False)
    qgis_app.processEvents()
    assert "Go to chip C1" not in menu_labels(context_menu_at(canvas, middle))


# --- go to next flag after an action -------------------------------------------


@pytest.fixture(autouse=True)
def next_flag_setting():
    """The annotator's remembered auto-next choice, cleared for each test and
    put back after it."""
    settings = QgsSettings()
    saved = settings.value(NEXT_FLAG_SETTING)
    settings.remove(NEXT_FLAG_SETTING)
    yield settings
    if saved is None:
        settings.remove(NEXT_FLAG_SETTING)
    else:
        settings.setValue(NEXT_FLAG_SETTING, saved)


def test_with_go_to_next_flag_off_the_flag_actions_stay_and_the_moves_still_step(
    zone, panel, qgis_app
):
    auto_next = panel.next_flag_after_action
    assert panel.sections["Flags"].isAncestorOf(auto_next)
    assert auto_next.text() == "Go to next flag after an action"
    assert auto_next.isChecked()
    assert auto_next.toolTip()
    auto_next.click()
    assert not auto_next.isChecked()

    def proposal_row(fid):
        return stored(zone, "SELECT proposal_fid FROM flags WHERE fid = ?", fid)[0][0]

    def status(row):
        return stored(zone, "SELECT status FROM labels WHERE fid = ?", row)

    start = first_proposal(panel)
    panel._jump(start)
    proposal = panel.state["item"]["fid"]
    row = proposal_row(proposal)

    # A (key) accepts and stays.
    press_in(panel, qgis_app, Qt.Key.Key_A)
    assert status(row) == [("added",)]
    assert panel.state["item"]["fid"] == proposal
    # Undo fix (button) stays.
    panel.undo_fix_button.click()
    qgis_app.processEvents()
    assert status(row) == [("proposed",)]
    assert panel.state["item"]["fid"] == proposal
    # Apply fix (button) stays, then Undo fix again.
    panel.buttons["A"].click()
    qgis_app.processEvents()
    assert status(row) == [("added",)]
    assert panel.state["item"]["fid"] == proposal
    panel.undo_fix_button.click()
    qgis_app.processEvents()
    # X (key) rejects and stays.
    press_in(panel, qgis_app, Qt.Key.Key_X)
    assert status(row) == []
    assert panel.state["item"]["fid"] == proposal

    # V (key and button) toggles reviewed and stays.
    at = next(
        n
        for n, e in enumerate(panel.state["items"])
        if not e[1].endswith(" (proposal)")
    )
    panel._jump(at)
    flag = panel.state["item"]["fid"]
    press_in(panel, qgis_app, Qt.Key.Key_V)
    assert stored(zone, "SELECT reviewed FROM flags WHERE fid = ?", flag) == [(1,)]
    assert panel.state["item"]["fid"] == flag
    panel.buttons["V"].click()
    qgis_app.processEvents()
    assert stored(zone, "SELECT reviewed FROM flags WHERE fid = ?", flag) == [(0,)]
    assert panel.state["item"]["fid"] == flag

    # , and . still step the flag list.
    listed = [e[0] for e in panel.state["items"]]
    here = listed.index(flag)
    press_in(panel, qgis_app, Qt.Key.Key_Period)
    assert panel.state["item"]["fid"] == listed[here + 1]
    press_in(panel, qgis_app, Qt.Key.Key_Comma)
    assert panel.state["item"]["fid"] == flag

    # The Reject button stays too, on another proposal.
    other = next(
        n
        for n, e in enumerate(panel.state["items"])
        if e[1].endswith(" (proposal)") and e[0] != proposal
    )
    panel._jump(other)
    second = panel.state["item"]["fid"]
    panel.buttons["X"].click()
    qgis_app.processEvents()
    assert status(proposal_row(second)) == []
    assert panel.state["item"]["fid"] == second


def test_with_go_to_next_flag_on_the_flag_actions_move_on(zone, panel, qgis_app):
    assert panel.next_flag_after_action.isChecked()
    listed = [e[0] for e in panel.state["items"]]
    start = first_proposal(panel)
    panel._jump(start)
    press_in(panel, qgis_app, Qt.Key.Key_A)
    assert panel.state["index"] == start + 1
    press_in(panel, qgis_app, Qt.Key.Key_Comma)
    panel.undo_fix_button.click()
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] != listed[start]
    panel._jump(start)
    panel.buttons["X"].click()
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] != listed[start]
    at = next(
        n
        for n, e in enumerate(panel.state["items"])
        if not e[1].endswith(" (proposal)")
    )
    panel._jump(at)
    flag = panel.state["item"]["fid"]
    panel.buttons["V"].click()
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] != flag


def test_go_to_next_flag_is_the_annotators_setting_and_survives_a_plugin_reload(
    zone, canvas, client, window, next_flag_setting, qgis_app
):
    first = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, first)
    first.bind(zone)
    first.next_flag_after_action.click()
    assert next_flag_setting.value(NEXT_FLAG_SETTING, type=bool) is False
    first.release_tools()
    window.removeDockWidget(first)

    reloaded = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, reloaded)
    reloaded.bind(zone)
    qgis_app.processEvents()
    try:
        assert not reloaded.next_flag_after_action.isChecked()
        flag = reloaded.state["item"]["fid"]
        reloaded.buttons["V"].click()
        qgis_app.processEvents()
        assert reloaded.state["item"]["fid"] == flag
        reloaded.next_flag_after_action.click()
        assert next_flag_setting.value(NEXT_FLAG_SETTING, type=bool) is True
    finally:
        reloaded.release_tools()


# --- the road label base switch ----------------------------------------------------


def version_of(layer) -> str:
    """The version folder a layer reads, or '' for one outside the versions."""
    folder = os.path.basename(os.path.dirname(layer.source().split("|")[0]))
    return folder if folder in ("cdngi", "overture") else ""


def looks(project):
    """Per zone layer, its version folder and what the annotator sees of it:
    renderer, categories and each field's edit widget."""
    out = {}
    for layer in project.mapLayers().values():
        if not isinstance(layer, QgsVectorLayer) or not version_of(layer):
            continue
        renderer = layer.renderer()
        out[layer.id()] = {
            "renderer": renderer.type() if renderer else None,
            "categories": [c.value() for c in renderer.categories()]
            if hasattr(renderer, "categories")
            else None,
            "widgets": [
                layer.editorWidgetSetup(i).type() for i in range(len(layer.fields()))
            ],
        }
    return out


def pick_label_base(panel, qgis_app, label_base):
    """Pick ``label_base`` in the panel's list, as an annotator does."""
    index = panel.label_base.findData(label_base)
    panel.label_base.setCurrentIndex(index)
    panel.label_base.activated.emit(index)
    qgis_app.processEvents()


def test_switching_the_label_base_repoints_every_zone_layer_with_its_style_and_rebuilds_the_queue(
    project, zone, panel, client, qgis_app
):
    root = zone.root
    overture_gpkg = os.path.join(root, "overture", os.path.basename(zone.gpkg))
    # Work in the Overture version only, so its queue differs from CDNGI's.
    item = client.ask("state", overture_gpkg)["state"]["item"]
    client.ask(
        "mark_reviewed",
        overture_gpkg,
        fid=item["fid"],
        reviewed=True,
        annotator="Thandi",
    )
    cdngi_state = client.ask("state", zone.gpkg)["state"]
    before = looks(project)
    assert {version_of(project.mapLayer(i)) for i in before} == {"cdngi"}
    assert panel.label_base.currentData() == "cdngi" and panel.label_base.isEnabled()

    pick_label_base(panel, qgis_app, "overture")

    after = looks(project)
    assert after.keys() == before.keys()
    for layer_id in after:
        layer = project.mapLayer(layer_id)
        assert layer.isValid() and version_of(layer) == "overture", layer.name()
        assert after[layer_id] == before[layer_id], layer.name()
    with open(os.path.join(root, "label_base")) as f:
        assert f.read() == "overture\n"
    assert panel.zone.gpkg == overture_gpkg and panel.zone.label_base == "overture"
    assert panel.state == client.ask("state", overture_gpkg)["state"] != cdngi_state
    assert project.isDirty()
    # The road class list is the Overture version's.
    config = (
        project.mapLayer(LABELS)
        .editorWidgetSetup(project.mapLayer(LABELS).fields().indexOf("road_class"))
        .config()
    )
    assert [
        f["road_class"] for f in project.mapLayer(config["Layer"]).getFeatures()
    ] == [
        "residential",
        "unclassified",
        "primary",
    ]


def test_switching_saves_open_edits_into_the_version_they_were_made_in_and_back_again_keeps_them(
    project, zone, labels, panel, qgis_app
):
    kept = next(f.id() for f in labels.getFeatures() if f["status"] == "kept")
    labels.startEditing()
    labels.changeAttributeValue(kept, labels.fields().indexOf("status"), "modified")
    labels.changeAttributeValue(kept, labels.fields().indexOf("reason"), "moved")

    pick_label_base(panel, qgis_app, "overture")

    assert not labels.isEditable()
    assert stored(zone, "SELECT status, reason FROM labels WHERE fid = ?", kept) == [
        ("modified", "moved")
    ]
    pick_label_base(panel, qgis_app, "cdngi")
    assert version_of(labels) == "cdngi"
    assert (labels.getFeature(kept)["status"], labels.getFeature(kept)["reason"]) == (
        "modified",
        "moved",
    )


def test_a_switch_whose_open_edits_cannot_be_saved_stays_on_the_current_version(
    project, zone, labels, panel, qgis_app
):
    kept = next(f.id() for f in labels.getFeatures() if f["status"] == "kept")
    labels.startEditing()
    labels.changeAttributeValue(kept, labels.fields().indexOf("status"), "modified")
    labels.changeAttributeValue(kept, labels.fields().indexOf("reason"), "moved")
    # Another writer's exclusive lock makes the commit fail.
    lock = sqlite3.connect(zone.gpkg, isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        pick_label_base(panel, qgis_app, "overture")

        assert (
            panel.label_base.currentData() == "cdngi"
            and panel.zone.label_base == "cdngi"
        )
        assert {version_of(lyr) for lyr in project.mapLayers().values()} == {
            "cdngi",
            "",
        }
        with open(os.path.join(zone.root, "label_base")) as f:
            assert f.read().strip() == "cdngi"
        assert "could not be saved" in panel.status.text
    finally:
        lock.execute("ROLLBACK")
        lock.close()
        labels.rollBack()


def test_a_project_saved_on_the_other_version_opens_on_the_one_the_label_base_file_names(
    project, zone
):
    with open(os.path.join(zone.root, "label_base"), "w") as f:
        f.write("overture\n")

    followed = zone.follow_label_base_file()

    assert followed.label_base == "overture"
    assert {version_of(lyr) for lyr in project.mapLayers().values()} == {"overture", ""}


def test_the_chips_layer_follows_the_label_base_switch_to_each_versions_own_chips(
    project, panel, qgis_app
):
    chips_layer = project.mapLayer(CHIPS)
    assert version_of(chips_layer) == "cdngi"
    panel.chip_key("H")
    assert panel.state["progress"]["chips_reviewed"] == 1

    pick_label_base(panel, qgis_app, "overture")
    assert version_of(chips_layer) == "overture" and chips_layer.isValid()
    assert panel.state["progress"]["chips_reviewed"] == 0

    pick_label_base(panel, qgis_app, "cdngi")
    assert version_of(chips_layer) == "cdngi" and chips_layer.isValid()
    assert panel.state["progress"]["chips_reviewed"] == 1


def test_the_theme_keys_and_the_view_buttons_apply_the_map_themes(panel, qgis_app):
    project = panel.zone.project
    for key, name in THEME_KEYS.items():
        panel.body.setFocus()
        qgis_app.processEvents()
        QTest.keyClick(QApplication.focusWidget(), getattr(Qt.Key, f"Key_{key}"))
        qgis_app.processEvents()
        assert shown(project) == sorted(MAP_THEMES[name]), name
    for name in reversed(MAP_THEMES):
        panel.view_buttons[name].click()
        assert shown(project) == sorted(MAP_THEMES[name]), name


def test_s_is_left_to_qgis_while_the_panel_has_focus(window, panel, qgis_app):
    fired = window_shortcuts(window, "S")
    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_S)
    qgis_app.processEvents()
    assert fired == ["S"]


def test_moving_between_flags_leaves_the_layers_as_the_annotator_set_them(
    panel, qgis_app
):
    project = panel.zone.project
    panel.view_buttons["Final preview"].click()
    # And one more layer turned on by hand.
    project.layerTreeRoot().findLayer(FLAG_POINTS).setItemVisibilityChecked(True)
    before = shown(project)
    first = panel.state["index"]
    for key in (".", ".", ","):
        panel.buttons[key].click()
        qgis_app.processEvents()
    assert panel.state["index"] == first + 1
    assert shown(project) == before


def test_the_snapping_button_and_the_projects_snapping_follow_each_other(
    panel, qgis_app
):
    project = panel.zone.project
    button = panel.snapping
    assert not project.snappingConfig().enabled() and not button.isChecked()
    button.click()
    assert project.snappingConfig().enabled() and button.isChecked()
    # Turned off in QGIS itself, as the Snapping toolbar's magnet does.
    config = project.snappingConfig()
    config.setEnabled(False)
    project.setSnappingConfig(config)
    qgis_app.processEvents()
    assert not button.isChecked()
    config.setEnabled(True)
    project.setSnappingConfig(config)
    qgis_app.processEvents()
    assert button.isChecked()
    # Only the switch: the per-layer settings the project wrote stay.
    button.click()
    after = project.snappingConfig()
    assert not after.enabled()
    assert after.mode() == config.mode()
    assert {
        lyr.name(): s.enabled() for lyr, s in after.individualLayerSettings().items()
    } == {
        lyr.name(): s.enabled() for lyr, s in config.individualLayerSettings().items()
    }


def test_a_theme_leaves_a_layer_added_after_packaging_as_it_is(panel, qgis_app):
    """A scratch layer added by the annotator keeps its visibility across themes."""
    project = panel.zone.project
    extra = QgsVectorLayer("Polygon?crs=EPSG:32735", "Added later", "memory")
    project.addMapLayer(extra)
    for theme in ("Final preview", "NGI aerial"):
        panel.view_buttons[theme].click()
        assert "Added later" in shown(project), theme
    project.layerTreeRoot().findLayer(extra.id()).setItemVisibilityChecked(False)
    panel.view_buttons["Sentinel-2 RGB"].click()
    assert shown(project) == sorted(MAP_THEMES["Sentinel-2 RGB"])


# --- overlay toggles and preview handoff ------------------------------------


def test_roads_and_flags_toggles_control_their_layers_and_fix_highlight_independently(
    project, panel, qgis_app
):
    panel._jump(first_proposal(panel))
    fix_labels = sorted(panel.state["fix"]["labels"])
    assert fix_labels
    assert sorted(panel.zone.highlighted) == fix_labels
    assert panel.roads_toggle.isChecked() and panel.flags_toggle.isChecked()

    # Roads hides Labels, Raw labels, Reference roads, and the cyan fix highlight,
    # leaving Flags, Chips, Tiles, and imagery visible.
    panel.roads_toggle.click()
    qgis_app.processEvents()
    assert not panel.roads_toggle.isChecked()
    assert shown(project) == sorted(
        ["Flags (points)", "Flags (areas)", "Tiles", "Chips", "NGI aerial"]
    )
    assert panel.zone.highlighted == []

    # Flags hides Flags (points) and Flags (areas), leaving Chips, Tiles, and imagery.
    panel.flags_toggle.click()
    qgis_app.processEvents()
    assert not panel.flags_toggle.isChecked()
    assert shown(project) == sorted(["Tiles", "Chips", "NGI aerial"])

    # Imagery and chip outlines remain independently controllable.
    root = project.layerTreeRoot()
    root.findLayer(CHIPS).setItemVisibilityChecked(False)
    ngi = project.mapLayersByName("NGI aerial")[0]
    root.findLayer(ngi.id()).setItemVisibilityChecked(False)
    qgis_app.processEvents()

    panel.roads_toggle.click()
    panel.flags_toggle.click()
    qgis_app.processEvents()
    assert shown(project) == sorted(
        [
            "Flags (points)",
            "Flags (areas)",
            "Labels",
            "Raw labels",
            "Reference roads",
            "Tiles",
        ]
    )
    assert sorted(panel.zone.highlighted) == fix_labels

    # Hiding all road layers in QGIS's Layers panel updates the Roads toggle and
    # hides the cyan fix highlight; showing Labels restores both.
    for lid in (LABELS, RAW_LABELS, REFERENCE):
        root.findLayer(lid).setItemVisibilityChecked(False)
    qgis_app.processEvents()
    assert not panel.roads_toggle.isChecked()
    assert panel.zone.highlighted == []

    root.findLayer(LABELS).setItemVisibilityChecked(True)
    qgis_app.processEvents()
    assert panel.roads_toggle.isChecked()
    assert sorted(panel.zone.highlighted) == fix_labels


def test_overlay_settings_survive_navigation_and_imagery_view_switches(
    project, panel, qgis_app
):
    proposal_idx = first_proposal(panel)
    panel._jump(proposal_idx)
    fix_labels = sorted(panel.state["fix"]["labels"])
    assert fix_labels

    panel.roads_toggle.click()
    project.layerTreeRoot().findLayer(CHIPS).setItemVisibilityChecked(False)
    qgis_app.processEvents()
    expected_base = ["Flags (points)", "Flags (areas)", "Tiles"]
    assert shown(project) == sorted([*expected_base, "NGI aerial"])
    assert panel.zone.highlighted == []

    # Chip and flag navigation leave overlay visibility and hidden highlights alone.
    press_in(panel, qgis_app, Qt.Key.Key_Period)
    press_in(panel, qgis_app, Qt.Key.Key_Comma)
    press_in(panel, qgis_app, Qt.Key.Key_BracketRight)
    press_in(panel, qgis_app, Qt.Key.Key_BracketLeft)
    assert shown(project) == sorted([*expected_base, "NGI aerial"])
    assert panel.zone.highlighted == []

    # Switching among the three imagery views keeps Roads and Chips off and Flags on.
    for key, imagery in (
        (Qt.Key.Key_1, "Sentinel-2 RGB"),
        (Qt.Key.Key_3, "Sentinel-2 false colour"),
        (Qt.Key.Key_2, "NGI aerial"),
    ):
        press_in(panel, qgis_app, key)
        assert shown(project) == sorted([*expected_base, imagery]), imagery
        assert not panel.roads_toggle.isChecked()
        assert panel.flags_toggle.isChecked()
        assert panel.zone.highlighted == []

    # Flip to Roads on, Flags off, and switch imagery views again.
    panel.roads_toggle.click()
    panel.flags_toggle.click()
    qgis_app.processEvents()
    assert sorted(panel.zone.highlighted) == fix_labels
    roads_base = ["Labels", "Raw labels", "Reference roads", "Tiles"]
    for key, imagery in (
        (Qt.Key.Key_1, "Sentinel-2 RGB"),
        (Qt.Key.Key_3, "Sentinel-2 false colour"),
        (Qt.Key.Key_2, "NGI aerial"),
    ):
        press_in(panel, qgis_app, key)
        assert shown(project) == sorted([*roads_base, imagery]), imagery
        assert panel.roads_toggle.isChecked()
        assert not panel.flags_toggle.isChecked()
        assert sorted(panel.zone.highlighted) == fix_labels


def test_final_preview_controls_its_own_layers_and_leaving_it_restores_review_overlays(
    project, panel, qgis_app
):
    proposal_idx = first_proposal(panel)
    panel._jump(proposal_idx)
    fix_labels = sorted(panel.state["fix"]["labels"])
    assert fix_labels

    # Configure review overlays: Roads on, Flags off, Chips off.
    panel.flags_toggle.click()
    project.layerTreeRoot().findLayer(CHIPS).setItemVisibilityChecked(False)
    qgis_app.processEvents()
    assert sorted(panel.zone.highlighted) == fix_labels

    # Entering Final preview shows only Final preview + Sentinel-2 RGB and hides
    # the cyan fix highlight while preserving stored toggle states.
    press_in(panel, qgis_app, Qt.Key.Key_4)
    assert shown(project) == sorted(MAP_THEMES["Final preview"])
    assert panel.zone.highlighted == []
    assert not panel.roads_toggle.isEnabled() and not panel.flags_toggle.isEnabled()
    assert panel.roads_toggle.isChecked() and not panel.flags_toggle.isChecked()

    # Navigating flags while in Final preview keeps the preview layers and hides
    # the new flag's cyan fix highlight too.
    press_in(panel, qgis_app, Qt.Key.Key_Period)
    press_in(panel, qgis_app, Qt.Key.Key_Comma)
    assert shown(project) == sorted(MAP_THEMES["Final preview"])
    assert panel.zone.highlighted == []

    # Leaving Final preview restores the stored review overlays and cyan highlight.
    press_in(panel, qgis_app, Qt.Key.Key_3)
    assert shown(project) == sorted(
        ["Labels", "Raw labels", "Reference roads", "Tiles", "Sentinel-2 false colour"]
    )
    assert panel.roads_toggle.isEnabled() and panel.flags_toggle.isEnabled()
    assert panel.roads_toggle.isChecked() and not panel.flags_toggle.isChecked()
    assert sorted(panel.zone.highlighted) == fix_labels

    # Now flip to Roads off, Flags on; enter Final preview twice and leave to RGB.
    panel.roads_toggle.click()
    panel.flags_toggle.click()
    qgis_app.processEvents()
    assert panel.zone.highlighted == []

    panel.view_buttons["Final preview"].click()
    panel.view_buttons["Final preview"].click()
    qgis_app.processEvents()
    assert shown(project) == sorted(MAP_THEMES["Final preview"])

    panel.view_buttons["Sentinel-2 RGB"].click()
    qgis_app.processEvents()
    assert shown(project) == sorted(
        ["Flags (points)", "Flags (areas)", "Tiles", "Sentinel-2 RGB"]
    )
    assert not panel.roads_toggle.isChecked() and panel.flags_toggle.isChecked()
    assert panel.zone.highlighted == []


def test_custom_preview_handoff_preserves_review_overlays_and_handles_failed_activation(
    project, panel, qgis_app
):
    panel._jump(first_proposal(panel))
    fix_labels = sorted(panel.state["fix"]["labels"])
    assert fix_labels
    panel.flags_toggle.click()
    qgis_app.processEvents()
    before = shown(project)

    # A failed preview activation leaves the current review view intact.
    assert not panel.enter_preview("Graph preview", lambda: False)
    assert shown(project) == before
    assert panel.zone.active_preview is None
    assert panel.roads_toggle.isEnabled() and panel.flags_toggle.isEnabled()
    assert sorted(panel.zone.highlighted) == fix_labels

    # Successful custom preview activation hides review overlays & highlights.
    cleaned = []
    root = project.layerTreeRoot()

    def activate_graph():
        for node in root.findLayers():
            node.setItemVisibilityChecked(node.layerId() == S2_RGB)
        return True

    assert panel.enter_preview(
        "Graph preview", activate_graph, cleanup=lambda: cleaned.append("graph")
    )
    assert panel.zone.active_preview == "Graph preview"
    assert shown(project) == ["Sentinel-2 RGB"]
    assert panel.zone.highlighted == []
    assert not panel.roads_toggle.isEnabled() and not panel.flags_toggle.isEnabled()

    # Switching from custom preview to Final preview cleans up the custom preview
    # and keeps the original stored review overlay settings intact.
    panel.view_buttons["Final preview"].click()
    qgis_app.processEvents()
    assert cleaned == ["graph"]
    assert panel.zone.active_preview == "Final preview"
    assert shown(project) == sorted(MAP_THEMES["Final preview"])

    # Returning to a review view restores the original review overlays.
    panel.view_buttons["NGI aerial"].click()
    qgis_app.processEvents()
    assert panel.zone.active_preview is None
    assert shown(project) == before
    assert panel.roads_toggle.isEnabled() and panel.flags_toggle.isEnabled()
    assert panel.roads_toggle.isChecked() and not panel.flags_toggle.isChecked()
    assert sorted(panel.zone.highlighted) == fix_labels


def test_hiding_overlays_preserves_selections_keeps_flag_list_usable_and_skips_hidden_right_click_hits(
    project, zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    qgis_app.processEvents()
    flag_points = project.mapLayer(FLAG_POINTS)
    flag_areas = project.mapLayer(FLAG_AREAS)
    reference = project.mapLayer(REFERENCE)
    chips = project.mapLayer(CHIPS)

    stub_idx = next(n for n, e in enumerate(panel.state["items"]) if e[2] == "stub")
    panel._jump(stub_idx)
    stub_fid = panel.state["item"]["fid"]
    stub_pt = flag_points.getFeature(stub_fid).geometry().asPoint()
    ref_feat = max(reference.getFeatures(), key=lambda f: f.geometry().length())
    ref_mid = (
        ref_feat.geometry().interpolate(ref_feat.geometry().length() / 2).asPoint()
    )
    reference.selectByIds([ref_feat.id()])

    selected_labels_before = sorted(labels.selectedFeatureIds())
    selected_chips_before = list(chips.selectedFeatureIds())
    assert selected_labels_before and selected_chips_before
    assert selected(project, *FLAG_LAYERS) == [stub_fid]

    # Hiding Flags and Roads preserves selections on every hidden layer.
    panel.flags_toggle.click()
    panel.roads_toggle.click()
    qgis_app.processEvents()
    assert selected(project, *FLAG_LAYERS) == [stub_fid]
    assert sorted(labels.selectedFeatureIds()) == selected_labels_before
    assert reference.selectedFeatureIds() == [ref_feat.id()]
    assert chips.selectedFeatureIds() == selected_chips_before

    # While Roads is off, right-click skips hidden reference roads.
    canvas.setExtent(
        QgsRectangle(
            ref_mid.x() - 300, ref_mid.y() - 300, ref_mid.x() + 300, ref_mid.y() + 300
        )
    )
    qgis_app.processEvents()
    assert "Copy this road" not in menu_labels(context_menu_at(canvas, ref_mid))

    # Turn Roads back on while keeping Flags off: flag list stays usable.
    panel.roads_toggle.click()
    qgis_app.processEvents()
    assert "Copy this road" in menu_labels(context_menu_at(canvas, ref_mid))

    listed = [e[0] for e in panel.state["items"]]
    next_idx = (stub_idx + 1) % len(listed)
    panel._jump(next_idx)
    assert panel.state["item"]["fid"] == listed[next_idx]
    assert selected(project, *FLAG_LAYERS) == [listed[next_idx]]
    assert not panel.flags_toggle.isChecked()

    panel._jump(stub_idx)
    press_in(panel, qgis_app, Qt.Key.Key_V)
    assert stored(zone, "SELECT reviewed FROM flags WHERE fid = ?", stub_fid) == [(1,)]
    panel._jump(stub_idx)
    press_in(panel, qgis_app, Qt.Key.Key_V)
    assert stored(zone, "SELECT reviewed FROM flags WHERE fid = ?", stub_fid) == [(0,)]

    # Right-click menu skips hidden flags when Flags is off.
    canvas.setExtent(
        QgsRectangle(
            stub_pt.x() - 300, stub_pt.y() - 300, stub_pt.x() + 300, stub_pt.y() + 300
        )
    )
    qgis_app.processEvents()
    assert not any(
        text.startswith("Select flag #")
        for text in menu_labels(context_menu_at(canvas, stub_pt))
    )

    # Add an area flag; hiding only Flags (points) skips point flags but still
    # offers visible area flags.
    area_fid = add_area_flag(project, zone, panel, long_kept_road(labels))
    area_pt = flag_areas.getFeature(area_fid).geometry().pointOnSurface().asPoint()
    panel.flags_toggle.click()
    qgis_app.processEvents()
    project.layerTreeRoot().findLayer(FLAG_POINTS).setItemVisibilityChecked(False)
    qgis_app.processEvents()

    canvas.setExtent(
        QgsRectangle(
            stub_pt.x() - 300, stub_pt.y() - 300, stub_pt.x() + 300, stub_pt.y() + 300
        )
    )
    qgis_app.processEvents()
    assert f"Select flag #{stub_fid}" not in menu_labels(
        context_menu_at(canvas, stub_pt)
    )

    canvas.setExtent(
        QgsRectangle(
            area_pt.x() - 300, area_pt.y() - 300, area_pt.x() + 300, area_pt.y() + 300
        )
    )
    qgis_app.processEvents()
    assert f"Select flag #{area_fid}" in menu_labels(context_menu_at(canvas, area_pt))

    # Turning Flags on restores point-flag hits and keeps selections intact.
    project.layerTreeRoot().findLayer(FLAG_POINTS).setItemVisibilityChecked(True)
    qgis_app.processEvents()
    canvas.setExtent(
        QgsRectangle(
            stub_pt.x() - 300, stub_pt.y() - 300, stub_pt.x() + 300, stub_pt.y() + 300
        )
    )
    qgis_app.processEvents()
    assert f"Select flag #{stub_fid}" in menu_labels(context_menu_at(canvas, stub_pt))


def test_pick_and_cut_prompt_to_show_roads_when_roads_are_hidden(
    labels, canvas, panel, qgis_app
):
    road = long_kept_road(labels)
    line, raw_id = road.geometry(), road["raw_id"]
    mid = line.interpolate(line.length() / 2).asPoint()
    canvas.setExtent(line.boundingBox().buffered(50))
    other_fid = next(f.id() for f in labels.getFeatures() if f.id() != road.id())
    labels.selectByIds([other_fid])

    # When Roads is off, pressing C or P prompts the annotator to show Roads
    # and does not arm the map tool.
    panel.roads_toggle.click()
    qgis_app.processEvents()
    before_tool = canvas.mapTool()
    for key, qt_key in (("C", Qt.Key.Key_C), ("P", Qt.Key.Key_P)):
        press_in(panel, qgis_app, qt_key)
        assert canvas.mapTool() is before_tool
        assert not panel.road_buttons[key].isChecked()
        assert "Roads" in panel.status.text

        panel.road_buttons[key].click()
        assert canvas.mapTool() is before_tool
        assert not panel.road_buttons[key].isChecked()
        assert "Roads" in panel.status.text

    # If Cut was already armed and Roads is then hidden, clicking on the map
    # prompts instead of cutting.
    panel.roads_toggle.click()
    qgis_app.processEvents()
    panel.road("C")
    assert canvas.mapTool() is panel.tools["C"]
    panel.roads_toggle.click()
    qgis_app.processEvents()
    panel._cut_at(mid)
    assert len(same_raw(labels, raw_id)) == 1
    assert not labels.isModified()
    assert canvas.mapTool() is panel.tools["C"]
    assert "Roads" in panel.status.text

    # If Pick was armed and Roads is then hidden, clicking prompts and leaves
    # the existing Labels selection untouched.
    panel.roads_toggle.click()
    qgis_app.processEvents()
    panel.road("P")
    assert canvas.mapTool() is panel.tools["P"]
    labels.selectByIds([other_fid])
    panel.roads_toggle.click()
    qgis_app.processEvents()
    panel._pick_at(mid)
    assert labels.selectedFeatureIds() == [other_fid]
    assert "Roads" in panel.status.text

    # In Final preview, Labels is also hidden so Pick and Cut prompt too.
    panel.roads_toggle.click()
    qgis_app.processEvents()
    panel.view_buttons["Final preview"].click()
    qgis_app.processEvents()
    panel._pick_at(mid)
    assert labels.selectedFeatureIds() == [other_fid]
    assert "Roads" in panel.status.text

    # Leaving Final preview back to a review view with Roads on lets Pick and Cut work.
    panel.view_buttons["NGI aerial"].click()
    qgis_app.processEvents()
    panel._pick_at(mid)
    assert labels.selectedFeatureIds() == [road.id()]


def search(panel, qgis_app, text):
    panel.search.setText(text)
    QTest.keyClick(panel.search, Qt.Key.Key_Return)
    qgis_app.processEvents()


def selected(project, *layer_ids):
    return sorted(
        fid
        for layer_id in layer_ids
        for fid in project.mapLayer(layer_id).selectedFeatureIds()
    )


def bounds(project, layer_id, fid) -> QgsRectangle:
    return project.mapLayer(layer_id).getFeature(fid).geometry().boundingBox()


def last_flag(panel) -> int:
    """The fid of the flag last in the list, far from the current one."""
    return panel.state["items"][-1][0]


def test_a_search_zooms_to_and_selects_a_label_or_raw_label(
    project, zone, canvas, panel, qgis_app
):
    ((label,),) = stored(zone, "SELECT max(fid) FROM labels")
    search(panel, qgis_app, f"label {label}")
    assert selected(project, LABELS) == [label]
    assert canvas.extent().contains(bounds(project, LABELS, label))
    assert (panel.status.kind, panel.status.text) == (
        KIND_INFO,
        f"Selected label {label}.",
    )

    # raw takes the raw_id a report prints.
    ((raw_fid, raw_id),) = stored(
        zone, "SELECT fid, raw_id FROM raw_labels ORDER BY fid DESC LIMIT 1"
    )
    search(panel, qgis_app, f"raw {raw_id}")
    assert selected(project, RAW_LABELS) == [raw_fid]
    assert canvas.extent().contains(bounds(project, RAW_LABELS, raw_fid))

    view = canvas.extent()
    search(panel, qgis_app, "label 999999")
    assert panel.status.text == "No label 999999 in this zone"
    assert canvas.extent() == view


@pytest.mark.parametrize("typed", ["chip C3", "c3"])
def test_a_chip_found_by_name_becomes_the_current_chip(
    project, zone, canvas, panel, qgis_app, typed
):
    assert panel.state["chip"]["chip"] != "C3"
    search(panel, qgis_app, typed)
    chip = panel.state["chip"]
    assert chip["chip"] == "C3"
    assert panel.chip_details["chip"].text() == "C3"
    assert project.mapLayer(CHIPS).selectedFeatureIds() == [chip["fid"]]
    assert canvas.extent().contains(QgsRectangle(*chip["extent"]))
    assert panel.status.text == f"Chip C3 of tile {chip['tile_id']}."

    view = canvas.extent()
    search(panel, qgis_app, "Z9")
    assert panel.status.text == "No chip Z9 in this zone"
    assert panel.state["chip"]["chip"] == "C3"
    assert canvas.extent() == view


def test_a_flag_found_by_search_becomes_the_selected_flag(
    project, zone, canvas, panel, qgis_app
):
    fid = last_flag(panel)
    assert panel.state["item"]["fid"] != fid
    search(panel, qgis_app, f"flag {fid}")
    assert panel.state["item"]["fid"] == fid
    assert selected(project, *FLAG_LAYERS) == [fid]
    assert panel.status.kind == KIND_INFO
    assert f"#{fid}" in panel.status.text

    view = canvas.extent()
    search(panel, qgis_app, "flag 999999")
    assert panel.status.text == "No flag 999999 in this zone"
    assert panel.state["item"]["fid"] == fid
    assert canvas.extent() == view


def test_search_activates_a_flag_excluded_from_the_list(project, zone, panel, qgis_app):
    fid = last_flag(panel)
    panel.find("flag", fid)
    panel.act("V")
    panel.hide_reviewed.setChecked(True)
    panel.refresh()
    assert panel.state["item"]["fid"] != fid
    assert fid not in [entry[0] for entry in panel.state["items"]]

    point_layer = next(
        project.mapLayer(layer_id)
        for layer_id in FLAG_LAYERS
        if any(
            feature.id() == fid for feature in project.mapLayer(layer_id).getFeatures()
        )
    )
    point_layer.selectByIds([fid])
    assert "Its detector is hidden, or a filter leaves it out" in panel.status.text
    assert panel.state["item"]["fid"] != fid

    search(panel, qgis_app, f"flag {fid}")
    assert panel.state["item"]["fid"] == fid
    assert selected(project, *FLAG_LAYERS) == [fid]
    assert panel.jump.currentIndex() == -1
    assert panel.position_label.text() == "Outside the filtered list."
    panel.act("V")
    assert stored(zone, "SELECT reviewed FROM flags WHERE fid = ?", fid) == [(0,)]


def test_a_pasted_report_list_steps_forward_and_back_and_shows_its_place(
    project, zone, canvas, panel, qgis_app
):
    ((label,),) = stored(zone, "SELECT max(fid) FROM labels")
    ((raw_fid, raw_id),) = stored(
        zone, "SELECT fid, raw_id FROM raw_labels ORDER BY fid DESC LIMIT 1"
    )
    ((split_piece,),) = stored(zone, "SELECT min(fid) FROM labels")
    flag = last_flag(panel)
    # The lines as migrate-zones and check-zones print them, and typed ones.
    panel.paste.setPlainText(
        f"Not ready {zone.name}: label fid {label}: deleted row with reason "
        "'gap', which deleted rows do not allow (at 123.4, 567.8)\n"
        f"    - raw_id {raw_id}: split pieces overlap: fids {label} and {split_piece} share 2.0 m of it\n"
        f"flag {flag}\n"
        "tile fid 3: tile status differs from the rebuild\n"
    )
    QTest.mouseClick(panel.load_list, Qt.MouseButton.LeftButton)
    qgis_app.processEvents()
    assert panel.fid_place.text() == f"1 of 4: label {label}"
    assert selected(project, LABELS) == [label]

    QTest.mouseClick(panel.list_buttons["next"], Qt.MouseButton.LeftButton)
    assert panel.fid_place.text() == f"2 of 4: raw {raw_id}"
    assert selected(project, RAW_LABELS) == [raw_fid]
    panel.list_buttons["next"].click()
    assert panel.fid_place.text() == f"3 of 4: label {split_piece}"
    assert selected(project, LABELS) == [split_piece]
    panel.list_buttons["next"].click()
    assert panel.fid_place.text() == f"4 of 4: flag {flag}"
    assert panel.state["item"]["fid"] == flag
    assert not panel.list_buttons["next"].isEnabled()
    panel.list_buttons["previous"].click()
    assert panel.fid_place.text() == f"3 of 4: label {split_piece}"
    panel.list_buttons["previous"].click()
    assert panel.fid_place.text() == f"2 of 4: raw {raw_id}"

    # Kept across queue moves, dropped on clear and on a zone change.
    panel.refresh()
    assert panel.fid_place.text() == f"2 of 4: raw {raw_id}"
    panel.clear_list.click()
    assert panel.fid_place.text() == "" and panel.paste.toPlainText() == ""
    assert not panel.list_buttons["next"].isEnabled()
    panel.paste.setPlainText(f"label {label}")
    panel.load_list.click()
    panel.bind(zone)
    assert panel.fid_place.text() == ""


def test_typing_in_the_search_fields_does_not_run_panel_keys(window, panel, qgis_app):
    fired = window_shortcuts(window, "1")
    before = shown(panel.zone.project)
    for field in (panel.search, panel.paste):
        field.setFocus()
        qgis_app.processEvents()
        assert panel.focus_badge.text() == "Typing"
        assert panel.focus_badge.state == FOCUS_TYPING
        QTest.keyClicks(field, "1,.")
    assert panel.search.text() == "1,." and panel.paste.toPlainText() == "1,."
    assert shown(panel.zone.project) == before and fired == []


# --- selection following and right-click context menu -----------------------


def expected_roads(zone, fid: int) -> list[int]:
    """The labels fids belonging to flag ``fid``, read straight from the gpkg."""
    ((raw_ids, proposal_fid),) = stored(
        zone, "SELECT raw_ids, proposal_fid FROM flags WHERE fid = ?", fid
    )
    if proposal_fid is not None:
        return [
            r
            for (r,) in stored(
                zone, "SELECT fid FROM labels WHERE fid = ?", proposal_fid
            )
        ]
    if not raw_ids or not str(raw_ids).strip():
        return []
    ids = [int(r) for r in str(raw_ids).split(",")]
    placeholders = ", ".join("?" * len(ids))
    return [
        r
        for (r,) in stored(
            zone,
            f"SELECT fid FROM labels WHERE raw_id IN ({placeholders}) ORDER BY fid",
            *ids,
        )
    ]


def add_area_flag(project, zone, panel, label_row):
    """Insert a missing_reference_road area flag covering ``label_row`` and
    reload the queue so the test always has an area flag on FLAG_AREAS."""
    areas = project.mapLayer(FLAG_AREAS)
    feat = QgsFeature(areas.fields())
    feat.setGeometry(
        QgsGeometry.fromRect(label_row.geometry().boundingBox().buffered(15))
    )
    feat["flag_key"] = f"test:missing_reference_road:{label_row['raw_id']}@0,0"
    feat["type"] = "missing_reference_road"
    feat["detector"] = "missing_reference_road"
    feat["source"] = "reference"
    feat["raw_ids"] = str(label_row["raw_id"])
    feat["reviewed"] = False
    ok, added = areas.dataProvider().addFeatures([feat])
    assert ok
    areas.reload()
    panel.refresh()
    return added[0].id()


def test_selecting_one_flag_on_a_flags_layer_follows_it_and_selects_its_roads(
    project, zone, labels, canvas, panel, qgis_app
):
    flag_points = project.mapLayer(FLAG_POINTS)
    flag_areas = project.mapLayer(FLAG_AREAS)

    # Initial selection on bind: a proposal, so its proposal row is selected in Labels.
    first = panel.state["item"]
    assert first["kind"] == "proposal"
    assert sorted(labels.selectedFeatureIds()) == expected_roads(zone, first["fid"])

    # Pick a non-proposal point flag with roads and an area flag with roads.
    point_flags = [
        f.id()
        for f in flag_points.getFeatures()
        if f.id() != first["fid"] and expected_roads(zone, f.id())
    ]
    assert len(point_flags) >= 2
    area_fids = [f.id() for f in flag_areas.getFeatures()]
    if area_fids:
        area_fid = area_fids[0]
    else:
        area_fid = add_area_flag(project, zone, panel, long_kept_road(labels))

    view = canvas.extent()

    # Selecting one point flag makes it current and selects its rows in Labels,
    # without moving the map.
    flag_points.selectByIds([point_flags[0]])
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == point_flags[0]
    assert sorted(labels.selectedFeatureIds()) == expected_roads(zone, point_flags[0])
    assert canvas.extent() == view

    # Selecting one area flag while a point flag was current switches cleanly
    # to the area flag and selects its roads in Labels.
    flag_areas.selectByIds([area_fid])
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == area_fid
    assert selected(project, *FLAG_LAYERS) == [area_fid]
    assert sorted(labels.selectedFeatureIds()) == expected_roads(zone, area_fid)
    assert canvas.extent() == view

    # Selecting several flags leaves the selected flag as it was.
    flag_points.selectByIds(point_flags[:2])
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == area_fid

    # Clearing selection leaves the selected flag as it was.
    flag_points.removeSelection()
    flag_areas.removeSelection()
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == area_fid


def context_menu_at(canvas, point: QgsPointXY, menu: QMenu | None = None) -> QMenu:
    """Populate a right-click menu at map coordinate ``point`` through
    QGIS's ``contextMenuAboutToShow`` hook."""
    pixel = canvas.getCoordinateTransform().transform(point)
    event = QgsMapMouseEvent(
        canvas,
        QMouseEvent.Type.MouseButtonRelease,
        QPoint(round(pixel.x()), round(pixel.y())),
        Qt.MouseButton.RightButton,
        Qt.MouseButton.RightButton,
        Qt.KeyboardModifier.NoModifier,
    )
    if menu is None:
        menu = QMenu()
    canvas.contextMenuAboutToShow.emit(menu, event)
    return menu


def menu_labels(menu: QMenu) -> list[str]:
    return [a.text() for a in menu.actions() if not a.isSeparator()]


def go_to_chip_at(project, point: QgsPointXY) -> str:
    """The right-click menu's Go to chip item for the chip holding ``point``."""
    here = QgsGeometry.fromPointXY(point)
    (chip,) = [
        f["chip"]
        for f in project.mapLayer(CHIPS).getFeatures()
        if f.geometry().contains(here)
    ]
    return f"Go to chip {chip}"


def trigger_menu(canvas, point: QgsPointXY, label: str, qgis_app):
    menu = context_menu_at(canvas, point)
    action = next(a for a in menu.actions() if a.text() == label)
    action.trigger()
    qgis_app.processEvents()


def add_test_flag(
    project,
    layer_id: str,
    geometry: QgsGeometry,
    *,
    key: str,
    flag_type: str,
    reviewed: bool = False,
    detector: str | None = None,
    source: str | None = None,
    raw_ids: str | None = None,
    proposal_fid: int | None = None,
) -> int:
    layer = project.mapLayer(layer_id)
    feature = QgsFeature(layer.fields())
    feature.setGeometry(geometry)
    feature["flag_key"] = key
    feature["type"] = flag_type
    feature["detector"] = detector or flag_type
    feature["source"] = source or (
        "reference"
        if flag_type
        in (
            "additional_reference_road",
            "missing_reference_road",
            "invalid_car_reference_road",
        )
        else "labels"
    )
    if raw_ids is not None:
        feature["raw_ids"] = raw_ids
    if proposal_fid is not None:
        feature["proposal_fid"] = proposal_fid
    feature["reviewed"] = reviewed
    ok, (added,) = layer.dataProvider().addFeatures([feature])
    assert ok
    # Two QGIS layers share the flags table, so alternating provider inserts
    # leaves GDAL's cached feature_count stale unless we reset it.
    gpkg = layer.source().split("|")[0]
    with sqlite3.connect(gpkg) as con:
        con.execute(
            "UPDATE gpkg_ogr_contents SET feature_count = NULL WHERE table_name = 'flags'"
        )
    for lid in FLAG_LAYERS:
        project.mapLayer(lid).reload()
    return added.id()


class StandInInterface:
    """The parts of QGIS's interface that Draw road and Select flags use:
    the active layer, and actions that switch the canvas's map tool."""

    def __init__(self, canvas):
        self.active = None
        self._actions = {}
        for name in ("select", "add feature"):
            tool = QgsMapTool(canvas)
            tool.setObjectName(name)
            action = QAction(name, canvas)
            action.triggered.connect(lambda _=False, t=tool: canvas.setMapTool(t))
            self._actions[name] = action

    def setActiveLayer(self, layer):  # QGIS's own name
        self.active = layer.id()
        return True

    def actionSelect(self):  # QGIS's own name
        return self._actions["select"]

    def actionAddFeature(self):  # QGIS's own name
        return self._actions["add feature"]


@pytest.fixture
def interface(canvas):
    return StandInInterface(canvas)


@pytest.fixture
def panel_in_qgis(zone, canvas, client, window, interface, qgis_app):
    """The panel with QGIS's interface behind it, bound to the zone."""
    panel = ReviewPanel(canvas, client, window, interface)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, panel)
    window.show()
    panel.bind(zone)
    qgis_app.processEvents()
    yield panel
    panel.release_tools()


def test_select_flags_starts_the_select_tool_on_the_current_flags_layer(
    project, zone, labels, canvas, interface, panel_in_qgis, qgis_app
):
    panel = panel_in_qgis
    area = add_area_flag(project, zone, panel, long_kept_road(labels))
    point = next(f.id() for f in project.mapLayer(FLAG_POINTS).getFeatures())
    view = canvas.extent()

    for layer_id, fid in ((FLAG_POINTS, point), (FLAG_AREAS, area)):
        project.mapLayer(layer_id).selectByIds([fid])
        qgis_app.processEvents()
        assert panel.state["item"]["fid"] == fid
        # Draw road leaves Labels active, with its own tool on the map.
        panel.road_buttons["L"].click()
        assert interface.active == LABELS

        panel.select_flags_button.click()
        assert interface.active == layer_id
        assert canvas.mapTool().objectName() == "select"
        assert not panel.road_buttons["L"].isChecked()
        assert selected(project, *FLAG_LAYERS) == [fid]
        assert canvas.extent() == view
    labels.rollBack()


def test_select_flags_uses_the_points_layer_when_no_flag_is_current(
    project, canvas, interface, panel_in_qgis, qgis_app
):
    panel = panel_in_qgis
    for layer_id in FLAG_LAYERS:
        layer = project.mapLayer(layer_id)
        reviewed = layer.fields().indexOf("reviewed")
        assert layer.dataProvider().changeAttributeValues(
            {f.id(): {reviewed: True} for f in layer.getFeatures()}
        )
    panel.hide_reviewed.setChecked(True)
    panel.refresh()
    qgis_app.processEvents()
    assert panel.state["item"] is None

    panel.select_flags_button.click()
    assert interface.active == FLAG_POINTS
    assert canvas.mapTool().objectName() == "select"


def test_select_flags_is_off_without_a_zone_or_qgis_interface(panel_in_qgis, panel):
    assert not panel.select_flags_button.isEnabled()
    assert panel_in_qgis.select_flags_button.isEnabled()
    panel_in_qgis.bind(None)
    assert not panel_in_qgis.select_flags_button.isEnabled()


def test_right_click_lists_every_flag_within_the_identify_radius(
    project, canvas, panel, qgis_app, monkeypatch
):
    center = project.mapLayer(CHIPS).extent().center()
    x, y = center.x() - 10000, center.y()
    canvas.setExtent(QgsRectangle(x - 300, y - 300, x + 300, y + 300))
    qgis_app.processEvents()

    area = add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x - 50, y - 50, x + 50, y + 50)),
        key="test:near-area",
        flag_type="missing_reference_road",
    )
    point = add_test_flag(
        project,
        FLAG_POINTS,
        QgsGeometry.fromPointXY(QgsPointXY(x + 64, y)),
        key="test:far-point",
        flag_type="stub",
    )
    add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x - 80, y + 60, x - 75, y + 65)),
        key="test:far-area",
        flag_type="missing_reference_road",
    )
    panel.refresh()

    monkeypatch.setattr(QgsMapTool, "searchRadiusMU", lambda _: 90.0)
    both = [f"Select stub #{point}", f"Select missing_reference_road #{area}"]
    # The far area's nearest corner is 96 map units from the centre.
    assert menu_labels(context_menu_at(canvas, QgsPointXY(x, y))) == both
    menu = context_menu_at(canvas, QgsPointXY(x, y))
    panel.view_buttons["NGI aerial"].click()
    routine = panel.status.text
    menu.hovered.emit(menu.actions()[0])
    assert (panel.status.kind, panel.status.text) == (
        KIND_HINT,
        "Select this flag in the review panel and keep the map in place.",
    )
    QApplication.sendEvent(menu, QEvent(QEvent.Type.Leave))
    assert (panel.status.kind, panel.status.text) == (KIND_INFO, routine)
    # 71 units from the point and 85 from the area's edge.
    assert menu_labels(context_menu_at(canvas, QgsPointXY(x + 135, y))) == both
    assert menu_labels(context_menu_at(canvas, QgsPointXY(x + 150, y))) == [
        f"Select flag #{point}",
        "Apply fix (A)",
        "Mark reviewed (V)",
    ]
    assert menu_labels(context_menu_at(canvas, QgsPointXY(x + 160, y))) == []


def test_right_click_menu_lists_flags_with_labels_active_and_acts_without_moving(
    project, zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    qgis_app.processEvents()
    canvas.setCurrentLayer(labels)
    flag_points = project.mapLayer(FLAG_POINTS)
    flag_areas = project.mapLayer(FLAG_AREAS)

    # Proposal on FLAG_POINTS, the selected flag.
    panel._jump(first_proposal(panel))
    proposal = panel.state["item"]
    assert proposal["kind"] == "proposal"
    proposal_fid = proposal["fid"]
    (proposal_row,) = stored(
        zone, "SELECT proposal_fid FROM flags WHERE fid = ?", proposal_fid
    )[0]
    proposal_pt = flag_points.getFeature(proposal_fid).geometry().asPoint()

    # Non-proposal point flag with roads (a stub).
    stub_fid = next(e[0] for e in panel.state["items"] if e[2] == "stub")
    stub_pt = flag_points.getFeature(stub_fid).geometry().asPoint()

    # Non-proposal area flag on FLAG_AREAS whose road lies wholly inside it.
    area_road = long_kept_road(labels)
    area_fid = add_area_flag(project, zone, panel, area_road)
    area_box = flag_areas.getFeature(area_fid).geometry().boundingBox()
    point_geoms = [f.geometry() for f in flag_points.getFeatures()]
    area_pt = max(
        (
            QgsPointXY(x, y)
            for x in (
                area_box.xMinimum() + 2,
                area_box.center().x(),
                area_box.xMaximum() - 2,
            )
            for y in (
                area_box.yMinimum() + 2,
                area_box.center().y(),
                area_box.yMaximum() - 2,
            )
        ),
        key=lambda pt: min(
            g.distance(QgsGeometry.fromPointXY(pt)) for g in point_geoms
        ),
    )

    def center_on(pt: QgsPointXY):
        canvas.setExtent(
            QgsRectangle(pt.x() - 300, pt.y() - 300, pt.x() + 300, pt.y() + 300)
        )
        qgis_app.processEvents()
        return canvas.extent()

    # Point flag on a reference road: lists both the flag actions and Copy this road.
    view = center_on(stub_pt)
    assert canvas.currentLayer() is labels
    assert menu_labels(context_menu_at(canvas, stub_pt)) == [
        f"Select flag #{stub_fid}",
        "Apply fix (A)",
        "Mark reviewed (V)",
        "Copy this road",
        go_to_chip_at(project, stub_pt),
    ]
    trigger_menu(canvas, stub_pt, f"Select flag #{stub_fid}", qgis_app)
    assert panel.state["item"]["fid"] == stub_fid
    assert sorted(labels.selectedFeatureIds()) == expected_roads(zone, stub_fid)
    assert canvas.extent() == view

    trigger_menu(canvas, stub_pt, "Mark reviewed (V)", qgis_app)
    assert panel.state["item"]["fid"] == stub_fid
    assert panel.state["item"]["reviewed"] is True
    assert canvas.extent() == view
    assert menu_labels(context_menu_at(canvas, stub_pt)) == [
        f"Select flag #{stub_fid}",
        "Apply fix (A)",
        "Unmark reviewed (V)",
        "Copy this road",
        go_to_chip_at(project, stub_pt),
    ]
    trigger_menu(canvas, stub_pt, "Unmark reviewed (V)", qgis_app)
    assert panel.state["item"]["reviewed"] is False
    assert canvas.extent() == view

    panel.hide_reviewed.setChecked(True)
    view = center_on(stub_pt)
    trigger_menu(canvas, stub_pt, "Apply fix (A)", qgis_app)
    assert panel.state["item"]["fid"] == stub_fid
    assert panel.state["item"]["reviewed"] is True
    assert panel.state["item"]["fix_applied"] is True
    assert stub_fid not in [entry[0] for entry in panel.state["items"]]
    assert canvas.extent() == view
    panel.hide_reviewed.setChecked(False)

    # Area flag: Select flag #N, Apply fix, Mark reviewed.
    view = center_on(area_pt)
    assert canvas.currentLayer() is labels
    assert menu_labels(context_menu_at(canvas, area_pt)) == [
        f"Select flag #{area_fid}",
        "Apply fix (A)",
        "Mark reviewed (V)",
        go_to_chip_at(project, area_pt),
    ]
    trigger_menu(canvas, area_pt, f"Select flag #{area_fid}", qgis_app)
    assert panel.state["item"]["fid"] == area_fid
    assert sorted(labels.selectedFeatureIds()) == expected_roads(zone, area_fid)
    assert canvas.extent() == view

    trigger_menu(canvas, area_pt, "Apply fix (A)", qgis_app)
    assert panel.state["item"]["fid"] == area_fid
    assert panel.state["item"]["fix_applied"] is True
    assert canvas.extent() == view

    # Proposal near a reference road: lists flag actions and Copy this road.
    view = center_on(proposal_pt)
    assert canvas.currentLayer() is labels
    assert menu_labels(context_menu_at(canvas, proposal_pt)) == [
        f"Select flag #{proposal_fid}",
        "Apply fix (A)",
        "Reject (X)",
        "Mark reviewed (V)",
        "Copy this road",
        go_to_chip_at(project, proposal_pt),
    ]
    trigger_menu(canvas, proposal_pt, "Reject (X)", qgis_app)
    assert panel.state["item"]["fid"] == proposal_fid
    assert panel.state["item"]["rejected"] is True
    assert stored(zone, "SELECT status FROM labels WHERE fid = ?", proposal_row) == []
    assert labels.selectedFeatureIds() == []
    assert canvas.extent() == view

    trigger_menu(canvas, proposal_pt, "Apply fix (A)", qgis_app)
    assert panel.state["item"]["fid"] == proposal_fid
    assert panel.state["item"]["fix_applied"] is True
    assert stored(zone, "SELECT status FROM labels WHERE fid = ?", proposal_row) == [
        ("added",)
    ]
    assert labels.selectedFeatureIds() == []
    assert canvas.extent() == view

    # Empty space away from all flags adds no entries.
    far = QgsPointXY(proposal_pt.x() - 10_000, proposal_pt.y() - 10_000)
    center_on(far)
    assert menu_labels(context_menu_at(canvas, far)) == []


def test_mark_on_map_and_m_key_are_gone(window, canvas, panel, qgis_app):
    assert not hasattr(panel, "mark_button")
    assert not hasattr(panel, "mark")
    assert not hasattr(panel, "action_menu")
    assert "M" not in panel.tools
    assert not hasattr(panel.zone, "item_at")

    fired = window_shortcuts(window, "M")
    before_tool = canvas.mapTool()
    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_M)
    qgis_app.processEvents()
    assert fired == ["M"]
    assert canvas.mapTool() is before_tool


def test_o_key_and_button_copy_selected_reference_roads_and_refuse_repeat(
    project, zone, labels, canvas, window, panel, qgis_app
):
    reference = project.mapLayer(REFERENCE)
    assert isinstance(reference, QgsVectorLayer)
    assert panel.road_buttons["O"].text() == "Copy to labels (O)"

    before_count = labels.featureCount()
    before_view = canvas.extent()
    before_item = panel.state["item"]
    picked = next(
        feature.id()
        for feature in labels.getFeatures()
        if feature.id() not in panel.state["roads"]
    )
    labels.selectByIds([picked])

    # Pressing O with nothing selected on Reference roads refuses and writes nothing.
    reference.removeSelection()
    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_O)
    qgis_app.processEvents()
    assert labels.featureCount() == before_count
    assert "Reference roads" in panel.status.text

    # Select two reference roads and leave an unsaved hand edit on Labels.
    ref_features = list(reference.getFeatures())[:2]
    ref_fids = [f.id() for f in ref_features]
    reference.selectByIds(ref_fids)

    edited = next(labels.getFeatures())
    assert labels.startEditing()
    assert labels.changeAttributeValue(
        edited.id(), labels.fields().indexOf("surface"), "paved"
    )
    assert labels.isModified()

    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_O)
    qgis_app.processEvents()

    assert not labels.isModified()
    assert stored(zone, "SELECT surface FROM labels WHERE fid = ?", edited.id()) == [
        ("paved",)
    ]
    assert labels.featureCount() == before_count + 2
    assert canvas.extent() == before_view
    assert panel.state["item"] == before_item
    assert labels.selectedFeatureIds() == [picked]

    panel.chip_key("]")
    assert panel.state["item"]["fid"] == before_item["fid"]
    assert labels.selectedFeatureIds() == [picked]

    copied_rows = stored(
        zone,
        "SELECT label_fid, reference_fid, annotator FROM reference_copies ORDER BY fid",
    )
    assert [r[1] for r in copied_rows] == sorted(ref_fids)
    assert all(r[2] == panel.annotator for r in copied_rows)
    for label_fid, ref_fid, _ in copied_rows:
        feat = labels.getFeature(label_fid)
        assert feat.isValid()
        assert plain(feat["status"]) == "added"
        assert plain(feat["reason"]) == "additional_reference_road"
        assert plain(feat["data_source"]) == "overture"
        assert plain(feat["annotator"]) == panel.annotator
        assert feat.geometry().equals(reference.getFeature(ref_fid).geometry())

    # Clicking Copy to labels again for an already-copied road is refused.
    reference.selectByIds([ref_fids[0]])
    panel.road_buttons["O"].click()
    qgis_app.processEvents()
    assert labels.featureCount() == before_count + 2
    assert "already copied" in panel.status.text


def test_right_click_copy_this_road_works_with_labels_active_without_moving(
    project, zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    qgis_app.processEvents()
    canvas.setCurrentLayer(labels)

    reference = project.mapLayer(REFERENCE)
    assert isinstance(reference, QgsVectorLayer)
    ref_feat = max(reference.getFeatures(), key=lambda f: f.geometry().length())
    mid = ref_feat.geometry().interpolate(ref_feat.geometry().length() / 2).asPoint()

    canvas.setExtent(
        QgsRectangle(mid.x() - 300, mid.y() - 300, mid.x() + 300, mid.y() + 300)
    )
    qgis_app.processEvents()
    # Click a whole pixel: another reference road runs 0.75 m from this one,
    # closer than half a pixel, so expect the road nearest the click itself.
    pixel = canvas.getCoordinateTransform().transform(mid)
    mid = canvas.getCoordinateTransform().toMapCoordinates(
        round(pixel.x()), round(pixel.y())
    )
    here = QgsGeometry.fromPointXY(mid)
    ref_feat = min(
        reference.getFeatures(), key=lambda f: (f.geometry().distance(here), f.id())
    )
    view = canvas.extent()
    before_count = labels.featureCount()

    assert canvas.currentLayer() is labels
    assert "Copy this road" in menu_labels(context_menu_at(canvas, mid))

    trigger_menu(canvas, mid, "Copy this road", qgis_app)

    assert canvas.currentLayer() is labels
    assert canvas.extent() == view
    assert labels.featureCount() == before_count + 1
    copied = stored(
        zone,
        "SELECT label_fid, reference_fid, annotator FROM reference_copies",
    )
    assert len(copied) == 1
    label_fid, ref_fid, annotator = copied[0]
    assert ref_fid == ref_feat.id()
    assert annotator == panel.annotator
    feat = labels.getFeature(label_fid)
    assert feat.isValid()
    assert (
        plain(feat["status"]),
        plain(feat["reason"]),
        plain(feat["data_source"]),
    ) == ("added", "additional_reference_road", "overture")
    assert feat.geometry().equals(ref_feat.geometry())

    # Repeating on the same road refuses and writes nothing.
    trigger_menu(canvas, mid, "Copy this road", qgis_app)
    assert labels.featureCount() == before_count + 1
    assert "already copied" in panel.status.text


def press_o(panel, qgis_app):
    panel.body.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_O)
    qgis_app.processEvents()


def test_o_key_copies_roads_selected_on_reference_roads_all_classes(
    project, zone, labels, panel, qgis_app
):
    every = project.mapLayer(REFERENCE_ALL)
    assert isinstance(every, QgsVectorLayer)
    road = next(every.getFeatures())
    every.selectByIds([road.id()])
    before_count = labels.featureCount()

    press_o(panel, qgis_app)

    assert labels.featureCount() == before_count + 1
    ((label_fid, layer, ref_fid),) = stored(
        zone, "SELECT label_fid, reference_layer, reference_fid FROM reference_copies"
    )
    assert (layer, ref_fid) == ("reference_roads_all", road.id())
    feat = labels.getFeature(label_fid)
    assert (plain(feat["status"]), plain(feat["reason"])) == (
        "added",
        "additional_reference_road",
    )
    assert feat.geometry().equals(road.geometry())


def test_o_key_refuses_roads_selected_on_both_reference_layers(
    project, zone, labels, panel, qgis_app
):
    project.mapLayer(REFERENCE).selectByIds([1])
    project.mapLayer(REFERENCE_ALL).selectByIds([1])
    before_count = labels.featureCount()

    press_o(panel, qgis_app)

    assert labels.featureCount() == before_count
    assert "one reference layer" in panel.status.text


# --- Replace area (B) ---------------------------------------------------------


def secondary_road(labels):
    """The one Secondary Road label: a road at col 120 with nothing else
    within 100 m of its middle."""
    return next(f for f in labels.getFeatures() if f["road_class"] == "Secondary Road")


def screen_of(canvas, point: QgsPointXY) -> QPoint:
    pixel = canvas.getCoordinateTransform().transform(point)
    return QPoint(round(pixel.x()), round(pixel.y()))


def drag_box(canvas, qgis_app, start: QPoint, end: QPoint):
    """Drag a box on the map from ``start`` to ``end``, as an annotator does."""
    viewport = canvas.viewport()
    QTest.mousePress(viewport, Qt.MouseButton.LeftButton, pos=start)
    QTest.mouseMove(viewport, end)
    QTest.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=end)
    qgis_app.processEvents()


def around_secondary_road(canvas, labels, qgis_app) -> tuple[QPoint, QPoint]:
    """Screen corners of a 40 px box around the middle of the Secondary Road,
    with the map zoomed to it."""
    line = secondary_road(labels).geometry()
    canvas.setExtent(line.boundingBox().buffered(50))
    qgis_app.processEvents()
    middle = screen_of(canvas, line.interpolate(line.length() / 2).asPoint())
    offset = QPoint(20, 20)
    return middle - offset, middle + offset


def test_b_arms_a_box_tool_whose_drag_replaces_the_roads_and_puts_back_the_tool(
    project, zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    start, end = around_secondary_road(canvas, labels, qgis_app)
    road = secondary_road(labels)
    view = canvas.extent()
    item = panel.state["item"]
    panel.road("P")
    assert canvas.mapTool() is panel.tools["P"]
    edited = next(f for f in labels.getFeatures() if f.id() != road.id())
    assert labels.startEditing()
    assert labels.changeAttributeValue(
        edited.id(), labels.fields().indexOf("surface"), "paved"
    )

    press_in(panel, qgis_app, Qt.Key.Key_B)

    assert canvas.mapTool() is panel.tools["B"]
    assert panel.road_buttons["B"].isChecked()
    assert "Drag a box" in panel.status.text
    count = labels.featureCount()

    drag_box(canvas, qgis_app, start, end)

    assert stored(zone, "SELECT surface FROM labels WHERE fid = ?", edited.id()) == [
        ("paved",)
    ]
    assert not labels.isModified()
    assert stored(
        zone, "SELECT status, reason, annotator FROM labels WHERE fid = ?", road.id()
    ) == [("deleted", "replaced", panel.annotator)]
    ((label_fid, layer, annotator),) = stored(
        zone, "SELECT label_fid, reference_layer, annotator FROM reference_copies"
    )
    assert (layer, annotator) == ("reference_roads", panel.annotator)
    copied = labels.getFeature(label_fid)
    assert (plain(copied["status"]), plain(copied["reason"])) == ("added", "replaced")
    assert labels.featureCount() == count + 1
    assert plain(labels.getFeature(road.id())["status"]) == "deleted"
    assert panel.status.kind == KIND_SUCCESS
    assert panel.status.text.startswith(
        "Replaced the area: deleted 1 label road, added 1 reference road"
    )
    assert canvas.mapTool() is panel.tools["P"]
    assert not panel.road_buttons["B"].isChecked()
    assert canvas.extent() == view
    assert panel.state["item"] == item

    # One undo takes the whole replace back.
    press_in(panel, qgis_app, Qt.Key.Key_Z)
    assert stored(zone, "SELECT status FROM labels WHERE fid = ?", road.id()) == [
        ("kept",)
    ]
    assert stored(zone, "SELECT * FROM reference_copies") == []
    press_in(panel, qgis_app, Qt.Key.Key_Z, Qt.KeyboardModifier.ShiftModifier)
    assert stored(zone, "SELECT status FROM labels WHERE fid = ?", road.id()) == [
        ("deleted",)
    ]


def test_the_replace_button_arms_the_box_tool_and_a_click_writes_nothing(
    zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    start, _ = around_secondary_road(canvas, labels, qgis_app)
    assert panel.road_buttons["B"].text() == "Replace area (B)"
    count = labels.featureCount()

    panel.road_buttons["B"].click()
    assert canvas.mapTool() is panel.tools["B"]
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qgis_app.processEvents()
    # A straight-line drag has zero height and is also not a box.
    drag_box(canvas, qgis_app, start, start + QPoint(40, 0))

    assert labels.featureCount() == count
    assert stored(zone, "SELECT COUNT(*) FROM labels WHERE reason = 'replaced'") == [
        (0,)
    ]
    assert canvas.mapTool() is panel.tools["B"]


def test_a_box_over_no_roads_says_so_and_writes_nothing(
    zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    empty = panel.zone.project.mapLayer(TILES)
    # The tile with no roads: r1_c1, the last kept tile in the grid's south-east.
    tile = max(
        empty.getFeatures(),
        key=lambda f: (
            f.geometry().boundingBox().xMinimum(),
            -f.geometry().boundingBox().yMaximum(),
        ),
    )
    box = tile.geometry().boundingBox()
    canvas.setExtent(box)
    qgis_app.processEvents()
    middle = screen_of(canvas, box.center())
    count = labels.featureCount()

    panel.road("B")
    drag_box(canvas, qgis_app, middle - QPoint(20, 20), middle + QPoint(20, 20))

    assert labels.featureCount() == count
    assert panel.status.kind == KIND_ERROR
    assert "Nothing was written" in panel.status.text


def test_a_replace_refreshes_the_graph_preview(
    project, panel, canvas, labels, window, qgis_app
):
    window.resize(1200, 800)
    line = secondary_road(labels).geometry()
    x = line.boundingBox().xMinimum()
    # With its reference road gone, the box only deletes the label road, so
    # the graph loses its edges.
    reference = project.mapLayer(REFERENCE)
    on_line = [
        f.id()
        for f in reference.getFeatures()
        if all(abs(p.x() - x) < 1e-6 for p in f.geometry().asPolyline())
    ]
    assert on_line and reference.dataProvider().deleteFeatures(on_line)

    def secondary_edges():
        panel.view_buttons["Graph preview"].click()
        qgis_app.processEvents()
        edges = [
            f
            for f in canvas.layers()[1].getFeatures()
            if all(abs(p.x() - x) < 1e-6 for p in f.geometry().asPolyline())
        ]
        panel.view_buttons["NGI aerial"].click()
        qgis_app.processEvents()
        return edges

    assert secondary_edges()
    start, end = around_secondary_road(canvas, labels, qgis_app)
    panel.road("B")
    drag_box(canvas, qgis_app, start, end)

    assert panel.status.text.startswith("Replaced the area: deleted 1 label road")
    assert not secondary_edges()


def test_right_click_copy_this_road_on_reference_roads_all_classes(
    project, zone, labels, canvas, window, panel, qgis_app
):
    window.resize(1200, 800)
    qgis_app.processEvents()
    root = project.layerTreeRoot()
    root.findLayer(REFERENCE).setItemVisibilityChecked(False)
    root.findLayer(REFERENCE_ALL).setItemVisibilityChecked(True)
    every = project.mapLayer(REFERENCE_ALL)
    road = max(every.getFeatures(), key=lambda f: f.geometry().length())
    mid = road.geometry().interpolate(road.geometry().length() / 2).asPoint()
    canvas.setExtent(
        QgsRectangle(mid.x() - 300, mid.y() - 300, mid.x() + 300, mid.y() + 300)
    )
    qgis_app.processEvents()
    pixel = canvas.getCoordinateTransform().transform(mid)
    mid = canvas.getCoordinateTransform().toMapCoordinates(
        round(pixel.x()), round(pixel.y())
    )
    here = QgsGeometry.fromPointXY(mid)
    nearest = min(
        every.getFeatures(), key=lambda f: (f.geometry().distance(here), f.id())
    )

    trigger_menu(canvas, mid, "Copy this road", qgis_app)

    assert stored(
        zone, "SELECT reference_layer, reference_fid FROM reference_copies"
    ) == [("reference_roads_all", nearest.id())]


# --- Show selection highlight toggle ----------------------------------------


def grab_canvas(canvas, qgis_app) -> QImage:
    """Wait for ``canvas`` to finish painting and return its current image."""
    qgis_app.processEvents()
    canvas.waitWhileRendering()
    qgis_app.processEvents()
    image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
    painter = QPainter(image)
    canvas.render(painter)
    painter.end()
    return image


def render_canvas_layer(canvas, layer, extent, qgis_app) -> QImage:
    """Render ``layer`` on ``canvas`` at ``extent`` as the annotator sees it."""
    canvas.setLayers([layer])
    canvas.setExtent(extent)
    canvas.refresh()
    return grab_canvas(canvas, qgis_app)


def test_show_selection_highlight_hides_and_restores_selection_styling(
    project, zone, labels, canvas, window, panel, qgis_app
):
    toggle = panel.show_selection_highlight
    assert isinstance(toggle, QCheckBox)
    assert toggle.text() == "Show selection highlight"
    assert toggle.isChecked() and toggle.isEnabled()
    assert panel.sections["View"].isAncestorOf(toggle)
    assert canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)

    canvas.setFixedSize(140, 140)
    qgis_app.processEvents()
    canvas.setCachingEnabled(True)
    canvas.setCanvasColor(QColor(0, 0, 0))
    canvas.setSelectionColor(QColor(255, 255, 0))

    flag_points = project.mapLayer(FLAG_POINTS)
    flag_areas = project.mapLayer(FLAG_AREAS)
    chips = project.mapLayer(CHIPS)

    point_feat = next(flag_points.getFeatures())
    point_extent = point_feat.geometry().boundingBox().buffered(25)

    road_feat = long_kept_road(labels)
    road_mid = (
        road_feat.geometry().interpolate(road_feat.geometry().length() / 2).asPoint()
    )
    road_extent = QgsRectangle(
        road_mid.x() - 30, road_mid.y() - 30, road_mid.x() + 30, road_mid.y() + 30
    )

    area_fid = add_area_flag(project, zone, panel, road_feat)
    area_feat = flag_areas.getFeature(area_fid)
    area_extent = area_feat.geometry().boundingBox().buffered(10)

    chip_feat = next(chips.getFeatures())
    chip_extent = chip_feat.geometry().boundingBox().buffered(20)

    # Check each target layer independently (point flag, area flag with custom
    # outline, chip with custom outline, road) and confirm toggling immediately
    # repaints cached canvas output without a manual refresh or extent change.
    for name, layer, fid, extent in (
        ("point flag", flag_points, point_feat.id(), point_extent),
        ("area flag", flag_areas, area_fid, area_extent),
        ("chip", chips, chip_feat.id(), chip_extent),
        ("road", labels, road_feat.id(), road_extent),
    ):
        layer.removeSelection()
        zone.clear_highlights()
        unselected = render_canvas_layer(canvas, layer, extent, qgis_app)

        layer.selectByIds([fid])
        zone.clear_highlights()
        selected_on = render_canvas_layer(canvas, layer, extent, qgis_app)
        assert selected_on.size() == unselected.size()
        assert selected_on != unselected, f"{name} should show selection styling"

        # Turning off repaints immediately to the normal unselected styling.
        toggle.click()
        assert not toggle.isChecked()
        assert not canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)
        assert layer.selectedFeatureIds() == [fid], f"{name} lost selection ID"
        assert grab_canvas(canvas, qgis_app) == unselected, (
            f"{name} should immediately render with normal styling when toggle is off"
        )

        # Turning back on immediately restores selection styling (including custom outlines).
        toggle.click()
        assert toggle.isChecked()
        assert canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)
        assert layer.selectedFeatureIds() == [fid], f"{name} lost selection ID"
        assert grab_canvas(canvas, qgis_app) == selected_on, (
            f"{name} should immediately restore selection styling when toggle is on"
        )


def test_hiding_selection_highlight_preserves_selection_table_editing_and_fix_overlay(
    project, zone, labels, canvas, window, panel, browser, qgis_app
):
    # Open Split layout so the docked Labels attribute table (ShowSelected) is live.
    panel.layout_buttons["split"].click()
    qgis_app.processEvents()
    table_view = panel.table_dock.findChild(QgsDualView)
    assert table_view is not None

    # Ensure we start on a flag that has a proposed fix highlight.
    panel._jump(first_proposal(panel))
    qgis_app.processEvents()
    first_item = panel.state["item"]
    first_fix = panel.state["fix"]
    assert first_fix and first_fix["labels"]
    assert sorted(panel.zone.highlighted) == sorted(first_fix["labels"])
    assert panel.zone._highlights and all(h.isVisible() for h in panel.zone._highlights)

    before_flags = selected(project, *FLAG_LAYERS)
    before_chips = selected(project, CHIPS)
    before_labels = selected(project, LABELS)
    before_item_text = panel.flag_details["flag"].text()
    before_fix_text = panel.fix_label.text()
    before_chip_text = panel.chip_details["chip"].text()
    assert before_flags and before_chips and before_labels
    assert table_view.filteredFeatureCount() == len(before_labels)

    # Turn Show selection highlight OFF.
    panel.show_selection_highlight.click()
    qgis_app.processEvents()
    assert not panel.show_selection_highlight.isChecked()
    assert not canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)

    # Existing selections, attribute table, panel summaries, and cyan fix overlay stay.
    assert selected(project, *FLAG_LAYERS) == before_flags
    assert selected(project, CHIPS) == before_chips
    assert selected(project, LABELS) == before_labels
    assert table_view.filteredFeatureCount() == len(before_labels)
    assert panel.flag_details["flag"].text() == before_item_text
    assert panel.fix_label.text() == before_fix_text
    assert panel.chip_details["chip"].text() == before_chip_text
    assert sorted(panel.zone.highlighted) == sorted(first_fix["labels"])
    assert panel.zone._highlights and all(h.isVisible() for h in panel.zone._highlights)

    # Pick a different road while the toggle is OFF: selection, attribute table,
    # and road editing tools (D / K) all work normally.
    road = long_kept_road(labels)
    mid = road.geometry().interpolate(road.geometry().length() / 2).asPoint()
    panel.road("P")
    canvas.setExtent(
        QgsRectangle(mid.x() - 100, mid.y() - 100, mid.x() + 100, mid.y() + 100)
    )
    qgis_app.processEvents()
    panel._pick_at(mid)
    qgis_app.processEvents()
    assert labels.selectedFeatureIds() == [road.id()]
    assert table_view.filteredFeatureCount() == 1

    panel.road("D")
    qgis_app.processEvents()
    assert labels.getFeature(road.id())["status"] == "deleted"
    panel.road("K")
    qgis_app.processEvents()
    assert labels.getFeature(road.id())["status"] == "kept"

    # Select another flag (a stub with a fix highlight) while the toggle is OFF.
    stub_fid = next(
        e[0]
        for e in panel.state["items"]
        if e[2] == "stub" and e[0] != first_item["fid"]
    )
    flag_points = project.mapLayer(FLAG_POINTS)
    flag_points.selectByIds([stub_fid])
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == stub_fid
    assert str(stub_fid) in panel.flag_details["flag"].text()
    assert sorted(labels.selectedFeatureIds()) == expected_roads(zone, stub_fid)
    assert table_view.filteredFeatureCount() == len(labels.selectedFeatureIds())
    assert panel.zone.highlighted and all(h.isVisible() for h in panel.zone._highlights)
    assert not canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)

    # Turn Show selection highlight back ON: selection styling returns for the
    # selection made while the toggle was off.
    canvas.setFixedSize(140, 140)
    qgis_app.processEvents()
    canvas.setCachingEnabled(True)
    canvas.setCanvasColor(QColor(0, 0, 0))
    canvas.setSelectionColor(QColor(255, 255, 0))
    stub_extent = flag_points.getFeature(stub_fid).geometry().boundingBox().buffered(25)
    zone.clear_highlights()
    rendered_off = render_canvas_layer(canvas, flag_points, stub_extent, qgis_app)
    panel.show_selection_highlight.click()
    rendered_on = grab_canvas(canvas, qgis_app)
    assert canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)
    assert flag_points.selectedFeatureIds() == [stub_fid]
    assert rendered_on != rendered_off


def test_show_selection_highlight_persists_in_zone_resets_on_new_zone_and_restores_on_leave_or_unload(
    built, tmp_path, zone, canvas, client, window, panel, qgis_app
):
    draw_sel = Qgis.MapSettingsFlag.DrawSelection
    other_flag = Qgis.MapSettingsFlag.Antialiasing
    canvas.setMapSettingsFlags(canvas.mapSettings().flags() | other_flag)

    # Turn off within the open zone.
    panel.show_selection_highlight.click()
    qgis_app.processEvents()
    assert not panel.show_selection_highlight.isChecked()
    assert not canvas.mapSettings().testFlag(draw_sel)
    assert canvas.mapSettings().testFlag(other_flag)

    # Persists through flag navigation, chip navigation, and all view/preview switches.
    panel.act(".")
    panel.act(",")
    panel.chip_key("]")
    panel.chip_key("[")
    for theme in (
        "Sentinel-2 RGB",
        "Final preview",
        "Sentinel-2 false colour",
        "NGI aerial",
    ):
        panel.view_buttons[theme].click()
        qgis_app.processEvents()
        assert not panel.show_selection_highlight.isChecked(), theme
        assert not canvas.mapSettings().testFlag(draw_sel), theme

    # Resets to on when another zone opens directly.
    other_project = open_copy(only_dir(built / "zones"), tmp_path / "other_zone")
    other_zone = Zone.of(other_project)
    panel.bind(other_zone)
    qgis_app.processEvents()
    assert panel.show_selection_highlight.isChecked()
    assert panel.show_selection_highlight.isEnabled()
    assert canvas.mapSettings().testFlag(draw_sel)

    # Leaving ROSA review (bind(None)) restores the prior QGIS setting (True).
    panel.show_selection_highlight.click()
    qgis_app.processEvents()
    assert not canvas.mapSettings().testFlag(draw_sel)
    panel.bind(None)
    qgis_app.processEvents()
    assert not panel.show_selection_highlight.isEnabled()
    assert panel.show_selection_highlight.isChecked()
    assert canvas.mapSettings().testFlag(draw_sel)
    assert canvas.mapSettings().testFlag(other_flag)

    # When the prior QGIS setting was False, entering ROSA review turns it on
    # and leaving ROSA review restores False.
    canvas.setMapSettingsFlags(canvas.mapSettings().flags() & ~draw_sel)
    assert not canvas.mapSettings().testFlag(draw_sel)
    panel.bind(other_zone)
    qgis_app.processEvents()
    assert panel.show_selection_highlight.isChecked()
    assert canvas.mapSettings().testFlag(draw_sel)
    panel.bind(None)
    qgis_app.processEvents()
    assert not canvas.mapSettings().testFlag(draw_sel)

    # Unloading the plugin (release_tools) restores the prior QGIS setting:
    # 1) prior True, toggled off while in zone -> restored to True on unload.
    canvas.setMapSettingsFlags(canvas.mapSettings().flags() | draw_sel)
    second = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, second)
    second.bind(other_zone)
    second.show_selection_highlight.click()
    qgis_app.processEvents()
    assert not canvas.mapSettings().testFlag(draw_sel)
    second.release_tools()
    window.removeDockWidget(second)
    assert canvas.mapSettings().testFlag(draw_sel)

    # 2) prior False, turned on by entering zone -> restored to False on unload.
    canvas.setMapSettingsFlags(canvas.mapSettings().flags() & ~draw_sel)
    third = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, third)
    third.bind(other_zone)
    qgis_app.processEvents()
    assert canvas.mapSettings().testFlag(draw_sel)
    third.release_tools()
    window.removeDockWidget(third)
    assert not canvas.mapSettings().testFlag(draw_sel)


def test_show_selection_highlight_stays_off_through_a_road_label_base_switch(
    zone, canvas, panel, qgis_app
):
    panel.show_selection_highlight.click()
    qgis_app.processEvents()

    pick_label_base(panel, qgis_app, "overture")

    assert panel.zone.label_base == "overture"
    assert not panel.show_selection_highlight.isChecked()
    assert not canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)

    # Leaving ROSA review still restores the canvas flag from before the zone.
    panel.bind(None)
    assert canvas.mapSettings().testFlag(Qgis.MapSettingsFlag.DrawSelection)


# --- wheel-safe dropdowns ---------------------------------------------------


def send_wheel(widget, delta: int, qgis_app):
    """Send a vertical mouse-wheel event centered on ``widget``."""
    center = widget.rect().center()
    event = QWheelEvent(
        QPointF(center),
        QPointF(widget.mapToGlobal(center)),
        QPoint(0, 0),
        QPoint(0, delta),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)
    qgis_app.processEvents()


def test_wheel_over_closed_dropdowns_scrolls_panel_and_keeps_open_and_keyboard(
    window, panel, qgis_app
):
    window.resize(1200, 360)
    qgis_app.processEvents()
    bar = panel.scroll_area.verticalScrollBar()
    assert bar.maximum() > 0

    dropdowns = [
        panel.label_base,
        panel.chip_order,
        panel.filters["scope"],
        panel.filters["flag_type"],
        panel.jump,
        panel.delete_reason,
        panel.add_reason,
    ]
    for box in dropdowns:
        assert box.count() >= 2, box
        before_index = box.currentIndex()
        before_data = box.currentData()

        # Unfocused closed dropdown: wheel down scrolls panel, keeps value.
        bar.setValue(0)
        qgis_app.processEvents()
        send_wheel(box, -120, qgis_app)
        assert box.currentIndex() == before_index
        assert box.currentData() == before_data
        assert bar.value() > 0

        # Focused closed dropdown: wheel down and up still scroll panel, keep value.
        (box.lineEdit() if box.isEditable() else box).setFocus()
        qgis_app.processEvents()
        mid = bar.value()
        send_wheel(box, -120, qgis_app)
        assert box.currentIndex() == before_index
        assert box.currentData() == before_data
        assert bar.value() > mid
        down = bar.value()
        send_wheel(box, 120, qgis_app)
        assert box.currentIndex() == before_index
        assert box.currentData() == before_data
        assert bar.value() < down

    # Open dropdown popup still scrolls its own list without scrolling the panel.
    panel.jump.setMaxVisibleItems(3)
    assert panel.jump.count() > 3
    panel.jump.showPopup()
    qgis_app.processEvents()
    try:
        popup_bar = panel.jump.view().verticalScrollBar()
        assert popup_bar.maximum() > 0
        panel_before = bar.value()
        popup_before = popup_bar.value()
        send_wheel(panel.jump.view().viewport(), -120, qgis_app)
        assert popup_bar.value() > popup_before
        assert bar.value() == panel_before
    finally:
        panel.jump.hidePopup()
        qgis_app.processEvents()

    # Keyboard navigation on a focused closed dropdown still changes selection.
    panel.delete_reason.setCurrentIndex(0)
    panel.delete_reason.setFocus()
    qgis_app.processEvents()
    QTest.keyClick(panel.delete_reason, Qt.Key.Key_Down)
    qgis_app.processEvents()
    assert panel.delete_reason.currentIndex() == 1

    # Flag search in the editable flag list keeps type-to-search and jump.
    stub_index = next(
        n for n, entry in enumerate(panel.state["items"]) if entry[2] == "stub"
    )
    stub_fid = panel.state["items"][stub_index][0]
    edit = panel.jump.lineEdit()
    edit.setFocus()
    edit.selectAll()
    qgis_app.processEvents()
    QTest.keyClicks(edit, f"#{stub_fid}")
    qgis_app.processEvents()
    assert edit.text() == f"#{stub_fid}"
    completer = panel.jump.completer()
    assert completer.completionCount() >= 1
    assert f"#{stub_fid}" in completer.currentCompletion()
    panel.jump.setCurrentIndex(stub_index)
    panel.jump.activated.emit(stub_index)
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == stub_fid


# --- section help and detail rows -------------------------------------------


def test_each_section_has_a_help_popover_that_a_second_click_closes(panel, qgis_app):
    assert tuple(panel.help_buttons) == (
        "Zone",
        "Categories",
        "Chips",
        "Flags",
        "Selected flag",
        "Selected roads",
        "Search",
        "View",
        "Snapping",
        "Undo",
        "Layout",
    )
    popover = panel.help_popover
    for title, button in panel.help_buttons.items():
        button.click()
        qgis_app.processEvents()
        assert popover.isVisible(), title
        assert popover.title_label.text() == title
        assert popover.body_label.text()
        # Native QGIS styling: no stylesheet of the panel's own.
        assert popover.styleSheet() == panel.sections[title].styleSheet() == ""

    panel.help_buttons["Chips"].click()
    qgis_app.processEvents()
    chips_help = popover.body_label.text()
    assert "marks every unreviewed flag" in chips_help
    assert "rejects every pending proposal" in chips_help

    panel.help_buttons["Chips"].click()
    qgis_app.processEvents()
    assert not popover.isVisible()

    panel.help_buttons["Flags"].click()
    qgis_app.processEvents()
    QTest.keyClick(popover, Qt.Key.Key_Escape)
    qgis_app.processEvents()
    assert not popover.isVisible()


def test_a_narrow_tile_row_keeps_the_identifier_suffix_and_full_id(panel, qgis_app):
    tile = panel.chip_details["tile"]
    tile_id = panel.state["chip"]["tile_id"]
    suffix = tile_id.rsplit("_", 2)[-2:]
    full_width = tile.fontMetrics().horizontalAdvance(tile_id)
    tile.setFixedWidth(full_width // 2)
    qgis_app.processEvents()

    assert tile.text().endswith("_".join(suffix))
    assert (
        tile.fontMetrics().horizontalAdvance(tile.text()) <= tile.contentsRect().width()
    )
    assert tile.toolTip() == tile_id
    copy_identifier = next(
        a for a in tile.actions() if a.text() == "Copy full identifier"
    )
    copy_identifier.trigger()
    assert QApplication.clipboard().text() == tile_id

    tile.setFixedWidth(full_width + 10)
    qgis_app.processEvents()
    assert tile.text() == tile_id


def test_chip_flag_and_road_details_show_as_rows_that_follow_the_review(
    labels, panel, qgis_app
):
    chip = panel.state["chip"]
    total = panel.state["progress"]["chips_total"]
    assert panel.chip_details["tile"].accessibleName() == chip["tile_id"]
    assert panel.chip_details["chip"].text() == chip["chip"] == "A1"
    assert panel.chip_details["status"].text() == "Not reviewed"
    assert panel.progress_label.text().startswith(f"0/{total} chips reviewed")
    panel.chip_key("H")
    assert panel.chip_details["status"].text() == "Reviewed"
    assert panel.progress_label.text().startswith(f"1/{total} chips reviewed")
    panel.chip_key("Z")

    item = panel.state["item"]
    assert panel.flag_details["flag"].text() == f"#{item['fid']} (Proposal)"
    assert panel.flag_details["type"].text() == item["type"]
    assert panel.flag_details["status"].text() == "Not reviewed"
    # The flag's chip by its name, such as B3.
    assert panel.flag_details["chip"].text() == item["chip"]
    assert re.fullmatch(r"[A-H][1-4]", item["chip"])
    assert panel.fix_label.text() == panel.state["fix"]["text"]

    road = long_kept_road(labels)
    labels.selectByIds([road.id()])
    assert panel.road_details["selected"].text() == (
        f"#{road.id()} (raw_id {road['raw_id']})"
    )
    assert panel.road_details["status"].text() == "kept"
    assert panel.road_details["reason"].text() == "\u2014"
    # A hand edit in the edit buffer shows at once.
    panel.delete_reason.setCurrentText("stub")
    panel.road("D")
    assert panel.road_details["status"].text() == "deleted"
    assert panel.road_details["reason"].text() == "stub"
    labels.rollBack()
    assert panel.road_details["status"].text() == "kept"

    other = next(f for f in labels.getFeatures() if f["status"] != "kept")
    labels.selectByIds([road.id(), other.id()])
    first, second = sorted((road, other), key=lambda f: f.id())
    assert panel.road_details["selected"].text() == (
        f"2 roads: #{first.id()}, #{second.id()}"
    )
    assert panel.road_details["status"].text() == (
        f"{first['status']} (1), {second['status']} (1)"
    )
    labels.removeSelection()
    assert panel.road_details["selected"].text() == "None"


def _vector(project, layer_id) -> QgsVectorLayer:
    layer = project.mapLayer(layer_id)
    assert isinstance(layer, QgsVectorLayer)
    return layer


def _render_canvas(canvas, qgis_app):
    """Process events until ``canvas`` finishes rendering and return its image."""
    qgis_app.processEvents()
    canvas.waitWhileRendering()
    qgis_app.processEvents()
    return canvas.viewport().grab().toImage()


def _pixel_at(canvas, image, point: QgsPointXY):
    pt = canvas.getCoordinateTransform().transform(point)
    return image.pixelColor(round(pt.x()), round(pt.y())).getRgb()


def _reference_pixel(canvas, layers, point: QgsPointXY):
    """Fresh, uncached render of ``layers`` at ``canvas``'s current view."""
    settings = QgsMapSettings(canvas.mapSettings())
    settings.setLayers(layers)
    job = QgsMapRendererParallelJob(settings)
    job.start()
    job.waitForFinished()
    img = job.renderedImage()
    pt = settings.mapToPixel().transform(point)
    return img.pixelColor(round(pt.x()), round(pt.y())).getRgb()


def _open_preview_panel(
    built, tmp_path, client, qgis_app, *, legacy_id: bool, zones="zones"
):
    """Open a copy of the zone in a window with a cached map canvas wired to
    the project's layer tree, as in desktop QGIS."""
    dest = tmp_path / ("legacy_zone" if legacy_id else "zone")
    shutil.copytree(only_dir(built / zones), dest)
    (qgs,) = dest.glob("*.qgs")
    if legacy_id:
        qgs.write_text(
            qgs.read_text().replace(
                "rosa_zone_final_preview", "rosa_zone_labels_preview"
            )
        )
    project = open_copy(dest, tmp_path / ("opened_legacy" if legacy_id else "opened"))
    zone = Zone.of(project)
    assert zone is not None
    canvas = QgsMapCanvas()
    canvas.setDestinationCrs(project.crs())
    canvas.setCachingEnabled(True)
    canvas.setParallelRenderingEnabled(True)
    canvas.setPreviewJobsEnabled(True)
    bridge = QgsLayerTreeMapCanvasBridge(project.layerTreeRoot(), canvas)
    window = QMainWindow()
    window.setCentralWidget(canvas)
    window.resize(700, 500)
    panel = ReviewPanel(canvas, client, window)
    window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, panel)
    window.show()
    panel.bind(zone)
    qgis_app.processEvents()
    canvas.waitWhileRendering()
    return project, zone, canvas, bridge, window, panel


@pytest.mark.parametrize("tile_position", ["r0_c0", "r0_c1"])
def test_graph_preview_button_and_key_show_the_generators_graph_at_current_extent(
    built, tmp_path, client, qgis_app, tile_position
):
    project, _zone, canvas, bridge, window, panel = _open_preview_panel(
        built, tmp_path, client, qgis_app, legacy_id=False, zones="graph-zones"
    )
    try:
        for _ in range(17):
            if panel.state["chip"]["tile_id"].endswith(tile_position):
                break
            panel.chip_buttons["]"].click()
        tile_id = panel.state["chip"]["tile_id"]
        assert tile_id.endswith(tile_position)
        dataset = built / "graph-baseline" / "train"
        with (dataset / "mask_adj_graphs" / f"{tile_id}.pkl").open("rb") as file:
            adjacency = pickle.load(file)
        mask = QgsRasterLayer(str(dataset / "mask_keypoints" / f"{tile_id}.tif"))
        assert mask.isValid()
        tile = mask.extent()
        canvas.setExtent(tile)
        panel.view_buttons["NGI aerial"].click()
        _render_canvas(canvas, qgis_app)
        current = QgsRectangle(canvas.extent())

        panel.view_buttons["Graph preview"].click()
        image = _render_canvas(canvas, qgis_app)

        assert canvas.extent() == current
        nodes, edges, outline, rgb = canvas.layers()
        assert rgb.id() == S2_RGB
        assert next(outline.getFeatures()).geometry().boundingBox() == tile
        legend = canvas.findChild(QLabel, "rosa_graph_legend")
        assert legend.isVisible() and tile_id == legend.toolTip()

        def pixel(point):
            return (
                round((point.x() - tile.xMinimum()) / 10, 2),
                round((tile.yMaximum() - point.y()) / 10, 2),
            )

        shown_nodes = {pixel(f.geometry().asPoint()): f for f in nodes.getFeatures()}
        assert shown_nodes.keys() == adjacency.keys()
        shown_edges = {
            frozenset(map(pixel, f.geometry().asPolyline()))
            for f in edges.getFeatures()
        }
        assert edges.featureCount() == len(shown_edges)
        assert shown_edges == {
            frozenset((a, b)) for a, neighbours in adjacency.items() for b in neighbours
        }
        size = mask.width()
        block = mask.dataProvider().block(1, tile, size, size)
        for (x, y), neighbours in adjacency.items():
            feature = shown_nodes[(x, y)]
            kind = {1: "dead end", 2: "vertex"}.get(len(neighbours), "junction")
            border = min(x, y) <= 1 or max(x, y) >= size - 2
            keypoint = len(neighbours) != 2 and not border
            if keypoint:
                assert block.value(int(y), int(x)) == 255
            assert feature["degree"] == len(neighbours)
            assert feature["keypoint"] == keypoint
            assert feature["marker"] == (f"border {kind}" if border else kind)
        if tile_position == "r0_c0":
            assert shown_nodes[(60, 80)]["marker"] == "junction"
            assert shown_nodes[(128, 42)]["marker"] == "border dead end"
            assert shown_nodes[(120, 42)]["marker"] == "vertex"
            assert frozenset(((12, 45), (25, 45))) in shown_edges
            marker = shown_nodes[(60, 80)].geometry().asPoint()
        else:
            assert (62, 85) not in shown_nodes
            assert shown_nodes[(0, 42)]["marker"] == "border dead end"
            marker = shown_nodes[(22, 110)].geometry().asPoint()
        assert _pixel_at(canvas, image, marker) != _reference_pixel(
            canvas, [rgb], marker
        )

        panel.view_buttons["Sentinel-2 RGB"].click()
        qgis_app.processEvents()
        assert not legend.isVisible() and nodes not in canvas.layers()
        press_in(panel, qgis_app, Qt.Key.Key_5)
        assert legend.isVisible() and canvas.extent() == current
    finally:
        panel.release_tools()
        window.close()
        del bridge
        project.clear()


def test_graph_preview_keeps_qgis_menu_and_skips_hidden_flag_and_reference_hits(
    project, panel, canvas, qgis_app
):
    panel.view_buttons["NGI aerial"].click()
    flag = next(project.mapLayer(FLAG_POINTS).getFeatures())
    flag_point = flag.geometry().asPoint()
    reference = max(
        project.mapLayer(REFERENCE).getFeatures(), key=lambda f: f.geometry().length()
    ).geometry()
    ref_point = reference.interpolate(reference.length() / 2).asPoint()
    extent = QgsRectangle(flag.geometry().boundingBox())
    extent.combineExtentWith(ref_point.x(), ref_point.y())
    canvas.setExtent(extent.buffered(100))
    qgis_app.processEvents()
    flag_entries = menu_labels(context_menu_at(canvas, flag_point))
    assert any(entry.startswith("Select ") for entry in flag_entries)
    assert "Copy this road" in menu_labels(context_menu_at(canvas, ref_point))

    panel.view_buttons["Graph preview"].click()
    qgis_app.processEvents()
    assert canvas.findChild(QLabel, "rosa_graph_legend").isVisible()
    for point in (flag_point, ref_point):
        menu = QMenu()
        menu.addAction("Copy Coordinate")
        assert menu_labels(context_menu_at(canvas, point, menu)) == ["Copy Coordinate"]

    panel.view_buttons["NGI aerial"].click()
    qgis_app.processEvents()
    assert menu_labels(context_menu_at(canvas, flag_point)) == flag_entries
    assert "Copy this road" in menu_labels(context_menu_at(canvas, ref_point))


@pytest.mark.parametrize("key", ["C", "P"])
def test_graph_preview_click_leaves_labels_unchanged_with_a_road_tool_armed(
    panel, canvas, labels, qgis_app, key
):
    road = long_kept_road(labels)
    line = road.geometry()
    midpoint = line.interpolate(line.length() / 2).asPoint()
    canvas.setExtent(line.boundingBox().buffered(50))
    qgis_app.processEvents()
    other_fid = next(f.id() for f in labels.getFeatures() if f.id() != road.id())
    labels.selectByIds([other_fid])

    panel.road_buttons[key].click()
    assert panel.road_buttons[key].isChecked()
    panel.view_buttons["Graph preview"].click()
    qgis_app.processEvents()
    assert canvas.findChild(QLabel, "rosa_graph_legend").isVisible()

    position = canvas.getCoordinateTransform().transform(midpoint)
    pixel = QPoint(round(position.x()), round(position.y()))
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=pixel)
    assert labels.selectedFeatureIds() == [other_fid]
    assert not labels.isModified()
    assert "Roads are hidden" in panel.status.text

    panel.view_buttons["NGI aerial"].click()
    qgis_app.processEvents()
    QTest.mouseClick(canvas.viewport(), Qt.MouseButton.LeftButton, pos=pixel)
    if key == "C":
        assert labels.isModified()
    else:
        assert labels.selectedFeatureIds() and labels.selectedFeatureIds() != [
            other_fid
        ]


def test_graph_updates_only_when_a_road_edit_is_saved(panel, canvas, labels, qgis_app):
    tile = panel.zone.project.mapLayer(TILES).getFeature(
        panel.state["chip"]["tile_fid"]
    )
    bounds = tile.geometry().boundingBox()
    a = QgsPointXY(bounds.xMinimum() + 319.8, bounds.yMaximum() - 432.2)
    b = QgsPointXY(a.x(), a.y() - 100)
    assert labels.startEditing()
    road = QgsFeature(labels.fields())
    road.setGeometry(QgsGeometry.fromPolylineXY([a, b]))
    road["status"], road["reason"] = "added", "identified_satellite_road"
    road["road_class"], road["buffer"] = "Street", 5.0
    assert labels.addFeature(road)

    panel.view_buttons["Graph preview"].click()
    qgis_app.processEvents()
    before = canvas.layers()[0]
    assert labels.isEditable() and labels.isModified()
    assert all(f.geometry().asPoint().distance(a) > 0.001 for f in before.getFeatures())
    extent = QgsRectangle(canvas.extent())

    assert labels.commitChanges()
    qgis_app.processEvents()

    assert canvas.extent() == extent
    after = canvas.layers()[0]
    assert any(f.geometry().asPoint().distance(a) < 0.001 for f in after.getFeatures())

    pick_label_base(panel, qgis_app, "overture")
    assert all(
        f.geometry().asPoint().distance(a) > 0.001
        for f in canvas.layers()[0].getFeatures()
    )
    pick_label_base(panel, qgis_app, "cdngi")
    assert any(
        f.geometry().asPoint().distance(a) < 0.001
        for f in canvas.layers()[0].getFeatures()
    )


def test_graph_reuses_its_tile_and_clears_on_an_unavailable_window(
    panel, canvas, qgis_app
):
    project = panel.zone.project
    panel.roads_toggle.click()
    panel.view_buttons["Graph preview"].click()
    first_tile = panel.state["chip"]["tile_fid"]
    graph = canvas.layers()[:3]
    assert len(graph) == 3 and not panel.roads_toggle.isEnabled()
    canvas.zoomByFactor(0.8)
    centre = canvas.center()
    canvas.setCenter(QgsPointXY(centre.x() + 100, centre.y()))
    qgis_app.processEvents()
    assert canvas.layers()[:3] == graph
    panel.chip_buttons["]"].click()
    assert panel.state["chip"]["tile_fid"] == first_tile
    assert canvas.layers()[:3] == graph

    for _ in range(16):
        panel.chip_buttons["]"].click()
        if panel.state["chip"]["tile_fid"] != first_tile:
            break
    assert panel.state["chip"]["tile_fid"] != first_tile
    assert canvas.layers()[:3] != graph

    imagery = project.mapLayer(S2_RGB)
    raster = Path(imagery.source())
    moved = raster.with_suffix(".missing")
    raster.rename(moved)
    try:
        for _ in range(16):
            panel.chip_buttons["["].click()
            if panel.state["chip"]["tile_fid"] == first_tile:
                break
        assert panel.state["chip"]["tile_fid"] == first_tile
        assert canvas.layers() == [imagery]
        assert "Sentinel-2 raster is missing" in panel.status_message.text()

        panel.view_buttons["NGI aerial"].click()
        assert panel.roads_toggle.isEnabled() and not panel.roads_toggle.isChecked()
        assert panel.flags_toggle.isEnabled() and panel.flags_toggle.isChecked()
        shown_before, extent = shown(project), QgsRectangle(canvas.extent())
        panel.view_buttons["Graph preview"].click()
        assert "Sentinel-2 raster is missing" in panel.status_message.text()
        assert shown(project) == shown_before and canvas.extent() == extent
    finally:
        moved.rename(raster)


def test_graph_preview_without_a_current_chip_reports_why(panel, canvas):
    panel.bind(None)
    extent = QgsRectangle(canvas.extent())
    layers = canvas.layers()

    panel.view_buttons["Graph preview"].click()

    assert "no current chip" in panel.status_message.text()
    assert canvas.extent() == extent and canvas.layers() == layers


def test_graph_refreshes_after_a_review_service_write(panel, canvas, labels):
    item = panel.state["item"]
    assert item["type"] == "gap"
    tile = panel.zone.project.mapLayer(TILES).getFeature(
        panel.state["chip"]["tile_fid"]
    )
    bounds = tile.geometry().boundingBox()
    connector = frozenset(
        (
            (bounds.xMinimum() + 600, bounds.yMaximum() - 300),
            (bounds.xMinimum() + 620, bounds.yMaximum() - 300),
        )
    )

    def shown_edges():
        return {
            frozenset((p.x(), p.y()) for p in f.geometry().asPolyline())
            for f in canvas.layers()[1].getFeatures()
        }

    panel.view_buttons["Graph preview"].click()
    assert connector not in shown_edges()
    panel.buttons["A"].click()
    assert connector in shown_edges()
    panel.undo_button.click()
    assert connector not in shown_edges()
    assert not labels.isModified()


@pytest.mark.parametrize("legacy_id", [False, True])
def test_final_preview_button_and_key_4_draw_immediately_without_moving_or_saving_buffer(
    built, tmp_path, client, qgis_app, legacy_id
):
    project, _zone, canvas, bridge, window, panel = _open_preview_panel(
        built, tmp_path, client, qgis_app, legacy_id=legacy_id
    )
    try:
        labels = _vector(project, LABELS)
        (preview,) = project.mapLayersByName("Final preview")
        s2_rgb = project.mapLayer(S2_RGB)
        kept = next(f for f in labels.getFeatures() if f["status"] == "kept")
        mid = kept.geometry().interpolate(kept.geometry().length() / 2).asPoint()

        # Render Sentinel-2 RGB first so Labels populates the canvas cache.
        canvas.setExtent(
            QgsRectangle(mid.x() - 50, mid.y() - 50, mid.x() + 50, mid.y() + 50)
        )
        panel.view_buttons["Sentinel-2 RGB"].click()
        _render_canvas(canvas, qgis_app)

        # Leave a pending edit in Labels's edit buffer and let the canvas
        # repaint (populating the Labels cache entry before switching views).
        assert labels.startEditing()
        assert labels.changeAttributeValue(
            kept.id(), labels.fields().indexOf("status"), "deleted"
        )
        assert labels.changeAttributeValue(
            kept.id(), labels.fields().indexOf("reason"), "stub"
        )
        assert labels.isEditable() and labels.isModified()
        labels.triggerRepaint()
        _render_canvas(canvas, qgis_app)

        expected_preview = _reference_pixel(canvas, [preview, s2_rgb], mid)
        imagery_only = _reference_pixel(canvas, [s2_rgb], mid)
        assert expected_preview != imagery_only

        # First activation via clicking Final preview button.
        before_extent = QgsRectangle(canvas.extent())
        panel.view_buttons["Final preview"].click()
        img = _render_canvas(canvas, qgis_app)

        assert canvas.extent() == before_extent
        assert labels.isEditable() and labels.isModified()
        assert plain(labels.getFeature(kept.id())["status"]) == "deleted"
        assert _pixel_at(canvas, img, mid) == expected_preview

        # Return to Sentinel-2 RGB (re-populating Labels cache), then press key 4.
        panel.view_buttons["Sentinel-2 RGB"].click()
        _render_canvas(canvas, qgis_app)

        before_extent = QgsRectangle(canvas.extent())
        panel.body.setFocus()
        qgis_app.processEvents()
        focused = QApplication.focusWidget()
        assert focused is not None
        QTest.keyClick(focused, Qt.Key.Key_4)
        img = _render_canvas(canvas, qgis_app)

        assert canvas.extent() == before_extent
        assert labels.isEditable() and labels.isModified()
        assert plain(labels.getFeature(kept.id())["status"]) == "deleted"
        assert _pixel_at(canvas, img, mid) == expected_preview
    finally:
        panel.release_tools()
        window.close()
        del bridge
        project.clear()


@pytest.mark.parametrize("legacy_id", [False, True])
def test_native_qgis_save_refreshes_final_preview_without_moving_the_map(
    built, tmp_path, client, qgis_app, legacy_id
):
    project, _zone, canvas, bridge, window, panel = _open_preview_panel(
        built, tmp_path, client, qgis_app, legacy_id=legacy_id
    )
    try:
        labels = _vector(project, LABELS)
        (preview,) = project.mapLayersByName("Final preview")
        s2_rgb = project.mapLayer(S2_RGB)
        kept = next(f for f in labels.getFeatures() if f["status"] == "kept")
        mid = kept.geometry().interpolate(kept.geometry().length() / 2).asPoint()

        canvas.setExtent(
            QgsRectangle(mid.x() - 50, mid.y() - 50, mid.x() + 50, mid.y() + 50)
        )
        panel.view_buttons["Final preview"].click()
        img = _render_canvas(canvas, qgis_app)
        imagery_at_mid = _reference_pixel(canvas, [s2_rgb], mid)
        assert _pixel_at(canvas, img, mid) == _reference_pixel(
            canvas, [preview, s2_rgb], mid
        )
        assert _pixel_at(canvas, img, mid) != imagery_at_mid

        # Native QGIS save (keeping edit mode open) deleting the kept road.
        before_extent = QgsRectangle(canvas.extent())
        assert labels.startEditing()
        assert labels.changeAttributeValue(
            kept.id(), labels.fields().indexOf("status"), "deleted"
        )
        assert labels.changeAttributeValue(
            kept.id(), labels.fields().indexOf("reason"), "stub"
        )
        assert labels.commitChanges(stopEditing=False)
        img = _render_canvas(canvas, qgis_app)

        assert canvas.extent() == before_extent
        assert _pixel_at(canvas, img, mid) == imagery_at_mid

        # Native QGIS save (closing edit mode) adding a new road inside the view.
        new_mid = QgsPointXY(mid.x(), mid.y() + 25)
        imagery_at_new = _reference_pixel(canvas, [s2_rgb], new_mid)
        added = QgsVectorLayerUtils.createFeature(
            labels,
            QgsGeometry.fromPolylineXY(
                [
                    QgsPointXY(mid.x() - 30, mid.y() + 25),
                    QgsPointXY(mid.x() + 30, mid.y() + 25),
                ]
            ),
            context=labels.createExpressionContext(),
        )
        added["status"] = "added"
        added["reason"] = "identified_satellite_road"
        added["road_class"] = "Other Road"
        added["buffer"] = 5.0
        assert labels.addFeature(added)
        assert labels.commitChanges(stopEditing=True)
        img = _render_canvas(canvas, qgis_app)

        assert canvas.extent() == before_extent
        expected_added = _reference_pixel(canvas, [preview, s2_rgb], new_mid)
        assert expected_added != imagery_at_new
        assert _pixel_at(canvas, img, new_mid) == expected_added
    finally:
        panel.release_tools()
        window.close()
        del bridge
        project.clear()


@pytest.mark.parametrize("legacy_id", [False, True])
def test_review_service_write_refreshes_final_preview_without_moving_the_map(
    built, tmp_path, client, qgis_app, legacy_id
):
    project, _zone, canvas, bridge, window, panel = _open_preview_panel(
        built, tmp_path, client, qgis_app, legacy_id=legacy_id
    )
    try:
        labels = _vector(project, LABELS)
        reference = _vector(project, REFERENCE)
        (preview,) = project.mapLayersByName("Final preview")
        s2_rgb = project.mapLayer(S2_RGB)

        # Pick a reference road, clear any shipped labels within 20 m of its
        # midpoint so Final preview starts empty there, then copy it via the
        # review service (O) while Final preview is active.
        chosen_ref = max(reference.getFeatures(), key=lambda f: f.geometry().length())
        chosen_pt = (
            chosen_ref.geometry()
            .interpolate(chosen_ref.geometry().length() / 2)
            .asPoint()
        )
        pt_geom = QgsGeometry.fromPointXY(chosen_pt)
        overlapping = [
            f.id()
            for f in labels.getFeatures()
            if f["status"] in ("kept", "modified", "added")
            and f.geometry().distance(pt_geom) <= 20.0
        ]
        if overlapping:
            assert labels.startEditing()
            status_idx = labels.fields().indexOf("status")
            reason_idx = labels.fields().indexOf("reason")
            for fid in overlapping:
                assert labels.changeAttributeValue(fid, status_idx, "deleted")
                assert labels.changeAttributeValue(fid, reason_idx, "stub")
            assert labels.commitChanges(stopEditing=True)

        canvas.setExtent(
            QgsRectangle(
                chosen_pt.x() - 50,
                chosen_pt.y() - 50,
                chosen_pt.x() + 50,
                chosen_pt.y() + 50,
            )
        )
        panel.view_buttons["Final preview"].click()
        img = _render_canvas(canvas, qgis_app)
        imagery_at_pt = _reference_pixel(canvas, [s2_rgb], chosen_pt)
        assert _pixel_at(canvas, img, chosen_pt) == imagery_at_pt

        # Copy the reference road through the review service without moving.
        before_extent = QgsRectangle(canvas.extent())
        reference.selectByIds([chosen_ref.id()])
        panel.road_buttons["O"].click()
        img = _render_canvas(canvas, qgis_app)

        assert canvas.extent() == before_extent
        expected_after = _reference_pixel(canvas, [preview, s2_rgb], chosen_pt)
        assert expected_after != imagery_at_pt
        assert _pixel_at(canvas, img, chosen_pt) == expected_after
    finally:
        panel.release_tools()
        window.close()
        del bridge
        project.clear()


def test_right_click_ranks_overlapping_flags_and_selects_without_moving_or_writing(
    project, zone, canvas, panel, qgis_app, monkeypatch
):
    center = project.mapLayer(CHIPS).extent().center()
    click = QgsPointXY(center.x() - 10_000, center.y())
    x, y = click.x(), click.y()
    canvas.setExtent(QgsRectangle(x - 300, y - 300, x + 300, y + 300))
    qgis_app.processEvents()

    # Create overlapping flags in reverse of their expected rank order so the
    # test cannot pass by insertion/fid order alone.
    far_outside = add_test_flag(
        project,
        FLAG_POINTS,
        QgsGeometry.fromPointXY(QgsPointXY(x + 95, y)),
        key="test:outside",
        flag_type="stub",
    )
    nearby_area = add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x + 30, y - 10, x + 50, y + 10)),
        key="test:nearby-area",
        flag_type="invalid_car_reference_road",
    )
    large_area = add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x - 100, y - 100, x + 100, y + 100)),
        key="test:large-area",
        flag_type="missing_reference_road",
        reviewed=True,
    )
    small_area = add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x - 20, y - 20, x + 20, y + 20)),
        key="test:small-area",
        flag_type="additional_reference_road",
    )
    far_point = add_test_flag(
        project,
        FLAG_POINTS,
        QgsGeometry.fromPointXY(QgsPointXY(x + 12, y)),
        key="test:far-point",
        flag_type="crossing",
        reviewed=True,
    )
    near_point = add_test_flag(
        project,
        FLAG_POINTS,
        QgsGeometry.fromPointXY(QgsPointXY(x + 4, y)),
        key="test:near-point",
        flag_type="stub",
    )
    panel.refresh()
    canvas.setExtent(QgsRectangle(x - 300, y - 300, x + 300, y + 300))
    qgis_app.processEvents()
    view = canvas.extent()
    before_flags = stored(
        zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid"
    )
    before_filters = (
        panel.filters["scope"].currentData(),
        panel.filters["flag_type"].currentData(),
        panel.hide_reviewed.isChecked(),
    )

    monkeypatch.setattr(QgsMapTool, "searchRadiusMU", lambda _: 60.0)
    labels_shown = menu_labels(context_menu_at(canvas, click))
    assert labels_shown == [
        f"Select stub #{near_point}",
        f"Select crossing #{far_point} (Reviewed)",
        f"Select additional_reference_road #{small_area}",
        f"Select missing_reference_road #{large_area} (Reviewed)",
        f"Select invalid_car_reference_road #{nearby_area}",
    ]
    assert str(far_outside) not in " ".join(labels_shown)

    # Choosing an entry loads it into Selected flag without changing extent,
    # filters, or review status; applicable actions are enabled there.
    trigger_menu(
        canvas,
        click,
        f"Select missing_reference_road #{large_area} (Reviewed)",
        qgis_app,
    )
    assert panel.state["item"]["fid"] == large_area
    assert selected(project, *FLAG_LAYERS) == [large_area]
    assert canvas.extent() == view
    assert (
        panel.filters["scope"].currentData(),
        panel.filters["flag_type"].currentData(),
        panel.hide_reviewed.isChecked(),
    ) == before_filters
    assert (
        stored(zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid")
        == before_flags
    )
    assert panel.buttons["V"].text() == "Unmark reviewed (V)"
    assert panel.buttons["V"].isEnabled()
    assert panel.buttons["A"].isEnabled()
    assert not panel.buttons["X"].isEnabled()

    # Choosing an unreviewed point flag inside the areas switches cleanly.
    trigger_menu(canvas, click, f"Select stub #{near_point}", qgis_app)
    assert panel.state["item"]["fid"] == near_point
    assert selected(project, *FLAG_LAYERS) == [near_point]
    assert canvas.extent() == view
    assert (
        stored(zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid")
        == before_flags
    )
    assert panel.buttons["V"].text() == "Mark reviewed (V)"


def test_right_click_orders_coincident_flags_by_fid_and_selects_filtered_ones(
    project, zone, canvas, panel, qgis_app, monkeypatch
):
    center = project.mapLayer(CHIPS).extent().center()
    click = QgsPointXY(center.x() - 10_000, center.y())
    x, y = click.x(), click.y()
    square = QgsRectangle(x - 30, y - 30, x + 30, y + 30)
    first_area, second_area = (
        add_test_flag(
            project,
            FLAG_AREAS,
            QgsGeometry.fromRect(square),
            key=f"test:same-area-{n}",
            flag_type="missing_reference_road",
        )
        for n in (1, 2)
    )
    first_point, second_point = (
        add_test_flag(
            project,
            FLAG_POINTS,
            QgsGeometry.fromPointXY(click),
            key=f"test:same-point-{n}",
            flag_type="stub",
            reviewed=n == 2,
        )
        for n in (1, 2)
    )
    panel.hide_reviewed.setChecked(True)
    canvas.setExtent(QgsRectangle(x - 300, y - 300, x + 300, y + 300))
    qgis_app.processEvents()
    view = canvas.extent()
    monkeypatch.setattr(QgsMapTool, "searchRadiusMU", lambda _: 10.0)

    assert menu_labels(context_menu_at(canvas, click)) == [
        f"Select stub #{first_point}",
        f"Select stub #{second_point} (Reviewed)",
        f"Select missing_reference_road #{first_area}",
        f"Select missing_reference_road #{second_area}",
    ]

    # Hide reviewed leaves the reviewed point out of the Flags list, but the
    # map still shows it, so the menu selects it and keeps the filter on.
    assert second_point not in [entry[0] for entry in panel._entries]
    before = stored(zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid")
    trigger_menu(canvas, click, f"Select stub #{second_point} (Reviewed)", qgis_app)
    assert panel.state["item"]["fid"] == second_point
    assert selected(project, *FLAG_LAYERS) == [second_point]
    assert panel.hide_reviewed.isChecked()
    assert canvas.extent() == view
    assert (
        stored(zone, "SELECT fid, reviewed, annotator FROM flags ORDER BY fid")
        == before
    )


def test_right_click_skips_flags_hidden_on_the_map(
    project, zone, canvas, panel, qgis_app, monkeypatch
):
    center = project.mapLayer(CHIPS).extent().center()
    click = QgsPointXY(center.x() - 10_000, center.y())
    x, y = click.x(), click.y()
    point = add_test_flag(
        project,
        FLAG_POINTS,
        QgsGeometry.fromPointXY(click),
        key="test:point",
        flag_type="stub",
    )
    area = add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x - 30, y - 30, x + 30, y + 30)),
        key="test:area",
        flag_type="missing_reference_road",
    )
    add_test_flag(
        project,
        FLAG_AREAS,
        QgsGeometry.fromRect(QgsRectangle(x - 40, y - 40, x + 40, y + 40)),
        key="test:undrawn-area",
        flag_type="stub",  # Flags (areas) has no category for it, so it is not drawn
    )
    panel.refresh()
    canvas.setExtent(QgsRectangle(x - 300, y - 300, x + 300, y + 300))
    qgis_app.processEvents()
    monkeypatch.setattr(QgsMapTool, "searchRadiusMU", lambda _: 10.0)
    assert menu_labels(context_menu_at(canvas, click)) == [
        f"Select stub #{point}",
        f"Select missing_reference_road #{area}",
    ]

    # Unticking the Flags (points) layer leaves one hit and its quick actions.
    project.layerTreeRoot().findLayer(FLAG_POINTS).setItemVisibilityChecked(False)
    assert menu_labels(context_menu_at(canvas, click)) == [
        f"Select flag #{area}",
        "Apply fix (A)",
        "Mark reviewed (V)",
    ]

    # Unticking the area's type in its legend hides that category too.
    areas = project.mapLayer(FLAG_AREAS)
    key = next(
        item.ruleKey()
        for item in areas.renderer().legendSymbolItems()
        if item.label() == "missing_reference_road"
    )
    areas.renderer().checkLegendSymbolItem(key, False)
    assert menu_labels(context_menu_at(canvas, click)) == []


# --- the category pass --------------------------------------------------------

SHIFT = Qt.KeyboardModifier.ShiftModifier


def road_rows(zone, fids) -> list[tuple]:
    marks = ", ".join("?" * len(fids))
    return stored(
        zone,
        "SELECT status, reason, road_class, scale_class, buffer FROM labels "
        f"WHERE fid IN ({marks}) ORDER BY fid",
        *fids,
    )


def test_key_6_draws_labels_by_category_and_a_review_view_restores_the_status_style(
    panel, labels, qgis_app
):
    project = panel.zone.project

    press_in(panel, qgis_app, Qt.Key.Key_6)

    assert shown(project) == sorted(MAP_THEMES["Road categories"])
    assert "scale_class" in labels.renderer().classAttribute()

    press_in(panel, qgis_app, Qt.Key.Key_2)

    assert labels.renderer().classAttribute() == "status"
    assert "Raw labels" in shown(project)


def test_shift_1_2_3_reclassify_the_selected_roads_in_one_undo_step(
    panel, labels, zone, qgis_app
):
    fids = sorted(
        f.id()
        for f in labels.getFeatures()
        if f["status"] == "kept" and f["scale_class"] != "large"
    )[:2]
    labels.selectByIds(fids)

    press_in(panel, qgis_app, Qt.Key.Key_1, SHIFT)

    assert (
        road_rows(zone, fids)
        == [("modified", "reclassified", "Main Road", "large", 8.0)] * 2
    )
    assert panel.state["undo"] == "reclassify 2 labels large"
    # A keyboard sends Shift+2 as "@", as most layouts do.
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_At, SHIFT)
    qgis_app.processEvents()
    assert (
        road_rows(zone, fids)
        == [("modified", "reclassified", "Other Road", "medium", 5.0)] * 2
    )
    press_in(panel, qgis_app, Qt.Key.Key_3, SHIFT)
    assert (
        road_rows(zone, fids)
        == [("modified", "reclassified", "Street", "small", 4.0)] * 2
    )

    press_in(panel, qgis_app, Qt.Key.Key_Z)

    assert (
        road_rows(zone, fids)
        == [("modified", "reclassified", "Other Road", "medium", 5.0)] * 2
    )
    assert sorted(labels.selectedFeatureIds()) == fids


def test_reclassify_with_no_road_selected_says_how_to_pick_one(panel, labels, qgis_app):
    labels.removeSelection()

    press_in(panel, qgis_app, Qt.Key.Key_1, SHIFT)

    assert panel.status.has_error and "Pick" in panel.status.text


def test_the_chip_sweep_warns_once_until_categories_are_done(panel, zone, qgis_app):
    first = panel.state["chip"]["fid"]

    press_in(panel, qgis_app, Qt.Key.Key_BracketRight)

    # A warning, not a block: the sweep moved on.
    assert panel.state["chip"]["fid"] != first
    assert "category pass" in panel.status.text
    assert panel.status.text.startswith("Chip ")
    press_in(panel, qgis_app, Qt.Key.Key_BracketRight)
    assert "category pass" not in panel.status.text

    panel.categories_done_button.click()
    qgis_app.processEvents()

    assert stored(zone, "SELECT done FROM category_pass") == [(1,)]
    assert "Categories done" in panel.progress_label.text()
    assert panel.categories_done_button.text() == "Clear categories done"

    panel.categories_done_button.click()
    qgis_app.processEvents()

    assert stored(zone, "SELECT done FROM category_pass") == [(0,)]
    assert "Categories not done" in panel.progress_label.text()


# --- bulk Apply fix -------------------------------------------------------------


def add_stub_flags(project, panel, labels, n) -> dict[int, int]:
    """Add ``n`` stub flags, each on its own kept road, and reload the queue.
    Returns their fids with their roads' labels fids."""
    kept = [f for f in labels.getFeatures() if f["status"] == "kept"]
    flags = {
        add_test_flag(
            project,
            FLAG_POINTS,
            road.geometry().interpolate(road.geometry().length() / 2),
            key=f"test:stub:{road['raw_id']}",
            flag_type="stub",
            raw_ids=str(road["raw_id"]),
        ): road.id()
        for road in kept[:n]
    }
    panel.refresh()
    return flags


def test_the_bulk_button_counts_the_flags_selected_on_both_flags_layers(
    project, zone, labels, panel, qgis_app
):
    button = panel.bulk_fix_button
    assert panel.sections["Selected flag"].isAncestorOf(button)
    assert button.toolTip() and button.shortcut().isEmpty()
    points, areas = project.mapLayer(FLAG_POINTS), project.mapLayer(FLAG_AREAS)
    area = add_area_flag(project, zone, panel, long_kept_road(labels))
    # The panel selects its current flag.
    assert "(1 flag)" in button.text() and not button.isEnabled()

    points.selectByIds([f.id() for f in points.getFeatures()][:2])
    assert "(2 flags)" in button.text() and button.isEnabled()
    areas.selectByIds([area])
    assert "(3 flags)" in button.text() and button.isEnabled()
    points.removeSelection()
    qgis_app.processEvents()
    assert "(1 flag)" in button.text() and not button.isEnabled()
    areas.removeSelection()
    assert "(0 flags)" in button.text() and not button.isEnabled()


def hand_edit(labels, but_not) -> int:
    """Leave an unsaved edit on a kept road outside ``but_not``: its status
    becomes modified. Returns the road's labels fid."""
    edited = next(
        f.id()
        for f in labels.getFeatures()
        if f["status"] == "kept" and f.id() not in but_not
    )
    labels.startEditing()
    labels.changeAttributeValue(edited, labels.fields().indexOf("status"), "modified")
    return edited


def test_the_bulk_button_fixes_the_selected_flags_in_one_undo_step_once_confirmed(
    project, zone, labels, panel, qgis_app
):
    flags = add_stub_flags(project, panel, labels, 3)
    done = next(iter(flags))
    panel.client.ask("mark_reviewed", zone.gpkg, fid=done, reviewed=True, annotator="S")
    edited = hand_edit(labels, flags.values())
    project.mapLayer(FLAG_POINTS).selectByIds(list(flags))

    def statuses():
        return [
            stored(zone, "SELECT status, annotator FROM labels WHERE fid = ?", row)[0]
            for row in flags.values()
        ]

    panel.bulk_fix_button.click()
    qgis_app.processEvents()

    # The hand edit is saved, and nothing else is written yet.
    assert stored(zone, "SELECT status FROM labels WHERE fid = ?", edited) == [
        ("modified",)
    ]
    assert statuses() == [("kept", None)] * 3
    assert panel.state["undo"] == f"#{done} reviewed"
    assert panel.bulk_confirm.isVisible()
    assert not panel.bulk_type.isVisible()  # one type, so nothing to pick
    assert panel.bulk_confirm_text.text() == (
        "2 stub flags will be fixed: 0 roads added, 2 roads deleted.\n"
        "1 flag skipped: already reviewed."
    )

    panel.bulk_confirm_button.click()
    qgis_app.processEvents()

    name = panel.annotator
    assert not panel.bulk_confirm.isVisible()
    assert statuses() == [("kept", None), ("deleted", name), ("deleted", name)]
    assert panel.status.kind == KIND_SUCCESS
    assert panel.status.text == (
        "Fixed 2 stub flags: 0 roads added, 2 roads deleted. "
        "1 flag skipped: already reviewed. Z undoes it."
    )
    assert panel.state["undo"] == "apply fix on 2 stub flags"

    press_in(panel, qgis_app, Qt.Key.Key_Z)
    assert statuses() == [("kept", None)] * 3


def test_the_confirmation_highlights_every_affected_road_and_leaves_the_map_free(
    project, labels, canvas, panel, qgis_app
):
    current_fix = sorted(panel.zone.highlighted)
    flags = add_stub_flags(project, panel, labels, 3)
    assert current_fix and current_fix != sorted(flags.values())
    project.mapLayer(FLAG_POINTS).selectByIds(list(flags))
    view = canvas.extent()

    panel.bulk_fix_button.click()
    qgis_app.processEvents()

    assert sorted(panel.zone.highlighted) == sorted(flags.values())
    assert canvas.extent() == view
    assert QApplication.activeModalWidget() is None
    canvas.zoomByFactor(3)
    canvas.setCenter(canvas.extent().center() + QgsVector(500, 0))
    qgis_app.processEvents()
    assert panel.bulk_confirm.isVisible()
    assert sorted(panel.zone.highlighted) == sorted(flags.values())


def test_the_confirmation_highlights_proposed_roads(project, zone, panel, qgis_app):
    gaps = dict(
        stored(
            zone,
            "SELECT fid, proposal_fid FROM flags "
            "WHERE type = 'gap' AND proposal_fid IS NOT NULL",
        )
    )
    assert len(gaps) > 1
    project.mapLayer(FLAG_POINTS).selectByIds(list(gaps))

    panel.bulk_fix_button.click()
    qgis_app.processEvents()

    assert f"{len(gaps)} roads added, 0 roads deleted" in panel.bulk_confirm_text.text()
    assert sorted(panel.zone.highlighted) == sorted(gaps.values())


def test_cancelling_the_confirmation_writes_no_fix_and_keeps_saved_edits(
    project, zone, labels, panel, qgis_app
):
    current_fix = sorted(panel.zone.highlighted)
    flags = add_stub_flags(project, panel, labels, 2)
    edited = hand_edit(labels, flags.values())
    points = project.mapLayer(FLAG_POINTS)
    points.selectByIds(list(flags))
    panel.bulk_fix_button.click()
    qgis_app.processEvents()

    panel.bulk_cancel_button.click()
    qgis_app.processEvents()

    assert not panel.bulk_confirm.isVisible()
    assert sorted(panel.zone.highlighted) == current_fix
    assert sorted(points.selectedFeatureIds()) == sorted(flags)
    assert stored(zone, "SELECT count(*) FROM flags WHERE reviewed") == [(0,)]
    assert stored(zone, "SELECT fid FROM labels WHERE status = 'modified'") == [
        (edited,)
    ]
    assert panel.state["undo"] is None


def test_a_batch_with_nothing_to_fix_says_why_and_cannot_be_confirmed(
    project, labels, panel, qgis_app
):
    road = long_kept_road(labels)
    # The road runs far outside both flags.
    box = QgsGeometry.fromPointXY(road.geometry().asPolyline()[0]).buffer(1, 4)
    fids = [
        add_test_flag(
            project,
            FLAG_AREAS,
            box,
            key=f"test:outside:{n}",
            flag_type="missing_reference_road",
            raw_ids=str(road["raw_id"]),
        )
        for n in range(2)
    ]
    panel.refresh()
    project.mapLayer(FLAG_POINTS).removeSelection()  # the current flag
    project.mapLayer(FLAG_AREAS).selectByIds(fids)

    panel.bulk_fix_button.click()
    qgis_app.processEvents()

    assert panel.bulk_confirm_text.text() == (
        "No missing_reference_road flag can be fixed.\n"
        "2 flags refused: roads run outside the flag area."
    )
    assert not panel.bulk_confirm_button.isEnabled()
    assert panel.zone.highlighted == []


def test_a_mixed_selection_offers_each_flag_type_with_its_count(
    project, zone, labels, panel, qgis_app
):
    flags = add_stub_flags(project, panel, labels, 2)
    points = project.mapLayer(FLAG_POINTS)
    crossing = next(f.id() for f in points.getFeatures() if f["type"] == "crossing")
    # Make the crossing current, then add the stubs to the selection.
    points.selectByIds([crossing])
    qgis_app.processEvents()
    assert panel.state["item"]["type"] == "crossing"
    points.selectByIds([*flags, crossing])

    panel.bulk_fix_button.click()
    qgis_app.processEvents()

    types = panel.bulk_type
    assert types.isVisible()
    assert [types.itemText(i) for i in range(types.count())] == [
        "stub (2)",
        "crossing (1)",
    ]
    # It starts on the current flag's type, though stub has more flags.
    assert types.currentData() == "crossing"
    assert panel.bulk_confirm_text.text().startswith("No crossing flag can be fixed.")
    assert not panel.bulk_confirm_button.isEnabled()

    types.setCurrentIndex(0)
    qgis_app.processEvents()

    assert panel.bulk_confirm.isVisible()
    assert panel.bulk_confirm_text.text().startswith("2 stub flags will be fixed")
    assert sorted(panel.zone.highlighted) == sorted(flags.values())

    panel.bulk_confirm_button.click()
    qgis_app.processEvents()
    assert stored(zone, "SELECT fid FROM flags WHERE reviewed ORDER BY fid") == [
        (fid,) for fid in sorted(flags)
    ]


def test_a_mixed_selection_without_the_current_type_starts_on_the_largest(
    project, labels, panel, qgis_app
):
    flags = add_stub_flags(project, panel, labels, 2)
    assert panel.state["item"]["type"] not in ("stub", "crossing")
    points = project.mapLayer(FLAG_POINTS)
    crossing = next(f.id() for f in points.getFeatures() if f["type"] == "crossing")
    points.selectByIds([*flags, crossing])

    panel.bulk_fix_button.click()

    assert panel.bulk_type.currentData() == "stub"


@pytest.mark.parametrize(
    "act",
    [
        pytest.param(
            lambda panel, points, labels: points.deselect(
                points.selectedFeatureIds()[0]
            ),
            id="flag selection",
        ),
        pytest.param(
            lambda panel, points, labels: pick_label_base(
                panel, QApplication.instance(), "overture"
            ),
            id="road label base",
        ),
        pytest.param(lambda panel, points, labels: panel.bind(None), id="zone"),
        pytest.param(lambda panel, points, labels: panel.act("V"), id="mark reviewed"),
        pytest.param(lambda panel, points, labels: panel.act("."), id="next flag"),
        pytest.param(lambda panel, points, labels: panel.chip_key("]"), id="next chip"),
        pytest.param(
            lambda panel, points, labels: hand_edit(labels, []), id="road edit"
        ),
        pytest.param(
            lambda panel, points, labels: (
                points.startEditing(),
                points.changeAttributeValue(
                    points.selectedFeatureIds()[0],
                    points.fields().indexOf("reviewed"),
                    True,
                ),
            ),
            id="flag edit",
        ),
    ],
)
def test_the_confirmation_closes_without_a_fix_when_the_review_moves_on(
    project, zone, labels, panel, qgis_app, act
):
    flags = add_stub_flags(project, panel, labels, 3)
    points = project.mapLayer(FLAG_POINTS)
    points.selectByIds(list(flags))
    panel.bulk_fix_button.click()
    qgis_app.processEvents()
    assert panel.bulk_confirm.isVisible()

    act(panel, points, labels)
    qgis_app.processEvents()

    assert not panel.bulk_confirm.isVisible()
    fix = panel.state["fix"] if panel.state else None
    expected = sorted(fix["labels"]) if fix else []
    assert sorted(panel.zone.highlighted if panel.zone else []) == expected
    assert sorted(zone.highlighted) == (expected if panel.zone is zone else [])
    named = ", ".join(map(str, flags.values()))
    assert stored(
        zone,
        f"SELECT count(*) FROM labels WHERE fid IN ({named}) AND status = 'deleted'",
    ) == [(0,)]


def test_a_acts_on_the_current_flag_only_when_several_are_selected(
    project, zone, labels, panel, qgis_app
):
    flags = add_stub_flags(project, panel, labels, 2)
    current = panel.state["item"]["fid"]
    assert current not in flags
    project.mapLayer(FLAG_POINTS).selectByIds(list(flags))

    press_in(panel, qgis_app, Qt.Key.Key_A)

    assert stored(zone, "SELECT fid FROM flags WHERE reviewed") == [(current,)]


def fix_flags(project, panel, qgis_app, layer_id, fids):
    """Select ``fids`` alone on the flags layers, and confirm their fixes as
    one batch. The confirmation closes and stays closed."""
    for lid in FLAG_LAYERS:
        project.mapLayer(lid).selectByIds(list(fids) if lid == layer_id else [])
    panel.bulk_fix_button.click()
    qgis_app.processEvents()
    assert panel.bulk_confirm.isVisible()
    panel.bulk_confirm_button.click()
    qgis_app.processEvents()
    assert not panel.bulk_confirm.isVisible()
    assert sorted(panel.zone.highlighted) == sorted(panel.state["fix"]["labels"])


def add_reference_flags(project, panel, labels, *, fixable, refused):
    """Add missing_reference_road flags: ``fixable`` ones that hold their road,
    and ``refused`` ones whose road runs outside them. Returns the two lists
    of fids."""
    roads = [
        f
        for f in labels.getFeatures()
        if f["status"] == "kept" and f.geometry().length() > 50
    ][: fixable + refused]
    assert len(roads) == fixable + refused
    fids = [
        add_test_flag(
            project,
            FLAG_AREAS,
            QgsGeometry.fromRect(road.geometry().boundingBox().buffered(15))
            if n < fixable
            else road.geometry().interpolate(0).buffer(1, 4),
            key=f"test:reference:{road['raw_id']}",
            flag_type="missing_reference_road",
            raw_ids=str(road["raw_id"]),
        )
        for n, road in enumerate(roads)
    ]
    panel.refresh()
    return fids[:fixable], fids[fixable:]


def reviewed_flags(zone):
    return {fid for (fid,) in stored(zone, "SELECT fid FROM flags WHERE reviewed")}


def make_current(panel, fid):
    panel._jump([entry[0] for entry in panel.state["items"]].index(fid))
    assert panel.state["item"]["fid"] == fid


@pytest.mark.parametrize("n_refused", [1, 2])
@pytest.mark.parametrize("hide_reviewed", [False, True])
def test_a_batch_leaves_its_refused_flags_selected_and_the_current_flag_as_it_was(
    project, zone, labels, canvas, panel, qgis_app, n_refused, hide_reviewed
):
    fixable, refused = add_reference_flags(
        project, panel, labels, fixable=2, refused=n_refused
    )
    panel.hide_reviewed.setChecked(hide_reviewed)
    # The batch fixes the current flag, which would move the panel on if no
    # flag were refused.
    current = fixable[0]
    make_current(panel, current)
    view = canvas.extent()

    fix_flags(project, panel, qgis_app, FLAG_AREAS, [*fixable, *refused])

    assert reviewed_flags(zone) == set(fixable)
    assert sorted(selected(project, *FLAG_LAYERS)) == sorted(refused)
    assert panel.state["item"]["fid"] == current
    assert canvas.extent() == view
    count = "1 flag" if n_refused == 1 else "2 flags"
    assert f"({count})" in panel.bulk_fix_button.text()
    assert panel.bulk_fix_button.isEnabled() == (n_refused > 1)

    if n_refused > 1:
        # Checking the refused flags again keeps them selected too.
        panel.bulk_fix_button.click()
        assert panel.bulk_confirm.isVisible()
        panel.bulk_cancel_button.click()
        assert sorted(selected(project, *FLAG_LAYERS)) == sorted(refused)
        assert panel.state["item"]["fid"] == current

    # Clicking a refused flag on the map makes it current, to handle by hand.
    project.mapLayer(FLAG_AREAS).selectByIds(refused[:1])
    qgis_app.processEvents()
    assert panel.state["item"]["fid"] == refused[0]


@pytest.mark.parametrize("hide_reviewed", [False, True])
def test_a_batch_that_fixes_the_current_flag_moves_to_the_next_unreviewed_flag(
    project, zone, labels, canvas, panel, qgis_app, hide_reviewed
):
    flags = list(add_stub_flags(project, panel, labels, 3))
    panel.hide_reviewed.setChecked(hide_reviewed)
    order = [entry[0] for entry in panel.state["items"]]
    current = min(flags, key=order.index)
    following = next(f for f in order[order.index(current) :] if f not in flags)
    make_current(panel, current)
    view = canvas.extent()

    fix_flags(project, panel, qgis_app, FLAG_POINTS, flags)

    assert reviewed_flags(zone) == set(flags)
    assert panel.state["item"]["fid"] == following
    assert selected(project, *FLAG_LAYERS) == [following]
    assert "(1 flag)" in panel.bulk_fix_button.text()
    assert canvas.extent() == view


def test_a_batch_without_the_current_flag_stays_on_it(
    project, zone, labels, canvas, panel, qgis_app
):
    flags = add_stub_flags(project, panel, labels, 2)
    current = next(e[0] for e in reversed(panel.state["items"]) if e[0] not in flags)
    make_current(panel, current)
    view = canvas.extent()

    fix_flags(project, panel, qgis_app, FLAG_POINTS, flags)

    assert reviewed_flags(zone) == set(flags)
    assert panel.state["item"]["fid"] == current
    assert selected(project, *FLAG_LAYERS) == [current]
    assert "(1 flag)" in panel.bulk_fix_button.text()
    assert canvas.extent() == view


@pytest.mark.parametrize("hide_reviewed", [False, True])
def test_with_go_to_next_flag_off_a_batch_stays_on_the_current_flag(
    project, zone, labels, canvas, panel, qgis_app, hide_reviewed
):
    flags = list(add_stub_flags(project, panel, labels, 2))
    panel.next_flag_after_action.setChecked(False)
    panel.hide_reviewed.setChecked(hide_reviewed)
    current = flags[0]
    make_current(panel, current)
    view = canvas.extent()

    fix_flags(project, panel, qgis_app, FLAG_POINTS, flags)

    assert reviewed_flags(zone) == set(flags)
    assert panel.state["item"]["fid"] == current
    assert selected(project, *FLAG_LAYERS) == [current]
    assert "(1 flag)" in panel.bulk_fix_button.text()
    assert canvas.extent() == view
