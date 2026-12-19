"""Zone packager: one zone -> the folder an annotator opens to clean it.

``<output_dir>/<zone>/`` holds the files below. ``build-zones`` calls it once
per copy, with ``output_dir`` the copy's ``<out>/<code>/<folder>`` (see
``allocation``).

* ``<zone>.qgs``: the QGIS project an annotator opens (see ``qgis_project``).
  Its layers read the version the ``label_base`` file names.
* ``<zone>_s2_rgbnir.tif``: the zone's Sentinel-2 red, green, blue and NIR,
  each enhanced the way the generator's enhanced-RGB bands are (gamma +
  CLAHE), as 8-bit with 0 = no data.
* ``label_base``: ``cdngi`` or ``overture``, the version that is active. The only
  record of it: the QGIS plugin rewrites it, and hand-back and the assembler
  read it.
* ``cdngi/`` and ``overture/``: one version of the zone per road label base. Each is an
  ordinary zone package that knows nothing of the other:

  * ``<zone>.gpkg``: the zone GeoPackage (raw labels from the road label base, labels,
    tiles, chips, flags, detector runs, the allowed label reasons, the classes an
    added road may take, and the package version and road label base).
  * ``<zone>_reference.gpkg``: the reference source's roads clipped to the
    zone, in two layers: ``reference_roads`` leaves out the classes the
    source's raw labels leave out, and ``reference_roads_all`` keeps every
    class, from the source's full layer. A separate file, so no reference
    geometry ever sits in the zone GeoPackage that becomes the published labels.

Both versions take their tiles from the frozen baseline's tile-status table,
so the road label base choice changes labels only, never which tiles exist.
"""
import sqlite3
import sys
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import rasterio
import shapely
import yaml
from rasterio.enums import Resampling

from sentinel2data.cleaning.buildings import write_zone_buildings, zone_buildings
from sentinel2data.cleaning.contract import (
    ADDED_ROAD_CLASSES_LAYER,
    CATEGORY_PASS_FIELDS,
    CATEGORY_PASS_LAYER,
    CHIP_COLUMNS,
    CHIP_FIELDS,
    CHIP_ROWS,
    CHIPS_LAYER,
    DETECTOR_RUN_FIELDS,
    DETECTOR_RUNS_LAYER,
    FLAG_FIELDS,
    FLAGS_LAYER,
    LABEL_BASES,
    LABEL_REASONS,
    LABEL_REASONS_LAYER,
    LABELS_LAYER,
    PACKAGE_METADATA_LAYER,
    PACKAGE_VERSION,
    RAW_LABELS_LAYER,
    REFERENCE_ALL_LAYER,
    REFERENCE_COPIES_LAYER,
    REFERENCE_LAYER,
    ROAD_FIELDS,
    TILES_LAYER,
    added_road_classes,
    chip_name,
    chip_place,
    default_label_base,
    is_pending_detector_output,
    is_reviewed,
    reference_of,
)
from sentinel2data.cleaning.qgis_project import write_zone_project
from sentinel2data.cleaning.review_tables import ensure_review_tables
from sentinel2data.generator.config import (
    EXCLUDED_ROAD_CLASSES,
    OVERTURE_ROAD_CLASSIFICATION,
    DatasetPaths,
    RGBEnhanceConfig,
)
from sentinel2data.generator.helper import enhance_rgb
from sentinel2data.generator.labels import exclude_road_classes, load_zone_roads
from sentinel2data.generator.naming import assign_zone_metadata
from sentinel2data.generator.pipeline import PreSplitImagerySource


class ZoneIsOpen(Exception):
    """The zone GeoPackage is open in another program."""

    def __init__(self, gpkg):
        self.gpkg = Path(gpkg)
        super().__init__(
            f"{self.gpkg} is open in another program (it has a -wal file). Close it in QGIS "
            "and re-run. After a QGIS crash, open and close the project once first."
        )


class ZoneHasCleaningWork(Exception):
    """The zone GeoPackage already holds cleaning work."""

    def __init__(self, gpkg, work):
        self.gpkg, self.work = Path(gpkg), list(work)
        super().__init__(
            f"{self.gpkg} already holds cleaning work ({'; '.join(self.work)}). "
            "Use `migrate-zones` to rebuild it and carry the work over, or re-run with "
            "--overwrite to rebuild it without the work (the old file is kept as a .bak)."
        )


@dataclass(frozen=True)
class ZoneInputs:
    zone_filename: str
    split: str
    cog_path: Path


class LabelBaseUnset(Exception):
    """The zone folder has no ``label_base`` file, or one naming no road label base."""

    def __init__(self, path, value=None):
        self.path = Path(path)
        name = self.path.name
        what = f"no {name} file" if value is None else f"a {name} file holding {value!r}"
        super().__init__(f"{self.path.parent} has {what}; it must hold one of {', '.join(LABEL_BASES)}.")


def read_label_base_file(path: Path) -> str:
    """The road label base the file at ``path`` names. Raises ``LabelBaseUnset``
    when it is missing or names none."""
    if not path.is_file():
        raise LabelBaseUnset(path)
    value = path.read_text().strip()
    if value not in LABEL_BASES:
        raise LabelBaseUnset(path, value)
    return value


@dataclass(frozen=True)
class ZoneVersion:
    """One road label base's version of a zone, ``<zone>/<label_base>/``: an ordinary zone
    package whose raw labels come from ``label_base``."""
    root: Path  # the zone folder
    zone_filename: str
    label_base: str

    @property
    def dir(self) -> Path:
        return self.root / self.label_base

    @property
    def gpkg(self) -> Path:
        return self.dir / f"{self.zone_filename}.gpkg"

    @property
    def reference(self) -> Path:
        return self.dir / f"{self.zone_filename}_reference.gpkg"


@dataclass(frozen=True)
class ZoneFolder:
    """Paths of one packaged zone."""
    root: Path
    zone_filename: str

    @property
    def project(self) -> Path:
        return self.root / f"{self.zone_filename}.qgs"

    @property
    def s2_imagery(self) -> Path:
        return self.root / f"{self.zone_filename}_s2_rgbnir.tif"

    @property
    def label_base_file(self) -> Path:
        return self.root / "label_base"

    @property
    def buildings(self) -> Path:
        return self.root / f"{self.zone_filename}_buildings.gpkg"

    def version(self, label_base: str) -> ZoneVersion:
        return ZoneVersion(self.root, self.zone_filename, label_base)

    @property
    def versions(self) -> tuple[ZoneVersion, ...]:
        return tuple(self.version(b) for b in LABEL_BASES)

    def read_label_base(self) -> str:
        """The active road label base. Raises ``LabelBaseUnset`` when the file is missing
        or names no road label base."""
        return read_label_base_file(self.label_base_file)

    def write_label_base(self, label_base: str):
        assert label_base in LABEL_BASES, label_base
        self.label_base_file.write_text(label_base + "\n")

    @property
    def active(self) -> ZoneVersion:
        """The version the ``label_base`` file names: the one hand-back publishes."""
        return self.version(self.read_label_base())

    @property
    def flat_gpkg(self) -> Path:
        """Where a package from before the road label base choice kept its GeoPackage."""
        return self.root / f"{self.zone_filename}.gpkg"


def zone_folder_of(gpkg) -> ZoneFolder:
    """The zone folder a zone GeoPackage belongs to: ``<zone>/<label_base>/<zone>.gpkg``
    or, for a package from before the road label base choice, ``<zone>/<zone>.gpkg``."""
    gpkg = Path(gpkg)
    flat = gpkg.parent.name == gpkg.stem
    return ZoneFolder(gpkg.parent if flat else gpkg.parent.parent, gpkg.stem)


class ZoneProjectIncomplete(Exception):
    """The zone folder is missing a file the project is written from."""

    def __init__(self, folder, missing):
        self.folder, self.missing = Path(folder), Path(missing)
        super().__init__(
            f"{self.folder} has no {self.missing.name}, so its project cannot be rewritten."
        )


class ZoneVersionMismatch(Exception):
    """The zone GeoPackage is of a package version this code does not write."""

    def __init__(self, gpkg, version):
        self.gpkg, self.version = Path(gpkg), version
        super().__init__(
            f"{self.gpkg} is package version {version}; this code writes version {PACKAGE_VERSION}."
        )


def _package_metadata(gpkg) -> pd.DataFrame | None:
    if PACKAGE_METADATA_LAYER not in {name for name, _ in pyogrio.list_layers(gpkg)}:
        return None
    return pyogrio.read_dataframe(gpkg, layer=PACKAGE_METADATA_LAYER)


def package_version(gpkg) -> int:
    """The zone GeoPackage's package version. One with no package_metadata
    table is version 1."""
    metadata = _package_metadata(gpkg)
    return 1 if metadata is None else int(metadata["package_version"].iloc[0])


def package_label_base(gpkg) -> str | None:
    """The road label base the zone GeoPackage's raw labels come from, None for a
    package from before the road label base choice (whose raw labels are CDNGI)."""
    metadata = _package_metadata(gpkg)
    if metadata is None or "label_base" not in metadata:
        return None
    return str(metadata["label_base"].iloc[0])


def rewrite_zone_project(folder: ZoneFolder) -> Path:
    """Write ``folder``'s QGIS project again with the current styling, and each
    version's ``label_reasons`` table again with the current reasons, changing
    nothing else. Returns the project path.

    A project bakes in its styling, value lists and flag categories when the
    zone is packaged, so a zone packaged before a styling change keeps the old
    ones, and a flag whose type the project has no category for is not drawn at
    all. Repackaging would fix that, but it rebuilds the labels from the roads
    parquet and refuses a zone holding cleaning work, so this rewrites the
    project instead. The form's reason drop-down and the review panel's reason
    lists read the GeoPackage's ``label_reasons`` table, so a changed reason
    list rewrites that table too. Nothing else in the GeoPackage is written,
    and a table that already matches is left alone.

    Refuses a package of another version (``ZoneVersionMismatch``), because
    the project would not fit its columns.

    The project reads the version the ``label_base`` file names. A folder with
    no ``label_base`` file is refused (``LabelBaseUnset``).

    The CRS and extent come from the zone's Sentinel-2 raster, which the
    packager wrote from the zone COG on the same grid, so they match what
    packaging puts in the project.
    """
    for path in (*(p for v in folder.versions for p in (v.gpkg, v.reference)), folder.buildings, folder.s2_imagery):
        if not path.is_file():
            raise ZoneProjectIncomplete(folder.root, path)
    active = folder.active
    # QGIS holding a GeoPackage open holds the project too, and it would
    # write its own copy back over this one when it saves.
    for version in folder.versions:
        if is_open_elsewhere(version.gpkg):
            raise ZoneIsOpen(version.gpkg)
        # The project's reason list reads columns and tables of this version only.
        number = package_version(version.gpkg)
        if number != PACKAGE_VERSION:
            raise ZoneVersionMismatch(version.gpkg, number)
    with rasterio.open(folder.s2_imagery) as src:
        crs, extent = src.crs.to_string(), tuple(src.bounds)
    for version in folder.versions:
        _refresh_label_reasons(version.gpkg)
    _write_project(folder, active, crs, extent)
    return folder.project


def _write_project(folder: ZoneFolder, active: ZoneVersion, crs, extent):
    fields = pyogrio.read_info(active.gpkg, layer=RAW_LABELS_LAYER)["fields"]
    write_zone_project(
        folder.project, gpkg=active.gpkg, reference=active.reference, buildings=folder.buildings,
        s2_imagery=folder.s2_imagery,
        crs=crs, extent=extent, road_columns=[c for c in fields if c not in ("raw_id", "geometry")],
    )


def find_zones(imagery_dir) -> dict:
    """zone filename -> ZoneInputs, for every zone COG under the pre-split root."""
    flat = [(split, p) for split, paths in PreSplitImagerySource(imagery_dir).enumerate() for p in paths]
    meta = assign_zone_metadata(flat)
    return {
        meta[(split, p)].zone_filename: ZoneInputs(meta[(split, p)].zone_filename, split, Path(p))
        for split, p in flat
    }


def baseline_excluded_classes(dataset_dir) -> tuple:
    """Road classes the baseline excluded, read from its generation report."""
    report = DatasetPaths(dataset_dir).report_path
    if not report.exists():
        return EXCLUDED_ROAD_CLASSES
    labels = (yaml.safe_load(report.read_text()) or {}).get("label_changes", {})
    return tuple(labels.get("excluded_road_classes", EXCLUDED_ROAD_CLASSES))


# Road classes each road label base's raw labels leave out. CDNGI's come from the
# baseline's generation report (see ``baseline_excluded_classes``).
OVERTURE_EXCLUDED_CLASSES = tuple(OVERTURE_ROAD_CLASSIFICATION["ignored"])


def raw_labels(cog_path, roads_path, excluded_classes) -> gpd.GeoDataFrame:
    """The zone's roads from ``roads_path`` (as the generator labels them),
    with ``raw_id`` and the ``ROAD_FIELDS``. A field the layer lacks is
    empty, so every version of every zone has the same columns, even one
    whose road label base has no road in the zone.

    Roads are clipped to the zone. A road the zone edge cuts into several
    pieces becomes one row per piece. ``raw_id`` numbers the rows from 1 in an
    order set by their geometry and class alone, so it does not depend on the
    row order of the road parquet.
    """
    zone, _ = exclude_road_classes(load_zone_roads(cog_path, roads_path), excluded_classes)
    roads = zone.roads
    roads = gpd.GeoDataFrame(
        {
            name: roads[name].astype(dtype) if name in roads else pd.Series(pd.NA, index=roads.index, dtype=dtype)
            for name, dtype in ROAD_FIELDS.items()
        },
        # Clipping can split a road at its own vertices; rejoin before exploding.
        geometry=shapely.line_merge(roads.geometry.values, directed=True), crs=zone.crs,
    )
    roads = roads.explode(index_parts=False)
    roads = roads[(roads.geom_type == "LineString") & (roads.length > 0)]

    key = pd.DataFrame({
        "wkb": shapely.to_wkb(roads.geometry.values, hex=True),
        "cls": np.asarray(roads["road_class"].astype(str)),
    })
    order = key.sort_values(["wkb", "cls"], kind="stable").index
    roads = roads.iloc[order].reset_index(drop=True)
    roads.insert(0, "raw_id", pd.array(range(1, len(roads) + 1), dtype="int64"))
    return gpd.GeoDataFrame(roads, geometry="geometry", crs=zone.crs)


def editable_labels(raw: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    labels = raw.copy()
    labels.insert(1, "status", "kept")
    labels.insert(2, "reason", pd.array([None] * len(raw), dtype="string"))
    labels.insert(3, "annotator", pd.array([None] * len(raw), dtype="string"))
    return labels


def tile_grid(tile_status_path) -> gpd.GeoDataFrame:
    table = gpd.read_parquet(tile_status_path)
    return gpd.GeoDataFrame(
        {
            "tile_id": table["tile_id"].to_numpy(),
            "row": table["row"].astype("int64").to_numpy(),
            "col": table["col"].astype("int64").to_numpy(),
            "status": table["status"].to_numpy(),
        },
        geometry=table.geometry.to_numpy(),
        crs=table.crs,
    )


def chip_boxes(bounds) -> list:
    """Split a tile's ``(minx, miny, maxx, maxy)`` into ``CHIP_ROWS * CHIP_COLUMNS``
    polygons from the north-west corner, row by row."""
    minx, miny, maxx, maxy = bounds
    xs = np.linspace(minx, maxx, CHIP_COLUMNS + 1)
    ys = np.linspace(maxy, miny, CHIP_ROWS + 1)
    return [
        shapely.box(xs[c], ys[r + 1], xs[c + 1], ys[r])
        for r in range(CHIP_ROWS)
        for c in range(CHIP_COLUMNS)
    ]


def chip_grid(tiles: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    """The 4x4 review chips of every ``kept`` tile in ``tiles`` (indexed by its
    GeoPackage fid), ordered by tile ``row``, ``col``, then from the
    north-west chip, row by row. Each is named and placed on the zone grid."""
    kept = tiles[tiles["status"] == "kept"].sort_values(["row", "col"], kind="stable")
    if kept.empty:
        return gpd.GeoDataFrame(_empty_table(CHIP_FIELDS), geometry=gpd.GeoSeries([], crs=tiles.crs))
    tile_fids, grid_rows, grid_cols, geometries = [], [], [], []
    for tile_fid, tile in kept.iterrows():
        for index, box in enumerate(chip_boxes(tile.geometry.bounds)):
            grid_row, grid_col = chip_place(int(tile["row"]), int(tile["col"]), index)
            tile_fids.append(int(tile_fid))
            grid_rows.append(grid_row)
            grid_cols.append(grid_col)
            geometries.append(box)
    n = len(geometries)
    return gpd.GeoDataFrame(
        {
            "tile_fid": pd.array(tile_fids, dtype="int64"),
            "chip": pd.array([chip_name(r, c) for r, c in zip(grid_rows, grid_cols)], dtype="string"),
            "grid_row": pd.array(grid_rows, dtype="int64"),
            "grid_col": pd.array(grid_cols, dtype="int64"),
            "reviewed": [False] * n,
            "annotator": pd.array([None] * n, dtype="string"),
        },
        geometry=geometries,
        crs=tiles.crs,
    )


def _empty_table(fields: dict) -> pd.DataFrame:
    return pd.DataFrame({name: pd.Series([], dtype=dtype) for name, dtype in fields.items()})


def empty_flags(crs) -> gpd.GeoDataFrame:
    return gpd.GeoDataFrame(_empty_table(FLAG_FIELDS), geometry=gpd.GeoSeries([], crs=crs))


def _reason_pairs() -> list[tuple[str, str]]:
    """Every (status, reason) pair ``LABEL_REASONS`` allows, in contract order."""
    return [(status, reason) for status, reasons in LABEL_REASONS.items() for reason in reasons]


def _refresh_label_reasons(gpkg: Path) -> None:
    """Make ``gpkg``'s ``label_reasons`` table list the contract's reasons.

    The table is a copy of ``LABEL_REASONS`` that annotators never edit, so it
    is replaced whole. A table that already matches is not written, so the file
    is untouched.
    """
    pairs = _reason_pairs()
    with closing(sqlite3.connect(gpkg)) as con, con:
        stored = con.execute(f'SELECT status, reason FROM "{LABEL_REASONS_LAYER}" ORDER BY fid').fetchall()
        if stored == pairs:
            return
        con.execute(f'DELETE FROM "{LABEL_REASONS_LAYER}"')
        con.executemany(f'INSERT INTO "{LABEL_REASONS_LAYER}" (status, reason) VALUES (?, ?)', pairs)


def write_zone_gpkg(path, raw, tiles, label_base):
    """Write the contract layers of a ``label_base`` version to a fresh GeoPackage at ``path``."""
    path = Path(path)
    if path.exists():
        path.unlink()
    # Road sources can carry a constant Z; the layers are declared 2D LineString.
    raw = raw.set_geometry(shapely.force_2d(raw.geometry.array))
    raw.to_file(path, layer=RAW_LABELS_LAYER, driver="GPKG", geometry_type="LineString")
    editable_labels(raw).to_file(path, layer=LABELS_LAYER, driver="GPKG", geometry_type="LineString")
    tiles.to_file(path, layer=TILES_LAYER, driver="GPKG", geometry_type="Polygon")
    written_tiles = pyogrio.read_dataframe(path, layer=TILES_LAYER, fid_as_index=True)
    chip_grid(written_tiles).to_file(path, layer=CHIPS_LAYER, driver="GPKG", geometry_type="Polygon")
    # Flags hold points or areas, so the layer's geometry type is generic.
    empty_flags(raw.crs).to_file(path, layer=FLAGS_LAYER, driver="GPKG", geometry_type="Unknown")
    # A plain DataFrame, so pyogrio writes a table with no geometry column.
    pyogrio.write_dataframe(_empty_table(DETECTOR_RUN_FIELDS), path, layer=DETECTOR_RUNS_LAYER, driver="GPKG")
    # The QGIS labels form offers a row the reasons listed here for its status.
    pyogrio.write_dataframe(
        pd.DataFrame(_reason_pairs(), columns=["status", "reason"]), path, layer=LABEL_REASONS_LAYER, driver="GPKG"
    )
    # The QGIS labels form offers an added road these classes, and sets its
    # scale and buffer from them.
    pyogrio.write_dataframe(
        pd.DataFrame(added_road_classes(label_base), columns=["road_class", "scale_class", "buffer"]),
        path, layer=ADDED_ROAD_CLASSES_LAYER, driver="GPKG",
    )
    pyogrio.write_dataframe(
        pd.DataFrame({"package_version": [PACKAGE_VERSION], "label_base": [label_base]}),
        path, layer=PACKAGE_METADATA_LAYER, driver="GPKG",
    )
    # The category pass starts not done; the review core sets and clears it.
    pass_row = {name: pd.Series([None], dtype=dtype) for name, dtype in CATEGORY_PASS_FIELDS.items()}
    pass_row["done"] = pd.Series([False], dtype="boolean")
    pyogrio.write_dataframe(pd.DataFrame(pass_row), path, layer=CATEGORY_PASS_LAYER, driver="GPKG")
    with closing(sqlite3.connect(path)) as con, con:
        ensure_review_tables(con)


# Zone COG bands written to the imagery file, in order, with their names.
S2_IMAGERY_BANDS = {1: "red", 2: "green", 3: "blue", 4: "nir"}  # B4, B3, B2, B8


def write_s2_imagery(cog_path, out_path):
    """The zone's enhanced Sentinel-2 red, green, blue and NIR as a 4-band
    uint8 GeoTIFF with overviews. A pixel with no data in any band is 0 in all."""
    with rasterio.open(cog_path) as src:
        bands = src.read(list(S2_IMAGERY_BANDS)).astype("float32")
        profile = {
            "driver": "GTiff", "width": src.width, "height": src.height, "count": len(S2_IMAGERY_BANDS),
            "dtype": "uint8", "nodata": 0, "crs": src.crs, "transform": src.transform,
            "tiled": True, "blockxsize": 256, "blockysize": 256, "compress": "deflate",
            # Not RGB: GDAL would then read a 4th band as alpha.
            "photometric": "MINISBLACK",
        }
    valid = np.isfinite(bands).all(axis=0)
    # 1..255 for data, so 0 stays free for no data.
    out = (1 + np.round(enhance_rgb(bands, RGBEnhanceConfig()) * 254)).astype("uint8")
    out[:, ~valid] = 0
    with rasterio.open(out_path, "w", **profile) as dst:
        dst.write(out)
        dst.descriptions = tuple(S2_IMAGERY_BANDS.values())
        dst.build_overviews([2, 4, 8, 16], Resampling.average)
    return Path(out_path)



def _reference_roads(cog_path, roads_path, excluded_classes) -> gpd.GeoDataFrame:
    """The roads of ``roads_path`` clipped to the zone, the classes in
    ``excluded_classes`` left out, one 2D LineString per row with its ``road_class``."""
    zone, _ = exclude_road_classes(load_zone_roads(cog_path, roads_path), excluded_classes)
    roads = zone.roads
    if "road_class" not in roads:  # no roads in the zone
        roads = roads.assign(road_class=pd.Series([], dtype="string"))
    roads = roads[["road_class", roads.geometry.name]].explode(index_parts=False)
    roads = roads.set_geometry(shapely.force_2d(roads.geometry.values), crs=zone.crs)
    return roads[(roads.geom_type == "LineString") & (roads.length > 0)]


def write_reference_roads(cog_path, source: "LabelBaseSource", out_path):
    """The reference source's roads clipped to the zone, as a fresh GeoPackage
    at ``out_path``: ``REFERENCE_LAYER`` from its dense layer less its excluded
    classes, and ``REFERENCE_ALL_LAYER`` from its full layer with every class,
    each road marked ``excluded`` when its class is one of them."""
    out_path = Path(out_path)
    out_path.unlink(missing_ok=True)
    roads = _reference_roads(cog_path, source.roads_path, source.excluded_classes)
    roads.to_file(out_path, layer=REFERENCE_LAYER, driver="GPKG", geometry_type="LineString")
    every = _reference_roads(cog_path, source.all_classes_path, ())
    every.insert(1, "excluded", every["road_class"].isin(source.excluded_classes).astype(bool))
    every.to_file(out_path, layer=REFERENCE_ALL_LAYER, driver="GPKG", geometry_type="LineString")
    return out_path


def all_classes_road_layers(full: Mapping[str, Path], dense: Mapping[str, Path]) -> dict[str, Path]:
    """Road label base -> the road layer its all-classes reference roads come
    from: its ``full`` layer, or, with a warning, its ``dense`` one when the
    full layer is missing. Nothing is left out of either."""
    layers = {}
    for name in LABEL_BASES:
        layers[name] = Path(full[name])
        if not layers[name].is_file():
            print(
                f"Warning: no full {name} road layer at {layers[name]}; the all-classes reference roads "
                f"use the dense one, {dense[name]}, which lacks the classes it leaves out.",
                file=sys.stderr,
            )
            layers[name] = Path(dense[name])
    return layers


def categories_done(con: sqlite3.Connection) -> bool:
    """Whether the category pass of the zone version open on ``con`` is done.
    A package from before the category pass has no table, so not done."""
    try:
        row = con.execute(f'SELECT done FROM "{CATEGORY_PASS_LAYER}" LIMIT 1').fetchone()
    except sqlite3.OperationalError:  # no such table
        return False
    return bool(row and row[0])


def zone_cleaning_work(gpkg) -> list:
    """What cleaning work a zone GeoPackage holds, as short descriptions.

    Empty when the GeoPackage is as packaged, apart from pending detector
    output, which a detector re-run regenerates: flags not reviewed and the
    ``proposed`` label rows they point at. A row with an ``annotator`` is not
    detector output, because QGIS stamps the annotator when someone saves the
    row. A file that is not a readable zone GeoPackage counts as cleaning
    work, so it is never replaced silently.
    """
    try:
        raw = gpd.read_file(gpkg, layer=RAW_LABELS_LAYER)
        labels = gpd.read_file(gpkg, layer=LABELS_LAYER, fid_as_index=True)
        chips = pyogrio.read_dataframe(gpkg, layer=CHIPS_LAYER, read_geometry=False)
        chips_reviewed = is_reviewed(chips)
        flags = pyogrio.read_dataframe(gpkg, layer=FLAGS_LAYER, read_geometry=False)
        reviewed = is_reviewed(flags)
        untouched = flags["annotator"].isna()
        with closing(sqlite3.connect(gpkg)) as con:
            tables = {name for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            copied = (
                int(con.execute(f'SELECT COUNT(*) FROM "{REFERENCE_COPIES_LAYER}"').fetchone()[0])
                if REFERENCE_COPIES_LAYER in tables
                else 0
            )
            done = categories_done(con)
    except Exception as exc:  # noqa: BLE001 - any failure means "don't touch it"
        return [f"not a readable zone GeoPackage: {exc}"]

    work = []
    if reviewed.any():
        work.append(f"{int(reviewed.sum())} reviewed flag(s)")
    if not untouched.all():
        work.append(f"{int((~untouched).sum())} flag(s) an annotator saved")
    detector_flags = is_pending_detector_output(flags)
    pending_proposals = set(flags.loc[detector_flags, "proposal_fid"].dropna().astype(int))
    proposed = set(labels.index[(labels["status"] == "proposed") & labels["annotator"].isna()])
    labels = labels.drop(index=list(proposed & pending_proposals))
    if len(labels) != len(raw) or set(labels["raw_id"].dropna()) != set(raw["raw_id"]):
        work.append(f"labels has {len(labels)} rows for {len(raw)} raw rows")
    if (labels["status"] != "kept").any():
        work.append(f"{int((labels['status'] != 'kept').sum())} label(s) with a status other than kept")
    for col in ("reason", "annotator"):
        if labels[col].notna().any():
            work.append(f"labels with a {col}")
    if not work:
        raw_geom = dict(zip(raw["raw_id"], raw.geometry))
        moved = sum(not g.equals_exact(raw_geom[i], 0) for i, g in zip(labels["raw_id"], labels.geometry))
        if moved:
            work.append(f"{moved} label geometr{'y' if moved == 1 else 'ies'} changed")
    if chips_reviewed.any():
        work.append(f"{int(chips_reviewed.sum())} reviewed chip(s)")
    if chips["annotator"].notna().any():
        work.append("chips with an annotator")
    if copied:
        work.append(f"{copied} copied reference road(s)")
    if done:
        work.append("categories done")
    return work


def _back_up(gpkg) -> Path:
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    backup = gpkg.with_name(f"{gpkg.name}.{stamp}.bak")
    gpkg.rename(backup)
    return backup


def is_open_elsewhere(gpkg) -> bool:
    """Whether another program (e.g. QGIS) has the GeoPackage open.

    QGIS opens a GeoPackage in WAL mode and the ``-wal`` file goes when it
    closes, so one present means the file is open (or QGIS crashed), possibly
    with changes not yet written into the GeoPackage itself.
    """
    return gpkg.with_name(gpkg.name + "-wal").exists()


@dataclass(frozen=True)
class LabelBaseSource:
    """A road label base's road layer, the road classes its raw labels leave
    out, and the layer with every class (see ``all_classes_road_layers``)."""
    roads_path: Path
    excluded_classes: tuple
    all_classes_path: Path


def package_zone(
    zone: ZoneInputs, *, roads_path, overture_path, all_classes_roads: Mapping[str, Path], dataset_dir, output_dir,
    overwrite=False, label_base=None, buildings: Path | None = None,
) -> ZoneFolder:
    """Write one zone's folder: both versions, the imagery, the ``label_base``
    file and the project. ``roads_path`` is the CDNGI road layer the baseline
    was generated from and ``overture_path`` the Overture one, both dense.
    ``all_classes_roads`` maps each road label base to its layer with every
    class (see ``all_classes_road_layers``). ``label_base`` is the active one,
    by default ``default_label_base``. ``buildings`` is the buildings cache
    the zone's buildings are clipped from; with none, or none of its buildings
    in the zone, the zone gets an empty buildings layer and a warning.

    Refuses (``ZoneHasCleaningWork``) to replace a zone GeoPackage that holds
    cleaning work unless ``overwrite``, which first moves the old file aside
    as ``<zone>.gpkg.<timestamp>.bak``. Never replaces one that another
    program has open (``ZoneIsOpen``). A GeoPackage left at the folder's root
    by a package from before the road label base choice counts too, and is removed."""
    folder = ZoneFolder(Path(output_dir) / zone.zone_filename, zone.zone_filename)
    tile_status = DatasetPaths(dataset_dir).tile_status_path(zone.zone_filename)
    if not tile_status.exists():
        raise FileNotFoundError(
            f"No tile-status table for {zone.zone_filename} at {tile_status}; run `generate` first."
        )
    existing = [p for p in (folder.flat_gpkg, *(v.gpkg for v in folder.versions)) if p.exists()]
    # Check before reading: GDAL removes the WAL files on close, even when
    # another program still uses them.
    for gpkg in existing:
        if is_open_elsewhere(gpkg):
            raise ZoneIsOpen(gpkg)
    worked = {gpkg: work for gpkg in existing if (work := zone_cleaning_work(gpkg))}
    if worked and not overwrite:
        gpkg, work = next(iter(worked.items()))
        raise ZoneHasCleaningWork(gpkg, work)
    for gpkg in worked:
        print(f"Backed up {gpkg.relative_to(folder.root)} to {_back_up(gpkg).name}")

    sources = {
        "cdngi": LabelBaseSource(
            Path(roads_path), baseline_excluded_classes(dataset_dir), Path(all_classes_roads["cdngi"]),
        ),
        "overture": LabelBaseSource(
            Path(overture_path), OVERTURE_EXCLUDED_CLASSES, Path(all_classes_roads["overture"]),
        ),
    }
    tiles = tile_grid(tile_status)
    for version in folder.versions:
        source, reference = sources[version.label_base], sources[reference_of(version.label_base)]
        version.dir.mkdir(parents=True, exist_ok=True)
        raw = raw_labels(zone.cog_path, source.roads_path, source.excluded_classes)
        # Build next to the target, then swap in, so a failed run leaves no half file.
        # The name ends in .gpkg, or GDAL warns that the extension is not conformant.
        tmp = version.gpkg.with_name(f".{version.gpkg.stem}.tmp.gpkg")
        write_zone_gpkg(tmp, raw, tiles, version.label_base)
        tmp.replace(version.gpkg)
        write_reference_roads(zone.cog_path, reference, version.reference)
    # The files of a package from before the road label base choice.
    folder.flat_gpkg.unlink(missing_ok=True)
    (folder.root / f"{zone.zone_filename}_overture.gpkg").unlink(missing_ok=True)

    write_zone_buildings(zone_buildings(buildings, zone.cog_path, zone.zone_filename), folder.buildings)
    write_s2_imagery(zone.cog_path, folder.s2_imagery)
    folder.write_label_base(label_base or default_label_base(zone.zone_filename))
    with rasterio.open(zone.cog_path) as src:
        crs, extent = src.crs.to_string(), tuple(src.bounds)
    _write_project(folder, folder.active, crs, extent)
    return folder
