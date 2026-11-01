import re

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def strip_controls(value):
    if not isinstance(value, str):
        return value
    return _CONTROL.sub("", value)
