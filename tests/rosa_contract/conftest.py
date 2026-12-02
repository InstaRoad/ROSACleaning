import shutil

import pytest

from tests.sentinel2data.synthetic_zone import build_synthetic_zone
from tests.sentinel2data.test_generate import run_generate


@pytest.fixture(scope="session")
def generated(tmp_path_factory):
    """A dataset generated from the synthetic zone. Don't modify its files."""
    zone = build_synthetic_zone(tmp_path_factory.mktemp("zone"))
    return run_generate(zone, tmp_path_factory.mktemp("generated"))


@pytest.fixture
def dataset(generated, tmp_path):
    """A copy of the generated dataset that a test may mutate."""
    return shutil.copytree(generated, tmp_path / "dataset")
