"""End-to-end tests of the ``migrate-zones`` command on the synthetic zones.

Each test builds annotator B's zones with ``build-zones``, turns the train
zone's package into an old one that holds cleaning work, and migrates it into
a fresh ``--out``. B owns the train zone and has a copy of the shared test
zone. The tests read what the command leaves in ``--out`` and what it prints.
"""

import hashlib
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pyogrio
import pytest
import shapely
import shapely.affinity
import shapely.ops
import yaml
from shapely.geometry import LineString
from typer.testing import CliRunner

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import TEST_ZONE, TRAIN_ZONE
from tests.sentinel2data.test_build_zones import synthetic_allocation, zone_dir
from tests.sentinel2data.test_detect import base_config

ANNOTATOR = "B"
TRAIN_DIR = Path("B", "Train", TRAIN_ZONE)
SHARED_DIR = Path("B", "Shared", TEST_ZONE)

# A road an annotator drew, with no raw_id.
DRAWN_ROAD = LineString([(370_300, 6_249_300), (370_400, 6_249_300)])


def gpkg_in(folder: Path) -> Path:
    return folder / f"{folder.name}.gpkg"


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


@pytest.fixture
def detector_config(tmp_path):
    path = tmp_path / "detectors.yaml"
    path.write_text(yaml.safe_dump(base_config()))
    return path


def build_args(zone, baseline, detector_config):
    return [
        "--roads", str(zone.roads_path),
        "--imagery-dir", str(zone.imagery_dir),
        "--dataset-dir", str(baseline),
        "--allocation", str(synthetic_allocation()),
        "--detector-config", str(detector_config),
    ]


def run_migrate(zone, baseline, detector_config, old, out, *extra, input=None, expect_ok=True):
    result = CliRunner().invoke(
        app,
        ["migrate-zones", "--annotator", ANNOTATOR, "--old", str(old), "--out", str(out),
         *build_args(zone, baseline, detector_config), *extra],
        input=input,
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
    (old / TRAIN_ZONE).mkdir(parents=True)
    shutil.copy(gpkg_in(zone_dir(packaged, TRAIN_ZONE)), old / TRAIN_ZONE)
    return old, clean_v1(gpkg_in(old / TRAIN_ZONE))


def read_labels(gpkg):
    return pyogrio.read_dataframe(gpkg, layer="labels", fid_as_index=True)


def test_a_v1_package_comes_out_as_v2_with_the_same_rows_fids_and_translated_reasons(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, fids = flat_old
    before = read_labels(gpkg_in(old / TRAIN_ZONE))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, "--yes")

    gpkg = gpkg_in(out / TRAIN_DIR)
    version = pyogrio.read_dataframe(gpkg, layer="package_metadata")
    assert version["package_version"].tolist() == [2]
    after = read_labels(gpkg)
    carried = after.loc[after.index <= fids["proposal"]]
    # Every old row but the unsaved proposal, with its fid, raw_id and status.
    assert sorted(carried.index) == sorted(set(before.index) - {fids["proposal"]})
    kept_before = before.drop(index=fids["proposal"])
    assert carried["status"].to_dict() == kept_before["status"].to_dict()
    assert carried["raw_id"].fillna(-1).to_dict() == kept_before["raw_id"].fillna(-1).to_dict()
    assert carried["reason"].dropna().to_dict() == {
        1: "missing_overture_road", 3: "stub", fids["added"]: "additional_overture_road",
    }
    for fid in carried.index:
        assert carried.geometry[fid].equals_exact(kept_before.geometry[fid], 0), fid
    # detect ran: its proposals come after every fid the old package used,
    # the dropped proposal and the deleted row included.
    proposed = after.index[after["status"] == "proposed"]
    assert len(proposed) and min(proposed) > fids["gone"]

    tiles = pyogrio.read_dataframe(gpkg, layer="tiles", fid_as_index=True)
    assert bool(tiles.at[1, "reviewed"]) and tiles.at[1, "note"] == "checked" and tiles.at[1, "annotator"] == "ann"
    assert not tiles.drop(index=1)["reviewed"].astype(bool).any()

    flags = pyogrio.read_dataframe(gpkg, layer="flags", read_geometry=False)
    assert (flags["decision"] == "pending").all() and flags["annotator"].isna().all()
    assert "phantom?" not in set(flags["type"])

    # The summary: one entry per raw_id, the split with its piece statuses,
    # the translations, and the dropped decided flag.
    assert "split 1" in result.output and "raw_id 3: deleted, kept" in result.output
    assert "added 1" in result.output and "deleted 1" in result.output and "modified 1" in result.output
    assert "defect phantom -> reason missing_overture_road" in result.output
    assert "flag type phantom? -> missing_overture_road" in result.output
    assert "dropped" in result.output and "missing_overture_road real" in result.output
    # The shared zone had no old copy, so it is a fresh build.
    assert gpkg_in(out / SHARED_DIR).is_file()
    assert "fresh build" in result.output


def move_raw(gpkg, raw_id):
    with connect(gpkg) as con, con:
        (blob,) = con.execute("SELECT geom FROM raw_labels WHERE raw_id = ?", (raw_id,)).fetchone()
        moved = shapely.affinity.translate(gpkg_geometry.decode(blob), yoff=0.001)
        con.execute("UPDATE raw_labels SET geom = ? WHERE raw_id = ?", (gpkg_geometry.reencode(blob, moved), raw_id))


def set_version(gpkg, version):
    with connect(gpkg) as con, con:
        con.execute("UPDATE package_metadata SET package_version = ?", (version,))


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
def test_a_v1_package_with_a_problem_is_refused_and_nothing_is_written(
    case, shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    edit, messages = REFUSALS[case]
    edit(gpkg_in(old / TRAIN_ZONE))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, "--yes", expect_ok=False)

    assert result.exit_code == 1
    for message in messages:
        assert f"Refused {TRAIN_DIR.as_posix()}: {message}" in result.output
    assert not out.exists()


@pytest.fixture
def layout_old(packaged, tmp_path) -> Path:
    """An old folder in the annotator layout: every annotator's v2 copies."""
    old = tmp_path / "old"
    shutil.copytree(packaged, old)
    return old


def test_a_package_newer_than_the_code_is_refused_and_nothing_is_written(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    set_version(gpkg_in(layout_old / SHARED_DIR), 3)
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, "--yes", expect_ok=False)

    assert result.exit_code == 1
    assert f"Refused {SHARED_DIR.as_posix()}:" in result.output
    assert "package version 3, newer than this code's 2" in result.output
    assert not out.exists()


def test_in_the_annotator_layout_each_zone_comes_from_the_annotators_own_copy(
    shared_synthetic_zone, baseline, detector_config, layout_old, tmp_path
):
    # Only B's copy of the shared zone holds a reviewed tile.
    for annotator, note in (("A", "a's"), ("B", "b's"), ("C", "c's")):
        with connect(gpkg_in(layout_old / annotator / "Shared" / TEST_ZONE)) as con, con:
            con.execute("UPDATE tiles SET reviewed = 1, note = ?, annotator = ? WHERE fid = 1", (note, annotator))
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, layout_old, out, "--yes")

    tiles = pyogrio.read_dataframe(gpkg_in(out / SHARED_DIR), layer="tiles", fid_as_index=True)
    assert tiles.at[1, "note"] == "b's"
    assert "migrated from package version 2" in result.output
    assert sorted(p.relative_to(out).as_posix() for p in out.glob("*/*/*")) == [
        SHARED_DIR.as_posix(), TRAIN_DIR.as_posix(),
    ]


def tree_digest(root) -> dict:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(Path(root).rglob("*")) if p.is_file()}


@pytest.mark.parametrize("answer, written", [("n\n", False), ("y\n", True)])
def test_the_command_asks_before_writing(
    answer, written, shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    out = tmp_path / "out"

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out,
                         input=answer, expect_ok=written)

    assert "Write 2 zone(s) to" in result.output
    assert gpkg_in(out / TRAIN_DIR).is_file() == written
    if not written:
        assert result.exit_code == 1 and not out.exists()


def table(gpkg, layer):
    rows = pyogrio.read_dataframe(gpkg, layer=layer, fid_as_index=True)
    return rows.to_wkb() if hasattr(rows, "to_wkb") else rows


def test_old_is_unchanged_and_a_rerun_into_a_fresh_out_gives_the_same_result(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    before = tree_digest(old)

    run_migrate(shared_synthetic_zone, baseline, detector_config, old, tmp_path / "first", "--yes")
    run_migrate(shared_synthetic_zone, baseline, detector_config, old, tmp_path / "second", "--yes")

    assert tree_digest(old) == before
    for folder in (TRAIN_DIR, SHARED_DIR):
        first, second = gpkg_in(tmp_path / "first" / folder), gpkg_in(tmp_path / "second" / folder)
        for layer in ("raw_labels", "labels", "tiles", "flags", "package_metadata"):
            assert table(first, layer).equals(table(second, layer)), (folder, layer)


def test_an_existing_zone_in_out_is_refused(
    shared_synthetic_zone, baseline, detector_config, flat_old, tmp_path
):
    old, _ = flat_old
    out = tmp_path / "out"
    run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, "--yes")
    before = tree_digest(out)

    result = run_migrate(shared_synthetic_zone, baseline, detector_config, old, out, "--yes", expect_ok=False)

    assert result.exit_code == 1 and "already exists" in result.output
    assert tree_digest(out) == before
