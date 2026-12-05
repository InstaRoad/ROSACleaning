"""Runs the QGIS tests in ``tests/qgis`` in QGIS's own Python with pytest-qgis,
so this suite covers them too. It skips when it finds no such Python."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
INSTALL = "<qgis python> -m pip install -r tests/qgis/requirements.txt"


def _qgis_python():
    """A Python that can import qgis.core and pytest_qgis, with its env, or None."""
    candidates = [os.environ.get("QGIS_PYTHON")]
    if qgis := shutil.which("qgis"):
        candidates.append(str(Path(qgis).with_name("python")))
    candidates += sorted(
        str(p) for p in Path.home().glob("*conda*/envs/qgis*/bin/python")
    )
    for python in filter(None, candidates):
        prefix = Path(python).resolve().parent.parent
        env = {
            **os.environ,
            "PYTHONPATH": str(prefix / "share" / "qgis" / "python"),
            "QT_QPA_PLATFORM": "offscreen",
        }
        try:
            ok = (
                subprocess.run(
                    [python, "-c", "import qgis.core, pytest_qgis"],
                    env=env,
                    capture_output=True,
                    timeout=60,
                    check=False,
                ).returncode
                == 0
            )
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        if ok:
            return python, env
    return None


def test_the_qgis_tests_pass_in_qgis():
    found = _qgis_python()
    if found is None:
        pytest.skip(
            "No QGIS Python with pytest-qgis found. Set QGIS_PYTHON to QGIS's "
            f"Python and run: {INSTALL}"
        )
    python, env = found
    result = subprocess.run(
        [python, "-m", "pytest", "tests/qgis", "-q", "-rf"],
        cwd=REPO,
        env={**env, "ROSA_REPO_PYTHON": sys.executable},
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-8000:] + result.stderr[-2000:]
