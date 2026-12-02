import shutil

import pytest
import rosa_contract


@pytest.fixture
def dataset(tmp_path):
    """A copy of the golden fixture that a test may mutate."""
    return shutil.copytree(rosa_contract.golden_fixture_dir(), tmp_path / "dataset")
