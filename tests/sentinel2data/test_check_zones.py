"""End-to-end tests of ``check-zones``, which an annotator runs before
hand-back, on the packaged synthetic zones. In a fresh package, labels fid n
is the single kept row of raw_id n."""

import sqlite3
from contextlib import closing

import pyogrio
import shapely
from typer.testing import CliRunner

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE, VAL_ZONE
from tests.sentinel2data.test_build_zones import zone_dir

TRAIN_KEY = f"B/Train/{TRAIN_ZONE}"
VAL_KEY = f"C/Val/{VAL_ZONE}"


def gpkg(zones, zone=TRAIN_ZONE):
    return zone_dir(zones, zone) / f"{zone}.gpkg"


def run_check(zones, *extra):
    return CliRunner().invoke(app, ["check-zones", "--zones-dir", str(zones), *extra])


def update(path, sql, *params):
    with closing(sqlite3.connect(path)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.execute(sql, params)


def test_fresh_zones_are_ready_to_hand_back(zones):
    result = run_check(zones)

    assert result.exit_code == 0, result.output
    assert f"{TRAIN_KEY}: ready to hand back" in result.output
    assert f"{VAL_KEY}: ready to hand back" in result.output


def test_a_reason_its_status_does_not_allow_is_refused_with_the_row_and_where_it_is(zones):
    update(gpkg(zones), "UPDATE labels SET status = 'deleted', reason = 'gap' WHERE fid = 1")
    update(gpkg(zones), "UPDATE labels SET status = 'modified', reason = 'temporally_added' WHERE fid = 2")
    labels = pyogrio.read_dataframe(gpkg(zones), layer="labels", fid_as_index=True)
    at = {fid: shapely.get_coordinates(labels.geometry[fid].representative_point())[0] for fid in (1, 2)}

    result = run_check(zones)

    assert result.exit_code == 1
    assert (
        f"Not ready {TRAIN_KEY}: label fid 1: illegal status/reason pair: deleted with reason 'gap'; deleted allows "
        "stub, missing_reference_road, invalid_car_reference_road, identified_satellite_no_road, duplicate "
        f"(at {at[1][0]:.1f}, {at[1][1]:.1f})"
    ) in result.output
    assert (
        f"Not ready {TRAIN_KEY}: label fid 2: illegal reason: 'temporally_added' is not in the label layer standard "
        f"(at {at[2][0]:.1f}, {at[2][1]:.1f})"
    ) in result.output
    # The other zones are still checked.
    assert f"{VAL_KEY}: ready to hand back" in result.output
    assert "1 zone(s) not ready to hand back" in result.output


def test_a_package_of_an_older_version_is_refused(zones):
    update(gpkg(zones), "UPDATE package_metadata SET package_version = 2")

    result = run_check(zones, "--zone", TRAIN_ZONE)

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_KEY}: package version 2, but this code checks version 3; migrate the zone first" in (
        result.output
    )


def test_a_zone_still_open_in_qgis_is_refused(zones):
    gpkg(zones).with_name(f"{TRAIN_ZONE}.gpkg-wal").touch()

    result = run_check(zones, "--zone", TRAIN_ZONE)

    assert result.exit_code == 1
    assert f"Not ready {TRAIN_KEY}: {TRAIN_ZONE}.gpkg is open in another program" in result.output
