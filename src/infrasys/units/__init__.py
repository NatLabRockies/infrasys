"""Unit-aware fields and unit representations for power system models.

This module provides field annotations, natural-to-per-unit conversion, and
representation policies for unit-aware model values. A representation policy
changes ``__repr__`` output only. It does not change stored values or serialized
model data.

Notes
-----
* ``Unit("MW")`` stores natural values in MW.
* ``PerUnit(base="base_power")`` stores values relative to the base and inherits its unit.
* ``PerUnit("MW/min", base="base_power")`` specifies a different natural unit for a rate.
* Bare values are already in the field's declared representation. Labelled natural-unit inputs are converted.
* Declare the natural base before fields that reference it. Their units must form a
  dimensionless ratio or an inverse-time rate, not energy divided by power.
* A labelled per-unit list or unit-free model converts each declared numeric value.
  Its serialized envelope uses the reserved marker ``"pu"`` and reloads without rescaling.
* Labelled structured mappings require typed fields and field names or simple validation aliases.
* Display mode is local to the execution context. System-base display uses an MVA power
  base and leaves non-power fields on their component base.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum

from .conversion import convert_to_internal, format_for_display, ureg
from .mixins import HasPerUnit, HasUnits
from .schema import UnitInput
from .specs import PerUnit, Unit, UnitSpec, unit_spec


class UnitSystem(StrEnum):
    """Unit representation strategies for unit-aware model values.

    The selected strategy controls how ``HasUnits`` values appear in model
    ``__repr__`` output. It does not alter internal values or serialization.

    Attributes
    ----------
    COMPONENT_BASE : str
        Represent relative values in per-unit against each component's base.
    SYSTEM_BASE : str
        Represent relative values in per-unit against a bound system base.
    NATURAL_UNITS : str
        Represent relative values using their declared natural units.
    """

    COMPONENT_BASE = "COMPONENT_BASE"
    SYSTEM_BASE = "SYSTEM_BASE"
    NATURAL_UNITS = "NATURAL_UNITS"


current_unit_system: ContextVar[UnitSystem] = ContextVar(
    "infrasys_unit_system", default=UnitSystem.COMPONENT_BASE
)


def get_unit_system() -> UnitSystem:
    """Get the unit representation strategy for the current execution context.

    Returns
    -------
    UnitSystem
        Current strategy for unit-aware model representations.
    """
    return current_unit_system.get()


def set_unit_system(unit_system: UnitSystem) -> UnitSystem:
    """Set and return the strategy in the current execution context.

    Parameters
    ----------
    unit_system : UnitSystem
        Representation strategy to apply to unit-aware model ``__repr__`` output.

    Returns
    -------
    UnitSystem
        The strategy active after setting it.
    """
    current_unit_system.set(unit_system)
    return unit_system


@contextmanager
def unit_system(mode: UnitSystem) -> Iterator[None]:
    """Temporarily select a unit representation strategy.

    Parameters
    ----------
    mode : UnitSystem
        Strategy to apply to unit-aware model ``__repr__`` output in the context.

    Yields
    ------
    None

    Examples
    --------
    >>> previous = get_unit_system()
    >>> with unit_system(UnitSystem.NATURAL_UNITS):
    ...     assert get_unit_system() is UnitSystem.NATURAL_UNITS
    >>> assert get_unit_system() is previous
    """
    token = current_unit_system.set(mode)
    try:
        yield
    finally:
        current_unit_system.reset(token)


__all__ = [
    "HasPerUnit",
    "HasUnits",
    "PerUnit",
    "Unit",
    "UnitSpec",
    "UnitSystem",
    "UnitInput",
    "convert_to_internal",
    "format_for_display",
    "get_unit_system",
    "set_unit_system",
    "unit_spec",
    "unit_system",
    "ureg",
]
