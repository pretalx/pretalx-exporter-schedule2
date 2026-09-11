from i18nfield.strings import LazyI18nString


def localization_map(value):
    """Convert an i18n string into a schedule2 ``LocalizableString``.

    The schema only permits two-letter keys, so locale tags are cut at the
    first hyphen (sad noises).
    """
    data = value.data if isinstance(value, LazyI18nString) else value
    if isinstance(data, str):
        return data or None
    if not data:
        return None
    result = {}
    for locale, text in sorted(data.items()):
        code = locale.split("-")[0].lower()
        if text and code not in result:
            result[code] = text
    return result or None
