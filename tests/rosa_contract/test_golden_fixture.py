"""The golden fixture committed in the package is what generate writes today."""

import numpy as np
import pandas as pd
import pytest
import rosa_contract

from tests.rosa_contract.golden import build_golden_fixture


def test_the_golden_fixture_passes_full_validation():
    report = rosa_contract.validate(rosa_contract.golden_fixture_dir())
    assert report.ok, str(report)


def test_the_golden_fixture_is_small():
    files = [p for p in rosa_contract.golden_fixture_dir().rglob("*") if p.is_file()]
    assert sum(p.stat().st_size for p in files) < 8 * 2**20


@pytest.fixture(scope="module")
def regenerated(tmp_path_factory):
    return build_golden_fixture(tmp_path_factory.mktemp("golden") / "golden")


def relative_files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def test_regenerating_the_golden_fixture_matches_the_committed_copy(regenerated):
    """Compares contents, not bytes, since parquet files record library versions.
    On failure, rebuild it: .venv/bin/python tools/build_golden_fixture.py"""
    committed = rosa_contract.golden_fixture_dir()
    assert relative_files(regenerated) == relative_files(committed)

    old, new = rosa_contract.Dataset(committed), rosa_contract.Dataset(regenerated)
    assert new.manifest == old.manifest
    pd.testing.assert_frame_equal(new.metadata, old.metadata)
    for csv in sorted((committed / "splits").glob("*.csv")):
        pd.testing.assert_frame_equal(pd.read_csv(regenerated / "splits" / csv.name), pd.read_csv(csv))

    for name in old.tile_names:
        a, b = old.read_tile(name), new.read_tile(name)
        for field in ("imagery", "mask", "keypoints"):
            assert np.array_equal(getattr(a, field), getattr(b, field)), (name, field)
        pd.testing.assert_frame_equal(a.graph, b.graph)
        assert {k: sorted(v) for k, v in a.adjacency.items()} == {k: sorted(v) for k, v in b.adjacency.items()}
