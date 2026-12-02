"""Pydantic validation and serialization for unit-annotated fields.

Bare inputs already use the declared representation. A labelled input is
converted before the field's normal validator runs. Structured per-unit values
serialize with a marker so Pydantic can validate them again without converting
them a second time.

The wrapped serializer delegates the structured value to Pydantic first. Its
return schema describes the resulting envelope for JSON Schema without applying
a second typed-dict serialization pass, which would change include/exclude
behavior and can remove required keys.
"""

from __future__ import annotations

import types
from functools import partial
from typing import TYPE_CHECKING, Union, get_args, get_origin

from pydantic import BaseModel, RootModel
from pydantic_core import core_schema

from .annotations import has_scalar_root, is_sequence_value, unit_value_type, uses_unit_envelope
from .conversion import convert_unit_input, convert_unit_magnitude, resolve_natural_unit
from .schema import PER_UNIT_LABEL, UNIT_KEY, UNIT_SPEC_METADATA_KEY, VALUE_KEY, unit_mapping
from .validation import parse_unit, reject_boolean_magnitude, validate_conversion_base

if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler

    from .specs import PerUnitSpec, UnitSpec


def serialize_structured(
    value: object,
    next_serializer: core_schema.SerializerFunctionWrapHandler,
    *,
    mixed_sequences: bool = False,
) -> object:
    """Serialize with Pydantic and mark structured values as per-unit."""
    serialized = next_serializer(value)
    if mixed_sequences and not is_sequence_value(value):
        return serialized
    return unit_mapping(serialized, PER_UNIT_LABEL)


def validate_scalar(
    value: object,
    next_validator: core_schema.ValidatorFunctionWrapHandler,
    info: core_schema.ValidationInfo,
    *,
    spec: UnitSpec,
    base: str | None = None,
    base_unit: str | None = None,
) -> object:
    """Convert labelled inputs before validating a scalar field."""
    reject_boolean_magnitude(value)
    if isinstance(value, dict) and {VALUE_KEY, UNIT_KEY} <= value.keys():
        base_value = info.data.get(base) if base is not None and info.data else None
        value = convert_unit_input(value, spec=spec, base_value=base_value, base_unit=base_unit)
    return next_validator(value)


def scalar_unit_input_schema() -> core_schema.CoreSchema:
    """Describe a scalar unit mapping, which can include additional fields."""
    return core_schema.typed_dict_schema(
        unit_mapping(
            core_schema.typed_dict_field(core_schema.float_schema()),
            core_schema.typed_dict_field(core_schema.str_schema(min_length=1)),
        ),
        extra_behavior="allow",
    )


def scalar_schema(
    spec: UnitSpec,
    inner_schema: core_schema.CoreSchema,
    *,
    base: str | None = None,
) -> core_schema.CoreSchema:
    """Build the shared scalar validation schema."""
    return core_schema.with_info_wrap_validator_function(
        partial(validate_scalar, spec=spec, base=base),
        inner_schema,
        json_schema_input_schema=core_schema.union_schema(
            [inner_schema, scalar_unit_input_schema()]
        ),
        metadata={UNIT_SPEC_METADATA_KEY: spec},
    )


def structured_input_schema(
    inner_schema: core_schema.CoreSchema, *, mixed_sequences: bool
) -> core_schema.CoreSchema:
    """Describe bare values and labelled inputs for a structured field."""
    unit_input = core_schema.typed_dict_schema(
        unit_mapping(
            core_schema.typed_dict_field(inner_schema),
            core_schema.typed_dict_field(core_schema.str_schema(min_length=1)),
        ),
        extra_behavior="forbid",
    )
    return core_schema.union_schema(
        [inner_schema, unit_input, scalar_unit_input_schema()]
        if mixed_sequences
        else [inner_schema, unit_input]
    )


def mixed_output_schemas(
    annotation: object, inner_schema: core_schema.CoreSchema, handler: GetCoreSchemaHandler
) -> tuple[core_schema.CoreSchema, core_schema.CoreSchema]:
    """Describe scalar output and enveloped sequence output separately when possible."""
    choices = [item for item in get_args(annotation) if item is not type(None)]
    node = inner_schema
    if node["type"] == "definition-ref" and set(node) == {"type", "schema_ref"}:
        node = handler.resolve_ref_schema(node)
    if (
        node["type"] != "union"
        or "serialization" in node
        or len(node["choices"]) != len(choices)
        or any(isinstance(item, tuple) for item in node["choices"])
    ):
        # A union-level hook can change the serialized type of either branch.
        return inner_schema, inner_schema
    paired = list(zip(choices, node["choices"], strict=True))
    scalar_schema = core_schema.union_schema(
        [item for choice, item in paired if not uses_unit_envelope(choice)]
    )
    payload_schema = core_schema.union_schema(
        [item for choice, item in paired if uses_unit_envelope(choice)]
    )
    return scalar_schema, payload_schema


def structured_schema(
    spec: PerUnitSpec,
    payload_type: object,
    source_type: object,
    inner_schema: core_schema.CoreSchema,
    handler: GetCoreSchemaHandler,
    *,
    mixed_sequences: bool = False,
) -> core_schema.CoreSchema:
    """Build Pydantic validation and serialization for a structured per-unit field.

    Bare models and mappings already contain per-unit values. For a 100 MW
    base, both ``{"min": 0.2}`` and ``{"value": {"min": 20}, "unit": "MW"}``
    validate to a model with ``min=0.2``. Serialization marks the result as
    ``{"value": {"min": 0.2}, "unit": "pu"}``.

    Parameters
    ----------
    spec : PerUnitSpec
        The optional natural unit and the name of the field's base.
    payload_type : object
        The unit-free model or collection type, with any optional annotation removed.
    source_type : object
        The field type supplied by Pydantic, which can also allow ``None``.
    inner_schema : CoreSchema
        Pydantic's schema for that type, including hooks already applied.
    handler : GetCoreSchemaHandler
        Resolves a field declared through a named alias.
    mixed_sequences : bool, optional
        Keep scalar members of a scalar-or-sequence union unwrapped.

    Returns
    -------
    CoreSchema
        A wrapped field schema with separate input and serialized JSON shapes.
    """

    # A regular model can itself have scalar `value` and `unit` fields.
    # Its envelope wraps a mapping. Root models and collections can instead
    # serialize to a list or scalar, which must be unwrapped on reload.
    object_model = (
        isinstance(payload_type, type)
        and issubclass(payload_type, BaseModel)
        and not issubclass(payload_type, RootModel)
    )
    scalar_root = has_scalar_root(payload_type, include_none=True)

    def validate_structured(
        value: object,
        next_validator: core_schema.ValidatorFunctionWrapHandler,
        info: core_schema.ValidationInfo,
        *,
        base_unit: str | None = None,
    ) -> object:
        """Normalize a labelled mapping before calling the model validator."""
        if mixed_sequences and not (
            isinstance(value, dict)
            and {VALUE_KEY, UNIT_KEY} <= value.keys()
            and is_sequence_value(value[VALUE_KEY])
        ):
            return validate_scalar(
                value, next_validator, info, spec=spec, base=spec.base, base_unit=base_unit
            )
        # Non-string units and scalar payloads on ordinary models or
        # collections can be bare data rather than unit envelopes.
        if (
            isinstance(value, dict)
            and {VALUE_KEY, UNIT_KEY} <= value.keys()
            and isinstance(value[UNIT_KEY], str)
            and (
                scalar_root
                or isinstance(value[VALUE_KEY], dict)
                or is_sequence_value(value[VALUE_KEY])
            )
            and (not object_model or isinstance(value[VALUE_KEY], dict))
        ):
            if set(value) != {VALUE_KEY, UNIT_KEY}:
                msg = "Structured unit mappings must contain only 'value' and 'unit'"
                raise ValueError(msg)
            input_unit = parse_unit(value[UNIT_KEY])
            value = value[VALUE_KEY]
            if input_unit != PER_UNIT_LABEL:
                # Pydantic exposes only previously validated sibling fields in
                # info.data, so the base must be validated before this field.
                base_value, bound_base_unit = validate_conversion_base(
                    spec,
                    base_value=info.data.get(spec.base) if info.data else None,
                    base_unit=base_unit,
                )
                # Check unit and base compatibility up front, even when the
                # model contains no numeric values to convert.
                convert_unit_magnitude(
                    0.0,
                    input_unit,
                    resolve_natural_unit(spec, base_unit=bound_base_unit),
                    base_value=base_value,
                    base_unit=bound_base_unit,
                )
                value = spec.convert_structured_field(
                    value,
                    annotation=payload_type,
                    input_unit=input_unit,
                    base_value=base_value,
                    base_unit=bound_base_unit,
                )
        return next_validator(value)

    annotation = unit_value_type(source_type, unwrap_optional=False)
    nullable = get_origin(annotation) in (Union, types.UnionType) and type(None) in get_args(
        annotation
    )
    node = inner_schema
    if nullable and node["type"] == "definition-ref" and set(node) == {"type", "schema_ref"}:
        node = handler.resolve_ref_schema(node)
    # Keep a plain optional outside the unit wrapper: bare null means no field,
    # but an enveloped null must be validated by the payload type itself.
    # Do not move the nullable node past user-supplied hooks or serializers.
    outer_nullable = node["type"] == "nullable" and set(node) <= {"type", "schema", "ref"}
    if outer_nullable:
        inner_schema = node["schema"]

    # Describe the serialized envelope separately from the accepted input.
    # Its unit is always "pu" because the stored values are already relative.
    # The marker does not include a per-unit rate's time dimension.
    scalar_output_schema, payload_schema = (
        mixed_output_schemas(payload_type, inner_schema, handler)
        if mixed_sequences
        else (inner_schema, inner_schema)
    )
    serialized_schema: core_schema.CoreSchema = core_schema.typed_dict_schema(
        unit_mapping(
            core_schema.typed_dict_field(payload_schema),
            core_schema.typed_dict_field(core_schema.literal_schema([PER_UNIT_LABEL])),
        ),
        extra_behavior="forbid",
    )
    if mixed_sequences:
        serialized_schema = core_schema.union_schema([scalar_output_schema, serialized_schema])
    if nullable and not outer_nullable:
        serialized_schema = core_schema.nullable_schema(serialized_schema)

    # The wrap serializer has already applied Pydantic's aliases and filters to
    # the model. The JSON branch describes its envelope, while the "any"
    # serializer avoids a second typed-dict pass over the completed result.
    # That second pass could, for example, remove a required None value when
    # exclude_none=True.
    serialized_result = core_schema.json_or_python_schema(
        json_schema=serialized_schema,
        python_schema=core_schema.any_schema(),
        serialization=core_schema.simple_ser_schema("any"),
    )
    # Advertise both bare model data and labelled mappings as JSON inputs.
    # Runtime conversion still happens in validate_structured before the inner
    # model schema validates the resulting value.
    wrapped = core_schema.with_info_wrap_validator_function(
        validate_structured,
        inner_schema,
        json_schema_input_schema=structured_input_schema(
            inner_schema, mixed_sequences=mixed_sequences
        ),
        # The owning model uses this metadata to find and bind the validator.
        metadata={UNIT_SPEC_METADATA_KEY: spec},
        serialization=core_schema.wrap_serializer_function_ser_schema(
            partial(serialize_structured, mixed_sequences=mixed_sequences),
            schema=inner_schema,
            return_schema=serialized_result,
            when_used="unless-none",
        ),
    )
    return core_schema.nullable_schema(wrapped) if outer_nullable else wrapped
