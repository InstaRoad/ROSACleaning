"""A packaged zone's project, opened in QGIS from a copy of its folder on
another machine: what an annotator sees and what the forms let them do."""

import shutil
import urllib.parse

import pytest
from qgis.core import (
    Qgis,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsFeatureRequest,
    QgsFieldConstraints,
    QgsGeometry,
    QgsLayerTreeModel,
    QgsMapLayerType,
    QgsMapRendererParallelJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsRenderContext,
    QgsSymbolLayer,
    QgsVectorLayer,
    QgsVectorLayerUtils,
)
from qgis.gui import QgsLayerTreeMapCanvasBridge, QgsMapCanvas
from qgis.PyQt.QtCore import Qt

from tests.qgis.conftest import only_dir, open_copy
from tests.sentinel2data.zone_expectations import (
    ADDED_ROAD_CLASSES,
    LABEL_REASONS,
    LABEL_STATUSES,
    MAP_THEMES,
    NGI_AERIAL_URL,
    PROJECT_LAYERS,
)

NULL_VALUE_MAP_KEY = (
    "{2839923C-8B7D-419E-B84B-CA2FE9B80EC7}"  # QGIS ValueMap NULL entry
)
HARD = QgsFieldConstraints.ConstraintStrength.ConstraintStrengthHard

FLAG_LAYER_TYPES = {
    "Flags (points)": ["gap", "stub", "duplicate", "crossing"],
    "Flags (areas)": [
        "additional_reference_road",
        "missing_reference_road",
        "invalid_car_reference_road",
    ],
}


@pytest.fixture(scope="module")
def folder(built, tmp_path_factory):
    zone = only_dir(built / "packaged")
    return tmp_path_factory.mktemp("annotator_machine") / zone.name


@pytest.fixture(scope="module")
def project(built, folder) -> QgsProject:
    return open_copy(only_dir(built / "packaged"), folder)


def layer(project, name):
    (found,) = project.mapLayersByName(name)
    return found


@pytest.fixture(scope="module")
def labels(project):
    return layer(project, "Labels")


def plain(value):
    return None if value is None or str(value) == "NULL" else value


def symbol_layers(symbol):
    return [sl.layerType() for sl in symbol.symbolLayers()] if symbol else []


def symbol_info(symbol):
    """Each symbol layer's type, and for a marker line the shape it repeats."""
    layers = []
    for sl in symbol.symbolLayers():
        entry = {"type": sl.layerType()}
        sub = sl.subSymbol()
        if (
            sub is not None
            and sub.symbolLayerCount()
            and hasattr(sub.symbolLayer(0), "shape")
        ):
            entry["marker"] = sub.symbolLayer(0).shape().name
        layers.append(entry)
    return layers


def categories(renderer):
    """A categorized renderer's categories: value -> symbol layers and fill alphas."""
    return {
        str(c.value()): {
            "symbol_layers": symbol_layers(c.symbol()),
            "fill_alpha": [sl.color().alpha() for sl in c.symbol().symbolLayers()],
        }
        for c in renderer.categories()
    }


def field_info(lyr):
    fields = {}
    cfg = lyr.editFormConfig()
    for i, field in enumerate(lyr.fields()):
        setup = lyr.editorWidgetSetup(i)
        entry = {"widget": setup.type(), "editable": not cfg.readOnly(i)}
        if setup.type() == "ValueRelation":
            entry["relation"] = {
                k: setup.config().get(k) for k in ("Layer", "Key", "Value", "AllowNull")
            }
        if setup.type() == "ValueMap":
            values = []
            for item in setup.config().get("map", []):
                values.extend(item.values())
            entry["values"] = [None if v == NULL_VALUE_MAP_KEY else v for v in values]
        fields[field.name()] = entry
    return fields


def value_map(lyr, field):
    return [
        v
        for d in lyr.editorWidgetSetup(lyr.fields().indexOf(field)).config()["map"]
        for v in d.values()
    ]


def new_road(lyr, road_class=None):
    """Digitise a road in an edit session, then pick ``road_class`` for it,
    as an annotator does in the attribute form. Returns its saved attributes.
    The edit is rolled back, so the GeoPackage is untouched."""
    fields = lyr.fields()
    lyr.startEditing()
    feat = QgsVectorLayerUtils.createFeature(
        lyr,
        QgsGeometry.fromWkt("LINESTRING(370300 6249300, 370400 6249300)"),
        context=lyr.createExpressionContext(),
    )
    lyr.addFeature(feat)
    if road_class is not None:
        lyr.changeAttributeValue(feat.id(), fields.indexOf("road_class"), road_class)
    saved = lyr.getFeature(feat.id())
    out = {f.name(): plain(saved.attribute(i)) for i, f in enumerate(fields)}
    lyr.rollBack()
    return out


def flag_looks(lyr, types, reviewed_values=(False, True)):
    """For a flag of each type, not reviewed and reviewed, the legend class
    QGIS draws it with, its symbol colour and opacity, and its label text.
    Keyed ``<type>/reviewed`` or ``<type>/not reviewed``."""
    renderer, labeling = lyr.renderer(), lyr.labeling()
    settings = labeling.settings() if labeling else None
    label_expr = QgsExpression(settings.fieldName) if settings else None
    context = QgsRenderContext()
    context.setExpressionContext(lyr.createExpressionContext())
    renderer.startRender(context, lyr.fields())
    legend = {i.ruleKey(): i.label() for i in renderer.legendSymbolItems()}
    looks = {}
    fid = 0
    for flag_type in types:
        for reviewed in reviewed_values:
            fid += 1
            feat = QgsFeature(lyr.fields())
            # The label expression reads $id, so a probe needs a feature id.
            feat.setId(fid)
            feat.setAttribute("type", flag_type)
            feat.setAttribute("reviewed", reviewed)
            context.expressionContext().setFeature(feat)
            symbol = renderer.symbolForFeature(feat, context)
            keys = renderer.legendKeysForFeature(feat, context)
            looks[f"{flag_type}/{'reviewed' if reviewed else 'not reviewed'}"] = {
                "fid": fid,
                "class": [legend[k] for k in keys],
                "colour": symbol.color().name() if symbol else None,
                "opacity": symbol.color().alpha() if symbol else None,
                "shape": symbol.symbolLayer(0).shape().name
                if symbol and hasattr(symbol.symbolLayer(0), "shape")
                else None,
                "label": label_expr.evaluate(context.expressionContext())
                if label_expr
                else None,
            }
    renderer.stopRender(context)
    return looks


def all_flag_looks(lyr):
    return flag_looks(lyr, value_map(lyr, "type"))


def test_project_opens_in_qgis_with_every_layer_loading_from_the_moved_folder(
    project, folder
):
    root = project.layerTreeRoot()
    assert [n.name() for n in root.findLayers()] == PROJECT_LAYERS
    # A tree node whose layer id QGIS didn't keep shows no layer in the panel.
    assert [n.name() for n in root.findLayers() if n.layer() is None] == []
    assert project.crs().authid() == "EPSG:32735"
    for lyr in project.mapLayers().values():
        assert lyr.isValid(), lyr.name()
        if lyr.name() != "NGI aerial":
            assert lyr.source().startswith(str(folder)), (lyr.name(), lyr.source())
    assert (
        layer(project, "Labels").featureCount()
        == layer(project, "Raw labels").featureCount()
        == 14
    )
    tiles = layer(project, "Tiles")
    assert tiles.featureCount() == 9
    kept_tiles = sum(1 for f in tiles.getFeatures() if f["status"] == "kept")
    assert kept_tiles > 0
    assert layer(project, "Chips").featureCount() == 16 * kept_tiles
    assert layer(project, "Sentinel-2 RGB").bandCount() == 4


def test_reference_imagery_is_an_xyz_layer_of_the_ngi_aerial(project):
    aerial = layer(project, "NGI aerial")
    assert aerial.providerType() == "wms"
    source = urllib.parse.unquote(
        aerial.source()
    )  # QGIS stores the URL percent-encoded
    assert "type=xyz" in source and f"url={NGI_AERIAL_URL}" in source
    assert project.layerTreeRoot().findLayer(aerial.id()).isVisible()


def test_raw_labels_and_tiles_are_read_only_and_labels_and_chips_are_editable(project):
    assert layer(project, "Raw labels").readOnly()
    assert layer(project, "Tiles").readOnly()
    assert not layer(project, "Labels").readOnly()
    assert not layer(project, "Chips").readOnly()


def test_labels_value_lists_restrict_status_and_road_class(project, labels):
    fields = field_info(labels)
    assert fields["status"]["widget"] == "ValueMap"
    assert fields["status"]["values"] == LABEL_STATUSES
    # The road class list is the version's added road classes, so it follows
    # the road label base.
    assert fields["road_class"]["widget"] == "ValueRelation"
    assert fields["road_class"]["relation"]["AllowNull"] is False
    config = labels.editorWidgetSetup(labels.fields().indexOf("road_class")).config()
    table = project.mapLayer(config["Layer"])
    assert table.isValid() and table.readOnly()
    assert table.source().startswith(str(project.homePath()) + "/cdngi/")
    assert [f["road_class"] for f in table.getFeatures()] == [
        c for c, _, _ in ADDED_ROAD_CLASSES["cdngi"]
    ]
    assert not fields["raw_id"]["editable"]


def test_the_reason_list_offers_only_the_reasons_the_rows_status_allows(
    project, labels
):
    reason = field_info(labels)["reason"]
    assert reason["widget"] == "ValueRelation"
    assert reason["relation"]["AllowNull"] is True
    # The widget's layer filtered by its expression, with the row in a form
    # scope as the attribute form evaluates it.
    config = labels.editorWidgetSetup(labels.fields().indexOf("reason")).config()
    reasons = project.mapLayer(config["Layer"])
    offered = {}
    for status in LABEL_STATUSES:
        feat = QgsFeature(labels.fields())
        feat.setAttribute("status", status)
        context = QgsExpressionContext()
        context.appendScope(QgsExpressionContextUtils.formScope(feat))
        request = QgsFeatureRequest(QgsExpression(config["FilterExpression"]), context)
        offered[status] = [str(f[config["Key"]]) for f in reasons.getFeatures(request)]
    assert offered == {**LABEL_REASONS, "kept": [], "proposed": []}
    table = layer(project, "Label reasons")
    assert (
        table.isValid()
        and table.readOnly()
        and table.featureCount() == sum(map(len, LABEL_REASONS.values()))
    )


def test_the_labels_constraint_refuses_a_reason_the_status_does_not_allow(labels):
    idx = labels.fields().indexOf("reason")

    def allowed(status, reason):
        feat = QgsVectorLayerUtils.createFeature(
            labels, context=labels.createExpressionContext()
        )
        feat.setAttribute("status", status)
        feat.setAttribute("reason", reason)
        return QgsVectorLayerUtils.validateAttribute(labels, feat, idx, HARD)[0]

    assert {
        f"{s}/{r}": allowed(s, r)
        for s, r in [
            ("added", "gap"),
            ("added", "stub"),
            ("added", None),
            ("deleted", "stub"),
            ("deleted", "missing_reference_road"),
            ("deleted", "gap"),
            ("modified", "misalignment"),
            ("modified", "gap"),
            ("kept", None),
            ("kept", "misalignment"),
            ("proposed", None),
            ("proposed", "gap"),
        ]
    } == {
        "added/gap": True,
        "added/stub": False,
        "added/None": False,
        "deleted/stub": True,
        "deleted/missing_reference_road": True,
        "deleted/gap": False,
        "modified/misalignment": True,
        "modified/gap": False,
        "kept/None": True,
        "kept/misalignment": False,
        "proposed/None": True,
        "proposed/gap": False,
    }


def test_choosing_an_added_roads_class_sets_its_scale_and_buffer(labels):
    for road_class, scale, buffer in ADDED_ROAD_CLASSES["cdngi"]:
        road = new_road(labels, road_class)
        assert (road["scale_class"], road["buffer"]) == (scale, buffer), road_class
    default = new_road(labels)
    assert (
        default["status"],
        default["road_class"],
        default["scale_class"],
        default["buffer"],
    ) == (
        "added",
        "Street",
        "small",
        4.0,
    )
    assert default["raw_id"] is None


def test_labels_are_styled_by_status(labels):
    renderer = labels.renderer()
    assert (
        renderer.type() == "categorizedSymbol" and renderer.classAttribute() == "status"
    )
    assert sorted(categories(renderer)) == sorted(LABEL_STATUSES)


def test_tile_grid_outlines_kept_hatches_no_road_and_greys_out_the_rest(project):
    tiles = layer(project, "Tiles")
    renderer = tiles.renderer()
    assert (
        renderer.type() == "categorizedSymbol" and renderer.classAttribute() == "status"
    )
    cats = categories(renderer)
    assert sorted(cats) == ["dropped_nan", "dropped_no_road", "kept", "untiled"]
    assert cats["kept"]["symbol_layers"] == ["SimpleFill"] and cats["kept"][
        "fill_alpha"
    ] == [0]
    assert "LinePatternFill" in cats["dropped_no_road"]["symbol_layers"]
    for status in ("dropped_nan", "untiled"):
        assert (
            cats[status]["symbol_layers"] == ["SimpleFill"]
            and cats[status]["fill_alpha"][0] > 0
        )
    fields = field_info(tiles)
    assert set(fields).isdisjoint({"reviewed", "note", "annotator"})
    assert not any(fields[f]["editable"] for f in ("tile_id", "row", "col", "status"))


def test_chips_layer_has_dashed_outline_chip_name_labels_and_green_reviewed_fill(
    project,
):
    chips = layer(project, "Chips")
    assert chips.id() == "rosa_zone_chips"
    assert chips.geometryType() == Qgis.GeometryType.Polygon
    assert chips.labelsEnabled()
    settings = chips.labeling().settings()
    assert settings.isExpression
    # Each chip's map label is its chess-grid name; the first is the zone's
    # north-west chip.
    labels = []
    for feature in chips.getFeatures():
        context = QgsExpressionContext(
            QgsExpressionContextUtils.globalProjectLayerScopes(chips)
        )
        context.setFeature(feature)
        labels.append(QgsExpression(settings.fieldName).evaluate(context))
    assert labels == [feature["chip"] for feature in chips.getFeatures()]
    assert labels[:5] == ["A1", "B1", "C1", "D1", "A2"]

    renderer = chips.renderer()
    assert renderer.type() == "categorizedSymbol"
    by_value = {
        str(c.value()): {
            "stroke": c.symbol().symbolLayer(0).strokeStyle(),
            "brush": c.symbol().symbolLayer(0).brushStyle(),
            "rgba": c.symbol().symbolLayer(0).color().getRgb(),
        }
        for c in renderer.categories()
    }
    assert sorted(by_value) == ["reviewed", "unreviewed"]
    reviewed_sl, unreviewed_sl = by_value["reviewed"], by_value["unreviewed"]
    assert reviewed_sl["stroke"] == Qt.PenStyle.DashLine
    assert unreviewed_sl["stroke"] == Qt.PenStyle.DashLine
    assert unreviewed_sl["brush"] == Qt.BrushStyle.NoBrush
    assert reviewed_sl["brush"] == Qt.BrushStyle.SolidPattern
    r, g, _b, a = reviewed_sl["rgba"]
    assert g > r and 0 < a < 255

    fields = field_info(chips)
    assert (fields["reviewed"]["widget"], fields["reviewed"]["editable"]) == (
        "CheckBox",
        False,
    )
    reviewed_idx = chips.fields().indexOf("reviewed")
    assert chips.defaultValueDefinition(reviewed_idx).expression() == "false"
    assert fields["annotator"]["editable"]
    assert not any(
        fields[f]["editable"] for f in ("tile_fid", "chip", "grid_row", "grid_col")
    )


def test_flags_load_as_point_and_area_views_with_a_reviewed_checkbox(project):
    assert layer(project, "Flags (points)").geometryType() == Qgis.GeometryType.Point
    assert layer(project, "Flags (areas)").geometryType() == Qgis.GeometryType.Polygon
    for name in FLAG_LAYER_TYPES:
        flags = layer(project, name)
        fields = field_info(flags)
        assert "decision" not in fields
        assert (fields["reviewed"]["widget"], fields["reviewed"]["editable"]) == (
            "CheckBox",
            True,
        )
        reviewed = flags.fields().indexOf("reviewed")
        assert flags.defaultValueDefinition(reviewed).expression() == "false"
        assert fields["type"]["values"] == [
            "gap",
            "stub",
            "duplicate",
            "crossing",
            "additional_reference_road",
            "missing_reference_road",
            "invalid_car_reference_road",
        ]
        assert not any(
            fields[f]["editable"]
            for f in ("flag_key", "type", "detector", "raw_ids", "proposal_fid")
        )


def test_each_flag_type_draws_differently_and_says_its_type_on_the_map(project):
    for name, types in FLAG_LAYER_TYPES.items():
        flags = layer(project, name)
        assert flags.labelsEnabled(), name
        looks = all_flag_looks(flags)
        pending = [looks[f"{t}/not reviewed"] for t in types]
        assert [p["class"] for p in pending] == [[t] for t in types], name
        assert len({(p["colour"], p["shape"]) for p in pending}) == len(types), name
        for t in types:
            pending_flag = looks[f"{t}/not reviewed"]
            assert pending_flag["label"] == f"#{pending_flag['fid']} {t}"


def test_reviewed_flags_go_grey_at_low_opacity_and_say_so_on_the_map(project):
    for name, types in FLAG_LAYER_TYPES.items():
        looks = all_flag_looks(layer(project, name))
        for t in types:
            pending, done = looks[f"{t}/not reviewed"], looks[f"{t}/reviewed"]
            assert done["class"] == ["reviewed"], (name, t)
            assert done["colour"] == "#969696" and done["colour"] != pending["colour"]
            assert done["opacity"] < pending["opacity"] / 2
            assert done["label"] == f"#{done['fid']} {t} · reviewed"


def test_reference_roads_are_a_read_only_line_of_circles(project):
    reference = layer(project, "Reference roads")
    # The CDNGI version's reference: the two Overture roads in the zone.
    assert reference.readOnly() and reference.featureCount() == 2
    assert reference.source().startswith(str(project.homePath()) + "/cdngi/")
    assert reference.renderer().type() == "singleSymbol"
    assert symbol_info(reference.renderer().symbol()) == [
        {"type": "MarkerLine", "marker": "Circle"}
    ]
    assert project.layerTreeRoot().findLayer(reference.id()).isVisible()


def test_reference_roads_all_classes_is_read_only_hidden_and_draws_excluded_classes_ivory(
    project,
):
    roads = layer(project, "Reference roads (all classes)")
    assert roads.readOnly()
    assert roads.source().startswith(str(project.homePath()) + "/cdngi/")
    assert not project.layerTreeRoot().findLayer(roads.id()).isVisible()
    # The two Overture roads of Reference roads, and the track it leaves out.
    by_class = {f["road_class"]: bool(f["excluded"]) for f in roads.getFeatures()}
    assert by_class == {"primary": False, "residential": False, "track": True}
    renderer = roads.renderer()
    assert renderer.type() == "categorizedSymbol"
    cats = renderer.categories()  # keeps the symbols alive
    looks = {str(c.value()): c.symbol() for c in cats}
    assert sorted(looks) == ["excluded", "kept"]
    assert symbol_info(looks["kept"]) == [{"type": "MarkerLine", "marker": "Circle"}]
    # An ivory dashed line on a wider dark dashed outline, gaps lined up.
    outline, ivory = looks["excluded"].symbolLayers()
    for line in (outline, ivory):
        assert line.layerType() == "SimpleLine"
        assert line.penStyle() == Qt.PenStyle.DashLine
        assert line.useCustomDashPattern()
    assert outline.customDashVector() == ivory.customDashVector()
    assert outline.customDashPatternUnit() == ivory.customDashPatternUnit()
    assert outline.color().getRgb() == (40, 40, 40, 255)
    assert ivory.color().getRgb() == (255, 255, 240, 200)
    assert ivory.width() == 0.5
    assert outline.width() > ivory.width()
    category = QgsExpression(renderer.classAttribute())
    context = QgsExpressionContext()
    for feat in roads.getFeatures():
        context.setFeature(feat)
        assert category.evaluate(context) == (
            "excluded" if feat["excluded"] else "kept"
        )


def test_snapping_never_uses_reference_roads_or_chips(project):
    snapping = project.snappingConfig()
    assert not snapping.enabled()  # off until the annotator turns it on
    assert snapping.mode().name == "AdvancedConfiguration"
    per_layer = {
        lyr.name(): s.enabled() for lyr, s in snapping.individualLayerSettings().items()
    }
    assert per_layer["Reference roads"] is False
    assert per_layer["Reference roads (all classes)"] is False
    assert per_layer["Chips"] is False
    assert per_layer["Buildings"] is False
    assert per_layer["Labels"] is True


def test_buildings_are_read_only_hidden_at_start_and_drawn_with_a_light_fill(project):
    buildings = layer(project, "Buildings")
    assert buildings.isValid() and buildings.readOnly()
    # One file at the zone folder's root, shared by both versions.
    assert buildings.source().startswith(f"{project.homePath()}/{project.baseName()}_buildings.gpkg")
    assert not project.layerTreeRoot().findLayer(buildings.id()).isVisible()
    assert sorted(f["id"] for f in buildings.getFeatures()) == ["cut", "inside"]
    (fill,) = buildings.renderer().symbol().symbolLayers()
    assert fill.layerType() == "SimpleFill"
    assert fill.color().alpha() < 255


def test_four_map_themes_each_show_the_review_layers_over_one_imagery(project):
    themes = project.mapThemeCollection()
    assert sorted(themes.mapThemes()) == sorted(MAP_THEMES)
    for name, shown in MAP_THEMES.items():
        layers = [project.mapLayer(i) for i in themes.mapThemeVisibleLayerIds(name)]
        assert sorted(lyr.name() for lyr in layers) == sorted(shown), name


def test_the_road_categories_theme_draws_large_and_medium_roads_bold_and_small_faded(
    project, labels
):
    themes, root = project.mapThemeCollection(), project.layerTreeRoot()
    constraint = labels.fields().field("reason").constraints().constraintExpression()
    themes.applyTheme("Road categories", root, QgsLayerTreeModel(root))
    try:
        renderer = labels.renderer()
        assert renderer.type() == "categorizedSymbol"
        # Each category's symbol lives as long as the categories list.
        listed = renderer.categories()
        looks = {str(c.value()): c.symbol() for c in listed}
        assert sorted(looks) == ["large", "medium", "small"]
        width = {k: s.width() for k, s in looks.items()}
        alpha = {k: s.color().alpha() for k, s in looks.items()}
        assert width["large"] >= width["medium"] > width["small"]
        assert alpha["small"] < alpha["medium"] == alpha["large"]
        # Only the roads: deleted and proposed rows are not drawn.
        context = QgsRenderContext()
        renderer.startRender(context, labels.fields())
        deleted = next(labels.getFeatures())
        deleted["status"] = "deleted"
        assert renderer.symbolForFeature(deleted, context) is None
        renderer.stopRender(context)
        # The form's rules stay as they are.
        assert (
            labels.fields().field("reason").constraints().constraintExpression()
            == constraint
        )
    finally:
        themes.applyTheme("NGI aerial", root, QgsLayerTreeModel(root))
    assert labels.renderer().classAttribute() == "status"


def test_the_project_opens_as_the_ngi_aerial_theme(project):
    root = project.layerTreeRoot()
    shown = [n.name() for n in root.findLayers() if n.isVisible()]
    assert sorted(shown) == sorted(MAP_THEMES["NGI aerial"])


def preview_width(preview, buffer):
    """The width the Final preview draws a road whose ``buffer`` is ``buffer``."""
    (line,) = preview.renderer().symbol().symbolLayers()
    width = line.dataDefinedProperties().property(QgsSymbolLayer.Property.StrokeWidth)
    assert width.isActive()
    feat = QgsFeature(preview.fields())
    feat.setAttribute("buffer", buffer)
    context = preview.createExpressionContext()
    context.setFeature(feat)
    value, ok = width.valueAsDouble(context, line.width())
    assert ok
    return value, line.widthUnit()


def test_final_preview_draws_each_road_as_wide_as_its_training_mask_in_metres(
    project,
):
    preview = layer(project, "Final preview")
    assert preview.readOnly()
    assert (
        preview.source().split("|")[0]
        == layer(project, "Labels").source().split("|")[0]
    )
    # buffer is the distance the mask is buffered out on each side.
    assert preview_width(preview, 5.0) == (10.0, Qgis.RenderUnit.MapUnits)
    assert preview_width(preview, 8.0) == (16.0, Qgis.RenderUnit.MapUnits)
    per_layer = {
        lyr.name(): s.enabled()
        for lyr, s in project.snappingConfig().individualLayerSettings().items()
    }
    assert per_layer["Final preview"] is False


def test_final_preview_shows_only_the_rows_that_ship(built, tmp_path):
    """On the zone after detect, which holds proposed rows, with one row
    deleted and one modified by hand."""
    zone = tmp_path / "zone"
    shutil.copytree(only_dir(built / "zones"), zone)
    other = QgsProject()
    (qgs,) = zone.glob("*.qgs")
    assert other.read(str(qgs))
    (labels_layer,) = other.mapLayersByName("Labels")
    (preview,) = other.mapLayersByName("Final preview")
    kept = sorted(f.id() for f in labels_layer.getFeatures() if f["status"] == "kept")
    status, reason = (labels_layer.fields().indexOf(n) for n in ("status", "reason"))
    labels_layer.startEditing()
    for fid, values in (
        (kept[0], ("deleted", "stub")),
        (kept[-1], ("modified", "moved")),
    ):
        labels_layer.changeAttributeValues(fid, dict(zip((status, reason), values)))
    assert labels_layer.commitChanges()
    preview.reload()

    statuses = {f.id(): f["status"] for f in labels_layer.getFeatures()}
    assert {"kept", "modified", "deleted", "proposed"} <= set(statuses.values())
    assert sorted(f.id() for f in preview.getFeatures()) == sorted(
        fid for fid, st in statuses.items() if st in ("kept", "modified", "added")
    )
    other.clear()


def test_final_preview_draws_on_first_activation_without_moving_the_map(
    built, tmp_path, qgis_app
):
    """Switching from a review theme to Final preview on a cached map canvas
    must draw Final preview immediately at the same extent, not Labels's
    cached preview image."""
    zone = tmp_path / "zone"
    shutil.copytree(only_dir(built / "zones"), zone)
    other = QgsProject()
    (qgs,) = zone.glob("*.qgs")
    assert other.read(str(qgs))

    canvas = QgsMapCanvas()
    canvas.resize(200, 200)
    canvas.show()
    canvas.setCachingEnabled(True)
    canvas.setParallelRenderingEnabled(True)
    canvas.setPreviewJobsEnabled(True)
    bridge = QgsLayerTreeMapCanvasBridge(other.layerTreeRoot(), canvas)
    canvas.setDestinationCrs(other.crs())

    try:
        (labels_layer,) = other.mapLayersByName("Labels")
        assert isinstance(labels_layer, QgsVectorLayer)
        (preview_layer,) = other.mapLayersByName("Final preview")
        (s2_rgb,) = other.mapLayersByName("Sentinel-2 RGB")

        kept = next(f for f in labels_layer.getFeatures() if f["status"] == "kept")
        mid = kept.geometry().interpolate(kept.geometry().length() / 2).asPoint()
        view = QgsRectangle(mid.x() - 50, mid.y() - 50, mid.x() + 50, mid.y() + 50)
        canvas.setExtent(view)

        themes = other.mapThemeCollection()
        root = other.layerTreeRoot()
        assert themes is not None and root is not None
        # Start in Sentinel-2 RGB so Labels renders into the canvas cache first.
        themes.applyTheme("Sentinel-2 RGB", root, QgsLayerTreeModel(root))
        canvas.refresh()
        qgis_app.processEvents()
        canvas.waitWhileRendering()

        def reference_centre_rgb(layers):
            settings = QgsMapSettings(canvas.mapSettings())
            settings.setLayers(layers)
            job = QgsMapRendererParallelJob(settings)
            job.start()
            job.waitForFinished()
            img = job.renderedImage()
            return img.pixelColor(img.width() // 2, img.height() // 2).getRgb()

        expected_preview = reference_centre_rgb([preview_layer, s2_rgb])
        imagery_only = reference_centre_rgb([s2_rgb])
        labels_over_rgb = reference_centre_rgb([labels_layer, s2_rgb])
        assert expected_preview != imagery_only
        assert expected_preview != labels_over_rgb

        before_extent = QgsRectangle(canvas.extent())
        themes.applyTheme("Final preview", root, QgsLayerTreeModel(root))
        qgis_app.processEvents()
        canvas.waitWhileRendering()

        assert canvas.extent() == before_extent
        viewport = canvas.viewport()
        assert viewport is not None
        rendered = viewport.grab().toImage()
        centre = rendered.pixelColor(
            rendered.width() // 2, rendered.height() // 2
        ).getRgb()
        assert centre == expected_preview
    finally:
        del bridge
        canvas.close()
        other.clear()


def test_sentinel2_shows_as_true_colour_and_nir_false_colour(project):
    def rgb_bands(lyr):
        r = lyr.renderer()
        assert r.type() == "multibandcolor"
        return [r.redBand(), r.greenBand(), r.blueBand()]

    rgb, false_colour = (
        layer(project, "Sentinel-2 RGB"),
        layer(project, "Sentinel-2 false colour"),
    )
    assert rgb.type() == false_colour.type() == QgsMapLayerType.RasterLayer
    assert rgb_bands(rgb) == [1, 2, 3]
    assert rgb_bands(false_colour) == [4, 1, 2]
    assert rgb.source() == false_colour.source()


def test_splitting_a_label_keeps_its_raw_id_and_attributes_on_both_pieces(labels):
    # Split road raw_id 1 across its midpoint, as the Split Features tool does.
    feat = next(f for f in labels.getFeatures() if f["raw_id"] == 1)
    mid = feat.geometry().interpolate(feat.geometry().length() / 2).asPoint()
    labels.startEditing()
    labels.selectByIds([feat.id()])
    cut = [
        QgsPointXY(mid.x() - 50, mid.y() - 50),
        QgsPointXY(mid.x() + 50, mid.y() + 50),
    ]
    result = labels.splitFeatures(cut, True)
    pieces = [
        {
            f.name(): plain(p.attribute(i))
            for i, f in enumerate(labels.fields())
            if f.name() != "fid"
        }
        for p in labels.getFeatures()
        if p["raw_id"] == 1
    ]
    labels.rollBack()
    labels.removeSelection()
    assert result == Qgis.GeometryOperationResult.Success
    assert len(pieces) == 2
    assert pieces[0] == pieces[1]
    assert (pieces[0]["raw_id"], pieces[0]["status"]) == (1, "kept")


def test_existing_roads_keep_their_raw_class_or_take_an_added_class_and_added_roads_take_an_allowed_class(
    labels,
):
    idx = labels.fields().indexOf("road_class")

    def ok(feat, value):
        feat = QgsFeature(feat)
        feat.setAttribute(idx, value)
        return QgsVectorLayerUtils.validateAttribute(labels, feat, idx, HARD)[0]

    existing = next(f for f in labels.getFeatures() if f["road_class"] == "Other Road")
    added = QgsVectorLayerUtils.createFeature(
        labels, context=labels.createExpressionContext()
    )
    assert ok(existing, "Other Road")
    # The category pass reclassifies a road to one of the added classes.
    assert ok(existing, "Street")
    assert not ok(existing, "National Road")
    assert ok(added, "Main Road")
    assert not ok(added, "National Road")
