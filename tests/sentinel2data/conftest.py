import shutil

import pytest

from tests.sentinel2data.synthetic_zone import (
    TEST_ZONE,
    TRAIN_ZONE,
    VAL_ZONE,
    SyntheticZone,
    build_synthetic_zone,
)
from tests.sentinel2data.test_build_zones import run_build, zone_dir
from tests.sentinel2data.test_generate import run_generate


@pytest.fixture
def synthetic_zone(tmp_path) -> SyntheticZone:
    """A fresh synthetic zone (imagery split layout + roads parquet) per test."""
    return build_synthetic_zone(tmp_path / "zone")


@pytest.fixture(scope="module")
def shared_synthetic_zone(tmp_path_factory) -> SyntheticZone:
    """One synthetic zone shared by a module. Don't modify its files."""
    return build_synthetic_zone(tmp_path_factory.mktemp("zone"))


@pytest.fixture(scope="module")
def baseline(shared_synthetic_zone, tmp_path_factory):
    return run_generate(shared_synthetic_zone, tmp_path_factory.mktemp("baseline"))


@pytest.fixture(scope="module")
def packaged(shared_synthetic_zone, baseline, tmp_path_factory):
    """All zones packaged once. Don't modify its files."""
    out = tmp_path_factory.mktemp("packaged")
    run_build(shared_synthetic_zone, baseline, out)
    return out


@pytest.fixture
def zones(packaged, tmp_path):
    """A zones folder in the annotator layout holding only each zone owner
    copy's CDNGI version, ``<zone>/cdngi/`` (the zone GeoPackage and its
    reference roads), so the shared test zone appears once and each zone is
    one package."""
    out = tmp_path / "zones"
    for zone in (TRAIN_ZONE, VAL_ZONE, TEST_ZONE):
        shutil.copytree(zone_dir(packaged, zone) / "cdngi", zone_dir(out, zone) / "cdngi")
    return out


@pytest.fixture
def overture_version(packaged, tmp_path):
    """The train zone's Overture version, alone in a zones folder. Its raw
    labels are the synthetic Overture copies of the CDNGI roads."""
    out = tmp_path / "overture-zones"
    shutil.copytree(zone_dir(packaged) / "overture", zone_dir(out) / "overture")
    return out


@pytest.fixture
def tree(packaged, tmp_path):
    """The whole annotator layout holding only the CDNGI zone GeoPackages, so
    the shared test zone appears three times: under A, B and C."""
    out = tmp_path / "tree"
    for gpkg in packaged.rglob("cdngi/*.gpkg"):
        if gpkg.stem == gpkg.parent.parent.name:
            target = out / gpkg.parent.relative_to(packaged)
            target.mkdir(parents=True)
            shutil.copy(gpkg, target)
    return out
