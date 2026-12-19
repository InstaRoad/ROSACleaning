"""The review service: the JSON-lines layer the QGIS plugin drives the review
core through, on the train zone GeoPackage after ``detect``.

The annotator's actions on flags and chips are tested here, at the seam the
plugin uses."""

import json
import sqlite3
import sys

import geopandas as gpd
import pandas as pd
import pyogrio
import pytest
import shapely

from sentinel2data.cleaning import packager, review
from sentinel2data.cleaning.contract import chip_name
from sentinel2data.cleaning.qgis_plugin.rosa_review_queue.client import ReviewClient
from sentinel2data.cleaning.review_service import Service
from tests.sentinel2data.test_detect import gpkg, raw_id_of, run_detect, update_in_place
from tests.sentinel2data.test_geometry_detectors import add_roads, zone_line
from tests.sentinel2data.test_review import (
    AREA_DELETING,
    add_additional_reference_road_flag,
    add_area_flag,
    assert_same_rows,
    detect_with_stub_hidden,
    flag_of_type,
    missing_road_area,
    read,
    split_dead_end,
)


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


def handle(request: dict, service: Service | None = None) -> dict:
    """``request`` answered by ``service``, or by a fresh one, as on a service
    restart, so a test with no undo or redo needs no session."""
    return (service or Service()).handle(request)


def ask(zone, op, service: Service | None = None, **args):
    """The answer from ``service``, or a fresh one, as it arrives over the wire."""
    request = {"op": op, "gpkg": str(zone), **args}
    response = json.loads(json.dumps(handle(request, service)))
    assert response["ok"], response
    return response


def refused(zone, op, service: Service | None = None, **args):
    """The answer to a request the service refuses, after checking that the
    flags, labels and chips are unchanged."""
    flags, labels, chips = (
        read(zone, "flags"),
        read(zone, "labels"),
        read(zone, "chips"),
    )
    response = handle({"op": op, "gpkg": str(zone), **args}, service)
    assert response["ok"] is False, response
    assert response["error"]
    assert_same_rows(read(zone, "flags"), flags)
    assert_same_rows(read(zone, "labels"), labels)
    assert_same_rows(read(zone, "chips"), chips)
    return response


def reviewed(zone, fid) -> tuple:
    """Flag ``fid``'s ``reviewed`` and ``annotator`` as stored."""
    flag = read(zone, "flags").loc[fid]
    return (
        bool(flag["reviewed"]),
        None if pd.isna(flag["annotator"]) else flag["annotator"],
    )


def chip_state(zone, fid) -> tuple:
    """Chip ``fid``'s ``reviewed`` and ``annotator`` as stored."""
    chip = read(zone, "chips").loc[fid]
    return (
        bool(chip["reviewed"]),
        None if pd.isna(chip["annotator"]) else chip["annotator"],
    )


def test_state_gives_the_current_item_chip_and_progress(zone):
    first = review.build_queue(zone)[0]
    first_chip = review.chips(zone)[0]
    state = ask(zone, "state")["state"]
    assert state["item"]["kind"] == first.kind
    assert state["item"]["fid"] == first.fid == state["items"][0][0]
    assert state["item"]["reviewed"] is False
    assert state["item"]["extent"] == list(first.extent)
    assert state["chip"]["fid"] == first_chip.fid
    assert state["chip"]["chip"] == "A1"
    assert state["chip"]["reviewed"] is False
    assert state["chip_index"] == 0
    assert (state["index"], state["length"]) == (0, len(review.build_queue(zone)))
    p = review.progress(zone)
    assert state["progress"] == {
        "done": 0,
        "total": 32,
        "remaining": 32,
        "flags_reviewed": 0,
        "flags_total": p.flags_total,
        "chips_reviewed": 0,
        "chips_total": 32,
        "categories_done": False,
    }


# Apply fix


def test_apply_fix_on_a_stub_deletes_its_row_and_marks_the_flag_reviewed(
    zone, zones, shared_synthetic_zone
):
    stub_road = shared_synthetic_zone.cases["dangling_stub"].geometries[1]
    stub_raw_id = raw_id_of(zones, stub_road)
    fid = flag_of_type(zone, "stub").fid
    before = read(zone, "labels")

    answer = ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    after = read(zone, "labels")
    assert len(after) == len(before)  # a deletion never removes a row
    deleted = after[after["status"] == "deleted"]
    assert deleted["raw_id"].tolist() == [stub_raw_id]
    assert list(zip(deleted["reason"], deleted["annotator"])) == [("stub", "Thandi")]
    assert answer["deleted"] == deleted.index.tolist()
    untouched = after.index != deleted.index[0]
    assert_same_rows(after[untouched], before[untouched])
    assert reviewed(zone, fid) == (True, "Thandi")
    others = read(zone, "flags").drop(index=fid)
    assert not others["reviewed"].astype(bool).any()
    assert others["annotator"].isna().all()


def test_apply_fix_on_a_duplicate_deletes_only_the_covered_row(
    zone, zones, shared_synthetic_zone
):
    # The first Street is the shorter one, so the other covers it.
    covered, other = (
        raw_id_of(zones, g)
        for g in shared_synthetic_zone.cases["near_duplicate"].geometries
    )
    before = read(zone, "labels")

    ask(zone, "apply_fix", fid=flag_of_type(zone, "duplicate").fid, annotator="Thandi")

    after = read(zone, "labels")
    deleted = after[after["status"] == "deleted"]
    assert deleted["raw_id"].tolist() == [covered]
    assert list(zip(deleted["reason"], deleted["annotator"])) == [
        ("duplicate", "Thandi")
    ]
    assert after.loc[after["raw_id"] == other, "status"].tolist() == ["kept"]
    untouched = after.index != deleted.index[0]
    assert_same_rows(after[untouched], before[untouched])


def test_apply_fix_on_a_duplicate_on_the_longer_row_deletes_that_row(zones):
    # A 19 m row is too short to be the covered row, so the flag sits on the
    # 22 m row it lies along, although the short row runs through its middle.
    long, short = (
        zone_line((200, 40), (202.2, 40)),
        zone_line((200.15, 40), (202.05, 40)),
    )
    add_roads(zones, long, short)
    run_detect(zones)
    zone = gpkg(zones)
    (fid,) = [
        f
        for f, row in read(zone, "flags").iterrows()
        if row["type"] == "duplicate" and row.geometry.distance(long) < 1e-6
    ]

    ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    labels = read(zone, "labels")
    deleted = labels[labels["status"] == "deleted"].geometry
    assert len(deleted) == 1 and deleted.iloc[0].equals_exact(long, 1e-6)


@pytest.mark.parametrize("flag_type", AREA_DELETING)
def test_apply_fix_on_an_area_flag_deletes_the_rows_it_names_with_its_type_as_reason(
    zone, zones, shared_synthetic_zone, flag_type
):
    (long, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    fid = add_area_flag(
        zone, missing_road_area(long, last), [long_id, last_id], flag_type
    )

    answer = ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    labels = read(zone, "labels")
    rows = labels[labels["raw_id"].isin([long_id, last_id])]
    assert sorted(answer["deleted"]) == sorted(rows.index)
    assert (
        list(zip(rows["status"], rows["reason"], rows["annotator"]))
        == [("deleted", flag_type, "Thandi")] * 2
    )
    assert reviewed(zone, fid) == (True, "Thandi")


@pytest.mark.parametrize("flag_type", AREA_DELETING)
def test_apply_fix_on_an_area_flag_keeps_named_rows_that_run_outside_it(
    zone, zones, shared_synthetic_zone, flag_type
):
    (_, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    fid = add_area_flag(zone, last.buffer(15.0).envelope, [long_id, last_id], flag_type)

    ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    status = read(zone, "labels").set_index("raw_id")["status"]
    assert (status[last_id], status[long_id]) == ("deleted", "kept")


@pytest.mark.parametrize("flag_type", AREA_DELETING)
def test_apply_fix_on_an_area_flag_with_no_named_row_inside_it_is_refused(
    zone, zones, shared_synthetic_zone, flag_type
):
    (long, long_id), _ = split_dead_end(zones, shared_synthetic_zone)
    middle = shapely.line_interpolate_point(long, 0.5, normalized=True)
    fid = add_area_flag(zone, middle.buffer(50.0).envelope, [long_id], flag_type)

    answer = refused(zone, "apply_fix", fid=fid, annotator="Thandi")

    assert answer["error_type"] == "NothingToDelete"
    assert "split" in answer["error"].lower() and "by hand" in answer["error"]
    assert "needs_qgis" not in answer["error"]


def previewed_and_deleted(zone, fid) -> tuple[list, list]:
    """The labels fids the fix preview shows on moving to flag ``fid``, and
    the ones Apply fix on it then deletes."""
    preview = ask(zone, "select_flag", fid=fid)["state"]["fix"]["labels"]
    deleted = ask(zone, "apply_fix", fid=fid, annotator="Thandi")["deleted"]
    return preview, deleted


def add_label_rows(zone, lines, raw_ids):
    """Append ``kept`` labels rows along ``lines`` with ``raw_ids`` (None for
    a road drawn by hand), the way QGIS saves new rows. Returns their fids."""
    labels = read(zone, "labels")
    new = labels.iloc[[0] * len(lines)].set_geometry(list(lines), crs=labels.crs)
    new["raw_id"] = pd.array(raw_ids, dtype="Int64")
    new["status"] = "kept"
    pyogrio.write_dataframe(
        new.reset_index(drop=True), zone, layer="labels", append=True
    )
    return read(zone, "labels").index[-len(lines) :].tolist()


@pytest.mark.parametrize("flag_type", ["stub", "duplicate"])
def test_the_fix_preview_shows_the_rows_apply_fix_deletes(
    zone, zones, shared_synthetic_zone, flag_type
):
    case = {"stub": "dangling_stub", "duplicate": "near_duplicate"}[flag_type]
    road = shared_synthetic_zone.cases[case].geometries[1 if flag_type == "stub" else 0]
    labels = read(zone, "labels")
    rows = labels.index[
        (labels["raw_id"] == raw_id_of(zones, road)).to_numpy()
    ].tolist()
    # A road drawn by hand over the named one, with no raw_id.
    add_label_rows(zone, [road], [None])

    preview, deleted = previewed_and_deleted(zone, flag_of_type(zone, flag_type).fid)

    assert preview == deleted == rows


@pytest.mark.parametrize("flag_type", AREA_DELETING)
def test_the_fix_preview_of_an_area_flag_shows_only_named_rows_inside_it(
    zone, zones, shared_synthetic_zone, flag_type
):
    _, (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    area = last.buffer(15.0).envelope
    labels = read(zone, "labels")
    (row,) = labels.index[(labels["raw_id"] == last_id).to_numpy()]
    x0, y0, x1, _ = area.bounds
    # A piece of the named road split off in QGIS just outside the flag, and
    # a road drawn by hand inside it, with no raw_id.
    add_label_rows(
        zone,
        [shapely.LineString([(x0, y0 - 0.5), (x1, y0 - 0.5)]), last],
        [last_id, None],
    )
    fid = add_area_flag(zone, area, [last_id], flag_type)

    preview, deleted = previewed_and_deleted(zone, fid)

    assert preview == deleted == [row]


def test_the_fix_preview_handles_a_flag_naming_many_raw_ids(
    zone, zones, shared_synthetic_zone
):
    (long, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    labels = read(zone, "labels")
    rows = labels.index[labels["raw_id"].isin([long_id, last_id]).to_numpy()].tolist()
    # More raw_ids than SQLite takes as query parameters.
    absent = range(10_000_000, 10_040_000)
    fid = add_area_flag(
        zone, missing_road_area(long, last), [long_id, last_id, *absent]
    )

    preview, deleted = previewed_and_deleted(zone, fid)

    assert preview == deleted == rows


def test_apply_fix_on_an_additional_reference_road_flag_needs_a_road_drawn_inside_it(
    zone,
):
    labels = read(zone, "labels")
    road = labels.index[0]
    fid = add_additional_reference_road_flag(
        zone, labels.geometry.iloc[0].buffer(15.0).envelope
    )

    # Only the raw road, still kept, lies inside: nothing was drawn.
    answer = refused(zone, "apply_fix", fid=fid, annotator="Thandi")
    assert answer["error_type"] == "NoRoadDrawn"
    assert "draw" in answer["error"].lower() and "by hand" in answer["error"]
    assert "needs_qgis" not in answer["error"]

    with review._writing(zone) as con:  # as QGIS saves a drawn road
        con.execute("UPDATE labels SET status = 'added' WHERE fid = ?", (int(road),))
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")
    assert reviewed(zone, fid) == (True, "Thandi")


def test_apply_fix_leaves_a_row_already_deleted_as_it_is(
    zone, zones, shared_synthetic_zone
):
    (long, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    fid = add_area_flag(zone, missing_road_area(long, last), [long_id, last_id])
    labels = read(zone, "labels")
    (last_fid,) = labels.index[labels["raw_id"] == last_id]
    # Deleted in QGIS, as a duplicate.
    for column, value in [
        ("status", "deleted"),
        ("reason", "duplicate"),
        ("annotator", "Sipho"),
    ]:
        update_in_place(zones, "labels", column, value, [int(last_fid)])

    answer = ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    stored = read(zone, "labels").loc[last_fid]
    assert last_fid not in answer["deleted"]
    assert (stored["reason"], stored["annotator"]) == ("duplicate", "Sipho")


def test_apply_fix_again_changes_nothing(zone):
    fid = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")
    labels = read(zone, "labels")

    assert ask(zone, "apply_fix", fid=fid, annotator="Sipho")["deleted"] == []

    assert_same_rows(read(zone, "labels"), labels)
    assert reviewed(zone, fid) == (True, "Thandi")


@pytest.mark.parametrize("op", ["apply_fix", "reject"])
def test_repeating_a_fix_or_rejection_marks_the_flag_reviewed_again(zone, op):
    proposal = next(i for i in review.build_queue(zone) if i.is_proposal)
    ask(zone, op, fid=proposal.fid, annotator="Thandi")
    ask(zone, "mark_reviewed", fid=proposal.fid, reviewed=False, annotator="Thandi")
    labels_before = read(zone, "labels")

    ask(zone, op, fid=proposal.fid, annotator="Sipho")

    assert reviewed(zone, proposal.fid) == (True, "Sipho")
    assert_same_rows(read(zone, "labels"), labels_before)


def test_apply_fix_on_a_flag_only_type_marks_it_reviewed_and_changes_no_label(zone):
    fid = flag_of_type(zone, "crossing").fid
    labels = read(zone, "labels")

    assert ask(zone, "apply_fix", fid=fid, annotator="Thandi")["deleted"] == []

    assert_same_rows(read(zone, "labels"), labels)
    assert reviewed(zone, fid) == (True, "Thandi")


# Mark reviewed


@pytest.mark.parametrize("flag_type", ["stub", "crossing"])
def test_mark_reviewed_sets_and_clears_reviewed_and_changes_no_label(zone, flag_type):
    fid = flag_of_type(zone, flag_type).fid
    labels = read(zone, "labels")

    ask(zone, "mark_reviewed", fid=fid, reviewed=True, annotator="Thandi")
    assert reviewed(zone, fid) == (True, "Thandi")
    ask(zone, "mark_reviewed", fid=fid, reviewed=False, annotator="Sipho")
    assert reviewed(zone, fid) == (False, "Sipho")

    assert_same_rows(read(zone, "labels"), labels)


def test_unmarking_a_fixed_flag_keeps_its_fix(zone):
    fid = flag_of_type(zone, "stub").fid
    (row,) = ask(zone, "apply_fix", fid=fid, annotator="Thandi")["deleted"]

    state = ask(
        zone, "mark_reviewed", fid=fid, reviewed=False, annotator="Thandi", stay=True
    )

    assert read(zone, "labels").loc[row, "status"] == "deleted"
    assert (
        state["state"]["item"]["reviewed"],
        state["state"]["item"]["fix_applied"],
    ) == (
        False,
        True,
    )


# Undo fix


def test_undo_fix_on_a_stub_restores_its_row_and_keeps_the_flag_reviewed(zone):
    fid = flag_of_type(zone, "stub").fid
    before = read(zone, "labels")
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    ask(zone, "undo_fix", fid=fid, annotator="Sipho")

    assert_same_rows(read(zone, "labels"), before)
    assert reviewed(zone, fid) == (True, "Sipho")


def test_undo_fix_on_a_duplicate_restores_the_covered_row(zone):
    fid = flag_of_type(zone, "duplicate").fid
    before = read(zone, "labels")
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    ask(zone, "undo_fix", fid=fid, annotator="Thandi")

    assert_same_rows(read(zone, "labels"), before)


def test_undo_fix_on_a_missing_reference_road_restores_its_rows_with_no_reason(
    zone, zones, shared_synthetic_zone
):
    (long, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    fid = add_area_flag(zone, missing_road_area(long, last), [long_id, last_id])
    before = read(zone, "labels")
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    ask(zone, "undo_fix", fid=fid, annotator="Thandi")

    after = read(zone, "labels")
    assert_same_rows(after, before)
    restored = after[after["raw_id"].isin([long_id, last_id])]
    assert set(restored["status"]) == {"kept"}
    assert all(pd.isna(reason) for reason in restored["reason"])


def test_undo_fix_restores_a_modified_row_with_its_own_reason(
    zone, zones, shared_synthetic_zone
):
    stub_road = shared_synthetic_zone.cases["dangling_stub"].geometries[1]
    labels = read(zone, "labels")
    (row,) = labels.index[labels["raw_id"] == raw_id_of(zones, stub_road)]
    for column, value in [
        ("status", "modified"),
        ("reason", "misalignment"),
        ("annotator", "Sipho"),
    ]:
        update_in_place(zones, "labels", column, value, [int(row)])
    before = read(zone, "labels")
    fid = flag_of_type(zone, "stub").fid

    assert ask(zone, "apply_fix", fid=fid, annotator="Thandi")["deleted"] == [row]
    ask(zone, "undo_fix", fid=fid, annotator="Thandi")

    assert_same_rows(read(zone, "labels"), before)


def test_apply_fix_after_undo_fix_deletes_again(zone):
    fid = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")
    ask(zone, "undo_fix", fid=fid, annotator="Thandi")

    deleted = ask(zone, "apply_fix", fid=fid, annotator="Sipho")["deleted"]

    labels = read(zone, "labels")
    assert labels.index[labels["status"] == "deleted"].tolist() == deleted
    assert len(deleted) == 1
    assert labels.loc[deleted[0], ["reason", "annotator"]].tolist() == ["stub", "Sipho"]
    assert reviewed(zone, fid) == (True, "Sipho")


def test_undo_fix_keeps_a_row_changed_in_qgis_after_the_deletion(zone, zones):
    fid = flag_of_type(zone, "stub").fid
    (row,) = ask(zone, "apply_fix", fid=fid, annotator="Thandi")["deleted"]
    # Restored by hand in QGIS, then redrawn.
    update_in_place(zones, "labels", "status", "modified", [int(row)])
    update_in_place(zones, "labels", "reason", "misalignment", [int(row)])

    ask(zone, "undo_fix", fid=fid, annotator="Thandi")

    stored = read(zone, "labels").loc[row]
    assert (stored["status"], stored["reason"]) == ("modified", "misalignment")


def test_undo_fix_leaves_a_row_deleted_while_another_flag_still_deletes_it(
    zone, zones, shared_synthetic_zone
):
    (long, long_id), (last, last_id) = split_dead_end(zones, shared_synthetic_zone)
    first = add_area_flag(zone, missing_road_area(long, last), [long_id, last_id])
    second = add_area_flag(
        zone, last.buffer(15.0).envelope, [last_id], "invalid_car_reference_road"
    )
    ask(zone, "apply_fix", fid=first, annotator="Thandi")
    ask(zone, "apply_fix", fid=second, annotator="Sipho")

    ask(zone, "undo_fix", fid=first, annotator="Thandi")
    labels = read(zone, "labels").set_index("raw_id")
    assert (labels.loc[long_id, "status"], labels.loc[last_id, "status"]) == (
        "kept",
        "deleted",
    )
    # The row is now the second flag's deletion.
    assert labels.loc[last_id, ["reason", "annotator"]].tolist() == [
        "invalid_car_reference_road",
        "Sipho",
    ]

    ask(zone, "undo_fix", fid=second, annotator="Sipho")
    assert read(zone, "labels").set_index("raw_id").loc[last_id, "status"] == "kept"


def test_undo_fix_on_a_flag_with_no_fix_is_refused(zone):
    fid = flag_of_type(zone, "crossing").fid
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")

    answer = refused(zone, "undo_fix", fid=fid, annotator="Thandi")
    assert answer["error_type"] == "NoFixToUndo"


# Reject


def test_reject_on_a_flag_that_is_not_a_proposal_is_refused(zone):
    answer = refused(
        zone, "reject", fid=flag_of_type(zone, "stub").fid, annotator="Thandi"
    )
    assert answer["error_type"] == "ValueError"


# Chips: assignment, navigation, and marking reviewed


def keep_tile_r1_c0(zone):
    """Promote ``r1_c0`` to ``kept`` and add its 16 chips so the synthetic train
    zone has a 2x2 tile grid with one dropped tile (``r1_c1``)."""
    tiles = read(zone, "tiles")
    (tile_fid,) = tiles.index[(tiles["row"] == 1) & (tiles["col"] == 0)]
    with review._writing(zone) as con:
        con.execute("UPDATE tiles SET status = 'kept' WHERE fid = ?", (int(tile_fid),))
    boxes = packager.chip_boxes(tiles.geometry.loc[tile_fid].bounds)
    grid = [(4 + r, c) for r in range(4) for c in range(4)]
    added = gpd.GeoDataFrame(
        {
            "tile_fid": pd.array([int(tile_fid)] * len(boxes), dtype="int64"),
            "chip": pd.array([chip_name(r, c) for r, c in grid], dtype="string"),
            "grid_row": pd.array([r for r, _ in grid], dtype="int64"),
            "grid_col": pd.array([c for _, c in grid], dtype="int64"),
            "reviewed": [False] * len(boxes),
            "annotator": pd.array([None] * len(boxes), dtype="string"),
        },
        geometry=boxes,
        crs=tiles.crs,
    )
    pyogrio.write_dataframe(added, zone, layer="chips", append=True)


def walk_chips(zone, **args) -> list[str]:
    """Step through every chip from start to finish via ``next_chip`` and return
    each one's name."""
    state = ask(zone, "state", **args)["state"]
    seen = [state["chip"]["chip"]]
    while True:
        step = ask(zone, "next_chip", **args)
        if not step["moved"]:
            break
        seen.append(step["state"]["chip"]["chip"])
    return seen


def expected_chip_grid_order(pattern: str) -> list[str]:
    """Independent worked order over the 3 kept tiles (0,0), (0,1), (1,0) with
    tile (1,1) dropped: the chip names of the zone's 8x8 chip grid, columns
    A..H west to east and rows 1..8 north to south, less tile (1,1)'s E5..H8."""
    kept = {
        f"{letter}{number}"
        for number in range(1, 9)
        for letter in "ABCDEFGH"
        if not (number >= 5 and letter >= "E")
    }
    rows = [[f"{letter}{number}" for letter in "ABCDEFGH"] for number in range(1, 9)]
    columns = [[f"{letter}{number}" for number in range(1, 9)] for letter in "ABCDEFGH"]
    lines = {
        "rows": rows,
        "snake_rows": [r if i % 2 == 0 else r[::-1] for i, r in enumerate(rows)],
        "columns": columns,
        "snake_columns": [c if i % 2 == 0 else c[::-1] for i, c in enumerate(columns)],
    }[pattern]
    return [name for line in lines for name in line if name in kept]


@pytest.mark.parametrize("pattern", ["rows", "snake_rows", "columns", "snake_columns"])
def test_chip_order_patterns_walk_the_whole_grid_skipping_dropped_tiles(zone, pattern):
    keep_tile_r1_c0(zone)
    expected = expected_chip_grid_order(pattern)
    assert len(expected) == 48

    # Walk forward from the first chip in this pattern.
    forward = walk_chips(zone, chip_order=pattern)
    assert forward == expected

    # Walk backward from the last chip back to the first.
    backward = [forward[-1]]
    while True:
        step = ask(zone, "previous_chip", chip_order=pattern)
        if not step["moved"]:
            break
        backward.append(step["state"]["chip"]["chip"])
    assert list(reversed(backward)) == expected


def test_each_chip_answer_gives_its_tile_extent_and_reviewed_as_stored(zone):
    keep_tile_r1_c0(zone)
    stored = read(zone, "chips")
    marked = int(stored.index[5])
    ask(zone, "set_chip_reviewed", fid=marked, reviewed=True, annotator="Thandi")
    tiles = read(zone, "tiles")
    while ask(zone, "previous_chip")["moved"]:
        pass

    answered = [ask(zone, "state")["state"]["chip"]]
    while (step := ask(zone, "next_chip"))["moved"]:
        answered.append(step["state"]["chip"])

    assert sorted(c["fid"] for c in answered) == sorted(stored.index.astype(int))
    for chip in answered:
        row = stored.loc[chip["fid"]]
        tile = tiles.loc[int(row["tile_fid"])]
        assert chip == {
            "fid": chip["fid"],
            "tile_fid": int(row["tile_fid"]),
            "tile_id": tile["tile_id"],
            "chip": row["chip"],
            "grid_row": int(row["grid_row"]),
            "grid_col": int(row["grid_col"]),
            "reviewed": chip["fid"] == marked,
            "extent": list(row.geometry.bounds),
        }


def test_chip_navigation_defaults_to_snake_rows_and_stops_at_ends(zone):
    # On the synthetic zone (r0_c0 and r0_c1 kept, bottom row dropped), default
    # snake_rows sweeps row 1 west->east, row 2 east->west, row 3 west->east,
    # row 4 east->west.
    expected = [
        "A1", "B1", "C1", "D1", "E1", "F1", "G1", "H1",
        "H2", "G2", "F2", "E2", "D2", "C2", "B2", "A2",
        "A3", "B3", "C3", "D3", "E3", "F3", "G3", "H3",
        "H4", "G4", "F4", "E4", "D4", "C4", "B4", "A4",
    ]
    assert ask(zone, "previous_chip")["moved"] is False
    assert walk_chips(zone) == expected
    assert ask(zone, "next_chip")["moved"] is False
    refused(zone, "go_to_chip", fid=9999)
    refused(zone, "state", chip_order="diagonal")


@pytest.mark.parametrize("typed", ["C3", "c3", " C3 "])
def test_go_to_chip_by_name_jumps_to_the_chip_a_teammate_named(zone, typed):
    stored = read(zone, "chips")
    (c3,) = stored.index[stored["chip"] == "C3"]
    answer = ask(zone, "go_to_chip", name=typed)
    assert answer["state"]["chip"]["fid"] == int(c3)
    assert answer["state"]["chip"]["chip"] == "C3"
    # The jump is stored, so a fresh read is on C3 too.
    assert ask(zone, "state")["state"]["chip"]["chip"] == "C3"


@pytest.mark.parametrize("name", ["E5", "Z1", "A0", "3C"])
def test_go_to_chip_refuses_a_name_no_chip_in_the_zone_has(zone, name):
    answer = refused(zone, "go_to_chip", name=name)
    assert answer["error"] == f"No chip {name} in this zone"


@pytest.mark.parametrize("scope", [None, "chip"])
def test_a_move_answers_with_the_state_a_fresh_read_gives(zone, scope):
    # A move answers from the state it read before moving, so its answer must
    # match what the zone holds after the move, at the ends too.
    listed = {"filter": {"scope": scope}} if scope else {}
    flags = [e[0] for e in ask(zone, "state")["state"]["items"]]
    chips = [c.fid for c in review.chips(zone)]
    moves = [
        ("previous_flag", {}),
        ("next_flag", {}),
        ("next_flag", {}),
        ("select_found_flag", {"fid": flags[-1]}),
        ("next_flag", {}),
        ("select_found_flag", {"fid": flags[0]}),
        ("previous_chip", {}),
        ("next_chip", {}),
        ("go_to_chip", {"fid": chips[-1]}),
        ("next_chip", {}),
        ("go_to_chip", {"fid": chips[0]}),
    ]
    if scope is None:
        moves.append(("select_flag", {"fid": flags[len(flags) // 2]}))
    for op, args in moves:
        moved = ask(zone, op, **listed, **args)["state"]
        fresh = ask(zone, "state", active_fid=moved["active_fid"], **listed)
        assert moved == fresh["state"], op


@pytest.mark.parametrize("scope", [None, "chip"])
def test_a_write_undo_or_redo_answers_with_the_state_a_fresh_read_gives(zone, scope):
    # A write, undo or redo answers from the state it read to choose the next
    # position, so its answer must match what the zone holds afterwards, at
    # the ends of the list too and when the position is cleared.
    service = Service()
    listed = {"filter": {"scope": scope}} if scope else {}
    proposal = next(i for i in review.build_queue(zone) if i.is_proposal)
    stub, crossing = flag_of_type(zone, "stub"), flag_of_type(zone, "crossing")
    chips = [c.fid for c in review.chips(zone)]
    chip = proposal.chip_fid
    add_flags_in(zone, chip, 3)
    ask(zone, "go_to_chip", service, fid=chip, **listed)
    flags = [e[0] for e in ask(zone, "state", service, **listed)["state"]["items"]]
    by = {"annotator": "Thandi"}
    steps = [
        ("mark_reviewed", {"fid": flags[0], "reviewed": True, **by}),
        ("undo", {}),
        ("redo", {}),
        ("mark_reviewed", {"fid": flags[-1], "reviewed": True, **by}),
        ("mark_reviewed", {"fid": flags[-1], "reviewed": False, "stay": True, **by}),
        # A chip mark that reviews the current flag clears the position.
        ("select_flag", {"fid": flags[1]}),
        ("set_chip_reviewed", {"fid": chip, "reviewed": True, **by}),
        ("undo", {}),
        ("redo", {}),
        ("undo", {}),
        # One that rejects the current flag's proposal stays on it.
        ("mark_reviewed", {"fid": proposal.fid, "reviewed": True, "stay": True, **by}),
        ("set_chip_reviewed", {"fid": chip, "reviewed": True, **by}),
        ("undo", {}),
        ("reject", {"fid": proposal.fid, **by}),
        ("apply_fix", {"fid": stub.fid, "stay": True, **by}),
        ("apply_fix", {"fid": crossing.fid, **by}),
        ("undo", {}),
        ("undo", {}),
        ("redo", {}),
        ("set_chip_reviewed", {"fid": chips[-1], "reviewed": True, **by}),
        ("set_chip_reviewed", {"fid": chips[-1], "reviewed": False, **by}),
        ("undo", {}),
        ("undo", {}),
        ("redo", {}),
    ]
    for n, (op, args) in enumerate(steps):
        answered = ask(zone, op, service, **listed, **args)["state"]
        if args.get("stay"):
            assert answered["item"]["fid"] == args["fid"], (n, op)
        fresh = ask(zone, "state", service, active_fid=answered["active_fid"], **listed)
        assert answered == fresh["state"], (n, op)


def test_mark_chip_reviewed_reviews_unreviewed_flags_rejects_proposals_and_preserves_reviewed(
    zone,
):
    queue = review.build_queue(zone)
    proposal = next(i for i in queue if i.is_proposal)
    assert proposal.chip_fid is not None
    chip_fid = proposal.chip_fid
    chip_geom = read(zone, "chips").geometry.loc[chip_fid]

    # Put an extra unreviewed area flag and an already-reviewed flag in the same chip.
    cx, cy = chip_geom.centroid.coords[0]
    unreviewed_area = add_additional_reference_road_flag(
        zone, shapely.box(cx - 5, cy - 5, cx + 5, cy + 5)
    )
    already_reviewed = add_additional_reference_road_flag(
        zone, shapely.box(cx + 10, cy + 10, cx + 20, cy + 20)
    )
    ask(zone, "mark_reviewed", fid=already_reviewed, reviewed=True, annotator="Sipho")

    in_chip = [i for i in review.build_queue(zone) if i.chip_fid == chip_fid]
    pending_in_chip = [i for i in in_chip if not i.reviewed]
    pending_proposals = [i for i in pending_in_chip if i.is_proposal]
    assert proposal.fid in {i.fid for i in pending_proposals}
    assert unreviewed_area in {i.fid for i in pending_in_chip}
    proposal_row = int(read(zone, "flags").loc[proposal.fid, "proposal_fid"])
    other_flags = [i for i in review.build_queue(zone) if i.chip_fid != chip_fid]
    assert other_flags

    answer = ask(
        zone, "set_chip_reviewed", fid=chip_fid, reviewed=True, annotator="Thandi"
    )

    assert answer["chip_review"] == {
        "chip_fid": chip_fid,
        "chip": proposal.chip,
        "reviewed": True,
        "flags_reviewed": len(pending_in_chip),
        "proposals_rejected": len(pending_proposals),
    }
    assert chip_state(zone, chip_fid) == (True, "Thandi")
    assert answer["state"]["progress"]["chips_reviewed"] == 1
    for item in pending_in_chip:
        assert reviewed(zone, item.fid) == (True, "Thandi")
    # Already-reviewed flag stays untouched with its original annotator.
    assert reviewed(zone, already_reviewed) == (True, "Sipho")
    # Rejected proposal's row is removed from labels, and Undo fix restores it.
    assert proposal_row not in read(zone, "labels").index
    ask(zone, "undo_fix", fid=proposal.fid, annotator="Thandi")
    assert proposal_row in read(zone, "labels").index
    # Flags in other chips stay unreviewed.
    for item in other_flags:
        assert reviewed(zone, item.fid) == (False, None)


def test_mark_chip_rejects_a_pending_proposal_whose_flag_was_reviewed(zone):
    proposal = next(i for i in review.build_queue(zone) if i.is_proposal)
    row = int(read(zone, "flags").loc[proposal.fid, "proposal_fid"])
    ask(zone, "mark_reviewed", fid=proposal.fid, reviewed=True, annotator="Sipho")
    assert read(zone, "labels").loc[row, "status"] == "proposed"

    done = ask(
        zone,
        "set_chip_reviewed",
        fid=proposal.chip_fid,
        reviewed=True,
        annotator="Thandi",
    )

    assert done["chip_review"]["proposals_rejected"] >= 1
    assert row not in read(zone, "labels").index
    assert reviewed(zone, proposal.fid) == (True, "Sipho")


@pytest.mark.parametrize("inside_chip", [True, False], ids=["in chip", "other chip"])
def test_mark_chip_answers_with_flag_edits_committed_before_its_write_lock(
    zone, zones, monkeypatch, inside_chip
):
    chip, other_chip = (c.fid for c in review.chips(zone)[:2])
    (fid,) = add_flags_in(zone, chip if inside_chip else other_chip, 1)
    original = review._writing

    def writing_after_flag_edit(*args, **kwargs):
        update_in_place(zones, "flags", "annotator", "Sipho", [fid])
        update_in_place(zones, "flags", "reviewed", 1, [fid])
        return original(*args, **kwargs)

    service = Service()
    with monkeypatch.context() as patch:
        patch.setattr(review, "_writing", writing_after_flag_edit)
        answer = ask(
            zone,
            "set_chip_reviewed",
            service,
            fid=chip,
            reviewed=True,
            annotator="Thandi",
        )

    assert answer["state"] == ask(zone, "state", service)["state"]
    entry = next(e for e in answer["state"]["items"] if e[0] == fid)
    assert entry[3] is True
    assert reviewed(zone, fid) == (True, "Sipho")


def test_unmarking_a_chip_only_unmarks_the_chip(zone):
    proposal = next(i for i in review.build_queue(zone) if i.is_proposal)
    chip_fid = proposal.chip_fid
    ask(zone, "set_chip_reviewed", fid=chip_fid, reviewed=True, annotator="Thandi")
    flags_before = read(zone, "flags")
    labels_before = read(zone, "labels")

    answer = ask(
        zone, "set_chip_reviewed", fid=chip_fid, reviewed=False, annotator="Sipho"
    )

    assert answer["chip_review"] == {
        "chip_fid": chip_fid,
        "chip": proposal.chip,
        "reviewed": False,
        "flags_reviewed": 0,
        "proposals_rejected": 0,
    }
    assert chip_state(zone, chip_fid) == (False, "Thandi")
    assert answer["state"]["progress"]["chips_reviewed"] == 0
    assert_same_rows(read(zone, "flags"), flags_before)
    assert_same_rows(read(zone, "labels"), labels_before)


def test_area_flag_spanning_chips_belongs_to_its_representative_points_chip(zone):
    chips_df = read(zone, "chips")
    ordered = review.chips(zone)
    left, right = ordered[0], ordered[1]
    left_box = chips_df.geometry.loc[left.fid]
    right_box = chips_df.geometry.loc[right.fid]
    # L-shaped area mostly in the left chip, extending a thin strip into the right chip.
    # point_on_surface lies inside the left chip.
    lx0, ly0, lx1, ly1 = left_box.bounds
    _, _, rx1, _ = right_box.bounds
    spanning = shapely.unary_union(
        [
            shapely.box(lx0 + 20, ly0 + 20, lx1, ly1 - 20),
            shapely.box(lx1, ly0 + 140, rx1 - 20, ly0 + 160),
        ]
    )
    rep = shapely.point_on_surface(spanning)
    assert left_box.contains(rep) and not right_box.contains(rep)

    fid = add_additional_reference_road_flag(zone, spanning)
    (item,) = [i for i in review.build_queue(zone) if i.fid == fid]
    assert (item.chip_fid, item.chip) == (left.fid, left.chip)

    # Reviewing the right chip leaves the spanning flag untouched.
    ask(zone, "set_chip_reviewed", fid=right.fid, reviewed=True, annotator="Thandi")
    assert reviewed(zone, fid) == (False, None)
    # Reviewing the left chip marks the spanning flag reviewed.
    ask(zone, "set_chip_reviewed", fid=left.fid, reviewed=True, annotator="Thandi")
    assert reviewed(zone, fid) == (True, "Thandi")


def test_flag_on_shared_chip_edge_belongs_to_the_first_chip_in_order(zone):
    chips_df = read(zone, "chips")
    ordered = review.chips(zone)
    first, second = ordered[0], ordered[1]
    x_edge = chips_df.geometry.loc[first.fid].bounds[2]
    y_mid = (
        chips_df.geometry.loc[first.fid].bounds[1]
        + chips_df.geometry.loc[first.fid].bounds[3]
    ) / 2
    fid = add_additional_reference_road_flag(zone, shapely.Point(x_edge, y_mid))
    (item,) = [i for i in review.build_queue(zone) if i.fid == fid]
    assert (item.chip_fid, item.chip) == (first.fid, first.chip)

    ask(zone, "set_chip_reviewed", fid=second.fid, reviewed=True, annotator="Thandi")
    assert reviewed(zone, fid) == (False, None)
    ask(zone, "set_chip_reviewed", fid=first.fid, reviewed=True, annotator="Thandi")
    assert reviewed(zone, fid) == (True, "Thandi")


def test_flag_outside_all_chips_belongs_to_the_nearest_chip(zone):
    tiles = read(zone, "tiles")
    dropped = tiles[tiles["status"] != "kept"].geometry.iloc[0]
    cx, cy = dropped.centroid.coords[0]
    fid = add_additional_reference_road_flag(
        zone, shapely.box(cx - 10, cy - 10, cx + 10, cy + 10)
    )

    (item,) = [i for i in review.build_queue(zone) if i.fid == fid]
    chip_rows = read(zone, "chips")
    distances = chip_rows.geometry.distance(shapely.Point(cx, cy))
    assert distances.min() > 0
    nearest = next(
        c
        for c in review.chips(zone, chip_order="rows")
        if distances.loc[c.fid] == distances.min()
    )
    assert (item.chip_fid, item.chip) == (nearest.fid, nearest.chip)

    ask(zone, "set_chip_reviewed", fid=nearest.fid, reviewed=True, annotator="Thandi")
    assert reviewed(zone, fid) == (True, "Thandi")


def test_mark_chip_reviewed_leaves_hidden_detectors_flags_untouched(zones):
    zone = detect_with_stub_hidden(zones)
    flags = read(zone, "flags")
    stub_fid = int(flags.index[flags["detector"] == "stub"][0])
    stub_point = shapely.point_on_surface(flags.geometry.loc[stub_fid])
    chips_df = read(zone, "chips")
    chip_fid = int(chips_df.index[chips_df.geometry.intersects(stub_point)][0])

    ask(zone, "set_chip_reviewed", fid=chip_fid, reviewed=True, annotator="Thandi")

    assert reviewed(zone, stub_fid) == (False, None)


# Requests the service refuses


@pytest.mark.parametrize(
    "request_args, error_type",
    [
        ({"op": "apply_fix", "annotator": " "}, "ValueError"),
        ({"op": "mark_reviewed", "reviewed": True, "annotator": ""}, "ValueError"),
        ({"op": "set_chip_reviewed", "reviewed": True, "annotator": ""}, "ValueError"),
        ({"op": "review_tile", "annotator": "Thandi"}, "ValueError"),
        ({"op": "decide", "decision": "real", "annotator": "Thandi"}, "ValueError"),
        ({"op": "teleport"}, "ValueError"),
        ({"op": "state", "filter": {"kind": "proposal"}}, "TypeError"),
        ({"op": "state", "filter": {"scope": "tile"}}, "ValueError"),
        ({"op": "state", "filter": {"flag_type": "phantom"}}, "ValueError"),
        ({"op": "state", "filter": {"source": "labels"}}, "TypeError"),
        ({"op": "state", "chip_order": "diagonal"}, "ValueError"),
    ],
)
def test_a_refused_request_answers_with_the_error_and_writes_nothing(
    zone, request_args, error_type
):
    first = review.build_queue(zone)[0]
    answer = refused(zone, fid=first.fid, **request_args)
    assert answer["error_type"] == error_type


def test_an_unknown_flag_or_chip_is_refused(zone):
    answer = refused(zone, "apply_fix", fid=9999, annotator="Thandi")
    assert "no flag" in answer["error"]
    chip_answer = refused(
        zone, "set_chip_reviewed", fid=9999, reviewed=True, annotator="Thandi"
    )
    assert "no chip" in chip_answer["error"]


# The flag list: order, filters and moves


def entries(zone, **args) -> list[list]:
    """The flag list a ``state`` answer carries, as ``[fid, name, type,
    reviewed, chip]`` entries."""
    return ask(zone, "state", **args)["state"]["items"]


def chip_walk(zone, **args) -> list[int]:
    """Every chip's fid in the order ``next_chip`` visits them, from the first."""
    ordered = [c.fid for c in review.chips(zone)]
    ask(zone, "go_to_chip", fid=ordered[0], **args)
    while ask(zone, "previous_chip", **args)["moved"]:
        pass
    seen = [ask(zone, "state", **args)["state"]["chip"]["fid"]]
    while (step := ask(zone, "next_chip", **args))["moved"]:
        seen.append(step["state"]["chip"]["fid"])
    return seen


def expected_list(zone, chip_order) -> list[int]:
    """Flag fids in chip order, then north to south, then west to east, then
    fid, worked out from the flags' and chips' geometry and the chip walk."""
    walk = chip_walk(zone, chip_order=chip_order)
    chips_df = read(zone, "chips")
    flags = read(zone, "flags")
    keys = []
    for fid, geom in flags.geometry.items():
        point = shapely.point_on_surface(geom)
        rank = min(
            (n for n, c in enumerate(walk) if chips_df.geometry.loc[c].intersects(point)),
            default=len(walk),
        )
        keys.append((rank, -point.y, point.x, int(fid)))
    return [k[-1] for k in sorted(keys)]


@pytest.mark.parametrize("chip_order", ["snake_rows", "columns"])
def test_the_list_runs_in_chip_order_then_north_to_south_then_west_to_east(
    zone, chip_order
):
    expected = expected_list(zone, chip_order)
    assert len({e[4] for e in entries(zone, chip_order=chip_order)}) > 2

    listed = [e[0] for e in entries(zone, chip_order=chip_order)]

    assert listed == expected
    # Proposals no longer come first.
    flags = read(zone, "flags")
    kinds = [pd.notna(flags.loc[f, "proposal_fid"]) for f in listed]
    assert kinds != sorted(kinds, reverse=True)


def test_the_chip_order_changes_the_list_order(zone):
    rows = [e[0] for e in entries(zone, chip_order="rows")]
    columns = [e[0] for e in entries(zone, chip_order="columns")]
    assert sorted(rows) == sorted(columns)
    assert rows != columns


def test_each_list_entry_is_fid_name_type_reviewed_and_chip(zone):
    first, second = entries(zone)[:2]
    flags = read(zone, "flags")
    chips_df = read(zone, "chips")
    ask(zone, "apply_fix", fid=first[0], annotator="Thandi")

    listed = entries(zone)

    flags = read(zone, "flags")
    for entry in listed:
        fid, name, flag_type, is_reviewed, chip = entry
        proposal = " (proposal)" if pd.notna(flags.loc[fid, "proposal_fid"]) else ""
        assert name == f"#{fid} {flags.loc[fid, 'type']}{proposal}"
        assert flag_type == flags.loc[fid, "type"]
        assert is_reviewed is bool(flags.loc[fid, "reviewed"])
        point = shapely.point_on_surface(flags.geometry.loc[fid])
        assert chip in set(chips_df.loc[chips_df.geometry.intersects(point), "chip"])
    assert listed[0][3] is True
    assert listed[1] == second
    assert second[3] is False


def add_flags_in(zone, chip_fid, n) -> list[int]:
    """Add ``n`` small ``additional_reference_road`` flags inside chip
    ``chip_fid``, west to east along its middle."""
    x0, y0, x1, y1 = read(zone, "chips").geometry.loc[chip_fid].bounds
    cy = (y0 + y1) / 2
    step = (x1 - x0) / (n + 1)
    return [
        add_additional_reference_road_flag(
            zone,
            shapely.box(x0 + step * k - 3, cy - 3, x0 + step * k + 3, cy + 3),
        )
        for k in range(1, n + 1)
    ]


def test_scope_type_and_hide_reviewed_narrow_the_list_together(zone):
    chip, other_chip = (c.fid for c in review.chips(zone)[:2])
    in_chip = add_flags_in(zone, chip, 3)
    elsewhere = add_flags_in(zone, other_chip, 1)
    ask(zone, "mark_reviewed", fid=in_chip[1], reviewed=True, annotator="Thandi")
    ask(zone, "go_to_chip", fid=chip)
    added = "additional_reference_road"

    def listed(**filter_):
        return [e[0] for e in entries(zone, filter=filter_)]

    everything = listed()
    assert set(in_chip + elsewhere) < set(everything)
    assert listed(flag_type=added) == in_chip + elsewhere
    assert listed(scope="chip", flag_type=added) == in_chip
    assert listed(scope="chip", flag_type=added, hide_reviewed=True) == [
        in_chip[0],
        in_chip[2],
    ]
    assert in_chip[1] not in listed(hide_reviewed=True)
    in_this_chip = listed(scope="chip")
    assert set(in_chip) <= set(in_this_chip)
    assert not set(elsewhere) & set(in_this_chip)


def test_the_current_chip_scope_follows_chip_moves(zone):
    first, second = (c.fid for c in review.chips(zone)[:2])
    a, b = add_flags_in(zone, first, 1) + add_flags_in(zone, second, 1)
    scope = {"filter": {"scope": "chip"}}

    in_first = [e[0] for e in ask(zone, "go_to_chip", fid=first, **scope)["state"]["items"]]
    in_second = [e[0] for e in ask(zone, "next_chip", **scope)["state"]["items"]]

    assert a in in_first and b not in in_first
    assert b in in_second and a not in in_second


def test_an_action_moves_on_to_the_next_unreviewed_flag(zone):
    listed = [e[0] for e in entries(zone)]
    ask(zone, "mark_reviewed", fid=listed[1], reviewed=True, annotator="Thandi")
    ask(zone, "mark_reviewed", fid=listed[2], reviewed=True, annotator="Thandi")

    answer = ask(zone, "mark_reviewed", fid=listed[0], reviewed=True, annotator="Thandi")

    assert answer["state"]["item"]["fid"] == listed[3]
    assert answer["state"]["index"] == 3
    assert answer["state"]["progress"]["flags_reviewed"] == 3


def test_an_action_with_hide_reviewed_moves_on_to_the_next_unreviewed_flag(zone):
    hide = {"filter": {"hide_reviewed": True}}
    listed = [e[0] for e in entries(zone, **hide)]
    ask(zone, "select_flag", fid=listed[2], **hide)

    answer = ask(zone, "apply_fix", fid=listed[2], annotator="Thandi", **hide)

    assert answer["state"]["item"]["fid"] == listed[3]
    assert [e[0] for e in answer["state"]["items"]] == listed[:2] + listed[3:]
    assert answer["state"]["index"] == 2


def test_an_action_in_chip_scope_stays_in_the_chip(zone):
    chip = review.chips(zone)[0].fid
    first, last = add_flags_in(zone, chip, 2)
    scope = {"filter": {"scope": "chip", "flag_type": "additional_reference_road"}}
    ask(zone, "go_to_chip", fid=chip, **scope)

    step = ask(zone, "mark_reviewed", fid=first, reviewed=True, annotator="T", **scope)
    assert step["state"]["item"]["fid"] == last
    done = ask(zone, "mark_reviewed", fid=last, reviewed=True, annotator="T", **scope)
    assert done["state"]["item"] is None
    assert done["state"]["chip"]["fid"] == chip


def test_an_action_on_the_last_unreviewed_flag_goes_back_to_the_first_unreviewed(zone):
    listed = [e[0] for e in entries(zone)]
    answer = ask(zone, "mark_reviewed", fid=listed[-1], reviewed=True, annotator="T")
    assert answer["state"]["item"]["fid"] == listed[0]


def test_an_action_with_stay_keeps_the_current_flag_even_when_reviewed_flags_are_hidden(
    zone,
):
    flag = flag_of_type(zone, "stub")
    hide = {"hide_reviewed": True}
    ask(zone, "select_flag", fid=flag.fid, filter=hide)

    answer = ask(zone, "apply_fix", fid=flag.fid, annotator="Thandi", stay=True, filter=hide)

    assert answer["state"]["item"]["fid"] == flag.fid
    assert answer["state"]["item"]["reviewed"] is True
    assert flag.fid not in [entry[0] for entry in answer["state"]["items"]]
    refreshed = ask(zone, "state", active_fid=answer["state"]["active_fid"], filter=hide)
    assert refreshed["state"]["item"]["fid"] == flag.fid


def test_previous_and_next_flag_step_one_entry_and_stop_at_the_ends(zone):
    listed = [e[0] for e in entries(zone)]

    assert ask(zone, "previous_flag")["moved"] is False
    step = ask(zone, "next_flag")
    assert (step["moved"], step["state"]["item"]["fid"], step["state"]["index"]) == (
        True,
        listed[1],
        1,
    )
    back = ask(zone, "previous_flag")
    assert (back["moved"], back["state"]["item"]["fid"]) == (True, listed[0])

    ask(zone, "select_flag", fid=listed[-1])
    assert ask(zone, "next_flag")["moved"] is False
    assert ask(zone, "state")["state"]["item"]["fid"] == listed[-1]


def test_previous_and_next_flag_follow_the_chip_order_and_filters(zone):
    args = {"chip_order": "columns", "filter": {"hide_reviewed": True}}
    listed = [e[0] for e in entries(zone, **args)]
    ask(zone, "mark_reviewed", fid=listed[1], reviewed=True, annotator="T", **args)
    ask(zone, "select_flag", fid=listed[0], **args)

    step = ask(zone, "next_flag", **args)

    assert step["state"]["item"]["fid"] == listed[2]


def test_previous_flag_from_an_all_reviewed_list_goes_to_the_last_entry(zone):
    listed = [e[0] for e in entries(zone)]
    for fid in listed:
        ask(zone, "mark_reviewed", fid=fid, reviewed=True, annotator="Thandi")
    assert ask(zone, "state")["state"]["item"] is None

    back = ask(zone, "previous_flag")

    assert (back["moved"], back["state"]["item"]["fid"]) == (True, listed[-1])


def test_back_forward_and_go_to_are_gone(zone):
    fid = entries(zone)[0][0]
    for op in ("back", "forward", "previous", "next"):
        refused(zone, op)
    refused(zone, "go_to", kind="flag", fid=fid)


def test_state_lists_the_filter_choices_and_hidden_detectors(zones):
    detect_with_stub_hidden(zones)
    zone = gpkg(zones)

    state = ask(zone, "state")["state"]
    assert state["hidden"] == ["stub"]
    assert "needs_qgis" not in state
    assert state["choices"] == {
        "scope": ["zone", "chip"],
        "flag_type": [
            "gap",
            "stub",
            "duplicate",
            "crossing",
            "additional_reference_road",
            "missing_reference_road",
            "invalid_car_reference_road",
        ],
        "chip_order": ["rows", "snake_rows", "columns", "snake_columns"],
    }
    assert "stub" not in {e[2] for e in state["items"]}


def test_select_flag_makes_any_listed_flag_current_and_refuses_one_outside(zone):
    proposal = next(i for i in review.build_queue(zone) if i.kind == "proposal")
    stub = flag_of_type(zone, "stub")

    for target in (stub, proposal):
        answer = ask(zone, "select_flag", fid=target.fid, chip_order="columns")
        assert answer["state"]["item"]["fid"] == target.fid
        assert answer["state"]["item"]["kind"] == target.kind
        listed = [e[0] for e in answer["state"]["items"]]
        assert answer["state"]["index"] == listed.index(target.fid)

    filtered = handle(
        {
            "op": "select_flag",
            "gpkg": str(zone),
            "fid": stub.fid,
            "filter": {"flag_type": "gap"},
        }
    )
    assert (filtered["ok"], filtered["error_type"]) == (False, "ValueError")
    unknown = handle({"op": "select_flag", "gpkg": str(zone), "fid": 999999})
    assert (unknown["ok"], unknown["error_type"]) == (False, "ValueError")


# Resume


def test_a_restarted_service_resumes_on_the_chip_and_flag_the_annotator_left(zone):
    args = {"chip_order": "snake_columns", "filter": {"scope": "chip"}}
    target_chip = chip_walk(zone, chip_order="snake_columns")[5]
    add_flags_in(zone, target_chip, 2)
    answer = ask(zone, "go_to_chip", fid=target_chip, **args)
    listed = [e[0] for e in answer["state"]["items"]]
    assert len(listed) >= 2
    with ReviewClient(sys.executable) as client:
        client.ask("select_flag", zone, fid=listed[1], **args)
    with ReviewClient(sys.executable) as client:
        state = client.ask("state", zone, **args)["state"]

    assert (state["chip"]["fid"], state["item"]["fid"]) == (target_chip, listed[1])
    stored = sqlite3.connect(zone).execute(
        "SELECT layer, item_fid FROM review_position ORDER BY layer"
    )
    assert sorted(stored) == [("chips", target_chip), ("flags", listed[1])]


def test_resume_falls_back_to_the_first_unreviewed_flag_when_the_stored_one_is_filtered_out(
    zone,
):
    stub = flag_of_type(zone, "stub")
    ask(zone, "select_flag", fid=stub.fid)

    gaps = entries(zone, filter={"flag_type": "gap"})
    state = ask(zone, "state", filter={"flag_type": "gap"})["state"]

    assert state["item"]["fid"] == gaps[0][0]
    assert ask(zone, "state")["state"]["item"]["fid"] == stub.fid


def test_state_roads_gives_a_flags_label_fids_or_its_proposal_row(
    zone, zones, shared_synthetic_zone
):
    flags = read(zone, "flags")
    labels = read(zone, "labels")

    # Proposal: its proposal_fid row, and empty once Reject removes that row.
    proposal = next(i for i in review.build_queue(zone) if i.kind == "proposal")
    proposal_fid = int(flags.loc[proposal.fid, "proposal_fid"])
    assert ask(zone, "select_flag", fid=proposal.fid)["state"]["roads"] == [
        proposal_fid
    ]
    rejected = ask(zone, "reject", fid=proposal.fid, annotator="Thandi", stay=True)[
        "state"
    ]
    assert rejected["roads"] == []

    # Duplicate flag (two raw_ids): all label rows for both raw_ids.
    duplicate = flag_of_type(zone, "duplicate")
    dup_raw_ids = [
        raw_id_of(zones, g)
        for g in shared_synthetic_zone.cases["near_duplicate"].geometries
    ]
    expected_dup = sorted(labels.index[labels["raw_id"].isin(dup_raw_ids)].tolist())
    assert len(expected_dup) == 2
    assert ask(zone, "select_flag", fid=duplicate.fid)["state"]["roads"] == expected_dup

    # Split road: a raw road cut into two label rows returns both label fids.
    stub = flag_of_type(zone, "stub")
    stub_road = shared_synthetic_zone.cases["dangling_stub"].geometries[1]
    stub_raw_id = raw_id_of(zones, stub_road)
    (stub_fid,) = labels.index[labels["raw_id"] == stub_raw_id]
    with review._writing(zone) as con:
        cols = [c for c in labels.columns if c != "geometry"]
        geom_col = review.gpkg_geometry.column(con, "labels")
        row = con.execute(
            f'SELECT "{geom_col}", {", ".join(cols)} FROM labels WHERE fid = ?',
            (int(stub_fid),),
        ).fetchone()
        con.execute(
            f'INSERT INTO labels ("{geom_col}", {", ".join(cols)}) '
            f"VALUES ({', '.join('?' * (len(cols) + 1))})",
            row,
        )
    split_fids = sorted(
        read(zone, "labels")
        .index[read(zone, "labels")["raw_id"] == stub_raw_id]
        .tolist()
    )
    assert len(split_fids) == 2
    assert ask(zone, "select_flag", fid=stub.fid)["state"]["roads"] == split_fids

    # Flag with no raw_ids and no proposal, and an empty filtered queue: no roads.
    no_roads = add_additional_reference_road_flag(
        zone, labels.geometry.iloc[0].buffer(15.0).envelope
    )
    assert ask(zone, "select_flag", fid=no_roads)["state"]["roads"] == []
    empty = ask(zone, "state", filter={"flag_type": "invalid_car_reference_road"})
    assert empty["state"]["item"] is None and empty["state"]["roads"] == []


# The fix line


def fix_of(zone, fid) -> dict:
    """The fix the state shows for flag ``fid``, as the current item."""
    return ask(zone, "select_flag", fid=fid)["state"]["fix"]


def test_the_fix_names_the_rows_apply_fix_would_delete_then_did_delete(
    zone, zones, shared_synthetic_zone
):
    stub_road = shared_synthetic_zone.cases["dangling_stub"].geometries[1]
    labels = read(zone, "labels")
    (row,) = labels.index[labels["raw_id"] == raw_id_of(zones, stub_road)]
    fid = flag_of_type(zone, "stub").fid

    assert fix_of(zone, fid) == {
        "text": "Apply fix deletes 1 road row as stub.",
        "labels": [int(row)],
    }
    ask(zone, "apply_fix", fid=fid, annotator="Thandi")
    assert fix_of(zone, fid) == {
        "text": "The fix deleted 1 road row as stub. Undo fix puts it back.",
        "labels": [int(row)],
    }


def test_the_fix_says_when_apply_fix_would_be_refused(
    zone, zones, shared_synthetic_zone
):
    (long, long_id), _ = split_dead_end(zones, shared_synthetic_zone)
    middle = shapely.line_interpolate_point(long, 0.5, normalized=True)
    fid = add_area_flag(zone, middle.buffer(50.0).envelope, [long_id])

    fix = fix_of(zone, fid)

    assert fix["labels"] == []
    assert fix["text"].startswith("Apply fix is refused:")
    assert "needs_qgis" not in fix["text"]


def test_the_fix_of_a_flag_only_type_says_nothing_changes(zone):
    assert fix_of(zone, flag_of_type(zone, "crossing").fid) == {
        "text": "Apply fix marks the flag reviewed and changes no label. "
        "Fix it by hand.",
        "labels": [],
    }


def grown(bounds, margin=50.0):
    """A feature's bounds with the 50 m margin the panel zooms with."""
    x0, y0, x1, y1 = bounds
    return [x0 - margin, y0 - margin, x1 + margin, y1 + margin]


@pytest.mark.parametrize("kind, layer", [("label", "labels"), ("flag", "flags")])
def test_find_gives_the_extent_of_a_label_or_flag_by_fid(zone, kind, layer):
    rows = read(zone, layer)
    fid = int(rows.index[-1])
    answer = ask(zone, "find", kind=kind, fid=fid)
    assert answer["found"] == {
        "kind": kind,
        "fid": fid,
        "feature": fid,
        "extent": pytest.approx(grown(rows.geometry[fid].bounds)),
    }


def test_find_raw_takes_the_raw_id_a_report_names_and_gives_its_row(zone):
    raw = read(zone, "raw_labels")
    row = raw.iloc[-1]
    answer = ask(zone, "find", kind="raw", fid=int(row["raw_id"]))
    assert answer["found"] == {
        "kind": "raw",
        "fid": int(row["raw_id"]),
        "feature": int(raw.index[-1]),
        "extent": pytest.approx(grown(row.geometry.bounds)),
    }


@pytest.mark.parametrize(
    "kind, fid, error",
    [
        ("label", 999999, "No label 999999 in this zone"),
        ("raw", 999999, "No raw label 999999 in this zone"),
        ("flag", 999999, "No flag 999999 in this zone"),
        ("tile", 1, "Cannot search for tile 1: search a label, raw label or flag"),
    ],
)
def test_find_refuses_an_unknown_fid_or_kind(zone, kind, fid, error):
    answer = handle({"op": "find", "gpkg": str(zone), "kind": kind, "fid": fid})
    assert answer["ok"] is False
    assert answer["error"] == error
