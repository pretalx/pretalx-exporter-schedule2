from django.urls import re_path

from pretalx.event.models.event import SLUG_REGEX

from .views import Schedule2SettingsView

urlpatterns = [
    re_path(
        rf"^orga/event/(?P<event>{SLUG_REGEX})/settings/p/pretalx_exporter_schedule2/$",
        Schedule2SettingsView.as_view(),
        name="settings",
    )
]
