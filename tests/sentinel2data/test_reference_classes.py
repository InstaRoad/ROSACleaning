"""The Overture-to-label road class map, for copying an Overture reference
road into a CDNGI version's labels."""

import pytest

from sentinel2data.cleaning.contract import (
    ADDED_ROAD_CLASSES,
    OVERTURE_ROAD_CLASSIFICATION,
    OVERTURE_TO_LABEL_CLASS,
    OVERTURE_TO_LABEL_DEFAULT,
    flatten_classification,
)


@pytest.mark.parametrize(
    ("overture_class", "label_class"),
    [
        ("motorway", "Main Road"),
        ("trunk_link", "Main Road"),
        ("secondary", "Main Road"),
        ("residential", "Street"),
        ("living_street", "Street"),
    ],
)
def test_an_overture_class_maps_to_its_label_class(overture_class, label_class):
    assert OVERTURE_TO_LABEL_CLASS[overture_class] == label_class


def test_an_overture_class_not_in_the_map_becomes_other_road():
    assert "tertiary" not in OVERTURE_TO_LABEL_CLASS
    assert "unclassified" not in OVERTURE_TO_LABEL_CLASS
    assert OVERTURE_TO_LABEL_DEFAULT == "Other Road"


def test_every_mapped_class_is_an_overture_class_and_an_added_road_class():
    every_class = flatten_classification(OVERTURE_ROAD_CLASSIFICATION, exclude_class=())
    overture_classes = set(every_class[0])
    assert set(OVERTURE_TO_LABEL_CLASS) <= overture_classes
    targets = {*OVERTURE_TO_LABEL_CLASS.values(), OVERTURE_TO_LABEL_DEFAULT}
    assert targets <= set(ADDED_ROAD_CLASSES["cdngi"])
