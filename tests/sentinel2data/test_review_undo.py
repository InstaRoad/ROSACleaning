"""Undo and redo of the review service's writes, on the train zone GeoPackage
after ``detect``.

Each test runs actions through one ``Service``, the way the plugin's session
does, and compares the whole zone GeoPackage before and after."""

import shutil
import sqlite3
from contextlib import closing

import pyogrio
import pytest

from sentinel2data.cleaning import gpkg_geometry, review, review_history
from sentinel2data.cleaning.review_service import Service
from tests.sentinel2data.test_copy_reference import reference_roads
from tests.sentinel2data.test_detect import gpkg, run_detect, update_in_place
from tests.sentinel2data.test_replace_area import (
    DUPLICATE_STREETS_BOX,
    SECONDARY_ROAD_BOX,
    area,
)
from tests.sentinel2data.test_review import flag_of_type
from tests.sentinel2data.test_review_service import ask, refused

# Every table an action writes. The review position is left out: undo moves it.
WRITTEN_TABLES = (
    "labels",
    "flags",
    "chips",
    "flag_deletions",
    "proposal_rows",
    "connector_vertices",
    "reference_copies",
    "category_pass",
)


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


@pytest.fixture
def service():
    return Service()


def dump(zone) -> dict:
    """Every row of the tables actions write, a missing table read as empty."""
    with closing(sqlite3.connect(zone)) as con:
        tables = {n for (n,) in con.execute("SELECT name FROM sqlite_master")}
        return {
            t: con.execute(f'SELECT * FROM "{t}" ORDER BY fid').fetchall()
            if t in tables
            else []
            for t in WRITTEN_TABLES
        }


def proposal(zone) -> review.FlagItem:
    return next(i for i in review.build_queue(zone) if i.is_proposal)


def test_apply_fix_undone_puts_the_zone_back_and_redone_applies_it_again(zone, service):
    fid = flag_of_type(zone, "stub").fid
    before = dump(zone)
    done = ask(zone, "apply_fix", service, fid=fid, annotator="Thandi")
    after = dump(zone)
    assert after != before
    assert done["state"]["undo"] == f"apply fix on #{fid}"
    assert done["state"]["redo"] is None

    undone = ask(zone, "undo", service)

    assert dump(zone) == before
    assert undone["state"]["undo"] is None
    assert undone["state"]["redo"] == f"apply fix on #{fid}"

    redone = ask(zone, "redo", service)

    assert dump(zone) == after
    assert redone["state"]["undo"] == f"apply fix on #{fid}"
    assert redone["state"]["redo"] is None


def first_reference_road(zone) -> int:
    return int(reference_roads(zone).index[0])


def kept_roads_not_large(zone, n) -> list[int]:
    labels = pyogrio.read_dataframe(
        zone, layer="labels", fid_as_index=True, read_geometry=False
    )
    return [
        int(f)
        for f in labels.index[
            (labels["status"] == "kept") & (labels["scale_class"] != "large")
        ][:n]
    ]


def street_on(zone, box) -> int:
    labels = pyogrio.read_dataframe(zone, layer="labels", fid_as_index=True)
    return int(labels.index[labels.geometry.intersects(area(box))][0])


def reference_on(zone, box) -> int:
    refs = reference_roads(zone)
    return int(refs.index[refs.geometry.intersects(area(box))][0])


def proposals_of(zone) -> list[review.FlagItem]:
    return [i for i in review.build_queue(zone) if i.is_proposal]


# Each write type as (the requests that set it up, then the write's op, args
# and the name its undo step shows), for the zone. The train zone has three
# gap proposals, the first two sharing their road rows, a stub, a duplicate
# and a crossing.
ACTIONS = {
    "mark reviewed": lambda z: (
        [],
        "mark_reviewed",
        {"fid": (f := flag_of_type(z, "stub").fid), "reviewed": True},
        f"#{f} reviewed",
    ),
    "unmark reviewed": lambda z: (
        [
            (
                "mark_reviewed",
                {"fid": (f := flag_of_type(z, "stub").fid), "reviewed": True},
            )
        ],
        "mark_reviewed",
        {"fid": f, "reviewed": False},
        f"#{f} not reviewed",
    ),
    "apply fix on a stub": lambda z: (
        [],
        "apply_fix",
        {"fid": (f := flag_of_type(z, "stub").fid)},
        f"apply fix on #{f}",
    ),
    "apply fix on a duplicate": lambda z: (
        [],
        "apply_fix",
        {"fid": (f := flag_of_type(z, "duplicate").fid)},
        f"apply fix on #{f}",
    ),
    "apply fix that only marks": lambda z: (
        [],
        "apply_fix",
        {"fid": (f := flag_of_type(z, "crossing").fid)},
        f"apply fix on #{f}",
    ),
    "apply fix on a proposal": lambda z: (
        [],
        "apply_fix",
        {"fid": (f := proposal(z).fid)},
        f"apply fix on #{f}",
    ),
    "apply fix on a proposal sharing roads with an accepted one": lambda z: (
        [("apply_fix", {"fid": (p := proposals_of(z))[0].fid})],
        "apply_fix",
        {"fid": (f := p[1].fid)},
        f"apply fix on #{f}",
    ),
    "apply fix on a rejected proposal": lambda z: (
        [("reject", {"fid": (f := proposal(z).fid)})],
        "apply_fix",
        {"fid": f},
        f"apply fix on #{f}",
    ),
    "reject": lambda z: ([], "reject", {"fid": (f := proposal(z).fid)}, f"reject #{f}"),
    "reject an accepted proposal": lambda z: (
        [("apply_fix", {"fid": (f := proposal(z).fid)})],
        "reject",
        {"fid": f},
        f"reject #{f}",
    ),
    "undo fix on a stub": lambda z: (
        [("apply_fix", {"fid": (f := flag_of_type(z, "stub").fid)})],
        "undo_fix",
        {"fid": f},
        f"undo fix on #{f}",
    ),
    "undo fix on an accepted proposal": lambda z: (
        [("apply_fix", {"fid": (f := proposal(z).fid)})],
        "undo_fix",
        {"fid": f},
        f"undo fix on #{f}",
    ),
    "undo fix on a rejected proposal": lambda z: (
        [("reject", {"fid": (f := proposal(z).fid)})],
        "undo_fix",
        {"fid": f},
        f"undo fix on #{f}",
    ),
    "mark chip reviewed": lambda z: (
        [],
        "set_chip_reviewed",
        {"fid": (c := proposal(z)).chip_fid, "reviewed": True},
        f"chip {c.chip} reviewed",
    ),
    "unmark chip reviewed": lambda z: (
        [
            (
                "set_chip_reviewed",
                {"fid": (c := proposal(z)).chip_fid, "reviewed": True},
            )
        ],
        "set_chip_reviewed",
        {"fid": c.chip_fid, "reviewed": False},
        f"chip {c.chip} not reviewed",
    ),
    "copy reference": lambda z: (
        [],
        "copy_reference",
        {"reference_fids": [first_reference_road(z)]},
        "copy reference road",
    ),
    "reclassify a road": lambda z: (
        [],
        "reclassify",
        {"fids": (f := kept_roads_not_large(z, 1)), "scale": "large"},
        f"reclassify label #{f[0]} large",
    ),
    "reclassify three roads in one step": lambda z: (
        [],
        "reclassify",
        {"fids": kept_roads_not_large(z, 3), "scale": "large"},
        "reclassify 3 labels large",
    ),
    "set categories done": lambda z: (
        [],
        "set_categories_done",
        {"done": True},
        "categories done",
    ),
    "clear categories done": lambda z: (
        [("set_categories_done", {"done": True})],
        "set_categories_done",
        {"done": False},
        "categories not done",
    ),
    "replace an area": lambda z: (
        [],
        "replace_area",
        {"box": SECONDARY_ROAD_BOX},
        "replace area",
    ),
    "replace an area over modified, added and copied rows": lambda z: (
        [
            (
                "reclassify",
                {"fids": [street_on(z, DUPLICATE_STREETS_BOX)], "scale": "large"},
            ),
            (
                "copy_reference",
                {"reference_fids": [reference_on(z, DUPLICATE_STREETS_BOX)]},
            ),
        ],
        "replace_area",
        {"box": DUPLICATE_STREETS_BOX},
        "replace area",
    ),
    "copy two reference roads": lambda z: (
        [],
        "copy_reference",
        {"reference_fids": [int(f) for f in reference_roads(z).index[:2]]},
        "copy 2 reference roads",
    ),
}

# The review core's own tables, which a zone has only after its first write.
REVIEW_LOG_TABLES = (
    "flag_deletions",
    "proposal_rows",
    "connector_vertices",
    "reference_copies",
    "review_position",
)


def tables(zone) -> set[str]:
    with closing(sqlite3.connect(zone)) as con:
        return {n for (n,) in con.execute("SELECT name FROM sqlite_master")}


def drop_review_tables(zone, names=REVIEW_LOG_TABLES):
    """Make ``zone`` a package from before the packager created the review
    core's tables, whose first review write creates them."""
    with closing(sqlite3.connect(zone)) as con, con:
        for name in names:
            con.execute(f'DROP TABLE "{name}"')
            con.execute("DELETE FROM gpkg_contents WHERE table_name = ?", (name,))


def schema(zone) -> set[tuple[str, str]]:
    with closing(sqlite3.connect(zone)) as con:
        return set(con.execute("SELECT type, name FROM sqlite_master"))


@pytest.fixture(params=["no review logs yet", "review logs exist"])
def set_up(request, zone):
    """Sets up a write type on the zone, returning its op, args and name.
    The first param starts from a zone without review log tables, so when
    the write type needs no setup its write is the one that creates them."""

    def run(action, service):
        if request.param == "no review logs yet":
            drop_review_tables(zone)
        setup, op, args, name = ACTIONS[action](zone)
        if request.param == "review logs exist":
            other = Service()  # its undo step is not the service's under test
            crossing = flag_of_type(zone, "crossing").fid
            ask(
                zone,
                "mark_reviewed",
                other,
                fid=crossing,
                reviewed=True,
                annotator="Sipho",
            )
            ask(zone, "undo", other)
            assert set(REVIEW_LOG_TABLES) <= tables(zone)
        elif not setup:
            assert not set(REVIEW_LOG_TABLES) & tables(zone)
        for set_op, set_args in setup:
            ask(zone, set_op, service, annotator="Sipho", **set_args)
        return op, args, name

    return run


@pytest.mark.parametrize("action", ACTIONS)
def test_each_action_undone_puts_the_zone_back_and_redone_does_it_again(
    zone, service, set_up, action
):
    op, args, name = set_up(action, service)
    before = dump(zone)
    known_schema = schema(zone)
    ask(zone, op, service, annotator="Thandi", **args)
    after = dump(zone)
    assert after != before
    written_schema = schema(zone)
    assert known_schema <= written_schema
    assert written_schema - known_schema <= {("table", t) for t in REVIEW_LOG_TABLES}

    assert ask(zone, "undo", service)["state"]["redo"] == name
    assert dump(zone) == before
    assert schema(zone) == written_schema
    assert ask(zone, "redo", service)["state"]["undo"] == name
    assert dump(zone) == after
    assert schema(zone) == written_schema
    assert ask(zone, "undo", service)["state"]["redo"] == name
    assert dump(zone) == before


def test_undo_and_redo_restore_a_review_log_whose_fid_is_not_first(zone, service):
    drop_review_tables(zone, ["flag_deletions"])
    with closing(sqlite3.connect(zone)) as con, con:
        con.execute(
            "CREATE TABLE flag_deletions (flag_fid INTEGER NOT NULL, "
            "fid INTEGER PRIMARY KEY AUTOINCREMENT, label_fid INTEGER NOT NULL, "
            "status TEXT, reason TEXT, annotator TEXT)"
        )
    flag = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", service, fid=flag, annotator="Thandi")
    fixed = dump(zone)
    ask(zone, "undo_fix", service, fid=flag, annotator="Sipho")
    restored = dump(zone)

    ask(zone, "undo", service)

    assert dump(zone) == fixed
    ask(zone, "redo", service)
    assert dump(zone) == restored


def changed_rows(before: dict, after: dict) -> dict[str, list[tuple]]:
    """Per table, the rows a write left that differ from the rows before it."""
    return {
        t: [row for row in after[t] if row not in before[t]]
        for t in WRITTEN_TABLES
        if any(row not in before[t] for row in after[t])
    }


def hand_set(zone, table, fid, value):
    """Set the last column of ``table`` row ``fid`` to ``value``, the way
    QGIS saves an edit (see ``update_in_place``)."""
    with closing(sqlite3.connect(zone)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        cursor = con.execute(f'SELECT * FROM "{table}" LIMIT 0')
        column = cursor.description[-1][0]
        con.execute(f'UPDATE "{table}" SET "{column}" = ? WHERE fid = ?', (value, fid))


@pytest.mark.parametrize("action", ACTIONS)
def test_a_hand_edit_to_a_surviving_changed_row_refuses_undo(
    zone, service, set_up, action
):
    op, args, name = set_up(action, service)
    before = dump(zone)
    ask(zone, op, service, annotator="Thandi", **args)
    after = dump(zone)
    changed = changed_rows(before, after)
    assert changed

    for table, rows in changed.items():
        row = rows[0]
        hand_set(zone, table, row[0], "Hand edit")
        edited = dump(zone)

        answer = refused(zone, "undo", service)

        assert answer["error_type"] == "ChangedByHand", (table, answer)
        assert dump(zone) == edited
        hand_set(zone, table, row[0], row[-1])
        assert dump(zone) == after

    assert ask(zone, "undo", service)["state"]["redo"] == name
    assert dump(zone) == before


def test_unmark_reviewed_undo_fix_and_unmark_chip_are_undone_too(zone, service):
    stub = flag_of_type(zone, "stub").fid
    chip = proposal(zone)
    ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")
    ask(
        zone,
        "set_chip_reviewed",
        service,
        fid=chip.chip_fid,
        reviewed=True,
        annotator="Thandi",
    )
    fixed = dump(zone)

    for op, args, name in (
        ("undo_fix", {"fid": stub}, f"undo fix on #{stub}"),
        ("mark_reviewed", {"fid": stub, "reviewed": False}, f"#{stub} not reviewed"),
        (
            "set_chip_reviewed",
            {"fid": chip.chip_fid, "reviewed": False},
            f"chip {chip.chip} not reviewed",
        ),
    ):
        before = dump(zone)
        ask(zone, op, service, annotator="Sipho", **args)
        after = dump(zone)
        assert after != before
        assert ask(zone, "undo", service)["state"]["redo"] == name
        assert dump(zone) == before
        ask(zone, "redo", service)
        assert dump(zone) == after

    for _ in range(3):
        ask(zone, "undo", service)
    assert dump(zone) == fixed


def test_mixed_actions_undone_in_reverse_order_step_back_through_each_state(
    zone, service
):
    stub = flag_of_type(zone, "stub").fid
    item = proposal(zone)
    states = [dump(zone)]
    for op, args in (
        ("apply_fix", {"fid": stub}),
        ("reject", {"fid": item.fid}),
        ("apply_fix", {"fid": item.fid}),  # undoes the Reject first
        ("set_chip_reviewed", {"fid": item.chip_fid, "reviewed": True}),
        ("copy_reference", {"reference_fids": [first_reference_road(zone)]}),
        ("undo_fix", {"fid": stub}),
    ):
        ask(zone, op, service, annotator="Thandi", **args)
        states.append(dump(zone))

    for expected in reversed(states[:-1]):
        ask(zone, "undo", service)
        assert dump(zone) == expected
    assert ask(zone, "state", service)["state"]["undo"] is None
    assert refused(zone, "undo", service)["error"] == "Nothing to undo."

    for expected in states[1:]:
        ask(zone, "redo", service)
        assert dump(zone) == expected


def test_undo_stays_on_the_flag_it_puts_back(zone, service):
    stub = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")

    undone = ask(zone, "undo", service)

    assert undone["state"]["item"]["fid"] == stub


def test_a_new_write_clears_the_redo_side(zone, service):
    stub = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")
    assert ask(zone, "undo", service)["state"]["redo"] is not None
    ask(zone, "next_flag", service)  # a move is no write
    assert ask(zone, "state", service)["state"]["redo"] is not None

    answer = ask(
        zone, "mark_reviewed", service, fid=stub, reviewed=True, annotator="Thandi"
    )

    assert answer["state"]["redo"] is None
    assert refused(zone, "redo", service)["error"] == "Nothing to redo."


def test_a_write_that_changes_nothing_adds_no_step(zone, service):
    stub = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")
    ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")  # applied already

    ask(zone, "undo", service)

    assert ask(zone, "state", service)["state"]["undo"] is None


def test_a_reclassify_that_changes_nothing_adds_no_step(zone, service):
    ask(zone, "set_categories_done", service, done=True, annotator="Thandi")
    labels = pyogrio.read_dataframe(zone, layer="labels", fid_as_index=True)
    street = int(labels.index[labels["road_class"] == "Street"][0])

    answer = ask(
        zone, "reclassify", service, fids=[street], scale="small", annotator="Thandi"
    )

    assert answer["reclassified"] == []
    assert answer["state"]["undo"] == "categories done"
    assert ask(zone, "undo", service)["state"]["undo"] is None


def test_another_geopackage_or_a_restart_clears_the_history(zone, service, tmp_path):
    stub = flag_of_type(zone, "stub").fid
    ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")
    other = tmp_path / "other.gpkg"
    shutil.copy(zone, other)

    ask(other, "state", service)  # another zone, or the other road label base

    assert ask(zone, "state", service)["state"]["undo"] is None
    assert refused(zone, "undo", service)["error"] == "Nothing to undo."

    ask(zone, "apply_fix", service, fid=proposal(zone).fid, annotator="Thandi")
    assert refused(zone, "undo", Service())["error"] == "Nothing to undo."


def test_an_undo_after_a_hand_edit_is_refused_naming_the_rows(zone, zones, service):
    stub = flag_of_type(zone, "stub").fid
    (row,) = ask(zone, "apply_fix", service, fid=stub, annotator="Thandi")["deleted"]
    update_in_place(zones, "labels", "status", "modified", [int(row)])
    edited = dump(zone)

    answer = refused(zone, "undo", service)

    assert answer["error_type"] == "ChangedByHand"
    assert f"label {row}" in answer["error"]
    assert "Nothing was written" in answer["error"]
    assert dump(zone) == edited
    assert ask(zone, "state", service)["state"]["undo"] == f"apply fix on #{stub}"


def test_undo_is_refused_when_a_deleted_proposal_row_was_recreated(zone, service):
    fid = proposal(zone).fid
    before = dump(zone)
    ask(zone, "reject", service, fid=fid, annotator="Thandi")
    after = dump(zone)
    (deleted,) = [row for row in before["labels"] if row not in after["labels"]]
    placeholders = ", ".join("?" for _ in deleted)
    with closing(sqlite3.connect(zone)) as con, con:
        gpkg_geometry.register_rtree_functions(con)
        con.execute(f"INSERT INTO labels VALUES ({placeholders})", deleted)
    edited = dump(zone)

    answer = refused(zone, "undo", service)

    assert answer["error_type"] == "ChangedByHand"
    assert f"label {deleted[0]}" in answer["error"]
    assert dump(zone) == edited


def test_a_redo_after_a_hand_edit_is_refused_naming_the_rows(zone, zones, service):
    stub = flag_of_type(zone, "stub").fid
    ask(zone, "mark_reviewed", service, fid=stub, reviewed=True, annotator="Thandi")
    ask(zone, "undo", service)
    update_in_place(zones, "flags", "reviewed", 1, [stub])
    edited = dump(zone)

    answer = refused(zone, "redo", service)

    assert f"flag {stub}" in answer["error"]
    assert dump(zone) == edited


def try_edit(zone, fid):
    with closing(sqlite3.connect(zone, timeout=0)) as other, other:
        gpkg_geometry.register_rtree_functions(other)
        other.execute("UPDATE flags SET annotator = 'Hand edit' WHERE fid = ?", (fid,))


def test_history_records_only_writes_from_the_actions_transaction(
    zone, service, monkeypatch
):
    fid = flag_of_type(zone, "stub").fid
    other = proposal(zone).fid
    original_start_capture = review_history.start_capture
    original_read_captured_changes = review_history.read_captured_changes
    calls = []

    def check_locked(con):
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            try_edit(zone, other)
        calls.append(con)

    def start_capture(con):
        check_locked(con)
        return original_start_capture(con)

    def read_captured_changes(con, original_columns):
        check_locked(con)
        return original_read_captured_changes(con, original_columns)

    monkeypatch.setattr(review_history, "start_capture", start_capture)
    monkeypatch.setattr(review_history, "read_captured_changes", read_captured_changes)
    ask(zone, "mark_reviewed", service, fid=fid, reviewed=True, annotator="Thandi")
    assert len(calls) == 2 and calls[0] is calls[1]
    try_edit(zone, other)

    ask(zone, "undo", service)

    with closing(sqlite3.connect(zone)) as con:
        stored = dict(con.execute("SELECT fid, annotator FROM flags"))
    assert stored[fid] is None
    assert stored[other] == "Hand edit"


@pytest.mark.parametrize("op", ["undo", "redo"])
def test_history_checks_and_writes_rows_in_one_transaction(
    zone, service, monkeypatch, op
):
    fid = flag_of_type(zone, "stub").fid
    ask(zone, "mark_reviewed", service, fid=fid, reviewed=True, annotator="Thandi")
    if op == "redo":
        ask(zone, "undo", service)
    original = review_history._current
    checks = []

    def current(con, columns, row):
        image = original(con, columns, row)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            try_edit(zone, fid)
        checks.append(row.fid)
        return image

    monkeypatch.setattr(review_history, "_current", current)
    ask(zone, op, service)

    assert checks == [fid]
    with closing(sqlite3.connect(zone)) as con:
        stored = con.execute(
            "SELECT annotator FROM flags WHERE fid = ?", (fid,)
        ).fetchone()
    assert stored == ("Thandi" if op == "redo" else None,)
