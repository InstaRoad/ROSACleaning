"""The review queue QGIS plugin's parts that run without QGIS: its client for
the review service, which starts a real service process here, and installing
the plugin into a QGIS profile."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sentinel2data.cleaning import review
from sentinel2data.cleaning.plugin_install import PLUGIN_SOURCE
from sentinel2data.cleaning.qgis_plugin.rosa_review_queue.client import (
    ReviewClient,
    ServiceError,
    service_python,
)
from sentinel2data.cli import app
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_build_zones import _qgis_python, zone_dir
from tests.sentinel2data.test_review import read


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


@pytest.fixture
def client():
    with ReviewClient(sys.executable) as c:
        yield c


def test_the_client_decides_through_a_running_service(zone, client):
    first, second = review.build_queue(zone)[:2]
    assert client.ask("state", zone)["state"]["item"]["fid"] == first.fid
    answer = client.ask(
        "decide", zone, fid=first.fid, decision="real", annotator="Thandi"
    )
    assert answer["state"]["item"]["fid"] == second.fid
    assert read(zone, "flags").loc[first.fid, "decision"] == "real"


def test_a_refusal_comes_back_as_an_answer_and_the_service_keeps_running(zone, client):
    refused = client.ask("decide", zone, fid=-1, decision="real", annotator="Thandi")
    assert (refused["ok"], refused["error_type"]) == (False, "ValueError")
    assert client.ask("state", zone)["ok"]


def test_a_service_that_cannot_start_raises_with_its_error_output(zone, tmp_path):
    broken = tmp_path / "python"
    broken.write_text("#!/bin/sh\necho 'no review core here' >&2\nexit 3\n")
    broken.chmod(0o755)
    with (
        ReviewClient(str(broken)) as c,
        pytest.raises(ServiceError, match="no review core"),
    ):
        c.ask("state", zone)


def test_the_client_restarts_a_service_that_stopped(zone, client):
    client.ask("state", zone)
    client.close()
    assert client.ask("state", zone)["ok"]


def test_installing_copies_the_plugin_into_the_profile_with_this_python(tmp_path):
    profile = tmp_path / "profiles" / "default"
    (profile / "python" / "plugins" / "quick_map_services").mkdir(parents=True)

    result = CliRunner().invoke(
        app, ["install-qgis-plugin", "--profile-dir", str(profile)]
    )

    assert result.exit_code == 0, result.output
    plugins = profile / "python" / "plugins"
    installed = plugins / "rosa_review_queue"
    assert sorted(p.name for p in plugins.iterdir()) == [
        "quick_map_services",
        "rosa_review_queue",
    ]
    assert {"__init__.py", "metadata.txt", "client.py"} <= {
        p.name for p in installed.iterdir()
    }
    assert service_python(installed) == sys.executable
    assert str(installed) in result.output


def test_reinstalling_replaces_the_old_copy(tmp_path):
    profile = tmp_path / "default"
    args = ["install-qgis-plugin", "--profile-dir", str(profile)]
    CliRunner().invoke(app, args)
    stale = profile / "python" / "plugins" / "rosa_review_queue" / "stale.py"
    stale.write_text("")
    assert CliRunner().invoke(app, args).exit_code == 0
    assert not stale.exists()


def test_the_review_python_variable_overrides_the_installed_one(tmp_path, monkeypatch):
    monkeypatch.setenv("ROSA_REVIEW_PYTHON", "/opt/other/python")
    assert service_python(tmp_path) == "/opt/other/python"


def test_a_plugin_with_no_service_python_says_how_to_install(tmp_path, monkeypatch):
    monkeypatch.delenv("ROSA_REVIEW_PYTHON", raising=False)
    with pytest.raises(ServiceError, match="install-qgis-plugin"):
        service_python(tmp_path)


@pytest.fixture
def qgis_check(packaged, tmp_path):
    """What the plugin's zone layer and client did in headless QGIS, on a
    copy of the train zone folder after ``detect``."""
    found = _qgis_python()
    if found is None:
        pytest.skip(
            "QGIS not found (set QGIS_PYTHON to a Python that can import qgis.core)"
        )
    qgis_python, env = found
    zones = tmp_path / "zones"
    shutil.copytree(zone_dir(packaged), zones / TRAIN_ZONE)
    run_detect(zones)
    script = Path(__file__).with_name("qgis_review_plugin_check.py")
    result = subprocess.run(
        [
            qgis_python,
            str(script),
            str(PLUGIN_SOURCE.parent),
            str(zones / TRAIN_ZONE / f"{TRAIN_ZONE}.qgs"),
            sys.executable,
        ],
        check=False,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    lines = result.stdout.strip().splitlines()
    assert lines and lines[-1].startswith("{"), result.stderr
    return json.loads(lines[-1])


def test_accepting_in_qgis_shows_the_road_and_keeps_an_unsaved_hand_edit(qgis_check):
    assert qgis_check["first_kind"] == "proposal"
    assert qgis_check["buffer_modified"] and qgis_check["decided"]
    assert qgis_check["proposal_on_map"] == "added"
    assert qgis_check["hand_edit_on_map"] == "modified"
    assert qgis_check["still_editing"] and qgis_check["commit_after"]
    assert qgis_check["stored_proposal"] == ["added", "gap", "Thandi"]
    assert qgis_check["stored_hand_edit"] == ["modified", "misalignment"]
    assert qgis_check["stored_flag"] == ["real", "Thandi"]


def test_qgis_zooms_to_and_selects_the_next_item_with_sentinel_2_on(qgis_check):
    assert qgis_check["canvas_holds_next_item"]
    assert qgis_check["selected"] == [qgis_check["next_fid"]]
    assert qgis_check["s2_visible"] is True


def test_the_panel_keys_win_over_qgis_window_shortcuts_but_not_in_the_note(
    qgis_check,
):
    assert qgis_check["panel_keys"] == {
        "s2_toggled": True,
        "went_back": True,
        "window_actions_fired": [],
        "note": "SRTB",
    }


def test_the_road_tools_cut_with_one_click_then_delete_and_keep_a_piece(qgis_check):
    roads = qgis_check["roads"]
    assert roads["cut_tool_on"] and roads["pick_tool_after_cut"]
    assert roads["pieces"] == 2 and roads["lengths_add_up"]
    assert roads["picked_one_piece"]
    assert roads["reason_lists"] == {
        "delete": [
            "stub", "missing_overture_road", "invalid_car_overture_road",
            "identified_satellite_no_road", "duplicate", "temporally_removed", "parallel_lines",
        ],
        "add": [
            "gap", "additional_overture_road", "identified_satellite_road", "temporally_added",
            "parallel_lines",
        ],
    }
    # The deleted piece takes the delete reason; the rest of the raw road still
    # lies on it, so it stays kept.
    assert roads["after_delete"] == [["deleted", "stub"], ["kept", None]]
    # Kept again, the piece is kept with no reason.
    assert roads["after_keep"] == [["kept", None], ["kept", None]]
    assert roads["after_undo"] == roads["after_delete"]
    assert roads["saved"]
    assert roads["stored"] == roads["after_delete"]


def test_a_road_drawn_from_the_panel_takes_the_panels_add_reason(qgis_check):
    assert qgis_check["draw"] == {
        "button_enabled": False,  # no QGIS interface in this check
        # The form refuses an added road with no reason, so it starts on one.
        "form_while_drawing": "additional_overture_road",
        "form_after_drawing": None,
        "filled": "additional_overture_road",
        "own_reason": "temporally_added",
        "not_drawing": None,
    }


def test_a_selected_area_flag_is_outlined_not_filled(qgis_check):
    assert qgis_check["area_selection"] == {
        "default_hides_inside": True,
        "outlined_shows_inside": True,
    }


def test_the_panel_shows_and_highlights_the_fix_of_the_current_flag(qgis_check):
    fix = qgis_check["fix"]
    assert fix["labels"], "the current item is the accepted proposal"
    assert fix["highlighted"] == sorted(fix["labels"])
    assert fix["text_shown"]
