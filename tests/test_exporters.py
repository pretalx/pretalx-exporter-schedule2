import datetime as dt
import json
import os
import uuid
from itertools import pairwise
from pathlib import Path

import jsonschema
import pytest
import urllib3
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import make_aware
from django.utils.translation import get_language, gettext, override
from django_scopes import scopes_disabled
from referencing import Registry
from referencing.exceptions import Unresolvable

from pretalx import __version__ as pretalx_version
from pretalx.common.models.settings import GlobalSettings
from pretalx.event.domain.plugins import disable_plugin
from pretalx.event.models import Event
from pretalx.person.domain.profile import create_speaker_profile
from pretalx.person.models import ProfilePicture, User, UserApiToken
from pretalx.person.models.auth_token import ENDPOINTS
from pretalx.schedule.domain.release import freeze_schedule
from pretalx.schedule.domain.slot import create_slot, move_slot
from pretalx.schedule.models import Room
from pretalx.submission.domain.submission import (
    add_speaker,
    reorder_speakers,
    update_talk_slots,
)
from pretalx.submission.enums import QuestionTarget, QuestionVariant, SubmissionStates
from pretalx.submission.models import (
    Answer,
    Question,
    Resource,
    Submission,
    SubmissionType,
    Track,
)

from pretalx_exporter_schedule2 import __version__ as plugin_version
from pretalx_exporter_schedule2 import exporters
from pretalx_exporter_schedule2.exporters import schedule_state
from pretalx_exporter_schedule2.models import Schedule2Settings

pytestmark = pytest.mark.django_db

SCHEMA_URL = (
    "https://raw.githubusercontent.com/voc/schedule/master/validator/json/schema2.json"
)
EXPORT_PATH = "/test/schedule/export/schedule2.json"
SCHEMA = json.loads((Path(__file__).parent / "schema2.json").read_text())


def no_retrieve(uri):
    # Skip fetching GeoJSON schema
    raise LookupError(f"Refusing to fetch {uri}")


REGISTRY = Registry(retrieve=no_retrieve)
VALIDATOR = jsonschema.Draft7Validator(
    SCHEMA, registry=REGISTRY, format_checker=jsonschema.Draft7Validator.FORMAT_CHECKER
)


def validate_conference_field(data, field):
    subschema = {
        "$ref": f"#/definitions/Conference/properties/{field}",
        "definitions": SCHEMA["definitions"],
    }
    jsonschema.validate(
        data["schedule"]["conference"][field],
        subschema,
        cls=jsonschema.Draft7Validator,
        registry=REGISTRY,
        format_checker=jsonschema.Draft7Validator.FORMAT_CHECKER,
    )


def validate_definition(value, pointer):
    jsonschema.validate(
        value,
        {"$ref": f"#/definitions/{pointer}", "definitions": SCHEMA["definitions"]},
        cls=jsonschema.Draft7Validator,
        registry=REGISTRY,
        format_checker=jsonschema.Draft7Validator.FORMAT_CHECKER,
    )


def validate_event_fields(event):
    for field, value in event.items():
        validate_definition(value, f"Event/properties/{field}")


def validate_schedule_field(data, field):
    subschema = {
        "$ref": f"#/definitions/Schedule/properties/{field}",
        "definitions": SCHEMA["definitions"],
    }
    jsonschema.validate(
        data["schedule"][field],
        subschema,
        cls=jsonschema.Draft7Validator,
        registry=REGISTRY,
        format_checker=jsonschema.Draft7Validator.FORMAT_CHECKER,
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

    http -d https://raw.githubusercontent.com/voc/schedule/master/validator/json/schema2.json >! tests/schema2.json
    """
    response = urllib3.PoolManager().request("GET", SCHEMA_URL)
    if response.status == 429:
        return
    assert response.status == 200
    assert (
        response.data.decode() == (Path(__file__).parent / "schema2.json").read_text()
    )


def test_schema_version_matches_vendored_schema():
    assert SCHEMA["version"] == exporters.SCHEMA_VERSION


def test_export_rendered_when_plugin_active(client, released_event):
    response = client.get(EXPORT_PATH)

    assert response.status_code == 200
    assert response["Content-Type"] == "application/json"
    assert response.json() == {
        "$schema": "https://c3voc.de/schema/schedule2",
        "generator": {
            "name": "pretalx",
            "version": pretalx_version,
            "url": "https://github.com/pretalx/pretalx",
            "schema_version": exporters.SCHEMA_VERSION,
            "plugin": {
                "name": "pretalx-exporter-schedule2",
                "version": plugin_version,
                "url": "https://github.com/pretalx/pretalx-exporter-schedule2",
            },
        },
        "schedule": {
            "version": "v1",
            "state": "PUBLISHED",
            "baseUrl": "http://testserver/test/schedule/",
            "conference": {
                "acronym": "test",
                "title": "Fancy testevent",
                "start": f"{released_event.date_from.isoformat()}T00:00:00+00:00",
                "end": f"{(released_event.date_to + dt.timedelta(days=1)).isoformat()}T00:00:00+00:00",
                "timeZone": {"name": "UTC"},
                "colors": {"primary": "#3aa57c"},
                "url": "http://testserver/test/",
                "languages": ["en"],
                "organizer": {"name": "superorganiser", "title": "Super Organiser"},
                "defaults": {"theme": "light", "language": "en"},
                "days": [
                    {
                        "index": index + 1,
                        "date": (
                            released_event.date_from + dt.timedelta(days=index)
                        ).isoformat(),
                        "start": f"{(released_event.date_from + dt.timedelta(days=index)).isoformat()}T04:00:00+00:00",
                        "end": f"{(released_event.date_from + dt.timedelta(days=index + 1)).isoformat()}T04:00:00+00:00",
                    }
                    for index in range(4)
                ],
            },
            "events": [],
            "persons": [],
        },
    }
    for field in (
        "acronym",
        "title",
        "start",
        "end",
        "timeZone",
        "colors",
        "url",
        "languages",
        "organizer",
        "defaults",
        "days",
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


def set_slug(event, slug):
    with scopes_disabled():
        event.slug = slug
        event.save()


def exporter_identifiers(exporters):
    return {exporter.identifier for exporter in exporters}


@pytest.mark.parametrize("slug", ("ab", "my-event"))
def test_export_refused_when_slug_fails_pattern_without_acronym(
    client, released_event, slug
):
    set_slug(released_event, slug)

    response = client.get(f"/{slug}/schedule/export/schedule2.json")
    schedule_page = client.get(f"/{slug}/schedule/", HTTP_ACCEPT="text/html")

    assert response.status_code == 404
    assert schedule_page.status_code == 200
    listed = exporter_identifiers(schedule_page.context["exporters"])
    assert "schedule.json" in listed
    assert "schedule2.json" not in listed


def test_export_refused_for_organiser_when_slug_fails_pattern(
    orga_client, released_event
):
    set_slug(released_event, "my-event")

    response = orga_client.get("/my-event/schedule/export/schedule2.json")
    exports_page = orga_client.get("/orga/event/my-event/exports/more/")

    assert response.status_code == 404
    assert exports_page.status_code == 200
    assert "schedule2.json" not in exporter_identifiers(
        exports_page.context["available_exporters"]
    )
    assert "schedule2.json" in exporter_identifiers(
        exports_page.context["unavailable_exporters"]
    )


def test_export_refused_in_api_when_slug_fails_pattern(
    client, orga_user, released_event
):
    set_slug(released_event, "my-event")
    with scopes_disabled():
        token = UserApiToken.objects.create(
            user=orga_user,
            name="Test token",
            endpoints=dict.fromkeys(ENDPOINTS, ["list", "retrieve", "actions"]),
        )
        token.limit_events.add(released_event)
    headers = {"Authorization": f"Token {token.token}"}
    url = released_event.api_urls.schedules + "latest/exporters/{}/"

    refused = client.get(url.format("schedule2.json"), headers=headers)
    other = client.get(url.format("schedule.json"), headers=headers)

    assert refused.status_code == 404
    assert other.status_code == 200


def test_export_uses_acronym_when_slug_fails_pattern(client, released_event):
    set_slug(released_event, "my-event")
    with scopes_disabled():
        Schedule2Settings.objects.create(event=released_event, acronym="myevent")

    response = client.get("/my-event/schedule/export/schedule2.json")
    schedule_page = client.get("/my-event/schedule/", HTTP_ACCEPT="text/html")

    assert response.status_code == 200
    assert response.json()["schedule"]["conference"]["acronym"] == "myevent"
    validate_conference_field(response.json(), "acronym")
    assert "schedule2.json" in exporter_identifiers(schedule_page.context["exporters"])


def test_export_refused_when_stored_acronym_is_invalid(client, released_event):
    set_slug(released_event, "my-event")
    with scopes_disabled():
        Schedule2Settings.objects.create(event=released_event, acronym="My Event")

    response = client.get("/my-event/schedule/export/schedule2.json")

    assert response.status_code == 404


def test_export_falls_back_to_slug_when_stored_acronym_is_invalid(
    client, released_event
):
    with scopes_disabled():
        Schedule2Settings.objects.create(event=released_event, acronym="My Event")

    response = client.get(EXPORT_PATH)

    assert response.status_code == 200
    assert response.json()["schedule"]["conference"]["acronym"] == "test"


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


@pytest.mark.parametrize(
    ("date_from", "date_to", "start", "end"),
    (
        (
            dt.date(2026, 3, 28),
            dt.date(2026, 3, 29),
            "2026-03-28T00:00:00+01:00",
            "2026-03-30T00:00:00+02:00",
        ),
        (
            dt.date(2026, 10, 24),
            dt.date(2026, 10, 25),
            "2026-10-24T00:00:00+02:00",
            "2026-10-26T00:00:00+01:00",
        ),
    ),
)
def test_export_start_end_are_midnights_in_event_timezone_across_dst(
    client, released_event, date_from, date_to, start, end
):
    with scopes_disabled():
        released_event.timezone = "Europe/Berlin"
        released_event.date_from = date_from
        released_event.date_to = date_to
        released_event.save()

    response = client.get(EXPORT_PATH)

    conference = response.json()["schedule"]["conference"]
    assert conference["start"] == start
    assert conference["end"] == end
    assert conference["timeZone"] == {"name": "Europe/Berlin"}
    validate_conference_field(response.json(), "start")
    validate_conference_field(response.json(), "end")
    validate_conference_field(response.json(), "timeZone")


@pytest.mark.parametrize("timezone", ("US/Pacific", "GMT", "Japan"))
def test_export_legacy_timezone_alias_fails_schema(client, released_event, timezone):
    with scopes_disabled():
        released_event.timezone = timezone
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["timeZone"] == {"name": timezone}
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field(response.json(), "timeZone")


@pytest.mark.parametrize("value", ("Foo/Barbaz-not-a-zone", "xxxUTC"))
def test_time_zone_name_pattern_is_unanchored(value):
    validate_conference_field(
        {"schedule": {"conference": {"timeZone": {"name": value}}}}, "timeZone"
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


def test_export_url_uses_custom_domain(client, released_event):
    with scopes_disabled():
        released_event.custom_domain = "https://talks.example.org"
        released_event.save()

    response = client.get(EXPORT_PATH, HTTP_HOST="talks.example.org")

    assert (
        response.json()["schedule"]["conference"]["url"]
        == "https://talks.example.org/test/"
    )
    validate_conference_field(response.json(), "url")


@pytest.mark.parametrize(
    ("content_locales", "expected"),
    (
        (["de"], ["de"]),
        (["de", "en"], ["de", "en"]),
        (["en", "de"], ["en", "de"]),
        (["pt-br", "pt-pt", "en"], ["pt", "en"]),
        (["en", "pt-pt", "de-formal", "pt-br", "zh-hant"], ["en", "pt", "de", "zh"]),
        (["hsb", "de"], ["de"]),
    ),
)
def test_export_languages_from_content_locales(
    client, released_event, content_locales, expected
):
    with scopes_disabled():
        released_event.content_locales = content_locales
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["languages"] == expected
    validate_conference_field(response.json(), "languages")


@pytest.mark.parametrize("content_locales", ([], ["hsb", "ast"]))
def test_export_languages_omitted_without_content_locales(
    client, released_event, content_locales
):
    with scopes_disabled():
        released_event.content_locales = content_locales
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert "languages" not in response.json()["schedule"]["conference"]


@pytest.mark.parametrize(
    ("locale", "expected"),
    (("de", "de"), ("de-formal", "de"), ("pt-br", "pt"), ("en", "en")),
)
def test_export_defaults_language_from_event_locale(
    client, released_event, locale, expected
):
    with scopes_disabled():
        released_event.locale = locale
        released_event.locales = [locale]
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["defaults"] == {
        "theme": "light",
        "language": expected,
    }
    validate_conference_field(response.json(), "defaults")


def test_export_defaults_omit_unrepresentable_language(client, released_event):
    with scopes_disabled():
        released_event.locale = "hsb"
        released_event.locales = ["hsb"]
        released_event.save()

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["defaults"] == {"theme": "light"}
    validate_conference_field(response.json(), "defaults")


@pytest.mark.parametrize("value", ("/test/", "testserver/test/"))
def test_conference_url_must_be_absolute_uri(value):
    with pytest.raises(jsonschema.ValidationError):
        validate_conference_field({"schedule": {"conference": {"url": value}}}, "url")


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


@pytest.mark.parametrize("keywords", ("", " , ,, "))
def test_export_keywords_omitted_without_keywords(client, released_event, keywords):
    with scopes_disabled():
        Schedule2Settings.objects.create(event=released_event, keywords=keywords)

    response = client.get(EXPORT_PATH)

    assert "keywords" not in response.json()["schedule"]["conference"]


def test_export_keywords_split_on_commas(client, released_event):
    with scopes_disabled():
        Schedule2Settings.objects.create(event=released_event, keywords="a, b,,c ")

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["keywords"] == ["a", "b", "c"]
    validate_conference_field(response.json(), "keywords")


def test_export_days_single_day_event(client, released_event):
    with scopes_disabled():
        released_event.date_from = dt.date(2026, 7, 1)
        released_event.date_to = dt.date(2026, 7, 1)
        released_event.save()

    response = client.get(EXPORT_PATH)

    conference = response.json()["schedule"]["conference"]
    assert conference["days"] == [
        {
            "index": 1,
            "date": "2026-07-01",
            "start": "2026-07-01T04:00:00+00:00",
            "end": "2026-07-02T04:00:00+00:00",
        }
    ]
    assert conference["start"] == "2026-07-01T00:00:00+00:00"
    assert conference["end"] == "2026-07-02T00:00:00+00:00"
    validate_conference_field(response.json(), "days")


@pytest.mark.parametrize(
    ("date_from", "date_to", "offsets"),
    (
        (
            dt.date(2026, 3, 27),
            dt.date(2026, 3, 30),
            ("+01:00", "+01:00", "+02:00", "+02:00", "+02:00"),
        ),
        (dt.date(2026, 10, 24), dt.date(2026, 10, 25), ("+02:00", "+01:00", "+01:00")),
    ),
)
def test_export_days_cover_every_date_across_dst(
    client, released_event, date_from, date_to, offsets
):
    with scopes_disabled():
        released_event.timezone = "Europe/Berlin"
        released_event.date_from = date_from
        released_event.date_to = date_to
        released_event.save()

    response = client.get(EXPORT_PATH)

    conference = response.json()["schedule"]["conference"]
    days = conference["days"]
    dates = [date_from + dt.timedelta(days=i) for i in range(len(offsets))]
    assert days == [
        {
            "index": index,
            "date": date.isoformat(),
            "start": f"{date.isoformat()}T04:00:00{offsets[index - 1]}",
            "end": f"{(date + dt.timedelta(days=1)).isoformat()}T04:00:00{offsets[index]}",
        }
        for index, date in enumerate(dates[:-1], start=1)
    ]
    assert all(day["end"] == next_day["start"] for day, next_day in pairwise(days))
    assert conference["start"] == f"{date_from.isoformat()}T00:00:00{offsets[0]}"
    assert (
        conference["end"]
        == f"{(date_to + dt.timedelta(days=1)).isoformat()}T00:00:00{offsets[-1]}"
    )
    validate_conference_field(response.json(), "days")


def test_export_released_without_sessions_passes_full_schema(client, released_event):
    response = client.get(EXPORT_PATH)

    assert list(VALIDATOR.iter_errors(response.json())) == []


def test_export_wip_without_sessions_passes_full_schema(orga_client, event):
    response = orga_client.get(EXPORT_PATH)

    assert list(VALIDATOR.iter_errors(response.json())) == []


def test_schema_does_not_fetch_remote_refs():
    with pytest.raises(Unresolvable):
        validate_conference_field(
            {
                "schedule": {
                    "conference": {
                        "location": {"name": "x", "geolocation": {"type": "Point"}}
                    }
                }
            },
            "location",
        )


def schedule_session(
    event, track, *, room=None, start_hour=10, state=SubmissionStates.CONFIRMED
):
    room = room or event.rooms.first() or Room.objects.create(event=event, name="Hall")
    submission = Submission.objects.create(
        event=event,
        title=f"Session {start_hour}",
        submission_type=event.cfp.default_type,
        state=state,
        track=track,
    )
    update_talk_slots(submission)
    start = make_aware(
        dt.datetime.combine(event.date_from, dt.time(hour=start_hour)), event.tz
    )
    move_slot(
        submission.slots.get(schedule=event.wip_schedule),
        start,
        room=room,
        end=start + dt.timedelta(minutes=30),
    )
    return submission


def release(event, version="v2"):
    freeze_schedule(event.wip_schedule, version, notify_speakers=False)


def test_export_tracks_only_scheduled_tracks_ordered_by_position(client, event):
    with scopes_disabled():
        late = Track.objects.create(
            event=event, name="Late", color="#00ff00", position=2
        )
        early = Track.objects.create(
            event=event, name="Early", color="#abc", position=1
        )
        unpositioned = Track.objects.create(event=event, name="Loose", color="#000000")
        Track.objects.create(event=event, name="Unused", color="#ff0000", position=0)
        secret = Track.objects.create(
            event=event,
            name="Secret",
            color="#ff00ff",
            position=0,
            requires_access_code=True,
        )
        Submission.objects.create(
            event=event,
            title="Unscheduled",
            submission_type=event.cfp.default_type,
            state=SubmissionStates.CONFIRMED,
            track=secret,
        )
        schedule_session(event, unpositioned, start_hour=9)
        schedule_session(event, late, start_hour=10)
        schedule_session(event, early, start_hour=11)
        schedule_session(event, early, start_hour=12)
        release(event)

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["tracks"] == [
        {
            "name": "Early",
            "slug": f"track-{early.pk}",
            "colors": {"light": "#abc", "dark": "#abc"},
        },
        {
            "name": "Late",
            "slug": f"track-{late.pk}",
            "colors": {"light": "#00ff00", "dark": "#00ff00"},
        },
        {
            "name": "Loose",
            "slug": f"track-{unpositioned.pk}",
            "colors": {"light": "#000000", "dark": "#000000"},
        },
    ]
    validate_conference_field(response.json(), "tracks")


def test_export_tracks_ignore_unreleased_and_hidden_sessions(client, event):
    with scopes_disabled():
        released = Track.objects.create(event=event, name="Released", color="#000")
        later = Track.objects.create(event=event, name="Later", color="#000")
        unconfirmed = Track.objects.create(
            event=event, name="Unconfirmed", color="#000"
        )
        schedule_session(event, released)
        schedule_session(
            event, unconfirmed, start_hour=11, state=SubmissionStates.ACCEPTED
        )
        release(event)
        schedule_session(event, later, start_hour=12)

    response = client.get(EXPORT_PATH)

    assert [
        track["name"] for track in response.json()["schedule"]["conference"]["tracks"]
    ] == ["Released"]


def test_export_tracks_omitted_without_tracks(client, event):
    with scopes_disabled():
        schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH)

    assert "tracks" not in response.json()["schedule"]["conference"]


def test_export_tracks_omitted_when_tracks_disabled(client, event):
    with scopes_disabled():
        schedule_session(
            event, Track.objects.create(event=event, name="Track", color="#000")
        )
        event.feature_flags["use_tracks"] = False
        event.save()
        release(event)

    response = client.get(EXPORT_PATH)

    assert "tracks" not in response.json()["schedule"]["conference"]


def test_export_tracks_omit_empty_color(client, event):
    with scopes_disabled():
        track = Track.objects.create(event=event, name="Plain", color="")
        schedule_session(event, track)
        release(event)

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["tracks"] == [
        {"name": "Plain", "slug": f"track-{track.pk}"}
    ]
    validate_conference_field(response.json(), "tracks")


def test_export_tracks_name_in_default_locale(client, event):
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.save()
        track = Track.objects.create(
            event=event, name={"en": "Security", "de": "Sicherheit"}, color="#000"
        )
        schedule_session(event, track)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    assert response.json()["schedule"]["conference"]["tracks"] == [
        {
            "name": "Sicherheit",
            "slug": f"track-{track.pk}",
            "colors": {"light": "#000", "dark": "#000"},
        }
    ]


def test_export_track_slug_from_pk_survives_rename(client, event):
    with scopes_disabled():
        track = Track.objects.create(event=event, name="安全", color="#000")
        schedule_session(event, track)
        release(event)

    response = client.get(EXPORT_PATH)
    (before,) = response.json()["schedule"]["conference"]["tracks"]
    validate_conference_field(response.json(), "tracks")

    with scopes_disabled():
        track.name = "Security & Privacy"
        track.save()

    response = client.get(EXPORT_PATH)
    (after,) = response.json()["schedule"]["conference"]["tracks"]

    assert before == {
        "name": "安全",
        "slug": f"track-{track.pk}",
        "colors": {"light": "#000", "dark": "#000"},
    }
    assert after["name"] == "Security & Privacy"
    assert after["slug"] == before["slug"]
    validate_conference_field(response.json(), "tracks")


def schedule_break(event, room, *, start_hour=13, description=None):
    start = make_aware(
        dt.datetime.combine(event.date_from, dt.time(hour=start_hour)), event.tz
    )
    create_slot(
        schedule=event.wip_schedule, room=room, start=start, description=description
    )


def test_export_rooms_only_used_rooms_ordered_by_position(client, event):
    with scopes_disabled():
        late = Room.objects.create(event=event, name="Late", position=2)
        early = Room.objects.create(event=event, name="Early", position=1)
        loose = Room.objects.create(event=event, name="Loose")
        break_room = Room.objects.create(event=event, name="Foyer", position=3)
        Room.objects.create(event=event, name="Unused", position=0)
        Room.objects.create(event=event, name="Hidden", position=0, hidden=True)
        schedule_session(event, None, room=loose, start_hour=9)
        schedule_session(event, None, room=late, start_hour=10)
        schedule_session(event, None, room=early, start_hour=11)
        schedule_session(event, None, room=early, start_hour=12)
        schedule_break(event, break_room)
        release(event)

    response = client.get(EXPORT_PATH)

    rooms = response.json()["schedule"]["conference"]["rooms"]
    assert [(room["name"], room["slug"]) for room in rooms] == [
        ("Early", f"room-{early.pk}"),
        ("Late", f"room-{late.pk}"),
        ("Foyer", f"room-{break_room.pk}"),
        ("Loose", f"room-{loose.pk}"),
    ]
    validate_conference_field(response.json(), "rooms")


def test_export_rooms_ignore_unreleased_and_hidden_sessions(client, event):
    with scopes_disabled():
        released = Room.objects.create(event=event, name="Released")
        later = Room.objects.create(event=event, name="Later")
        unconfirmed = Room.objects.create(event=event, name="Unconfirmed")
        schedule_session(event, None, room=released)
        schedule_session(
            event,
            None,
            room=unconfirmed,
            start_hour=11,
            state=SubmissionStates.ACCEPTED,
        )
        release(event)
        schedule_session(event, None, room=later, start_hour=12)

    response = client.get(EXPORT_PATH)

    assert [
        room["name"] for room in response.json()["schedule"]["conference"]["rooms"]
    ] == ["Released"]


def test_export_rooms_omitted_without_scheduled_sessions(client, event):
    with scopes_disabled():
        Room.objects.create(event=event, name="Empty")
        release(event)

    response = client.get(EXPORT_PATH)

    assert "rooms" not in response.json()["schedule"]["conference"]


def test_export_rooms_full_data(client, event):
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.content_locales = ["de", "en"]
        event.save()
        room = Room.objects.create(
            event=event,
            name={"en": "Main hall", "de": "Großer Saal"},
            description={"en": "Ground floor", "de": "Erdgeschoss"},
            speaker_info="Bring your own adapter",
            capacity=300,
        )
        schedule_session(event, None, room=room)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    assert response.json()["schedule"]["conference"]["rooms"] == [
        {
            "name": "Großer Saal",
            "guid": str(room.uuid),
            "slug": f"room-{room.pk}",
            "description": {"de": "Erdgeschoss", "en": "Ground floor"},
            "capacity": 300,
        }
    ]
    validate_conference_field(response.json(), "rooms")


@pytest.mark.parametrize("description", (None, "", {"en": ""}))
def test_export_rooms_omit_empty_description_and_capacity(client, event, description):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Plain", description=description)
        schedule_session(event, None, room=room)
        release(event)

    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["conference"]["rooms"] == [
        {"name": "Plain", "guid": str(room.uuid), "slug": f"room-{room.pk}"}
    ]
    validate_conference_field(response.json(), "rooms")


def test_export_room_guid_from_stored_guid(client, event):
    guid = uuid.uuid4()
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Imported", guid=guid)
        schedule_session(event, None, room=room)
        release(event)

    response = client.get(EXPORT_PATH)

    (exported,) = response.json()["schedule"]["conference"]["rooms"]
    assert exported["guid"] == str(guid)


def test_export_room_guid_derived_from_instance(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Derived")
        schedule_session(event, None, room=room)
        release(event)

    response = client.get(EXPORT_PATH)

    (exported,) = response.json()["schedule"]["conference"]["rooms"]
    guid = uuid.UUID(exported["guid"])
    assert guid.version == 5
    assert guid == room.uuid
    validate_conference_field(response.json(), "rooms")


def test_export_room_slug_from_pk_survives_rename(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Saal 1")
        schedule_session(event, None, room=room)
        release(event)

    response = client.get(EXPORT_PATH)
    (before,) = response.json()["schedule"]["conference"]["rooms"]

    with scopes_disabled():
        room.name = "Saal Eins"
        room.save()

    response = client.get(EXPORT_PATH)
    (after,) = response.json()["schedule"]["conference"]["rooms"]

    assert before["slug"] == after["slug"] == f"room-{room.pk}"
    assert after["name"] == "Saal Eins"
    assert after["guid"] == before["guid"]
    validate_conference_field(response.json(), "rooms")


@pytest.mark.parametrize("value", ("kitten", "", "not-a-uuid"))
def test_uuid_format_is_not_enforced(value):
    validate_conference_field(
        {"schedule": {"conference": {"rooms": [{"name": "Hall", "guid": value}]}}},
        "rooms",
    )


def test_export_state_draft_for_wip_schedule(orga_client, event):
    response = orga_client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert schedule["version"] == "wip"
    assert schedule["state"] == "DRAFT"
    validate_schedule_field(response.json(), "state")


def test_export_state_published_for_current_release(client, released_event):
    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert schedule["version"] == "v1"
    assert schedule["state"] == "PUBLISHED"
    assert list(schedule)[:4] == ["version", "state", "baseUrl", "conference"]
    validate_schedule_field(response.json(), "state")


def test_schedule_state_per_schedule_version(released_event):
    with scopes_disabled():
        old = released_event.current_schedule
        release(released_event)
        current = released_event.current_schedule
        wip = released_event.wip_schedule

    assert current.version == "v2"
    assert schedule_state(wip) == "DRAFT"
    assert schedule_state(current) == "PUBLISHED"
    assert schedule_state(old) == "ARCHIVED"


def test_export_state_archived_for_older_release(client, released_event):
    with scopes_disabled():
        release(released_event)

    response = client.get("/test/schedule/v/v1/export/schedule2.json")

    assert response.status_code == 200
    data = response.json()
    assert data["schedule"]["version"] == "v1"
    assert data["schedule"]["state"] == "ARCHIVED"
    validate_schedule_field(data, "state")
    assert list(VALIDATOR.iter_errors(data)) == []


@pytest.mark.parametrize("value", ("draft", "CANCELED", ""))
def test_schedule_state_enum_is_enforced(value):
    with pytest.raises(jsonschema.ValidationError):
        validate_schedule_field({"schedule": {"state": value}}, "state")


def current_slot(submission):
    return submission.slots.get(schedule=submission.event.current_schedule)


def test_export_events_session_and_break(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Hall")
        track = Track.objects.create(event=event, name="Security", color="#000")
        submission = schedule_session(event, track, room=room)
        schedule_break(event, room, description={"en": "Lunch", "de": "Mittag"})
        release(event)
        slot = current_slot(submission)
        break_slot = event.current_schedule.talks.get(submission__isnull=True)

    response = client.get(EXPORT_PATH)

    session, lunch = response.json()["schedule"]["events"]
    date = event.date_from.isoformat()
    room_reference = {"guid": str(room.uuid), "slug": f"room-{room.pk}", "name": "Hall"}
    url = f"http://testserver/test/talk/{submission.code}/"
    assert session == {
        "guid": str(slot.uuid),
        "code": submission.code,
        "start": f"{date}T10:00:00+00:00",
        "end": f"{date}T10:30:00+00:00",
        "room": room_reference,
        "url": url,
        "title": "Session 10",
        "subtitle": None,
        "track": {"slug": f"track-{track.pk}"},
        "type": "OTHER",
        "languages": ["en"],
        "abstract": None,
        "participants": [],
        "links": [
            {"type": "ORIGIN", "url": url},
            {"type": "FEEDBACK", "url": f"{url}feedback/"},
        ],
    }
    assert lunch == {
        "type": "BREAK",
        "title": "Lunch",
        "guid": str(break_guid(break_slot)),
        "start": f"{date}T13:00:00+00:00",
        "end": f"{date}T13:30:00+00:00",
        "room": room_reference,
    }
    validate_event_fields(session)
    validate_definition(lunch, "MetaEvent")
    validate_schedule_field({"schedule": {"events": [lunch]}}, "events")


def test_export_events_empty_without_sessions(client, released_event):
    response = client.get(EXPORT_PATH)

    assert response.json()["schedule"]["events"] == []
    validate_schedule_field(response.json(), "events")


def test_export_events_placed_after_conference(client, released_event):
    response = client.get(EXPORT_PATH)

    assert list(response.json()["schedule"]) == [
        "version",
        "state",
        "baseUrl",
        "conference",
        "events",
        "persons",
    ]


def test_export_event_guid_stable_across_releases(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        release(event, "v1")
        first_slot = current_slot(submission)
        release(event, "v2")
        second_slot = current_slot(submission)

    old = client.get("/test/schedule/v/v1/export/schedule2.json").json()
    new = client.get(EXPORT_PATH).json()

    assert first_slot.pk != second_slot.pk
    (old_session,) = old["schedule"]["events"]
    (new_session,) = new["schedule"]["events"]
    assert old_session["guid"] == new_session["guid"] == str(second_slot.uuid)
    assert uuid.UUID(new_session["guid"]).version == 5


def test_export_event_guid_survives_rescheduling(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        release(event, "v1")
        other_room = Room.objects.create(event=event, name="Other")
        slot = submission.slots.get(schedule=event.wip_schedule)
        slot.room = other_room
        slot.start += dt.timedelta(hours=2)
        slot.end += dt.timedelta(hours=2)
        slot.save()
        release(event, "v2")

    old = client.get("/test/schedule/v/v1/export/schedule2.json").json()
    new = client.get(EXPORT_PATH).json()

    (old_session,) = old["schedule"]["events"]
    (new_session,) = new["schedule"]["events"]
    assert old_session["guid"] == new_session["guid"]
    assert old_session["start"] != new_session["start"]
    assert new_session["room"]["slug"] == f"room-{other_room.pk}"


def test_export_events_ordered_by_start_then_room_position(client, event):
    with scopes_disabled():
        first = Room.objects.create(event=event, name="First", position=1)
        second = Room.objects.create(event=event, name="Second", position=2)
        loose = Room.objects.create(event=event, name="Loose")
        schedule_session(event, None, room=loose, start_hour=9)
        schedule_session(event, None, room=second, start_hour=10)
        schedule_session(event, None, room=loose, start_hour=10)
        schedule_session(event, None, room=first, start_hour=10)
        schedule_break(event, second, start_hour=9)
        schedule_session(event, None, room=first, start_hour=11)
        release(event)

    response = client.get(EXPORT_PATH)

    assert [
        (event["start"][11:16], event["room"]["name"], event.get("type"))
        for event in response.json()["schedule"]["events"]
    ] == [
        ("09:00", "Second", "BREAK"),
        ("09:00", "Loose", "OTHER"),
        ("10:00", "First", "OTHER"),
        ("10:00", "Second", "OTHER"),
        ("10:00", "Loose", "OTHER"),
        ("11:00", "First", "OTHER"),
    ]


def test_export_event_references_match_conference(client, event):
    with scopes_disabled():
        rooms = [
            Room.objects.create(event=event, name=name, position=index)
            for index, name in enumerate(("Alpha", "Beta"))
        ]
        tracks = [
            Track.objects.create(event=event, name=name, color="#000", position=index)
            for index, name in enumerate(("One", "Two"))
        ]
        schedule_session(event, tracks[0], room=rooms[1], start_hour=10)
        schedule_session(event, tracks[1], room=rooms[0], start_hour=11)
        release(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    conference_rooms = {
        room["guid"]: {key: room[key] for key in ("guid", "slug", "name")}
        for room in schedule["conference"]["rooms"]
    }
    track_slugs = {track["slug"] for track in schedule["conference"]["tracks"]}
    for session in schedule["events"]:
        assert session["room"] == conference_rooms[session["room"]["guid"]]
        assert session["track"]["slug"] in track_slugs
        validate_event_fields(session)


def test_export_event_room_name_in_default_locale(client, event):
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.save()
        Room.objects.create(event=event, name={"en": "Hall", "de": "Saal"})
        schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    (session,) = response.json()["schedule"]["events"]
    assert session["room"]["name"] == "Saal"


def test_export_event_track_omitted_without_track(client, event):
    with scopes_disabled():
        schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert "track" not in session


def test_export_event_track_omitted_when_tracks_disabled(client, event):
    with scopes_disabled():
        schedule_session(
            event, Track.objects.create(event=event, name="Track", color="#000")
        )
        event.feature_flags["use_tracks"] = False
        event.save()
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert "track" not in session


@pytest.mark.parametrize(
    ("abstract", "description", "expected_abstract"),
    (
        ("", "", None),
        (None, None, None),
        ("Short *version*", "Long *version*", "Short *version*"),
    ),
)
def test_export_event_abstract_and_description(
    client, event, abstract, description, expected_abstract
):
    with scopes_disabled():
        submission = schedule_session(event, None)
        submission.abstract = abstract
        submission.description = description
        submission.save()
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["abstract"] == expected_abstract
    if description:
        assert session["description"] == description
    else:
        assert "description" not in session
    validate_event_fields(session)


@pytest.mark.parametrize(
    ("content_locale", "expected"), (("de", ["de"]), ("pt-br", ["pt"]), ("hsb", None))
)
def test_export_event_languages_from_content_locale(
    client, event, content_locale, expected
):
    with scopes_disabled():
        event.content_locales = ["en", content_locale]
        event.save()
        submission = schedule_session(event, None)
        submission.content_locale = content_locale
        submission.save()
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["languages"] == expected
    validate_event_fields(session)


def test_export_event_url_uses_custom_domain(client, event):
    with scopes_disabled():
        event.custom_domain = "https://talks.example.org"
        event.save()
        submission = schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_HOST="talks.example.org")

    (session,) = response.json()["schedule"]["events"]
    url = f"https://talks.example.org/test/talk/{submission.code}/"
    assert session["url"] == url
    assert [link["url"] for link in session["links"]] == [url, f"{url}feedback/"]
    validate_event_fields(session)


def test_export_event_times_in_event_timezone(client, event):
    with scopes_disabled():
        event.timezone = "Europe/Berlin"
        event.date_from = dt.date(2026, 7, 1)
        event.date_to = dt.date(2026, 7, 2)
        event.save()
        event = Event.objects.get(pk=event.pk)
        schedule_session(event, None, start_hour=23)
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["start"] == "2026-07-01T23:00:00+02:00"
    assert session["end"] == "2026-07-01T23:30:00+02:00"
    validate_event_fields(session)


def test_export_events_exclude_unconfirmed_and_unreleased(client, event):
    with scopes_disabled():
        released = schedule_session(event, None)
        schedule_session(event, None, start_hour=11, state=SubmissionStates.ACCEPTED)
        release(event)
        schedule_session(event, None, start_hour=12)

    response = client.get(EXPORT_PATH)

    assert [session["code"] for session in response.json()["schedule"]["events"]] == [
        released.code
    ]


@pytest.mark.parametrize("description", (None, {"en": ""}))
def test_export_break_title_falls_back_without_description(client, event, description):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Foyer")
        schedule_break(event, room, description=description)
        release(event)

    response = client.get(EXPORT_PATH)

    (lunch,) = response.json()["schedule"]["events"]
    assert lunch["title"] == "Break"
    validate_definition(lunch, "MetaEvent")


def test_export_break_title_fallback_in_default_locale(client, event, monkeypatch):
    monkeypatch.setattr(
        exporters, "gettext", lambda message: f"{get_language()}:{message}"
    )
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.save()
        room = Room.objects.create(event=event, name="Foyer")
        schedule_break(event, room)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    (lunch,) = response.json()["schedule"]["events"]
    assert lunch["title"] == "de:Break"


def break_guid(slot):
    return uuid.uuid5(GlobalSettings().get_instance_identifier(), f"break:{slot.pk}")


def test_export_break_guid_changes_with_release(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Foyer")
        schedule_break(event, room)
        release(event, "v1")
        first_slot = event.current_schedule.talks.get()
        release(event, "v2")
        second_slot = event.current_schedule.talks.get()

    old = client.get("/test/schedule/v/v1/export/schedule2.json").json()
    new = client.get(EXPORT_PATH).json()
    new_again = client.get(EXPORT_PATH).json()

    (old_break,) = old["schedule"]["events"]
    (new_break,) = new["schedule"]["events"]
    assert new_again["schedule"]["events"] == [new_break]
    assert old_break["guid"] == str(break_guid(first_slot))
    assert new_break["guid"] == str(break_guid(second_slot))
    assert old_break["guid"] != new_break["guid"]
    assert uuid.UUID(new_break["guid"]).version == 5
    validate_definition(new_break, "MetaEvent")


def test_export_event_image_with_absolute_url(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        submission.image = "test/submissions/image_abc1234.png"
        submission.save()
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["image"] == {
        "type": "Image",
        "url": "http://testserver/media/test/submissions/image_abc1234.png",
    }
    assert list(session)[:3] == ["guid", "code", "image"]
    validate_event_fields(session)


def add_resource(submission, *, resource=None, link=None, **kwargs):
    return Resource.objects.create(
        submission=submission, resource=resource, link=link, **kwargs
    )


def test_export_event_attachments_are_public_files(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        add_resource(submission, resource="test/res/slides.pdf", description="Slides")
        add_resource(submission, resource="test/res/paper.pdf", description="")
        add_resource(
            submission,
            resource="test/res/secret.pdf",
            description="Secret",
            is_public=False,
        )
        add_resource(submission, link="https://example.org/", description="Link")
        add_resource(submission, resource="None", description="Broken")
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["attachments"] == [
        {"url": "http://testserver/media/test/res/slides.pdf", "title": "Slides"},
        {"url": "http://testserver/media/test/res/paper.pdf"},
    ]
    assert list(session)[-2:] == ["links", "attachments"]
    validate_event_fields(session)


def test_export_event_attachments_ordered_by_pk(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        names = ("c.pdf", "a.pdf", "b.pdf")
        for name in names:
            add_resource(submission, resource=f"test/res/{name}")
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert [item["url"] for item in session["attachments"]] == [
        f"http://testserver/media/test/res/{name}" for name in names
    ]


def test_export_event_attachments_omitted_with_only_links(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        add_resource(submission, link="https://example.org/", description="Link")
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert "attachments" not in session


def test_export_event_type_is_other(client, event):
    with scopes_disabled():
        schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["type"] == "OTHER"
    assert list(session)[list(session).index("subtitle") + 1] == "type"
    validate_definition(session["type"], "Event/properties/type")


def test_export_event_links_origin_only_without_feedback(client, event):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = False
        event.save()
        submission = schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["links"] == [{"type": "ORIGIN", "url": session["url"]}]
    assert session["url"] == f"http://testserver/test/talk/{submission.code}/"
    validate_definition(session["links"], "Event/properties/links")


def test_export_event_links_include_feedback_when_enabled(client, event):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = True
        event.save()
        submission = schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    url = f"http://testserver/test/talk/{submission.code}/"
    assert session["links"] == [
        {"type": "ORIGIN", "url": url},
        {"type": "FEEDBACK", "url": f"{url}feedback/"},
    ]
    for link in session["links"]:
        validate_definition(link, "Reference")


def test_export_event_links_include_public_link_resources(client, event):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = False
        event.save()
        submission = schedule_session(event, None)
        add_resource(submission, link="https://example.org/z", description="Video")
        add_resource(submission, resource="test/res/slides.pdf", description="Slides")
        add_resource(
            submission,
            link="https://example.org/secret",
            description="Secret",
            is_public=False,
        )
        add_resource(submission, link="https://example.org/a", description="")
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["links"] == [
        {"type": "ORIGIN", "url": session["url"]},
        {"url": "https://example.org/z", "title": "Video"},
        {"url": "https://example.org/a"},
    ]
    assert session["attachments"] == [
        {"url": "http://testserver/media/test/res/slides.pdf", "title": "Slides"}
    ]
    validate_event_fields(session)


@pytest.mark.parametrize(
    ("field", "value"), (("is_public", False), ("show_schedule", False))
)
def test_export_event_links_omit_talk_pages_when_schedule_hidden(
    orga_client, event, field, value
):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = True
        if field == "is_public":
            event.is_public = value
        else:
            event.feature_flags[field] = value
        event.save()
        submission = schedule_session(event, None)
        add_resource(submission, link="https://example.org/z", description="Video")
        release(event)

    response = orga_client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["links"] == [{"url": "https://example.org/z", "title": "Video"}]
    validate_event_fields(session)


def test_export_event_links_empty_without_released_schedule(orga_client, event):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = True
        event.save()
        schedule_session(event, None)

    response = orga_client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["links"] == []
    validate_event_fields(session)


def test_export_break_title_in_default_locale(client, event):
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.save()
        room = Room.objects.create(event=event, name="Foyer")
        schedule_break(event, room, description={"en": "Lunch", "de": "Mittag"})
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    (lunch,) = response.json()["schedule"]["events"]
    assert lunch["title"] == "Mittag"


def make_speaker(event, name, *, account=True, biography=None, avatar=False):
    if account:
        user = User.objects.create_user(
            email=f"{name.lower().replace(' ', '')}@example.org", name=name
        )
        speaker = user.get_speaker(event)
    else:
        speaker = create_speaker_profile(event, name=name)
    speaker.biography = biography
    if avatar:
        speaker.profile_picture = ProfilePicture.objects.create(
            user=speaker.user, avatar=f"test/avatars/{speaker.code}.png"
        )
    speaker.save()
    return speaker


def speaker_url(speaker):
    return f"http://testserver/test/speaker/{speaker.code}/"


def test_export_event_participants_in_speaker_order(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        speakers = [
            make_speaker(event, name, account=name != "Grace")
            for name in ("Ada", "Grace", "Barbara")
        ]
        for speaker in speakers:
            add_speaker(submission, speaker)
        roles = {role.speaker_id: role for role in submission.speaker_roles.all()}
        speakers.reverse()
        reorder_speakers(
            submission, role_ids=[str(roles[speaker.pk].pk) for speaker in speakers]
        )
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["participants"] == [
        {"name": "Barbara", "guid": speakers[0].guid},
        {"name": "Grace", "guid": speakers[1].guid},
        {"name": "Ada", "guid": speakers[2].guid},
    ]
    for participant in session["participants"]:
        validate_definition(participant, "EventParticipant")
    validate_event_fields(session)


def test_export_event_participants_empty_without_speakers(client, event):
    with scopes_disabled():
        schedule_session(event, None)
        release(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    (session,) = schedule["events"]
    assert session["participants"] == []
    assert schedule["persons"] == []
    validate_schedule_field(response.json(), "persons")


def test_export_person_guid_from_profile(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        with_account = make_speaker(event, "Ada")
        without_account = make_speaker(event, "Grace", account=False)
        add_speaker(submission, with_account)
        add_speaker(submission, without_account)
        release(event)
        instance = GlobalSettings().get_instance_identifier()

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert [person["guid"] for person in schedule["persons"]] == [
        str(uuid.uuid5(instance, f"user:{with_account.user.code}")),
        str(uuid.uuid5(instance, f"speaker:{without_account.code}")),
    ]
    assert [person["guid"] for person in schedule["persons"]] == [
        with_account.guid,
        without_account.guid,
    ]
    (session,) = schedule["events"]
    assert [item["guid"] for item in session["participants"]] == [
        person["guid"] for person in schedule["persons"]
    ]


def test_export_persons_deduplicated_in_order_of_first_appearance(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Hall")
        late = schedule_session(event, None, room=room, start_hour=11)
        early = schedule_session(event, None, room=room, start_hour=9)
        ada = make_speaker(event, "Ada")
        add_speaker(late, ada)
        add_speaker(late, make_speaker(event, "Barbara"))
        add_speaker(early, make_speaker(event, "Grace"))
        add_speaker(early, ada)
        release(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert [
        [participant["name"] for participant in item["participants"]]
        for item in schedule["events"]
    ] == [["Grace", "Ada"], ["Ada", "Barbara"]]
    assert [person["name"] for person in schedule["persons"]] == [
        "Grace",
        "Ada",
        "Barbara",
    ]
    validate_schedule_field(response.json(), "persons")


def test_export_person_full_data(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada", biography="*Bio*", avatar=True)
        add_speaker(submission, speaker)
        release(event)

    response = client.get(EXPORT_PATH)

    (person,) = response.json()["schedule"]["persons"]
    assert person == {
        "name": "Ada",
        "guid": speaker.guid,
        "url": speaker_url(speaker),
        "biography": "*Bio*",
        "avatar": {
            "type": "Image",
            "url": f"http://testserver/media/test/avatars/{speaker.code}.png",
        },
    }
    validate_definition(person, "Person")


def test_export_person_name_prefers_profile_name(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada")
        speaker.name = "Ada Lovelace"
        speaker.save()
        add_speaker(submission, speaker)
        release(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert schedule["persons"][0]["name"] == "Ada Lovelace"
    assert schedule["events"][0]["participants"][0]["name"] == "Ada Lovelace"


def test_export_person_unnamed_in_default_locale(client, event):
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.save()
        submission = schedule_session(event, None)
        speaker = create_speaker_profile(event, email="anon@example.org")
        add_speaker(submission, speaker)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    with override("de"):
        expected = gettext("Unnamed speaker")
    assert expected != "Unnamed speaker"
    schedule = response.json()["schedule"]
    assert schedule["persons"][0]["name"] == expected
    assert schedule["events"][0]["participants"][0]["name"] == expected


@pytest.mark.parametrize("biography", (None, ""))
def test_export_person_biography_omitted_when_empty(client, event, biography):
    with scopes_disabled():
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada", biography=biography)
        add_speaker(submission, speaker)
        release(event)

    response = client.get(EXPORT_PATH)

    (person,) = response.json()["schedule"]["persons"]
    assert person == {"name": "Ada", "guid": speaker.guid, "url": speaker_url(speaker)}
    validate_definition(person, "Person")


def test_export_person_avatar_omitted_when_avatar_not_requested(client, event):
    with scopes_disabled():
        event.cfp.fields["avatar"] = {"visibility": "do_not_ask"}
        event.cfp.save()
        submission = schedule_session(event, None)
        add_speaker(submission, make_speaker(event, "Ada", avatar=True))
        release(event)

    response = client.get(EXPORT_PATH)

    (person,) = response.json()["schedule"]["persons"]
    assert "avatar" not in person


def test_export_person_avatar_omitted_for_empty_picture(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada")
        speaker.profile_picture = ProfilePicture.objects.create(user=speaker.user)
        speaker.save()
        add_speaker(submission, speaker)
        release(event)

    response = client.get(EXPORT_PATH)

    (person,) = response.json()["schedule"]["persons"]
    assert "avatar" not in person


@pytest.mark.parametrize(
    ("field", "value"), (("is_public", False), ("show_schedule", False))
)
def test_export_person_url_omitted_when_schedule_hidden(
    orga_client, event, field, value
):
    with scopes_disabled():
        if field == "is_public":
            event.is_public = value
        else:
            event.feature_flags[field] = value
        event.save()
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada")
        add_speaker(submission, speaker)
        release(event)

    response = orga_client.get(EXPORT_PATH)

    (person,) = response.json()["schedule"]["persons"]
    assert person == {"name": "Ada", "guid": speaker.guid}
    validate_definition(person, "Person")


def test_export_person_url_omitted_without_released_schedule(orga_client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada", biography="Bio")
        add_speaker(submission, speaker)

    response = orga_client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert schedule["state"] == "DRAFT"
    assert schedule["persons"] == [
        {"name": "Ada", "guid": speaker.guid, "biography": "Bio"}
    ]
    assert schedule["events"][0]["participants"] == [
        {"name": "Ada", "guid": speaker.guid}
    ]


def test_export_person_url_uses_custom_domain(client, event):
    with scopes_disabled():
        event.custom_domain = "https://talks.example.org"
        event.save()
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada")
        add_speaker(submission, speaker)
        release(event)

    response = client.get(EXPORT_PATH, HTTP_HOST="talks.example.org")

    (person,) = response.json()["schedule"]["persons"]
    assert person["url"] == f"https://talks.example.org/test/speaker/{speaker.code}/"


def url_question(event, text, *, target=QuestionTarget.SUBMISSION, **kwargs):
    kwargs = {"variant": QuestionVariant.URL, "is_public": True, **kwargs}
    return Question.objects.create(event=event, question=text, target=target, **kwargs)


def answer(question, target, value):
    return Answer.objects.create(
        question=question, answer=value, **{question.target: target}
    )


def test_export_event_links_include_public_url_answers(client, event):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = False
        event.save()
        submission = schedule_session(event, None)
        add_resource(submission, link="https://example.org/video", description="Video")
        second = url_question(event, "Repository", position=2)
        first = url_question(event, "Project page", position=1)
        answer(second, submission, "https://example.org/repo")
        answer(first, submission, "https://example.org/project")
        answer(
            url_question(event, "Hidden", is_public=False),
            submission,
            "https://example.org/hidden",
        )
        answer(
            url_question(event, "Inactive", active=False),
            submission,
            "https://example.org/inactive",
        )
        answer(
            url_question(event, "Text", variant=QuestionVariant.STRING),
            submission,
            "https://example.org/text",
        )
        answer(url_question(event, "Empty"), submission, "")
        answer(url_question(event, "Broken"), submission, "not a url")
        speaker = make_speaker(event, "Ada")
        add_speaker(submission, speaker)
        answer(
            url_question(event, "Website", target=QuestionTarget.SPEAKER),
            speaker,
            "https://example.org/ada",
        )
        release(event)

    response = client.get(EXPORT_PATH)

    (session,) = response.json()["schedule"]["events"]
    assert session["links"] == [
        {"type": "ORIGIN", "url": session["url"]},
        {"url": "https://example.org/video", "title": "Video"},
        {"url": "https://example.org/project", "title": "Project page"},
        {"url": "https://example.org/repo", "title": "Repository"},
    ]
    validate_event_fields(session)


def test_export_event_links_from_url_answers_respect_type_and_track_limits(
    client, event
):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = False
        event.save()
        track = Track.objects.create(event=event, name="Track")
        other_track = Track.objects.create(event=event, name="Other")
        other_type = SubmissionType.objects.create(event=event, name="Workshop")
        with_track = schedule_session(event, track)
        without_track = schedule_session(event, None, start_hour=11)
        for_track = url_question(event, "Track only")
        for_track.tracks.add(track)
        for_other_track = url_question(event, "Other track only")
        for_other_track.tracks.add(other_track)
        for_type = url_question(event, "Type only")
        for_type.submission_types.add(event.cfp.default_type)
        for_other_type = url_question(event, "Other type only")
        for_other_type.submission_types.add(other_type)
        for submission in (with_track, without_track):
            for question in (for_track, for_other_track, for_type, for_other_type):
                answer(question, submission, f"https://example.org/{question.pk}")
        release(event)

    response = client.get(EXPORT_PATH)

    first, second = response.json()["schedule"]["events"]
    assert [link["title"] for link in first["links"][1:]] == ["Track only", "Type only"]
    assert [link["title"] for link in second["links"][1:]] == [
        "Track only",
        "Other track only",
        "Type only",
    ]


def test_export_url_answer_links_title_in_default_locale(client, event):
    with scopes_disabled():
        event.locale = "de"
        event.locales = ["de", "en"]
        event.save()
        submission = schedule_session(event, None)
        question = url_question(event, {"en": "Website", "de": "Webseite"})
        answer(question, submission, "https://example.org/")
        release(event)

    response = client.get(EXPORT_PATH, HTTP_ACCEPT_LANGUAGE="en")

    (session,) = response.json()["schedule"]["events"]
    assert session["links"][-1] == {"url": "https://example.org/", "title": "Webseite"}


def test_export_event_links_include_url_answers_when_schedule_hidden(
    orga_client, event
):
    with scopes_disabled():
        event.is_public = False
        event.save()
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada")
        add_speaker(submission, speaker)
        answer(
            url_question(event, "Repository"), submission, "https://example.org/repo"
        )
        answer(
            url_question(event, "Website", target=QuestionTarget.SPEAKER),
            speaker,
            "https://example.org/ada",
        )
        release(event)

    response = orga_client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert schedule["events"][0]["links"] == [
        {"url": "https://example.org/repo", "title": "Repository"}
    ]
    assert schedule["persons"][0]["links"] == [
        {"url": "https://example.org/ada", "title": "Website"}
    ]


def test_export_person_links_from_public_url_answers(client, event):
    with scopes_disabled():
        other_event = Event.objects.create(
            name="Other event",
            slug="other",
            email="orga@orga.org",
            date_from=event.date_from,
            date_to=event.date_to,
            organiser=event.organiser,
        )
        submission = schedule_session(event, None)
        speaker = make_speaker(event, "Ada")
        add_speaker(submission, speaker)
        other_profile = speaker.user.get_speaker(other_event)
        second = url_question(event, "Blog", target=QuestionTarget.SPEAKER, position=2)
        first = url_question(
            event, "Website", target=QuestionTarget.SPEAKER, position=1
        )
        answer(second, speaker, "https://example.org/blog")
        answer(first, speaker, "https://example.org/ada")
        answer(
            url_question(
                event, "Hidden", target=QuestionTarget.SPEAKER, is_public=False
            ),
            speaker,
            "https://example.org/hidden",
        )
        answer(
            url_question(event, "Broken", target=QuestionTarget.SPEAKER), speaker, "ada"
        )
        answer(
            url_question(event, "Session link"), submission, "https://example.org/talk"
        )
        answer(first, other_profile, "https://example.org/wrong-profile")
        answer(
            url_question(other_event, "Website", target=QuestionTarget.SPEAKER),
            other_profile,
            "https://example.org/other",
        )
        release(event)

    response = client.get(EXPORT_PATH)

    (person,) = response.json()["schedule"]["persons"]
    assert person["links"] == [
        {"url": "https://example.org/ada", "title": "Website"},
        {"url": "https://example.org/blog", "title": "Blog"},
    ]
    assert list(person)[-1] == "links"
    validate_definition(person, "Person")


def test_export_person_links_omitted_for_other_speakers(client, event):
    with scopes_disabled():
        submission = schedule_session(event, None)
        ada = make_speaker(event, "Ada")
        grace = make_speaker(event, "Grace")
        add_speaker(submission, ada)
        add_speaker(submission, grace)
        question = url_question(event, "Website", target=QuestionTarget.SPEAKER)
        answer(question, ada, "https://example.org/ada")
        release(event)

    response = client.get(EXPORT_PATH)

    persons = {
        person["name"]: person for person in response.json()["schedule"]["persons"]
    }
    assert persons["Ada"]["links"] == [
        {"url": "https://example.org/ada", "title": "Website"}
    ]
    assert "links" not in persons["Grace"]


def collect_urls(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from collect_urls(item, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for item in value:
            suffix = f"[{item.get('type', '')}]" if path.endswith(".links") else "[]"
            yield from collect_urls(item, path + suffix)
    elif isinstance(value, str) and value.startswith(("http://", "https://")):
        yield path, value


def test_export_every_internal_url_uses_custom_domain(client, event):
    with scopes_disabled():
        event.custom_domain = "https://talks.example.org"
        event.logo = "test/img/logo_abc1234.png"
        event.feature_flags["use_feedback"] = True
        event.save()
        submission = schedule_session(event, None)
        submission.image = "test/submissions/image_abc1234.png"
        submission.save()
        add_resource(submission, resource="test/res/slides.pdf", description="Slides")
        add_resource(submission, link="https://example.org/video", description="Video")
        speaker = make_speaker(event, "Ada", biography="Bio", avatar=True)
        add_speaker(submission, speaker)
        answer(
            url_question(event, "Repository"), submission, "https://example.org/repo"
        )
        answer(
            url_question(event, "Website", target=QuestionTarget.SPEAKER),
            speaker,
            "https://example.org/ada",
        )
        release(event)

    response = client.get(EXPORT_PATH, HTTP_HOST="talks.example.org")

    data = response.json()
    del data["generator"], data["$schema"]
    external = {
        "https://example.org/video",
        "https://example.org/repo",
        "https://example.org/ada",
    }
    urls = [(path, url) for path, url in collect_urls(data) if url not in external]
    assert {path for path, _ in urls} == {
        "schedule.baseUrl",
        "schedule.conference.url",
        "schedule.conference.logo.url",
        "schedule.events[].url",
        "schedule.events[].image.url",
        "schedule.events[].links[ORIGIN].url",
        "schedule.events[].links[FEEDBACK].url",
        "schedule.events[].attachments[].url",
        "schedule.persons[].url",
        "schedule.persons[].avatar.url",
    }
    wrong_host = [
        (path, url)
        for path, url in urls
        if not url.startswith("https://talks.example.org/")
    ]
    assert wrong_host == []


def count_export_queries(client):
    with CaptureQueriesContext(connection) as context:
        client.get(EXPORT_PATH)
    return len(context.captured_queries)


def test_export_events_query_count_independent_of_session_count(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Hall")
        track = Track.objects.create(event=event, name="Track", color="#000")
        session_question = url_question(event, "Repository")
        session_question.tracks.add(track)
        speaker_question = url_question(event, "Website", target=QuestionTarget.SPEAKER)
        submission = schedule_session(event, track, room=room, start_hour=9)
        speaker = make_speaker(event, "Speaker 9", biography="Bio", avatar=True)
        add_speaker(submission, speaker)
        answer(session_question, submission, "https://example.org/repo")
        answer(speaker_question, speaker, "https://example.org/speaker")
        schedule_break(event, room, start_hour=10)
        release(event, "v1")
    client.get(EXPORT_PATH)
    few = count_export_queries(client)

    with scopes_disabled():
        for hour in range(11, 19, 2):
            submission = schedule_session(event, track, room=room, start_hour=hour)
            submission.image = "test/submissions/image.png"
            submission.save()
            add_resource(submission, resource="test/res/slides.pdf", description="")
            add_resource(submission, link="https://example.org/", description="Link")
            speaker = make_speaker(
                event, f"Speaker {hour}", biography="Bio", avatar=True
            )
            add_speaker(submission, speaker)
            add_speaker(submission, make_speaker(event, f"Guest {hour}", account=False))
            answer(session_question, submission, f"https://example.org/{hour}")
            answer(speaker_question, speaker, f"https://example.org/speaker/{hour}")
            schedule_break(event, room, start_hour=hour + 1, description="Break")
        release(event, "v2")
    client.get(EXPORT_PATH)
    many = count_export_queries(client)

    assert many == few
    schedule = client.get(EXPORT_PATH).json()["schedule"]
    sessions = [item for item in schedule["events"] if "code" in item]
    assert [item["links"][-1]["title"] for item in sessions] == ["Repository"] * 5
    assert sum("links" in person for person in schedule["persons"]) == 5


def schema_errors(data):
    return sorted(
        (
            error.json_path,
            error.message if error.validator == "required" else error.validator,
            sorted(
                (sub.schema_path[0], sub.message)
                for sub in error.context
                if sub.validator == "required"
            ),
        )
        for error in VALIDATOR.iter_errors(data)
    )


def test_export_with_events_passes_full_schema(client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Hall")
        submission = schedule_session(event, None, room=room)
        ada = make_speaker(event, "Ada", biography="Bio", avatar=True)
        add_speaker(submission, ada)
        add_speaker(submission, make_speaker(event, "Grace", account=False))
        answer(url_question(event, "Repository"), submission, "https://example.org/")
        answer(
            url_question(event, "Website", target=QuestionTarget.SPEAKER),
            ada,
            "https://example.org/ada",
        )
        schedule_session(event, None, room=room, start_hour=11)
        schedule_break(event, room)
        release(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert [len(item.get("participants", ())) for item in schedule["events"]] == [
        2,
        0,
        0,
    ]
    assert len(schedule["persons"]) == 2
    assert schedule["persons"][0]["links"]
    assert schema_errors(response.json()) == []


def test_export_wip_includes_confirmed_sessions_but_no_breaks(orga_client, event):
    with scopes_disabled():
        room = Room.objects.create(event=event, name="Hall")
        confirmed = schedule_session(event, None, room=room)
        add_speaker(confirmed, make_speaker(event, "Ada"))
        accepted = schedule_session(
            event, None, room=room, start_hour=11, state=SubmissionStates.ACCEPTED
        )
        add_speaker(accepted, make_speaker(event, "Grace"))
        schedule_break(event, room)

    response = orga_client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert schedule["state"] == "DRAFT"
    assert [item["title"] for item in schedule["events"]] == [confirmed.title]
    assert [person["name"] for person in schedule["persons"]] == ["Ada"]
    assert schema_errors(response.json()) == []


def conference_with_settings(client, event, **settings):
    with scopes_disabled():
        Schedule2Settings.objects.create(event=event, **settings)
    return client.get(EXPORT_PATH).json()["schedule"]["conference"]


def test_export_url_from_website_setting(client, released_event):
    response_data = {
        "schedule": {
            "conference": conference_with_settings(
                client, released_event, website_url="https://example.org/conf/"
            )
        }
    }

    assert response_data["schedule"]["conference"]["url"] == "https://example.org/conf/"
    validate_conference_field(response_data, "url")


def test_export_url_falls_back_to_event_page(client, released_event):
    conference = conference_with_settings(client, released_event, website_url="")

    assert conference["url"] == "http://testserver/test/"


def test_export_description_from_setting_overrides_landing_page(client, released_event):
    with scopes_disabled():
        released_event.landing_page_text = "Long landing page"
        released_event.save()

    conference = conference_with_settings(
        client,
        released_event,
        description={"en": "Short", "de-formal": "Kurz", "fr": ""},
    )

    assert conference["description"] == {"en": "Short", "de": "Kurz"}
    validate_conference_field({"schedule": {"conference": conference}}, "description")


@pytest.mark.parametrize("description", (None, "", {"en": "", "de": ""}))
def test_export_description_falls_back_to_landing_page(
    client, released_event, description
):
    with scopes_disabled():
        released_event.landing_page_text = {"en": "Long landing page"}
        released_event.save()

    conference = conference_with_settings(
        client, released_event, description=description
    )

    assert conference["description"] == {"en": "Long landing page"}


def test_export_colors_background_from_setting(client, released_event):
    conference = conference_with_settings(
        client, released_event, background_color="#123"
    )

    assert conference["colors"] == {"primary": "#3aa57c", "background": "#123"}
    validate_conference_field({"schedule": {"conference": conference}}, "colors")


def test_export_organizer_from_settings(client, released_event):
    conference = conference_with_settings(
        client,
        released_event,
        organizer_name="CCC",
        organizer_title="Chaos Computer Club e.V.",
        organizer_url="https://ccc.de/",
    )

    assert conference["organizer"] == {
        "name": "CCC",
        "title": "Chaos Computer Club e.V.",
        "url": "https://ccc.de/",
    }
    validate_conference_field({"schedule": {"conference": conference}}, "organizer")


def test_export_organizer_defaults_to_organiser_slug_and_name(client, released_event):
    with scopes_disabled():
        released_event.locale_array = "de,en"
        released_event.locale = "de"
        released_event.save()
        organiser = released_event.organiser
        organiser.name = {"en": "Super Organiser", "de": "Super-Veranstalter"}
        organiser.save()

    conference = conference_with_settings(
        client, released_event, organizer_url="https://example.org/"
    )

    assert conference["organizer"] == {
        "name": "superorganiser",
        "title": "Super-Veranstalter",
        "url": "https://example.org/",
    }
    validate_conference_field({"schedule": {"conference": conference}}, "organizer")


def test_export_organizer_settings_override_defaults(client, released_event):
    conference = conference_with_settings(
        client, released_event, organizer_name="SO", organizer_title="Super Org e.V."
    )

    assert conference["organizer"] == {"name": "SO", "title": "Super Org e.V."}


def test_export_location_from_settings(client, released_event):
    conference = conference_with_settings(
        client,
        released_event,
        location_name="CCH",
        location_address="Congressplatz 1\n20355 Hamburg",
        location_url="https://cch.de/",
        location_same_as=(
            " https://www.openstreetmap.org/relation/2554571 \n\n"
            "https://www.wikidata.org/wiki/Q896114\n"
        ),
    )

    assert conference["location"] == {
        "name": "CCH",
        "address": "Congressplatz 1\n20355 Hamburg",
        "url": "https://cch.de/",
        "sameAs": [
            "https://www.openstreetmap.org/relation/2554571",
            "https://www.wikidata.org/wiki/Q896114",
        ],
    }
    validate_conference_field({"schedule": {"conference": conference}}, "location")


def test_export_location_with_name_only(client, released_event):
    conference = conference_with_settings(client, released_event, location_name="CCH")

    assert conference["location"] == {"name": "CCH"}
    validate_conference_field({"schedule": {"conference": conference}}, "location")


def test_export_location_omitted_without_name(client, released_event):
    conference = conference_with_settings(
        client, released_event, location_address="Somewhere"
    )

    assert "location" not in conference


def test_export_same_as_and_part_of_split_on_lines(client, released_event):
    conference = conference_with_settings(
        client,
        released_event,
        same_as="https://www.wikidata.org/wiki/Q1\n \n",
        part_of="https://www.wikidata.org/wiki/Q2\r\nhttps://www.wikidata.org/wiki/Q3",
    )

    assert conference["sameAs"] == ["https://www.wikidata.org/wiki/Q1"]
    assert conference["partOf"] == [
        "https://www.wikidata.org/wiki/Q2",
        "https://www.wikidata.org/wiki/Q3",
    ]
    data = {"schedule": {"conference": conference}}
    validate_conference_field(data, "sameAs")
    validate_conference_field(data, "partOf")


def test_export_same_as_and_part_of_omitted_when_blank(client, released_event):
    conference = conference_with_settings(
        client, released_event, same_as=" \n", part_of=""
    )

    assert "sameAs" not in conference
    assert "partOf" not in conference


def test_export_with_all_settings_passes_full_schema(client, released_event):
    with scopes_disabled():
        Schedule2Settings.objects.create(
            event=released_event,
            acronym="fancy-2026-summer",
            keywords="a, b",
            website_url="https://example.org/",
            description={"en": "Short"},
            background_color="#000000",
            organizer_name="CCC",
            organizer_title="Chaos Computer Club e.V.",
            organizer_url="https://ccc.de/",
            location_name="CCH",
            location_address="Congressplatz 1",
            location_url="https://cch.de/",
            location_same_as="https://www.wikidata.org/wiki/Q896114",
            same_as="https://www.wikidata.org/wiki/Q1",
            part_of="https://www.wikidata.org/wiki/Q2",
        )

    response = client.get(EXPORT_PATH)

    conference = response.json()["schedule"]["conference"]
    assert list(conference) == [
        "acronym",
        "title",
        "description",
        "start",
        "end",
        "timeZone",
        "location",
        "colors",
        "keywords",
        "url",
        "languages",
        "organizer",
        "sameAs",
        "partOf",
        "defaults",
        "days",
    ]
    assert list(VALIDATOR.iter_errors(response.json())) == []


def is_uri(value):
    return jsonschema.Draft7Validator.FORMAT_CHECKER.conforms(value, "uri")


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("https://example.org/köln/", "https://example.org/k%C3%B6ln/"),
        (
            "https://example.org/?q=köln#köln",
            "https://example.org/?q=k%C3%B6ln#k%C3%B6ln",
        ),
        ("https://exämple.org/", "https://xn--exmple-cua.org/"),
        ("https://straße.example.org/", "https://xn--strae-oqa.example.org/"),
        ("https://EXÄMPLE.org/", "https://xn--exmple-cua.org/"),
        (
            "https://user@exämple.org:8443/ö",
            "https://user@xn--exmple-cua.org:8443/%C3%B6",
        ),
        (
            "https://matrix.to/#/#room:example.org",
            "https://matrix.to/#/%23room:example.org",
        ),
        ("https://example.org/100%/", "https://example.org/100%25/"),
        ("https://example.org/%zz", "https://example.org/%25zz"),
        (
            "https://example.org/k%C3%B6ln/köln",
            "https://example.org/k%C3%B6ln/k%C3%B6ln",
        ),
        ("https://example.org/a\tb\nc", "https://example.org/a%09b%0Ac"),
        ("https://üser:p@ss@example.org/", "https://%C3%BCser:p%40ss@example.org/"),
    ),
)
def test_normalise_uri_fixes_invalid_uri(value, expected):
    assert not is_uri(value)

    result = exporters.normalise_uri(value)

    assert result == expected
    assert is_uri(result)
    assert exporters.normalise_uri(result) == result


@pytest.mark.parametrize(
    "template",
    (
        "https://example.org/a{}b",
        "https://example.org/?a{}b",
        "https://example.org/#a{}b",
    ),
)
@pytest.mark.parametrize(
    ("character", "escaped"),
    (
        (" ", "%20"),
        ("[", "%5B"),
        ("]", "%5D"),
        ("|", "%7C"),
        ("{", "%7B"),
        ("}", "%7D"),
        ("<", "%3C"),
        (">", "%3E"),
        ('"', "%22"),
        ("\\", "%5C"),
        ("^", "%5E"),
        ("`", "%60"),
    ),
)
def test_normalise_uri_escapes_forbidden_character(template, character, escaped):
    value = template.format(character)
    assert not is_uri(value)

    result = exporters.normalise_uri(value)

    assert result == template.format(escaped)
    assert is_uri(result)


@pytest.mark.parametrize(
    "value",
    (
        "https://example.org",
        "https://example.org/",
        "HTTPS://Example.ORG:8443/a%20b/%c3%b6;c=d?x=1&y=/?#frag/?",
        "https://example.org/?",
        "https://example.org/#",
        "https://example.org/-._~!$&'()*+,;=:@",
        "https://user:pass@example.org/",
        "https://xn--exmple-cua.org/",
        "http://example.org:/",
        "http://127.0.0.1:8000/",
        "http://[::1]:8000/",
        "http://[v1.fe80::a+en1]/",
        "file:///srv/slides.pdf",
        "mailto:orga@example.org",
        "urn:isbn:9780141036144",
    ),
)
def test_normalise_uri_keeps_valid_uri(value):
    assert is_uri(value)

    assert exporters.normalise_uri(value) == value


UNENCODABLE_HOST = f"{'ä' * 60}.example.org"


@pytest.mark.parametrize(
    "value",
    (
        "",
        "not a url",
        "/test/",
        "//example.org/",
        "example.org/a:b",
        "1https://example.org/",
        "https://exa mple.org/",
        "https://ex℀mple.org/",
        f"https://{UNENCODABLE_HOST}/",
        "https://example.org:port/",
        "https://a:b:c/",
        "https://[::1/",
        "https://[::1]x/",
        "https://[::g]/",
        "https://[fe80::1%25en0]/",
    ),
)
def test_normalise_uri_rejects_unfixable_url(value):
    assert exporters.normalise_uri(value) is None


def test_export_normalises_user_supplied_urls(client, event):
    with scopes_disabled():
        event.feature_flags["use_feedback"] = False
        event.save()
        Schedule2Settings.objects.create(
            event=event,
            website_url="https://exämple.org/",
            organizer_url="https://example.org/köln/",
            location_name="CCH",
            location_url="https://example.org/a|b",
            location_same_as="https://example.org/100%/\nhttps://example.org/valid",
            same_as="https://matrix.to/#/#room:example.org",
            part_of="https://example.org/[1]\nhttps://example.org/k%C3%B6ln/köln",
        )
        submission = schedule_session(event, None)
        add_resource(
            submission, link="https://example.org/{slides}", description="Slides"
        )
        speaker = make_speaker(event, "Ada")
        add_speaker(submission, speaker)
        answer(
            url_question(event, "Chat"),
            submission,
            "https://matrix.to/#/#room:example.org",
        )
        answer(
            url_question(event, "Website", target=QuestionTarget.SPEAKER),
            speaker,
            "https://exämple.org/ö?ö#ö",
        )
        release(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    conference = schedule["conference"]
    assert conference["url"] == "https://xn--exmple-cua.org/"
    assert conference["organizer"]["url"] == "https://example.org/k%C3%B6ln/"
    assert conference["location"] == {
        "name": "CCH",
        "url": "https://example.org/a%7Cb",
        "sameAs": ["https://example.org/100%25/", "https://example.org/valid"],
    }
    assert conference["sameAs"] == ["https://matrix.to/#/%23room:example.org"]
    assert conference["partOf"] == [
        "https://example.org/%5B1%5D",
        "https://example.org/k%C3%B6ln/k%C3%B6ln",
    ]
    (session,) = schedule["events"]
    assert session["links"] == [
        {"type": "ORIGIN", "url": session["url"]},
        {"url": "https://example.org/%7Bslides%7D", "title": "Slides"},
        {"url": "https://matrix.to/#/%23room:example.org", "title": "Chat"},
    ]
    (person,) = schedule["persons"]
    assert person["links"] == [
        {"url": "https://xn--exmple-cua.org/%C3%B6?%C3%B6#%C3%B6", "title": "Website"}
    ]
    assert schema_errors(response.json()) == []


def schedule_session_with_media(event):
    event.logo = "test/img/logo_abc1234.png"
    event.feature_flags["use_feedback"] = True
    event.save()
    submission = schedule_session(event, None)
    submission.image = "test/submissions/image_abc1234.png"
    submission.save()
    add_resource(submission, resource="test/res/slides.pdf", description="Slides")
    speaker = make_speaker(event, "Ada", avatar=True)
    add_speaker(submission, speaker)
    release(event)
    return submission, speaker


@override_settings(MEDIA_URL="https://exämple.org/m/")
def test_export_normalises_generated_urls(client, event):
    with scopes_disabled():
        event.display_settings["html_export_url"] = "https://exämple.org"
        submission, speaker = schedule_session_with_media(event)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    base = "https://xn--exmple-cua.org"
    assert schedule["baseUrl"] == f"{base}/test/schedule/"
    assert schedule["conference"]["logo"] == {
        "type": "Image",
        "url": f"{base}/m/test/img/logo_abc1234.png",
    }
    (session,) = schedule["events"]
    url = f"{base}/test/talk/{submission.code}/"
    assert session["url"] == url
    assert session["image"] == {
        "type": "Image",
        "url": f"{base}/m/test/submissions/image_abc1234.png",
    }
    assert session["links"] == [
        {"type": "ORIGIN", "url": url},
        {"type": "FEEDBACK", "url": f"{url}feedback/"},
    ]
    assert session["attachments"] == [
        {"url": f"{base}/m/test/res/slides.pdf", "title": "Slides"}
    ]
    (person,) = schedule["persons"]
    assert person == {
        "name": "Ada",
        "guid": speaker.guid,
        "url": f"{base}/test/speaker/{speaker.code}/",
        "avatar": {"type": "Image", "url": f"{base}/m/test/avatars/{speaker.code}.png"},
    }
    assert schema_errors(response.json()) == []


def test_export_url_falls_back_to_event_page_without_valid_website(
    client, released_event
):
    conference = conference_with_settings(
        client, released_event, website_url=f"https://{UNENCODABLE_HOST}/"
    )

    assert conference["url"] == "http://testserver/test/"


@override_settings(
    MEDIA_URL=f"https://{UNENCODABLE_HOST}/m/", SITE_URL=f"https://{UNENCODABLE_HOST}"
)
def test_export_drops_urls_without_valid_uri(client, event):
    broken = f"https://{UNENCODABLE_HOST}/"
    with scopes_disabled():
        event.display_settings["html_export_url"] = broken
        Schedule2Settings.objects.create(
            event=event,
            website_url=broken,
            organizer_url=broken,
            location_name="CCH",
            location_url=broken,
            location_same_as=broken,
            same_as=f"{broken}\nhttps://example.org/valid",
            part_of=broken,
        )
        submission, speaker = schedule_session_with_media(event)
        add_resource(submission, link=broken, description="Video")
        add_resource(submission, link="https://example.org/valid", description="")
        answer(url_question(event, "Repository"), submission, broken)
        answer(
            url_question(event, "Website", target=QuestionTarget.SPEAKER),
            speaker,
            broken,
        )
    assert exporters.is_valid_url(broken)

    response = client.get(EXPORT_PATH)

    schedule = response.json()["schedule"]
    assert "baseUrl" not in schedule
    conference = schedule["conference"]
    assert "url" not in conference
    assert "logo" not in conference
    assert conference["organizer"] == {
        "name": "superorganiser",
        "title": "Super Organiser",
    }
    assert conference["location"] == {"name": "CCH"}
    assert conference["sameAs"] == ["https://example.org/valid"]
    assert "partOf" not in conference
    (session,) = schedule["events"]
    assert "image" not in session
    assert session["links"] == [{"url": "https://example.org/valid"}]
    assert "attachments" not in session
    assert session["url"] is None
    (person,) = schedule["persons"]
    assert person == {"name": "Ada", "guid": speaker.guid}
