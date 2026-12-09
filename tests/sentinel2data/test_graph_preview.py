"""The graph preview service on the same kept tile as the generator."""

from rosa_contract import load_adjacency

from sentinel2data.cleaning.review_service import Service
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE
from tests.sentinel2data.test_detect import gpkg
from tests.sentinel2data.test_review_service import ask


def test_graph_preview_reads_the_generator_window_and_saved_roads(packaged, baseline):
    zone = gpkg(packaged)
    service = Service()
    chip = ask(zone, "state", service)["state"]["chip"]
    preview = ask(zone, "graph_preview", service, chip_fid=chip["fid"])["graph"]

    tile = f"{TRAIN_ZONE}_r0_c0"
    assert preview["tile_id"] == tile
    assert preview["tile_size"] == 128
    expected = load_adjacency(baseline / "train" / "mask_adj_graphs" / f"{tile}.pkl")
    xmin, _, _, ymax = preview["extent"]
    pixels = [
        (round((node["x"] - xmin) / 10, 2), round((ymax - node["y"]) / 10, 2))
        for node in preview["nodes"]
    ]
    edges = {frozenset((pixels[a], pixels[b])) for a, b in preview["edges"]}
    assert set(pixels) == set(expected)
    assert edges == {
        frozenset((a, b)) for a, neighbours in expected.items() for b in neighbours
    }
