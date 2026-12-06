"""Seam 2: what a consumer gets from the tile reader and the golden fixture."""

import json
import pickle

import numpy as np
import pytest
import rosa_contract

from tests.rosa_contract.test_validate import Payload


@pytest.fixture(scope="module")
def golden():
    return rosa_contract.Dataset(rosa_contract.golden_fixture_dir())


def test_the_golden_fixture_has_a_tile_in_every_split(golden):
    assert set(golden.metadata["split_set"]) == {"train", "val", "test"}
    assert len(golden.tile_names) == 4


def test_the_reader_returns_all_five_artifacts_as_the_manifest_describes(golden):
    manifest = golden.manifest
    size = manifest.tile_size
    dtypes = {a.folder: a.dtype for a in manifest.artifacts}

    for name in golden.tile_names:
        tile = golden.read_tile(name)
        assert tile.imagery.shape == (len(manifest.bands), size, size)
        assert tile.imagery.dtype == np.dtype(dtypes["imagery"])
        assert tile.mask.shape == tile.keypoints.shape == (size, size)
        assert tile.mask.dtype == np.dtype(dtypes["masks_raster"])
        assert tile.keypoints.dtype == np.dtype(dtypes["mask_keypoints"])
        assert set(np.unique(tile.mask)) == {0, 1}
        assert set(rosa_contract.GRAPH_COLUMNS) <= set(tile.graph.columns)
        assert not tile.graph.empty
        assert tile.adjacency and all(isinstance(v, list) for v in tile.adjacency.values())


def test_read_tile_reads_one_tile_by_name(golden):
    name = golden.tile_names[0]
    tile = rosa_contract.read_tile(rosa_contract.golden_fixture_dir(), name)
    assert tile.name == name
    assert np.array_equal(tile.imagery, golden.read_tile(name).imagery)


def test_the_reader_refuses_an_unknown_major_version(dataset):
    path = dataset / "manifest.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"contract_version": "2.0.0"}))
    with pytest.raises(rosa_contract.UnknownVersionError):
        rosa_contract.Dataset(dataset)


def test_the_reader_reads_a_1_0_dataset_that_states_no_licence(dataset):
    path = dataset / "manifest.json"
    manifest = json.loads(path.read_text())
    del manifest["licence"]
    path.write_text(json.dumps(manifest | {"contract_version": "1.0.0"}))

    assert rosa_contract.Dataset(dataset).manifest.licence is None
    assert rosa_contract.validate(dataset).ok


def test_the_golden_fixture_is_licensed_under_odbl(golden):
    assert golden.manifest.licence == "ODbL-1.0"


def test_the_reader_refuses_an_adjacency_pickle_with_a_disallowed_type(dataset):
    reader = rosa_contract.Dataset(dataset)
    name = reader.tile_names[0]
    adj = dataset / reader.read_tile(name).split / "mask_adj_graphs" / f"{name}.pkl"
    adj.write_bytes(pickle.dumps({(1.0, 2.0): [Payload(dataset / "ran")]}))

    with pytest.raises(rosa_contract.UnsafePickleError):
        reader.read_tile(name)
    assert not (dataset / "ran").exists()
