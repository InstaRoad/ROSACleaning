"""End-to-end tests of the ``migrate-zones`` command on the synthetic zones.

Each test builds annotator B's zones with ``build-zones``, turns the train
zone's CDNGI version into an old flat package, ``<zone>/<zone>.gpkg`` from
before the road label base choice, that holds cleaning work, and migrates it into a
fresh ``--out``. B owns the train zone and has a copy of the shared test zone.
The tests read what the command leaves in ``--out`` and what it prints.
"""

import hashlib
import json
import shutil
import sqlite3
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

import pandas as pd
import pyogrio
import pytest
import shapely
import shapely.affinity
import shapely.ops
import yaml
from shapely.geometry import LineString
from typer.testing import CliRunner

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.detect import detect_zone
from sentinel2data.cleaning.detectors import DetectorConfig
from sentinel2data.cleaning.review import apply_fix, reject, undo_fix
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import (
    TEST_ZONE,
    TRAIN_ZONE,
    VAL_ZONE,
    write_cdngi_full,
    write_overture,
)
from tests.sentinel2data.test_build_zones import (
    buildings_of,
    synthetic_allocation,
    synthetic_buildings,
    version_gpkg,
    zone_dir,
)
from tests.sentinel2data.test_detect import base_config
from tests.sentinel2data.test_detect_reference import label_copies
from tests.sentinel2data.zone_expectations import MAP_THEMES

ANNOTATOR = "B"
TRAIN_DIR = Path("B", "Train", TRAIN_ZONE)
SHARED_DIR = Path("B", "Shared", TEST_ZONE)

# A road an annotator drew, with no raw_id.
DRAWN_ROAD = LineString([(370_300, 6_249_300), (370_400, 6_249_300)])


def gpkg_in(folder: Path) -> Path:
    """An old flat package's zone GeoPackage."""
    return folder / f"{folder.name}.gpkg"


def gpkg_path_of(packaged) -> Path:
    """The packaged train zone's CDNGI version."""
    return version_gpkg(zone_dir(packaged, TRAIN_ZONE), "cdngi")


def new_gpkg(folder: Path, label_base="cdngi") -> Path:
    """A migrated zone folder's ``label_base`` version."""
    return version_gpkg(folder, label_base)


def make_flat(zone_folder: Path, gpkg: Path) -> Path:
    """Write ``zone_folder``'s CDNGI version to ``gpkg`` as a package from
    before the road label base choice (see ``drop_label_base``)."""
    gpkg.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(version_gpkg(zone_folder, "cdngi"), gpkg)
    return drop_label_base(gpkg)


def to_v3_tiles(gpkg: Path) -> Path:
    """Turn a version 4 package's tiles and chips back into version 3: drop the
    ``chips`` layer and put ``reviewed``, ``note`` and ``annotator`` back on
    ``tiles``."""
    with connect(gpkg) as con, con:
        con.execute('DROP TABLE IF EXISTS "chips"')
        con.execute('DROP TABLE IF EXISTS "rtree_chips_geom"')
        for table in ("gpkg_contents", "gpkg_geometry_columns", "gpkg_ogr_contents", "gpkg_extensions"):
            if con.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone():
                con.execute(f"DELETE FROM {table} WHERE table_name = 'chips'")
        con.execute("ALTER TABLE tiles ADD COLUMN reviewed INTEGER DEFAULT 0")
        con.execute("ALTER TABLE tiles ADD COLUMN note TEXT")
        con.execute("ALTER TABLE tiles ADD COLUMN annotator TEXT")
    return gpkg


def drop_label_base(gpkg: Path) -> Path:
    """Turn a CDNGI version into a package from before the road label base choice: no
    road label base in package_metadata, no added_road_classes table, version 3
    tiles, and flags with a ``decision`` (see ``to_decisions``)."""
    to_decisions(gpkg)
    to_v3_tiles(gpkg)
    with connect(gpkg) as con, con:
        con.execute("ALTER TABLE package_metadata DROP COLUMN label_base")
        con.execute('DROP TABLE "added_road_classes"')
        for table in ("gpkg_contents", "gpkg_ogr_contents"):
            con.execute(f"DELETE FROM {table} WHERE table_name = 'added_road_classes'")
    set_version(gpkg, 3)
    return gpkg


def to_decisions(gpkg: Path) -> Path:
    """Give the flags version 3's ``decision`` in place of ``reviewed``, as
    the version 3 review core left them: ``not_defect`` on a rejected
    proposal, ``real`` on any other reviewed flag, else ``pending``."""
    with connect(gpkg) as con, con:
        con.execute("ALTER TABLE flags ADD COLUMN decision TEXT")
        con.execute("UPDATE flags SET decision = CASE WHEN reviewed THEN 'real' ELSE 'pending' END")
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'proposal_rows'").fetchone():
            con.execute(
                "UPDATE flags SET decision = 'not_defect' "
                "WHERE fid IN (SELECT flag_fid FROM proposal_rows WHERE removed = 1)"
            )
        con.execute("ALTER TABLE flags DROP COLUMN reviewed")
    return gpkg


def connect(gpkg):
    con = sqlite3.connect(gpkg)
    gpkg_geometry.register_rtree_functions(con)
    return closing(con)


def make_v1(gpkg):
    """Turn a fresh package into package version 1: ``defect`` where v2 has
    ``reason``, and neither the version table nor the reason table."""
    with connect(gpkg) as con, con:
        con.execute('ALTER TABLE labels RENAME COLUMN reason TO defect')
        for table in ("package_metadata", "label_reasons"):
            con.execute(f'DROP TABLE "{table}"')
            con.execute("DELETE FROM gpkg_contents WHERE table_name = ?", (table,))
            con.execute("DELETE FROM gpkg_ogr_contents WHERE table_name = ?", (table,))



def insert_label(con, **values) -> int:
    """Insert a labels row; ``geometry`` is a shapely line. Returns its fid."""
    geometry = values.pop("geometry")
    (srs,) = con.execute("SELECT srs_id FROM gpkg_geometry_columns WHERE table_name = 'labels'").fetchone()
    values["geom"] = gpkg_geometry.encode(geometry, srs)
    names = ", ".join(f'"{n}"' for n in values)
    cur = con.execute(f'INSERT INTO labels ({names}) VALUES ({", ".join("?" * len(values))})', list(values.values()))
    return int(cur.lastrowid)


def set_label(con, fid, **values):
    if "geometry" in values:
        (blob,) = con.execute("SELECT geom FROM labels WHERE fid = ?", (fid,)).fetchone()
        values["geom"] = gpkg_geometry.reencode(blob, values.pop("geometry"))
    assignments = ", ".join(f'"{n}" = ?' for n in values)
    con.execute(f"UPDATE labels SET {assignments} WHERE fid = ?", [*values.values(), fid])


def label_geometry(con, fid):
    (blob,) = con.execute("SELECT geom FROM labels WHERE fid = ?", (fid,)).fetchone()
    return gpkg_geometry.decode(blob)


def add_flag(con, **values):
    (srs,) = con.execute("SELECT srs_id FROM gpkg_geometry_columns WHERE table_name = 'flags'").fetchone()
    values["geom"] = gpkg_geometry.encode(shapely.Point(370_300, 6_249_300), srs)
    names = ", ".join(f'"{n}"' for n in values)
    con.execute(f'INSERT INTO flags ({names}) VALUES ({", ".join("?" * len(values))})', list(values.values()))


def clean_v1(gpkg) -> dict:
    """Cleaning work in a v1 package, as QGIS and the v1 review core left it.
    Returns the fids of the edited rows by what was done to them."""
    make_v1(gpkg)
    with connect(gpkg) as con, con:
        set_label(con, 1, status="deleted", defect="phantom", annotator="ann")
        set_label(con, 2, status="modified", annotator="ann",
                  geometry=shapely.affinity.translate(label_geometry(con, 2), xoff=5.0))
        # A split: QGIS keeps the fid on one piece and copies every field,
        # raw_id included, to the other.
        line = LineString(shapely.get_coordinates(label_geometry(con, 3)))
        first = shapely.ops.substring(line, 0, line.length / 2)
        second = shapely.ops.substring(line, line.length / 2, line.length)
        fields = ["raw_id", "data_source", "road_class", "scale_class", "buffer", "surface"]
        values = con.execute(f'SELECT {", ".join(fields)} FROM labels WHERE fid = 3').fetchone()
        row = dict(zip(fields, values))
        set_label(con, 3, status="deleted", defect="stub", annotator="ann", geometry=first)
        split = insert_label(con, **row, status="kept", annotator="ann", geometry=second)
        added = insert_label(con, status="added", defect="missing", annotator="ann",
                             road_class="Street", scale_class=1, buffer=4.0, geometry=DRAWN_ROAD)
        proposal = insert_label(con, status="proposed", road_class="Other Road", buffer=5.0,
                                geometry=LineString([(370_500, 6_249_500), (370_520, 6_249_500)]))
        add_flag(con, flag_key="gap:gap:1@370300,6249300", type="gap", detector="gap", source="labels",
                 raw_ids="1", proposal_fid=proposal, decision="pending")
        add_flag(con, flag_key="overture:phantom?:1@370300,6249300", type="phantom?", detector="overture",
                 source="overture", raw_ids="1", decision="real", annotator="ann")
        con.execute("UPDATE tiles SET reviewed = 1, note = 'checked', annotator = 'ann' WHERE fid = 1")
        # A row deleted before the migration, as an earlier detect run or QGIS
        # deletes one: its fid is gone from the table but was used.
        gone = insert_label(con, status="proposed", road_class="Other Road", buffer=5.0, geometry=DRAWN_ROAD)
        con.execute("DELETE FROM labels WHERE fid = ?", (gone,))
    return {"split": split, "added": added, "proposal": proposal, "gone": gone}


def write_migrate_config(path, zone) -> Path:
    """The detectors with the reference-source ones off, and ``zone``'s dense
    layers as the full ones the all-classes reference roads come from."""
    config = base_config()
    config["reference"]["cdngi"]["path"] = str(zone.roads_path)
    config["reference"]["overture"]["path"] = str(zone.overture_path)
    path = Path(path)
    path.write_text(yaml.safe_dump(config))
    return path


@pytest.fixture
def detector_config(shared_synthetic_zone, tmp_path):
    return write_migrate_config(tmp_path / "detectors.yaml", shared_synthetic_zone)


def build_args(zone, baseline, detector_config):
    return [
        "--roads", str(zone.roads_path),
        "--overture", str(zone.overture_path),
        "--imagery-dir", str(zone.imagery_dir),
        "--dataset-dir", str(baseline),
        "--allocation", str(synthetic_allocation()),
        "--detector-config", str(detector_config),
        "--buildings", str(synthetic_buildings()),
    ]


def run_migrate(
    zone, baseline, detector_config, old, out, *extra, expect_ok=True, annotator=ANNOTATOR
):
    result = CliRunner().invoke(
        app,
        ["migrate-zones", "--annotator", annotator, "--old", str(old), "--out", str(out),
         *build_args(zone, baseline, detector_config), *extra],
    )
    if expect_ok:
        assert result.exit_code == 0, result.output + repr(result.exception)
    return result


@pytest.fixture
def flat_old(packaged, tmp_path) -> tuple[Path, dict]:
    """An old folder in today's flat layout, ``<old>/<zone>/<zone>.gpkg``,
    holding B's train zone as a v1 package with cleaning work, and no copy
    of the shared test zone."""
    old = tmp_path / "old"
    make_flat(zone_dir(packaged, TRAIN_ZONE), gpkg_in(old / TRAIN_ZONE))
    return old, clean_v1(gpkg_in(old / TRAIN_ZONE))


def read_labels(gpkg):
    return pyogrio.read_dataframe(gpkg, layer="labels", fid_as_index=True)


def test_a_v1_package_comes_out_as_v5_with_the_same_rows_fids_and_translated_reasons(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, fids = flat_old
    before = read_labels(gpkg_in(old / TRAIN_ZONE))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    gpkg = new_gpkg(out / TRAIN_DIR)
    version = pyogrio.read_dataframe(gpkg, layer="package_metadata")
    assert version["package_version"].tolist() == [5]
    after = read_labels(gpkg)
    carried = after.loc[after.index <= fids["proposal"]]
    # Every old row but the unsaved proposal, with its fid, raw_id and status.
    assert sorted(carried.index) == sorted(set(before.index) - {fids["proposal"]})
    kept_before = before.drop(index=fids["proposal"])
    assert carried["status"].to_dict() == kept_before["status"].to_dict()
    assert carried["raw_id"].fillna(-1).to_dict() == kept_before["raw_id"].fillna(-1).to_dict()
    assert carried["reason"].dropna().to_dict() == {
        1: "missing_reference_road", 3: "stub", fids["added"]: "additional_reference_road",
    }
    for fid in carried.index:
        assert carried.geometry[fid].equals_exact(kept_before.geometry[fid], 0), fid
    # detect ran: its proposals come after every fid the old package used,
    # the dropped proposal and the deleted row included.
    proposed = after.index[after["status"] == "proposed"]
    assert len(proposed) and min(proposed) > fids["gone"]

    tiles = pyogrio.read_dataframe(gpkg, layer="tiles", fid_as_index=True)
    assert not ({"reviewed", "note", "annotator"} & set(tiles.columns))
    chips = pyogrio.read_dataframe(gpkg, layer="chips", fid_as_index=True)
    tile1_chips = chips[chips["tile_fid"] == 1]
    assert len(tile1_chips) == 16
    assert bool(tile1_chips["reviewed"].all()) and set(tile1_chips["annotator"]) == {"ann"}
    other_chips = chips[chips["tile_fid"] != 1]
    assert len(other_chips) == 16
    assert not other_chips["reviewed"].astype(bool).any() and other_chips["annotator"].isna().all()
    assert f"translated reviewed tile {tiles.at[1, 'tile_id']} -> 16 reviewed chips" in result.output

    flags = pyogrio.read_dataframe(gpkg, layer="flags", read_geometry=False)
    assert not flags["reviewed"].any() and flags["annotator"].isna().all()
    assert "phantom?" not in set(flags["type"])

    # The summary: one entry per raw_id, the split with its piece statuses,
    # the translations, and the dropped reviewed flag.
    assert "split 1" in result.output and "raw_id 3: deleted, kept" in result.output
    assert "added 1" in result.output and "deleted 1" in result.output and "modified 1" in result.output
    # v1 -> v2, then v2 -> v3, then v3 -> v4 (v4 -> v5 renames nothing).
    assert "defect phantom -> reason missing_overture_road (1 row)" in result.output
    assert "flag type phantom? -> missing_overture_road" in result.output
    assert "reason missing_overture_road -> missing_reference_road (1 row: fid 1)" in result.output
    assert (
        f"reason additional_overture_road -> additional_reference_road (1 row: fid {fids['added']})" in result.output
    )
    assert "flag type missing_overture_road -> missing_reference_road (1 flag, keys rewritten: fid" in result.output
    assert "dropped" in result.output and "missing_reference_road" in result.output.split("dropped")[1]
    # The shared zone had no old copy, so it is a fresh build.
    assert new_gpkg(out / SHARED_DIR).is_file()
    assert "fresh build" in result.output


def move_raw(gpkg, raw_id):
    with connect(gpkg) as con, con:
        (blob,) = con.execute("SELECT geom FROM raw_labels WHERE raw_id = ?", (raw_id,)).fetchone()
        moved = shapely.affinity.translate(gpkg_geometry.decode(blob), yoff=0.001)
        con.execute("UPDATE raw_labels SET geom = ? WHERE raw_id = ?", (gpkg_geometry.reencode(blob, moved), raw_id))


def set_version(gpkg, version):
    with connect(gpkg) as con, con:
        con.execute("UPDATE package_metadata SET package_version = ?", (version,))


def to_v4(folder: Path) -> Path:
    """Turn the zone folder ``folder``, as built now, into a v4 package: each
    version stamped 4, its chips numbered 1..16 within their tile, its
    reference file holding only ``reference_roads``, its
    ``reference_copies`` log, if any, with no ``reference_layer``, no
    ``reclassified`` reason, no ``category_pass`` table, and its added-road
    classes listed medium, large, small. The folder has no buildings file."""
    (folder / f"{folder.name}_buildings.gpkg").unlink()
    for label_base in ("cdngi", "overture"):
        gpkg = new_gpkg(folder, label_base)
        set_version(gpkg, 4)
        number_chips_within_tiles(gpkg)
        with connect(gpkg) as con, con:
            if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'reference_copies'").fetchone():
                con.execute("ALTER TABLE reference_copies DROP COLUMN reference_layer")
            con.execute("DELETE FROM label_reasons WHERE reason = 'reclassified'")
            con.execute('DROP TABLE "category_pass"')
            for table in ("gpkg_contents", "gpkg_ogr_contents"):
                con.execute(f"DELETE FROM {table} WHERE table_name = 'category_pass'")
            con.execute("DELETE FROM added_road_classes")
            con.executemany(
                "INSERT INTO added_road_classes (road_class, scale_class, buffer) VALUES (?, ?, ?)",
                V4_ADDED_ROAD_CLASSES[label_base],
            )
        reference = gpkg.with_name(f"{gpkg.stem}_reference.gpkg")
        roads = pyogrio.read_dataframe(reference, layer="reference_roads")
        reference.unlink()
        pyogrio.write_dataframe(roads, reference, layer="reference_roads", driver="GPKG")
    return folder


# A v4 package's added-road classes, the medium default first.
V4_ADDED_ROAD_CLASSES = {
    "cdngi": [("Other Road", "medium", 5.0), ("Main Road", "large", 8.0), ("Street", "small", 4.0)],
    "overture": [("unclassified", "medium", 5.0), ("primary", "large", 8.0), ("residential", "small", 4.0)],
}


def number_chips_within_tiles(gpkg):
    """Give ``gpkg``'s chips their v4 fields: ``chip`` numbered 1..16 from the
    tile's north-west corner, row by row, and no ``grid_row`` or ``grid_col``.
    Fids are kept: a fresh layer numbers its rows in the order written."""
    chips = pyogrio.read_dataframe(gpkg, layer="chips", fid_as_index=True)
    tiles = pyogrio.read_dataframe(gpkg, layer="tiles", read_geometry=False, fid_as_index=True)
    assert list(chips.index) == list(range(1, len(chips) + 1))
    tile = tiles.loc[chips["tile_fid"]]
    chip_row = chips["grid_row"].to_numpy() - tile["row"].to_numpy() * 4
    chip_col = chips["grid_col"].to_numpy() - tile["col"].to_numpy() * 4
    chips["chip"] = pd.array(chip_row * 4 + chip_col + 1, dtype="int64")
    chips = chips.drop(columns=["grid_row", "grid_col"])
    pyogrio.write_dataframe(chips, gpkg, layer="chips", driver="GPKG")


def set_defect(gpkg, fid, defect):
    with connect(gpkg) as con, con:
        set_label(con, fid, status="modified", defect=defect, annotator="ann")


RAW_MISMATCH = "raw_labels differ from the rebuild for raw_id 5"
UNMAPPED = "label fid 4: defect 'temporal' has no v2 reason"


def both(gpkg):
    move_raw(gpkg, 5)
    set_defect(gpkg, 4, "temporal")


REFUSALS = {
    "raw mismatch": (lambda gpkg: move_raw(gpkg, 5), [RAW_MISMATCH]),
    "unmapped defect": (lambda gpkg: set_defect(gpkg, 4, "temporal"), [UNMAPPED]),
    "both, each named": (both, [UNMAPPED, RAW_MISMATCH]),
}


@pytest.mark.parametrize("case", REFUSALS)
def test_a_v1_package_with_a_problem_is_refused_and_not_written(
    case, shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    edit, messages = REFUSALS[case]
    edit(gpkg_in(old / TRAIN_ZONE))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, expect_ok=False)

    assert result.exit_code == 1
    for message in messages:
        assert f"Refused {TRAIN_DIR.as_posix()}: cdngi: {message}" in result.output
    assert_only_shared_zone_written(out)


def assert_only_shared_zone_written(out):
    """The train zone was refused, and the shared zone written all the same."""
    assert not (out / TRAIN_DIR).exists()
    assert new_gpkg(out / SHARED_DIR).is_file()


@pytest.fixture
def layout_old(packaged, tmp_path) -> Path:
    """An old folder in the annotator layout: every annotator's copies as v2
    flat packages."""
    old = tmp_path / "old"
    for label_base_file in packaged.rglob("label_base"):
        folder = label_base_file.parent
        set_version(make_flat(folder, gpkg_in(old / folder.relative_to(packaged))), 2)
    return old


def test_a_package_newer_than_the_code_is_refused_and_not_written(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    set_version(gpkg_in(layout_old / SHARED_DIR), 6)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, expect_ok=False)

    assert result.exit_code == 1
    assert f"Refused {SHARED_DIR.as_posix()}:" in result.output
    assert "package version 6, newer than this code's 5" in result.output
    assert not (out / SHARED_DIR).exists()
    assert new_gpkg(out / TRAIN_DIR).is_file()


def test_in_the_annotator_layout_each_zone_comes_from_the_annotators_own_copy(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    # Only B's copy of the shared zone holds a reviewed tile.
    for annotator, note in (("A", "a's"), ("B", "b's"), ("C", "c's")):
        with connect(gpkg_in(layout_old / annotator / "Shared" / TEST_ZONE)) as con, con:
            con.execute("UPDATE tiles SET reviewed = 1, note = ?, annotator = ? WHERE fid = 1", (note, annotator))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out)

    chips = pyogrio.read_dataframe(new_gpkg(out / SHARED_DIR), layer="chips", fid_as_index=True)
    tile1_chips = chips[chips["tile_fid"] == 1]
    assert len(tile1_chips) == 16 and bool(tile1_chips["reviewed"].all())
    assert set(tile1_chips["annotator"]) == {"B"}
    assert "migrated from package version 2" in result.output
    assert sorted(p.relative_to(out).as_posix() for p in out.glob("*/*/*")) == [
        SHARED_DIR.as_posix(), TRAIN_DIR.as_posix(),
    ]


def summary(written, skipped, refused) -> str:
    return f"Written {written}, skipped {skipped} (already in --out), refused {refused}."


def tree_digest(root) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


def table(gpkg, layer):
    rows = pyogrio.read_dataframe(gpkg, layer=layer, fid_as_index=True)
    return rows.to_wkb() if hasattr(rows, "to_wkb") else rows


def test_old_is_unchanged_and_a_rerun_into_a_fresh_out_gives_the_same_result(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    before = tree_digest(old)

    run_migrate(shared_synthetic_zone, baseline, detector_config, old, tmp_path / "first")
    run_migrate(shared_synthetic_zone, baseline, detector_config, old, tmp_path / "second")

    assert tree_digest(old) == before
    for folder in (TRAIN_DIR, SHARED_DIR):
        first, second = new_gpkg(tmp_path / "first" / folder), new_gpkg(tmp_path / "second" / folder)
        for layer in ("raw_labels", "labels", "tiles", "chips", "flags", "package_metadata"):
            assert table(first, layer).equals(table(second, layer)), (folder, layer)


def test_without_resume_a_run_into_an_out_with_the_annotators_zones_stops_before_any_work(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    out = tmp_path / "out"
    run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)
    before = tree_digest(out)

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, expect_ok=False)

    assert result.exit_code == 2
    message = " ".join(result.output.split())
    assert f"already holds 2 of {ANNOTATOR}'s zones" in message
    assert "pass --resume" in message and "fresh --out" in message
    assert "Refused" not in result.output
    assert tree_digest(out) == before


def test_a_half_copied_zone_left_by_an_interrupted_run_is_deleted_and_migrated_again(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    out = tmp_path / "out"
    leftover = out / TRAIN_DIR.parent / f".{TRAIN_DIR.name}.migrating"
    leftover.mkdir(parents=True)
    (leftover / "half.gpkg").write_bytes(b"partial")
    # Only folders are leftovers; a file with that name is not the command's.
    not_a_leftover = out / TRAIN_DIR.parent / ".notes.migrating"
    not_a_leftover.write_text("mine")

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    assert f"Deleted {leftover}, left by an interrupted run; its zone is migrated again" in result.output.splitlines()
    assert not leftover.exists()
    assert new_gpkg(out / TRAIN_DIR).is_file() and not (out / TRAIN_DIR / "half.gpkg").exists()
    assert summary(2, 0, 0) in result.output.splitlines()
    assert not_a_leftover.read_text() == "mine"


def test_each_zone_is_written_before_the_next_starts_and_the_summary_lists_what_to_fix(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    # The shared zone is migrated first and passes; the train zone is refused.
    set_version(gpkg_in(layout_old / TRAIN_DIR), 6)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, expect_ok=False)

    assert result.exit_code == 1
    lines = result.output.splitlines()
    wrote = lines.index(f"Wrote {out / SHARED_DIR}")
    assert lines.index(f"{SHARED_DIR.as_posix()}:") < wrote < lines.index(f"{TRAIN_DIR.as_posix()}:")
    assert summary(1, 0, 1) in lines
    heading = lines.index("Refused zones, fix these in --old then rerun with --resume:")
    assert lines[heading + 1] == f"  {TRAIN_DIR.as_posix()}:"
    assert lines[heading + 2].startswith("    - ") and "newer than this code's 5" in lines[heading + 2]
    assert not (out / TRAIN_DIR).exists()
    # The refusals and the summary go to stderr; the zone reports and writes to stdout.
    stderr, stdout = result.stderr.splitlines(), result.stdout.splitlines()
    for line in (summary(1, 0, 1), lines[heading], lines[heading + 1], lines[heading + 2]):
        assert line in stderr and line not in stdout
    refusal = next(line for line in lines if line.startswith(f"Refused {TRAIN_DIR.as_posix()}: "))
    assert refusal in stderr and refusal not in stdout
    assert f"Wrote {out / SHARED_DIR}" in stdout


def test_after_fixing_a_refused_zone_a_resume_run_writes_it_and_leaves_the_written_one_alone(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    set_version(gpkg_in(layout_old / TRAIN_DIR), 6)
    out = tmp_path / "out"
    run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, expect_ok=False)
    shared_before = tree_digest(out / SHARED_DIR)

    set_version(gpkg_in(layout_old / TRAIN_DIR), 2)
    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, "--resume")

    lines = result.output.splitlines()
    assert summary(1, 1, 0) in lines
    assert f"{SHARED_DIR.as_posix()}:" not in lines
    assert tree_digest(out / SHARED_DIR) == shared_before
    assert new_gpkg(out / TRAIN_DIR).is_file()


def test_a_written_zone_whose_folder_is_deleted_is_migrated_again_by_a_resume_run(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    out = tmp_path / "out"
    run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)
    shutil.rmtree(out / TRAIN_DIR)

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, "--resume")

    assert summary(1, 1, 0) in result.output.splitlines()
    assert f"Wrote {out / TRAIN_DIR}" in result.output.splitlines()
    assert new_gpkg(out / TRAIN_DIR).is_file()


# Validation of the carried labels and tiles. These tests edit B's v2 copy of
# the train zone in an annotator-layout --old, as QGIS would. In a fresh
# package, labels fid n is the single kept row of raw_id n.


def train_gpkg(layout_old) -> Path:
    return gpkg_in(layout_old / TRAIN_DIR)


def edit_label(**values):
    def edit(gpkg, fid=1):
        with connect(gpkg) as con, con:
            set_label(con, fid, **values)

    return edit


def multi_line(gpkg):
    with connect(gpkg) as con, con:
        line = LineString(shapely.get_coordinates(label_geometry(con, 1)))
        multi =shapely.MultiLineString([line, shapely.affinity.translate(line, xoff=50.0)])
        set_label(con, 1, status="modified", reason="misalignment", annotator="ann", geometry=multi)


def repeated_point(gpkg):
    with connect(gpkg) as con, con:
        start = shapely.get_coordinates(label_geometry(con, 1))[0]
        set_label(con, 1, status="modified", reason="misalignment", annotator="ann", geometry=LineString([start, start]))


def no_geometry(gpkg):
    with connect(gpkg) as con, con:
        set_label(con, 1, status="modified", reason="misalignment", annotator="ann")
        con.execute("UPDATE labels SET geom = NULL WHERE fid = 1")


def empty_geometry(gpkg):
    with connect(gpkg) as con, con:
        set_label(con, 1, status="modified", reason="misalignment", annotator="ann")
        (blob,) = con.execute("SELECT geom FROM labels WHERE fid = 1").fetchone()
        # A GeoPackage blob with the empty flag set and no envelope.
        empty = b"GP\x00\x11" + blob[4:8] + shapely.to_wkb(LineString(), byte_order=1, flavor="iso")
        con.execute("UPDATE labels SET geom = ? WHERE fid = 1", (empty,))


def unknown_raw_id(gpkg):
    with connect(gpkg) as con, con:
        insert_label(con, raw_id=999, status="kept", road_class="Street", buffer=4.0, geometry=DRAWN_ROAD)


def removed_row(gpkg):
    with connect(gpkg) as con, con:
        con.execute("DELETE FROM labels WHERE fid = 1")


def split(gpkg, *pieces, fid=3, offset=0.0) -> list[int]:
    """Split row ``fid`` over the fractions ``pieces`` of its line, as QGIS
    does: the first piece keeps the fid and becomes ``deleted``, the others
    are new ``kept`` rows that copy its fields. ``offset`` moves the last
    piece sideways, in metres. Returns the new fids."""
    with connect(gpkg) as con, con:
        line = LineString(shapely.get_coordinates(label_geometry(con, fid)))
        lines = [shapely.ops.substring(line, a * line.length, b * line.length) for a, b in pieces]
        lines[-1] = shapely.affinity.translate(lines[-1], yoff=offset)
        fields = ["raw_id", "data_source", "road_class", "scale_class", "buffer", "surface"]
        values = con.execute(f'SELECT {", ".join(fields)} FROM labels WHERE fid = ?', (fid,)).fetchone()
        row = dict(zip(fields, values))
        set_label(con, fid, status="deleted", reason="stub", annotator="ann", geometry=lines[0])
        return [insert_label(con, **row, status="kept", annotator="ann", geometry=piece) for piece in lines[1:]]


def edit_tiles(sql):
    def edit(gpkg):
        with connect(gpkg) as con, con:
            con.execute(sql)

    return edit


VALIDATION_ERRORS = {
    "illegal status": (edit_label(status="gone", annotator="ann"), "label fid 1: illegal status: 'gone'"),
    "illegal reason": (
        edit_label(status="deleted", reason="phantom", annotator="ann"),
        "label fid 1: illegal reason: 'phantom'",
    ),
    "illegal pair": (
        edit_label(status="deleted", reason="gap", annotator="ann"),
        "label fid 1: illegal status/reason pair: deleted with reason 'gap'",
    ),
    "kept with a reason": (
        edit_label(reason="stub", annotator="ann"),
        "label fid 1: illegal status/reason pair: kept with reason 'stub'",
    ),
    "unknown raw_id": (unknown_raw_id, "illegal raw_id: kept row with raw_id 999, which raw_labels lacks"),
    "non-added row with no raw_id": (
        edit_label(raw_id=None, status="deleted", reason="stub", annotator="ann"),
        "label fid 1: illegal raw_id: deleted row with no raw_id",
    ),
    "removed row": (removed_row, "raw_id 1: removed raw road: no row left in labels"),
    "no geometry": (no_geometry, "label fid 1: bad geometry: no geometry"),
    "empty geometry": (empty_geometry, "label fid 1: bad geometry: empty"),
    "invalid geometry": (repeated_point, "label fid 1: bad geometry: invalid"),
    "not a LineString": (multi_line, "label fid 1: bad geometry: MultiLineString, not a LineString"),
    "split piece off the raw line": (
        lambda gpkg: split(gpkg, (0, 0.5), (0.5, 1), offset=1.0),
        "split piece off the raw line: up to",
    ),
    "split pieces overlap": (lambda gpkg: split(gpkg, (0, 0.6), (0.4, 1)), "raw_id 3: split pieces overlap: fids 3 and"),
    "split pieces leave a gap": (lambda gpkg: split(gpkg, (0, 0.4), (0.6, 1)), "raw_id 3: split pieces leave a gap"),
    "split pieces stop short": (lambda gpkg: split(gpkg, (0, 0.4), (0.4, 0.9)), "raw_id 3: split pieces leave a gap"),
    "missing tile": (edit_tiles("DELETE FROM tiles WHERE fid = 2"), "tile set differs from the rebuild: missing"),
    "extra tile": (
        edit_tiles(
            "INSERT INTO tiles (tile_id, row, col, status, reviewed, geom) "
            "SELECT 'extra_tile', row, col, status, 0, geom FROM tiles WHERE fid = 1"
        ),
        "tile set differs from the rebuild: extra extra_tile",
    ),
    "tile status": (
        edit_tiles("UPDATE tiles SET status = 'renamed' WHERE fid = 1"),
        "tile status differs from the rebuild: 'renamed'",
    ),
    "non-boolean reviewed": (
        edit_tiles("UPDATE tiles SET reviewed = 'yes' WHERE fid = 1"),
        "tile fid 1: non-boolean reviewed: 'yes'",
    ),
}


@pytest.mark.parametrize("case", VALIDATION_ERRORS)
def test_carried_work_that_breaks_a_rule_is_refused_and_not_written(
    case, shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    edit, message = VALIDATION_ERRORS[case]
    edit(train_gpkg(layout_old))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, expect_ok=False)

    assert result.exit_code == 1
    refusals = [line for line in result.output.splitlines() if line.startswith(f"Refused {TRAIN_DIR.as_posix()}: ")]
    assert any(message in line for line in refusals), result.output
    assert_only_shared_zone_written(out)


def test_a_valid_split_into_deleted_and_kept_pieces_is_carried(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    # As raw 64 in the real zones: a long deleted piece keeps the fid, a
    # shorter kept piece gets a new one, both with the raw_id.
    gpkg = train_gpkg(layout_old)
    (kept,) = split(gpkg, (0, 0.64), (0.64, 1))
    before = read_labels(gpkg)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out)

    after = read_labels(new_gpkg(out / TRAIN_DIR))
    assert after.at[3, "status"] == "deleted" and after.at[kept, "status"] == "kept"
    assert after.at[kept, "raw_id"] == 3
    for fid in (3, kept):
        assert after.geometry[fid].equals_exact(before.geometry[fid], 0)
    assert "split raw_id 3: deleted, kept" in result.output


def test_a_road_redrawn_as_a_new_row_is_carried_with_replaced_on_both_rows(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    gpkg = train_gpkg(layout_old)
    with connect(gpkg) as con, con:
        set_label(con, 2, status="deleted", reason="replaced", annotator="ann")
        redrawn = insert_label(
            con, status="added", reason="replaced", road_class="Street", buffer=4.0, annotator="ann",
            geometry=DRAWN_ROAD,
        )
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out)

    after = read_labels(new_gpkg(out / TRAIN_DIR))
    assert (after.at[2, "status"], after.at[2, "reason"]) == ("deleted", "replaced")
    assert (after.at[redrawn, "status"], after.at[redrawn, "reason"]) == ("added", "replaced")
    assert after.geometry[redrawn].equals_exact(DRAWN_ROAD, 0)
    assert f"Wrote {out / TRAIN_DIR}" in result.output.splitlines()


def test_a_single_kept_row_that_moved_is_carried_as_it_is(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    # As fid 19 in SucculentKaroo: a kept row whose line shrank.
    gpkg = train_gpkg(layout_old)
    with connect(gpkg) as con, con:
        line = LineString(shapely.get_coordinates(label_geometry(con, 4)))
        set_label(con, 4, geometry=shapely.ops.substring(line, 0, 0.75 * line.length))
    before = read_labels(gpkg)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out)

    after = read_labels(new_gpkg(out / TRAIN_DIR))
    assert after.at[4, "status"] == "kept"
    assert after.geometry[4].equals_exact(before.geometry[4], 0)
    assert "warning:" not in result.output


def test_a_v2_package_has_its_reasons_and_flag_types_renamed_and_each_rename_listed(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    gpkg = train_gpkg(layout_old)
    with connect(gpkg) as con, con:
        set_label(con, 1, status="deleted", reason="temporally_removed", annotator="ann")
        set_label(con, 2, status="deleted", reason="missing_overture_road", annotator="ann")
        set_label(con, 4, status="deleted", reason="invalid_car_overture_road", annotator="ann")
        temporal = insert_label(con, status="added", reason="temporally_added", annotator="ann",
                                road_class="Street", buffer=4.0, geometry=DRAWN_ROAD)
        overture = insert_label(con, status="added", reason="additional_overture_road", annotator="ann",
                                road_class="Street", buffer=4.0,
                                geometry=shapely.affinity.translate(DRAWN_ROAD, yoff=50.0))
        add_flag(con, flag_key="invalid_car_overture_road:invalid_car_overture_road:4@370300,6249300",
                 type="invalid_car_overture_road", detector="invalid_car_overture_road", source="overture",
                 raw_ids="4", decision="real", annotator="ann")
        (flag,) = con.execute("SELECT max(fid) FROM flags").fetchone()
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out)

    reasons = read_labels(new_gpkg(out / TRAIN_DIR))["reason"].dropna().to_dict()
    assert reasons == {
        1: "identified_satellite_no_road", 2: "missing_reference_road", 4: "invalid_car_reference_road",
        temporal: "identified_satellite_road", overture: "additional_reference_road",
    }
    for line in (
        "migrated from package version 2",
        "translated reason temporally_removed -> identified_satellite_no_road (1 row: fid 1)",
        "translated reason missing_overture_road -> missing_reference_road (1 row: fid 2)",
        "translated reason invalid_car_overture_road -> invalid_car_reference_road (1 row: fid 4)",
        f"translated reason temporally_added -> identified_satellite_road (1 row: fid {temporal})",
        f"translated reason additional_overture_road -> additional_reference_road (1 row: fid {overture})",
        (
            "translated flag type invalid_car_overture_road -> invalid_car_reference_road "
            f"(1 flag, keys rewritten: fid {flag})"
        ),
        # The base config runs no invalid_car detector, so the flag is not found again.
        f"dropped 1 reviewed flag(s): fid {flag} invalid_car_reference_road",
    ):
        assert line in result.output, result.output


def test_a_zone_with_parallel_lines_rows_is_refused_with_each_row_listed_and_the_others_still_migrate(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    gpkg = train_gpkg(layout_old)
    with connect(gpkg) as con, con:
        set_label(con, 1, status="modified", reason="parallel_lines", annotator="ann")
        set_label(con, 2, reason="parallel_lines", annotator="ann")
        x, y = shapely.get_coordinates(label_geometry(con, 1).representative_point())[0]
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, expect_ok=False)

    assert result.exit_code == 1
    refusals = [line for line in result.output.splitlines() if line.startswith(f"Refused {TRAIN_DIR.as_posix()}: ")]
    assert [line for line in refusals if "parallel_lines" in line] == [
        (
            f"Refused {TRAIN_DIR.as_posix()}: cdngi: label fid 1: illegal reason: 'parallel_lines' on a modified row was "
            f"removed in package version 3; give the row another reason or none (at {x:.1f}, {y:.1f})"
        ),
        refusals[1],
    ]
    assert refusals[1].startswith(f"Refused {TRAIN_DIR.as_posix()}: cdngi: label fid 2: illegal reason: "
                                  "'parallel_lines' on a kept row was removed")
    assert_only_shared_zone_written(out)


@pytest.mark.filterwarnings("error")
def test_a_clean_migration_prints_no_warnings(shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path):
    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path / "out")

    assert "warning" not in result.output.lower()


def test_a_changed_row_with_no_annotator_is_carried_with_a_warning(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    edit_label(status="modified", reason="misalignment")(train_gpkg(layout_old), fid=2)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out)

    assert read_labels(new_gpkg(out / TRAIN_DIR)).at[2, "status"] == "modified"
    assert "warning: label fid 2: changed row has no annotator" in result.output


def overture_detector_config(tmp_path, zone) -> Path:
    """The base config with the overture detector on, reading a second source
    that matches every train zone label but the ``split_dead_end`` Street, so
    detect gives that Street a ``missing_reference_road`` flag."""
    config = base_config()
    roads = label_copies(zone, skip={"split_dead_end"})
    config["reference"]["enabled"] = True
    config["reference"]["overture"]["path"] = str(write_overture(tmp_path / "overture.parquet", roads))
    config["reference"]["cdngi"]["path"] = str(write_cdngi_full(tmp_path / "cdngi_full.parquet", []))
    path = tmp_path / "overture-detectors.yaml"
    path.write_text(yaml.safe_dump(config))
    return path


def make_v1_flags(gpkg):
    """Turn a reviewed package's flags and deletion log into v1's: the renamed
    flag types and their keys, the ``overture`` detector and source, and
    ``defect`` in the deletion log. Run after ``make_v1``."""
    with connect(gpkg) as con, con:
        con.execute(
            "UPDATE flags SET detector = 'overture', source = 'overture', "
            "flag_key = replace(flag_key, 'reference:', 'overture:') WHERE detector = 'reference'"
        )
        for v1_type, v3_type in (("phantom?", "missing_reference_road"), ("missing?", "additional_reference_road")):
            con.execute(
                "UPDATE flags SET type = ?, flag_key = replace(flag_key, ?, ?) WHERE type = ?",
                (v1_type, f":{v3_type}:", f":{v1_type}:", v3_type),
            )
        con.execute("UPDATE labels SET defect = 'phantom' WHERE defect = 'missing_reference_road'")
        con.execute("ALTER TABLE flag_deletions RENAME COLUMN reason TO defect")


def read_flags(gpkg):
    return pyogrio.read_dataframe(gpkg, layer="flags", read_geometry=False, fid_as_index=True)


def deletion_log(gpkg, flag_fid):
    with connect(gpkg) as con:
        return con.execute(
            "SELECT label_fid, status, annotator FROM flag_deletions WHERE flag_fid = ? ORDER BY label_fid",
            (flag_fid,),
        ).fetchall()


@pytest.fixture
def reviewed_v1_old(shared_synthetic_zone, packaged, tmp_path):
    """An old flat folder holding B's train zone as a v1 package in which the
    annotator decided detect's ``missing_reference_road`` flag ``real``,
    deleting the Street's rows. Returns the folder, the detector config, the
    flag's fid and v2 key, and the label fids the fix deleted."""
    config = overture_detector_config(tmp_path, shared_synthetic_zone)
    old = tmp_path / "old"
    (old / TRAIN_ZONE).mkdir(parents=True)
    gpkg = Path(shutil.copy(gpkg_path_of(packaged), gpkg_in(old / TRAIN_ZONE)))
    detect_zone(gpkg, DetectorConfig.load(config))
    flags = read_flags(gpkg)
    (fid,) = flags.index[flags["type"] == "missing_reference_road"]
    deleted = apply_fix(gpkg, int(fid), annotator="ann")
    assert deleted
    drop_label_base(gpkg)
    make_v1(gpkg)
    make_v1_flags(gpkg)
    assert read_flags(gpkg).at[fid, "type"] == "phantom?"
    return old, config, int(fid), flags.at[fid, "flag_key"], list(deleted)


def test_a_real_v1_flag_the_rebuild_finds_again_is_carried_over_reviewed_and_can_still_be_undone(
    shared_synthetic_zone, baseline, reviewed_v1_old, tmp_path
):
    old, config, fid, key, deleted = reviewed_v1_old
    log = deletion_log(gpkg_in(old / TRAIN_ZONE), fid)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, config, old, out)

    gpkg = new_gpkg(out / TRAIN_DIR)
    flags = read_flags(gpkg)
    flag = flags[flags["flag_key"] == key]
    assert flag.index.tolist() == [fid]
    assert (flag.at[fid, "type"], bool(flag.at[fid, "reviewed"]), flag.at[fid, "annotator"]) == (
        "missing_reference_road", True, "ann",
    )
    assert (flag.at[fid, "detector"], flag.at[fid, "source"]) == ("reference", "reference")
    assert f"translated flag detector overture -> reference (1 flag, keys rewritten: fid {fid})" in result.output
    assert f"translated flag source overture -> reference (1 flag: fid {fid})" in result.output
    assert log and deletion_log(gpkg, fid) == log
    labels = read_labels(gpkg)
    assert set(labels.loc[deleted, "status"]) == {"deleted"}
    assert set(labels.loc[deleted, "reason"]) == {"missing_reference_road"}
    assert "dropped" not in result.output

    # Undo fix in the review core puts the Street's rows back.
    undo_fix(gpkg, fid, annotator="ann")
    labels = read_labels(gpkg)
    assert set(labels.loc[deleted, "status"]) == {"kept"}
    assert labels.loc[deleted, "reason"].isna().all()


def test_a_reviewed_flag_the_rebuild_no_longer_finds_is_dropped_with_its_log_and_listed(
    shared_synthetic_zone, baseline, reviewed_v1_old, tmp_path
):
    old, config, found_fid, _, _ = reviewed_v1_old
    with connect(gpkg_in(old / TRAIN_ZONE)) as con, con:
        add_flag(con, flag_key="stub:stub:999@370300,6249300", type="stub", detector="stub", source="labels",
                 raw_ids="999", decision="real", annotator="ann")
        (gone_fid,) = con.execute("SELECT max(fid) FROM flags").fetchone()
        con.execute(
            "INSERT INTO flag_deletions (flag_fid, label_fid, status, defect, annotator) VALUES (?, 4, 'kept', NULL, NULL)",
            (gone_fid,),
        )
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, config, old, out)

    gpkg = new_gpkg(out / TRAIN_DIR)
    flags = read_flags(gpkg)
    assert "stub:stub:999@370300,6249300" not in set(flags["flag_key"])
    assert bool(flags.at[found_fid, "reviewed"])
    assert deletion_log(gpkg, gone_fid) == []
    assert f"dropped 1 reviewed flag(s): fid {gone_fid} stub" in result.output
    assert "carried over 1 reviewed flag(s)" in result.output


def test_accepted_and_rejected_v1_gap_proposals_are_carried_over_and_can_still_be_undone(
    shared_synthetic_zone, baseline, detector_config, packaged, tmp_path
):
    old = tmp_path / "old"
    (old / TRAIN_ZONE).mkdir(parents=True)
    old_gpkg = Path(shutil.copy(gpkg_path_of(packaged), gpkg_in(old / TRAIN_ZONE)))
    detect_zone(old_gpkg, DetectorConfig.load(detector_config))
    flags = read_flags(old_gpkg)
    accepted, rejected = flags.index[flags["proposal_fid"].notna()][:2]
    accepted_row, rejected_row = (int(flags.at[f, "proposal_fid"]) for f in (accepted, rejected))
    apply_fix(old_gpkg, int(accepted), annotator="ann")
    reject(old_gpkg, int(rejected), annotator="ann")
    drop_label_base(old_gpkg)
    assert read_flags(old_gpkg).loc[[accepted, rejected], "decision"].tolist() == ["real", "not_defect"]
    make_v1(old_gpkg)
    with connect(old_gpkg) as con, con:
        for fid, before in con.execute("SELECT fid, before FROM proposal_rows").fetchall():
            row = json.loads(before)
            row["defect"] = row.pop("reason")
            con.execute("UPDATE proposal_rows SET before = ? WHERE fid = ?", (json.dumps(row), fid))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    gpkg = new_gpkg(out / TRAIN_DIR)
    carried = read_flags(gpkg).loc[[accepted, rejected]]
    assert carried["reviewed"].tolist() == [True, True]
    assert "carried over 2 reviewed flag(s)" in result.output
    labels = read_labels(gpkg)
    assert labels.at[accepted_row, "status"] == "added" and rejected_row not in labels.index

    # Undo fix puts the accepted connector back to proposed and the rejected one back.
    undo_fix(gpkg, int(accepted), annotator="ann")
    undo_fix(gpkg, int(rejected), annotator="ann")
    labels = read_labels(gpkg)
    assert labels.at[accepted_row, "status"] == "proposed"
    assert labels.at[rejected_row, "status"] == "proposed"


def test_a_gap_proposal_marked_needs_qgis_is_not_carried_and_the_rebuild_proposes_it_again(
    shared_synthetic_zone, baseline, detector_config, packaged, tmp_path
):
    old = tmp_path / "old"
    (old / TRAIN_ZONE).mkdir(parents=True)
    old_gpkg = Path(shutil.copy(gpkg_path_of(packaged), gpkg_in(old / TRAIN_ZONE)))
    detect_zone(old_gpkg, DetectorConfig.load(detector_config))
    drop_label_base(old_gpkg)
    flags = read_flags(old_gpkg)
    fid = flags.index[flags["proposal_fid"].notna()][0]
    key = flags.at[fid, "flag_key"]
    # needs_qgis left the proposed row as detect wrote it, with no annotator.
    with connect(old_gpkg) as con, con:
        con.execute("UPDATE flags SET decision = 'needs_qgis', annotator = 'ann' WHERE fid = ?", (int(fid),))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    gpkg = new_gpkg(out / TRAIN_DIR)
    flags = read_flags(gpkg)
    (again,) = flags.index[flags["flag_key"] == key]
    assert (bool(flags.at[again, "reviewed"]), flags.at[again, "annotator"]) == (False, None)
    assert read_labels(gpkg).at[int(flags.at[again, "proposal_fid"]), "status"] == "proposed"
    assert f"translated flag decision needs_qgis -> not reviewed (1 flag: fid {fid})" in result.output
    assert "carried over" not in result.output


# --- the road label base versions ----------------------------------------------------


def test_a_flat_packages_work_lands_in_the_cdngi_version_and_the_overture_version_is_fresh(
    shared_synthetic_zone, baseline, detector_config, flat_old, packaged, tmp_path
):
    old, fids = flat_old
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    folder = out / TRAIN_DIR
    assert (folder / "label_base").read_text() == "cdngi\n"
    assert read_labels(new_gpkg(folder)).at[fids["added"], "status"] == "added"
    overture = read_labels(new_gpkg(folder, "overture"))
    fresh = read_labels(version_gpkg(zone_dir(packaged, TRAIN_ZONE), "overture"))
    assert overture.loc[overture["status"] != "proposed", "raw_id"].tolist() == fresh["raw_id"].tolist()
    assert set(overture["status"]) <= {"kept", "proposed"} and overture["annotator"].isna().all()
    overture_flags = read_flags(new_gpkg(folder, "overture"))
    assert len(overture_flags) and not overture_flags["reviewed"].any()
    assert f"{TRAIN_DIR.as_posix()}:\n  road label base cdngi\n  cdngi: migrated from package version 1" in result.output
    assert "  overture: fresh build (no old work)" in result.output


def test_a_flat_urban_zone_keeps_cdngi_as_its_label_base(shared_synthetic_zone, baseline, detector_config, packaged, tmp_path):
    # The val zone is _Urban, so a fresh build starts on Overture.
    old = tmp_path / "old"
    make_flat(zone_dir(packaged, VAL_ZONE), gpkg_in(old / VAL_ZONE))
    out = tmp_path / "out"

    run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, annotator="C")

    folder = out / "C" / "Val" / VAL_ZONE
    assert (folder / "label_base").read_text() == "cdngi\n"
    root = ET.parse(folder / f"{VAL_ZONE}.qgs").getroot()
    labels = [ml.findtext("datasource") for ml in root.iter("maplayer") if ml.findtext("layername") == "Labels"]
    assert labels == [f"./cdngi/{VAL_ZONE}.gpkg|layername=labels"]
    # The project is the current writer's: its map themes and Final preview.
    assert [p.get("name") for p in root.iter("visibility-preset")] == list(MAP_THEMES)
    preview = [ml.findtext("datasource") for ml in root.iter("maplayer") if ml.findtext("layername") == "Final preview"]
    assert preview == [f"./cdngi/{VAL_ZONE}.gpkg|layername=labels|subset=\"status\" IN ('kept', 'modified', 'added')"]
    # With no old copy, the shared zone C also owns starts on its default.
    assert (out / "C" / "Shared" / TEST_ZONE / "label_base").read_text() == "cdngi\n"


def make_v3(folder: Path) -> Path:
    """Turn a zone folder from today's packager into package version 3,
    undoing each version 4 change: the ``label_base`` file and metadata
    column are named ``basemap`` again, tiles hold ``reviewed``/``note``/
    ``annotator`` with no ``chips`` layer, and flags hold a ``decision`` (see
    ``to_decisions``)."""
    (folder / "label_base").rename(folder / "basemap")
    for label_base in ("cdngi", "overture"):
        gpkg = to_v3_tiles(to_decisions(new_gpkg(folder, label_base)))
        with connect(gpkg) as con, con:
            con.execute("ALTER TABLE package_metadata RENAME COLUMN label_base TO basemap")
        set_version(gpkg, 3)
    return folder


@pytest.fixture
def folder_old(packaged, tmp_path) -> Path:
    """An old folder holding B's train zone as a version 3 zone folder, its
    road label base switched to Overture, with a reviewed tile in each version."""
    old = tmp_path / "old"
    folder = shutil.copytree(zone_dir(packaged, TRAIN_ZONE), old / TRAIN_ZONE)
    (folder / "label_base").write_text("overture\n")
    make_v3(folder)
    for label_base in ("cdngi", "overture"):
        with connect(new_gpkg(folder, label_base)) as con, con:
            con.execute(
                "UPDATE tiles SET reviewed = 1, note = ?, annotator = ? WHERE fid = 1",
                (f"{label_base} note", f"{label_base}_ann"),
            )
    return old


def test_a_v3_zone_folder_carries_each_version_into_its_own_and_keeps_its_road_label_base(
    shared_synthetic_zone, baseline, detector_config, folder_old, tmp_path
):
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, folder_old, out)

    folder = out / TRAIN_DIR
    # The v3 basemap file comes out as label_base, naming the same version.
    assert (folder / "label_base").read_text() == "overture\n"
    assert not (folder / "basemap").exists()
    for label_base in ("cdngi", "overture"):
        gpkg = new_gpkg(folder, label_base)
        tiles = pyogrio.read_dataframe(gpkg, layer="tiles", fid_as_index=True)
        assert not ({"reviewed", "note", "annotator"} & set(tiles.columns))
        chips = pyogrio.read_dataframe(gpkg, layer="chips", fid_as_index=True)
        tile1 = chips[chips["tile_fid"] == 1]
        assert len(tile1) == 16 and bool(tile1["reviewed"].all())
        assert set(tile1["annotator"]) == {f"{label_base}_ann"}
        other = chips[chips["tile_fid"] != 1]
        assert len(other) == 16 and not other["reviewed"].astype(bool).any()
        metadata = pyogrio.read_dataframe(gpkg, layer="package_metadata")
        assert metadata.columns.tolist() == ["package_version", "label_base"]
        assert metadata.values.tolist() == [[5, label_base]]
    assert "cdngi: migrated from package version 3" in result.output
    assert "overture: migrated from package version 3" in result.output
    # Only a flat package names the overture detector.
    assert "flag detector" not in result.output


def test_a_v3_zone_folder_with_no_basemap_file_is_refused(
    shared_synthetic_zone, baseline, detector_config, folder_old, tmp_path
):
    (folder_old / TRAIN_ZONE / "basemap").unlink()
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, folder_old, out, expect_ok=False)

    assert result.exit_code == 1
    assert f"Refused {TRAIN_DIR.as_posix()}: " in result.output and "no basemap file" in result.output
    assert_only_shared_zone_written(out)


def test_a_v3_flags_decision_becomes_reviewed_and_keeps_its_annotator(
    shared_synthetic_zone, baseline, detector_config, packaged, tmp_path
):
    old = tmp_path / "old"
    folder = shutil.copytree(zone_dir(packaged, TRAIN_ZONE), old / TRAIN_ZONE)
    old_gpkg = new_gpkg(folder)
    detect_zone(old_gpkg, DetectorConfig.load(detector_config))
    make_v3(folder)
    flags = read_flags(old_gpkg)
    real, not_defect, needs_qgis = (int(f) for f in flags.index[flags["proposal_fid"].isna()][:3])
    pending = int(flags.index[flags["proposal_fid"].notna()][0])
    keys = flags["flag_key"]
    with connect(old_gpkg) as con, con:
        for fid, decision in ((real, "real"), (not_defect, "not_defect"), (needs_qgis, "needs_qgis")):
            con.execute("UPDATE flags SET decision = ?, annotator = 'ann' WHERE fid = ?", (decision, fid))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    flags = read_flags(new_gpkg(out / TRAIN_DIR))
    assert "decision" not in flags.columns
    for fid in (real, not_defect):
        assert (bool(flags.at[fid, "reviewed"]), flags.at[fid, "annotator"]) == (True, "ann")
    # Not reviewed: regenerated by the rebuild's detect, as detector output.
    for fid in (needs_qgis, pending):
        (again,) = flags.index[flags["flag_key"] == keys[fid]]
        assert not flags.at[again, "reviewed"] and pd.isna(flags.at[again, "annotator"])
    for line in (
        f"translated flag decision real -> reviewed (1 flag: fid {real})",
        f"translated flag decision not_defect -> reviewed (1 flag: fid {not_defect})",
        f"translated flag decision needs_qgis -> not reviewed (1 flag: fid {needs_qgis})",
        "carried over 2 reviewed flag(s)",
    ):
        assert line in result.output, result.output


def test_a_v4_zone_folder_names_its_chips_and_carries_their_review_over(
    shared_synthetic_zone, baseline, detector_config, packaged, tmp_path
):
    old = tmp_path / "old"
    folder = shutil.copytree(zone_dir(packaged, TRAIN_ZONE), old / TRAIN_ZONE)
    old_gpkg = new_gpkg(folder)
    built = pyogrio.read_dataframe(old_gpkg, layer="chips", fid_as_index=True)
    to_v4(folder)
    v4 = pyogrio.read_dataframe(old_gpkg, layer="chips", fid_as_index=True)
    picked = [int(v4.index[2]), int(v4.index[20])]
    # Tile r0_c0's chip 3 and tile r0_c1's chip 5, numbered within their tile.
    assert [int(v4.at[fid, "chip"]) for fid in picked] == [3, 5]
    with connect(old_gpkg) as con, con:
        con.executemany(
            "UPDATE chips SET reviewed = 1, annotator = ? WHERE fid = ?",
            [("Thandi", picked[0]), ("Sipho", picked[1])],
        )
    out = tmp_path / "out"

    run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    chips_after = pyogrio.read_dataframe(new_gpkg(out / TRAIN_DIR), layer="chips", fid_as_index=True)
    assert len(chips_after) == 32
    # Named on the zone grid as a fresh build names them.
    columns = ["tile_fid", "chip", "grid_row", "grid_col"]
    assert chips_after[columns].equals(built[columns])
    assert [chips_after.at[fid, "chip"] for fid in picked] == ["C1", "E2"]
    assert (bool(chips_after.at[picked[0], "reviewed"]), chips_after.at[picked[0], "annotator"]) == (True, "Thandi")
    assert (bool(chips_after.at[picked[1], "reviewed"]), chips_after.at[picked[1], "annotator"]) == (True, "Sipho")
    rest = chips_after.drop(index=picked)
    assert not rest["reviewed"].astype(bool).any() and rest["annotator"].isna().all()


def layers_and_fields(path: Path) -> dict[str, list[str]]:
    return {name: list(pyogrio.read_info(path, layer=name)["fields"]) for name, _ in pyogrio.list_layers(path)}


def test_a_migrated_v4_package_has_the_layers_and_fields_of_a_fresh_build(
    shared_synthetic_zone, baseline, detector_config, packaged, tmp_path
):
    old = tmp_path / "old"
    folder = shutil.copytree(zone_dir(packaged, TRAIN_ZONE), old / TRAIN_DIR)
    to_v4(folder)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out)

    assert "cdngi: migrated from package version 4" in result.output
    fresh = tmp_path / "fresh" / TRAIN_ZONE
    shutil.copytree(zone_dir(packaged, TRAIN_ZONE), fresh)
    for label_base in ("cdngi", "overture"):
        migrated, built = new_gpkg(out / TRAIN_DIR, label_base), new_gpkg(fresh, label_base)
        assert pyogrio.read_dataframe(migrated, layer="package_metadata")["package_version"].tolist() == [5]
        assert layers_and_fields(migrated) == layers_and_fields(built)
        reference = migrated.with_name(f"{migrated.stem}_reference.gpkg")
        assert layers_and_fields(reference) == layers_and_fields(built.with_name(f"{built.stem}_reference.gpkg"))
        assert "reference_roads_all" in layers_and_fields(reference)
    buildings = out / TRAIN_DIR / f"{TRAIN_ZONE}_buildings.gpkg"
    assert layers_and_fields(buildings) == layers_and_fields(fresh / f"{TRAIN_ZONE}_buildings.gpkg")
    assert sorted(buildings_of(out / TRAIN_DIR)["id"]) == ["cut", "inside"]
