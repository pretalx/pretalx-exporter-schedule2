from django.core.validators import RegexValidator
from django.db import models
from django.utils.translation import gettext_lazy as _

ACRONYM_PATTERN = r"^[a-z0-9_-][a-z0-9_]{2,}(-2[0-9]{3}-[a-z]+)?$"


class Schedule2Settings(models.Model):
    event = models.OneToOneField(
        to="event.Event",
        on_delete=models.CASCADE,
        related_name="pretalx_exporter_schedule2_settings",
    )
    acronym = models.CharField(
        max_length=50,
        blank=True,
        validators=[RegexValidator(ACRONYM_PATTERN)],
        verbose_name=_("Acronym"),
        help_text=_(
            "Identifies the event in schedule2 exports. Defaults to the event short form. You have to set this to an override value if your event short form contains a dot or hyphen, as schedule2 does not permit these in its acronym field."
        ),
    )
    keywords = models.CharField(
        max_length=500,
        blank=True,
        verbose_name=_("Keywords"),
        help_text=_('Separate keywords with commas, e.g. "security, hardware, art".'),
    )

    def __str__(self):
        return f"Schedule2Settings(event={self.event})"

    @classmethod
    def for_event(cls, event):
        return cls.objects.filter(event=event).first()
