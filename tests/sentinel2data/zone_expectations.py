"""What a packaged zone must hold, as literals. Both the repo venv tests and
the QGIS tests in ``tests/qgis`` read them, so this module imports nothing."""

NGI_AERIAL_URL = "https://aerial.openstreetmap.org.za/layer/ngi-aerial/{z}/{x}/{y}.png"
LABEL_STATUSES = ["kept", "modified", "added", "deleted", "proposed"]
# Per road label base, (road_class, scale_class, buffer) of each class an added road
# may take, the default first: the small class, so a road drawn by hand
# starts at the narrowest buffer.
ADDED_ROAD_CLASSES = {
    "cdngi": [
        ("Street", "small", 4.0),
        ("Other Road", "medium", 5.0),
        ("Main Road", "large", 8.0),
    ],
    "overture": [
        ("residential", "small", 4.0),
        ("unclassified", "medium", 5.0),
        ("primary", "large", 8.0),
    ],
}
# Layer tree, top to bottom.
PROJECT_LAYERS = [
    "Flags (points)",
    "Flags (areas)",
    "Labels",
    "Final preview",
    "Raw labels",
    "Reference roads",
    "Reference roads (all classes)",
    "Tiles",
    "Chips",
    "Sentinel-2 RGB",
    "Sentinel-2 false colour",
    "NGI aerial",
]
# The layers each map theme shows, on the review panel's keys 1 to 4, in order.
REVIEW_LAYERS = [
    "Flags (points)",
    "Flags (areas)",
    "Labels",
    "Raw labels",
    "Reference roads",
    "Tiles",
    "Chips",
]
MAP_THEMES = {
    "Sentinel-2 RGB": [*REVIEW_LAYERS, "Sentinel-2 RGB"],
    "NGI aerial": [*REVIEW_LAYERS, "NGI aerial"],
    "Sentinel-2 false colour": [*REVIEW_LAYERS, "Sentinel-2 false colour"],
    "Final preview": ["Final preview", "Sentinel-2 RGB"],
}
# The methodology's label layer standard: status -> the reasons allowed with it.
# kept and proposed rows have no reason.
LABEL_REASONS = {
    "added": ["gap", "additional_reference_road", "identified_satellite_road"],
    "deleted": [
        "stub",
        "missing_reference_road",
        "invalid_car_reference_road",
        "identified_satellite_no_road",
        "duplicate",
    ],
    "modified": ["misalignment", "crossing", "moved", "reclassified"],
}
