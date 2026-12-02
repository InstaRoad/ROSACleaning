"""Spike (KEL-90): does Overture non-car overlap predict not-a-road labels?

Per zone, measures how much CDNGI label length in the kept tiles is matched
only by non-car Overture roads: a non-car line within the match tolerance and
no car line within the car clearance. Writes two files to ``--out``:

- ``noncar_lengths.csv``: label length in kept tiles per zone, CDNGI
  ``road_class``, match category (``car``, ``noncar_only``, ``unmatched``) and,
  for ``noncar_only``, the nearest non-car Overture class.
- ``noncar_sample.gpkg``: a random sample of ``noncar_only`` stretches from
  the ``--sample-zones``, as areas only (Overture is ODbL), each with a blank
  ``is_road`` field for the maintainer to fill in QGIS.

It also prints, for zones whose ``labels`` layer holds deleted rows, how the
deleted label length splits across the categories.

Reads the raw Overture segments parquet, because the packaged
``overture_dense.parquet`` drops the class column the spike needs. Output is
data: write it to the scratchpad or ``<data-dir>``, never into the repo.

    .venv/bin/python tools/overture_noncar_spike.py \\
        --zones-dir ~/Documents/ROSAZones_test --out <scratch> \\
        --sample-zones <zone> <zone> <zone>
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyogrio
import shapely

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src")]

from sentinel2data.cleaning.detect import load_zone
from sentinel2data.cleaning.detectors import Zone, _flag_area, _sample

DEFAULT_OVERTURE = (
    "~/Documents/RoadVectorData/OvertureSARoadData/south_africa_overture_roads.parquet"
)
# Overture road classes a car can't use. Every other class of the road subtype,
# ``unknown`` and ``service`` included, counts as car.
NONCAR = ("track", "path", "footway", "bridleway", "cycleway", "steps", "pedestrian")
WGS84 = "EPSG:4326"


def read_overture(path: Path, zone: Zone, margin: float) -> gpd.GeoDataFrame:
    """Overture road segments around the zone, in the zone CRS, 2D LineStrings."""
    crs = zone.roads.crs
    around = gpd.GeoSeries([shapely.envelope(zone.boundary).buffer(margin)], crs=crs)
    bbox = tuple(around.to_crs(WGS84).total_bounds)
    roads = gpd.read_parquet(path, bbox=bbox, columns=["subtype", "class", "geometry"])
    roads = roads[roads["subtype"] == "road"].to_crs(crs).explode(index_parts=False)
    lines = shapely.force_2d(roads.geometry.to_numpy())
    roads = roads.set_geometry(lines, crs=crs)
    return roads[~shapely.is_empty(lines)].reset_index(drop=True)


@dataclass(frozen=True)
class Samples:
    """Label samples inside the kept tiles, one array entry per sample."""

    owner: np.ndarray  # position of the label row in zone.roads
    seq: np.ndarray  # position along the sampled lines; +1 is the next sample
    points: np.ndarray
    length_m: np.ndarray  # label length the sample stands for
    category: np.ndarray  # car, noncar_only or unmatched
    overture_class: np.ndarray  # nearest non-car class; "" unless noncar_only
    road_class: np.ndarray
    raw_id: np.ndarray

    def frame(self) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "road_class": self.road_class,
                "category": self.category,
                "overture_class": self.overture_class,
                "raw_id": self.raw_id,
                "length_m": self.length_m,
            }
        )


def classify_samples(zone: Zone, overture, spacing, tolerance, car_clear) -> Samples:
    """Sample the zone's labels every ``spacing`` at most and sort each sample
    inside the kept tiles into a category.

    car: a car line within the tolerance. noncar_only: a non-car line within
    the tolerance and no car line within the clearance. unmatched: the rest,
    which includes a car line between the tolerance and the clearance.
    """
    owner, points, share = _sample(zone.roads.geometry.to_numpy(), spacing)
    inside = zone.in_kept_tiles(points)
    seq = np.flatnonzero(inside)
    owner, points, share = owner[inside], points[inside], share[inside]

    classes = np.asarray(overture["class"])
    lines = overture.geometry.to_numpy()
    is_noncar = np.isin(classes, NONCAR)
    car_lines, noncar_lines = lines[~is_noncar], lines[is_noncar]

    def near(lines, distance):
        hit, _ = shapely.STRtree(lines).query(
            points, predicate="dwithin", distance=distance
        )
        out = np.zeros(len(points), dtype=bool)
        out[hit] = True
        return out

    nearest = np.full(len(points), "", dtype=object)
    p, line = shapely.STRtree(noncar_lines).query_nearest(
        points, max_distance=tolerance, all_matches=False
    )
    nearest[p] = classes[is_noncar][line]

    category = np.full(len(points), "unmatched", dtype=object)
    category[(nearest != "") & ~near(car_lines, car_clear)] = "noncar_only"
    category[near(car_lines, tolerance)] = "car"
    nearest[category != "noncar_only"] = ""
    return Samples(
        owner=owner,
        seq=seq,
        points=points,
        length_m=share,
        category=category,
        overture_class=nearest,
        road_class=np.asarray(zone.roads["road_class"])[owner],
        raw_id=np.asarray(zone.roads["raw_id"])[owner],
    )


def _longest(keys: np.ndarray, weights: np.ndarray):
    """The key with the most weight."""
    values, inverse = np.unique(keys, return_inverse=True)
    return values[np.argmax(np.bincount(inverse, weights=weights))]


def stretches(zone_name, samples: Samples, tolerance, min_length, max_length):
    """Runs of consecutive ``noncar_only`` samples along one label row, cut
    into pieces at most ``max_length`` long. Pieces shorter than ``min_length``
    are dropped. One area row per piece, small enough to judge on imagery."""
    keep = np.flatnonzero(samples.category == "noncar_only")
    if len(keep) == 0:
        return []
    owner, seq = samples.owner[keep], samples.seq[keep]
    length = samples.length_m[keep]
    starts = np.ones(len(keep), dtype=bool)
    starts[1:] = (owner[1:] != owner[:-1]) | (seq[1:] != seq[:-1] + 1)
    run = np.cumsum(starts) - 1
    run_start = np.cumsum(length) - length
    along = run_start - run_start[starts][run]
    piece = np.unique(
        np.column_stack([run, (along // max_length).astype(int)]),
        axis=0,
        return_inverse=True,
    )[1].ravel()
    totals = np.bincount(piece, weights=length)
    rows = []
    for g in np.flatnonzero(totals >= min_length):
        m = keep[piece == g]
        rows.append(
            {
                "zone": zone_name,
                "length_m": round(float(totals[g]), 1),
                "road_class": samples.road_class[m[0]],
                "overture_class": _longest(
                    samples.overture_class[m], samples.length_m[m]
                ),
                "raw_id": samples.raw_id[m[0]],
                "is_road": "",
                "note": "",
                "geometry": _flag_area(samples.points[m], tolerance),
            }
        )
    return rows


def deleted_raw_ids(gpkg: Path) -> list:
    labels = pyogrio.read_dataframe(gpkg, layer="labels", read_geometry=False)
    return sorted(set(labels.loc[labels["status"] == "deleted", "raw_id"]))


def length_table(frame: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    """Summed ``length_m`` per combination of the ``by`` columns."""
    return frame.pivot_table(
        index=by, values="length_m", aggfunc="sum", fill_value=0
    ).reset_index()


def main() -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--zones-dir", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--overture", type=Path, default=Path(DEFAULT_OVERTURE))
    ap.add_argument("--tolerance-m", type=float, default=15.0)
    ap.add_argument(
        "--car-clear-m",
        type=float,
        default=15.0,
        help="no car line within this distance (>= tolerance) for noncar_only",
    )
    ap.add_argument("--spacing-m", type=float, default=5.0)
    ap.add_argument("--min-stretch-m", type=float, default=50.0)
    ap.add_argument("--max-stretch-m", type=float, default=300.0)
    ap.add_argument("--sample-zones", nargs="*", default=[])
    ap.add_argument("--sample-size", type=int, default=50)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    if args.car_clear_m < args.tolerance_m:
        ap.error("--car-clear-m must be at least --tolerance-m")
    overture_path = args.overture.expanduser()
    args.out.mkdir(parents=True, exist_ok=True)

    gpkgs = sorted(
        p
        for p in args.zones_dir.expanduser().glob("*/*.gpkg")
        if p.stem == p.parent.name
    )
    if unknown := set(args.sample_zones) - {p.stem for p in gpkgs}:
        ap.error(f"unknown sample zones: {sorted(unknown)}")

    tables, deleted, sample_rows, crs_by_zone = [], [], [], {}
    for gpkg in gpkgs:
        name = gpkg.stem
        zone = load_zone(gpkg)
        overture = read_overture(overture_path, zone, args.car_clear_m)
        samples = classify_samples(
            zone, overture, args.spacing_m, args.tolerance_m, args.car_clear_m
        )
        frame = samples.frame()
        tables.append(
            length_table(frame, ["road_class", "category", "overture_class"]).assign(
                zone=name
            )
        )
        if gone := deleted_raw_ids(gpkg):
            deleted.append(
                length_table(
                    frame.loc[frame["raw_id"].isin(gone)],
                    ["category", "overture_class"],
                ).assign(zone=name)
            )
        if name in args.sample_zones:
            crs_by_zone[name] = zone.roads.crs
            sample_rows += stretches(
                name,
                samples,
                args.tolerance_m,
                args.min_stretch_m,
                args.max_stretch_m,
            )
        print(f"{name}: {frame['length_m'].sum() / 1000:.1f} km", file=sys.stderr)

    lengths = pd.concat(tables, ignore_index=True).round({"length_m": 1})
    lengths = lengths.reindex(
        columns=["zone", "road_class", "category", "overture_class", "length_m"]
    )
    lengths.to_csv(args.out / "noncar_lengths.csv", index=False)
    print_summary(lengths)

    if deleted:
        print("\nDeleted label length (m) by category, zones with deletions:")
        print(pd.concat(deleted).round({"length_m": 0}).to_string(index=False))

    if sample_rows:
        write_sample(sample_rows, args, crs_by_zone)
    return 0


def print_summary(lengths: pd.DataFrame) -> None:
    per_zone = lengths.pivot_table(
        index="zone", columns="category", values="length_m", aggfunc="sum", fill_value=0
    )
    total = per_zone.sum(axis=1)
    per_zone["total_km"] = total / 1000
    per_zone["noncar_only_%"] = 100 * per_zone["noncar_only"] / total
    per_zone["unmatched_%"] = 100 * per_zone["unmatched"] / total
    per_zone = per_zone.drop(columns=["car", "noncar_only", "unmatched"])
    print(per_zone.sort_values("noncar_only_%", ascending=False).round(1).to_string())
    nc = lengths[lengths["category"] == "noncar_only"]
    by_class = nc.pivot_table(
        index="road_class",
        columns="overture_class",
        values="length_m",
        aggfunc="sum",
        fill_value=0,
    )
    print("\nnoncar_only length (km) by CDNGI road_class x Overture class, all zones:")
    print((by_class / 1000).round(2).to_string())


def write_sample(rows, args, crs_by_zone) -> None:
    """``sample_size`` stretches picked at random, split evenly across the
    sample zones, with a zone's shortfall taken from the others. In WGS84,
    because the zones may sit in different UTM zones."""
    rng = np.random.default_rng(args.seed)
    frame = pd.DataFrame(rows)
    zones = sorted(set(frame["zone"]))
    quota = -(-args.sample_size // len(zones))
    order = rng.permutation(len(frame))
    rank = pd.Series(order).groupby(frame["zone"].to_numpy()[order]).cumcount()
    first = order[rank.to_numpy() < quota]
    rest = order[rank.to_numpy() >= quota]
    take = np.concatenate([first, rest])[: args.sample_size]
    picked = [
        gpd.GeoDataFrame(
            frame.iloc[np.sort(take[frame["zone"].to_numpy()[take] == zone])],
            geometry="geometry",
            crs=crs_by_zone[zone],
        ).to_crs(WGS84)
        for zone in zones
    ]
    sample = gpd.GeoDataFrame(pd.concat(picked, ignore_index=True), crs=WGS84)
    path = args.out / "noncar_sample.gpkg"
    sample.to_file(path, layer="noncar_stretches", driver="GPKG")
    print(f"\nwrote {len(sample)} stretches to {path}", file=sys.stderr)
    print(
        sample.groupby(["zone", "road_class", "overture_class"]).size().to_string(),
        file=sys.stderr,
    )


if __name__ == "__main__":
    raise SystemExit(main())
