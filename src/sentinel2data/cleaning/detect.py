"""Detector runner: run every enabled detector over a zone GeoPackage and write
its flags back into it.

A run merges its flags into the ones already there by ``flag_key``: reviewed
or acted-on flags never change, untouched flags found again stay put,
untouched flags not found again go, and new flags are added not reviewed. A
proposal's ``proposed`` label row is written and removed with its flag. Each run is recorded with its full
config in ``detector_runs``.

A run sees one version of a zone, ``<zone>/<label_base>/``, and knows nothing of
the other: its road label base comes from the GeoPackage's ``package_metadata``.
"""

import json
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio
import shapely

from sentinel2data.cleaning.contract import (
    DETECTOR_RUNS_LAYER,
    FLAG_FIELDS,
    FLAGS_LAYER,
    LABEL_BASES,
    LABELS_LAYER,
    RAW_LABELS_LAYER,
    REFERENCE_LAYER,
    TILES_LAYER,
    added_road_class,
    is_pending_detector_output,
)
from sentinel2data.cleaning.detectors import DETECTORS, DetectorConfig, Zone
from sentinel2data.cleaning.packager import ZoneIsOpen, is_open_elsewhere, package_label_base


@dataclass(frozen=True)
class ProposedRoad:
    """A road a flag proposes: its geometry, and the ``data_source`` its
    ``proposed`` label row records, None for a road the labels imply."""

    geometry: shapely.Geometry
    data_source: str | None


class ZoneSchemaOutdated(Exception):
    """The zone GeoPackage was packaged before the current flag contract."""

    def __init__(self, gpkg):
        self.gpkg = Path(gpkg)
        super().__init__(
            f"{self.gpkg} has no detector_runs layer, an old flags schema or no road label base. "
            "Rebuild it with `build-zones` or `migrate-zones` first."
        )


def check_schema(gpkg):
    """Raise ``ZoneSchemaOutdated`` unless ``gpkg`` has the current flag
    contract and names its road label base."""
    layers = {name for name, _ in pyogrio.list_layers(gpkg)}
    if DETECTOR_RUNS_LAYER not in layers or FLAGS_LAYER not in layers:
        raise ZoneSchemaOutdated(gpkg)
    if list(pyogrio.read_info(gpkg, layer=FLAGS_LAYER)["fields"]) != list(FLAG_FIELDS):
        raise ZoneSchemaOutdated(gpkg)
    if package_label_base(gpkg) not in LABEL_BASES:
        raise ZoneSchemaOutdated(gpkg)


def find_packaged_zones(zones_dir) -> dict:
    """zone key -> zone GeoPackage, for every zone package at any depth under
    ``zones_dir``.

    A zone folder ``<zone>/`` holds one version per road label base,
    ``<zone>/<label_base>/<zone>.gpkg``, keyed ``<zone key>/<label_base>``. A
    package from before the road label base choice holds ``<zone>/<zone>.gpkg``,
    keyed ``<zone key>``. The zone key is the zone folder's path relative to
    ``zones_dir``, so the three copies of a shared zone (``A/Shared/<zone>``,
    ``B/Shared/<zone>``, ...) never collide. A ``zones_dir`` that is itself a
    zone folder is keyed by its name, and one that is a version folder by
    ``<zone>/<label_base>``."""
    root = Path(zones_dir)
    if root.name in LABEL_BASES and (root / f"{root.parent.name}.gpkg").is_file():
        return {f"{root.parent.name}/{root.name}": root / f"{root.parent.name}.gpkg"}
    found = {}
    for gpkg in sorted(root.rglob("*.gpkg")):
        if gpkg.stem == gpkg.parent.name:
            folder, label_base = gpkg.parent, None
        elif gpkg.parent.name in LABEL_BASES and gpkg.stem == gpkg.parent.parent.name:
            folder, label_base = gpkg.parent.parent, gpkg.parent.name
        else:
            continue  # the reference layer, backups and temporary files
        key = folder.relative_to(root).as_posix()
        key = root.name if key == "." else key
        found[key if label_base is None else f"{key}/{label_base}"] = gpkg
    return found


def load_zone(gpkg) -> Zone:
    """The zone as detectors see it: the frozen ``raw_labels`` snapshot the
    packager wrote, never the ``labels`` annotators edit, and its road label base. So
    a correction never changes what a re-run finds."""
    raw = pyogrio.read_dataframe(gpkg, layer=RAW_LABELS_LAYER, fid_as_index=True)
    tiles = pyogrio.read_dataframe(gpkg, layer=TILES_LAYER)
    roads = raw[~raw.geometry.is_empty & raw.geometry.notna()]
    roads = roads.explode(index_parts=False)
    # Real zones store LineString Z; flags are 2D locations.
    roads = roads.set_geometry(shapely.force_2d(roads.geometry.values), crs=roads.crs)

    kept_area = shapely.union_all(tiles.geometry[tiles["status"] == "kept"].to_numpy())
    # Tile positions cover the whole zone, partial edge tiles included.
    boundary = shapely.box(*tiles.total_bounds).boundary
    label_base = package_label_base(gpkg)
    assert label_base is not None, "check_schema refuses a package with no road label base"
    return Zone(roads=roads, kept_area=kept_area, boundary=boundary, label_base=label_base)


def reference_path(gpkg) -> Path:
    """The reference roads GeoPackage next to the zone GeoPackage ``gpkg``."""
    gpkg = Path(gpkg)
    return gpkg.with_name(f"{gpkg.stem}_reference.gpkg")


def length_ratio(gpkg, zone: Zone) -> float | None:
    """The zone's reference road length over its road label base road length, both
    clipped to the zone. None when the version has no reference layer next to
    it or no road label base roads. A low ratio means the reference is too sparse to
    trust its flags."""
    reference = reference_path(gpkg)
    label_base_length = float(zone.roads.length.sum())
    if not reference.is_file() or not label_base_length:
        return None
    roads = pyogrio.read_dataframe(reference, layer=REFERENCE_LAYER, columns=[])
    return float(roads.length.sum()) / label_base_length


@dataclass(frozen=True)
class DetectorRun:
    """What one ``detect_zone`` run found."""

    counts: Counter  # flag type -> number of flags found
    flag_keys: frozenset[str]  # the key of every flag found
    label_base: str
    # Reference road length over road label base road length (see ``length_ratio``).
    length_ratio: float | None = None


def detect_zone(gpkg, config: DetectorConfig) -> DetectorRun:
    """Run the enabled detectors on one zone GeoPackage and return what they
    found. Refuses a zone open in QGIS (``ZoneIsOpen``) or packaged before the
    current flag contract (``ZoneSchemaOutdated``)."""
    gpkg = Path(gpkg)
    if is_open_elsewhere(gpkg):
        raise ZoneIsOpen(gpkg)
    check_schema(gpkg)
    zone = load_zone(gpkg)
    names = [name for name in DETECTORS if getattr(config, name).enabled]
    found = [DETECTORS[name](zone, config).assign(detector=name) for name in names]
    if found:
        everything = pd.concat(found, ignore_index=True)
        flags = _as_flag_rows(everything, zone.roads.crs)
        proposals = [
            ProposedRoad(p, s if isinstance(s, str) else None)
            if isinstance(p, shapely.Geometry)
            else None
            for p, s in zip(
                _column(everything, "proposal"),
                _column(everything, "proposal_data_source"),
            )
        ]
        _merge_flags(gpkg, flags, proposals, names, zone.label_base)
    _record_run(gpkg, config)
    return DetectorRun(
        counts=Counter(t for flags in found for t in flags["type"]),
        flag_keys=frozenset(k for flags in found for k in flags["flag_key"]),
        label_base=zone.label_base,
        length_ratio=length_ratio(gpkg, zone),
    )


def _column(found: pd.DataFrame, name) -> list:
    return list(found[name]) if name in found else [None] * len(found)


def _as_flag_rows(found: pd.DataFrame, crs) -> gpd.GeoDataFrame:
    rows = pd.DataFrame(
        {
            name: found[name]
            if name in found
            else pd.Series([None] * len(found), dtype=dtype)
            for name, dtype in FLAG_FIELDS.items()
        }
    ).astype(FLAG_FIELDS)
    rows["reviewed"] = False
    return gpd.GeoDataFrame(
        rows, geometry=gpd.GeoSeries(found.geometry.values, crs=crs)
    )


def _merge_flags(
    gpkg, found: gpd.GeoDataFrame, proposals: list[ProposedRoad | None], detectors, label_base
):
    """Merge this run's ``found`` flags into the flags layer, matching by ``flag_key``.

    ``proposals`` holds each found flag's proposed road, or None.

    Only untouched detector output from ``detectors`` is replaceable: a flag
    not reviewed that no one acted on or saved, whose ``proposed`` row, if it
    has one, no one saved either. A replaceable flag found again with the
    same proposal stays as it is, fid included; any other replaceable flag is
    deleted with its ``proposed`` row. A found flag whose key no remaining
    flag has is appended not reviewed, after its proposal is written to
    labels. Every other flag, reviewed, acted on or saved by someone, is
    never touched.
    """
    existing = pyogrio.read_dataframe(
        gpkg, layer=FLAGS_LAYER, read_geometry=False, fid_as_index=True
    )
    stored_proposals = _read_proposals(gpkg, existing["proposal_fid"])
    proposal_untouched = existing["proposal_fid"].isna() | existing[
        "proposal_fid"
    ].isin(stored_proposals.index)
    replaceable = (
        existing["detector"].isin(detectors)
        & is_pending_detector_output(existing)
        & proposal_untouched
    )
    stored_keys, found_keys = existing["flag_key"], found["flag_key"]
    # A replaceable flag also goes when a kept flag already has its key.
    taken = stored_keys.isin(stored_keys[~replaceable])
    repeat = stored_keys.where(replaceable).duplicated() & replaceable
    # Of found flags sharing a key, only the first is ever written.
    found_proposal = {}
    for key, proposal in zip(found_keys, proposals):
        found_proposal.setdefault(key, proposal)
    changed = pd.Series(
        [
            key in found_proposal
            and not _same_proposal(stored_proposals.get(fid), found_proposal[key])
            for key, fid in zip(stored_keys, existing["proposal_fid"])
        ],
        index=existing.index,
        dtype=bool,
    )
    stale = replaceable & (~stored_keys.isin(found_keys) | taken | repeat | changed)
    with closing(sqlite3.connect(gpkg)) as con, con:
        con.executemany(
            f'DELETE FROM "{FLAGS_LAYER}" WHERE fid = ?',
            [(int(fid),) for fid in existing.index[stale]],
        )
        con.executemany(
            f'DELETE FROM "{LABELS_LAYER}" WHERE fid = ? '
            "AND status = 'proposed' AND annotator IS NULL",
            [(int(fid),) for fid in existing.loc[stale, "proposal_fid"].dropna()],
        )
    is_new = ~found_keys.isin(stored_keys[~stale]) & ~found_keys.duplicated()
    new = found[is_new].copy()
    if not len(new):
        return
    new_proposals = [p for p, n in zip(proposals, is_new) if n]
    with_proposal = [p is not None for p in new_proposals]
    last = _last_label_fid(gpkg)
    try:
        fids = _write_proposals(
            gpkg, [p for p in new_proposals if p is not None], found.crs, after=last, label_base=label_base
        )
        new.loc[with_proposal, "proposal_fid"] = fids
        pyogrio.write_dataframe(new, gpkg, layer=FLAGS_LAYER, append=True)
    except Exception:
        # Every labels row after ``last`` is one this run wrote.
        with closing(sqlite3.connect(gpkg)) as con, con:
            con.execute(f'DELETE FROM "{LABELS_LAYER}" WHERE fid > ?', (last,))
        raise


def _read_proposals(gpkg, proposal_fids) -> gpd.GeoSeries:
    """The 2D geometry of each ``proposed`` label row no one saved, by fid,
    among ``proposal_fids``. A fid whose row is gone is left out."""
    fids = sorted({int(f) for f in proposal_fids.dropna()})
    if not fids:
        return gpd.GeoSeries([], dtype=object)
    with closing(sqlite3.connect(gpkg)) as con:
        untouched = [
            fid
            for (fid,) in con.execute(
                f"SELECT fid FROM \"{LABELS_LAYER}\" WHERE status = 'proposed' "
                f"AND annotator IS NULL AND fid IN ({', '.join('?' * len(fids))})",
                fids,
            )
        ]
    if not untouched:
        return gpd.GeoSeries([], dtype=object)
    rows = pyogrio.read_dataframe(
        gpkg, layer=LABELS_LAYER, fids=untouched, columns=[], fid_as_index=True
    )
    return gpd.GeoSeries(shapely.force_2d(rows.geometry.values), index=rows.index)


def _same_proposal(stored, found: ProposedRoad | None) -> bool:
    if stored is None or found is None:
        return stored is None and found is None
    return bool(shapely.equals_exact(stored, found.geometry, tolerance=0))


def _last_label_fid(gpkg) -> int:
    with closing(sqlite3.connect(gpkg)) as con:
        (last,) = con.execute(
            f'SELECT coalesce(max(fid), 0) FROM "{LABELS_LAYER}"'
        ).fetchone()
    return int(last)


def _write_proposals(gpkg, proposals: list[ProposedRoad], crs, after, label_base) -> list[int]:
    """Append ``proposals`` to labels as ``proposed`` rows and return their
    fids, in order. ``after`` is the largest labels fid before the write.

    A proposal takes the ``label_base``'s medium added-road class: a detector
    can't tell a road's category, and the category pass corrects it. It has no ``raw_id``, ``reason`` or ``annotator``: a proposal
    takes its reason when it is accepted. Its ``data_source`` names where its
    geometry came from, if not from the labels.
    """
    if not proposals:
        return []
    road_class, scale, buffer = added_road_class(label_base, "medium")
    values = {
        "status": ["proposed"] * len(proposals),
        "road_class": [road_class] * len(proposals),
        "scale_class": [scale] * len(proposals),
        "buffer": [buffer] * len(proposals),
        "data_source": [p.data_source for p in proposals],
    }
    fields = pyogrio.read_info(gpkg, layer=LABELS_LAYER)["fields"]
    rows = gpd.GeoDataFrame(
        {f: values[f] for f in fields if f in values},
        geometry=gpd.GeoSeries([p.geometry for p in proposals], crs=crs),
    )
    pyogrio.write_dataframe(rows, gpkg, layer=LABELS_LAYER, append=True)
    # GeoPackage fids only grow, so the new rows are the ones after ``after``.
    with closing(sqlite3.connect(gpkg)) as con:
        fids = [
            fid
            for (fid,) in con.execute(
                f'SELECT fid FROM "{LABELS_LAYER}" WHERE fid > ? ORDER BY fid', (after,)
            )
        ]
    if len(fids) != len(proposals):
        raise RuntimeError(
            f"{gpkg}: wrote {len(proposals)} proposals but found {len(fids)} new "
            "labels rows"
        )
    return fids


def _record_run(gpkg, config: DetectorConfig):
    run = pd.DataFrame(
        {
            "run_at": [datetime.now(UTC).isoformat(timespec="seconds")],
            "config": [json.dumps(config.as_dict(), sort_keys=True)],
        }
    )
    pyogrio.write_dataframe(run, gpkg, layer=DETECTOR_RUNS_LAYER, append=True)
