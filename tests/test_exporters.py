import datetime as dt
import json
import os
from pathlib import Path

import jsonschema
import pytest
import urllib3
from django.test import override_settings
from django_scopes import scopes_disabled

from pretalx import __version__ as pretalx_version
from pretalx.event.domain.plugins import disable_plugin
from pretalx.schedule.domain.release import freeze_schedule

from pretalx_exporter_schedule2 import __version__ as plugin_version
from pretalx_exporter_schedule2.models import Schedule2Settings

pytestmark = pytest.mark.django_db

SCHEMA_URL = "https://raw.githubusercontent.com/voc/schedule/schedule2/validator/json/schema2.json"
EXPORT_PATH = "/test/schedule/export/schedule2.json"
SCHEMA = json.loads((Path(__file__).parent / "schema2.json").read_text())
VALIDATOR = jsonschema.Draft6Validator(
    SCHEMA, format_checker=jsonschema.Draft6Validator.FORMAT_CHECKER
)


def validate_conference_field(data, field):
    subschema = {
        "$ref": f"#/definitions/Conference/properties/{field}",
        "definitions": SCHEMA["definitions"],
    }
    jsonschema.validate(
        data["schedule"]["conference"][field],
        subschema,
        cls=jsonschema.Draft6Validator,
        format_checker=jsonschema.Draft6Validator.FORMAT_CHECKER,
    )


@pytest.fixture
def released_event(event):
    with scopes_disabled():
        freeze_schedule(event.wip_schedule, "v1", notify_speakers=False)
    return event


@pytest.mark.skipif(
    not os.environ.get("CI"), reason="No need to bother with this outside of CI."
)
def test_schema2_is_up_to_date():
    """If this test fails:

    http -d https://raw.githubusercontent.com/voc/schedule/schedule2/validator/json/schema2.json >! tests/schema2.json
    """
    response = urllib3.PoolManager().request("GET", SCHEMA_URL)
    if response.status == 429:
        return
    assert response.status == 200
    assert (
        response.data.decode() == (Path(__file__).parent / "schema2.json").read_text()
    )


def test_export_rendered_when_plugin_active(client, released_event):
    response = client.get(EXPORT_PATH)

    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response.json() == {
        "$schema": "https://c3voc.de/schema/schedule2",
        "generator": {
            "name": "pretalx",
            "version": pretalx_version,
            "url": "http://testserver",
            "plugin": {"name": "pretalx-exporter-schedule2", "version": plugin_version},
        },
        "schedule": {
            "version": "v1",
            "conference": {
                "acronym": "test",
                "title": "Fancy testevent",
                "start": f"{released_event.date_from.isoformat()}T04:00:00+00:00",
                "end": f"{(released_event.date_to + dt.timedelta(days=1)).isoformat()}T04:00:00+00:00",
                "timeslot_duration": "PT5M",
                "time_zone_name": "UTC",
                "colors": {"primary": "#3aa57c"},
            },
        },
    }
    for field in (
        "acronym",
        "title",
        "start",
        "end",
        "timeslot_duration",
        "time_zone_name",
        "colors",
    ):
        validate_conference_field(response.json(), field)


def test_export_missing_when_plugin_inactive(client, released_event):
    with scopes_disabled():
        disable_plugin(released_event, "pretalx_exporter_schedule2")

    response = client.get(EXPORT_PATH)

    assert response.status_code == 404


def test_export_unreleased_schedule_versioned_wip(orga_client, event):
    response = orga_client.get(EXPORT_PATH)

    assert response.status_code == 200
    assert response.json()["schedule"]["version"] == "wip"


def test_export_unreleased_schedule_hidden_from_public(client, event):
    response = client.get(EXPORT_PATH)

    assert response.status_code == 404


def test_export_acronym_from_settings(client, released_event):
    with scopes_disabled():
        Schedule2Settings.objects.create(
            event=released_event, acronym="fancy-2026-summer"
        )

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["acronym"] == "fancy-2026-summer"
    validate_conference_field(response.json(), "acronym")


def test_export_title_in_default_locale_ignores_request_locale(client, released_event):
    with scopes_disabled():
        released_event.locales = ["en", "de"]
        released_event.name = {"en": "Fancy testevent", "de": "Schickes Testevent"}
        released_event.save()

    response = client.get(f"{EXPORT_PATH}?lang=de")

    assert response.json()["schedule"]["conference"]["title"] == "Fancy testevent"
    validate_conference_field(response.json(), "title")


@pytest.mark.parametrize("slug", ("abc", "my-event"))
def test_export_acronym_from_slug_can_fail_schema(client, released_event, slug):
    with scopes_disabled():
        released_event.slug = slug
        released_event.save()

    response = client.get(f"/{slug}/schedule/export/schedule2.json")

    assert response.json()["schedule"]["conference"]["acronym"] == slug
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field(response.json(), "acronym")


@pytest.mark.parametrize(
    ("text", "expected"),
    (
        (
            {"en": "Hello", "de-formal": "Hallo", "pt-br": ""},
            {"en": "Hello", "de": "Hallo"},
        ),
        ({"de-formal": "Sie", "de": "Du"}, {"de": "Du"}),
        (
            {"de-formal": "Sie", "de": "Du", "zh-hant": "繁", "zh-hans": "简"},
            {"de": "Du", "zh": "简"},
        ),
    ),
)
def test_export_description_as_localization_map(client, released_event, text, expected):
    with scopes_disabled():
        released_event.landing_page_text = text
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["description"] == expected
    validate_conference_field(response.json(), "description")


def test_export_description_omitted_when_empty(client, released_event):
    with scopes_disabled():
        released_event.landing_page_text = {"en": "", "de": ""}
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert "description" not in response.json()["schedule"]["conference"]


def test_export_start_end_are_day_boundaries_in_event_timezone(client, released_event):
    with scopes_disabled():
        released_event.timezone = "Europe/Berlin"
        released_event.date_from = dt.date(2026, 3, 28)
        released_event.date_to = dt.date(2026, 3, 29)
        released_event.save()

    response = client.get(EXPORT_PATH)

    conference = response.json()["schedule"]["conference"]
    assert conference["start"] == "2026-03-28T04:00:00+01:00"
    assert conference["end"] == "2026-03-30T04:00:00+02:00"
    assert conference["time_zone_name"] == "Europe/Berlin"
    validate_conference_field(response.json(), "start")
    validate_conference_field(response.json(), "end")
    validate_conference_field(response.json(), "time_zone_name")


@pytest.mark.parametrize("timezone", ("US/Pacific", "GMT", "Japan"))
def test_export_legacy_timezone_alias_fails_schema(client, released_event, timezone):
    with scopes_disabled():
        released_event.timezone = timezone
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["time_zone_name"] == timezone
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field(response.json(), "time_zone_name")


@pytest.mark.parametrize("value", ("00:05", "PT", "P", "pt5m", ""))
def test_timeslot_duration_pattern_is_enforced(value):
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field(
            {"schedule": {"conference": {"timeslot_duration": value}}},
            "timeslot_duration",
        )


@pytest.mark.parametrize("value", ("Foo/Barbaz-not-a-zone", "xxxUTC"))
def test_time_zone_name_pattern_is_unanchored(value):
    validate_conference_field(
        {"schedule": {"conference": {"time_zone_name": value}}}, "time_zone_name"
    )


def test_date_time_format_is_enforced():
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field(
            {"schedule": {"conference": {"start": "2026-03-28"}}}, "start"
        )


def test_export_logo_as_image_with_absolute_url(client, released_event):
    with scopes_disabled():
        released_event.logo = "test/img/logo_abc1234.png"
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["logo"] == {
        "type": "Image",
        "url": "http://testserver/media/test/img/logo_abc1234.png",
    }
    validate_conference_field(response.json(), "logo")


@override_settings(MEDIA_URL="https://cdn.example.org/m/")
def test_export_logo_keeps_absolute_media_url(client, released_event):
    with scopes_disabled():
        released_event.logo = "test/img/logo_abc1234.png"
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert (
        response.json()["schedule"]["conference"]["logo"]["url"]
        == "https://cdn.example.org/m/test/img/logo_abc1234.png"
    )
    validate_conference_field(response.json(), "logo")


def test_export_logo_omitted_without_logo(client, released_event):
    response = client.get(EXPORT_PATH)

    assert "logo" not in response.json()["schedule"]["conference"]


@pytest.mark.parametrize("value", ("/media/logo.png", "http://host/a b.png"))
def test_image_url_must_be_absolute_uri(value):
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field(
            {"schedule": {"conference": {"logo": {"url": value}}}}, "logo"
        )


def test_image_type_accepts_any_string():
    validate_conference_field(
        {"schedule": {"conference": {"logo": {"type": "Kitten", "url": "http://x/y"}}}},
        "logo",
    )


def test_export_colors_primary_from_event(client, released_event):
    with scopes_disabled():
        released_event.primary_color = "#ABCDEF"
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["colors"] == {"primary": "#ABCDEF"}
    validate_conference_field(response.json(), "colors")


@pytest.mark.parametrize("value", ("kitten", "", "#ggg", "rgb(0, 0, 0)"))
def test_color_format_is_not_enforced(value):
    validate_conference_field(
        {"schedule": {"conference": {"colors": {"primary": value}}}}, "colors"
    )
