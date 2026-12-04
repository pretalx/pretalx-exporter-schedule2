import re

from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator, URLValidator
from django.db import models
from django.utils.translation import gettext_lazy as _
from i18nfield.fields import I18nTextField

ACRONYM_PATTERN = r"^[a-z0-9_-][a-z0-9_]{2,}(-2[0-9]{3}-[a-z]+)?$"
COLOR_PATTERN = r"^#([0-9A-Fa-f]{3}){1,2}$"


def is_valid_acronym(value):
    return bool(value) and re.fullmatch(ACRONYM_PATTERN, value) is not None


def export_acronym(event, settings=None):
    """Return the acronym for schedule2 exports, or None if there is none.

    We use the configured acronym if any, and fall back on the event slug
    if it fits the schedule2 acronym regex."""
    if settings is None:
        settings = Schedule2Settings.for_event(event)
    if settings and is_valid_acronym(settings.acronym):
        return settings.acronym
    if is_valid_acronym(event.slug):
        return event.slug
    return None


def split_lines(value):
    return [line.strip() for line in (value or "").splitlines() if line.strip()]


def validate_uri_list(value):
    validator = URLValidator()
    for line in split_lines(value):
        try:
            validator(line)
        except ValidationError:
            raise ValidationError(
                _("This is not a valid URL: %(value)s"),
                code="invalid",
                params={"value": line},
            ) from None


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
            "Identifies the event in schedule2 exports. Defaults to the event short form ({event_slug})."
        ),
    )
    keywords = models.CharField(
        max_length=500,
        blank=True,
        verbose_name=_("Keywords"),
        help_text=_('Separate keywords with commas, e.g. "security, hardware, art".'),
    )
    website_url = models.URLField(
        blank=True,
        verbose_name=_("Website"),
        help_text=_("URL to the conference public website. Defaults to {event_url}."),
    )
    description = I18nTextField(
        null=True,
        blank=True,
        verbose_name=_("Description"),
        help_text=_("Defaults to the landing page text of your event."),
    )
    background_color = models.CharField(
        max_length=7,
        blank=True,
        validators=[RegexValidator(COLOR_PATTERN)],
        verbose_name=_("Background colour"),
        help_text=_("Provide a hex value like #00ff00."),
    )
    organizer_name = models.CharField(
        max_length=190,
        blank=True,
        verbose_name=_("Short name"),
        help_text=_(
            "Short name or acronym of the organisation hosting the conference. Defaults to the organiser short form in pretalx ({organiser_slug})."
        ),
    )
    organizer_title = models.CharField(
        max_length=190,
        blank=True,
        verbose_name=_("Full name"),
        help_text=_(
            "Full name of the organisation hosting the conference. Defaults to the organiser name in pretalx ({organiser_name})."
        ),
    )
    organizer_url = models.URLField(
        blank=True,
        verbose_name=_("Website"),
        help_text=_("URL to the website of the organisation."),
    )
    location_name = models.CharField(
        max_length=190,
        blank=True,
        verbose_name=_("Name"),
        help_text=_(
            "Name of the venue. Required if you fill in any other venue information."
        ),
    )
    location_address = models.TextField(blank=True, verbose_name=_("Address"))
    location_url = models.URLField(
        blank=True,
        verbose_name=_("Website"),
        help_text=_("URL to the website of the venue."),
    )
    location_same_as = models.TextField(
        blank=True,
        validators=[validate_uri_list],
        verbose_name=_("Linked data URLs"),
        help_text=_(
            "URLs identifying the venue elsewhere, e.g. on Wikidata or OpenStreetMap. Enter one URL per line."
        ),
    )
    same_as = models.TextField(
        blank=True,
        validators=[validate_uri_list],
        verbose_name=_("Alternate URLs"),
        help_text=_(
            "Alternate URIs identifying this conference, e.g. on Wikidata. Enter one URL per line."
        ),
    )
    part_of = models.TextField(
        blank=True,
        validators=[validate_uri_list],
        verbose_name=_("Part of"),
        help_text=_(
            "URIs identifying the parent conference/series/etc. Enter one URL per line."
        ),
    )

    def __str__(self):
        return f"Schedule2Settings(event={self.event})"

    @classmethod
    def for_event(cls, event):
        return cls.objects.filter(event=event).first()
