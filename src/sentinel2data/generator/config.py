from dataclasses import dataclass
from pathlib import Path

from rosa_contract import METADATA_COLUMNS, SPLIT_COLUMNS, TILE_SIZE, TILE_SUBDIRS

## GENERAL CONSTANTS ##

WGS84 = "EPSG:4326"          # common lat/lon CRS. Google maps view of a map
# SCAFFOLD_DATES = ["2023-01-01"]   # Change to range/composite dates per tile
HARD_CODE_DATE_RANGE = ["2020-01-01", "2021-01-01"]

## ROAD CLASSIFICATION ##

# classification -> road classification -> buffer (half-meter)
# buffer 5.0m = 1 pixel wide in 10m (5*2 = 10m)
OVERTURE_ROAD_CLASSIFICATION = {
    "large": {
        "motorway": 8.0, 
        "trunk": 8.0, 
        "primary": 8.0, 
        "secondary": 8.0
    },
    # Links are Overture segments with subclass "link", named "<class>_link".
    # They keep the buffer of the road they join (not certain about the buffers).
    "medium": {
        "tertiary": 6.0, 
        "unclassified": 5.0,
        "motorway_link": 8.0, 
        "trunk_link": 8.0, 
        "primary_link": 8.0, 
        "secondary_link": 6.0,
        "tertiary_link": 5.0,   
    },
    "small": {
        "residential": 4.0
    },
    "ignored": {
        "track": -1,
        "living_street": -1,
        
        "pedestrian": -1, 
        "path": -1, 
        "footway": -1, 
        "service": -1, 
        "unknown": -1, 
        "steps": -1, 
        "bridleway": -1, 
        "cycleway": -1
    }
}

CDNGI_ROAD_CLASSIFICATION = {
    "large": {
        "National Freeway": 8.0, 
        "National Road": 8.0, 
        "Arterial Road": 8.0, 
        "Main Road": 8.0
    },
    "medium": {
        "On/OffRamp": 6.0, 
        "Secondary Road": 5.0, 
        "Other Road": 5.0
    },
    "small": {
        "Street": 4.0, 
    },
    # Not roads under the ROSA definition (Track: faint vehicle tracks; Slipway: boat ramps)
    "ignored": {
        "Footpath": -1,
        "Track": -1,
        "Slipway": -1,
    }
}

# Road classes ``generate`` removes before any label is produced (raw-label
# baseline): the CDNGI ignored section. The ``roads`` command skips them
# unless ``--all-classes`` is given, and road parquets built before
# Track/Slipway moved there still hold them. They never reach rasters,
# graphs, keypoints or the no-road drop check.
EXCLUDED_ROAD_CLASSES = tuple(CDNGI_ROAD_CLASSIFICATION["ignored"])

def flatten_classification(road_classification_config: dict, exclude_class: tuple = ("ignored",)) -> tuple[dict, dict, list]:
    """Flatten config into mappings of road class to scale and buffer. 
    The ignored category is dropped.

    Args:
        road_classification_config (dict): The road classification configuration.
        exclude_class (list): List of scale classes to exclude.
    """
    scale_map, buffer_map, road_classifications = {}, {}, []
    for scale_class, classes in road_classification_config.items():
        if scale_class in exclude_class:
            continue
        for road_class, buffer in classes.items():
            scale_map[road_class] = scale_class
            buffer_map[road_class] = buffer
            road_classifications.append(road_class)
    return scale_map, buffer_map, road_classifications


## METADATA CONSTANTS ##

# Classification labels - Jenks road-density classes (road_density_classification).
CLASS_LABELS = ["Low", "Medium", "High"]
EMPTY_LABEL = "Empty"

# Metadata table and split CSV columns: the contract's required columns.
ROSA_METADATA_COLUMNS = list(METADATA_COLUMNS)
ROSA_SPLIT_CSV_COLUMNS = list(SPLIT_COLUMNS)

# Tile-status table: one row per tile position of each zone, in the zone CRS.
# Statuses are rosa_contract.TILE_STATUSES.
TILE_STATUS_COLUMNS = ["tile_id", "zone_filename", "zone_name", "split_set", "row", "col", "status"]

## Dataset Processing Configs ##
@dataclass(frozen=True)
class TileSpec:
    tile_size: int = TILE_SIZE  # tiling grid size from large zone imagery
    patch_size: int = 256       # internal COG patch size

@dataclass(frozen=True)
class RGBEnhanceConfig:
    """CLAHE + gamma enhanced-RGB bands (scikit-image) configs."""
    gamma: float = 0.4
    clahe_kernel_size: tuple = (32, 32)
    clahe_clip_limit: float = 0.01   
    rgb_bands: tuple = (1, 2, 3)

@dataclass(frozen=True)
class CatalogueSchema:
    """Describes a catalogue variant's row schema"""
    columns: list
    geometry_col: str
    split_csv_columns: list
    reindex_tile_id: bool = False


ROSA_SCHEMA = CatalogueSchema(
    columns=ROSA_METADATA_COLUMNS,
    geometry_col="tile_bounding_geometry",
    split_csv_columns=ROSA_SPLIT_CSV_COLUMNS,
    reindex_tile_id=False,
)


# Splits. Each split folder holds the rosa_contract.TILE_SUBDIRS.
SPLIT_NAMES = ("train", "val", "test")

@dataclass(frozen=True)
class DatasetPaths:
    """Directory layout of the dataset from its root directory."""
    root: Path

    def __post_init__(self):
        # Normalise to Path
        object.__setattr__(self, "root", Path(self.root))

    @property
    def splits_dir(self) -> Path:
        return self.root / "splits"

    @property
    def metadata_path(self) -> Path:
        return self.root / "metadata.parquet"

    @property
    def tile_status_dir(self) -> Path:
        return self.root / "tile_status"

    def tile_status_path(self, zone_filename) -> Path:
        return self.tile_status_dir / f"{zone_filename}.parquet"

    @property
    def report_path(self) -> Path:
        return self.root / "generation_report.yaml"

    def split_dirs(self, split) -> dict:
        base = self.root / split
        return {name: base / name for name in TILE_SUBDIRS}
