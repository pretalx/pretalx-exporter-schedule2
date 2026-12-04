pretalx Schedule2 plugin
========================

.. image:: https://img.shields.io/pypi/v/pretalx-exporter-schedule2.svg
   :target: https://pypi.org/project/pretalx-exporter-schedule2/
   :alt: PyPI version

This is a plugin for `pretalx`_.
It is in **experimental alpha** status and should not be installed.
This plugin provides a schedule exporter for the experimental `schedule2`_ format.

Export format compatibility
---------------------------

The schedule2 export format is not in all ways a good fit for pretalx data, so this plugin can only provide it with some limitations, hacks, and additional settings:

- pretalx stores a lot of content as Markdown, and for now, this plugin provides content in the exporter as Markdown rather than as HTML. However, Markdown renderers are notoriously inconsistent, so chances are good that consumers of the export will render content differently than pretalx would.
- When defining a language (e.g. when outputting multi-language content or listing ``conference.languages``), schedule2 permits only two-letter keys, so users of the export cannot distinguish between e.g. ``zh-hans`` vs ``zh-hant`` or ``pt-br`` vs ``pt-pt``. Probably not relevant to the main consumers of schedule2. This also excludes three-letter language codes, and means that schedule2 cannot be used as a reliable roundtrip format for pretalx data.
- ``schedule.version`` must be a string, so this plugin uses the hard-coded string ``wip`` for the not-yet-versioned schedule shown in the schedule editor.
- ``conference.acronym`` must, according to spec, be at least three characters long (ours may be shorter), and must not contain dots or hyphens (which ours may and often do), except for a leading hyphen or a year suffix like ``-2026-summer``. If the pretalx short form does not conform to spec, organisers must set a value in the exporter settings before being able to use the exporter.
- ``conference.title`` is a plain string in the spec (unlike ``description``, which can be multi-language), so this plugin renders the event name in the event's default language. There is currently no way for an export reader to get the conference title in other languages.
- ``conference.start`` and ``conference.end`` are required date-times, but the spec does not say what they mean. Could be for the day-start/day-end or for the start of the first session and end of the last session. Plugin uses the start of the start day and end of the last day.
- ``conference.timeZone.name`` does not allow a bunch of timezone names like ``US/Pacific``. Probably not an issue for the main user group.
- ``conference.colors`` only contains ``primary`` (the event's main colour, or the pretalx default). The spec also has an optional ``background`` colour, which pretalx does not have.
- ``conference.defaults.theme`` is always ``light``, as pretalx public pages have no dark mode. If you want consumers of your export to use dark mode, please edit the exported file.
- Track names are plan strings in the spec, so if you are using multi-language track names, only the name in the default conference language will be exported.
- Tracks in pretalx have a single colour designed to work well in light and dark mode, so we export the track colour both as ``tracks.colors.light`` and ``tracks.colors.dark``.
- schedule2 requires a slug for tracks that is required and meant to be permanent. As track names can change in pretalx, we cannot use them to derive the slug, so we export the track slug as ``track-<internal-ID>``.
- ``generator`` silently permits additional fields, which we use to store this plugin's version and name at ``generator.plugin``, as the main generator name and version are already used for the pretalx version.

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
