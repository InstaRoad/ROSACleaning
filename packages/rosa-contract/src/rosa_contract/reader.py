"""A minimal reader for the tiles of a ROSA dataset."""

from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

import numpy as np
import pandas as pd
import rasterio

from rosa_contract.adjacency import Adjacency, load_adjacency
from rosa_contract.manifest import Manifest, read_manifest


@dataclass(frozen=True)
class Tile:
    """The five artifacts of one tile."""

    name: str
    split: str
    imagery: np.ndarray  # (bands, size, size), bands in manifest order
    mask: np.ndarray  # (size, size), 1 on road pixels
    graph: pd.DataFrame  # road lines clipped to the tile; ``geometry`` is WKB in the tile's CRS
    adjacency: Adjacency  # node -> neighbour nodes, in tile pixel coordinates
    keypoints: np.ndarray  # (size, size), 255 on intersections and dead ends


class Dataset:
    """A ROSA dataset folder. Reads the manifest first and refuses an unknown
    contract major version (``UnknownVersionError``)."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.manifest: Manifest = read_manifest(self.root)
        self.metadata = pd.read_parquet(self.root / "metadata.parquet")
        self._rows = {Path(p).name.split(".")[0]: i for i, p in enumerate(self.metadata["image_path"])}

    @property
    def tile_names(self) -> list[str]:
        return list(self._rows)

    def read_tile(self, name: str) -> Tile:
        """Read tile ``name``. The adjacency pickle loads through the
        restricted unpickler, so a disallowed type raises ``UnsafePickleError``."""
        if name not in self._rows:
            raise KeyError(f"no tile {name!r} in {self.root}")
        row = self.metadata.iloc[self._rows[name]]
        paths = {a.folder: self.root / str(row[a.column]) for a in self.manifest.artifacts}
        return Tile(
            name=name,
            split=str(row["split_set"]),
            imagery=_read_raster(paths["imagery"]),
            mask=_read_raster(paths["masks_raster"])[0],
            graph=pd.read_parquet(paths["masks_graph"]),
            adjacency=load_adjacency(paths["mask_adj_graphs"]),
            keypoints=_read_raster(paths["mask_keypoints"])[0],
        )


def read_tile(dataset_dir: str | Path, name: str) -> Tile:
    """Read one tile of the dataset at ``dataset_dir``."""
    return Dataset(dataset_dir).read_tile(name)


def golden_fixture_dir() -> Path:
    """The golden fixture: a tiny dataset generated from a synthetic zone,
    shipped with this package so a consumer's tests can load it."""
    return Path(str(files("rosa_contract").joinpath("golden")))


def _read_raster(path: Path) -> np.ndarray:
    with rasterio.open(path) as src:
        return src.read()
