"""End-to-end tests of accepting and rejecting proposals in the review core,
on the train zone GeoPackage after ``detect``, read back from the GeoPackage."""

import shutil

import pandas as pd
import pyogrio
import pytest
from shapely.geometry import Point

from sentinel2data.cleaning import review
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE
from tests.sentinel2data.test_build_zones import run_build
from tests.sentinel2data.test_detect import gpkg, run_detect, update_in_place
from tests.sentinel2data.test_detect_gap import (
    in_one_road_graph_component,
    stored_roads,
)
from tests.sentinel2data.test_detect_reference import (
    CROSSING_ROAD,
    detect_overture,
    label_copies,
)
from tests.sentinel2data.test_geometry_detectors import add_roads, zone_line
from tests.sentinel2data.test_review import assert_same_rows, read
from tests.sentinel2data.test_review_service import ask


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


def test_the_queue_lists_proposals_then_flags_then_tiles(zone):
    kinds = [item.kind for item in review.build_queue(zone)]
    assert kinds[0] == "proposal"
    assert "flag" in kinds and "tile" in kinds
    assert kinds == sorted(kinds, key=["proposal", "flag", "tile"].index)


def gap_proposal(zone, shared_synthetic_zone):
    """The queue item of the gap case's proposal, and its labels fid."""
    end = Point(shared_synthetic_zone.cases["gap"].geometries[0].coords[-1])
    flags = read(zone, "flags")
    (item,) = [
        i
        for i in review.build_queue(zone)
        if i.kind == "proposal" and flags.geometry.loc[i.fid].distance(end) < 25.0
    ]
    return item, int(flags.loc[item.fid, "proposal_fid"])


def test_accepting_a_proposal_adds_its_connector_and_joins_the_two_roads(
    zone, zones, shared_synthetic_zone
):
    item, row = gap_proposal(zone, shared_synthetic_zone)
    before = read(zone, "labels")

    ask(zone, "apply_fix", fid=item.fid, annotator="Thandi")

    labels = read(zone, "labels")
    added = labels.loc[row]
    assert (added["status"], added["reason"], added["annotator"]) == (
        "added",
        "gap",
        "Thandi",
    )
    assert added.geometry.equals_exact(before.geometry.loc[row], 0)
    flag = read(zone, "flags").loc[item.fid]
    assert (bool(flag["reviewed"]), flag["annotator"]) == (True, "Thandi")
    a, b = stored_roads(zones, shared_synthetic_zone.cases["gap"].geometries)
    assert in_one_road_graph_component([a, b, added.geometry])
    assert_same_rows(labels.drop(index=row), before.drop(index=row))


def t_junction_with_a_gap(zones):
    """A kept through road and a branch ending 15 m short of it, in a free part
    of tile r0_c1, after ``detect``. Returns the through road's labels fid and
    the branch's gap proposal item."""
    add_roads(zones, zone_line((150, 8), (240, 8)), zone_line((195, 24), (195, 9.5)))
    through = max(read(gpkg(zones), "labels").index) - 1
    update_in_place(zones, "labels", "status", "kept", [through])
    run_detect(zones)
    labels = read(gpkg(zones), "labels")
    branch_end = Point(labels.geometry.loc[through + 1].coords[-1])
    flags = read(gpkg(zones), "flags")
    (item,) = [
        i
        for i in review.build_queue(gpkg(zones))
        if i.kind == "proposal" and flags.geometry.loc[i.fid].distance(branch_end) < 1
    ]
    return through, item


def test_accepting_a_connector_that_ends_mid_road_adds_a_vertex_to_that_road(zones):
    through, item = t_junction_with_a_gap(zones)
    zone = gpkg(zones)
    before = read(zone, "labels").loc[through]

    ask(zone, "apply_fix", fid=item.fid, annotator="Thandi")

    labels = read(zone, "labels")
    road = labels.loc[through]
    # Its line does not move, so it stays kept; only the connector is added.
    assert road["status"] == "kept"
    assert pd.isna(road["reason"]) and pd.isna(road["annotator"])
    connector = labels.geometry.loc[
        int(read(zone, "flags").loc[item.fid, "proposal_fid"])
    ]
    assert road.geometry.equals(before.geometry)  # same line, one more vertex
    assert len(road.geometry.coords) == len(before.geometry.coords) + 1
    branch = labels.geometry.loc[through + 1]
    assert in_one_road_graph_component([road.geometry, branch, connector])


def test_rejecting_a_proposal_removes_its_row_and_nothing_else(
    zone, shared_synthetic_zone
):
    item, row = gap_proposal(zone, shared_synthetic_zone)
    before = read(zone, "labels")

    ask(zone, "reject", fid=item.fid, annotator="Thandi")

    labels = read(zone, "labels")
    assert row not in labels.index
    assert_same_rows(labels, before.drop(index=row))
    flag = read(zone, "flags").loc[item.fid]
    assert (bool(flag["reviewed"]), flag["annotator"]) == (True, "Thandi")


@pytest.mark.parametrize(
    "first, then", [("apply_fix", "reject"), ("reject", "apply_fix")]
)
def test_rejecting_an_accepted_proposal_or_accepting_a_rejected_one_undoes_the_first(
    zones, tmp_path, first, then
):
    _, item = t_junction_with_a_gap(zones)
    zone, direct = gpkg(zones), tmp_path / "direct.gpkg"
    shutil.copy(zone, direct)
    ask(direct, then, fid=item.fid, annotator="Thandi")

    ask(zone, first, fid=item.fid, annotator="Sipho")
    ask(zone, then, fid=item.fid, annotator="Thandi")

    assert_same_rows(read(zone, "labels"), read(direct, "labels"))
    assert_same_rows(read(zone, "flags"), read(direct, "flags"))


@pytest.mark.parametrize("first", ["apply_fix", "reject"])
def test_undo_fix_on_a_proposal_puts_its_proposed_row_back(zones, first):
    _, item = t_junction_with_a_gap(zones)
    zone = gpkg(zones)
    before = read(zone, "labels")
    ask(zone, first, fid=item.fid, annotator="Sipho")

    answer = ask(zone, "undo_fix", fid=item.fid, annotator="Thandi", stay=True)

    assert_same_rows(read(zone, "labels"), before)
    flag = answer["state"]["item"]
    assert (flag["reviewed"], flag["fix_applied"], flag["rejected"]) == (
        True,
        False,
        False,
    )


@pytest.mark.parametrize("action", ["apply_fix", "reject"])
def test_detect_again_leaves_an_accepted_or_rejected_proposal_alone(
    zone, zones, shared_synthetic_zone, action
):
    item, _ = gap_proposal(zone, shared_synthetic_zone)
    ask(zone, action, fid=item.fid, annotator="Thandi")
    labels, flags = read(zone, "labels"), read(zone, "flags")

    run_detect(zones)

    assert_same_rows(read(zone, "labels"), labels)
    assert_same_rows(read(zone, "flags"), flags)


def test_a_zone_with_an_accepted_proposal_is_not_repackaged_without_overwrite(
    zone, zones, shared_synthetic_zone, baseline
):
    item, row = gap_proposal(zone, shared_synthetic_zone)
    ask(zone, "apply_fix", fid=item.fid, annotator="Thandi")

    result = run_build(
        shared_synthetic_zone, baseline, zones, "--zone", TRAIN_ZONE, expect_ok=False
    )

    assert result.exit_code != 0 and "--overwrite" in result.output
    assert read(zone, "labels").loc[row, "status"] == "added"


def test_a_restored_proposal_is_found_by_its_area(zone, shared_synthetic_zone):
    item, row = gap_proposal(zone, shared_synthetic_zone)
    connector = read(zone, "labels").geometry.loc[row]
    ask(zone, "reject", fid=item.fid, annotator="Thandi")
    ask(zone, "apply_fix", fid=item.fid, annotator="Thandi")

    found = pyogrio.read_dataframe(
        zone, layer="labels", bbox=connector.bounds, fid_as_index=True
    )
    assert row in found.index
    assert found.geometry.loc[row].equals_exact(connector, 0)


def test_accepting_a_proposal_edited_in_qgis_keeps_the_edit(
    zone, zones, shared_synthetic_zone
):
    item, row = gap_proposal(zone, shared_synthetic_zone)
    update_in_place(zones, "labels", "status", "deleted", [row])
    before = read(zone, "labels")

    ask(zone, "apply_fix", fid=item.fid, annotator="Thandi")

    assert_same_rows(read(zone, "labels"), before)
    assert bool(read(zone, "flags").loc[item.fid, "reviewed"])


def test_a_road_two_connectors_end_on_keeps_each_vertex_until_its_own_undo(zones):
    # Two branches ending 15 m short of one kept through road.
    add_roads(
        zones,
        zone_line((150, 8), (240, 8)),
        zone_line((170, 24), (170, 9.5)),
        zone_line((220, 24), (220, 9.5)),
    )
    through = max(read(gpkg(zones), "labels").index) - 2
    update_in_place(zones, "labels", "status", "kept", [through])
    run_detect(zones)
    zone = gpkg(zones)
    before = read(zone, "labels").loc[through]
    flags = read(zone, "flags")
    first, second = [
        i
        for i in review.build_queue(zone)
        if i.kind == "proposal"
        and flags.geometry.loc[i.fid].distance(before.geometry) < 20
    ]
    ask(zone, "apply_fix", fid=first.fid, annotator="Thandi")
    ask(zone, "apply_fix", fid=second.fid, annotator="Sipho")

    ask(zone, "reject", fid=first.fid, annotator="Thandi")
    road = read(zone, "labels").loc[through]
    assert road["status"] == "kept" and pd.isna(road["reason"])
    assert len(road.geometry.coords) == len(before.geometry.coords) + 1

    ask(zone, "reject", fid=second.fid, annotator="Sipho")
    road = read(zone, "labels").loc[through]
    assert road["status"] == "kept" and pd.isna(road["annotator"])
    assert road.geometry.equals_exact(before.geometry, 0)


def overture_proposal(zones, tmp_path, shared_synthetic_zone):
    """After ``detect`` with only the overture detector and an Overture road
    crossing the near_duplicate Streets: the north proposal's queue item, its
    labels fid, and the labels as they were."""
    detect_overture(
        zones,
        tmp_path,
        [*label_copies(shared_synthetic_zone), ("residential", CROSSING_ROAD)],
    )
    flags = read(gpkg(zones), "flags")
    north = Point(CROSSING_ROAD.coords[0])
    fid = int(flags.index[flags.geometry.covers(north)][0])
    (item,) = [
        i for i in review.build_queue(gpkg(zones)) if i.kind != "tile" and i.fid == fid
    ]
    return item, int(flags.loc[fid, "proposal_fid"]), read(gpkg(zones), "labels")


def test_accepting_an_overture_proposal_adds_it_with_overture_as_data_source(
    zones, tmp_path, shared_synthetic_zone
):
    item, row, _ = overture_proposal(zones, tmp_path, shared_synthetic_zone)
    assert item.kind == "proposal"

    ask(gpkg(zones), "apply_fix", fid=item.fid, annotator="Thandi")

    labels = read(gpkg(zones), "labels")
    added = labels.loc[row]
    assert (
        added["status"],
        added["reason"],
        added["data_source"],
        added["annotator"],
    ) == ("added", "additional_reference_road", "overture", "Thandi")
    street = stored_roads(
        zones, shared_synthetic_zone.cases["near_duplicate"].geometries
    )
    joined = [g for g in street if g.distance(added.geometry) < 1e-6]
    assert joined and in_one_road_graph_component([joined[0], added.geometry])


def test_rejecting_an_accepted_overture_proposal_removes_it(
    zones, tmp_path, shared_synthetic_zone
):
    item, row, before = overture_proposal(zones, tmp_path, shared_synthetic_zone)
    ask(gpkg(zones), "apply_fix", fid=item.fid, annotator="Thandi")

    ask(gpkg(zones), "reject", fid=item.fid, annotator="Thandi")

    labels = read(gpkg(zones), "labels")
    assert row not in labels.index
    assert_same_rows(labels, before.drop(index=row))


def test_the_fix_of_an_overture_proposal_names_its_row_and_source(
    zones, tmp_path, shared_synthetic_zone
):
    item, row, _ = overture_proposal(zones, tmp_path, shared_synthetic_zone)

    fix = ask(gpkg(zones), "go_to", kind=item.kind, fid=item.fid)["state"]["fix"]

    assert fix == {
        "text": "Apply fix adds the proposed road as additional_reference_road, "
        "data source overture. Reject removes it.",
        "labels": [row],
    }


def test_the_fix_of_a_proposal_says_what_apply_fix_or_reject_did(
    zone, shared_synthetic_zone
):
    item, row = gap_proposal(zone, shared_synthetic_zone)

    accepted = ask(zone, "apply_fix", fid=item.fid, annotator="Thandi", stay=True)
    assert accepted["state"]["fix"] == {
        "text": "The fix added the proposed road as gap. "
        "Undo fix makes it a proposal again.",
        "labels": [row],
    }
    rejected = ask(zone, "reject", fid=item.fid, annotator="Thandi", stay=True)
    assert rejected["state"]["fix"] == {
        "text": "Reject removed the proposed road. Undo fix puts it back.",
        "labels": [],
    }
