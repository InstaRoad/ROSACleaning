"""The review queue QGIS plugin's parts that run without QGIS: its client for
the review service, which starts a real service process here, and installing
the plugin into a QGIS profile. ``tests/qgis/test_review_plugin.py`` covers
the parts that run in QGIS."""

import ast
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from sentinel2data.cleaning import review
from sentinel2data.cleaning.contract import REFERENCE_LAYERS, SCALE_CLASSES
from sentinel2data.cleaning.qgis_plugin import rosa_review_queue as plugin_package
from sentinel2data.cleaning.qgis_plugin.rosa_review_queue import hints
from sentinel2data.cleaning.qgis_plugin.rosa_review_queue.client import (
    ReviewClient,
    ServiceError,
    service_python,
)
from sentinel2data.cleaning.qgis_project import SCALE_CLASS_LOOKS
from sentinel2data.cli import app
from tests.sentinel2data.test_detect import gpkg, run_detect
from tests.sentinel2data.test_review import read


@pytest.fixture
def zone(zones):
    run_detect(zones)
    return gpkg(zones)


@pytest.fixture
def client():
    with ReviewClient(sys.executable) as c:
        yield c


def test_the_client_applies_a_fix_through_a_running_service(zone, client):
    first, second = review.build_queue(zone)[:2]
    assert client.ask("state", zone)["state"]["item"]["fid"] == first.fid
    answer = client.ask("apply_fix", zone, fid=first.fid, annotator="Thandi")
    assert answer["state"]["item"]["fid"] == second.fid
    assert bool(read(zone, "flags").loc[first.fid, "reviewed"])


def test_a_refusal_comes_back_as_an_answer_and_the_service_keeps_running(zone, client):
    refused = client.ask("apply_fix", zone, fid=-1, annotator="Thandi")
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


def plugin_dict_values(module: str, name: str) -> list:
    """The values of dict literal ``name`` in plugin module ``module``, read
    from its source, since the plugin's modules import QGIS."""
    source = (Path(plugin_package.__file__).parent / f"{module}.py").read_text()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            assert isinstance(node.value, ast.Dict)
            return [ast.literal_eval(v) for v in node.value.values]
    raise AssertionError(f"{module}.{name} not found")


def test_the_plugins_copies_of_contract_names_match_the_contract():
    assert tuple(plugin_dict_values("panel", "CATEGORY_KEYS")) == SCALE_CLASSES
    assert tuple(plugin_dict_values("zone", "REFERENCE_LAYERS")) == REFERENCE_LAYERS
    assert tuple(hints.CATEGORIES) == SCALE_CLASSES
    assert tuple(SCALE_CLASS_LOOKS) == SCALE_CLASSES
