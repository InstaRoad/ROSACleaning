"""End-to-end tests of ``check-zones``, which an annotator runs before
hand-back, on the packaged synthetic zones. Hand-back returns the whole zone
folder, so the check covers both versions. In a fresh package, labels fid n
is the single kept row of raw_id n."""

import shutil
import sqlite3
from contextlib import closing

import pyogrio
import pytest
import shapely
from typer.testing import CliRunner

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE, VAL_ZONE
from tests.sentinel2data.test_build_zones import version_gpkg, zone_dir

TRAIN_KEY = f"B/Train/{TRAIN_ZONE}"
VAL_KEY = f"C/Val/{VAL_ZONE}"


@pytest.fixture
def folders(packaged, tmp_path):
    """The train and val zones' owner copies, whole zone folders."""
    out = tmp_path / "zones"
    for zone in (TRAIN_ZONE, VAL_ZONE):
        shutil.copytree(zone_dir(packaged, zone), zone_dir(out, zone))
    return out


def gpkg(zones, zone=TRAIN_ZONE, label_base="cdngi"):
    return version_gpkg(zone_dir(zones, zone), label_base)


def run_check(zones, *extra):
    return CliRunner().invoke(app, ["check-zones", "--zones-dir", str(zones), *extra])


def update(path, sql, *params):
    with closing(sqlite3.connect(path)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.execute(sql, params)


def test_fresh_zones_are_ready_to_hand_back_and_name_the_label_base_that_is_published(folders):
    result = run_check(folders)

    assert result.exit_code == 0, result.output
    assert f"{TRAIN_KEY}: ready to hand back (road label base cdngi)" in result.output
    assert f"{VAL_KEY}: ready to hand back (road label base overture)" in result.output


@pytest.mark.parametrize("label_base", ["cdngi", "overture"])
def test_a_reason_its_status_does_not_allow_is_refused_in_either_version_with_the_row_and_where_it_is(
    folders, label_base
):
    update(gpkg(folders, label_base=label_base), "UPDATE labels SET status = 'deleted', reason = 'gap' WHERE fid = 1")
    update(
        gpkg(folders, label_base=label_base),
        "UPDATE labels SET status = 'modified', reason = 'temporally_added' WHERE fid = 2",
    )
    labels = pyogrio.read_dataframe(gpkg(folders, label_base=label_base), layer="labels", fid_as_index=True)
    at = {fid: shapely.get_coordinates(labels.geometry[fid].representative_point())[0] for fid in (1, 2)}

    result = run_check(folders)

    assert result.exit_code == 1
    assert (
        f"Not ready {TRAIN_KEY}: {label_base}: label fid 1: illegal status/reason pair: deleted with reason 'gap'; "
        "deleted allows stub, missing_reference_road, invalid_car_reference_road, identified_satellite_no_road, "
        f"duplicate, replaced (at {at[1][0]:.1f}, {at[1][1]:.1f})"
    ) in result.output
    assert (
        f"Not ready {TRAIN_KEY}: {label_base}: label fid 2: illegal reason: 'temporally_added' is not in the label "
        f"layer standard (at {at[2][0]:.1f}, {at[2][1]:.1f})"
    ) in result.output
    # The other zones are still checked.
    assert f"{VAL_KEY}: ready to hand back" in result.output
    assert "1 zone(s) not ready to hand back" in result.output


def test_a_package_of_an_older_version_is_refused(folders):
    update(gpkg(folders), "UPDATE package_metadata SET package_version = 3")

    result = run_check(folders, "--zone", TRAIN_ZONE)

    assert result.exit_code == 1
    assert (
        f"Not ready {TRAIN_KEY}: cdngi: package version 3, but this code checks version 4; migrate the zone first"
    ) in result.output


def test_a_zone_still_open_in_qgis_is_refused(folders):
    gpkg(folders, label_base="overture").with_name(f"{TRAIN_ZONE}.gpkg-wal").touch()

    result = run_check(folders, "--zone", TRAIN_ZONE)

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_KEY}: overture: {TRAIN_ZONE}.gpkg is open in another program" in result.output


@pytest.mark.parametrize("content", [None, "osm\n"], ids=["missing", "unknown"])
def test_a_zone_with_no_label_base_chosen_is_refused(folders, content):
    label_base = zone_dir(folders) / "label_base"
    if content is None:
        label_base.unlink()
    else:
        label_base.write_text(content)

    result = run_check(folders)

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_KEY}: " in result.output and "cdngi, overture" in result.output
    assert f"{VAL_KEY}: ready to hand back" in result.output


def test_a_package_from_before_the_label_base_choice_is_refused(folders, tmp_path):
    flat = tmp_path / "flat" / TRAIN_ZONE
    flat.mkdir(parents=True)
    shutil.copy(gpkg(folders), flat)

    result = run_check(tmp_path / "flat")

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_ZONE}: {TRAIN_ZONE}.gpkg is a package from before the road label base choice" in result.output


def test_a_version_missing_its_reference_roads_is_refused(folders):
    reference = gpkg(folders, label_base="overture").with_name(f"{TRAIN_ZONE}_reference.gpkg")
    reference.unlink()

    result = run_check(folders, "--zone", TRAIN_ZONE)

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_KEY}: overture: no {TRAIN_ZONE}_reference.gpkg" in result.output


def test_a_version_holding_the_other_label_bases_geopackage_is_refused(folders):
    update(gpkg(folders, label_base="cdngi"), "UPDATE package_metadata SET label_base = 'overture'")

    result = run_check(folders, "--zone", TRAIN_ZONE)

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_KEY}: cdngi: its GeoPackage records road label base 'overture'" in result.output
