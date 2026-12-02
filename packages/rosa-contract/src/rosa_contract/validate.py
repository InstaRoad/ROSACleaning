"""Check a dataset folder against the contract.

``validate`` never raises for a broken dataset. It returns a ``Report`` whose
violations each name the rule that failed, the file, and the tile when there
is one. Rules are stable identifiers, listed on the contract spec page.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import numpy as np
import pandas as pd
from pandas.api import types as pdt

from rosa_contract.constants import (
    METADATA_COLUMNS,
    SPLIT_COLUMNS,
    TILE_STEM_RE,
    ColumnType,
)
from rosa_contract.errors import ManifestError, UnknownVersionError
from rosa_contract.manifest import MANIFEST_NAME, Manifest, read_manifest

METADATA_NAME = "metadata.parquet"
SPLITS_DIR = "splits"


@dataclass(frozen=True)
class Violation:
    rule: str
    file: str  # relative to the dataset folder
    message: str
    tile: str | None = None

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


def validate(dataset_dir: str | Path, quick: bool = True) -> Report:
    """Check ``dataset_dir`` against the contract.

    Quick mode checks structure: the manifest, the metadata table and split
    CSV columns, tile names, and that every tile's five files exist.
    """
    root = Path(dataset_dir)
    return Report(root, tuple(_check(root)))


def _check(root: Path) -> Iterator[Violation]:
    try:
        manifest = read_manifest(root)
    except UnknownVersionError as exc:
        yield Violation("version-unknown", MANIFEST_NAME, str(exc))
        return
    except ManifestError as exc:
        rule = "manifest-invalid" if (root / MANIFEST_NAME).is_file() else "manifest-missing"
        yield Violation(rule, MANIFEST_NAME, str(exc))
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
        yield from _tile_violations(root, metadata, manifest)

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


def _tile_violations(root: Path, metadata: pd.DataFrame, manifest: Manifest) -> Iterator[Violation]:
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
        for artifact in manifest.artifacts:
            expected = f"{split}/{artifact.folder}/{stem}{artifact.extension}"
            actual = str(row[artifact.column])
            if actual != expected:
                yield Violation(
                    "artifact-path", METADATA_NAME,
                    f"{artifact.column} is {actual!r}, expected {expected!r}", tile=stem,
                )
            elif not (root / expected).is_file():
                yield Violation("artifact-missing", expected, "file does not exist", tile=stem)


def _split_violations(root: Path, metadata: pd.DataFrame | None) -> Iterator[Violation]:
    known = set(metadata["image_path"]) if metadata is not None else None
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
