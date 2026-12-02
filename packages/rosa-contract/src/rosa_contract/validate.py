"""Check a dataset folder against the contract.

``validate`` never raises for a broken dataset. It returns a ``Report`` whose
violations each name the rule that failed, the file, and the tile when there
is one. Rules are stable identifiers, listed on the contract spec page.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

import numpy as np
import pandas as pd
import rasterio
from pandas.api import types as pdt
from rasterio.crs import CRS

from rosa_contract.adjacency import load_adjacency
from rosa_contract.constants import (
    ARTIFACTS,
    BANDS,
    BORDER_EPS,
    CRS_RULE,
    GRAPH_COLUMNS,
    KEYPOINT_RADIUS,
    METADATA_COLUMNS,
    PIXEL_SIZE,
    SPLIT_COLUMNS,
    TILE_STEM_RE,
    Artifact,
    ColumnType,
)
from rosa_contract.errors import (
    ContractError,
    ManifestError,
    UnknownVersionError,
    UnsafePickleError,
)
from rosa_contract.manifest import MANIFEST_NAME, Manifest, read_manifest
from rosa_contract.wkb import wkb_coords

METADATA_NAME = "metadata.parquet"
SPLITS_DIR = "splits"

Level = Literal["quick", "full"]

# Every rule a violation can name: the lowest level that checks it, and what it means.
RULES: dict[str, tuple[Level, str]] = {
    "manifest-missing": ("quick", "the dataset has no manifest.json"),
    "manifest-invalid": ("quick", "manifest.json is not JSON or does not match the schema"),
    "version-unknown": ("quick", "the contract major version is not one the validator knows"),
    "manifest-contract": ("quick", "a manifest fact differs from the contract's value"),
    "metadata-missing": ("quick", "the dataset has no metadata.parquet"),
    "file-unreadable": ("quick", "a file exists but cannot be read"),
    "column-missing": ("quick", "a required column is missing"),
    "column-type": ("quick", "a required column has the wrong type"),
    "tile-name": ("quick", "a tile name does not match <zone>_r<row>_c<col>"),
    "artifact-path": ("quick", "a metadata path is not <split>/<folder>/<tile><extension>"),
    "artifact-missing": ("quick", "one of a tile's five files does not exist"),
    "split-missing": ("quick", "a split in the metadata table has no split CSV"),
    "split-tile-unknown": ("quick", "a split CSV row names a tile that is not in the metadata table"),
    "band-count": ("full", "the imagery has a different band count from the manifest"),
    "band-names": ("full", "the imagery band names or their order differ from the manifest"),
    "raster-dtype": ("full", "a raster has a different pixel dtype from its artifact"),
    "tile-size": ("full", "a raster is not tile_size x tile_size px"),
    "crs": ("full", "a raster breaks the CRS rule or disagrees with the metadata crs column"),
    "pixel-size": ("full", "the imagery pixel size differs from the manifest"),
    "raster-values": ("full", "a mask or keypoint raster holds a value its artifact does not allow"),
    "graph-outside-tile": ("full", "a graph parquet line has coordinates outside the tile"),
    "adjacency-unsafe": ("full", "an adjacency pickle holds a type the restricted unpickler does not allow"),
    "adjacency-shape": ("full", "an adjacency pickle is not a dict of (x, y) node to neighbour list"),
}


@dataclass(frozen=True)
class Violation:
    rule: str
    file: str  # relative to the dataset folder
    message: str
    tile: str | None = None

    def __post_init__(self) -> None:
        if self.rule not in RULES:
            raise ValueError(f"unknown rule {self.rule!r}")

    def __str__(self) -> str:
        where = f"{self.file} (tile {self.tile})" if self.tile else self.file
        return f"[{self.rule}] {where}: {self.message}"


@dataclass(frozen=True)
class Report:
    dataset_dir: Path
    violations: tuple[Violation, ...]

    @property
    def ok(self) -> bool:
        return not self.violations

    def __str__(self) -> str:
        if self.ok:
            return f"{self.dataset_dir} meets the dataset contract."
        lines = [f"{self.dataset_dir} breaks the dataset contract ({len(self.violations)} violations):"]
        lines += [f"  {v}" for v in self.violations]
        return "\n".join(lines)


def validate(dataset_dir: str | Path, quick: bool = False) -> Report:
    """Check ``dataset_dir`` against the contract.

    Quick mode checks structure: the manifest, the metadata table and split
    CSV columns, tile names, and that every tile's five files exist. Full
    mode, the default, also opens every file and checks its contents.
    """
    root = Path(dataset_dir)
    return Report(root, tuple(_check(root, quick)))


def _check(root: Path, quick: bool) -> Iterator[Violation]:
    try:
        manifest = read_manifest(root)
    except UnknownVersionError as exc:
        yield Violation("version-unknown", MANIFEST_NAME, str(exc))
        return
    except ManifestError as exc:
        rule = "manifest-invalid" if (root / MANIFEST_NAME).is_file() else "manifest-missing"
        yield Violation(rule, MANIFEST_NAME, str(exc))
        return
    contract_violations = list(_manifest_contract_violations(manifest))
    yield from contract_violations
    if contract_violations:
        return

    if not (root / METADATA_NAME).is_file():
        yield Violation("metadata-missing", METADATA_NAME, "no metadata table")
        return
    try:
        metadata = pd.read_parquet(root / METADATA_NAME)
    except Exception as exc:  # noqa: BLE001 - any read failure is a violation
        yield Violation("file-unreadable", METADATA_NAME, str(exc))
        return
    column_violations = list(_column_violations(metadata, METADATA_COLUMNS, METADATA_NAME))
    yield from column_violations
    if not column_violations:
        yield from _tile_violations(root, metadata, manifest, quick)

    yield from _split_violations(root, metadata if not column_violations else None)


def _column_violations(table: pd.DataFrame, required: dict[str, ColumnType], file: str) -> Iterator[Violation]:
    for column, kind in required.items():
        if column not in table.columns:
            yield Violation("column-missing", file, f"required column {column!r} is missing")
            continue
        series = cast(pd.Series, table[column])
        if not _has_type(series, kind):
            yield Violation("column-type", file, f"column {column!r} is {series.dtype}, expected {kind}")


def _has_type(series: pd.Series, kind: ColumnType) -> bool:
    if pdt.is_bool_dtype(series):
        return False
    values = series.dropna()
    match kind:
        case "int":
            return pdt.is_integer_dtype(series)
        case "float":
            return pdt.is_numeric_dtype(series)
        case "str":
            return pdt.is_string_dtype(series) and all(isinstance(v, str) for v in values)
        case "str_list":
            return all(
                isinstance(v, (list, tuple, np.ndarray)) and all(isinstance(s, str) for s in v)
                for v in values
            )
        case "geometry":
            return all(isinstance(v, bytes) for v in values)


def _manifest_contract_violations(manifest: Manifest) -> Iterator[Violation]:
    """Facts a 1.x manifest must state as this contract defines them."""
    expected = {
        "bands": BANDS,
        "pixel_size": PIXEL_SIZE,
        "crs_rule": CRS_RULE,
        "border_eps": BORDER_EPS,
        "keypoint_radius": KEYPOINT_RADIUS,
    }
    for field, value in expected.items():
        if getattr(manifest, field) != value:
            yield Violation(
                "manifest-contract", MANIFEST_NAME,
                f"{field} is {getattr(manifest, field)!r}, the contract says {value!r}",
            )
    for artifact in ARTIFACTS:
        if artifact not in manifest.artifacts:
            yield Violation(
                "manifest-contract", MANIFEST_NAME, f"artifact {artifact.folder!r} is missing or differs"
            )


def _tile_violations(root: Path, metadata: pd.DataFrame, manifest: Manifest, quick: bool) -> Iterator[Violation]:
    for row in metadata.to_dict("records"):
        image_path = str(row["image_path"])
        split = str(row["split_set"])
        stem = Path(image_path).name.split(".")[0]
        if not TILE_STEM_RE.match(stem):
            yield Violation(
                "tile-name", METADATA_NAME,
                f"tile name {stem!r} does not match <zone>_r<row>_c<col>", tile=stem,
            )
            continue
        files: dict[str, str] = {}
        structural: list[Violation] = []
        for artifact in ARTIFACTS:
            expected = f"{split}/{artifact.folder}/{stem}{artifact.extension}"
            actual = str(row[artifact.column])
            files[artifact.folder] = expected
            if actual != expected:
                structural.append(Violation(
                    "artifact-path", METADATA_NAME,
                    f"{artifact.column} is {actual!r}, expected {expected!r}", tile=stem,
                ))
            elif not (root / expected).is_file():
                structural.append(Violation("artifact-missing", expected, "file does not exist", tile=stem))
        yield from structural
        if not quick and not structural:
            yield from _content_violations(root, files, stem, str(row["crs"]), manifest)


def _content_violations(
    root: Path, files: dict[str, str], stem: str, row_crs: str, manifest: Manifest
) -> Iterator[Violation]:
    """Open each of one tile's five files and check what they hold."""
    by_folder = {a.folder: a for a in ARTIFACTS}
    image = files["imagery"]
    try:
        with rasterio.open(root / image) as img:
            crs, transform = img.crs, img.transform
            yield from _imagery_violations(img, image, stem, row_crs, manifest)
    except rasterio.RasterioIOError as exc:
        yield Violation("file-unreadable", image, str(exc), tile=stem)
        return

    for folder in ("masks_raster", "mask_keypoints"):
        file = files[folder]
        try:
            with rasterio.open(root / file) as src:
                yield from _mask_violations(src, by_folder[folder], file, stem, crs, manifest)
        except rasterio.RasterioIOError as exc:
            yield Violation("file-unreadable", file, str(exc), tile=stem)

    yield from _graph_violations(root, files["masks_graph"], stem, transform, manifest)

    adjacency = files["mask_adj_graphs"]
    try:
        load_adjacency(root / adjacency)
    except UnsafePickleError as exc:
        yield Violation("adjacency-unsafe", adjacency, str(exc), tile=stem)
    except ContractError as exc:
        yield Violation("adjacency-shape", adjacency, str(exc), tile=stem)
    except Exception as exc:  # noqa: BLE001 - a corrupt pickle can raise almost anything
        yield Violation("file-unreadable", adjacency, str(exc), tile=stem)


def _size_violations(src, file: str, stem: str, manifest: Manifest) -> Iterator[Violation]:
    size = manifest.tile_size
    if (src.width, src.height) != (size, size):
        yield Violation(
            "tile-size", file, f"{src.width}x{src.height} px, the manifest says {size}x{size}", tile=stem
        )


def _imagery_violations(img, file: str, stem: str, row_crs: str, manifest: Manifest) -> Iterator[Violation]:
    if img.count != len(manifest.bands):
        yield Violation(
            "band-count", file, f"{img.count} bands, the manifest lists {len(manifest.bands)}", tile=stem
        )
    elif tuple(img.descriptions) != manifest.bands:
        yield Violation("band-names", file, "band names or order differ from the manifest", tile=stem)
    yield from _dtype_violations(img, ARTIFACTS[0], file, stem)
    yield from _size_violations(img, file, stem, manifest)
    if not _is_utm(img.crs) or img.crs != CRS.from_user_input(row_crs):
        yield Violation(
            "crs", file, f"CRS is {img.crs}; expected the zone's UTM CRS {row_crs} from the metadata", tile=stem
        )
    res = (abs(img.transform.a), abs(img.transform.e))
    if not np.allclose(res, manifest.pixel_size):
        yield Violation("pixel-size", file, f"pixels are {res} m, the manifest says {manifest.pixel_size}", tile=stem)


def _dtype_violations(src, artifact: Artifact, file: str, stem: str) -> Iterator[Violation]:
    if set(src.dtypes) != {artifact.dtype}:
        yield Violation("raster-dtype", file, f"dtype {src.dtypes[0]}, expected {artifact.dtype}", tile=stem)


def _mask_violations(src, artifact: Artifact, file: str, stem: str, crs, manifest: Manifest) -> Iterator[Violation]:
    yield from _dtype_violations(src, artifact, file, stem)
    yield from _size_violations(src, file, stem, manifest)
    if src.crs != crs:
        yield Violation("crs", file, f"CRS is {src.crs}, the imagery's is {crs}", tile=stem)
    found = set(np.unique(src.read()).tolist())
    allowed = set(artifact.values or ())
    if not found <= allowed:
        yield Violation(
            "raster-values", file, f"holds {sorted(found - allowed)}; only {sorted(allowed)} are allowed", tile=stem
        )


def _graph_violations(root: Path, file: str, stem: str, transform, manifest: Manifest) -> Iterator[Violation]:
    try:
        graph = pd.read_parquet(root / file)
    except Exception as exc:  # noqa: BLE001 - any read failure is a violation
        yield Violation("file-unreadable", file, str(exc), tile=stem)
        return
    column_violations = [
        Violation(v.rule, v.file, v.message, tile=stem) for v in _column_violations(graph, GRAPH_COLUMNS, file)
    ]
    yield from column_violations
    if column_violations:
        return
    # Tile bounds from the imagery's origin and the manifest's tile size.
    extent = manifest.tile_size * manifest.pixel_size
    west, north = transform.c, transform.f
    tol = 1e-6 * extent
    for geometry in graph["geometry"]:
        xy = wkb_coords(geometry)
        x, y = xy[:, 0], xy[:, 1]
        if ((x < west - tol) | (x > west + extent + tol) | (y > north + tol) | (y < north - extent - tol)).any():
            yield Violation("graph-outside-tile", file, "a road line has coordinates outside the tile", tile=stem)
            return


def _is_utm(crs) -> bool:
    epsg = crs.to_epsg() if crs else None
    return epsg is not None and (32601 <= epsg <= 32660 or 32701 <= epsg <= 32760)


def _split_violations(root: Path, metadata: pd.DataFrame | None) -> Iterator[Violation]:
    known = set(metadata["image_path"]) if metadata is not None else None
    if metadata is not None:
        for split in sorted(set(metadata["split_set"])):
            if not (root / SPLITS_DIR / f"{split}.csv").is_file():
                yield Violation("split-missing", f"{SPLITS_DIR}/{split}.csv", f"no CSV for split {split!r}")
    for csv in sorted((root / SPLITS_DIR).glob("*.csv")):
        file = f"{SPLITS_DIR}/{csv.name}"
        try:
            table = pd.read_csv(csv)
        except Exception as exc:  # noqa: BLE001 - any read failure is a violation
            yield Violation("file-unreadable", file, str(exc))
            continue
        column_violations = list(_column_violations(table, SPLIT_COLUMNS, file))
        yield from column_violations
        if column_violations or known is None:
            continue
        for image_path in table["image_path"]:
            if image_path not in known:
                yield Violation(
                    "split-tile-unknown", file,
                    f"{image_path!r} is not a tile in {METADATA_NAME}",
                    tile=Path(str(image_path)).name.split(".")[0],
                )
