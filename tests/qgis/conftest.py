"""Tests that open a packaged zone in real QGIS. They run in QGIS's own Python
with pytest-qgis, which starts QGIS once for the session:

    QT_QPA_PLATFORM=offscreen PYTHONPATH=<qgis>/share/qgis/python \\
        <qgis python> -m pytest tests/qgis

``tests/sentinel2data/test_qgis_suite.py`` runs that command from the repo
venv suite. The zone is built by the repo venv's Python (``ROSA_REPO_PYTHON``,
default ``.venv/bin/python``), which also runs the review service.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from qgis.core import QgsProject

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "src" / "sentinel2data" / "cleaning" / "qgis_plugin"))


@pytest.fixture(scope="session")
def repo_python() -> str:
    return os.environ.get("ROSA_REPO_PYTHON") or str(REPO / ".venv" / "bin" / "python")


@pytest.fixture(scope="session")
def built(repo_python, tmp_path_factory) -> Path:
    """The train zone, packaged and after ``detect``, built once per session."""
    out = tmp_path_factory.mktemp("built")
    # QGIS's PYTHONPATH would leak its 3.x modules into the venv's Python.
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    result = subprocess.run(
        [repo_python, "-m", "tests.qgis.build_zone", str(out)],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return out


def open_copy(zone_folder: Path, dest: Path) -> QgsProject:
    """Copy a zone folder to ``dest`` and open its project, as an annotator
    opens one they were sent."""
    shutil.copytree(zone_folder, dest)
    (qgs,) = dest.glob("*.qgs")
    project = QgsProject.instance()
    project.clear()
    assert project.read(str(qgs)), qgs
    return project


def only_dir(parent: Path) -> Path:
    (child,) = parent.iterdir()
    return child
