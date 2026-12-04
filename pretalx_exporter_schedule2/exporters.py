import datetime as dt
import ipaddress
import json
import re
import uuid
from collections import defaultdict
from urllib.parse import quote, urljoin

import idna
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import Q
from django.utils.functional import cached_property
from django.utils.timezone import make_aware
from django.utils.translation import gettext, override
from django.utils.translation import gettext_lazy as _
from i18nfield.utils import I18nJSONEncoder

from pretalx import __version__ as pretalx_version
from pretalx.agenda.rules import is_agenda_visible
from pretalx.common.models.settings import GlobalSettings
from pretalx.common.text.xml import strip_control_characters_deep
from pretalx.schedule.domain.queries.schedule import DAY_START_HOUR
from pretalx.schedule.interfaces.exporters import ScheduleData
from pretalx.submission.domain.queries.question import (
    public_speaker_answer_filter,
    public_submission_answer_filter,
)
from pretalx.submission.enums import QuestionTarget, QuestionVariant
from pretalx.submission.models import Answer

from . import __version__ as plugin_version
from .localization import language_code, localization_map
from .models import Schedule2Settings, export_acronym, split_lines

SCHEMA_VERSION = "beta-1"


def day_boundary(event, date, hour=DAY_START_HOUR):
    return make_aware(dt.datetime.combine(date, dt.time(hour=hour)), event.tz)


def track_slug(track):
    # Bare PK may be too short as track slug, and names can change, which slugs must not.
    # We throw in a prefix I guess.
    return f"track-{track.pk}"


def room_slug(room):
    # Same as track slug
    return f"room-{room.pk}"


def schedule_state(schedule):
    if not schedule.version:
        return "DRAFT"
    if schedule == schedule.event.current_schedule:
        return "PUBLISHED"
    return "ARCHIVED"


def by_position(obj):
    return (obj.position is None, obj.position, obj.pk)


def is_valid_url(value):
    try:
        URLValidator()(value)
    except ValidationError:
        return False
    return True


URI_PARTS = re.compile(
    r"([A-Za-z][A-Za-z0-9+.-]*):(?://([^/?#]*))?([^#]*)(?:#(.*))?", re.DOTALL
)
AUTHORITY_PARTS = re.compile(r"(?:(.*)@)?(\[[^\]]*\]|[^:]*)(:[0-9]*)?", re.DOTALL)
URI_HOST = re.compile(
    r"(?:[A-Za-z0-9._~!$&'()*+,;=-]|%[0-9A-Fa-f]{2})*"
    r"|\[v[0-9A-Fa-f]+\.[A-Za-z0-9._~!$&'()*+,;=:-]+\]"
)
URI_UNSAFE = re.compile(r"[^A-Za-z0-9._~!$&'()*+,;=:@/?%-]|%(?![0-9A-Fa-f]{2})")


def percent_encode(value):
    return URI_UNSAFE.sub(lambda match: quote(match.group(), safe=""), value)


def is_ipv6_literal(host):
    try:
        ipaddress.IPv6Address(host[1:-1])
    except ValueError:
        return False
    # ipaddress accepts zone identifiers, RFC 3986 does not.
    return "%" not in host


def normalise_uri(value):
    """Return the URL as a valid RFC 3986 URI, or None if there is no way
    to turn it into one."""
    if not (match := URI_PARTS.fullmatch(value)):
        return None
    scheme, authority, path_and_query, fragment = match.groups()
    result = f"{scheme}:"
    if authority is not None:
        if not (match := AUTHORITY_PARTS.fullmatch(authority)):
            return None
        userinfo, host, port = match.groups()
        if not host.isascii():
            try:
                host = idna.encode(host, uts46=True).decode()
            except UnicodeError:
                return None
        if not (URI_HOST.fullmatch(host) or is_ipv6_literal(host)):
            return None
        result += "//"
        if userinfo is not None:
            result += percent_encode(userinfo).replace("@", "%40") + "@"
        result += host + (port or "")
    result += percent_encode(path_and_query)
    if fragment is not None:
        result += "#" + percent_encode(fragment)
    return result


def normalise_uris(values):
    return [uri for value in values if (uri := normalise_uri(value))]


def normalise_references(references):
    return [
        reference | {"url": url}
        for reference in references
        if (url := normalise_uri(reference["url"]))
    ]


def image(url):
    if url := normalise_uri(url):
        return {"type": "Image", "url": url}


class Schedule2Exporter(ScheduleData):
    requires_released_schedule = False
    public = True
    icon = "{ }"
    cors = "*"
    with_resources = True
    with_breaks = True
    filename_identifier = "schedule2"
    extension = "json"
    content_type = "application/json"

    @property
    def verbose_name(self):
        return _("JSON (schedule2)")

    @cached_property
    def settings(self):
        return Schedule2Settings.for_event(self.event) or Schedule2Settings(
            event=self.event
        )

    @cached_property
    def acronym(self):
        return export_acronym(self.event, self.settings)

    @property
    def is_available(self):
        return super().is_available and self.acronym is not None

    def _get_conference(self):
        conference = {
            "acronym": self.acronym,
            "title": self.event.name.localize(self.event.locale),
        }
        if description := localization_map(
            self.settings.description
        ) or localization_map(self.event.landing_page_text):
            conference["description"] = description
        conference["start"] = day_boundary(
            self.event, self.event.date_from, hour=0
        ).isoformat()
        conference["end"] = day_boundary(
            self.event, self.event.date_to + dt.timedelta(days=1), hour=0
        ).isoformat()
        conference["timeZone"] = {"name": self.event.timezone}
        if self.event.logo and (logo := image(self._absolute_url(self.event.logo.url))):
            conference["logo"] = logo
        if location := self._get_location():
            conference["location"] = location
        conference["colors"] = {"primary": self.event.visible_primary_color}
        if self.settings.background_color:
            conference["colors"]["background"] = self.settings.background_color
        if keywords := [
            keyword.strip()
            for keyword in self.settings.keywords.split(",")
            if keyword.strip()
        ]:
            conference["keywords"] = keywords
        if url := normalise_uri(self.settings.website_url) or normalise_uri(
            self.event.urls.base.full()
        ):
            conference["url"] = url
        codes = (language_code(locale) for locale in self.event.content_locales)
        if languages := [code for code in dict.fromkeys(codes) if code]:
            conference["languages"] = languages
        defaults = {"theme": "light"}
        if language := language_code(self.event.locale):
            defaults["language"] = language
        conference["organizer"] = self._get_organizer()
        if same_as := normalise_uris(split_lines(self.settings.same_as)):
            conference["sameAs"] = same_as
        if part_of := normalise_uris(split_lines(self.settings.part_of)):
            conference["partOf"] = part_of
        conference["defaults"] = defaults
        if tracks := self._get_tracks():
            conference["tracks"] = tracks
        if rooms := self._get_rooms():
            conference["rooms"] = rooms
        conference["days"] = self._get_days()
        return conference

    def _get_location(self):
        if not self.settings.location_name:
            return None
        location = {
            "name": self.settings.location_name,
            "address": self.settings.location_address,
            "url": normalise_uri(self.settings.location_url),
            "sameAs": normalise_uris(split_lines(self.settings.location_same_as)),
        }
        return {key: value for key, value in location.items() if value}

    def _get_organizer(self):
        organizer = {
            "name": self.settings.organizer_name or self.event.organiser.slug,
            "title": self.settings.organizer_title
            or self.event.organiser.name.localize(self.event.locale),
            "url": normalise_uri(self.settings.organizer_url),
        }
        return {key: value for key, value in organizer.items() if value}

    def _get_tracks(self):
        if not self.event.get_feature_flag("use_tracks"):
            return []
        tracks = {
            talk.submission.track
            for day in self.data
            for room in day["rooms"]
            for talk in room["talks"]
            if talk.submission and talk.submission.track
        }
        result = []
        for track in sorted(tracks, key=by_position):
            data = {
                "name": track.name.localize(self.event.locale),
                "slug": track_slug(track),
            }
            if track.color:
                data["colors"] = {"light": track.color, "dark": track.color}
            result.append(data)
        return result

    def _get_rooms(self):
        rooms = {
            talk.room
            for day in self.data
            for room in day["rooms"]
            for talk in room["talks"]
        }
        result = []
        for room in sorted(rooms, key=by_position):
            data = {
                "name": room.name.localize(self.event.locale),
                "guid": str(room.uuid),
                "slug": room_slug(room),
            }
            if description := localization_map(room.description):
                data["description"] = description
            if room.capacity is not None:
                data["capacity"] = room.capacity
            result.append(data)
        return result

    def _get_days(self):
        days = []
        for index in range(1, self.event.duration + 1):
            date = self.event.date_from + dt.timedelta(days=index - 1)
            days.append(
                {
                    "index": index,
                    "date": date.isoformat(),
                    "start": day_boundary(self.event, date).isoformat(),
                    "end": day_boundary(
                        self.event, date + dt.timedelta(days=1)
                    ).isoformat(),
                }
            )
        return days

    def _local_isoformat(self, value):
        return value.astimezone(self.event.tz).isoformat()

    @cached_property
    def instance_identifier(self):
        return GlobalSettings().get_instance_identifier()

    @cached_property
    def is_schedule_public(self):
        return is_agenda_visible(None, self.event)

    def _absolute_url(self, url):
        return urljoin(self.metadata["base_url"], url)

    def _room_reference(self, room):
        return {
            "guid": str(room.uuid),
            "slug": room_slug(room),
            "name": room.name.localize(self.event.locale),
        }

    def _get_session(self, slot):
        submission = slot.submission
        data = {"guid": str(slot.uuid), "code": submission.code}
        if submission.image and (
            session_image := image(self._absolute_url(submission.image.url))
        ):
            data["image"] = session_image
        data |= {
            "start": self._local_isoformat(slot.start),
            "end": self._local_isoformat(slot.real_end),
            "room": self._room_reference(slot.room),
            "url": normalise_uri(submission.urls.public.full()),
            "title": submission.title,
            "subtitle": None,
        }
        if self.event.get_feature_flag("use_tracks") and submission.track:
            data["track"] = {"slug": track_slug(submission.track)}
        # Placeholder until submission types can be mapped to schedule2 types (#5).
        data["type"] = "OTHER"
        language = language_code(submission.content_locale)
        data["languages"] = [language] if language else None
        data["abstract"] = submission.abstract or None
        if submission.description:
            data["description"] = submission.description
        data["participants"] = self._get_participants(submission)
        resources = sorted(submission.public_resources, key=lambda res: res.pk)
        data["links"] = self._get_links(submission, resources)
        if attachments := self._get_attachments(resources):
            data["attachments"] = attachments
        return data

    def _get_links(self, submission, resources):
        links = []
        if self.is_schedule_public:
            links.append({"type": "ORIGIN", "url": submission.urls.public.full()})
            if self.event.get_feature_flag("use_feedback"):
                links.append(
                    {"type": "FEEDBACK", "url": submission.urls.feedback.full()}
                )
        for resource in resources:
            if not resource.link:
                continue
            link = {"url": resource.link}
            if resource.description:
                link["title"] = resource.description
            links.append(link)
        return (
            normalise_references(links) + self.answer_links["submission"][submission.pk]
        )

    @cached_property
    def answer_links(self):
        """Public URL field answers of all exported sessions and speakers as
        links, keyed by target and then by submission or speaker profile pk."""
        submissions = {
            slot.submission.pk: slot.submission
            for slot in self.slots
            if slot.submission_id
        }
        speakers = {
            speaker.pk
            for submission in submissions.values()
            for speaker in submission.sorted_speakers
        }
        # Speaker profiles are per event, so filtering by
        # profile only finds answers given for this event.
        answers = (
            Answer.objects.filter(
                (public_submission_answer_filter() & Q(submission__in=submissions))
                | (public_speaker_answer_filter() & Q(speaker__in=speakers)),
                question__variant=QuestionVariant.URL,
            )
            .select_related("question")
            .order_by("question__position", "question__pk", "pk")
        )
        result = {"submission": defaultdict(list), "speaker": defaultdict(list)}
        for answer in answers:
            if not (
                is_valid_url(answer.answer) and (url := normalise_uri(answer.answer))
            ):
                continue
            link = {
                "url": url,
                "title": answer.question.question.localize(self.event.locale),
            }
            if answer.question.target == QuestionTarget.SPEAKER:
                result["speaker"][answer.speaker_id].append(link)
            else:
                result["submission"][answer.submission_id].append(link)
        return result

    def _get_attachments(self, resources):
        attachments = []
        for resource in resources:
            if resource.link:
                continue
            attachment = {"url": self._absolute_url(resource.resource.url)}
            if resource.description:
                attachment["title"] = resource.description
            attachments.append(attachment)
        return normalise_references(attachments)

    def _get_break(self, slot):
        title = slot.description.localize(self.event.locale) if slot.description else ""
        if not title:
            with override(self.event.locale):
                title = gettext("Break")
        return {
            "type": "BREAK",
            "title": title,
            "guid": str(uuid.uuid5(self.instance_identifier, f"break:{slot.pk}")),
            "start": self._local_isoformat(slot.start),
            "end": self._local_isoformat(slot.real_end),
            "room": self._room_reference(slot.room),
        }

    @cached_property
    def slots(self):
        return sorted(
            (
                talk
                for day in self.data
                for room in day["rooms"]
                for talk in room["talks"]
            ),
            key=lambda talk: (talk.start, by_position(talk.room)),
        )

    def _get_events(self):
        return [
            self._get_session(slot) if slot.submission_id else self._get_break(slot)
            for slot in self.slots
        ]

    def _display_name(self, speaker):
        with override(self.event.locale):
            return speaker.get_display_name()

    def _get_participants(self, submission):
        # No role until #6
        return [
            {"name": self._display_name(speaker), "guid": speaker.guid}
            for speaker in submission.sorted_speakers
        ]

    def _get_person(self, speaker):
        data = {"name": self._display_name(speaker), "guid": speaker.guid}
        if self.is_schedule_public and (
            url := normalise_uri(speaker.urls.public.full())
        ):
            data["url"] = url
        if speaker.biography:
            data["biography"] = speaker.biography
        if (
            speaker.avatar_url
            and self.event.cfp.request_avatar
            and (avatar := image(speaker.get_avatar_url()))
        ):
            data["avatar"] = avatar
        if links := self.answer_links["speaker"][speaker.pk]:
            data["links"] = links
        return data

    def _get_persons(self):
        speakers = {
            speaker.guid: speaker
            for slot in self.slots
            if slot.submission_id
            for speaker in slot.submission.sorted_speakers
        }
        return [self._get_person(speaker) for speaker in speakers.values()]

    def _get_schedule(self):
        schedule = {
            "version": self.schedule.version or "wip",
            "state": schedule_state(self.schedule),
        }
        if base_url := normalise_uri(self.event.urls.schedule.full()):
            schedule["baseUrl"] = base_url
        schedule |= {
            "conference": self._get_conference(),
            "events": self._get_events(),
            "persons": self._get_persons(),
        }
        return schedule

    def get_data(self, **kwargs):
        return json.dumps(
            {
                "$schema": "https://c3voc.de/schema/schedule2",
                "generator": {
                    "name": "pretalx",
                    "version": pretalx_version,
                    "url": "https://github.com/pretalx/pretalx",
                    "schema_version": SCHEMA_VERSION,
                    "plugin": {
                        "name": "pretalx-exporter-schedule2",
                        "version": plugin_version,
                        "url": "https://github.com/pretalx/pretalx-exporter-schedule2",
                    },
                },
                "schedule": strip_control_characters_deep(self._get_schedule()),
            },
            cls=I18nJSONEncoder,
        )
