import json
import os
from pathlib import Path

import jsonschema
import pytest
import urllib3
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
            "conference": {"acronym": "test", "title": "Fancy testevent"},
        },
    }
    validate_conference_field(response.json(), "acronym")
    validate_conference_field(response.json(), "title")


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
