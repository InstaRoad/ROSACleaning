"""The review queue plugin's zone layer, panel and client in QGIS, on a copy
of the train zone after ``detect``, with a real review service behind them."""

import os
import sqlite3

import pytest
from qgis.core import (
    QgsFeature,
    QgsGeometry,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsVectorLayer,
    QgsVectorLayerUtils,
)
from qgis.gui import QgsMapCanvas
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtWidgets import QAction, QApplication, QMainWindow
from rosa_review_queue.client import ReviewClient
from rosa_review_queue.panel import ReviewPanel
from rosa_review_queue.zone import FLAG_AREAS, FLAG_POINTS, LABELS, S2_RGB, TILES, Zone

from tests.qgis.conftest import only_dir, open_copy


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
    unsaved hand edit on another road and an unsaved decision on the flag."""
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
    # Saved only after the accept, this decision would leave the flag
    # needs_qgis on an accepted proposal.
    flag_points = project.mapLayer(FLAG_POINTS)
    flag_points.startEditing()
    flag_points.changeAttributeValue(
        item["fid"], flag_points.fields().indexOf("decision"), "needs_qgis"
    )
    buffer_modified = labels.isModified() and flag_points.isModified()

    zone.save_hand_edits()
    answer = client.ask(
        "decide", zone.gpkg, fid=item["fid"], decision="real", annotator="Thandi"
    )
    zone.reload()
    zone.show(canvas, answer["state"]["item"], show_s2=True)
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
        "SELECT decision, annotator FROM flags WHERE fid = ?",
        accepted["first"]["fid"],
    ) == [("real", "Thandi")]


def test_qgis_zooms_to_and_selects_the_next_item_with_sentinel_2_on(
    project, canvas, accepted
):
    following = accepted["next"]
    assert canvas.extent().contains(QgsPointXY(*following["location"]))
    selected = sorted(
        project.mapLayer(lid).selectedFeatureIds()[0]
        for lid in (FLAG_POINTS, FLAG_AREAS, TILES)
        if project.mapLayer(lid).selectedFeatureIds()
    )
    assert selected == [following["fid"]]
    assert project.layerTreeRoot().findLayer(S2_RGB).isVisible()


def test_a_selected_area_flag_is_outlined_not_filled(project, zone):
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
    # opaque white here, which would hide what lies inside the flag.
    areas = project.mapLayer(FLAG_AREAS)
    tile = next(project.mapLayer(TILES).getFeatures())
    area = QgsFeature(areas.fields())
    area.setGeometry(QgsGeometry.fromRect(tile.geometry().boundingBox().buffered(-100)))
    area["type"], area["decision"] = "missing_reference_road", "pending"
    areas.dataProvider().addFeatures([area])
    view = tile.geometry().boundingBox()
    imagery = inside_pixel(view)
    areas.selectByIds([max(f.id() for f in areas.getFeatures())])
    assert inside_pixel(view, areas) != imagery
    zone.outline_selection()
    assert inside_pixel(view, areas) == imagery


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


def test_the_panel_keys_win_over_qgis_window_shortcuts_but_not_in_the_note(
    accepted, window, panel, qgis_app
):
    # The window binds the panel's keys window-wide, as QGIS binds S, T and R.
    fired = []
    for key in "SRTB":
        action = QAction(key, window)
        action.setShortcut(key)
        action.triggered.connect(lambda _=False, k=key: fired.append(k))
        window.addAction(action)
    panel.body.setFocus()
    qgis_app.processEvents()
    before = panel.state["index"]
    for key in (Qt.Key.Key_S, Qt.Key.Key_Comma):
        QTest.keyClick(QApplication.focusWidget(), key)
        qgis_app.processEvents()
    assert panel.show_s2.isChecked()
    assert panel.state["index"] == before - 1
    assert fired == []
    panel.note.setEnabled(True)
    panel.note.setFocus()
    QTest.keyClicks(panel.note, "SRTB")
    assert panel.note.text() == "SRTB"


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
    ]
    assert [panel.add_reason.itemData(i) for i in range(panel.add_reason.count())] == [
        "gap",
        "additional_reference_road",
        "identified_satellite_road",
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


# --- the basemap switch ----------------------------------------------------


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
            "categories": [c.value() for c in renderer.categories()] if hasattr(renderer, "categories") else None,
            "widgets": [layer.editorWidgetSetup(i).type() for i in range(len(layer.fields()))],
        }
    return out


def pick_basemap(panel, qgis_app, basemap):
    """Pick ``basemap`` in the panel's list, as an annotator does."""
    index = panel.basemap.findData(basemap)
    panel.basemap.setCurrentIndex(index)
    panel.basemap.activated.emit(index)
    qgis_app.processEvents()


def test_switching_the_basemap_repoints_every_zone_layer_with_its_style_and_rebuilds_the_queue(
    project, zone, panel, client, qgis_app
):
    root = zone.root
    overture_gpkg = os.path.join(root, "overture", os.path.basename(zone.gpkg))
    # Work in the Overture version only, so its queue differs from CDNGI's.
    item = client.ask("state", overture_gpkg)["state"]["item"]
    client.ask("decide", overture_gpkg, fid=item["fid"], decision="not_defect", annotator="Thandi")
    cdngi_state = client.ask("state", zone.gpkg)["state"]
    before = looks(project)
    assert {version_of(project.mapLayer(i)) for i in before} == {"cdngi"}
    assert panel.basemap.currentData() == "cdngi" and panel.basemap.isEnabled()

    pick_basemap(panel, qgis_app, "overture")

    after = looks(project)
    assert after.keys() == before.keys()
    for layer_id in after:
        layer = project.mapLayer(layer_id)
        assert layer.isValid() and version_of(layer) == "overture", layer.name()
        assert after[layer_id] == before[layer_id], layer.name()
    with open(os.path.join(root, "basemap")) as f:
        assert f.read() == "overture\n"
    assert panel.zone.gpkg == overture_gpkg and panel.zone.basemap == "overture"
    assert panel.state == client.ask("state", overture_gpkg)["state"] != cdngi_state
    assert project.isDirty()
    # The road class list is the Overture version's.
    config = project.mapLayer(LABELS).editorWidgetSetup(project.mapLayer(LABELS).fields().indexOf("road_class")).config()
    assert [f["road_class"] for f in project.mapLayer(config["Layer"]).getFeatures()] == [
        "unclassified", "primary", "residential",
    ]


def test_switching_saves_open_edits_into_the_version_they_were_made_in_and_back_again_keeps_them(
    project, zone, labels, panel, qgis_app
):
    kept = next(f.id() for f in labels.getFeatures() if f["status"] == "kept")
    labels.startEditing()
    labels.changeAttributeValue(kept, labels.fields().indexOf("status"), "modified")
    labels.changeAttributeValue(kept, labels.fields().indexOf("reason"), "moved")

    pick_basemap(panel, qgis_app, "overture")

    assert not labels.isEditable()
    assert stored(zone, "SELECT status, reason FROM labels WHERE fid = ?", kept) == [("modified", "moved")]
    pick_basemap(panel, qgis_app, "cdngi")
    assert version_of(labels) == "cdngi"
    assert (labels.getFeature(kept)["status"], labels.getFeature(kept)["reason"]) == ("modified", "moved")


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
        pick_basemap(panel, qgis_app, "overture")

        assert panel.basemap.currentData() == "cdngi" and panel.zone.basemap == "cdngi"
        assert {version_of(lyr) for lyr in project.mapLayers().values()} == {"cdngi", ""}
        with open(os.path.join(zone.root, "basemap")) as f:
            assert f.read().strip() == "cdngi"
        assert "could not be saved" in panel.message.text()
    finally:
        lock.execute("ROLLBACK")
        lock.close()
        labels.rollBack()


def test_a_project_saved_on_the_other_version_opens_on_the_one_the_basemap_file_names(project, zone):
    with open(os.path.join(zone.root, "basemap"), "w") as f:
        f.write("overture\n")

    followed = zone.follow_basemap_file()

    assert followed.basemap == "overture"
    assert {version_of(lyr) for lyr in project.mapLayers().values()} == {"overture", ""}
