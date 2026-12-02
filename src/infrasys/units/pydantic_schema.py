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

from functools import partial
from typing import TYPE_CHECKING, get_args

from pydantic_core import core_schema

from .conversion import convert_unit_input, convert_unit_magnitude, resolve_natural_unit
from .schema import PER_UNIT_LABEL, UNIT_KEY, UNIT_SPEC_METADATA_KEY, VALUE_KEY, unit_mapping
from .validation import parse_unit, reject_boolean_magnitude, validate_conversion_base

if TYPE_CHECKING:
    from pydantic import BaseModel

    from .specs import PerUnitSpec, UnitSpec


def serialize_structured(
    value: object, next_serializer: core_schema.SerializerFunctionWrapHandler
) -> dict[str, object]:
    """Serialize the model with Pydantic and mark its value as per-unit."""
    return unit_mapping(next_serializer(value), PER_UNIT_LABEL)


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


def scalar_schema(
    spec: UnitSpec,
    inner_schema: core_schema.CoreSchema,
    *,
    base: str | None = None,
) -> core_schema.CoreSchema:
    """Build the shared scalar validation schema."""
    unit_input = core_schema.typed_dict_schema(
        unit_mapping(
            core_schema.typed_dict_field(core_schema.float_schema()),
            core_schema.typed_dict_field(core_schema.str_schema(min_length=1)),
        ),
        extra_behavior="allow",
    )
    return core_schema.with_info_wrap_validator_function(
        partial(validate_scalar, spec=spec, base=base),
        inner_schema,
        json_schema_input_schema=core_schema.union_schema([inner_schema, unit_input]),
        metadata={UNIT_SPEC_METADATA_KEY: spec},
    )


def structured_schema(
    spec: PerUnitSpec,
    model_type: type[BaseModel],
    source_type: object,
    inner_schema: core_schema.CoreSchema,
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
    model_type : type[BaseModel]
        The unit-free model class, with any optional annotation removed.
    source_type : object
        The field type supplied by Pydantic, which can also allow ``None``.
    inner_schema : CoreSchema
        Pydantic's schema for that type, including hooks already applied.

    Returns
    -------
    CoreSchema
        A wrapped field schema with separate input and serialized JSON shapes.
    """

    # Pydantic calls this validator with the input, the inner validator, and
    # validation info. The closure captures this field's spec and model type.
    # The owning model's schema-binding pass supplies base_unit later, after
    # it has collected the base field's unit annotation.
    def validate_structured(
        value: object,
        next_validator: core_schema.ValidatorFunctionWrapHandler,
        info: core_schema.ValidationInfo,
        *,
        base_unit: str | None = None,
    ) -> object:
        """Normalize a labelled mapping before calling the model validator."""
        # Only mappings with a mapping-valued "value" are treated as envelopes.
        # A model with the same nested shape is ambiguous, and non-mapping
        # RootModel values are not recognized as envelopes.
        if (
            isinstance(value, dict)
            and {VALUE_KEY, UNIT_KEY} <= value.keys()
            and isinstance(value[VALUE_KEY], dict)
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
                    annotation=model_type,
                    input_unit=input_unit,
                    base_value=base_value,
                    base_unit=bound_base_unit,
                )
        return next_validator(value)

    # The field can be None, but a labelled envelope normally contains a model.
    # Unwrap only a plain nullable node. A node with additional metadata or a
    # serializer must stay intact so Pydantic's custom hooks are preserved.
    value_schema = inner_schema
    if inner_schema["type"] == "nullable" and set(inner_schema) == {"type", "schema"}:
        value_schema = inner_schema["schema"]

    # Describe the serialized envelope separately from the accepted input.
    # Its unit is always "pu" because the stored values are already relative.
    # The marker does not include a per-unit rate's time dimension.
    serialized_schema: core_schema.CoreSchema = core_schema.typed_dict_schema(
        unit_mapping(
            core_schema.typed_dict_field(value_schema),
            core_schema.typed_dict_field(core_schema.literal_schema([PER_UNIT_LABEL])),
        ),
        extra_behavior="forbid",
    )
    if type(None) in get_args(source_type):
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
    unit_input = core_schema.typed_dict_schema(
        unit_mapping(
            core_schema.typed_dict_field(value_schema),
            core_schema.typed_dict_field(core_schema.str_schema(min_length=1)),
        ),
        extra_behavior="forbid",
    )
    return core_schema.with_info_wrap_validator_function(
        validate_structured,
        inner_schema,
        json_schema_input_schema=core_schema.union_schema([inner_schema, unit_input]),
        # The owning model uses this metadata to find and bind the validator.
        metadata={UNIT_SPEC_METADATA_KEY: spec},
        serialization=core_schema.wrap_serializer_function_ser_schema(
            serialize_structured,
            schema=inner_schema,
            return_schema=serialized_result,
            when_used="unless-none",
        ),
    )
