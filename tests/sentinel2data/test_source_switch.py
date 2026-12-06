"""Switching an area's labels to the second source and back, on the train
zone GeoPackage after ``detect``, with a hand-made ``<zone>_overture.gpkg``."""

import json

import geopandas as gpd
import pytest
import shapely
from shapely import ops

from sentinel2data.cleaning import review
from sentinel2data.cleaning.contract import OVERTURE_LAYER, ROAD_STATUSES
from sentinel2data.cleaning.review_service import handle
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_review import assert_same_rows, read


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


def write_overture(zone, roads):
    """Write ``roads`` (road_class -> lines) as the zone's second source."""
    classes = [cls for cls, lines in roads for _ in lines]
    lines = [line for _, group in roads for line in group]
    frame = gpd.GeoDataFrame(
        {"road_class": classes}, geometry=lines, crs=read(zone, "labels").crs
    )
    frame.to_file(review.overture_path(zone), layer=OVERTURE_LAYER, driver="GPKG")


def write_overture_copies(zone):
    """Give the zone a second source: every label row, 3 m off, residential."""
    labels = read(zone, "labels")
    write_overture(zone, [("residential", list(labels.geometry.translate(3.0, 3.0)))])


@pytest.fixture
def scene(zone):
    """The longest label row, a box over a short stretch of it a quarter of
    the way along, and Overture roads around it. Returns (row fid, box,
    the Overture fids the switch should add)."""
    labels = read(zone, "labels")
    fid = labels.geometry.length.idxmax()
    road = labels.geometry[fid]
    at = road.length / 4
    centre = road.interpolate(at)
    box = shapely.box(centre.x - 10, centre.y - 10, centre.x + 10, centre.y + 10)
    beside = road.offset_curve(3.0)
    write_overture(
        zone,
        [
            # Fid 1: the same road, 3 m off, across the box.
            ("residential", [ops.substring(beside, at - 30, at + 30)]),
            # Fid 2: the rest of the same road, away from the box: it comes
            # in because it runs along the switched-out row.
            ("primary", [ops.substring(beside, at + 60, road.length)]),
            # Fid 3: a footway across the box: not a road class.
            (
                "footway",
                [
                    shapely.LineString(
                        [(box.bounds[0], centre.y), (box.bounds[2], centre.y)]
                    )
                ],
            ),
            # Fid 4: a cross street over the row's far end, mostly not along it.
            ("residential", [_across(road, road.length * 3 / 4, 100.0)]),
        ],
    )
    return fid, box, {1, 2}


def _across(line, at, length):
    """A straight line ``length`` long across ``line`` at distance ``at``."""
    p, q = line.interpolate(at), line.interpolate(at + 1.0)
    dx, dy = q.x - p.x, q.y - p.y
    norm = (dx * dx + dy * dy) ** 0.5
    nx, ny = -dy / norm * length / 2, dx / norm * length / 2
    return shapely.LineString([(p.x + nx, p.y + ny), (p.x - nx, p.y - ny)])


def switch_logs(zone):
    import sqlite3

    with sqlite3.connect(zone) as con:
        rows = con.execute("SELECT role, source_fid FROM source_switch_rows").fetchall()
    return rows


def test_a_switch_swaps_every_road_touching_the_box_whole(zone, scene):
    fid, box, expected = scene
    before = read(zone, "labels")
    touching = before[
        before["status"].isin(ROAD_STATUSES) & before.intersects(box)
    ].index

    done = review.switch_to_overture(zone, box.bounds, annotator="Thandi")

    after = read(zone, "labels")
    assert fid in touching and sorted(done.replaced) == sorted(touching)
    replaced = after.loc[list(done.replaced)]
    assert set(zip(replaced["status"], replaced["defect"], replaced["annotator"])) == {
        ("deleted", "replaced", "Thandi")
    }
    # Whole rows: the switched-out geometry is untouched.
    assert replaced.geometry.geom_equals(before.loc[list(done.replaced)].geometry).all()
    added = after.loc[list(done.added)]
    assert sorted(
        source for role, source in switch_logs(zone) if role == "added"
    ) == sorted(expected)
    assert set(zip(added["status"], added["defect"])) == {("added", "replaced")}
    assert added["raw_id"].isna().all()
    assert sorted(added["road_class"]) == ["Main Road", "Street"]
    assert sorted(added["buffer"]) == [4.0, 8.0]


def test_switching_back_restores_every_row_exactly(zone, scene):
    _, box, _ = scene
    before = read(zone, "labels")
    review.switch_to_overture(zone, box.bounds, annotator="Thandi")

    done = review.switch_back(zone, box.bounds)

    assert done.kept == () and done.restored and done.removed
    assert_same_rows(read(zone, "labels"), before)
    assert switch_logs(zone) == []


def test_switching_back_leaves_a_row_edited_since(zone, scene):
    _, box, _ = scene
    done = review.switch_to_overture(zone, box.bounds, annotator="Thandi")
    edited = done.added[0]
    with review._writing(zone) as con:  # as QGIS saves a hand edit
        con.execute("UPDATE labels SET annotator = 'Sipho' WHERE fid = ?", (edited,))

    back = review.switch_back(zone, box.bounds)

    assert back.kept == (edited,)
    assert edited in read(zone, "labels").index
    assert set(back.removed) == set(done.added) - {edited}


def test_a_second_switch_over_the_same_box_doubles_nothing(zone, scene):
    _, box, _ = scene
    review.switch_to_overture(zone, box.bounds, annotator="Thandi")
    with pytest.raises(review.NothingToSwitch):
        review.switch_to_overture(zone, box.bounds, annotator="Thandi")


def test_switching_back_where_nothing_was_switched_is_refused(zone, scene):
    _, box, _ = scene
    with pytest.raises(review.NothingToSwitch):
        review.switch_back(zone, box.bounds)


def test_a_zone_without_overture_roads_cannot_switch(zone):
    box = read(zone, "labels").geometry.iloc[0].envelope
    with pytest.raises(review.NoSecondSource):
        review.switch_to_overture(zone, box.bounds, annotator="Thandi")


def test_the_service_switches_and_switches_back(zone, scene):
    _, box, expected = scene

    def ask(op, **args):
        answer = json.loads(json.dumps(handle({"op": op, "gpkg": str(zone), **args})))
        assert answer["ok"], answer
        return answer

    switched = ask("switch_to_overture", extent=list(box.bounds), annotator="Thandi")[
        "switched"
    ]
    assert switched["added"] == len(expected) and switched["replaced"] >= 1
    back = ask("switch_back", extent=list(box.bounds))["switched_back"]
    assert back["switches"] == [switched["switch"]]
    assert (back["restored"], back["removed"], back["kept"]) == (
        switched["replaced"],
        switched["added"],
        [],
    )
