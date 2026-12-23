"""Bulk Apply fix through the review service, on the train zone GeoPackage
after ``detect``: which flags of a batch are fixed, skipped and refused, what
the write changes, and how undo takes it back."""

import sqlite3
from contextlib import closing

import geopandas as gpd
import pyogrio
import pytest
import shapely

from sentinel2data.cleaning import review
from sentinel2data.cleaning.contract import FLAG_FIELDS
from sentinel2data.cleaning.review_service import Service
from tests.sentinel2data.test_detect import gpkg, run_detect, update_in_place
from tests.sentinel2data.test_review import (
    assert_same_rows,
    detect_with_stub_hidden,
    flag_of_type,
    read,
)
from tests.sentinel2data.test_review_service import ask, refused, reviewed
from tests.sentinel2data.test_review_undo import dump


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


def gap_proposals(zone) -> list[review.FlagItem]:
    """The zone's three gap proposals, in flag list order."""
    return [i for i in review.build_queue(zone) if i.is_proposal and i.type == "gap"]


def preview(zone, fids, flag_type, service=None, **args) -> dict:
    return ask(
        zone, "preview_bulk_fix", service, fids=list(fids), flag_type=flag_type, **args
    )


def bulk(zone, fids, flag_type, service=None, **args) -> dict:
    args = {"annotator": "Thandi"} | args
    return ask(
        zone, "bulk_apply_fix", service, fids=list(fids), flag_type=flag_type, **args
    )


def add_flag(zone, flag_type, geometry, raw_ids=(), **fields) -> int:
    """Append an unreviewed flag of ``flag_type`` the way ``detect`` writes
    one. Returns its fid."""
    flag = {name: None for name in FLAG_FIELDS}
    flag |= {
        "flag_key": f"{flag_type}@test{len(read(zone, 'flags'))}",
        "type": flag_type,
        "detector": flag_type,
        "source": "labels",
        "raw_ids": ",".join(map(str, sorted(raw_ids))) or None,
        "reviewed": False,
    } | fields
    row = gpd.GeoDataFrame([flag], geometry=[geometry], crs=read(zone, "labels").crs)
    pyogrio.write_dataframe(row.astype(FLAG_FIELDS), zone, layer="flags", append=True)
    return int(read(zone, "flags").index.to_numpy().max())


def middle(line):
    return shapely.line_interpolate_point(line, 0.5, normalized=True)


def roads(zone, n) -> list[tuple]:
    """``n`` kept roads no flag names, each as (labels fid, raw_id, line)."""
    labels, flags = read(zone, "labels"), read(zone, "flags")
    named = {int(r) for ids in flags["raw_ids"].dropna() for r in str(ids).split(",")}
    free = labels[(labels["status"] == "kept") & ~labels["raw_id"].isin(sorted(named))]
    assert len(free) >= n
    return [
        (int(fid), int(row["raw_id"]), row.geometry)
        for fid, row in free.iloc[:n].iterrows()
    ]


def stubs_on(zone, n) -> tuple[list[int], list[int]]:
    """``n`` new stub flags, each on its own road: (flag fids in flag list
    order, their roads' labels fids)."""
    row_of = {
        add_flag(zone, "stub", middle(line), [raw_id]): row
        for row, raw_id, line in roads(zone, n)
    }
    fids = [i.fid for i in review.build_queue(zone) if i.fid in row_of]
    return fids, [row_of[f] for f in fids]


def left_out(entries) -> dict[int, str]:
    return {e["fid"]: e["reason"] for e in entries}


def status_of(zone, rows) -> list[str]:
    return read(zone, "labels").loc[list(rows), "status"].tolist()


def test_a_batch_of_proposals_is_accepted_in_one_write_with_the_annotators_name(zone):
    fids = [i.fid for i in gap_proposals(zone)]
    assert len(fids) == 3
    rows = read(zone, "flags").loc[fids, "proposal_fid"].astype(int).tolist()

    answer = bulk(zone, reversed(fids), "gap")

    # In flag list order, whatever order they were selected in.
    assert answer["fixed"] == fids
    assert (answer["added"], answer["deleted"]) == (rows, [])
    assert (answer["skipped"], answer["refused"]) == ([], [])
    labels = read(zone, "labels").loc[rows]
    assert (
        list(zip(labels["status"], labels["reason"], labels["annotator"]))
        == [("added", "gap", "Thandi")] * 3
    )
    assert [reviewed(zone, f) for f in fids] == [(True, "Thandi")] * 3


def test_flags_that_need_no_fix_are_skipped_and_left_as_they_were(zone, zones):
    fids, rows = stubs_on(zone, 4)
    fixable, done, by_hand, unmarked = fids
    ask(zone, "mark_reviewed", fid=done, reviewed=True, annotator="Sipho")
    update_in_place(zones, "labels", "status", "deleted", [rows[2]])
    ask(zone, "apply_fix", fid=unmarked, annotator="Sipho")
    ask(zone, "mark_reviewed", fid=unmarked, reviewed=False, annotator="Sipho")
    labels, flags = read(zone, "labels"), read(zone, "flags")

    answer = bulk(zone, fids, "stub")

    assert (answer["fixed"], answer["deleted"]) == ([fixable], [rows[0]])
    assert left_out(answer["skipped"]) == {
        done: "already reviewed",
        by_hand: "roads already deleted",
        unmarked: "fix already applied",
    }
    assert answer["refused"] == []
    assert_same_rows(read(zone, "flags").drop(fixable), flags.drop(fixable))
    assert_same_rows(read(zone, "labels").drop(rows[0]), labels.drop(rows[0]))


def test_gaps_with_no_pending_proposal_are_skipped(zone, zones):
    rejected, changed, pending = (i.fid for i in gap_proposals(zone))
    bare = add_flag(zone, "gap", read(zone, "flags").geometry.loc[pending])
    ask(zone, "reject", fid=rejected, annotator="Sipho")
    ask(zone, "mark_reviewed", fid=rejected, reviewed=False, annotator="Sipho")
    row = int(read(zone, "flags").loc[changed, "proposal_fid"])
    update_in_place(zones, "labels", "status", "added", [row])

    answer = bulk(zone, [rejected, changed, pending, bare], "gap")

    assert answer["fixed"] == [pending]
    assert left_out(answer["skipped"]) == {
        rejected: "proposal already rejected",
        changed: "proposed road already changed",
        bare: "no fix to apply",
    }


def test_flags_of_a_hidden_detector_are_skipped(zones):
    zone = detect_with_stub_hidden(zones)
    flags = read(zone, "flags")
    hidden = int(flags.index[(flags["type"] == "stub").to_numpy()][0])
    ((row, raw_id, line),) = roads(zone, 1)
    shown = add_flag(zone, "stub", middle(line), [raw_id], detector="other")

    answer = bulk(zone, [hidden, shown], "stub")

    assert (answer["fixed"], answer["deleted"]) == ([shown], [row])
    assert left_out(answer["skipped"]) == {hidden: "from a hidden detector"}
    assert reviewed(zone, hidden) == (False, None)


def test_flags_only_the_annotators_list_filters_leave_out_are_fixed(zone):
    fids, _ = stubs_on(zone, 2)
    listed = {"flag_type": "crossing", "hide_reviewed": True}

    answer = bulk(zone, fids, "stub", filter=listed)

    assert answer["fixed"] == fids


def test_flags_single_apply_fix_would_refuse_are_refused_and_the_rest_fixed(zone):
    (inside, inside_raw, line), (outside, outside_raw, other) = roads(zone, 2)
    kind = "missing_reference_road"
    good = add_flag(zone, kind, line.buffer(15.0).envelope, [inside_raw])
    bad = add_flag(zone, kind, middle(other).buffer(1.0).envelope, [outside_raw])

    answer = bulk(zone, [bad, good], kind)

    assert (answer["fixed"], answer["deleted"]) == ([good], [inside])
    assert left_out(answer["refused"]) == {bad: "roads run outside the flag area"}
    assert reviewed(zone, bad) == (False, None)
    assert status_of(zone, [inside, outside]) == ["deleted", "kept"]


def test_an_additional_reference_road_flag_is_never_fixed_without_a_proposal(
    zone, zones
):
    kind = "additional_reference_road"
    (row, _, line), (_, _, other) = roads(zone, 2)
    update_in_place(zones, "labels", "status", "modified", [row])
    drawn = add_flag(zone, kind, line.buffer(5.0).envelope)
    spot = middle(other).buffer(0.1)
    assert not spot.intersects(line)
    undrawn = add_flag(zone, kind, spot)

    answer = bulk(zone, [drawn, undrawn], kind)

    assert (answer["fixed"], answer["added"]) == ([], [])
    assert left_out(answer["skipped"]) == {drawn: "road already drawn by hand"}
    assert left_out(answer["refused"]) == {
        undrawn: "no road drawn inside the flag area"
    }


def test_a_batch_never_deletes_both_roads_of_a_duplicate(zone):
    (a, raw_a, line_a), (b, raw_b, line_b) = roads(zone, 2)
    pair = [
        add_flag(zone, "duplicate", middle(line), [raw_a, raw_b])
        for line in (line_a, line_b)
    ]
    first, second = (i.fid for i in review.build_queue(zone) if i.fid in pair)
    gone, stays = (a, b) if first == pair[0] else (b, a)

    # Whatever the order of selection, the first in the list is fixed.
    answer = bulk(zone, [second, first], "duplicate")

    assert (answer["fixed"], answer["deleted"]) == ([first], [gone])
    assert left_out(answer["refused"]) == {
        second: "the road to keep is no longer a road"
    }
    assert status_of(zone, [gone, stays]) == ["deleted", "kept"]
    assert reviewed(zone, second) == (False, None)
    # Single Apply fix has no such check.
    assert ask(zone, "apply_fix", fid=second, annotator="Thandi")["deleted"] == [stays]


def test_a_duplicate_whose_kept_road_was_deleted_by_hand_is_refused(zone, zones):
    (a, raw_a, line_a), (b, raw_b, _) = roads(zone, 2)
    fid = add_flag(zone, "duplicate", middle(line_a), [raw_a, raw_b])
    update_in_place(zones, "labels", "status", "deleted", [b])

    answer = bulk(zone, [fid], "duplicate")

    assert left_out(answer["refused"]) == {fid: "the road to keep is no longer a road"}
    assert status_of(zone, [a]) == ["kept"]


def test_a_road_two_flags_delete_is_logged_for_both_and_counted_once(zone):
    ((row, raw_id, line),) = roads(zone, 1)
    kind = "missing_reference_road"
    fids = [add_flag(zone, kind, line.buffer(d).envelope, [raw_id]) for d in (15, 20)]

    answer = bulk(zone, fids, kind)

    assert sorted(answer["fixed"]) == fids
    assert answer["deleted"] == [row]
    first, second = answer["fixed"]
    # Each flag's fix holds the road, so it comes back with the last Undo fix.
    ask(zone, "undo_fix", fid=first, annotator="Thandi")
    assert status_of(zone, [row]) == ["deleted"]
    ask(zone, "undo_fix", fid=second, annotator="Thandi")
    assert status_of(zone, [row]) == ["kept"]


def trigger(zone, action: str, fid: int):
    """Run SQL ``action`` in the zone as flag ``fid`` is written."""
    with closing(sqlite3.connect(zone)) as con, con:
        con.execute(
            "CREATE TRIGGER meddle AFTER UPDATE ON flags "
            f"WHEN new.fid = {fid} BEGIN {action}; END"
        )


def test_a_flag_changed_during_the_write_leaves_the_zone_unchanged(zone):
    fids, _ = stubs_on(zone, 3)
    trigger(
        zone,
        f"UPDATE flags SET annotator = 'Sipho' WHERE fid = {fids[2]}",
        fids[1],
    )
    before = dump(zone)
    service = Service()

    answer = refused(
        zone, "bulk_apply_fix", service, fids=fids, flag_type="stub", annotator="Thandi"
    )

    assert answer["error_type"] == "FlagChangedSinceRead"
    assert dump(zone) == before
    assert ask(zone, "state", service)["state"]["undo"] is None


def test_an_unexpected_error_leaves_the_zone_unchanged(zone):
    fids, _ = stubs_on(zone, 2)
    trigger(zone, "SELECT RAISE(ABORT, 'disk trouble')", fids[1])
    before = dump(zone)

    refused(zone, "bulk_apply_fix", fids=fids, flag_type="stub", annotator="Thandi")

    assert dump(zone) == before


@pytest.mark.parametrize("flag_type", ["stub", "gap"])
def test_a_batch_is_one_undo_step_named_by_count_and_type(zone, flag_type):
    fids = (
        stubs_on(zone, 3)[0]
        if flag_type == "stub"
        else [i.fid for i in gap_proposals(zone)]
    )
    service = Service()
    before = dump(zone)

    done = bulk(zone, fids, flag_type, service)
    after = dump(zone)

    name = f"apply fix on 3 {flag_type} flags"
    assert after != before
    assert done["state"]["undo"] == name
    undone = ask(zone, "undo", service)["state"]
    assert dump(zone) == before
    assert (undone["undo"], undone["redo"]) == (None, name)
    assert ask(zone, "redo", service)["state"]["undo"] == name
    assert dump(zone) == after


def test_a_batch_that_fixes_nothing_writes_nothing_and_adds_no_undo_step(zone):
    fid = flag_of_type(zone, "crossing").fid
    service = Service()
    before = zone.read_bytes()

    answer = bulk(zone, [fid], "crossing", service)

    assert left_out(answer["skipped"]) == {fid: "no fix to apply"}
    assert answer["state"]["undo"] is None
    assert zone.read_bytes() == before


def test_a_batch_that_fixes_nothing_leaves_the_stored_flag_position(zone):
    crossing = flag_of_type(zone, "crossing").fid
    current = ask(zone, "state")["state"]["item"]["fid"]
    before = zone.read_bytes()

    answer = bulk(zone, [crossing], "crossing", current_fid=current)

    assert answer["state"]["item"]["fid"] == current
    assert zone.read_bytes() == before


def test_undo_fix_takes_one_flag_of_a_batch_back_and_leaves_the_others_fixed(zone):
    fids, rows = stubs_on(zone, 3)
    bulk(zone, fids, "stub")

    ask(zone, "undo_fix", fid=fids[1], annotator="Thandi")

    assert status_of(zone, rows) == ["deleted", "kept", "deleted"]


def test_a_batch_of_mixed_types_no_flags_or_unknown_flags_is_refused(zone):
    stub, crossing = (flag_of_type(zone, t).fid for t in ("stub", "crossing"))
    for fids in ([stub, crossing], [], [stub, 9999]):
        answer = refused(
            zone, "bulk_apply_fix", fids=fids, flag_type="stub", annotator="Thandi"
        )
        assert answer["error_type"] == "ValueError"


def test_the_preview_changes_nothing_and_the_write_does_what_it_said(zone):
    fids, rows = stubs_on(zone, 4)
    service = Service()
    ask(zone, "mark_reviewed", service, fid=fids[1], reviewed=True, annotator="Sipho")
    ask(zone, "apply_fix", service, fid=fids[2], annotator="Sipho")
    ask(zone, "undo", service)
    before = zone.read_bytes()

    seen = preview(zone, reversed(fids), "stub", service)

    assert zone.read_bytes() == before
    # The preview is no undo step, and what was undone can still be redone.
    assert seen["state"]["undo"] == f"#{fids[1]} reviewed"
    assert seen["state"]["redo"] == f"apply fix on #{fids[2]}"
    assert seen["fixed"] == [fids[0], fids[2], fids[3]]
    assert seen["deleted"] == sorted([rows[0], rows[2], rows[3]])
    assert left_out(seen["skipped"]) == {fids[1]: "already reviewed"}

    done = bulk(zone, fids, "stub", service)

    parts = ("fixed", "added", "deleted", "skipped", "refused")
    assert [done[p] for p in parts] == [seen[p] for p in parts]
    assert status_of(zone, rows) == ["deleted", "kept", "deleted", "deleted"]


def test_the_preview_gives_added_roads_and_refusals(zone):
    gaps = [i.fid for i in gap_proposals(zone)]
    rows = read(zone, "flags").loc[gaps, "proposal_fid"].astype(int).tolist()
    ((_, raw_id, line),) = roads(zone, 1)
    kind = "missing_reference_road"
    outside = add_flag(zone, kind, middle(line).buffer(1.0).envelope, [raw_id])

    assert preview(zone, gaps, "gap")["added"] == rows
    assert left_out(preview(zone, [outside], kind)["refused"]) == {
        outside: "roads run outside the flag area"
    }


def test_the_preview_counts_a_road_deleted_earlier_in_the_batch(zone):
    (_, raw_a, line_a), (_, raw_b, line_b) = roads(zone, 2)
    pair = [
        add_flag(zone, "duplicate", middle(line), [raw_a, raw_b])
        for line in (line_a, line_b)
    ]

    answer = preview(zone, pair, "duplicate")

    assert len(answer["fixed"]) == len(answer["deleted"]) == 1
    assert list(left_out(answer["refused"]).values()) == [
        "the road to keep is no longer a road"
    ]


def test_the_preview_refuses_mixed_types_no_flags_and_unknown_flags(zone):
    stub, crossing = (flag_of_type(zone, t).fid for t in ("stub", "crossing"))
    for fids in ([stub, crossing], [], [stub, 9999]):
        answer = refused(zone, "preview_bulk_fix", fids=fids, flag_type="stub")
        assert answer["error_type"] == "ValueError"
        assert "unknown op" not in answer["error"]
