"""Writes the per-zone QGIS project (``.qgs``) without needing QGIS installed.

The project opens ready to edit in plain QGIS 3 (no plugin): every local
layer is referenced relative to the zone folder, so the folder can be copied
between annotators' machines. The zone layers read one version of the zone,
``<label_base>/``. Nothing in the project depends on which: the review plugin
switches road label base by pointing the same layers at the other version, styles
kept. Layers, top to bottom:

* Flags (points), Flags (areas): two views of the one ``flags`` table.
* Labels: editable, styled by ``status``, with value lists for ``status``,
  ``reason`` and ``road_class``. The ``reason`` list offers only the reasons
  the row's status allows, and a constraint refuses any other pair. A new road
  defaults to ``added`` and the road label base's first added road class, the
  small one, and its ``scale_class`` and ``buffer`` follow its ``road_class``.
  A second style, Road categories, draws the roads by ``scale_class``.
* Final preview: a read-only view of the labels layer with only the rows
  that ship (``kept``, ``modified``, ``added``), each drawn as wide as its
  training mask: ``2 * buffer`` metres, since the label generator buffers a
  road by ``buffer`` on each side. Hidden at start.
* Raw labels: read-only.
* Reference roads: the reference source's roads, read-only, drawn as a line
  of circles. Snapping never uses it, so an annotator can't copy its geometry
  into a label by accident.
* Reference roads (all classes): the same source's roads with the classes
  Reference roads leaves out, read-only and hidden at start. Kept classes are
  drawn as Reference roads draws them, excluded ones as an ivory dashed line
  on a dark dashed outline.
  Snapping never uses it.
* Tiles: read-only; kept tiles outlined, ``dropped_no_road`` hatched, the rest greyed.
* Chips: the 16 review chips of each kept tile, dashed outline, labelled with their
  chess-grid name (such as K17), green fill when reviewed. Snapping never uses it.
* Buildings: Overture buildings clipped to the zone, from one file at the zone
  folder's root that both versions share. Read-only, hidden at start, drawn
  with a light fill, and never snapped to. No map theme lists it, so it keeps
  its visibility when the review plugin switches theme.
* Sentinel-2 RGB and Sentinel-2 false colour (NIR, red, green), two views of
  one 4-band file, both hidden at start, and the NGI aerial reference
  imagery (XYZ).

Five map themes switch what the labels are judged against: Sentinel-2 RGB,
NGI aerial and Sentinel-2 false colour each show the review layers (flags,
labels, raw labels, reference roads, tiles, chips) over that imagery, Final
preview shows the preview over Sentinel-2 RGB, and Road categories shows the
labels in their Road categories style over NGI aerial. The project opens as NGI
aerial. The review plugin applies them on keys 1 to 4 and 6.

The ``label_reasons`` and ``added_road_classes`` tables are in the project
for the ``reason`` and ``road_class`` lists but not in the layer tree. Both
are read from the version's GeoPackage, so the lists follow the road label base.

QGIS fills every element left out here with its defaults.
"""
import os
import xml.etree.ElementTree as ET
from pathlib import Path

from pyproj import CRS
from rosa_contract import TILE_STATUSES

from sentinel2data.cleaning.contract import (
    ADDED_ROAD_CLASSES_LAYER,
    BUILDINGS_LAYER,
    CHIPS_LAYER,
    FLAG_FIELDS,
    FLAG_TYPES,
    FLAGS_LAYER,
    LABEL_REASONS,
    LABEL_REASONS_LAYER,
    LABEL_STATUSES,
    LABELS_LAYER,
    RAW_LABELS_LAYER,
    REFERENCE_ALL_LAYER,
    REFERENCE_LAYER,
    ROAD_STATUSES,
    TILES_LAYER,
    ScaleClass,
)

# CDNGI aerial imagery, as served for OpenStreetMap South Africa.
NGI_AERIAL_URL = "https://aerial.openstreetmap.org.za/layer/ngi-aerial/{z}/{x}/{y}.png"
NGI_AERIAL_MAX_ZOOM = 20

QGIS_VERSION = "3.44.0"
VALUE_MAP_NULL = "{2839923C-8B7D-419E-B84B-CA2FE9B80EC7}"  # how a ValueMap stores NULL
ANNOTATOR_DEFAULT = "@user_full_name"

LABEL_STATUS_COLOURS = {
    "kept": "31,120,180,255",
    "modified": "255,127,0,255",
    "added": "51,160,44,255",
    "deleted": "150,150,150,200",
    "proposed": "227,26,180,255",
}

# How each flag type is drawn: the layer it shows in, its colour and, for a
# point, its marker shape, so a type reads by shape as well as colour.
FLAG_TYPE_STYLES = {
    "gap": ("Point", "247,129,191,255", "diamond"),
    "stub": ("Point", "228,26,28,255", "circle"),
    "duplicate": ("Point", "152,78,163,255", "square"),
    "crossing": ("Point", "166,86,40,255", "triangle"),
    "additional_reference_road": ("Polygon", "228,26,28,255", None),
    "missing_reference_road": ("Polygon", "152,78,163,255", None),
    "invalid_car_reference_road": ("Polygon", "166,86,40,255", None),
}
assert set(FLAG_TYPE_STYLES) == set(FLAG_TYPES), "every flag type needs a style"

# A reviewed flag needs nothing more, so it draws grey at low opacity and the
# flags still to review stand out.
REVIEWED = "reviewed"
REVIEWED_COLOUR = "150,150,150,90"
FLAG_STYLE_KEY = f"if(coalesce(\"reviewed\", false), '{REVIEWED}', \"type\")"
# Leads with the flag's fid, the number the review panel names it by, so the
# flag the panel is on can be told apart from others of the same type.
FLAG_LABEL = (
    "'#' || $id || ' ' || \"type\" || if(coalesce(\"reviewed\", false), ' · reviewed', '')"
)

CHIP_STYLE_KEY = "if(coalesce(\"reviewed\", false), 'reviewed', 'unreviewed')"
CHIP_OUTLINE = "255,255,255,200"
CHIP_REVIEWED_FILL = "46,160,67,90"

# The all-classes reference roads: a road the reference layer leaves out is an
# ivory dashed line on a wider dark dashed outline, seen on dark and pale ground.
# Both share one dash pattern in mm, so the gaps line up whatever the widths.
EXCLUDED_REFERENCE_KEY = "if(coalesce(\"excluded\", false), 'excluded', 'kept')"
EXCLUDED_REFERENCE_COLOUR = "255,255,240,200"
EXCLUDED_REFERENCE_OUTLINE = "40,40,40,255"
EXCLUDED_REFERENCE_DASH = "3;2"

# The Final preview draws a road at its training mask's width, in metres.
PREVIEW_COLOUR = "255,255,0,150"
PREVIEW_WIDTH = '2 * "buffer"'

# Map theme -> the layers it shows: the review layers over one imagery, or
# the Final preview alone over Sentinel-2 RGB.
REVIEW_LAYERS = (
    "flags_points",
    "flags_areas",
    "labels",
    "raw_labels",
    "reference",
    "tiles",
    "chips",
)
FINAL_PREVIEW = "Final preview"
ROAD_CATEGORIES = "Road categories"
MAP_THEMES = {
    "Sentinel-2 RGB": (*REVIEW_LAYERS, "s2_rgb"),
    "NGI aerial": (*REVIEW_LAYERS, "ngi_aerial"),
    "Sentinel-2 false colour": (*REVIEW_LAYERS, "s2_false_colour"),
    FINAL_PREVIEW: ("final_preview", "s2_rgb"),
    ROAD_CATEGORIES: ("labels", "ngi_aerial"),
}
# Map theme -> the layers it shows in a style of their own, not "default".
THEME_STYLES = {ROAD_CATEGORIES: {"labels": ROAD_CATEGORIES}}

# The Road categories style of the labels: (colour, width in mm) per
# scale_class. Large and medium roads are bold so a wrong category stands
# out; small roads are faded. Rows that are not roads now are not drawn.
SCALE_CLASS_LOOKS: dict[ScaleClass, tuple[str, float]] = {
    "large": ("230,0,0,255", 1.6),
    "medium": ("255,140,0,255", 1.2),
    "small": ("255,255,255,120", 0.4),
}
ROAD_CATEGORY_KEY = (
    f"if(\"status\" IN ({', '.join(repr(s) for s in ROAD_STATUSES)}), \"scale_class\", NULL)"
)
# Buildings: a light fill, so they show under the labels without hiding the imagery.
BUILDING_FILL = "255,200,150,90"
BUILDING_OUTLINE = "200,120,60,200"
# The theme the project opens as.
START_THEME = "NGI aerial"


# --- XML helpers ------------------------------------------------------------

def _el(parent, tag, text=None, **attrs):
    e = ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})
    if text is not None:
        e.text = str(text)
    return e


def _options(parent, options: dict):
    """A QGIS option map. A bool value is written as a bool, anything else as text."""
    m = _el(parent, "Option", type="Map")
    for name, value in options.items():
        if isinstance(value, bool):
            _el(m, "Option", type="bool", name=name, value=str(value).lower())
        else:
            _el(m, "Option", type="QString", name=name, value=value)
    return m


def _srs(parent, crs: CRS):
    srs = _el(parent, "spatialrefsys", nativeFormat="Wkt")
    _el(srs, "wkt", crs.to_wkt())
    authid = crs.to_authority(min_confidence=90)
    _el(srs, "authid", ":".join(authid) if authid else "")
    _el(srs, "description", crs.name)
    _el(srs, "geographicflag", str(crs.is_geographic).lower())
    return srs


# --- symbols ----------------------------------------------------------------

def _symbol_layer(parent, layer_class):
    return _el(parent, "layer", **{"class": layer_class, "pass": 0}, enabled=1, locked=0)


def _symbol(parent, symbol_type, name):
    return _el(parent, "symbol", type=symbol_type, name=name, alpha=1, clip_to_extent=1, force_rhr=0)


def _line_layer(parent, colour, width=0.6, style="solid", unit="MM", dash=None):
    """``dash``: a custom dash pattern in mm, such as "3;2", in place of ``style``'s."""
    layer = _symbol_layer(parent, "SimpleLine")
    options = {"line_color": colour, "line_width": width, "line_width_unit": unit,
               "line_style": style, "capstyle": "round", "joinstyle": "round"}
    if dash:
        options |= {"use_custom_dash": 1, "customdash": dash, "customdash_unit": "MM"}
    _options(layer, options)
    return layer


def _line_symbol(parent, name, colour, width=0.6, style="solid"):
    sym = _symbol(parent, "line", name)
    _line_layer(sym, colour, width, style)
    return sym


def _excluded_reference_symbol(parent, name):
    sym = _symbol(parent, "line", name)
    for colour, width in (
        (EXCLUDED_REFERENCE_OUTLINE, 0.9),
        (EXCLUDED_REFERENCE_COLOUR, 0.5),
    ):
        _line_layer(sym, colour, width, style="dash", dash=EXCLUDED_REFERENCE_DASH)
    return sym


def _fill_layer(parent, fill, outline, outline_width=0.4, style="solid", outline_style="solid"):
    layer = _symbol_layer(parent, "SimpleFill")
    _options(layer, {"color": fill, "style": style, "outline_color": outline,
                     "outline_width": outline_width, "outline_width_unit": "MM",
                     "outline_style": outline_style, "joinstyle": "miter"})
    return layer


def _fill_symbol(
    parent,
    name,
    fill,
    outline,
    outline_width=0.4,
    hatch=None,
    style="solid",
    outline_style="solid",
):
    sym = _symbol(parent, "fill", name)
    _fill_layer(sym, fill, outline, outline_width, style=style, outline_style=outline_style)
    if hatch:
        layer = _symbol_layer(sym, "LinePatternFill")
        _options(layer, {"angle": 45, "distance": 3, "distance_unit": "MM"})
        _line_symbol(layer, f"@{name}@1", hatch, width=0.3)
    return sym


def _marker_symbol(parent, name, colour, shape="diamond"):
    sym = _symbol(parent, "marker", name)
    layer = _symbol_layer(sym, "SimpleMarker")
    _options(layer, {"name": shape, "color": colour, "outline_color": "0,0,0,255",
                     "size": 3.5, "size_unit": "MM", "outline_width": 0.3})
    return sym


def _flag_symbol(geometry, colour, shape):
    if geometry == "Point":
        return lambda s, n: _marker_symbol(s, n, colour, shape)
    rgb, alpha = colour.rsplit(",", 1)
    # The light fill keeps the outline's share of opacity, so a faint
    # reviewed outline gets a fainter fill.
    fill = f"{rgb},{40 * int(alpha) // 255}"
    return lambda s, n: _fill_symbol(s, n, fill, colour, 0.8)


def _labels(layer, expression, placement):
    """Label every feature with ``expression``: black text, white halo."""
    layer.set("labelsEnabled", "1")
    settings = _el(_el(layer, "labeling", type="simple"), "settings")
    style = _el(settings, "text-style", fieldName=expression, isExpression=1, fontSize=9,
                fontSizeUnit="Point", textColor="0,0,0,255")
    _el(style, "text-buffer", bufferDraw=1, bufferSize=1, bufferSizeUnits="MM", bufferColor="255,255,255,255")
    _el(settings, "placement", placement=placement, dist=1, distUnits="MM")
    _el(settings, "rendering", drawLabels=1)


def _preview_symbol(parent, name):
    """A line ``PREVIEW_WIDTH`` map units wide, round-ended like a buffered line."""
    sym = _symbol(parent, "line", name)
    layer = _line_layer(sym, PREVIEW_COLOUR, unit="MapUnit")
    collection = _el(_el(layer, "data_defined_properties"), "Option", type="Map")
    _el(collection, "Option", type="QString", name="name", value="")
    properties = _el(collection, "Option", type="Map", name="properties")
    width = _el(properties, "Option", type="Map", name="outlineWidth")
    _el(width, "Option", type="bool", name="active", value="true")
    _el(width, "Option", type="QString", name="expression", value=PREVIEW_WIDTH)
    _el(width, "Option", type="int", name="type", value=3)  # an expression
    _el(collection, "Option", type="QString", name="type", value="collection")
    return sym


def _circle_line_symbol(parent, name, colour):
    """A line drawn as circles every 4 mm, white with a ``colour`` outline."""
    sym = _symbol(parent, "line", name)
    layer = _symbol_layer(sym, "MarkerLine")
    _options(layer, {"placements": "Interval", "interval": 4, "interval_unit": "MM", "rotate": 0})
    circle = _symbol(layer, "marker", f"@{name}@0")
    _options(_symbol_layer(circle, "SimpleMarker"), {
        "name": "circle", "color": "255,255,255,255", "outline_color": colour,
        "size": 1.8, "size_unit": "MM", "outline_width": 0.4,
    })
    return sym


def _categorized(parent, attr, categories):
    """``categories``: [(value, add_symbol(symbols_el, name))]."""
    r = _el(parent, "renderer-v2", type="categorizedSymbol", attr=attr,
            symbollevels=0, enableorderby=0, forceraster=0)
    cats, syms = _el(r, "categories"), _el(r, "symbols")
    for i, (value, add_symbol) in enumerate(categories):
        _el(cats, "category", value=value, label=value, symbol=i, render="true", type="string")
        add_symbol(syms, str(i))
    return r


def _single(parent, add_symbol):
    r = _el(parent, "renderer-v2", type="singleSymbol", symbollevels=0, enableorderby=0, forceraster=0)
    add_symbol(_el(r, "symbols"), "0")
    return r


# --- fields -----------------------------------------------------------------

def _value_map(values, allow_null=False):
    entries = [("(none)", VALUE_MAP_NULL)] if allow_null else []
    entries += [(v, v) for v in values]
    return ("ValueMap", entries)


CONSTRAINT_EXPRESSION = 4  # QgsFieldConstraints.ConstraintExpression
STRENGTH_HARD = 1  # QgsFieldConstraints.ConstraintStrengthHard: enforced, QGIS won't save the row


def _field_config(layer, fields: dict):
    """``fields``: name -> {"widget": (type, config), "default": (expr, on_update),
    "readonly": bool, "constraint": (expr, description)}."""
    fc = _el(layer, "fieldConfiguration")
    defaults = _el(layer, "defaults")
    constraints = _el(layer, "constraints")
    constraint_exprs = _el(layer, "constraintExpressions")
    editable = _el(layer, "editable")
    for name, spec in fields.items():
        field = _el(fc, "field", name=name, configurationFlags="NoFlag")
        widget_type, config = spec.get("widget", ("", None))
        widget = _el(field, "editWidget", type=widget_type)
        cfg = _el(widget, "config")
        if widget_type == "ValueMap":
            outer = _el(cfg, "Option", type="Map")
            lst = _el(outer, "Option", type="List", name="map")
            for label, value in config:
                _el(_el(lst, "Option", type="Map"), "Option", type="QString", name=label, value=value)
        elif widget_type == "CheckBox":
            _options(cfg, {"CheckedState": "", "UncheckedState": "", "TextDisplayMethod": "0"})
        elif widget_type == "ValueRelation":
            _options(cfg, config)
        else:
            _el(cfg, "Option")
        expr, on_update = spec.get("default", ("", False))
        _el(defaults, "default", field=name, expression=expr, applyOnUpdate=int(on_update))
        if spec.get("readonly"):
            _el(editable, "field", name=name, editable=0)
        if "constraint" in spec:
            expr, desc = spec["constraint"]
            _el(constraints, "constraint", field=name, constraints=CONSTRAINT_EXPRESSION,
                exp_strength=STRENGTH_HARD, notnull_strength=0, unique_strength=0)
            _el(constraint_exprs, "constraint", field=name, exp=expr, desc=desc)


def _reason_rule():
    """A row's reason is one its status allows; kept and proposed rows have none."""
    def listed(values):
        return ", ".join(f"'{v}'" for v in values)
    whens = " ".join(
        f"WHEN \"status\" = '{status}' THEN \"reason\" IN ({listed(reasons)})"
        for status, reasons in LABEL_REASONS.items()
    )
    return f'coalesce(CASE {whens} ELSE "reason" IS NULL END, false)'


def _reason_widget(gpkg_src):
    """The reasons ``label_reasons`` lists for the status the form shows."""
    return ("ValueRelation", {
        "Layer": _layer_id("label_reasons"),
        "LayerName": "Label reasons",
        "LayerSource": f"{gpkg_src}|layername={LABEL_REASONS_LAYER}",
        "LayerProviderName": "ogr",
        "Key": "reason",
        "Value": "reason",
        "FilterExpression": "\"status\" = current_value('status')",
        "AllowNull": True,
        "AllowMulti": False,
        "OrderByValue": False,
        "UseCompleter": False,
    })


def _added_class(attribute):
    """``attribute`` of the row's ``road_class`` in ``added_road_classes``, NULL
    for a class an added road may not take."""
    return (f"attribute(get_feature('{_layer_id('added_road_classes')}', 'road_class', \"road_class\"), "
            f"'{attribute}')")


def _road_class_rule():
    """A row takes one of the road label base's added road classes, or, if it
    has a raw_id, keeps its raw label's class. The category pass gives an
    existing road an added class."""
    raw_class = f"attribute(get_feature('{_layer_id('raw_labels')}', 'raw_id', \"raw_id\"), 'road_class')"
    return (f'{_added_class("road_class")} IS NOT NULL '
            f'OR ("raw_id" IS NOT NULL AND "road_class" = {raw_class})')


def _road_class_widget(gpkg_src):
    """The classes ``added_road_classes`` lists, in its order."""
    return ("ValueRelation", {
        "Layer": _layer_id("added_road_classes"),
        "LayerName": "Added road classes",
        "LayerSource": f"{gpkg_src}|layername={ADDED_ROAD_CLASSES_LAYER}",
        "LayerProviderName": "ogr",
        "Key": "road_class",
        "Value": "road_class",
        "AllowNull": False,
        "AllowMulti": False,
        "OrderByValue": False,
        "UseCompleter": False,
    })


def _first_added_class():
    """The first class of ``added_road_classes``, the default of a new road."""
    return (f"array_first(aggregate('{_layer_id('added_road_classes')}', 'array_agg', "
            "\"road_class\", order_by:=$id))")


def _road_fields(columns, gpkg_src):
    """Field config for the road attribute columns of the labels layers."""
    spec = {}
    for col in columns:
        if col == "road_class":
            spec[col] = {
                "widget": _road_class_widget(gpkg_src),
                "default": (_first_added_class(), False),
                "constraint": (_road_class_rule(), "A road takes one of the road label base's added "
                               "road classes; an existing road may keep its raw class"),
            }
        elif col in ("buffer", "scale_class"):
            # Follows road_class on every save, so choosing a class sets it.
            # A class an added road may not take, a raw road's, keeps its own.
            spec[col] = {"default": (f'coalesce({_added_class(col)}, "{col}")', True), "readonly": True}
        else:
            spec[col] = {}
    return spec


# --- layers -----------------------------------------------------------------

def _layer_id(key):
    # QGIS discards a saved layer id of 10 characters or fewer and makes a new
    # one, which orphans the layer's tree node. Prefix keeps every id longer.
    return f"rosa_zone_{key}"


def _vector_layer(layers_el, *, layer_id, name, source, crs, geometry, wkb_type, read_only=False):
    ml = _el(layers_el, "maplayer", type="vector", geometry=geometry, wkbType=wkb_type,
             readOnly=int(read_only), styleCategories="AllStyleCategories")
    _el(ml, "id", _layer_id(layer_id))
    _el(ml, "datasource", source)
    _el(ml, "layername", name)
    _srs(_el(ml, "srs"), crs)
    _el(ml, "provider", "ogr", encoding="UTF-8")
    return ml


def _raster_layer(layers_el, *, layer_id, name, source, provider, crs, bands=None):
    """``bands``: the (red, green, blue) band numbers to draw, for a local file."""
    ml = _el(layers_el, "maplayer", type="raster", styleCategories="AllStyleCategories")
    _el(ml, "id", _layer_id(layer_id))
    _el(ml, "datasource", source)
    _el(ml, "layername", name)
    _srs(_el(ml, "srs"), crs)
    _el(ml, "provider", provider)
    if bands:
        red, green, blue = bands
        _el(_el(ml, "pipe"), "rasterrenderer", type="multibandcolor", opacity=1, alphaBand=-1,
            redBand=red, greenBand=green, blueBand=blue)
    return ml


def _snapping(root, snap_layers, never_snap):
    """Snapping, once the annotator turns it on, uses only ``snap_layers``.
    QGIS would otherwise snap to every layer, ``never_snap`` included."""
    settings = _el(root, "snapping-settings", mode=3, enabled=0, type=1, tolerance=12, unit=1,
                   **{"intersection-snapping": 0, "self-snapping": 0})
    layers = _el(settings, "individual-layer-settings")
    for key, enabled in [(k, 1) for k in snap_layers] + [(k, 0) for k in never_snap]:
        _el(layers, "layer-setting", id=_layer_id(key), enabled=enabled, type=1, tolerance=12, units=1)


def _map_themes(root):
    """One map theme per ``MAP_THEMES`` entry, showing its layers only, each in
    its ``THEME_STYLES`` style or its default one."""
    presets = _el(root, "visibility-presets")
    for name, keys in MAP_THEMES.items():
        preset = _el(presets, "visibility-preset", name=name,
                     **{"has-expanded-info": 1, "has-checked-group-info": 1})
        styles = THEME_STYLES.get(name, {})
        for key in keys:
            _el(preset, "layer", id=_layer_id(key), visible=1, style=styles.get(key, "default"), expanded=1)
        for tag in ("expanded-legend-nodes", "checked-group-nodes", "expanded-group-nodes"):
            _el(preset, tag)


def _road_categories_style(layer, fields: dict):
    """Give the labels ``layer`` a second named style, ``ROAD_CATEGORIES``,
    beside its default one. A style replaces the layer's whole style when
    applied, so it repeats the form's ``fields`` config with its renderer."""
    manager = _el(layer, "map-layer-style-manager", current="default")
    _el(manager, "map-layer-style", name="default")
    style = _el(_el(manager, "map-layer-style", name=ROAD_CATEGORIES), "qgis", version=QGIS_VERSION,
                styleCategories="AllStyleCategories")
    _categorized(style, ROAD_CATEGORY_KEY, [
        (scale, lambda s, n, look=look: _line_symbol(s, n, *look))
        for scale, look in SCALE_CLASS_LOOKS.items()
    ])
    _field_config(style, fields)


def _relative(path, folder) -> str:
    return "./" + Path(os.path.relpath(path, folder)).as_posix()


def write_zone_project(path, *, gpkg, reference, buildings, s2_imagery, crs, extent, road_columns):
    """Write the zone's QGIS project at ``path``.

    ``gpkg`` is the zone GeoPackage of the version the project opens on and
    ``reference`` its reference roads GeoPackage, and ``buildings`` the zone's
    buildings GeoPackage; they and ``s2_imagery`` must sit in or under the
    project's folder. ``extent`` is (xmin, ymin, xmax,
    ymax) in ``crs``, the view the project opens on. ``road_columns`` are the
    road attribute columns of the labels layers.
    """
    path = Path(path)
    crs = CRS.from_user_input(crs)
    gpkg_src = _relative(gpkg, path.parent)

    root = ET.Element("qgis", version=QGIS_VERSION, projectname=path.stem)
    _el(root, "homePath", path="")
    _el(root, "title", path.stem)
    _srs(_el(root, "projectCrs"), crs)
    tree = _el(root, "layer-tree-group")
    layers = _el(root, "projectlayers")
    order = []

    shown_at_start = {_layer_id(key) for key in MAP_THEMES[START_THEME]}

    def add(ml):
        layer_id, name = ml.findtext("id"), ml.findtext("layername")
        checked = "Qt::Checked" if layer_id in shown_at_start else "Qt::Unchecked"
        _el(tree, "layer-tree-layer", id=layer_id, name=name, source=ml.findtext("datasource"),
            providerKey=ml.findtext("provider"), checked=checked, expanded=1)
        order.append(layer_id)

    # Flags: two typed views of one generic-geometry table.
    # Detectors fill every flag field except reviewed, which the annotator sets.
    flag_fields = {name: {"readonly": True} for name in FLAG_FIELDS} | {
        "type": {"widget": _value_map(FLAG_TYPES), "readonly": True},
        "reviewed": {"widget": ("CheckBox", None), "default": ("false", False)},
        "annotator": {"default": (ANNOTATOR_DEFAULT, True)},
    }
    # Each layer is styled by type, with a grey class for reviewed flags, and
    # every flag is labelled with its type and whether it is reviewed.
    for layer_id, name, geometry, label_placement in (
        ("flags_points", "Flags (points)", "Point", 0),  # around the point
        ("flags_areas", "Flags (areas)", "Polygon", 4),  # horizontal, inside the area
    ):
        ml = _vector_layer(layers, layer_id=layer_id, name=name, crs=crs, geometry=geometry, wkb_type=geometry,
                           source=f"{gpkg_src}|layername={FLAGS_LAYER}|geometrytype={geometry}")
        categories = [(flag_type, _flag_symbol(geometry, colour, shape))
                      for flag_type, (geom, colour, shape) in FLAG_TYPE_STYLES.items() if geom == geometry]
        categories.append((REVIEWED, _flag_symbol(geometry, REVIEWED_COLOUR, "circle")))
        _categorized(ml, FLAG_STYLE_KEY, categories)
        _labels(ml, FLAG_LABEL, label_placement)
        _field_config(ml, flag_fields)
        add(ml)

    # Labels
    ml = _vector_layer(layers, layer_id="labels", name="Labels", crs=crs, geometry="Line",
                       wkb_type="LineString", source=f"{gpkg_src}|layername={LABELS_LAYER}")
    _categorized(ml, "status", [
        (st, lambda s, n, st=st: _line_symbol(s, n, LABEL_STATUS_COLOURS[st], 0.8,
                                              "dash" if st in ("deleted", "proposed") else "solid"))
        for st in LABEL_STATUSES
    ])
    label_fields = {
        "raw_id": {"readonly": True},
        "status": {"widget": _value_map(LABEL_STATUSES), "default": ("'added'", False)},
        "reason": {
            "widget": _reason_widget(gpkg_src),
            "constraint": (_reason_rule(), ("Changed rows take a reason their status allows; "
                                            "kept and proposed rows have none")),
        },
        "annotator": {"default": (ANNOTATOR_DEFAULT, True)},
        **_road_fields(road_columns, gpkg_src),
    }
    _field_config(ml, label_fields)
    _road_categories_style(ml, label_fields)
    add(ml)

    # Final preview: the rows that ship, as wide as their training masks.
    # Its id cannot be "labels_preview": QGIS's map renderer caches each
    # layer's preview image under "<layer_id>_preview", which would collide
    # with "rosa_zone_labels" + "_preview".
    shipped = ", ".join(f"'{st}'" for st in ROAD_STATUSES)
    ml = _vector_layer(layers, layer_id="final_preview", name=FINAL_PREVIEW, crs=crs, geometry="Line",
                       wkb_type="LineString", read_only=True,
                       source=f'{gpkg_src}|layername={LABELS_LAYER}|subset="status" IN ({shipped})')
    _single(ml, _preview_symbol)
    add(ml)

    # The allowed (status, reason) pairs, for the reason list, and the classes
    # an added road may take, for the road_class list. Not in the tree.
    _vector_layer(layers, layer_id="label_reasons", name="Label reasons", crs=crs, geometry="No geometry",
                  wkb_type="NoGeometry", source=f"{gpkg_src}|layername={LABEL_REASONS_LAYER}", read_only=True)
    _vector_layer(layers, layer_id="added_road_classes", name="Added road classes", crs=crs,
                  geometry="No geometry", wkb_type="NoGeometry", read_only=True,
                  source=f"{gpkg_src}|layername={ADDED_ROAD_CLASSES_LAYER}")

    # Raw labels: read-only reference
    ml = _vector_layer(layers, layer_id="raw_labels", name="Raw labels", crs=crs, geometry="Line",
                       wkb_type="LineString", source=f"{gpkg_src}|layername={RAW_LABELS_LAYER}", read_only=True)
    _single(ml, lambda s, n: _line_symbol(s, n, "255,255,0,220", 1.6))
    add(ml)

    # Reference source roads: read-only, never snapped to.
    ml = _vector_layer(layers, layer_id="reference", name="Reference roads", crs=crs, geometry="Line",
                       wkb_type="LineString", read_only=True,
                       source=f"{_relative(reference, path.parent)}|layername={REFERENCE_LAYER}")
    _single(ml, lambda s, n: _circle_line_symbol(s, n, "0,0,0,255"))
    add(ml)
    ml = _vector_layer(layers, layer_id="reference_all", name="Reference roads (all classes)", crs=crs,
                       geometry="Line", wkb_type="LineString", read_only=True,
                       source=f"{_relative(reference, path.parent)}|layername={REFERENCE_ALL_LAYER}")
    _categorized(ml, EXCLUDED_REFERENCE_KEY, [
        ("kept", lambda s, n: _circle_line_symbol(s, n, "0,0,0,255")),
        ("excluded", _excluded_reference_symbol),
    ])
    add(ml)

    # Tiles: read-only reference grid.
    ml = _vector_layer(layers, layer_id="tiles", name="Tiles", crs=crs, geometry="Polygon",
                       wkb_type="Polygon", source=f"{gpkg_src}|layername={TILES_LAYER}", read_only=True)
    grey = "120,120,120,150"
    tile_symbols = {
        "kept": lambda s, n: _fill_symbol(s, n, "0,0,0,0", "0,255,255,255", 0.8),
        "dropped_no_road": lambda s, n: _fill_symbol(s, n, "0,0,0,0", "120,120,120,255", 0.4, hatch="120,120,120,255"),
        "dropped_nan": lambda s, n: _fill_symbol(s, n, grey, "120,120,120,255", 0.4),
        "untiled": lambda s, n: _fill_symbol(s, n, grey, "120,120,120,255", 0.4),
    }
    _categorized(ml, "status", [(st, tile_symbols[st]) for st in TILE_STATUSES])
    _field_config(ml, {
        "tile_id": {"readonly": True},
        "row": {"readonly": True},
        "col": {"readonly": True},
        "status": {"readonly": True},
    })
    add(ml)

    # Chips: 16 review sub-tiles per kept tile, dashed outline, green fill when reviewed.
    ml = _vector_layer(layers, layer_id="chips", name="Chips", crs=crs, geometry="Polygon",
                       wkb_type="Polygon", source=f"{gpkg_src}|layername={CHIPS_LAYER}")
    _categorized(ml, CHIP_STYLE_KEY, [
        ("reviewed", lambda s, n: _fill_symbol(
            s, n, CHIP_REVIEWED_FILL, CHIP_OUTLINE, 0.3, style="solid", outline_style="dash"
        )),
        ("unreviewed", lambda s, n: _fill_symbol(
            s, n, "0,0,0,0", CHIP_OUTLINE, 0.3, style="no", outline_style="dash"
        )),
    ])
    _labels(ml, '"chip"', 4)  # its name, horizontal, inside the chip
    _field_config(ml, {
        "tile_fid": {"readonly": True},
        "chip": {"readonly": True},
        "grid_row": {"readonly": True},
        "grid_col": {"readonly": True},
        "reviewed": {"readonly": True, "widget": ("CheckBox", None), "default": ("false", False)},
        "annotator": {"default": (ANNOTATOR_DEFAULT, True)},
    })
    add(ml)

    # Buildings: review context only, read-only and never snapped to.
    ml = _vector_layer(layers, layer_id="buildings", name="Buildings", crs=crs, geometry="Polygon",
                       wkb_type="MultiPolygon", read_only=True,
                       source=f"{_relative(buildings, path.parent)}|layername={BUILDINGS_LAYER}")
    _single(ml, lambda s, n: _fill_symbol(s, n, BUILDING_FILL, BUILDING_OUTLINE, 0.2))
    add(ml)

    # Imagery
    s2_source = _relative(s2_imagery, path.parent)
    for layer_id, name, bands in (
        ("s2_rgb", "Sentinel-2 RGB", (1, 2, 3)),
        ("s2_false_colour", "Sentinel-2 false colour", (4, 1, 2)),  # NIR, red, green
    ):
        add(_raster_layer(layers, layer_id=layer_id, name=name, source=s2_source, provider="gdal",
                          crs=crs, bands=bands))
    xyz = f"type=xyz&url={NGI_AERIAL_URL}&zmin=0&zmax={NGI_AERIAL_MAX_ZOOM}"
    add(_raster_layer(layers, layer_id="ngi_aerial", name="NGI aerial", source=xyz,
                      provider="wms", crs=CRS.from_epsg(3857)))

    _snapping(root, ["labels", "raw_labels"], ["reference", "reference_all", "final_preview", "chips", "buildings"])
    _map_themes(root)

    lo = _el(root, "layerorder")
    for layer_id in order:
        _el(lo, "layer", id=layer_id)

    props = _el(root, "properties")
    _el(_el(props, "Paths"), "Absolute", "false", type="bool")
    # QGIS ignores <projectCrs> unless this is set.
    _el(_el(props, "SpatialRefSys"), "ProjectionsEnabled", 1, type="int")
    xmin, ymin, xmax, ymax = extent
    view = _el(root, "ProjectViewSettings", UseProjectScales=0, rotation=0)
    dve = _el(view, "DefaultViewExtent", xmin=xmin, ymin=ymin, xmax=xmax, ymax=ymax)
    _srs(dve, crs)
    # The saved canvas view, so the project opens on the zone.
    canvas = _el(root, "mapcanvas", name="theMapCanvas", annotationsVisible=1)
    _el(canvas, "units", "meters")
    ext = _el(canvas, "extent")
    for tag, value in zip(("xmin", "ymin", "xmax", "ymax"), extent):
        _el(ext, tag, value)
    _el(canvas, "rotation", 0)
    _srs(_el(canvas, "destinationsrs"), crs)

    ET.indent(root)
    path.write_text("<!DOCTYPE qgis PUBLIC 'http://mrcc.com/qgis.dtd' 'SYSTEM'>\n"
                    + ET.tostring(root, encoding="unicode") + "\n")
    return path
