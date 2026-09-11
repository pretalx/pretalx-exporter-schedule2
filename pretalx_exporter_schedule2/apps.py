from django.apps import AppConfig
from django.utils.translation import gettext_lazy

from . import __version__


class PluginApp(AppConfig):
    name = "pretalx_exporter_schedule2"
    verbose_name = "Schedule2 exporter"

    class PretalxPluginMeta:
        name = gettext_lazy("Schedule2 exporter")
        author = "Tobias Kunze"
        description = gettext_lazy(
            "Data exports compatible with the schedule2 specification."
        )
        visible = True
        version = __version__
        category = "EXPORTER"
        settings_links = [
            (
                gettext_lazy("Settings"),
                "plugins:pretalx_exporter_schedule2:settings",
                {},
            )
        ]

    def ready(self):
        from . import signals  # noqa: PLC0415, F401
