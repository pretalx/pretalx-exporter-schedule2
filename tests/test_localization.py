import pytest
from i18nfield.strings import LazyI18nString

from pretalx_exporter_schedule2.localization import localization_map


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        (None, None),
        ("", None),
        ("plain", "plain"),
        ({}, None),
        ({"en": ""}, None),
        (LazyI18nString(None), None),
        (LazyI18nString("plain"), "plain"),
        (
            LazyI18nString({"EN-us": "Hi", "en": "", "de-formal": "Hallo"}),
            {"en": "Hi", "de": "Hallo"},
        ),
        ({"hsb": "Witaj", "de": "Hallo"}, {"de": "Hallo"}),
        ({"hsb": "Witaj"}, None),
    ),
)
def test_localization_map(value, expected):
    assert localization_map(value) == expected
