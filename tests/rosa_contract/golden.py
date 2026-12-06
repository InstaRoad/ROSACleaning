"""Build the golden fixture: the dataset ``generate`` writes for the synthetic zone.

``tools/build_golden_fixture.py`` writes it into the ``rosa_contract`` package.
``test_golden_fixture.py`` rebuilds it and fails if it differs from the copy
committed there.
"""

import shutil
import tempfile
from pathlib import Path

from rosa_contract import LICENCE_FILES, MANIFEST_NAME

from tests.sentinel2data.synthetic_zone import build_synthetic_zone
from tests.sentinel2data.test_generate import run_generate

# The parts of a generated dataset the contract covers. The tile-status
# tables and the generation report are left out.
CONTRACT_PARTS = (MANIFEST_NAME, *LICENCE_FILES, "metadata.parquet", "splits", "train", "val", "test")


def build_golden_fixture(out_dir: Path) -> Path:
    """Generate the synthetic zone's dataset and copy its contract parts to ``out_dir``."""
    out_dir = Path(out_dir)
    with tempfile.TemporaryDirectory() as tmp:
        zone = build_synthetic_zone(Path(tmp) / "zone")
        generated = run_generate(zone, Path(tmp) / "dataset")
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)
        for part in CONTRACT_PARTS:
            src = generated / part
            if src.is_dir():
                shutil.copytree(src, out_dir / part)
            else:
                shutil.copy2(src, out_dir / part)
    return out_dir
