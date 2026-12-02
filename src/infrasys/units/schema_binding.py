"""Bind per-unit validation schemas to the owning model's natural base.

A per-unit specification names a base field, but Pydantic builds individual
field schemas before the owning model's unit metadata has been collected. This
pass supplies the base unit after the model schema is available.

Only validation schema edges are traversed. Defaults and user metadata can
contain ordinary dictionaries and are not schemas. Nested models retain their
own bindings, even when they occur inside a collection.
"""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from pydantic_core import core_schema

from .schema import UNIT_SPEC_METADATA_KEY
from .specs import PerUnitSpec

if TYPE_CHECKING:
    from collections.abc import Mapping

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
    """Resolve and validate the natural-unit field used as a per-unit base."""
    base_spec = unit_specs.get(spec.base)
    if base_spec is None:
        msg = f"{model_type.__name__}.{field_name} references base field {spec.base!r}, which has no UnitSpec"
        raise TypeError(msg)
    if isinstance(base_spec, PerUnitSpec):
        msg = f"{model_type.__name__}.{field_name} requires a natural unit for base field {spec.base!r}"
        raise TypeError(msg)
    return base_spec.unit


def bind_container_nodes(
    schema: core_schema.CoreSchema,
    *,
    model_type: type[HasUnits],
    field_name: str | None,
    handler: GetCoreSchemaHandler,
) -> core_schema.CoreSchema:
    """Bind unit validators in collection items and union alternatives."""
    if schema["type"] in ("list", "set", "frozenset") and "items_schema" in schema:
        return {
            **schema,
            "items_schema": bind_unit_nodes(
                schema["items_schema"],
                model_type=model_type,
                field_name=field_name,
                handler=handler,
            ),
        }
    if schema["type"] == "tuple":
        return {
            **schema,
            "items_schema": [
                bind_unit_nodes(
                    item, model_type=model_type, field_name=field_name, handler=handler
                )
                for item in schema["items_schema"]
            ],
        }
    if schema["type"] == "dict":
        if "keys_schema" in schema:
            schema = {
                **schema,
                "keys_schema": bind_unit_nodes(
                    schema["keys_schema"],
                    model_type=model_type,
                    field_name=field_name,
                    handler=handler,
                ),
            }
        if "values_schema" in schema:
            schema = {
                **schema,
                "values_schema": bind_unit_nodes(
                    schema["values_schema"],
                    model_type=model_type,
                    field_name=field_name,
                    handler=handler,
                ),
            }
        return schema
    if schema["type"] == "union":
        return {
            **schema,
            "choices": [
                (
                    bind_unit_nodes(
                        choice[0], model_type=model_type, field_name=field_name, handler=handler
                    ),
                    choice[1],
                )
                if isinstance(choice, tuple)
                else bind_unit_nodes(
                    choice, model_type=model_type, field_name=field_name, handler=handler
                )
                for choice in schema["choices"]
            ],
        }
    return schema


def bind_unit_nodes(
    schema: core_schema.CoreSchema,
    *,
    model_type: type[HasUnits],
    handler: GetCoreSchemaHandler,
    field_name: str | None = None,
) -> core_schema.CoreSchema:
    """Bind only validation schema edges, never defaults or user metadata."""
    if schema["type"] == "definition-ref":
        try:
            resolved = handler.resolve_ref_schema(schema)
        except LookupError:
            # A recursive model may still be under construction. Pydantic
            # resolves its reference after the model's own binding pass.
            return schema
        spec = resolved.get("metadata", {}).get(UNIT_SPEC_METADATA_KEY)
        if resolved["type"] == "function-wrap" and isinstance(spec, PerUnitSpec):
            # Named aliases may be shared by models with different base units.
            # Bind a copy without changing the shared definition.
            unreferenced = {key: value for key, value in resolved.items() if key != "ref"}
            bound = bind_unit_nodes(
                unreferenced, model_type=model_type, handler=handler, field_name=field_name
            )
            if any(key in schema for key in ("ref", "metadata", "serialization")):
                # Field-local schema hooks belong outside the shared alias.
                return core_schema.json_or_python_schema(
                    json_schema=bound,
                    python_schema=bound,
                    ref=schema.get("ref"),
                    metadata=schema.get("metadata"),
                    serialization=schema.get("serialization"),
                )
            return bound
        return schema
    if schema["type"] == "model" and schema["cls"] is not model_type:
        return schema

    spec = schema.get("metadata", {}).get(UNIT_SPEC_METADATA_KEY)
    if schema["type"] == "function-wrap" and isinstance(spec, PerUnitSpec):
        base_unit = natural_base_unit(
            spec, model_type=model_type, field_name=field_name, unit_specs=model_type.unit_specs
        )
        function = schema["function"]
        return {
            **schema,
            "function": {
                **function,
                "function": partial(function["function"], base_unit=base_unit),
            },
        }

    if schema["type"] == "model-fields":
        return {
            **schema,
            "fields": {
                name: {
                    **field,
                    "schema": bind_unit_nodes(
                        field["schema"], model_type=model_type, field_name=name, handler=handler
                    ),
                }
                for name, field in schema["fields"].items()
            },
        }
    if schema["type"] in ("list", "set", "frozenset", "tuple", "dict", "union"):
        return bind_container_nodes(
            schema, model_type=model_type, field_name=field_name, handler=handler
        )
    if schema["type"] in (
        "definitions",
        "model",
        "function-before",
        "function-after",
        "function-wrap",
        "default",
        "nullable",
    ):
        return {
            **schema,
            "schema": bind_unit_nodes(
                schema["schema"], model_type=model_type, field_name=field_name, handler=handler
            ),
        }
    return schema
