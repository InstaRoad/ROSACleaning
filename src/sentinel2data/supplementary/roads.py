"""
Purpose of this module is to extract the desired road centrelines from raw datasets.
Currently support CD:NGI, Overture and FRST datasets.
"""
from pathlib import Path
from abc import ABC, abstractmethod
import geopandas as gpd
import pandas as pd
from sentinel2data.generator.config import (
    CDNGI_ROAD_CLASSIFICATION,
    OVERTURE_ROAD_CLASSIFICATION,
    WGS84,
    flatten_classification
)

UNKNOWN_SURFACE = "unknown" # FRST has surface values


def _excluded_scales(all_classes: bool) -> tuple[str, ...]:
    """The scale classes a source drops: ``ignored``, unless it keeps all classes."""
    return () if all_classes else ("ignored",)

class RoadSource(ABC):
    """Interface for different road source implementations"""

    data_source: str
    gpkg_layer_name: str
    # Columns the source writes after ``ROAD_VECTOR_COLUMNS``' attributes.
    extra_columns: tuple[str, ...] = ()

    @abstractmethod
    def load(self) -> "gpd.GeoDataFrame | None":
        """Returns roads in WGS84"""
        pass


class CdngiSource(RoadSource):
    """Roads from CD:NGI Geopackages"""

    CDNGI_ROADS_LAYER = "TRAN_ROADS_EXP"
    data_source = "cdngi"
    gpkg_layer_name = "CDNGI_roads"

    def __init__(self, path: str | Path, all_classes: bool = False):
        """
        Args:
            path (str | Path): Path to the root directory containing CD:NGI GeoPackages.
            all_classes: Keep the ``ignored`` classes (Footpath, Track, Slipway)
                too. Detectors use them to tell car roads from tracks and paths.
        """
        self.path = Path(path)
        self.scale_map, self.buffer_map, self.road_class = flatten_classification(
            CDNGI_ROAD_CLASSIFICATION, exclude_class=_excluded_scales(all_classes)
        )


    def _gpkg_paths(self):
        """Scan for list of .gpkg files"""
        # Skip the macOS "._*" sidecar files that copies onto non-Apple disks leave.
        gpkg_files = sorted(p for p in self.path.rglob("*.gpkg") if not p.name.startswith("._"))
        print(f"Found {len(gpkg_files)} CD:NGI GeoPackage files in {self.path}")
        return gpkg_files

    def load(self):
        road_type_filter = self.road_class
        where = "FEAT_TYPE IN ({})".format(", ".join(f"'{type}'" for type in road_type_filter))

        provincial_gpd_roads = []
        for gpkg in self._gpkg_paths():
            province = gpkg.stem.split("_")[0]  # assume default naming convention: <province>_NGI_TOPODATA_<year>.gpkg
            print(f"Reading CDNGI {gpkg.name} (province {province})...")
            gdf = gpd.read_file(
                gpkg, layer=CdngiSource.CDNGI_ROADS_LAYER, columns=["FEAT_TYPE"], where=where
            )

            if gdf.empty:
                print(f"Warning: No roads found in {gpkg.name} (province {province}).")
                continue

            gdf = gdf.to_crs(WGS84)
            feat = gdf["FEAT_TYPE"]
            provincial_gpd_roads.append(
                gpd.GeoDataFrame(
                    {
                        "data_source": self.data_source,
                        "road_class": feat.to_numpy(),
                        "scale_class": feat.map(self.scale_map.get).to_numpy(),
                        "buffer": feat.map(self.buffer_map.get).to_numpy(),
                        "geometry": gdf.geometry.to_numpy(),
                    },
                    crs=WGS84,
                )
            )

        if not provincial_gpd_roads:
            return None
        combined = gpd.GeoDataFrame(
            pd.concat(provincial_gpd_roads, ignore_index=True), geometry="geometry", crs=WGS84
        )
        print(f"CDNGI: {len(combined)} road segments.")

        if combined.isna().any().any():
            na_cols = combined.columns[combined.isna().any()].tolist()
            raise ValueError(f"NA values found in CDNGI output columns: {na_cols} for file {self.path}.")
        
        return combined


class OvertureSource(RoadSource):
    """Road Centrelines from Overture GeoParquet file from their CLI"""

    data_source = "overture"
    gpkg_layer_name = "OVERTURE_roads"

    def __init__(self, path, all_classes=False):
        """
        Args:
            path: The raw Overture segments GeoParquet.
            all_classes: Keep every configured road class, ``ignored`` included
                (``service``, ``unknown``, ``footway``, ...), with Overture's own
                ``class`` and ``subclass`` columns. Detectors use them to tell
                car roads from tracks and paths.
        """
        self.path = Path(path)
        self.all_classes = all_classes
        self.extra_columns = ("class", "subclass") if all_classes else ()

        self.scale_map, self.buffer_map, self.road_class = flatten_classification(
            OVERTURE_ROAD_CLASSIFICATION, exclude_class=_excluded_scales(all_classes)
        )
        # Overture names a link by its plain class and a "link" subclass.
        self.road_class_filter = [c for c in self.road_class if not c.endswith("_link")]

    def load(self):
        print(f"Reading Overture {self.path.name}")
        
        filters = [
            ("subtype", "==", "road"),
            ("class", "in", self.road_class_filter),
        ]
        gdf = gpd.read_parquet(
            self.path,
            columns=["subtype", "class", "subclass", "geometry"],
            filters=filters,
        )
        
        if gdf.empty:
            raise ValueError(f"No roads found in Overture file {self.path}.")
        
        gdf = gdf.to_crs(WGS84)

        base = gdf["class"]
        
        link_key = base + "_link"
        is_link = (
            (gdf["subclass"].fillna("") == "link")
        ).to_numpy()
        unknown_link = is_link & ~link_key.isin(self.road_class)
        unknown_links = link_key[unknown_link]
        if self.all_classes:
            # A link of a class with no link class configured keeps its class.
            is_link = is_link & ~unknown_link
        elif not unknown_links.empty:
            raise ValueError(
                f"Unknown link roads found in Overture file {self.path}: {unknown_links.unique()}." + 
                "\n Maybe check links in Overture Config?"
            )
        
        road_class = base.where(~is_link, link_key)

        out = gpd.GeoDataFrame(
            {
                "data_source": self.data_source,
                "road_class": road_class.to_numpy(),
                "scale_class": road_class.map(self.scale_map.get).to_numpy(),
                "buffer": road_class.map(self.buffer_map.get).to_numpy(),
                **{c: gdf[c].to_numpy() for c in self.extra_columns},
                "geometry": gdf.geometry.to_numpy(),
            },
            crs=WGS84,
        )
        print(f"Overture: {len(out)} road segments ({int(is_link.sum())} links).")

        # Most segments have no subclass.
        required = out.drop(columns=["subclass"], errors="ignore")
        if required.isna().any().any():
            na_cols = required.columns[required.isna().any()].tolist()
            raise ValueError(f"NA values found in Overture output columns: {na_cols} for file {self.path}.")
        
        return out



class FrstSource(RoadSource):
    """Roads from the FRST road dataset shapefile."""

    FRST_BUFFER = 10.0  # FRST has no buffer values so we chose a constant buffer
    KNOWN_SURFACES = {"paved", "unpaved", UNKNOWN_SURFACE}
    data_source = "frst"
    gpkg_layer_name = "FRST_roads"

    def __init__(self, path: str | Path):
        """
        Args:
            path (str | Path): Path to the FRST roads shapefile (.shp).
        """
        self.path = Path(path)

    def load(self):
        print(f"Reading FRST {self.path.name}...")
        gdf = gpd.read_file(self.path, columns=["Surface"])

        if gdf.empty:
            raise ValueError(f"No roads found in FRST file {self.path}.")

        gdf = gdf.to_crs(WGS84)

        surface = gdf["Surface"].str.lower().fillna(UNKNOWN_SURFACE)
        unknown_surfaces = surface[~surface.isin(self.KNOWN_SURFACES)]
        if not unknown_surfaces.empty:
            raise ValueError(
                f"Unknown surface values found in FRST file {self.path}: {unknown_surfaces.unique().tolist()}."
            )

        out = gpd.GeoDataFrame(
            {
                "data_source": self.data_source,
                "road_class": "unknown",
                "scale_class": "unknown",
                "buffer": self.FRST_BUFFER,
                "surface": surface.to_numpy(),
                "geometry": gdf.geometry.to_numpy(),
            },
            crs=WGS84,
        )
        by_surface = out.groupby("surface").size().to_dict()
        print(f"FRST: {len(out)} road segments by surface: {by_surface}")

        if out.isna().any().any():
            na_cols = out.columns[out.isna().any()].tolist()
            raise ValueError(f"NA values found in FRST output columns: {na_cols} for file {self.path}.")

        return out


class RoadVectorExtractor:
    """Manager for reading raw data and writing clean road centrelines."""

    # Cleaned output format
    ROAD_VECTOR_COLUMNS = ("data_source", "road_class", "scale_class", "buffer", "surface", "geometry")

    def __init__(self, out_path, source: RoadSource):
        self.out_path = Path(out_path)
        self.source = source

    @classmethod
    def from_paths(
        cls,
        out_path,
        cdngi_path=None,
        overture_path=None,
        frst_path=None,
        all_classes=False,
    ):
        provided = [p for p in (cdngi_path, overture_path, frst_path) if p is not None]
        if len(provided) != 1:
            raise ValueError("Provide exactly one of cdngi_path, overture_path or frst_path.")
        if cdngi_path is not None:
            source = CdngiSource(cdngi_path, all_classes=all_classes)
        elif overture_path is not None:
            source = OvertureSource(overture_path, all_classes=all_classes)
        elif frst_path is not None:
            source = FrstSource(frst_path)
        else:
            raise ValueError("Provide a road vector file path.")
        
        return cls(out_path, source)

    def build(self):
        """Load the source and write road centerlines. Returns the output path."""
        roads = self.source.load()
        if roads is None or roads.empty:
            raise ValueError("No road features extracted from the source.")

        if "surface" not in roads.columns:
            roads["surface"] = UNKNOWN_SURFACE
        else:
            roads["surface"] = roads["surface"].fillna(UNKNOWN_SURFACE)

        columns = [*self.ROAD_VECTOR_COLUMNS[:-1], *self.source.extra_columns, "geometry"]
        if roads.columns.difference(columns).any():
            raise ValueError(
                f"Unexpected columns in extracted roads: {roads.columns.difference(columns).tolist()}"
            )
        roads = roads[columns]

        by_scale = roads.groupby("scale_class").size().to_dict()
        print(f"Extracted {len(roads)} segments by scale: {by_scale}")

        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"Writing roads to {self.out_path}...")

        if self.out_path.suffix.lower() == ".gpkg":
            roads.to_file(self.out_path, driver="GPKG", layer=self.source.gpkg_layer_name)
        else:
            roads.to_parquet(self.out_path, write_covering_bbox=True)
        print("Road vector extraction complete.")
        return self.out_path
