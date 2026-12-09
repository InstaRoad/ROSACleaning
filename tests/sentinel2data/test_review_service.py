"""The review service: the JSON-lines layer the QGIS plugin drives the review
core through, on the train zone GeoPackage after ``detect``."""

import json

import pytest

from sentinel2data.cleaning import review
from sentinel2data.cleaning.review_service import handle
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_review import (
    assert_same_rows,
    detect_with_stub_hidden,
    read,
)


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


def ask(zone, op, **args):
    """``handle``'s answer as it arrives over the wire."""
    response = json.loads(json.dumps(handle({"op": op, "gpkg": str(zone), **args})))
    assert response["ok"], response
    return response


def test_state_gives_the_current_item_its_place_and_the_progress(zone):
    first = review.build_queue(zone)[0]
    state = ask(zone, "state")["state"]
    assert state["item"]["kind"] == first.kind == "proposal"
    assert state["item"]["fid"] == first.fid
    assert state["item"]["extent"] == list(first.extent)
    assert (state["index"], state["length"]) == (0, len(review.build_queue(zone)))
    p = review.progress(zone)
    assert state["progress"] == {
        "done": 0,
        "total": p.total,
        "remaining": p.total,
        "flags_decided": 0,
        "flags_total": p.flags_total,
        "tiles_reviewed": 0,
        "tiles_kept": p.tiles_kept,
    }


def test_deciding_writes_the_decision_and_moves_on_to_the_next_item(zone):
    first, second = review.build_queue(zone)[:2]
    answer = ask(zone, "decide", fid=first.fid, decision="real", annotator="Thandi")
    flags = read(zone, "flags")
    assert (flags.loc[first.fid, "decision"], flags.loc[first.fid, "annotator"]) == (
        "real",
        "Thandi",
    )
    assert answer["deleted"] == []
    assert answer["state"]["item"]["fid"] == second.fid
    assert answer["state"]["progress"]["flags_decided"] == 1


@pytest.mark.parametrize(
    "request_args, error_type",
    [
        ({"op": "decide", "decision": "real", "annotator": " "}, "ValueError"),
        ({"op": "decide", "decision": "maybe", "annotator": "Thandi"}, "ValueError"),
        ({"op": "teleport"}, "ValueError"),
        ({"op": "state", "filter": {"kind": "road"}}, "ValueError"),
    ],
)
def test_a_refused_request_answers_with_the_error_and_writes_nothing(
    zone, request_args, error_type
):
    first = review.build_queue(zone)[0]
    before = read(zone, "flags")
    answer = handle({"gpkg": str(zone), "fid": first.fid, **request_args})
    assert answer["ok"] is False
    assert answer["error_type"] == error_type
    assert answer["error"]
    assert_same_rows(read(zone, "flags"), before)


def test_previous_and_next_step_one_item_and_say_when_they_cannot(zone):
    first, second = review.build_queue(zone)[:2]
    ask(zone, "decide", fid=first.fid, decision="not_defect", annotator="Thandi")

    previous = ask(zone, "previous")
    assert (
        previous["moved"],
        previous["state"]["item"]["fid"],
        previous["state"]["index"],
    ) == (True, first.fid, 0)
    assert ask(zone, "previous")["moved"] is False
    following = ask(zone, "next")
    assert (following["moved"], following["state"]["item"]["fid"]) == (
        True,
        second.fid,
    )


def test_back_and_forward_skip_to_the_nearest_item_not_done(zone):
    queue = review.build_queue(zone)
    for item in (queue[1], queue[2]):
        ask(zone, "decide", fid=item.fid, decision="not_defect", annotator="Thandi")
    ask(zone, "go_to", kind=queue[3].kind, fid=queue[3].fid)

    back = ask(zone, "back")
    assert (back["moved"], back["state"]["index"]) == (True, 0)
    assert ask(zone, "back")["moved"] is False
    forward = ask(zone, "forward")
    assert (forward["moved"], forward["state"]["index"]) == (True, 3)


def test_a_decision_walks_on_to_the_next_item_even_when_it_is_done(zone):
    queue = review.build_queue(zone)
    for item in queue[:3]:
        ask(zone, "decide", fid=item.fid, decision="not_defect", annotator="Thandi")
    ask(zone, "go_to", kind=queue[0].kind, fid=queue[0].fid)

    answer = ask(zone, "decide", fid=queue[0].fid, decision="real", annotator="Thandi")
    assert answer["state"]["index"] == 1  # done, but next in order


def test_a_decision_on_the_last_item_goes_to_the_first_not_done(zone):
    queue = review.build_queue(zone, review.QueueFilter(kind="tile"))
    last = queue[-1]
    answer = ask(
        zone, "review_tile", fid=last.fid, annotator="Thandi", filter={"kind": "tile"}
    )
    assert answer["state"]["item"]["fid"] == queue[0].fid


def test_a_decision_with_stay_stays_on_the_item_picked_on_the_map(zone):
    queue = review.build_queue(zone)
    flag = next(i for i in queue if i.kind == "flag")
    tile = next(i for i in queue if i.kind == "tile")
    ask(zone, "go_to", kind=flag.kind, fid=flag.fid)

    decided = ask(
        zone,
        "decide",
        fid=flag.fid,
        decision="not_defect",
        annotator="Thandi",
        stay=True,
    )
    assert decided["state"]["item"]["fid"] == flag.fid
    assert decided["state"]["item"]["decision"] == "not_defect"
    reviewed = ask(zone, "review_tile", fid=tile.fid, annotator="Thandi", stay=True)
    assert (reviewed["state"]["item"]["kind"], reviewed["state"]["item"]["fid"]) == (
        "tile",
        tile.fid,
    )
    assert reviewed["state"]["item"]["reviewed"] is True


def test_reviewing_a_tile_stores_the_note_under_the_filter_given(zone):
    tile = review.build_queue(zone, review.QueueFilter(kind="tile"))[0]
    answer = ask(
        zone,
        "review_tile",
        fid=tile.fid,
        annotator="Thandi",
        note="river crossing",
        filter={"kind": "tile"},
    )
    tiles = read(zone, "tiles")
    assert (tiles.loc[tile.fid, "note"], tiles.loc[tile.fid, "annotator"]) == (
        "river crossing",
        "Thandi",
    )
    assert answer["state"]["item"]["kind"] == "tile"
    assert answer["state"]["item"]["fid"] != tile.fid
    assert answer["state"]["progress"]["tiles_reviewed"] == 1


def test_state_lists_the_filter_choices_and_hidden_detectors(zones):
    detect_with_stub_hidden(zones)
    zone = gpkg(zones)

    state = ask(zone, "state")["state"]
    assert state["hidden"] == ["stub"]
    assert "needs_qgis" not in state
    assert state["choices"] == {
        "kind": ["proposal", "flag", "tile"],
        "flag_type": [
            "gap",
            "stub",
            "duplicate",
            "crossing",
            "additional_reference_road",
            "missing_reference_road",
            "invalid_car_reference_road",
        ],
        "source": ["labels", "reference"],
    }


def test_state_lists_every_queue_item_for_the_jump_list(zone):
    queue = review.build_queue(zone)
    first = queue[0]
    ask(zone, "decide", fid=first.fid, decision="real", annotator="Thandi")
    items = ask(zone, "state")["state"]["items"]
    assert [(kind, fid) for kind, fid, _, _ in items] == [
        (i.kind, i.fid) for i in queue
    ]
    assert items[0] == ["proposal", first.fid, first.type, "real"]
    tile = next(i for i in queue if i.kind == "tile")
    assert ["tile", tile.fid, tile.tile_id, ""] in items


def test_go_to_jumps_to_any_item_and_refuses_one_outside_the_queue(zone):
    queue = review.build_queue(zone)
    target = queue[-1]
    answer = ask(zone, "go_to", kind=target.kind, fid=target.fid)
    assert (answer["state"]["item"]["fid"], answer["state"]["index"]) == (
        target.fid,
        len(queue) - 1,
    )
    tile = next(i for i in queue if i.kind == "tile")
    refused = handle(
        {
            "op": "go_to",
            "gpkg": str(zone),
            "kind": tile.kind,
            "fid": tile.fid,
            "filter": {"kind": "flag"},
        }
    )
    assert (refused["ok"], refused["error_type"]) == (False, "ValueError")


def test_state_gives_the_fix_real_applies_to_the_current_flag_and_none_on_a_tile(
    zone,
):
    first = review.build_queue(zone)[0]
    state = ask(zone, "state")["state"]
    preview = review.fix_preview(zone, first.fid)
    assert state["fix"] == {"text": preview.text, "labels": list(preview.labels)}

    ask(zone, "go_to", kind="tile", fid=review.build_queue(zone)[-1].fid)
    assert ask(zone, "state")["state"]["fix"] is None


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
