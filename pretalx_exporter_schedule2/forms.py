from i18nfield.forms import I18nModelForm

from .models import Schedule2Settings


class Schedule2SettingsForm(I18nModelForm):
    def __init__(self, *args, event=None, **kwargs):
        self.instance, _ = Schedule2Settings.objects.get_or_create(event=event)
        super().__init__(*args, **kwargs, instance=self.instance, locales=event.locales)

    class Meta:
        model = Schedule2Settings
        fields = ("acronym", "keywords")
        widgets = {}
