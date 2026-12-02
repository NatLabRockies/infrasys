"""Mixins for unit-aware Pydantic models."""

from __future__ import annotations

from dataclasses import replace
from reprlib import recursive_repr
from typing import TYPE_CHECKING, Any, ClassVar, SupportsFloat

from pydantic import BaseModel, GetCoreSchemaHandler, PrivateAttr
from pydantic_core import core_schema

from .annotations import field_metadata
from .schema_binding import bind_unit_nodes, natural_base_unit
from .specs import PerUnitSpec, UnitSpec
from .validation import validate_system_base

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo


class HasUnits:
    """Add unit metadata and representations to a Pydantic model.

    Unit specifications are collected whenever Pydantic builds a model schema.
    Base units are resolved from the owning model without mutating annotations.
    """

    unit_specs: ClassVar[dict[str, UnitSpec[str]]] = {}

    if TYPE_CHECKING:
        model_fields: ClassVar[dict[str, FieldInfo]]

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        """Collect and validate unit metadata after field annotations resolve."""
        schema = handler(source_type)

        specs: dict[str, UnitSpec[str]] = {}
        for field_name, field_info in cls.model_fields.items():
            spec = field_metadata(field_info, UnitSpec)
            if spec is not None:
                specs[field_name] = spec

        for field_name, spec in specs.items():
            if isinstance(spec, PerUnitSpec):
                base_unit = natural_base_unit(
                    spec, model_type=cls, field_name=field_name, unit_specs=specs
                )
                if spec.unit is None:
                    # A descriptor can be shared by models with different bases.
                    specs[field_name] = replace(spec, unit=base_unit)

        bound = bind_unit_nodes(schema, model_type=cls, handler=handler, unit_specs=specs)
        cls.unit_specs = specs
        return bound

    @property
    def system_base(self) -> float | None:
        """Return the system base when this model supports it."""
        return None

    @recursive_repr()
    def __repr__(self) -> str:
        """Format model fields using the active unit representation."""
        from . import get_unit_system
        from .conversion import format_for_display

        unit_system = get_unit_system()
        fields: list[str] = []

        for field_name, field_info in type(self).model_fields.items():
            if field_name.startswith("_") or not field_info.repr:
                continue

            value = getattr(self, field_name)
            spec = type(self).unit_specs.get(field_name)
            if (
                spec is not None
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            ):
                base_value = None
                base_unit = None
                if isinstance(spec, PerUnitSpec):
                    base_value = getattr(self, spec.base)
                    base_unit = type(self).unit_specs[spec.base].unit
                value = format_for_display(
                    value,
                    spec=spec,
                    unit_system=unit_system,
                    base_value=base_value,
                    base_unit=base_unit,
                    system_base=self.system_base,
                )
            fields.append(f"{field_name}={value!r}")

        return f"{type(self).__name__}({', '.join(fields)})"


class HasPerUnit(HasUnits, BaseModel):
    """Add system-base representation state to a unit-aware model."""

    _system_base: float | None = PrivateAttr(default=None)

    @property
    def system_base(self) -> float | None:
        """Return the bound system power base in MVA."""
        return self._system_base

    def bind_system_base(self, base_power: SupportsFloat | None) -> None:
        """Set the system base used for per-unit display.

        Parameters
        ----------
        base_power : SupportsFloat or None
            System base power in MVA, or ``None`` to clear it. Only fields
            relative to a power base use this reference in system-base display.

        Raises
        ------
        ValueError
            If ``base_power`` is nonnumeric, non-finite, or zero.
        """
        self._system_base = validate_system_base(base_power) if base_power is not None else None
