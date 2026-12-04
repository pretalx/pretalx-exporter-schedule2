pretalx Schedule2 plugin
========================

.. image:: https://img.shields.io/pypi/v/pretalx-exporter-schedule2.svg
   :target: https://pypi.org/project/pretalx-exporter-schedule2/
   :alt: PyPI version

This is a plugin for `pretalx`_, providing schedule exports for the `schedule2`_ export format.

Caveats: Export format compatibility
------------------------------------

There are a lot of ways in which the schedule2 export format and pretalx data do not fit well. This plugin tries to work around some of them, but others are simply out of scope.

General limitations
~~~~~~~~~~~~~~~~~~~

- pretalx stores a lot of content as Markdown, and for now, this plugin provides content in the exporter as Markdown rather than as HTML. However, Markdown renderers are notoriously inconsistent, so chances are that consumers of the export will render content differently than pretalx would. This isn't a shortcoming in pretalx or schedule2, just the world we choose to live in.

Additional settings
~~~~~~~~~~~~~~~~~~~

Some fields in the schedule2 export format are not present in pretalx at all, or are present but might be better off tailored to the export's consumers:

- The short form of the event name used in the URL (``conference.acronym`` in the export) has a lot of restrictions [#acronym]_ in schedule2 that it does not have in pretalx. If your pretalx event short form does not meet schedule2 requirements, you must configure a conference acronym before able to export your schedule.
- schedule2 includes fields that pretalx does not have. The following fields are instead offered as exporter settings:
    - Organiser fields: name, short form, URL (name and short form fall back to the pretalx organiser)
    - Event keywords
    - Main event website
    - Venue: name, address, URLs
    - Background colour
    - Description (defaults to landing page text, but offered as setting as that is probably not the text users want to export)

.. image:: https://raw.githubusercontent.com/pretalx/pretalx-exporter-schedule2/main/assets/settings.png
   :alt: The schedule2 settings page, with the sections Event, Organiser, Venue and Linked data
   :width: 720px

.. [#acronym] In schedule2, ``conference.acronym`` must be at least three characters long (pretalx ones may be shorter), and must not contain dots, which is permitted in pretalx short forms. schedule2 acronyms also may ONLY contain hyphens in the very beginning *or* when surrounding a four-digit year number (ie starting with "2"), which in turn must be followed by more letters. So e.g. "democon-2026-workshops" would be permitted, but "democon-2026" (a very common pretalx naming scheme) would be rejected.

Limitations in pretalx
~~~~~~~~~~~~~~~~~~~~~~

These are fields or settings that pretalx does not have, and that the plugin does not currently support:

- Track colours can be exported as ``tracks.colors.light`` and ``tracks.colors.dark``. Tracks in pretalx have a single colour meant to work well in light and dark mode, so the exporter sets this colour in both slots.
- ``conference.defaults.theme`` is always ``light``, as pretalx public pages have no dark mode. If you want consumers of your export to use dark mode, please edit the exported file.
- schedule2 requires a slug (that is, a short form used in URLs) for tracks and allows one for rooms. These values are meant to be stable, i.e. should not be changed even when the name of the track or room is updated. As these values can change in pretalx, we cannot use them to derive the slug, so the exporter uses the internal ID with a prefix (to meet length requirements), e.g. ``track-<internal-ID>``.
- For rooms, schedule2 contains fields for ``type``, ``stream``, ``features``, and ``parent``, which pretalx does not support.
- Breaks in pretalx have no permanent identity, so the ``guid`` of a break will change with every schedule release.
- pretalx does not include cancelled sessions in its public schedule, so including them in the exporter would be a change in visible information. For this reason, pretalx does not export cancelled sessions even though the exporter format offers an option for it.
- The schedule2 format has an optional ``type`` field on session attachments (uploaded files) and links. The exporter splits public session resources between these two (as resources can be either an uploaded file or a URL). As pretalx does not have a ``type`` field on resources, the type is always omitted from the export for attachments and resource-based links.
- All sessions are exported with ``type`` ``OTHER`` for now, as pretalx session types are organiser-defined and do not directly map the schedule2 session types.
- pretalx has no speaker roles yet (upcoming!), so ``events[].participants[].role`` is always omitted.
- The ``schedule.version`` string is required even when the schedule is in ``DRAFT`` state. As pretalx only sets a version name upon schedule release, the version name for any draft schedule will always be ``wip`` (a pretalx convention also used in URLs). This means that consumers must not rely on schedules not changing if they consume ``DRAFT`` / unreleased schedules.

Limitations in schedule2
~~~~~~~~~~~~~~~~~~~~~~~~

- Many places in pretalx permit you to configure a text in multiple languages, e.g. the conference title or track names. The schedule2 spec accepts multi-language strings in some places, but not in all of them. Where multi-language strings are not accepted, the exporter will use the event's default language. There is currently no way for a consumer of the export data to get these values in other languages. This concerns:
      * the event name
      * track names
      * room names
      * break titles (and as break titles are required in schedule2, but not in pretalx, untitled breaks will be titled "Break" in the primary event language)
- When defining a language (e.g. when outputting multi-language content or listing ``conference.languages``), schedule2 permits only two-letter keys, so users of the export cannot distinguish between e.g. ``zh-hans`` vs ``zh-hant`` or ``pt-br`` vs ``pt-pt``. This is probably not relevant to the main consumers of schedule2. This also excludes use of any three-letter language codes, which are omitted in the export. This (as well as the point above) means that schedule2 cannot be used as a roundtrip format for pretalx data.
- ``conference.timeZone.name`` does not allow a bunch of timezone names like ``US/Pacific``. As specifying the timezone is pretty critical to a schedule export, this exporter will include the timezone name even if it will break the export format validator.
- schedule2 specifies the person (e.g. speaker) ``guid`` value as "generated from email address via ``uuid5(NS_URL, 'acct:user@domain.tld')``". This would allow anybody to confirm a speaker's email address if they already have a good guess (or the patience to grind through guesses). For this reason, this exporter intentionally deviates from the spec and instead uses a GUID that is unique per speaker and pretalx instance, and generated from the speaker ID instead. The downside is that this does not permit easy matching/merging of speakers across instances, but we believe that protecting a speaker's account address is more important in this case.
- schedule2 provides no way to mark a single session as not to be recorded, as recording settings only exist per room. Session objects do not permit additional fields, so we cannot expose the "do not record" flag in the export. For this reason, schedule2 exports MUST NOT be used to round-trip data between pretalx instances, as important information would be lost.
- Any public custom fields are not included in the export, as they cannot map cleanly to fields in the export, and the export may not include additional session or speaker fields. In order to make at least some of them available, the export includes any custom field of type "URL" in the link list of sessions/speakers.
- Person objects are limited to the listed keys, and there is no way to add more information. pretalx provides a stable GUID for exports, but uses its own IDs in all other places, e.g. in the API and in URLs. If a consumer needs a speaker’s pretalx ID, e.g. to retrieve missing data from the API, they must parse the URL, which has the pretalx speaker ID as the last path segment.

Open questions
~~~~~~~~~~~~~~

As the spec is still in beta, there are some open questions that we expect to resolve once a schema is finalised. Tracking here just so we make sure to implement the changes as they are made / documented:

- The reason for the strict acronym restrictions in schedule2, vs just requiring a character set that is permitted in a URL without escaping, is not clear.
- It’s not entirely clear what ``conference.start`` and ``conference.end`` mean, as they could refer to the start and end *date* or the start of the first session and the end of the last session.
- ``generator`` silently permits additional fields, which this exporter uses to store this plugin's version and name at ``generator.plugin``, as the main generator name and version are already used for the pretalx version, but it's unclear if this is intended.
- On that note, schedule2 contains a ``$schema`` field, but though the schema is versioned, an export has no canonical way of reporting which schema version is used. This exporter reports the schema version it targets in ``generator.schema_version``. Is there an intended way of clarifying the targeted schema version for compatibility purposes and easier debugging?
- schedules can be in ``ARCHIVED`` state, but it’s not entirely clear what this means. The exporter uses this state to indicate that a schedule is not the latest release.
- The export format includes a ``conference.meta`` object, but offers no guidance what it should be used for.
- Two different schemas both call themselves ``beta-1`` under the same ``$id`` (``https://c3voc.de/schema/schedule2``): the `voc/schedule version <https://github.com/voc/schedule/blob/e449e69b/validator/json/schema2.json>`_ and the `hub version <https://git.cccv.de/hub/hub/-/blob/7ee884fce6fad03789c8983265041956367d553a/src/api/tests/schedule2.json>`_. Among other differences, the hub version permits full BCP 47 language tags (``pt-BR``), has no ``schedule.state``, and always requires ``persons``. This plugin follows the voc/schedule version.
- The schedule2 example (and one of the original PR texts) contains a track GUID, but the schema does not mention one. Is a track GUID planned?
- One of the schema PRs mentioned that events (sessions) should be sorted by date and room order, but this isn’t included anywhere in the spec. Is this binding / recommended / not relevant?
- The spec uses JSONSchema version ``draft-7``, but also uses ``"format": "uuid"``, which is only available from the newer ``2019-09`` version. This means that validators will not check that the various GUID values are actual UUIDs. How strict is the UUID requirement?
- ``MetaEvent`` items have rooms marked as optional. Would omitting the room imply that the ``MetaEvent`` applies across all rooms, and should it be exported like that?
- ``Event.state`` says that "missing, empty or null means CONFIRMED", but the schema rejects empty or null values. Is the goal to cut down on export size by omitting this value if a session is confirmed, and if so, is omitting the state a SHOULD or a MAY?
- Some fields, like e.g. subtitle and abstract, are required but nullable, whereas others can be omitted if empty. What's the reason behind this? E.g. pretalx does not have a subtitle field, but will have to export an empty field for all sessions.
- ``Reference.service`` is an enum with no option for other content. Are there extensions planned, or additional keys, for e.g. Pixelfed or Bluesky? Is the "Mastodon" key meant for only Mastodon or is it meant to include generic ActivityPub / Fediverse accounts?
- Some places use ``"format": "color"``. This isn't a valid JSONSchema format. This exporter will use the ``#aabbcc`` hex colour format, is this correct? Would ``#abc`` also be accepted?
- The spec says that an ``Image`` object is meant to have a ``type``, and *probably* means to say that it is a hard-coded ``"Image"``? If so, this should be a ``const``, otherwise we need clarification on which image types we should support.

Installation
------------

Install the plugin with pip, in the same environment as your pretalx
installation::

    (env)$ python -m pip install pretalx-exporter-schedule2

Afterwards, run ``migrate`` and ``rebuild`` and restart your pretalx services,
just like after any pretalx update (see `performing updates`_ in the
administrator documentation).

You can then enable the plugin under "Settings → Plugins" in your event settings.

Development setup
-----------------

1. Make sure that you have a working `pretalx development setup`_.

2. Clone this repository, eg to ``local/pretalx-exporter-schedule2``.

3. Activate the virtual environment you use for pretalx development.

4. Run ``pip install -e .`` within this directory to register this application with pretalx's plugin registry.

5. Restart your local pretalx server. This plugin should show up in the plugin list shown on startup in the console.
   You can now use the plugin from this repository for your events by enabling it in the 'plugins' tab in the settings.

Development commands
~~~~~~~~~~~~~~~~~~~~

This plugin uses `just`_ as a task runner and `uv`_ for dependency management.
Run ``just`` with no arguments to list every available command. The most useful ones
are:

``just fmt``
    Auto-format and lint the code.

``just test``
    Run the full test suite with pytest.

Installing pretalx
~~~~~~~~~~~~~~~~~~~~

The tests need pretalx installed in the environment. ``just test`` handles this for
you: if pretalx cannot be imported, it installs the latest version from git before
running the test suite.

If you already have a development version of pretalx around (for example if you want
to test your changes against a specific commit or branch of pretalx), you can also
install pretalx up front yourself:

``just install-pretalx-local /path/to/pretalx``
    Install pretalx from a local checkout as an editable install.

``just install-pretalx``
    Install the latest pretalx from git (runs before tests if no pretalx is installed).


License
-------

Copyright 2026 Tobias Kunze

Released under the terms of the Apache License 2.0


.. _pretalx: https://github.com/pretalx/pretalx
.. _pretalx development setup: https://docs.pretalx.org/en/latest/developer/setup.html
.. _just: https://just.systems/
.. _uv: https://docs.astral.sh/uv/
.. _performing updates: https://docs.pretalx.org/administrator/maintenance/#performing-updates
.. _schedule2: https://github.com/voc/schedule/blob/master/validator/json/schema2.json
