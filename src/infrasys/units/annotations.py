"""Inspect field annotations used by unit-aware models.

Pydantic collects metadata from a field's outer ``Annotated`` type, but metadata
inside an optional union remains in its annotation. Collection item annotations
are separate from the collection field itself and must not be reported as the
field's unit.
"""

from __future__ import annotations

import types
from typing import TYPE_CHECKING, Annotated, TypeVar, Union, get_args, get_origin

from pydantic import BaseModel
from typing_extensions import TypeAliasType

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

Metadata = TypeVar("Metadata")


def type_parameters_in(annotation: object, parameters: tuple[object, ...]) -> tuple[object, ...]:
    """Find referenced parameters in their first-occurrence order."""
    if any(annotation is parameter for parameter in parameters):
        return (annotation,)
    if get_origin(annotation) is Annotated:
        return type_parameters_in(get_args(annotation)[0], parameters)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        # Generic Pydantic models are classes, so get_args() does not expose
        # their declared Python type parameters.
        return tuple(
            item
            for item in getattr(annotation, "__parameters__", ())
            if any(item is parameter for parameter in parameters)
        )
    found: list[object] = []
    for item in get_args(annotation):
        for parameter in type_parameters_in(item, parameters):
            if not any(parameter is existing for existing in found):
                found.append(parameter)
    return tuple(found)


def type_alias_value(annotation: object) -> object:
    """Expand a named alias, substituting its supplied type arguments."""
    alias = get_origin(annotation) or annotation
    if not isinstance(alias, TypeAliasType):
        return annotation
    value = alias.__value__
    arguments = get_args(annotation)
    if not arguments:
        return value
    parameters = alias.__type_params__
    if len(parameters) != len(arguments):
        msg = f"Unsupported type parameters in unit annotation {annotation!r}"
        raise ValueError(msg)
    bindings: dict[object, object] = dict(zip(parameters, arguments, strict=True))
    used_parameters = type_parameters_in(value, parameters)
    if not used_parameters:
        return value
    if any(value is parameter for parameter in used_parameters):
        return bindings[value]

    # A generic expression takes parameters in their order of appearance,
    # which can differ from the named alias's declared parameter order.
    substitutions = tuple(bindings[parameter] for parameter in used_parameters)
    try:
        return value[substitutions[0] if len(substitutions) == 1 else substitutions]
    except (IndexError, TypeError) as error:
        msg = f"Cannot resolve unit annotation {annotation!r}"
        raise ValueError(msg) from error


def unit_value_type(annotation: object) -> object:
    """Return the value type underlying aliases, optional and annotated fields."""
    seen_aliases: set[object] = set()
    while True:
        alias = get_origin(annotation) or annotation
        if isinstance(alias, TypeAliasType):
            if alias in seen_aliases:
                return annotation
            seen_aliases.add(alias)
            annotation = type_alias_value(annotation)
            continue
        origin = get_origin(annotation)
        if origin is Annotated:
            annotation = get_args(annotation)[0]
            continue
        if origin in (Union, types.UnionType):
            values = tuple(item for item in get_args(annotation) if item is not type(None))
            if len(values) == 1:
                annotation = values[0]
                continue
        return annotation


def is_numeric_unit_field(annotation: object) -> bool:
    """Identify fields whose declared type carries a structured value's unit.

    Every numeric field of a structured per-unit model shares the outer unit.
    Inspect the annotation rather than the input value, so labels and flags are
    not converted just because Python considers ``bool`` a subclass of ``int``.
    """
    annotation = unit_value_type(annotation)
    origin = get_origin(annotation)
    if origin in (Union, types.UnionType):
        return any(is_numeric_unit_field(item) for item in get_args(annotation))
    return (
        isinstance(annotation, type)
        and issubclass(annotation, (int, float))
        and not issubclass(annotation, bool)
    )


def contains_metadata(
    annotation: object, metadata_type: type[object], *, seen: set[object]
) -> bool:
    """Find metadata through nested models, aliases and type arguments."""
    if isinstance(annotation, metadata_type):
        return True
    alias = get_origin(annotation) or annotation
    if isinstance(alias, TypeAliasType):
        if any(contains_metadata(item, metadata_type, seen=seen) for item in get_args(annotation)):
            return True
        if alias in seen:
            return False
        seen.add(alias)
        return contains_metadata(type_alias_value(annotation), metadata_type, seen=seen)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return False
        seen.add(annotation)
        return any(
            any(contains_metadata(item, metadata_type, seen=seen) for item in info.metadata)
            or contains_metadata(info.annotation, metadata_type, seen=seen)
            for info in annotation.model_fields.values()
        )
    return any(contains_metadata(item, metadata_type, seen=seen) for item in get_args(annotation))


def field_metadata(field: FieldInfo, metadata_type: type[Metadata]) -> Metadata | None:
    """Find field-level metadata without treating collection items as fields."""
    annotation: object = field.annotation
    metadata = list(field.metadata)
    seen_aliases: set[object] = set()
    while True:
        alias = get_origin(annotation) or annotation
        if isinstance(alias, TypeAliasType):
            if alias in seen_aliases:
                break
            seen_aliases.add(alias)
            annotation = type_alias_value(annotation)
            continue
        origin = get_origin(annotation)
        if origin in (Union, types.UnionType):
            members = [item for item in get_args(annotation) if item is not type(None)]
            if len(members) == 1:
                annotation = members[0]
                continue
        if origin is Annotated:
            value_type, *items = get_args(annotation)
            metadata[:0] = items
            annotation = value_type
            continue
        break
    return next((item for item in reversed(metadata) if isinstance(item, metadata_type)), None)
