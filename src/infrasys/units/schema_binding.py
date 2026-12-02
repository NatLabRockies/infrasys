"""Bind per-unit validators to the natural base declared on their owning model.

Follow only Pydantic validation edges. Defaults and user metadata are data, not
schemas. Nested models manage their own bases. Aliases shared between models
must not be mutated in place.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import TYPE_CHECKING

from pydantic_core import core_schema

from .conversion import relative_unit
from .schema import UNIT_SPEC_METADATA_KEY
from .specs import PerUnitSpec

if TYPE_CHECKING:
    from pydantic import GetCoreSchemaHandler

    from .mixins import HasUnits
    from .specs import UnitSpec


def natural_base_unit(
    spec: PerUnitSpec,
    *,
    model_type: type[HasUnits],
    field_name: str | None,
    unit_specs: Mapping[str, UnitSpec],
) -> str:
    """Validate the base declaration before Pydantic starts accepting data."""
    base_spec = unit_specs.get(spec.base)
    if base_spec is None:
        msg = f"{model_type.__name__}.{field_name} references base field {spec.base!r}, which has no UnitSpec"
        raise TypeError(msg)
    if isinstance(base_spec, PerUnitSpec):
        msg = f"{model_type.__name__}.{field_name} requires a natural unit for base field {spec.base!r}"
        raise TypeError(msg)
    fields = tuple(model_type.model_fields)
    if field_name is not None and fields.index(spec.base) >= fields.index(field_name):
        msg = f"{model_type.__name__}: declare base field {spec.base!r} before {field_name!r}"
        raise TypeError(msg)
    relative_unit(spec.unit if spec.unit is not None else base_spec.unit, base_spec.unit)
    return base_spec.unit


def bind_children(
    schema: core_schema.CoreSchema,
    visit: Callable[[core_schema.CoreSchema], core_schema.CoreSchema],
) -> core_schema.CoreSchema:
    """Visit validation children without traversing serializers or metadata."""
    if schema["type"] in ("list", "set", "frozenset") and "items_schema" in schema:
        return {**schema, "items_schema": visit(schema["items_schema"])}
    if schema["type"] == "tuple":
        return {**schema, "items_schema": [visit(item) for item in schema["items_schema"]]}
    if schema["type"] == "dict":
        out = dict(schema)
        if "keys_schema" in schema:
            out["keys_schema"] = visit(schema["keys_schema"])
        if "values_schema" in schema:
            out["values_schema"] = visit(schema["values_schema"])
        return out
    if schema["type"] == "union":
        return {
            **schema,
            "choices": [
                (visit(item[0]), item[1]) if isinstance(item, tuple) else visit(item)
                for item in schema["choices"]
            ],
        }
    if schema["type"] == "json-or-python":
        return {
            **schema,
            "json_schema": visit(schema["json_schema"]),
            "python_schema": visit(schema["python_schema"]),
        }
    if schema["type"] == "chain":
        return {**schema, "steps": [visit(item) for item in schema["steps"]]}
    if schema["type"] in (
        "definitions",
        "model",
        "function-before",
        "function-after",
        "function-wrap",
        "default",
        "nullable",
    ):
        return {**schema, "schema": visit(schema["schema"])}
    return schema


def bind_reference(
    ref: core_schema.CoreSchema,
    *,
    handler: GetCoreSchemaHandler,
    visit: Callable[[core_schema.CoreSchema], core_schema.CoreSchema],
    resolving: dict[str, bool],
) -> core_schema.CoreSchema:
    """Inline a changed alias locally, leaving shared definitions untouched."""
    name = ref["schema_ref"]
    if name in resolving:
        resolving[name] = True
        return ref
    try:
        definition = handler.resolve_ref_schema(ref)
    except LookupError:
        # Recursive models finish building and binding their own schema later.
        return ref
    if definition["type"] == "model":
        return ref
    resolving[name] = False
    try:
        bound = visit(definition)
    finally:
        recursive = resolving.pop(name)
    if bound == definition:
        return ref
    if recursive:
        msg = "A recursive collection alias cannot bind per-unit items to a sibling base"
        raise TypeError(msg)
    inline = {key: value for key, value in bound.items() if key != "ref"}
    if any(key in ref for key in ("ref", "metadata", "serialization")):
        return core_schema.json_or_python_schema(
            json_schema=inline,
            python_schema=inline,
            ref=ref.get("ref"),
            metadata=ref.get("metadata"),
            serialization=ref.get("serialization"),
        )
    return inline


def bind_unit_nodes(
    schema: core_schema.CoreSchema,
    *,
    model_type: type[HasUnits],
    handler: GetCoreSchemaHandler,
    unit_specs: Mapping[str, UnitSpec],
) -> core_schema.CoreSchema:
    """Bind a model-local copy of each per-unit validator, including collection aliases."""
    resolving: dict[str, bool] = {}

    def visit(node: core_schema.CoreSchema, field_name: str | None) -> core_schema.CoreSchema:
        child = partial(visit, field_name=field_name)
        if node["type"] == "definition-ref":
            return bind_reference(node, handler=handler, visit=child, resolving=resolving)
        if node["type"] == "model" and node["cls"] is not model_type:
            return node
        if node["type"] == "model-fields":
            return {
                **node,
                "fields": {
                    name: {**field, "schema": visit(field["schema"], name)}
                    for name, field in node["fields"].items()
                },
            }
        spec = node.get("metadata", {}).get(UNIT_SPEC_METADATA_KEY)
        if node["type"] == "function-wrap" and isinstance(spec, PerUnitSpec):
            base = natural_base_unit(
                spec, model_type=model_type, field_name=field_name, unit_specs=unit_specs
            )
            function = node["function"]
            return {
                **node,
                "function": {
                    **function,
                    "function": partial(function["function"], base_unit=base),
                },
            }
        return bind_children(node, child)

    return visit(schema, None)
