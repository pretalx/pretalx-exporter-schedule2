import pytest
from django.urls import reverse

from pretalx_exporter_schedule2.models import Schedule2Settings

SETTINGS_URL_NAME = "plugins:pretalx_exporter_schedule2:settings"


@pytest.mark.django_db
def test_orga_can_access_settings(orga_client, event):
    response = orga_client.get(
        reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug}), follow=True
    )
    assert response.status_code == 200


@pytest.mark.django_db
def test_orga_can_save_settings(orga_client, event):
    url = reverse(SETTINGS_URL_NAME, kwargs={"event": event.slug})
    response = orga_client.post(
        url, {"acronym": "democon-2026-summer", "keywords": "a, b"}, follow=True
    )
    assert response.status_code == 200
    settings = Schedule2Settings.objects.get(event=event)
    assert settings.acronym == "democon-2026-summer"
    assert settings.keywords == "a, b"


@pytest.mark.django_db
@pytest.mark.parametrize("acronym", ("rc3", "divoc-ptt", "36C3", "foo.bar"))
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
