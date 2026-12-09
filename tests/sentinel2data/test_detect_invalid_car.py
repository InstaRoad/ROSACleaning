"""End-to-end tests of the ``invalid_car_reference_road`` detector: ``detect``
on the packaged synthetic zone against a reference layer of mixed classes.

Most tests run on the CDNGI version, against an Overture layer. As in the
``reference`` detector tests, the layer holds a residential copy of every
train zone label shifted 5 m east and 5 m north, except the labels a test
gives other Overture classes. The two ``unnoded_crossing`` labels are ``Other
Road``, about 940 m each, crossing in the kept tile r0_c1. The tests at the
end run on the Overture version, against a CDNGI full layer.
"""

import json

import geopandas as gpd
import pandas as pd
import pytest
import yaml
from shapely import affinity

from tests.sentinel2data.synthetic_zone import (
    TRAIN_ZONE,
    write_cdngi_full,
    write_overture,
)
from tests.sentinel2data.test_build_zones import version_gpkg, zone_dir
from tests.sentinel2data.test_detect import (
    DEFAULT_CONFIG,
    gpkg,
    read_flags,
    read_flags_by_fid,
    read_runs,
    run_detect,
)
from tests.sentinel2data.test_detect_reference import cdngi_copies, label_copies

FLAG = "invalid_car_reference_road"


def copies(zone, case, overture_class):
    """An Overture copy of each label of ``case``, 5 m off, of ``overture_class``."""
    return [
        (overture_class, affinity.translate(g, 5.0, 5.0))
        for g in zone.cases[case].geometries
    ]


def write_config(tmp_path, overture=(), cdngi=(), label_classes=None, non_car_classes=None, **section):
    """The default config with only the reference-source detectors on, reading
    ``overture`` and ``cdngi`` as the full layers, the
    invalid_car_reference_road section updated with ``section``, the CDNGI
    ``label_classes`` and the Overture ``non_car_classes``."""
    config = yaml.safe_load(DEFAULT_CONFIG.read_text())
    for value in config.values():
        if isinstance(value, dict) and "enabled" in value:
            value["enabled"] = False
    config["reference"]["enabled"] = True
    config["reference"]["overture"]["path"] = str(write_overture(tmp_path / "overture.parquet", list(overture)))
    config["reference"]["cdngi"]["path"] = str(write_cdngi_full(tmp_path / "cdngi_full.parquet", list(cdngi)))
    config[FLAG].update(enabled=True, **section)
    if label_classes is not None:
        config[FLAG]["cdngi"]["label_classes"] = label_classes
    if non_car_classes is not None:
        config[FLAG]["overture"]["non_car_classes"] = non_car_classes
    path = tmp_path / "detectors.yaml"
    path.write_text(yaml.safe_dump(config))
    return str(path)


def detect(zones, tmp_path, roads, **section):
    """Run ``detect`` on the train zone's CDNGI version, reading ``roads`` as
    the Overture layer (see ``write_config``). Returns the flags."""
    run_detect(zones, "--zone", TRAIN_ZONE, "--detector-config", write_config(tmp_path, roads, **section))
    return read_flags(zones)


def crossing_on(zone, overture_class):
    """Overture roads where the crossing Other Roads lie on ``overture_class``."""
    return [
        *label_copies(zone, skip={"unnoded_crossing"}),
        *copies(zone, "unnoded_crossing", overture_class),
    ]


def raw_id_of(zones, line):
    """The raw_id of the raw label with the geometry of ``line``. The crossing
    roads touch and are the same length, so match the whole line."""
    raw = gpd.read_file(gpkg(zones), layer="raw_labels")
    (raw_id,) = raw.loc[raw.geometry.hausdorff_distance(line) < 1e-3, "raw_id"]
    return int(raw_id)


def crossing_ids(zones, zone):
    return sorted(
        raw_id_of(zones, g) for g in zone.cases["unnoded_crossing"].geometries
    )


def test_an_other_road_lying_only_on_a_track_gets_one_flag_naming_its_rows(
    zones, tmp_path, shared_synthetic_zone
):
    flags = detect(zones, tmp_path, crossing_on(shared_synthetic_zone, "track"))

    # The track counts as a match, so no missing_reference_road flag.
    assert flags["type"].tolist() == [FLAG]
    flag = flags.iloc[0]
    assert flag.geometry.geom_type == "Polygon"
    assert all(
        flag.geometry.covers(g)
        for g in shared_synthetic_zone.cases["unnoded_crossing"].geometries
    )
    ids = crossing_ids(zones, shared_synthetic_zone)
    assert flag["raw_ids"] == ",".join(map(str, ids))
    assert flag["flag_key"].startswith(f"{FLAG}:{FLAG}:")
    assert (flag["detector"], flag["source"], bool(flag["reviewed"])) == (
        FLAG,
        "reference",
        False,
    )


@pytest.mark.parametrize(
    "overture_class",
    ["track", "path", "footway", "bridleway", "cycleway", "steps", "pedestrian"],
)
def test_each_default_non_car_class_flags_an_other_road_on_it(
    overture_class, zones, tmp_path, shared_synthetic_zone
):
    roads = crossing_on(shared_synthetic_zone, overture_class)
    assert detect(zones, tmp_path, roads)["type"].tolist() == [FLAG]


@pytest.mark.parametrize("overture_class", ["residential", "service", "unknown"])
def test_an_other_road_on_a_car_class_gets_no_flag(
    overture_class, zones, tmp_path, shared_synthetic_zone
):
    # Service and unknown count as matches for missing_reference_road too.
    roads = crossing_on(shared_synthetic_zone, overture_class)
    assert detect(zones, tmp_path, roads).empty


def test_a_stretch_with_a_car_road_nearby_gets_no_flag(
    zones, tmp_path, shared_synthetic_zone
):
    # Both crossing roads lie on tracks, and the first on a residential road too.
    first, second = shared_synthetic_zone.cases["unnoded_crossing"].geometries
    roads = [
        *crossing_on(shared_synthetic_zone, "track"),
        ("residential", affinity.translate(first, 5.0, 5.0)),
    ]
    flags = detect(zones, tmp_path, roads)

    # Near the crossing, the second road lies within 15 m of the residential
    # road, which splits it into a flagged stretch on each side.
    assert flags["type"].tolist() == [FLAG, FLAG]
    assert set(flags["raw_ids"]) == {str(raw_id_of(zones, second))}


def test_a_label_class_switched_off_gets_no_flag_and_one_switched_on_does(
    zones, tmp_path, shared_synthetic_zone
):
    # The 720 m split_dead_end Street.
    roads = [
        *label_copies(shared_synthetic_zone, skip={"split_dead_end"}),
        *copies(shared_synthetic_zone, "split_dead_end", "track"),
    ]
    assert detect(zones, tmp_path, roads).empty

    defaults = yaml.safe_load(DEFAULT_CONFIG.read_text())[FLAG]["cdngi"]["label_classes"]
    flags = detect(zones, tmp_path, roads, label_classes={**defaults, "Street": True})
    assert flags["type"].tolist() == [FLAG]


def test_a_non_car_class_switched_off_counts_as_a_car_road(
    zones, tmp_path, shared_synthetic_zone
):
    defaults = yaml.safe_load(DEFAULT_CONFIG.read_text())[FLAG]["overture"]["non_car_classes"]
    roads = crossing_on(shared_synthetic_zone, "track")
    flags = detect(zones, tmp_path, roads, non_car_classes={**defaults, "track": False})
    assert flags.empty


def test_a_stretch_shorter_than_the_minimum_gets_no_flag(
    zones, tmp_path, shared_synthetic_zone
):
    roads = crossing_on(shared_synthetic_zone, "track")
    assert detect(zones, tmp_path, roads, min_length_m=5000.0).empty


def test_the_run_records_the_label_and_non_car_classes(
    zones, tmp_path, shared_synthetic_zone
):
    detect(
        zones,
        tmp_path,
        crossing_on(shared_synthetic_zone, "track"),
        label_classes={"Other Road": True, "Street": False},
        non_car_classes={"track": True, "path": False},
    )
    (config,) = [json.loads(c) for c in read_runs(zones)["config"]]
    assert config[FLAG]["cdngi"]["label_classes"] == {"Other Road": True, "Street": False}
    assert config[FLAG]["overture"]["non_car_classes"] == {"track": True, "path": False}


@pytest.mark.parametrize("source", ["overture", "cdngi"])
def test_each_full_layer_is_needed_when_only_this_detector_is_on(zones, tmp_path, source):
    config = yaml.safe_load(DEFAULT_CONFIG.read_text())
    config["reference"]["enabled"] = False
    config["reference"][source]["path"] = str(tmp_path / "nowhere.parquet")
    config[FLAG]["enabled"] = True
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump(config))
    result = run_detect(zones, "--detector-config", str(path), expect_ok=False)
    text = "".join(c for c in result.output if c.isalnum() or c in "._")
    assert result.exit_code != 0 and f"reference.{source}.path" in text


def test_rerunning_with_the_same_config_leaves_the_flags_unchanged(
    zones, tmp_path, shared_synthetic_zone
):
    roads = crossing_on(shared_synthetic_zone, "track")
    detect(zones, tmp_path, roads)
    first = read_flags_by_fid(zones)
    assert first["type"].tolist() == [FLAG]
    detect(zones, tmp_path, roads)
    pd.testing.assert_frame_equal(read_flags_by_fid(zones), first)


# --- the Overture version, with CDNGI as its reference ---


def detect_on_overture(zones, tmp_path, roads):
    run_detect(zones, "--detector-config", write_config(tmp_path, cdngi=roads))
    return gpd.read_file(version_gpkg(zone_dir(zones), "overture"), layer="flags")


def cdngi_crossing_on(zone, cdngi_class):
    """CDNGI roads where the crossing labels, unclassified in the Overture
    version, lie on ``cdngi_class``."""
    return [
        *cdngi_copies(zone, skip={"unnoded_crossing"}),
        *[(cdngi_class, g) for _, g in copies(zone, "unnoded_crossing", None)],
    ]


@pytest.mark.parametrize("cdngi_class", ["Footpath", "Track", "Slipway"])
def test_on_the_overture_version_an_unclassified_road_on_a_cdngi_non_car_class_gets_a_flag(
    overture_version, tmp_path, shared_synthetic_zone, cdngi_class
):
    flags = detect_on_overture(overture_version, tmp_path, cdngi_crossing_on(shared_synthetic_zone, cdngi_class))

    assert flags["type"].tolist() == [FLAG]
    assert (flags["detector"].iloc[0], flags["source"].iloc[0]) == (FLAG, "reference")
    assert all(flags.geometry.iloc[0].covers(g) for g in shared_synthetic_zone.cases["unnoded_crossing"].geometries)


def test_on_the_overture_version_an_unclassified_road_on_a_cdngi_car_class_gets_no_flag(
    overture_version, tmp_path, shared_synthetic_zone
):
    roads = cdngi_crossing_on(shared_synthetic_zone, "Other Road")
    assert detect_on_overture(overture_version, tmp_path, roads).empty
