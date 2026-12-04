import datetime as dt
import json
import os
import uuid
from itertools import pairwise
from pathlib import Path

import jsonschema
import pytest
import urllib3
from django.test import override_settings
from django.utils.timezone import make_aware
from django_scopes import scopes_disabled
from referencing import Registry
from referencing.exceptions import Unresolvable

from pretalx import __version__ as pretalx_version
from pretalx.event.domain.plugins import disable_plugin
from pretalx.schedule.domain.release import freeze_schedule
from pretalx.schedule.enums import SlotType
from pretalx.schedule.models import Room, TalkSlot
from pretalx.submission.enums import SubmissionStates
from pretalx.submission.models import Submission, Track

from pretalx_exporter_schedule2 import __version__ as plugin_version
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
            "plugin": {
                "name": "pretalx-exporter-schedule2",
                "version": plugin_version,
                "url": "https://github.com/pretalx/pretalx-exporter-schedule2",
            },
        },
        "schedule": {
            "version": "v1",
            "state": "PUBLISHED",
            "conference": {
                "acronym": "test",
                "title": "Fancy testevent",
                "start": f"{released_event.date_from.isoformat()}T04:00:00+00:00",
                "end": f"{(released_event.date_to + dt.timedelta(days=1)).isoformat()}T04:00:00+00:00",
                "timeZone": {"name": "UTC"},
                "colors": {"primary": "#3aa57c"},
                "url": "http://testserver/test/",
                "languages": ["en"],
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


@pytest.mark.parametrize("slug", ("ab", "my-event"))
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
    assert conference["days"][0]["start"] == conference["start"]
    assert conference["days"][0]["end"] == conference["end"]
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
    assert days[0]["start"] == conference["start"]
    assert days[-1]["end"] == conference["end"]
    validate_conference_field(response.json(), "days")


def test_export_fails_full_schema_only_on_missing_required_fields(
    client, released_event
):
    response = client.get(EXPORT_PATH)

    # Assert current partial state of implementation
    errors = sorted(error.message for error in VALIDATOR.iter_errors(response.json()))
    assert errors == [
        "'events' is a required property",
        "'persons' is a required property",
    ]


def test_export_wip_fails_full_schema_only_on_missing_events(orga_client, event):
    response = orga_client.get(EXPORT_PATH)

    errors = sorted(error.message for error in VALIDATOR.iter_errors(response.json()))
    assert errors == ["'events' is a required property"]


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
    start = make_aware(
        dt.datetime.combine(event.date_from, dt.time(hour=start_hour)), event.tz
    )
    TalkSlot.objects.create(
        submission=submission,
        schedule=event.wip_schedule,
        room=room,
        start=start,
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


def schedule_break(event, room, *, start_hour=13):
    start = make_aware(
        dt.datetime.combine(event.date_from, dt.time(hour=start_hour)), event.tz
    )
    TalkSlot.objects.create(
        schedule=event.wip_schedule,
        room=room,
        slot_type=SlotType.BREAK,
        start=start,
        end=start + dt.timedelta(minutes=30),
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
    assert list(schedule)[:3] == ["version", "state", "conference"]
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
    errors = sorted(error.message for error in VALIDATOR.iter_errors(data))
    assert errors == [
        "'events' is a required property",
        "'persons' is a required property",
    ]


@pytest.mark.parametrize("value", ("draft", "CANCELED", ""))
def test_schedule_state_enum_is_enforced(value):
    with pytest.raises(jsonschema.ValidationError):
        validate_schedule_field({"schedule": {"state": value}}, "state")
