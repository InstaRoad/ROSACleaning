"""The graph preview service on the same kept tile as the generator."""

import shutil
import sqlite3

from rosa_contract import load_adjacency
from shapely.affinity import translate

from sentinel2data.cleaning import gpkg_geometry
from sentinel2data.cleaning.review_service import Service
from tests.sentinel2data.synthetic_zone import TRAIN_ZONE
from tests.sentinel2data.test_detect import gpkg
from tests.sentinel2data.test_review_service import ask, handle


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


def test_graph_preview_refuses_a_kept_tile_footprint_off_the_source_grid(
    packaged, tmp_path
):
    source = gpkg(packaged)
    package = tmp_path / TRAIN_ZONE
    shutil.copytree(source.parent.parent, package)
    zone = package / "cdngi" / source.name
    chip = ask(zone, "state")["state"]["chip"]
    with sqlite3.connect(zone) as con:
        gpkg_geometry.register_rtree_functions(con)
        column = gpkg_geometry.column(con, "tiles")
        (blob,) = con.execute(
            f"SELECT {column} FROM tiles WHERE fid = ?", (chip["tile_fid"],)
        ).fetchone()
        shifted = translate(gpkg_geometry.decode(blob), xoff=0.25)
        con.execute(
            f"UPDATE tiles SET {column} = ? WHERE fid = ?",
            (gpkg_geometry.reencode(blob, shifted), chip["tile_fid"]),
        )

    answer = handle({"gpkg": str(zone), "op": "graph_preview", "chip_fid": chip["fid"]})

    assert answer["ok"] is False
    assert "footprint does not match the Sentinel-2 grid" in answer["error"]
