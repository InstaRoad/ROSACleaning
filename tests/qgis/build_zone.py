"""Build the zone the QGIS tests open. Runs in the repo venv, because QGIS's
Python cannot import the packager:

    python -m tests.qgis.build_zone <out>

It writes the train zone folder, packaged with a small Overture layer, to
``<out>/packaged/<zone>``, and the zone packaged with the synthetic Overture
copies of its roads, after ``detect`` on both versions, to
``<out>/zones/<zone>``. The train zone is ``_Rural``, so both open on CDNGI.
"""

import shutil
import sys
from pathlib import Path

from tests.sentinel2data.synthetic_zone import (
    TRAIN_ZONE,
    build_synthetic_zone,
    write_overture_dense,
)
from tests.sentinel2data.test_build_zones import (
    OVERTURE_CUT,
    OVERTURE_INSIDE,
    OVERTURE_OUTSIDE,
    OVERTURE_TRACK,
    run_build,
    zone_dir,
)
from tests.sentinel2data.test_detect import run_detect
from tests.sentinel2data.test_generate import run_generate


def main(out: Path) -> None:
    synthetic = build_synthetic_zone(out / "synthetic")
    baseline = run_generate(synthetic, out / "baseline")
    overture = write_overture_dense(
        out / "overture.parquet",
        [
            ("residential", OVERTURE_INSIDE),
            ("primary", OVERTURE_CUT),
            ("primary", OVERTURE_OUTSIDE),
            ("track", OVERTURE_TRACK),
        ],
    )
    run_build(synthetic, baseline, out / "small_overture", "--overture", str(overture))
    shutil.copytree(zone_dir(out / "small_overture"), out / "packaged" / TRAIN_ZONE)
    run_build(synthetic, baseline, out / "plain")
    shutil.copytree(zone_dir(out / "plain"), out / "zones" / TRAIN_ZONE)
    run_detect(out / "zones")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
