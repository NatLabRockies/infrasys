"""Unit specification and annotation types."""

from __future__ import annotations

import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Generic, SupportsFloat, TypeVar, Union, get_args, get_origin, overload

from pydantic import BaseModel, GetCoreSchemaHandler
from pydantic_core import core_schema

from .annotations import (
    contains_metadata,
    is_numeric_unit_field,
    is_sequence_value,
    structured_payload_type,
    unit_value_type,
    uses_unit_envelope,
)
from .conversion import convert_unit_magnitude, resolve_natural_unit
from .pydantic_schema import scalar_schema, structured_schema
from .schema import PER_UNIT_LABEL
from .validation import parse_magnitude


UnitType = TypeVar("UnitType", bound=str | None)


@dataclass(frozen=True, slots=True)
class UnitSpec(Generic[UnitType]):
    """Immutable metadata descriptor for a field stored in natural units."""

    unit: UnitType

    def __post_init__(self) -> None:
        if not isinstance(self.unit, str) or self.unit.strip() in ("", PER_UNIT_LABEL):
            msg = "Unit must be a non-empty natural unit, not 'pu'"
            raise ValueError(msg)

    def __get_pydantic_core_schema__(
        self,
        source_type: Any,
        handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        """Build the Pydantic schema for a unit-annotated field.

        Bare values are already in the field's declared representation.
        Unit mappings with ``"value"`` and ``"unit"`` fields are converted
        from their labelled natural units.

        Parameters
        ----------
        source_type : Any
            The field's annotated value type supplied by Pydantic.
        handler : GetCoreSchemaHandler
            Pydantic's handler for constructing the underlying field schema.

        Returns
        -------
        CoreSchema
            The combined validation and serialization schema for the field.
        """
        actual_type = unit_value_type(source_type)
        inner_schema = handler(source_type)
        if isinstance(actual_type, type) and issubclass(actual_type, BaseModel):
            return inner_schema

        return scalar_schema(self, inner_schema)


@dataclass(frozen=True, slots=True)
class PerUnitSpec(UnitSpec[UnitType]):
    """Metadata for a field stored relative to a named base field.

    A missing natural unit is resolved from the base field by the owning model.
    """

    base: str = field(kw_only=True)

    def __post_init__(self) -> None:
        if self.unit is not None:
            UnitSpec.__post_init__(self)
        if not isinstance(self.base, str) or not self.base:
            msg = "Per-unit base must be a non-empty field name"
            raise ValueError(msg)

    def __get_pydantic_core_schema__(
        self,
        source_type: Any,
        handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        """Build the schema for a base-relative field."""
        actual_type = unit_value_type(source_type)
        inner_schema = handler(source_type)
        envelope = uses_unit_envelope(actual_type)
        mixed_sequences = False
        if get_origin(actual_type) in (Union, types.UnionType) and not envelope:
            choices = [item for item in get_args(actual_type) if item is not type(None)]
            structured = [item for item in choices if uses_unit_envelope(item)]
            mixed_sequences = bool(structured) and all(
                get_origin(unit_value_type(item)) in (list, tuple, set, frozenset, Sequence)
                for item in structured
            )
        if envelope or mixed_sequences:
            if contains_metadata(actual_type, UnitSpec, seen=set()):
                msg = "Structured per-unit fields require a unit-free model or collection"
                raise TypeError(msg)
            return structured_schema(
                self,
                actual_type,
                source_type,
                inner_schema,
                handler,
                mixed_sequences=mixed_sequences,
            )
        return scalar_schema(self, inner_schema, base=self.base)

    def convert_structured_value(
        self,
        value: dict[str, object],
        *,
        model_type: type[BaseModel],
        input_unit: str,
        base_value: float,
        base_unit: str,
    ) -> dict[str, object]:
        """Convert labelled numeric fields before validating the structured value."""
        fields = {}
        for name, field_info in model_type.model_fields.items():
            fields[name] = field_info
            alias = field_info.validation_alias
            if isinstance(alias, str):
                fields[alias] = field_info
            elif alias is not None:
                msg = "Structured per-unit conversion does not support complex validation aliases"
                raise ValueError(msg)

        converted: dict[str, object] = {}
        for name, field_value in value.items():
            field = fields.get(name)
            if field is None:
                msg = f"Labelled structured value has unknown field {name!r}"
                raise ValueError(msg)
            converted[name] = self.convert_structured_field(
                field_value,
                annotation=field.annotation,
                input_unit=input_unit,
                base_value=base_value,
                base_unit=base_unit,
            )
        return converted

    def convert_structured_field(
        self,
        value: object,
        *,
        annotation: object,
        input_unit: str,
        base_value: float,
        base_unit: str,
    ) -> object:
        """Convert a typed numeric field or a nested unit-free container."""
        if value is None:
            return None
        annotation = structured_payload_type(annotation, value)
        origin = get_origin(annotation)
        arguments = get_args(annotation)
        if is_numeric_unit_field(annotation):
            # Explicit string and boolean union members are labels or flags,
            # not natural magnitudes to be converted into per-unit values.
            if origin in (Union, types.UnionType) and isinstance(value, (str, bool)):
                if type(value) in arguments:
                    return value
            magnitude = parse_magnitude(value)
            return convert_unit_magnitude(
                magnitude,
                input_unit,
                resolve_natural_unit(self, base_unit=base_unit),
                base_value=base_value,
                base_unit=base_unit,
            )
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if not isinstance(value, dict):
                msg = "Labelled nested structured values must be mappings"
                raise ValueError(msg)
            return self.convert_structured_value(
                value,
                model_type=annotation,
                input_unit=input_unit,
                base_value=base_value,
                base_unit=base_unit,
            )
        if origin in (list, tuple, set, frozenset, dict, Mapping, Sequence):
            return self.convert_structured_collection(
                value,
                annotation=annotation,
                input_unit=input_unit,
                base_value=base_value,
                base_unit=base_unit,
            )
        # Opaque fields and untyped containers do not say which values carry
        # the outer unit. Reject them rather than silently skip numeric data.
        if (
            annotation is Any
            or annotation in (object, list, tuple, set, frozenset, dict, Sequence, Mapping)
            or isinstance(value, Mapping)
            or is_sequence_value(value)
            or (isinstance(value, SupportsFloat) and not isinstance(value, bool))
        ):
            msg = "Labelled structured values require supported, explicit field types"
            raise ValueError(msg)
        return value

    def convert_structured_collection(
        self,
        value: object,
        *,
        annotation: object,
        input_unit: str,
        base_value: float,
        base_unit: str,
    ) -> object:
        """Convert typed sequences and mappings in a structured value."""
        origin = get_origin(annotation)
        arguments = get_args(annotation)
        if origin in (dict, Mapping):
            if not isinstance(value, Mapping) or len(arguments) != 2:
                msg = "Labelled structured mappings require typed values"
                raise ValueError(msg)
            return {
                key: self.convert_structured_field(
                    item,
                    annotation=arguments[1],
                    input_unit=input_unit,
                    base_value=base_value,
                    base_unit=base_unit,
                )
                for key, item in value.items()
            }
        if not is_sequence_value(value):
            msg = "Labelled structured sequences require a sequence of items"
            raise ValueError(msg)
        if not arguments:
            msg = "Labelled structured collections require typed items"
            raise ValueError(msg)
        item_types = (
            arguments
            if origin is tuple and len(arguments) > 1 and arguments[-1] is not Ellipsis
            else (arguments[0],) * len(value)
        )
        return [
            self.convert_structured_field(
                item,
                annotation=item_type,
                input_unit=input_unit,
                base_value=base_value,
                base_unit=base_unit,
            )
            for item, item_type in zip(value, item_types, strict=True)
        ]


def unit_spec(unit: str) -> UnitSpec[str]:
    """Describe a field whose bare values are stored in the specified unit."""
    return UnitSpec(unit=unit)


@overload
def per_unit(unit: str, *, base: str) -> PerUnitSpec[str]: ...


@overload
def per_unit(unit: None = None, *, base: str) -> PerUnitSpec[str | None]: ...


@overload
def per_unit(unit: str | None, *, base: str) -> PerUnitSpec[str] | PerUnitSpec[str | None]: ...


def per_unit(unit: str | None = None, *, base: str) -> PerUnitSpec[str] | PerUnitSpec[str | None]:
    """Describe per-unit storage relative to a base field.

    If ``unit`` is omitted, the field inherits the base field's natural unit.
    Bare inputs are already per-unit. Labelled natural-unit inputs are converted
    using the specified base. Specify ``unit`` when the natural unit differs,
    such as ``"MW/min"`` for a rate. Structured inputs use typed collections
    or unit-free models. A labelled collection union must have an unambiguous
    mapping or sequence branch. A collection field serializes in a
    ``{"value": ..., "unit": "pu"}`` envelope. A scalar-or-sequence field uses
    that envelope for sequences and leaves scalar values unwrapped.
    """
    if unit is None:
        inherited: PerUnitSpec[str | None] = PerUnitSpec(unit=None, base=base)
        return inherited
    return PerUnitSpec(unit=unit, base=base)


Unit = unit_spec
PerUnit = per_unit
