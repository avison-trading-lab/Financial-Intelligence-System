"""Strict decimal parsing shared by the importer, review and research modules."""

from decimal import Decimal, InvalidOperation


def number(value):
    """Parse an amount without accepting infinities or unbounded exponents."""
    if not value or len(value) > 32 or not all(character in "0123456789." for character in value):
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None
