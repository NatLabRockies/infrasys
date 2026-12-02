"""Validation and parsing helpers for unit inputs and bases."""

from __future__ import annotations

import math
from numbers import Complex, Number, Real
from typing import TYPE_CHECKING, SupportsFloat

from .schema import UNIT_KEY, VALUE_KEY

if TYPE_CHECKING:
    from .specs import PerUnitSpec


def reject_boolean_magnitude(value: object) -> None:
    """Reject booleans, which Python otherwise treats as numbers."""
    if isinstance(value, bool):
        msg = "Boolean values are not valid unit magnitudes"
        raise ValueError(msg)


def finite_nonzero_float(value: object) -> float | None:
    """Convert a numeric value to a finite, non-zero float when possible."""
    if isinstance(value, bool) or not isinstance(value, Number):
        return None
    if isinstance(value, Complex) and not isinstance(value, Real):
        return None
    if not isinstance(value, SupportsFloat):
        return None
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number != 0 else None


def validate_system_base(system_base: object) -> float:
    """Return the system base as a finite, non-zero float."""
    value = finite_nonzero_float(system_base)
    if value is None:
        msg = "System base must be finite and non-zero"
        raise ValueError(msg)
    return value


def validate_conversion_base(
    spec: PerUnitSpec, *, base_value: object, base_unit: str | None
) -> tuple[float, str]:
    """Return validated base inputs or reject incomplete per-unit conversion."""
    if base_value is None:
        msg = f"Base field '{spec.base}' is required for unit conversion but was not provided or is None"
        raise ValueError(msg)
    if base_unit is None:
        msg = (
            f"Base unit for field '{spec.base}' could not be determined - check field annotations"
        )
        raise ValueError(msg)
    numeric_base = finite_nonzero_float(base_value)
    if numeric_base is None:
        msg = f"Base field '{spec.base}' must be finite and non-zero for per-unit conversion"
        raise ValueError(msg)
    return numeric_base, base_unit


def parse_magnitude(value: object) -> float:
    """Parse one unit magnitude without accepting booleans."""
    msg = f"Unit mapping {VALUE_KEY!r} must be numeric"
    reject_boolean_magnitude(value)
    if not isinstance(value, (SupportsFloat, str)):
        raise ValueError(msg)
    try:
        return float(value)
    except (OverflowError, TypeError, ValueError) as error:
        raise ValueError(msg) from error


def parse_unit(value: object) -> str:
    """Require a non-empty unit label."""
    if not isinstance(value, str) or not value.strip():
        msg = f"Unit mapping {UNIT_KEY!r} must be a non-empty string"
        raise ValueError(msg)
    return value.strip()


def parse_unit_input(value: object) -> tuple[float, str]:
    """Validate a unit mapping and return its magnitude and unit."""
    if not isinstance(value, dict) or VALUE_KEY not in value or UNIT_KEY not in value:
        msg = f"Expected a number or a mapping with {VALUE_KEY!r} and {UNIT_KEY!r} keys"
        raise ValueError(msg)
    return parse_magnitude(value[VALUE_KEY]), parse_unit(value[UNIT_KEY])
