import os
from pathlib import Path

import pytest
import urllib3
from django_scopes import scopes_disabled

from pretalx import __version__ as pretalx_version
from pretalx.event.domain.plugins import disable_plugin
from pretalx.schedule.domain.release import freeze_schedule

from pretalx_exporter_schedule2 import __version__ as plugin_version

pytestmark = pytest.mark.django_db

SCHEMA_URL = "https://raw.githubusercontent.com/voc/schedule/schedule2/validator/json/schema2.json"
EXPORT_PATH = "/test/schedule/export/schedule2.json"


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
        "schedule": {"version": "v1"},
    }


def test_export_missing_when_plugin_inactive(client, released_event):
    with scopes_disabled():
        disable_plugin(released_event, "pretalx_exporter_schedule2")

    response = client.get(EXPORT_PATH)

    assert response.status_code == 404


def test_export_unreleased_schedule_versioned_wip(orga_client, event):
    response = orga_client.get(EXPORT_PATH)

    assert response.status_code == 200
    assert response.json()["schedule"] == {"version": "wip"}


def test_export_unreleased_schedule_hidden_from_public(client, event):
    response = client.get(EXPORT_PATH)

    assert response.status_code == 404
