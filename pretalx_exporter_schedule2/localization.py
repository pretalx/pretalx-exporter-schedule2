from i18nfield.strings import LazyI18nString


def language_code(locale):
    code = locale.split("-")[0].lower()
    return code if len(code) == 2 else None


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
        code = language_code(locale)
        if code and text and code not in result:
            result[code] = text
    return result or None
