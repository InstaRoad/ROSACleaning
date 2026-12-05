"""What a packaged zone must hold, as literals. Both the repo venv tests and
the QGIS tests in ``tests/qgis`` read them, so this module imports nothing."""

NGI_AERIAL_URL = "https://aerial.openstreetmap.org.za/layer/ngi-aerial/{z}/{x}/{y}.png"
LABEL_STATUSES = ["kept", "modified", "added", "deleted", "proposed"]
ADDED_ROAD_BUFFERS = {"Other Road": 5.0, "Main Road": 8.0, "Street": 4.0}
# Layer tree, top to bottom.
PROJECT_LAYERS = [
    "Flags (points)",
    "Flags (areas)",
    "Labels",
    "Raw labels",
    "Overture roads",
    "Tiles",
    "Sentinel-2 RGB",
    "Sentinel-2 false colour",
    "NGI aerial",
]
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
    "modified": ["misalignment", "crossing", "moved"],
}
