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
    from pint.facets.plain import PlainUnit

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

    if input_unit == PER_UNIT_LABEL:
        if not isinstance(spec, PerUnitSpec):
            msg = "The 'pu' marker is reserved for per-unit fields"
            raise ValueError(msg)
        return input_value
    if isinstance(spec, PerUnitSpec):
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


def relative_quantity(quantity: pint.Quantity, base: pint.Quantity) -> pint.Quantity:
    """Return a dimensionless ratio or a rate in the declared time unit."""
    relative = (quantity / base).to_reduced_units()
    dimensions = relative.dimensionality
    if not dimensions:
        return relative.to(ureg.dimensionless)
    if set(dimensions) == {"[time]"} and dimensions["[time]"] < 0:
        return relative
    msg = f"Unit '{quantity.units}' is incompatible with base unit '{base.units}': expected a ratio or rate"
    raise ValueError(msg)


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
        return float(relative_quantity(normalized, ureg.Quantity(base_value, base_unit)).magnitude)
    except pint.UndefinedUnitError as error:
        msg = f"Unknown unit in conversion: {error}"
        raise ValueError(msg) from error
    except pint.DimensionalityError as error:
        msg = f"Unit '{input_unit}' is incompatible with '{target_unit}'"
        raise ValueError(msg) from error
    except TokenError as error:
        msg = f"Malformed unit expression: {error}"
        raise ValueError(msg) from error


def relative_unit(natural_unit: str, base_unit: str) -> PlainUnit:
    """Resolve the residual unit of a declared per-unit field."""
    return relative_quantity(ureg.Quantity(1, natural_unit), ureg.Quantity(1, base_unit)).units


def relative_display_unit(natural_unit: str, base_unit: str) -> tuple[PlainUnit, str]:
    """Resolve the residual unit and its per-unit display label."""
    unit = relative_unit(natural_unit, base_unit)
    symbol = f"{unit:~}".replace(" ", "")
    if not symbol:
        return unit, PER_UNIT_LABEL
    if symbol.startswith("1/"):
        return unit, f"{PER_UNIT_LABEL}{symbol[1:]}"
    return unit, f"{PER_UNIT_LABEL}*{symbol}"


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
        System power base in MVA. Fields based on non-power quantities keep
        their component-base representation.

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

    if unit_system == UnitSystem.SYSTEM_BASE and system_base is not None:
        system_base_value = validate_system_base(system_base)
        if base_value is not None and base_unit is not None:
            component_base = ureg.Quantity(base_value, base_unit)
            if component_base.is_compatible_with("MVA"):
                system_pu = value * component_base.m_as("MVA") / system_base_value
                return f"{system_pu:.4g} {label} (system)"

    return f"{value} {label}"
