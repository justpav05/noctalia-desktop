"""Companion UI strings, translated by the service through noctalia.tr (config.json "strings")."""

_strings = {}


def set_strings(strings):
    global _strings
    _strings = strings or {}


def t(key, **subst):
    text = _strings.get(key, key)
    for name, value in subst.items():
        text = text.replace("{" + name + "}", str(value))
    return text
