"""Build the zone the QGIS tests open. Runs in the repo venv, because QGIS's
Python cannot import the packager:

    python -m tests.qgis.build_zone <out>

It writes the train zone folder packaged with Overture roads to
``<out>/packaged/<zone>``, and one packaged without them, after ``detect``, to
``<out>/zones/<zone>``. Each is the zone its venv tests used before these
tests moved into QGIS.
"""

import shutil
import sys
from pathlib import Path

from tests.sentinel2data.synthetic_zone import (
    TRAIN_ZONE,
    build_synthetic_zone,
    write_overture,
)
from tests.sentinel2data.test_build_zones import (
    OVERTURE_CUT,
    OVERTURE_INSIDE,
    OVERTURE_OUTSIDE,
    run_build,
    zone_dir,
)
from tests.sentinel2data.test_detect import run_detect
from tests.sentinel2data.test_generate import run_generate


def main(out: Path) -> None:
    synthetic = build_synthetic_zone(out / "synthetic")
    baseline = run_generate(synthetic, out / "baseline")
    overture = write_overture(
        out / "overture.parquet",
        [
            ("residential", OVERTURE_INSIDE),
            ("primary", OVERTURE_CUT),
            ("track", OVERTURE_OUTSIDE),
        ],
    )
    run_build(synthetic, baseline, out / "with_overture", "--overture", str(overture))
    shutil.copytree(zone_dir(out / "with_overture"), out / "packaged" / TRAIN_ZONE)
    run_build(synthetic, baseline, out / "plain")
    shutil.copytree(zone_dir(out / "plain"), out / "zones" / TRAIN_ZONE)
    run_detect(out / "zones")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
