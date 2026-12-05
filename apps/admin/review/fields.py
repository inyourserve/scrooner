"""Exact decimal storage that survives SQLite.

Django's DecimalField on SQLite goes through a NUMERIC column and can lose digits beyond ~15 significant figures.
Served values (e.g. 383285000000.1234) must round-trip exactly, so the desk stores them as canonical text and
hands back ``Decimal`` on read. Never float.
"""
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import models


def to_decimal(value):
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        raise TypeError("floats are not accepted for money values; pass a Decimal or a string")
    try:
        result = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation as exc:
        raise ValidationError(f"'{value}' is not a decimal number") from exc
    if not result.is_finite():
        raise ValidationError("value must be finite")
    return result


class DecimalTextField(models.CharField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("max_length", 64)
        super().__init__(*args, **kwargs)

    def from_db_value(self, value, _expression, _connection):
        return to_decimal(value)

    def to_python(self, value):
        return to_decimal(value)

    def run_validators(self, value):
        # CharField's MaxLengthValidator needs the text form, not the Decimal
        return super().run_validators(None if value is None else format(value, "f"))

    def get_prep_value(self, value):
        value = to_decimal(value)
        return None if value is None else format(value, "f")
