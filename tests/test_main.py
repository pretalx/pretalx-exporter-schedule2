import re

import pytest
from django.urls import reverse
from django_scopes import scopes_disabled

from pretalx_exporter_schedule2.models import (
    Schedule2Settings,
    export_acronym,
    is_valid_acronym,
)

SETTINGS_URL_NAME = "plugins:pretalx_exporter_schedule2:settings"


@pytest.mark.django_db
def test_orga_can_access_settings(orga_client, event):
    response = orga_client.get(
        reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}), follow=True
    )
    assert response.status_code == 200


@pytest.mark.django_db
def test_orga_settings_page_renders_fieldsets(orga_client, event):
    response = orga_client.get(reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}))
    content = response.content.decode()
    for legend in ("Event", "Organiser", "Venue", "Linked data"):
        assert f"<legend>{legend}</legend>" in content
    assert "Defaults to the organiser name in pretalx (Super Organiser)." in content


@pytest.mark.django_db
def test_orga_can_save_settings(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    data = {
        "acronym": "democon-2026-summer",
        "keywords": "a, b",
        "website_url": "https://example.org/",
        "description_0": "Short description",
        "background_color": "#00ff00",
        "organizer_name": "CCC",
        "organizer_title": "Chaos Computer Club e.V.",
        "organizer_url": "https://ccc.de/",
        "location_name": "CCH",
        "location_address": "Congressplatz 1\n20355 Hamburg",
        "location_url": "https://cch.de/",
        "location_same_as": "https://www.wikidata.org/wiki/Q896114",
        "same_as": "https://www.wikidata.org/wiki/Q1",
        "part_of": "https://www.wikidata.org/wiki/Q2\nhttps://www.wikidata.org/wiki/Q3",
    }
    response = orga_client.post(url, data, follow=True)
    assert response.status_code == 200
    settings = Schedule2Settings.objects.get(event=event)
    for field, value in data.items():
        if field != "description_0":
            assert getattr(settings, field) == value
    assert settings.description.data == {"en": "Short description"}


@pytest.mark.django_db
@pytest.mark.parametrize("acronym", ("ab", "divoc-ptt", "36C3", "foo.bar"))
def test_orga_cannot_save_acronym_failing_schema_pattern(orga_client, event, acronym):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.post(url, {"acronym": acronym})
    assert response.status_code == 200
    assert response.context["form"].errors["acronym"]
    assert Schedule2Settings.objects.get(event=event).acronym == ""


@pytest.mark.django_db
def test_reviewer_cannot_access_settings(review_client, event):
    response = review_client.get(
        reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    )
    assert response.status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize(
    "field", ("location_address", "location_url", "location_same_as")
)
def test_orga_cannot_save_venue_details_without_name(orga_client, event, field):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.post(url, {field: "https://example.org/"})
    assert response.status_code == 200
    assert response.context["form"].errors[field]
    assert getattr(Schedule2Settings.objects.get(event=event), field) == ""


@pytest.mark.django_db
@pytest.mark.parametrize("field", ("same_as", "part_of", "location_same_as"))
def test_orga_cannot_save_invalid_uri_list(orga_client, event, field):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.post(
        url, {"location_name": "CCH", field: "https://example.org/\nnot a url\n"}
    )
    assert response.status_code == 200
    assert "not a url" in str(response.context["form"].errors[field])
    assert getattr(Schedule2Settings.objects.get(event=event), field) == ""


@pytest.mark.django_db
@pytest.mark.parametrize("color", ("green", "#00ff0", "00ff00", "#00ff00 "))
def test_orga_cannot_save_invalid_background_color(orga_client, event, color):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.post(url, {"background_color": color})
    assert response.status_code == 200
    assert response.context["form"].errors["background_color"]
    assert Schedule2Settings.objects.get(event=event).background_color == ""


@pytest.mark.django_db
def test_orga_settings_help_texts_show_actual_defaults(orga_client, event):
    response = orga_client.get(reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}))
    content = response.content.decode()
    assert f"Defaults to the event short form ({event.slug})." in content
    assert f"Defaults to {event.urls.base.full()}." in content


@pytest.mark.django_db
def test_orga_can_save_without_acronym_when_slug_fits(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.post(url, {"acronym": ""}, follow=True)
    assert response.status_code == 200
    assert "acronym" not in response.context["form"].errors


@pytest.mark.django_db
def test_orga_must_set_acronym_when_slug_fails_pattern(orga_client, event):
    with scopes_disabled():
        event.slug = "my-event"
        event.save()
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})

    page = orga_client.get(url).content.decode()
    assert "Your event short form (my-event) does not fit" in page

    response = orga_client.post(url, {"acronym": ""})
    assert response.context["form"].errors["acronym"]

    response = orga_client.post(url, {"acronym": "myevent"}, follow=True)
    assert "acronym" not in response.context["form"].errors
    assert Schedule2Settings.objects.get(event=event).acronym == "myevent"


MISSING_ACRONYM_TEXT = "does not fit the schedule2 rules for acronyms, so the schedule2 export is not available"


def alert_text(content):
    match = re.search(
        r'<div\s+class="alert alert-danger"\s+id="schedule2-missing-acronym"\s*>(.*?)</div>',
        content,
        re.DOTALL,
    )
    return match and " ".join(match.group(1).split())


@pytest.mark.django_db
def test_settings_page_warns_when_export_refused(orga_client, event):
    with scopes_disabled():
        event.slug = "my-event"
        event.save()

    response = orga_client.get(reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}))

    alert = alert_text(response.content.decode())
    assert alert
    assert "Your event short form (my-event)" in alert
    assert MISSING_ACRONYM_TEXT in alert


@pytest.mark.django_db
@pytest.mark.parametrize(("slug", "acronym"), (("test", ""), ("my-event", "myevent")))
def test_settings_page_without_warning_when_export_available(
    orga_client, event, slug, acronym
):
    with scopes_disabled():
        event.slug = slug
        event.save()
        Schedule2Settings.objects.create(event=event, acronym=acronym)

    response = orga_client.get(reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}))

    content = response.content.decode()
    assert response.status_code == 200
    assert alert_text(content) is None
    assert MISSING_ACRONYM_TEXT not in content


@pytest.mark.parametrize(
    ("value", "expected"),
    (
        ("", False),
        ("ab", False),
        ("My Event", False),
        ("my-event", False),
        ("myevent", True),
        ("democon-2026-summer", True),
    ),
)
def test_is_valid_acronym(value, expected):
    assert is_valid_acronym(value) is expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("slug", "stored", "expected"),
    (
        ("test", None, "test"),
        ("test", "", "test"),
        ("test", "My Event", "test"),
        ("test", "myevent", "myevent"),
        ("my-event", None, None),
        ("my-event", "", None),
        ("my-event", "My Event", None),
        ("my-event", "myevent", "myevent"),
    ),
)
def test_export_acronym(event, slug, stored, expected):
    with scopes_disabled():
        event.slug = slug
        event.save()
        if stored is not None:
            Schedule2Settings.objects.create(event=event, acronym=stored)
        assert export_acronym(event) == expected
