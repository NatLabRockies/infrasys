"""Unit conversion and model representation formatting."""

from __future__ import annotations

from tokenize import TokenError
from typing import TYPE_CHECKING, Any, SupportsFloat

import pint

from infrasys.base_quantity import ureg

from .schema import PER_UNIT_LABEL, UnitInput
from .validation import (
    parse_unit_input,
    reject_boolean_magnitude,
    validate_conversion_base,
    validate_system_base,
)

if TYPE_CHECKING:
    from . import UnitSystem
    from .specs import UnitSpec


# UnitSpec is invariant, so helpers accept any valid unit specialization.
def convert_to_internal(
    value: int | float | UnitInput[SupportsFloat | str, str],
    *,
    spec: UnitSpec[Any],
    base_value: float | None = None,
    base_unit: str | None = None,
) -> float:
    """Convert an input value to its internal representation.

    Parameters
    ----------
    value : int, float, or UnitInput
        Input value. Dict inputs contain ``value`` and ``unit`` keys.
    spec : UnitSpec
        Unit metadata for the field.
    base_value : float or None, optional
        Base quantity value used for per-unit conversion.
    base_unit : str or None, optional
        Unit string declared by the base field.

    Returns
    -------
    float
        Value in internal representation.

    Raises
    ------
    ValueError
        If input is malformed, units are unknown or incompatible, or a required
        base is missing, zero, or non-finite.
    """
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        result = float(value)
    else:
        reject_boolean_magnitude(value)
        result = convert_unit_input(value, spec=spec, base_value=base_value, base_unit=base_unit)
    return result


def resolve_natural_unit(spec: UnitSpec[Any], *, base_unit: str | None) -> str:
    """Return the declared natural unit, or inherit it from the base field."""
    unit: str | None = spec.unit
    if unit is not None:
        return unit
    if not isinstance(base_unit, str) or not base_unit:
        msg = "A non-empty base unit is required when the natural unit is omitted"
        raise ValueError(msg)
    return base_unit


def convert_unit_input(
    value: object,
    *,
    spec: UnitSpec[Any],
    base_value: object,
    base_unit: str | None,
) -> float:
    """Convert one unit mapping to the model's internal value."""
    from .specs import PerUnitSpec

    input_value, input_unit = parse_unit_input(value)

    if isinstance(spec, PerUnitSpec):
        if input_unit == PER_UNIT_LABEL:
            return input_value
        base_value, base_unit = validate_conversion_base(
            spec, base_value=base_value, base_unit=base_unit
        )
    else:
        base_value = None
        base_unit = None
    return convert_unit_magnitude(
        input_value,
        input_unit,
        resolve_natural_unit(spec, base_unit=base_unit),
        base_value=base_value,
        base_unit=base_unit,
    )


def convert_unit_magnitude(
    input_value: float,
    input_unit: str,
    target_unit: str,
    *,
    base_value: float | None,
    base_unit: str | None,
) -> float:
    """Use Pint to normalize a parsed magnitude and apply its component base."""
    try:
        normalized = ureg.Quantity(input_value, input_unit).to(target_unit)
        if base_value is None:
            return float(normalized.magnitude)
        relative = (normalized / ureg.Quantity(base_value, base_unit)).to_reduced_units()
        if any(dimension != "[time]" for dimension in relative.dimensionality):
            msg = f"Unit '{target_unit}' is incompatible with base unit '{base_unit}'"
            raise ValueError(msg)
        return float(relative.magnitude)
    except pint.UndefinedUnitError as error:
        msg = f"Unknown unit in conversion: {error}"
        raise ValueError(msg) from error
    except pint.DimensionalityError as error:
        msg = f"Unit '{input_unit}' is incompatible with '{target_unit}'"
        raise ValueError(msg) from error
    except TokenError as error:
        msg = f"Malformed unit expression: {error}"
        raise ValueError(msg) from error


def relative_display_unit(natural_unit: str, base_unit: str) -> tuple[pint.Unit, str]:
    """Resolve the residual unit and its per-unit display label."""
    relative = (ureg.Quantity(1, natural_unit) / ureg.Quantity(1, base_unit)).to_reduced_units()
    if any(dimension != "[time]" for dimension in relative.dimensionality):
        msg = f"Unit '{natural_unit}' is incompatible with base unit '{base_unit}'"
        raise ValueError(msg)
    symbol = f"{relative.units:~}".replace(" ", "")
    if not symbol:
        return relative.units, PER_UNIT_LABEL
    if symbol.startswith("1/"):
        return relative.units, f"{PER_UNIT_LABEL}{symbol[1:]}"
    return relative.units, f"{PER_UNIT_LABEL}*{symbol}"


def format_for_display(
    value: float,
    *,
    spec: UnitSpec[Any],
    unit_system: UnitSystem,
    base_value: float | None = None,
    base_unit: str | None = None,
    system_base: SupportsFloat | None = None,
) -> str:
    """Format an internal value for the selected unit representation.

    Parameters
    ----------
    value : float
        Internal value, using per-unit storage for relative quantities.
    spec : UnitSpec
        Unit metadata for the field.
    unit_system : UnitSystem
        Representation strategy for the model value.
    base_value : float or None, optional
        Base field value for natural-unit conversion.
    base_unit : str or None, optional
        Unit declared by the base field.
    system_base : SupportsFloat or None, optional
        System-wide base used for system-base display.

    Returns
    -------
    str
        Value formatted with its display unit.

    Raises
    ------
    ValueError
        If ``system_base`` is nonnumeric, non-finite, or zero.
    """
    from . import UnitSystem
    from .specs import PerUnitSpec

    if not isinstance(spec, PerUnitSpec):
        return f"{value} {spec.unit}"

    residual, label = (
        relative_display_unit(resolve_natural_unit(spec, base_unit=base_unit), base_unit)
        if base_unit is not None
        else (ureg.dimensionless, PER_UNIT_LABEL)
    )
    if unit_system == UnitSystem.COMPONENT_BASE:
        return f"{value} {label}"

    if unit_system == UnitSystem.NATURAL_UNITS:
        if base_value is None or base_unit is None:
            return f"{value} {label}"
        natural_unit = resolve_natural_unit(spec, base_unit=base_unit)
        natural = (ureg.Quantity(value, residual) * ureg.Quantity(base_value, base_unit)).to(
            natural_unit
        )
        return f"{natural.magnitude:.4g} {natural_unit}"

    if unit_system == UnitSystem.SYSTEM_BASE:
        if base_value is None:
            return f"{value} {label}"
        natural_value = value * base_value
        if system_base is not None:
            system_pu = natural_value / validate_system_base(system_base)
            return f"{system_pu:.4g} {label} (system)"
        return f"{value} {label}"

    return f"{value} {label}"
