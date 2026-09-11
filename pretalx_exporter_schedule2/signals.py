from django.dispatch import receiver
from django.urls import reverse

from pretalx.common.signals import register_data_exporters
from pretalx.orga.signals import nav_event_settings


@receiver(nav_event_settings)
def pretalx_exporter_schedule2_settings(sender, request, **kwargs):
    return [
        {
            "label": "Schedule2 export",
            "url": reverse(
                "plugins:pretalx_exporter_schedule2:settings",
                kwargs={"event": request.event.slug},
            ),
            "active": request.resolver_match.url_name
            == "plugins:pretalx_exporter_schedule2:settings",
        }
    ]


@receiver(register_data_exporters)
def register_data_exporter(sender, **kwargs):
    from .exporters import Schedule2Exporter  # noqa: PLC0415

    return Schedule2Exporter
