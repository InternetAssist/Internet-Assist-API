from __future__ import annotations
from marshmallow import Schema, pre_load, RAISE
import re

_LINE_BREAKS = re.compile(r'[\r\n\u2028\u2029\x0b\x0c\x85]+')
_CONTROL = re.compile(r'[\x00-\x08\x0e-\x1f\x7f]')


class BaseSchema(Schema):
    # Input keys (as sent, i.e. data_key) of one-line fields such as names
    # and phone numbers. Line breaks there are collapsed to a space, so a
    # submitter can't add lookalike lines ("Email: ...") to tickets, staff
    # emails or download file names.
    single_line_fields: tuple[str, ...] = ()

    class Meta:
        unknown = RAISE

    @pre_load
    def trim_strings(self, data, **kwargs):
        if isinstance(data, dict):
            cleaned = {}
            for key, value in data.items():
                if isinstance(value, str):
                    value = _CONTROL.sub('', value)
                    if key in self.single_line_fields:
                        value = _LINE_BREAKS.sub(' ', value)
                    value = value.strip()
                cleaned[key] = value
            return cleaned
        return data
