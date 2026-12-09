"""The reference-to-label road class maps, for copying a reference road into a
zone version's labels."""

import pytest

from sentinel2data.cleaning.contract import (
    ADDED_ROAD_CLASSES,
    CDNGI_ROAD_CLASSIFICATION,
    CDNGI_TO_LABEL_CLASS,
    CDNGI_TO_LABEL_DEFAULT,
    OVERTURE_ROAD_CLASSIFICATION,
    OVERTURE_TO_LABEL_CLASS,
    OVERTURE_TO_LABEL_DEFAULT,
    flatten_classification,
    reference_label_class,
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


@pytest.mark.parametrize(
    ("cdngi_class", "label_class"),
    [
        ("National Freeway", "primary"),
        ("National Road", "primary"),
        ("Arterial Road", "primary"),
        ("Main Road", "primary"),
        ("Street", "residential"),
    ],
)
def test_a_cdngi_class_maps_to_its_label_class(cdngi_class, label_class):
    assert CDNGI_TO_LABEL_CLASS[cdngi_class] == label_class


def test_a_cdngi_class_not_in_the_map_becomes_unclassified():
    assert "Secondary Road" not in CDNGI_TO_LABEL_CLASS
    assert "Other Road" not in CDNGI_TO_LABEL_CLASS
    assert CDNGI_TO_LABEL_DEFAULT == "unclassified"


def test_every_mapped_cdngi_class_is_a_cdngi_class_and_an_overture_added_road_class():
    every_class = flatten_classification(CDNGI_ROAD_CLASSIFICATION, exclude_class=())
    cdngi_classes = set(every_class[0])
    assert set(CDNGI_TO_LABEL_CLASS) <= cdngi_classes
    targets = {*CDNGI_TO_LABEL_CLASS.values(), CDNGI_TO_LABEL_DEFAULT}
    assert targets <= set(ADDED_ROAD_CLASSES["overture"])


@pytest.mark.parametrize(
    ("label_base", "reference_class", "expected"),
    [
        ("cdngi", "primary", ("Main Road", "large", 8.0)),
        ("cdngi", "residential", ("Street", "small", 4.0)),
        ("cdngi", "tertiary", ("Other Road", "medium", 5.0)),
        ("cdngi", None, ("Other Road", "medium", 5.0)),
        ("overture", "Main Road", ("primary", "large", 8.0)),
        ("overture", "Street", ("residential", "small", 4.0)),
        ("overture", "Secondary Road", ("unclassified", "medium", 5.0)),
        ("overture", None, ("unclassified", "medium", 5.0)),
    ],
)
def test_reference_label_class_returns_class_scale_and_buffer(
    label_base, reference_class, expected
):
    assert reference_label_class(label_base, reference_class) == expected
