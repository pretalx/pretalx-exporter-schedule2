import re

from django import forms
from django.utils.translation import gettext_lazy as _
from i18nfield.forms import I18nModelForm

from pretalx.common.forms.fields import ColorField

from .models import ACRONYM_PATTERN, Schedule2Settings

FIELDSETS = (
    (
        _("Event"),
        ("acronym", "keywords", "website_url", "description", "background_color"),
    ),
    (_("Organiser"), ("organizer_name", "organizer_title", "organizer_url")),
    (
        _("Venue"),
        ("location_name", "location_address", "location_url", "location_same_as"),
    ),
    (_("Linked data"), ("same_as", "part_of")),
)
LOCATION_DETAIL_FIELDS = ("location_address", "location_url", "location_same_as")


class Schedule2SettingsForm(I18nModelForm):
    def __init__(self, *args, event=None, **kwargs):
        self.instance, _created = Schedule2Settings.objects.get_or_create(event=event)
        super().__init__(*args, **kwargs, instance=self.instance, locales=event.locales)
        if re.fullmatch(ACRONYM_PATTERN, event.slug):
            self._format_help_text("acronym", event_slug=event.slug)
        else:
            self.fields["acronym"].required = True
            self.fields["acronym"].help_text = _(
                "Identifies the event in schedule2 exports. Your event short form ({event_slug}) does not fit the schedule2 rules for acronyms (lowercase letters, digits and underscores, at least three characters), so you need to set an acronym here."
            ).format(event_slug=event.slug)
        self._format_help_text("website_url", event_url=event.urls.base.full())
        organiser = event.organiser
        for name in ("organizer_name", "organizer_title"):
            field = self.fields[name]
            field.help_text = str(field.help_text).format(
                organiser_slug=organiser.slug,
                organiser_name=organiser.name.localize(event.locale),
            )

    def _format_help_text(self, name, **kwargs):
        field = self.fields[name]
        field.help_text = str(field.help_text).format(**kwargs)

    @property
    def fieldsets(self):
        return [(legend, [self[name] for name in names]) for legend, names in FIELDSETS]

    def clean(self):
        data = super().clean()
        if not data.get("location_name"):
            for name in LOCATION_DETAIL_FIELDS:
                if data.get(name):
                    self.add_error(
                        name, _("Please also provide the name of the venue.")
                    )
        return data

    class Meta:
        model = Schedule2Settings
        fields = [name for _legend, names in FIELDSETS for name in names]
        field_classes = {"background_color": ColorField}
        widgets = {
            "location_address": forms.Textarea(attrs={"rows": 3}),
            "location_same_as": forms.Textarea(attrs={"rows": 3}),
            "same_as": forms.Textarea(attrs={"rows": 3}),
            "part_of": forms.Textarea(attrs={"rows": 3}),
        }
