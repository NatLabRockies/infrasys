"""Public contracts for natural and per-unit annotations."""

import json
from collections.abc import Sequence
from typing import Annotated, Any, Generic, TypeVar, get_args

import pint
import pytest
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    GetPydanticSchema,
    PlainSerializer,
    RootModel,
    SerializationInfo,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    WithJsonSchema,
    field_serializer,
    field_validator,
)
from pydantic_core import core_schema
from typing_extensions import TypeAliasType

import infrasys


def test_per_unit_is_an_explicit_unit_specification() -> None:
    spec = infrasys.PerUnit("MW", base="base_power")

    assert isinstance(spec, infrasys.UnitSpec)
    assert spec.unit == "MW"
    assert spec.base == "base_power"
    inherited = infrasys.PerUnit(base="base_power")
    assert isinstance(inherited, infrasys.UnitSpec)
    assert inherited.unit is None
    assert not hasattr(infrasys.Unit("MW"), "base")
    with pytest.raises(ValueError, match="natural unit"):
        infrasys.Unit(None)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        infrasys.PerUnit("MW")  # type: ignore[call-overload]
    with pytest.raises(TypeError):
        infrasys.Unit("MW", base="base_power")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="natural"):
        infrasys.Unit("pu")
    with pytest.raises(ValueError, match="natural unit"):
        infrasys.PerUnit("", base="base_power")
    with pytest.raises(ValueError, match="base"):
        infrasys.PerUnit("MW", base="")


def test_scalar_values_use_the_declared_representation() -> None:
    class Device(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MVA")]
        natural: Annotated[float, infrasys.Unit("MW")]
        power: Annotated[float, infrasys.PerUnit("MW", base="base_power")]
        ramp: Annotated[float, infrasys.PerUnit("MW/min", base="base_power")]

    bare = Device.model_validate({"base_power": 100, "natural": 50, "power": 0.5, "ramp": 0.1})
    labelled = Device.model_validate(
        {
            "base_power": 100,
            "natural": {"value": 50000, "unit": "kW"},
            "power": {"value": 0.5, "unit": "pu"},
            "ramp": {"value": 600, "unit": "MW/hour"},
        }
    )

    assert (bare.natural, bare.power, bare.ramp) == (50.0, 0.5, 0.1)
    assert (labelled.natural, labelled.power, labelled.ramp) == (50.0, 0.5, 0.1)


def test_per_unit_without_a_unit_inherits_the_base_field_unit() -> None:
    class Device(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        power: Annotated[float, infrasys.PerUnit(base="base_power")]

    bare = Device.model_validate({"base_power": 100, "power": 0.5})
    labelled = Device.model_validate({"base_power": 100, "power": {"value": 50000, "unit": "kW"}})
    assert bare.power == labelled.power == 0.5
    with infrasys.unit_system(infrasys.UnitSystem.NATURAL_UNITS):
        assert "power='50 MW'" in repr(labelled)


def test_per_unit_with_a_rate_requires_an_explicit_natural_unit() -> None:
    class Device(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        ramp: Annotated[float, infrasys.PerUnit(base="base_power")]

    with pytest.raises(ValidationError, match="incompatible"):
        Device.model_validate({"base_power": 100, "ramp": {"value": 10, "unit": "MW/min"}})


def test_per_unit_display_uses_the_declared_natural_and_rate_units() -> None:
    class DisplayDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MVA")]
        power: Annotated[float, infrasys.PerUnit("MW", base="base_power")]
        ramp: Annotated[float, infrasys.PerUnit("MW/min", base="base_power")]

    device = DisplayDevice(base_power=100, power=0.5, ramp=0.1)
    with infrasys.unit_system(infrasys.UnitSystem.NATURAL_UNITS):
        assert "power='50 MW'" in repr(device)
        assert "ramp='10 MW/min'" in repr(device)
    with infrasys.unit_system(infrasys.UnitSystem.COMPONENT_BASE):
        assert "ramp='0.1 pu/min'" in repr(device)


class Limits(BaseModel):
    minimum: float
    maximum: float


class Device(infrasys.HasPerUnit, infrasys.Component):
    base_power: Annotated[float, infrasys.Unit("MVA")]
    limits: Annotated[Limits, infrasys.PerUnit("MW", base="base_power")]


@pytest.mark.parametrize(
    ("limits", "expected"),
    [
        (Limits(minimum=20, maximum=80), (20.0, 80.0)),
        ({"minimum": 20, "maximum": 80}, (20.0, 80.0)),
        ({"value": {"minimum": 20, "maximum": 80}, "unit": "pu"}, (20.0, 80.0)),
        ({"value": {"minimum": 20000, "maximum": 80000}, "unit": "kW"}, (0.2, 0.8)),
    ],
)
def test_structured_values_use_the_declared_representation(
    limits: object, expected: tuple[float, float]
) -> None:
    device = Device.model_validate({"name": "g", "base_power": 100, "limits": limits})
    assert (device.limits.minimum, device.limits.maximum) == expected


def test_structured_per_unit_without_a_unit_inherits_the_base_unit() -> None:
    class DeviceWithInheritedUnit(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MVA")]
        limits: Annotated[Limits, infrasys.PerUnit(base="base_power")]

    device = DeviceWithInheritedUnit.model_validate(
        {
            "base_power": 100,
            "limits": {"value": {"minimum": 20000, "maximum": 80000}, "unit": "kW"},
        }
    )
    assert (device.limits.minimum, device.limits.maximum) == (0.2, 0.8)
    restored = DeviceWithInheritedUnit.model_validate_json(
        device.model_dump_json(warnings="error")
    )
    assert restored.limits == device.limits
    assert DeviceWithInheritedUnit.unit_specs["limits"].unit == "MVA"


def test_structured_json_schema_accepts_natural_input_and_marks_output() -> None:
    validation = Device.model_json_schema(mode="validation")["properties"]["limits"]
    envelope = next(item for item in validation["anyOf"] if item.get("type") == "object")
    assert envelope["properties"]["unit"]["type"] == "string"
    serialization = Device.model_json_schema(mode="serialization")["properties"]["limits"]
    assert serialization["properties"]["unit"]["const"] == "pu"

    device = Device.model_validate_json(
        '{"name":"g","base_power":100,"limits":'
        '{"value":{"minimum":20000,"maximum":80000},"unit":"kW"}}'
    )
    assert (device.limits.minimum, device.limits.maximum) == (0.2, 0.8)


def test_structured_serialization_preserves_filters_aliases_and_context() -> None:
    class AliasedLimits(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        minimum: float = Field(alias="lo")
        maximum: float = Field(alias="hi")
        hidden: float = Field(default=3, exclude=True)

        @field_serializer("minimum")
        def scale_for_output(self, value: float, info: SerializationInfo) -> float:
            return value * 2 if info.context == {"double": True} else value

    class AliasedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[AliasedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = AliasedDevice.model_validate({"base_power": 100, "limits": {"lo": 0.2, "hi": 0.8}})
    expected = {"base_power": 100.0, "limits": {"value": {"lo": 0.4}, "unit": "pu"}}
    assert (
        device.model_dump(
            by_alias=True,
            exclude={"limits": {"maximum"}},
            context={"double": True},
            warnings="error",
        )
        == expected
    )
    assert (
        json.loads(
            device.model_dump_json(
                by_alias=True,
                exclude={"limits": {"maximum"}},
                context={"double": True},
                warnings="error",
            )
        )
        == expected
    )
    assert device.model_dump(include={"limits": {"minimum"}}, by_alias=True, warnings="error") == {
        "limits": {"value": {"lo": 0.2}, "unit": "pu"}
    }


def test_serialized_envelope_keeps_a_null_value_when_excluding_none() -> None:
    class DeviceWithNullSerializer(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[
            Limits,
            PlainSerializer(lambda value: None, return_type=type(None)),
            infrasys.PerUnit("MW", base="base_power"),
        ]

    device = DeviceWithNullSerializer.model_validate(
        {"base_power": 100, "limits": {"minimum": 0.2, "maximum": 0.8}}
    )
    expected = {"base_power": 100.0, "limits": {"value": None, "unit": "pu"}}
    assert device.model_dump(exclude_none=True, warnings="error") == expected
    assert json.loads(device.model_dump_json(exclude_none=True, warnings="error")) == expected


def test_recursive_unit_free_model_schema_and_json_round_trip() -> None:
    class Node(BaseModel):
        value: float
        child: "Node | None" = None

    class Tree(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        root: Annotated[Node, infrasys.PerUnit("MW", base="base_power")]

    tree = Tree.model_validate(
        {"base_power": 100, "root": {"value": 0.2, "child": {"value": 0.8}}}
    )
    schema = Tree.model_json_schema(mode="serialization")
    assert schema["properties"]["root"]["properties"]["unit"]["const"] == "pu"
    restored = Tree.model_validate_json(tree.model_dump_json(warnings="error"))
    assert restored == tree

    class OptionalTree(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        root: Annotated[Node | None, infrasys.PerUnit("MW", base="base_power")]

    optional = OptionalTree.model_validate(tree.model_dump())
    assert OptionalTree.model_json_schema(mode="serialization")
    assert OptionalTree.model_validate_json(optional.model_dump_json(warnings="error")) == optional


def test_optional_structured_schema_only_allows_null_for_the_whole_field() -> None:
    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[Limits | None, infrasys.PerUnit("MW", base="base_power")]

    assert OptionalDevice.model_validate({"base_power": 100, "limits": None}).limits is None
    with pytest.raises(ValidationError):
        OptionalDevice.model_validate({"base_power": 100, "limits": {"value": None, "unit": "pu"}})
    for mode in ("validation", "serialization"):
        schema = OptionalDevice.model_json_schema(mode=mode)["properties"]["limits"]
        envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
        assert envelope["properties"]["value"]["$ref"].endswith("/Limits")


def test_nullable_collection_alias_distinguishes_a_missing_field_from_a_missing_payload() -> None:
    MaybeSamples = TypeAliasType("MaybeSamples", list[float] | None)

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[MaybeSamples, infrasys.PerUnit(base="base")]
        pair: Annotated[tuple[float, None], infrasys.PerUnit(base="base")] = (0.5, None)

    meter = Meter(samples=None)
    assert meter.model_dump(mode="json")["samples"] is None
    assert Meter.model_validate_json(meter.model_dump_json()) == meter
    properties = Meter.model_json_schema(mode="serialization")["properties"]
    assert {"type": "null"} in properties["samples"].get("anyOf", [])
    assert properties["pair"]["type"] == "object"  # Only its second item is nullable.
    for label in ("MW", "pu"):
        with pytest.raises(ValidationError):
            Meter.model_validate({"samples": {"value": None, "unit": label}})


def test_nullable_root_model_with_a_null_root_round_trips_distinct_from_none() -> None:
    class Samples(RootModel[list[float] | None]):
        pass

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[Samples | None, infrasys.PerUnit(base="base")]

    for value in (None, Samples(None), Samples([0.5])):
        meter = Meter(samples=value)
        assert Meter.model_validate_json(meter.model_dump_json()) == meter


def test_optional_structured_value_preserves_before_validator() -> None:
    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[
            Limits | None,
            BeforeValidator(
                lambda value: {"minimum": 0.2, "maximum": 0.8} if value is None else value
            ),
            infrasys.PerUnit("MW", base="base_power"),
        ]

    device = OptionalDevice.model_validate({"base_power": 100, "limits": None})
    assert device.limits == Limits(minimum=0.2, maximum=0.8)


def test_optional_structured_schema_preserves_custom_serialization() -> None:
    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[
            Limits | None,
            PlainSerializer(
                lambda value: {"amount": value.minimum},
                return_type=dict[str, float],
                when_used="unless-none",
            ),
            infrasys.PerUnit("MW", base="base_power"),
        ]

    device = OptionalDevice.model_validate(
        {"base_power": 100, "limits": {"minimum": 0.2, "maximum": 0.8}}
    )
    assert device.model_dump(warnings="error")["limits"] == {
        "value": {"amount": 0.2},
        "unit": "pu",
    }
    schema = OptionalDevice.model_json_schema(mode="serialization")["properties"]["limits"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    payload = envelope["properties"]["value"]
    value_schema = next(item for item in payload["anyOf"] if item.get("type") == "object")
    assert value_schema["additionalProperties"]["type"] == "number"


def test_optional_schema_preserves_source_dependent_hooks() -> None:
    def schema_for_source(source: Any, handler: GetCoreSchemaHandler) -> core_schema.CoreSchema:
        is_optional = type(None) in get_args(source)
        result = "optional" if is_optional else 42
        return core_schema.no_info_after_validator_function(
            lambda value: value,
            handler(source),
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda value: result,
                return_schema=core_schema.str_schema()
                if is_optional
                else core_schema.int_schema(),
                when_used="unless-none",
            ),
        )

    OptionalLimits = Annotated[Limits | None, GetPydanticSchema(schema_for_source)]

    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[OptionalLimits, infrasys.PerUnit("MW", base="base_power")]

    device = OptionalDevice.model_validate(
        {"base_power": 100, "limits": {"minimum": 0.2, "maximum": 0.8}}
    )
    assert device.model_dump(warnings="error")["limits"] == {"value": "optional", "unit": "pu"}
    schema = OptionalDevice.model_json_schema(mode="serialization")["properties"]["limits"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    # Wrapping must preserve the native serializer's contract, including its
    # handling of None, rather than regenerating the hook on non-optional Limits.
    assert envelope["properties"]["value"] == TypeAdapter(OptionalLimits).json_schema(
        mode="serialization"
    )
    assert OptionalDevice(base_power=100, limits=None).model_dump()["limits"] is None


def test_optional_schema_preserves_explicit_json_schema() -> None:
    CustomLimits = Annotated[
        Limits,
        WithJsonSchema({"type": "object", "properties": {"custom": {"type": "number"}}}),
    ]

    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[CustomLimits | None, infrasys.PerUnit("MW", base="base_power")]

    schema = OptionalDevice.model_json_schema(mode="serialization")["properties"]["limits"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    assert envelope["properties"]["value"]["properties"]["custom"]["type"] == "number"


def test_optional_schema_preserves_serializer_inside_the_union() -> None:
    SerializedLimits = Annotated[
        Limits,
        PlainSerializer(lambda value: {"amount": value.minimum}, return_type=dict[str, float]),
    ]

    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[SerializedLimits | None, infrasys.PerUnit("MW", base="base_power")]

    device = OptionalDevice.model_validate(
        {"base_power": 100, "limits": {"minimum": 0.2, "maximum": 0.8}}
    )
    assert device.model_dump(warnings="error")["limits"] == {
        "value": {"amount": 0.2},
        "unit": "pu",
    }
    schema = OptionalDevice.model_json_schema(mode="serialization")["properties"]["limits"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    assert envelope["properties"]["value"]["additionalProperties"]["type"] == "number"


@pytest.mark.parametrize("json_input", [False, True])
@pytest.mark.parametrize("inherit_unit", [False, True])
def test_per_unit_values_inside_lists_use_the_owning_model_base(
    json_input: bool, inherit_unit: bool
) -> None:
    spec = (
        infrasys.PerUnit(base="base_power")
        if inherit_unit
        else infrasys.PerUnit("MW", base="base_power")
    )

    class Profile(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        values: list[Annotated[float, spec]]

    data = {"base_power": 100, "values": [0.2, {"value": 50, "unit": "MW"}]}
    profile = (
        Profile.model_validate_json(json.dumps(data))
        if json_input
        else Profile.model_validate(data)
    )
    assert profile.values == [0.2, 0.5]
    assert Profile.model_validate_json(profile.model_dump_json()).values == [0.2, 0.5]


def test_per_unit_values_inside_nested_containers_use_the_owning_model_base() -> None:
    value_type = Annotated[float, infrasys.PerUnit("MW", base="base_power")]

    class Profile(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        values: dict[str, list[value_type]]
        pair: tuple[value_type, value_type]
        choice: list[value_type | str]

    profile = Profile.model_validate(
        {
            "base_power": 100,
            "values": {"a": [{"value": 50, "unit": "MW"}]},
            "pair": [{"value": 20, "unit": "MW"}, 0.8],
            "choice": [{"value": 30, "unit": "MW"}, "unknown"],
        }
    )
    assert profile.values == {"a": [0.5]}
    assert profile.pair == (0.2, 0.8)
    assert profile.choice == [0.3, "unknown"]


def test_per_unit_values_inside_lists_require_a_natural_unit_base() -> None:
    with pytest.raises(TypeError, match="missing_base"):

        class MissingBase(infrasys.HasUnits, BaseModel):
            values: list[Annotated[float, infrasys.PerUnit("MW", base="missing_base")]]

    with pytest.raises(TypeError, match="natural"):

        class RelativeBase(infrasys.HasUnits, BaseModel):
            base_power: Annotated[float, infrasys.Unit("MW")]
            relative: Annotated[float, infrasys.PerUnit("MW", base="base_power")]
            values: list[Annotated[float, infrasys.PerUnit("MW", base="relative")]]


@pytest.mark.parametrize(("unit", "base_unit"), [("MW", "kV"), ("kWh", "MW")])
def test_per_unit_declaration_rejects_an_incompatible_base(unit: str, base_unit: str) -> None:
    with pytest.raises(ValueError, match="incompatible with base"):

        class InvalidBase(infrasys.HasUnits, BaseModel):
            base: Annotated[float, infrasys.Unit(base_unit)]
            power: Annotated[float, infrasys.PerUnit(unit, base="base")]


@pytest.mark.parametrize(
    ("base_unit", "natural_unit"),
    [("not_a_physical_unit", None), ("not_a_physical_unit", "MW"), ("MW", "not_a_physical_unit")],
)
def test_per_unit_declaration_rejects_unknown_units(
    base_unit: str, natural_unit: str | None
) -> None:
    with pytest.raises(pint.UndefinedUnitError, match="not_a_physical_unit"):

        class InvalidBase(infrasys.HasUnits, BaseModel):
            base: Annotated[float, infrasys.Unit(base_unit)]
            power: Annotated[float, infrasys.PerUnit(natural_unit, base="base")]


def test_labelled_structured_input_validates_units_without_numeric_values() -> None:
    class OptionalLimits(BaseModel):
        minimum: float | None = None

    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[OptionalLimits, infrasys.PerUnit("MW", base="base_power")]

    with pytest.raises(ValidationError, match="Unknown unit"):
        OptionalDevice.model_validate(
            {"base_power": 100, "limits": {"value": {"minimum": None}, "unit": "invalidunit"}}
        )


def test_labelled_structured_values_convert_unit_free_numeric_aliases() -> None:
    Magnitude = TypeAliasType("Magnitude", float)

    class AliasedLimits(BaseModel):
        minimum: Magnitude

    class AliasedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[AliasedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = AliasedDevice.model_validate(
        {"base_power": 100, "limits": {"value": {"minimum": 20}, "unit": "MW"}}
    )
    assert device.limits.minimum == 0.2


def test_labelled_structured_values_convert_generic_collection_aliases() -> None:
    Item = TypeVar("Item")
    Items = TypeAliasType("Items", list[Item], type_params=(Item,))

    class AliasedLimits(BaseModel):
        values: Items[float]

    class AliasedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[AliasedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = AliasedDevice.model_validate(
        {"base_power": 100, "limits": {"value": {"values": [20, 80]}, "unit": "MW"}}
    )
    assert device.limits.values == [0.2, 0.8]


def test_generic_aliases_preserve_type_parameter_order_and_unused_parameters() -> None:
    First = TypeVar("First")
    Second = TypeVar("Second")
    Swapped = TypeAliasType("Swapped", tuple[Second, First], type_params=(First, Second))
    Partial = TypeAliasType("Partial", list[Second], type_params=(First, Second))

    class AliasedLimits(BaseModel):
        pair: Swapped[str, float]
        values: Partial[str, float]

    class AliasedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[AliasedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = AliasedDevice.model_validate(
        {
            "base_power": 100,
            "limits": {"value": {"pair": [20, "high"], "values": [40]}, "unit": "MW"},
        }
    )
    assert device.limits.pair == (0.2, "high")
    assert device.limits.values == [0.4]


def test_generic_alias_parameter_order_ignores_annotated_metadata() -> None:
    First = TypeVar("First")
    Second = TypeVar("Second")
    Triplet = TypeAliasType(
        "Triplet", tuple[Annotated[float, Second], First, Second], type_params=(First, Second)
    )

    class AliasedLimits(BaseModel):
        values: Triplet[str, float]

    class AliasedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[AliasedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = AliasedDevice.model_validate(
        {
            "base_power": 100,
            "limits": {"value": {"values": [20, "high", 40]}, "unit": "MW"},
        }
    )
    assert device.limits.values == (0.2, "high", 0.4)


def test_labelled_structured_values_convert_aliased_generic_models() -> None:
    Magnitude = TypeVar("Magnitude")

    class Limits(BaseModel, Generic[Magnitude]):
        minimum: Magnitude

    GenericLimits = TypeAliasType("GenericLimits", Limits[Magnitude], type_params=(Magnitude,))

    class Payload(BaseModel):
        limits: GenericLimits[float]

    class Device(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        direct: Annotated[GenericLimits[float], infrasys.PerUnit("MW", base="base_power")]
        nested: Annotated[Payload, infrasys.PerUnit("MW", base="base_power")]

    device = Device.model_validate(
        {
            "base_power": 100,
            "direct": {"value": {"minimum": 20}, "unit": "MW"},
            "nested": {"value": {"limits": {"minimum": 40}}, "unit": "MW"},
        }
    )
    assert device.direct.minimum == 0.2
    assert device.nested.limits.minimum == 0.4


def test_nested_unit_free_structures_convert_labelled_values() -> None:
    class NestedLimits(BaseModel):
        bounds: Limits

    class NestedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[NestedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = NestedDevice.model_validate(
        {
            "base_power": 100,
            "limits": {
                "value": {"bounds": {"minimum": 20, "maximum": 80}},
                "unit": "MW",
            },
        }
    )
    assert (device.limits.bounds.minimum, device.limits.bounds.maximum) == (0.2, 0.8)


def test_labelled_unit_free_collections_convert_numeric_values() -> None:
    class Profile(BaseModel):
        points: list[float]
        named: dict[str, float]
        pair: tuple[float, float]
        optional: list[float] | None

    class ProfileDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        profile: Annotated[Profile, infrasys.PerUnit("MW", base="base_power")]

    device = ProfileDevice.model_validate(
        {
            "base_power": 100,
            "profile": {
                "value": {
                    "points": [20, 80],
                    "named": {"maximum": 50},
                    "pair": [10, 30],
                    "optional": [40, 60],
                },
                "unit": "MW",
            },
        }
    )
    assert device.profile.points == [0.2, 0.8]
    assert device.profile.named == {"maximum": 0.5}
    assert device.profile.pair == (0.1, 0.3)
    assert device.profile.optional == [0.4, 0.6]


@pytest.mark.parametrize(("raw", "expected"), [([50.0], [0.5]), ({"a": 25.0}, {"a": 0.25})])
def test_labelled_collection_unions_convert_the_selected_shape(
    raw: object, expected: object
) -> None:
    class Samples(BaseModel):
        values: list[float] | dict[str, float]
        history: Sequence[float]

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")]
        samples: Annotated[Samples, infrasys.PerUnit(base="base")]

    device = Meter.model_validate(
        {"base": 100, "samples": {"value": {"values": raw, "history": [75]}, "unit": "MW"}}
    )
    assert device.samples.values == expected
    assert device.samples.history == [0.75]
    assert Meter.model_validate_json(device.model_dump_json()) == device


@pytest.mark.parametrize(
    "bare", [{"value": 0.25, "unit": 0.75}, {"value": "0.25", "unit": "0.75"}]
)
def test_value_and_unit_can_be_keys_in_a_bare_mapping(bare: dict[str, object]) -> None:
    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        readings: Annotated[dict[str, float] | list[float], infrasys.PerUnit(base="base")]

    class MappingMeter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        readings: Annotated[dict[str, float], infrasys.PerUnit(base="base")]

    for model in (Meter, MappingMeter):
        meter = model.model_validate({"readings": bare})
        assert meter.readings == {"value": 0.25, "unit": 0.75}
        assert model.model_validate_json(meter.model_dump_json()) == meter
        labelled = {"value": {"value": 25, "unit": 75}, "unit": "MW"}
        assert model.model_validate({"readings": labelled}) == meter
        with pytest.raises(ValidationError):
            model.model_validate({"readings": {**labelled, "unit": 42}})


def test_bare_mapping_can_use_value_and_unit_as_sequence_keys() -> None:
    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        readings: Annotated[dict[str, list[float]], infrasys.PerUnit(base="base")]

    readings = {"value": [0.25], "unit": [0.75]}
    meter = Meter.model_validate({"readings": readings})
    assert meter.readings == readings
    assert Meter.model_validate_json(meter.model_dump_json()) == meter


def test_bare_mapping_can_use_a_null_value_key() -> None:
    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        readings: Annotated[dict[str, float | None], infrasys.PerUnit(base="base")]

    meter = Meter.model_validate({"readings": {"value": None, "unit": "0.75"}})
    assert meter.readings == {"value": None, "unit": 0.75}
    assert Meter.model_validate_json(meter.model_dump_json()) == meter


def test_scalar_root_model_accepts_a_labelled_scalar() -> None:
    class Reading(RootModel[float]):
        pass

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        reading: Annotated[Reading, infrasys.PerUnit(base="base")]

    meter = Meter.model_validate({"reading": {"value": 50, "unit": "MW"}})
    assert meter.reading.root == 0.5
    assert Meter.model_validate_json(meter.model_dump_json()) == meter


def test_scalar_root_or_mapping_converts_the_selected_payload() -> None:
    class Reading(RootModel[float]):
        pass

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        reading: Annotated[Reading | dict[str, float], infrasys.PerUnit(base="base")]

    scalar = Meter.model_validate({"reading": {"value": 50, "unit": "MW"}})
    assert scalar.reading == Reading(0.5)
    assert Meter.model_validate_json(scalar.model_dump_json()) == scalar
    mapping = Meter.model_validate({"reading": {"value": {"a": 25}, "unit": "MW"}})
    assert mapping.reading == {"a": 0.25}
    assert Meter.model_validate_json(mapping.model_dump_json()) == mapping


def test_nullable_list_root_does_not_conflict_with_a_scalar_root() -> None:
    class Scalar(RootModel[float]):
        pass

    class Series(RootModel[list[float] | None]):
        pass

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        reading: Annotated[Scalar | Series, infrasys.PerUnit(base="base")]

    for value, expected in (
        (50, Scalar(0.5)),
        ([25, 75], Series([0.25, 0.75])),
        (None, Series(None)),
    ):
        meter = Meter.model_validate({"reading": {"value": value, "unit": "MW"}})
        assert meter.reading == expected
        assert Meter.model_validate_json(meter.model_dump_json()) == meter


@pytest.mark.parametrize("label", ["offline", "50", True])
def test_scalar_root_union_preserves_explicit_labels(label: str | bool) -> None:
    class Reading(RootModel[float]):
        pass

    class Payload(BaseModel):
        reading: Reading | str | bool

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        payload: Annotated[Payload, infrasys.PerUnit(base="base")]

    meter = Meter.model_validate({"payload": {"value": {"reading": label}, "unit": "MW"}})
    assert meter.payload.reading == label
    numeric = Meter.model_validate({"payload": {"value": {"reading": 50}, "unit": "MW"}})
    assert numeric.payload.reading == Reading(0.5)


def test_labelled_scalar_root_union_rejects_ambiguous_branches() -> None:
    class FloatReading(RootModel[float]):
        pass

    class IntegerReading(RootModel[int]):
        pass

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        reading: Annotated[FloatReading | IntegerReading, infrasys.PerUnit(base="base")]

    with pytest.raises(ValidationError, match="unambiguous scalar branch"):
        Meter.model_validate({"reading": {"value": 50, "unit": "MW"}})


def test_labelled_collection_union_rejects_ambiguous_element_units() -> None:
    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")]
        samples: Annotated[list[float] | list[str], infrasys.PerUnit(base="base")]

    with pytest.raises(ValidationError, match="unambiguous"):
        Meter.model_validate({"base": 100, "samples": {"value": ["50"], "unit": "MW"}})


@pytest.mark.parametrize(
    ("natural", "expected"),
    [
        ({"value": [], "unit": "MW"}, {"value": [], "unit": "pu"}),
        ({"value": [25, 50], "unit": "MW"}, {"value": [0.25, 0.5], "unit": "pu"}),
    ],
)
def test_labelled_float_list_and_root_model_use_the_same_envelope(
    natural: dict[str, object], expected: dict[str, object]
) -> None:
    class Samples(RootModel[list[float]]):
        pass

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")]
        samples: Annotated[Samples, infrasys.PerUnit(base="base")]
        plain: Annotated[list[float], infrasys.PerUnit(base="base")]

    device = Meter.model_validate({"base": 100, "samples": natural, "plain": natural})
    assert device.samples.root == device.plain == expected["value"]
    assert device.model_dump(mode="json") == {
        "base": 100.0,
        "samples": expected,
        "plain": expected,
    }
    assert Meter.model_validate_json(device.model_dump_json()) == device


@pytest.mark.parametrize(("values", "natural_values"), [([], []), ([0.25, 0.75], [25, 75])])
def test_scalar_or_list_per_unit_round_trips_lists_with_one_unit(
    values: list[float], natural_values: list[int]
) -> None:
    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[float | list[float], infrasys.PerUnit(base="base")]

    meter = Meter.model_validate({"samples": values})
    envelope = {"value": values, "unit": "pu"}
    assert meter.model_dump(mode="json", warnings="error")["samples"] == envelope
    assert Meter.model_validate({"samples": envelope}) == meter
    assert Meter.model_validate_json(meter.model_dump_json(warnings="error")) == meter
    natural = {"value": natural_values, "unit": "MW"}
    assert Meter.model_validate({"samples": natural}) == meter


def test_scalar_or_list_per_unit_keeps_scalar_behavior() -> None:
    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[float | list[float], infrasys.PerUnit(base="base")]

    meter = Meter.model_validate({"samples": {"value": 25, "unit": "MW"}})
    assert meter.samples == 0.25
    assert meter.model_dump(mode="json", warnings="error")["samples"] == 0.25
    assert Meter.model_validate_json(meter.model_dump_json(warnings="error")) == meter
    assert (
        Meter.model_validate({"samples": {"value": 25, "unit": "MW", "source": "meter"}}) == meter
    )
    with pytest.raises(ValidationError):
        Meter.model_validate({"samples": True})

    choices = Meter.model_json_schema(mode="validation")["properties"]["samples"]["anyOf"]
    assert any(
        choice.get("additionalProperties") is not False
        and choice.get("properties", {}).get("value", {}).get("type") == "number"
        for choice in choices
    )


def test_scalar_or_list_per_unit_preserves_union_hooks_and_schema() -> None:
    seen: list[object] = []

    def record(value: object) -> object:
        seen.append(value)
        return value

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[
            float | list[float],
            BeforeValidator(record),
            PlainSerializer(lambda value: value, return_type=float | list[float]),
            infrasys.PerUnit(base="base"),
        ]

    meter = Meter.model_validate({"samples": {"value": [25, 75], "unit": "MW"}})
    assert meter.samples == [0.25, 0.75]
    assert seen == [[0.25, 0.75]]
    assert meter.model_dump(warnings="error")["samples"] == {"value": [0.25, 0.75], "unit": "pu"}
    assert Meter.model_validate_json(meter.model_dump_json(warnings="error")) == meter

    class PlainMeter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[float | list[float], infrasys.PerUnit(base="base")]

    choices = PlainMeter.model_json_schema(mode="serialization")["properties"]["samples"]["anyOf"]
    assert {choice.get("type") for choice in choices} == {"number", "object"}
    envelope = next(choice for choice in choices if choice.get("type") == "object")
    assert envelope["properties"]["value"]["type"] == "array"
    assert envelope["properties"]["unit"]["const"] == "pu"
    plain = PlainMeter(samples=[0.25, 0.75])
    assert plain.model_dump(include={"samples": {1}}, warnings="error") == {
        "samples": {"value": [0.75], "unit": "pu"}
    }


def test_optional_scalar_or_list_alias_round_trips() -> None:
    Samples = TypeAliasType("Samples", float | list[float] | None)

    class Meter(infrasys.HasUnits, BaseModel):
        base: Annotated[float, infrasys.Unit("MW")] = 100
        samples: Annotated[Samples, infrasys.PerUnit(base="base")]

    for value, expected in ((None, None), (0.25, 0.25), ([], {"value": [], "unit": "pu"})):
        meter = Meter.model_validate({"samples": value})
        assert meter.model_dump(warnings="error")["samples"] == expected
        assert Meter.model_validate_json(meter.model_dump_json(warnings="error")) == meter


def test_labelled_structured_values_validate_once_with_context() -> None:
    observations: list[tuple[float, object]] = []

    class CheckedLimits(BaseModel):
        minimum: float

        @field_validator("minimum")
        @classmethod
        def record_validation(cls, value: float, info: ValidationInfo) -> float:
            observations.append((value, info.context))
            return value

    class CheckedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[CheckedLimits, infrasys.PerUnit("MW", base="base_power")]

    device = CheckedDevice.model_validate(
        {"base_power": 100, "limits": {"value": {"minimum": 20}, "unit": "MW"}},
        context={"source": "test"},
    )
    assert device.limits.minimum == 0.2
    assert observations == [(0.2, {"source": "test"})]


def test_structured_per_unit_values_survive_copy_assignment_and_json() -> None:
    device = Device(name="g", base_power=100, limits=Limits(minimum=0.2, maximum=0.8))
    with infrasys.System(name="test") as system:
        system.add_component(device)
        copied = system.copy_component(device, name="copy")

    device.limits = device.limits
    restored = Device.model_validate_json(device.model_dump_json())
    for actual in (device, copied, restored):
        assert (actual.limits.minimum, actual.limits.maximum) == (0.2, 0.8)


def test_per_unit_base_must_reference_a_natural_unit_field() -> None:
    with pytest.raises(TypeError, match="natural"):

        class InvalidDevice(infrasys.HasUnits, BaseModel):
            base_power: Annotated[float, infrasys.Unit("MVA")]
            relative_base: Annotated[float, infrasys.PerUnit("MW", base="base_power")]
            rating: Annotated[float, infrasys.PerUnit("MW", base="relative_base")]


def test_labelled_structured_values_reject_unknown_fields() -> None:
    class ExtraLimits(BaseModel):
        model_config = ConfigDict(extra="allow")
        minimum: float

    class ExtraDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[ExtraLimits, infrasys.PerUnit("MW", base="base_power")]

    with pytest.raises(ValidationError, match="unknown field"):
        ExtraDevice.model_validate(
            {
                "base_power": 100,
                "limits": {"value": {"minimum": 20, "maximum": 80}, "unit": "MW"},
            }
        )


def test_labelled_structured_values_reject_untyped_fields() -> None:
    class UntypedLimits(BaseModel):
        minimum: object

    class UntypedDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[UntypedLimits, infrasys.PerUnit("MW", base="base_power")]

    with pytest.raises(ValidationError, match="explicit field types"):
        UntypedDevice.model_validate(
            {"base_power": 100, "limits": {"value": {"minimum": 20}, "unit": "MW"}}
        )


def test_per_unit_structures_reject_nested_unit_annotations() -> None:
    class UnitAwareLimits(BaseModel):
        minimum: Annotated[float, infrasys.Unit("MW")] | None = None

    class NestedLimits(BaseModel):
        bounds: list[UnitAwareLimits]

    with pytest.raises(TypeError, match="unit-free"):

        class InvalidDevice(infrasys.HasUnits, BaseModel):
            base_power: Annotated[float, infrasys.Unit("MVA")]
            limits: Annotated[NestedLimits, infrasys.PerUnit("MW", base="base_power")]


def test_per_unit_structures_reject_units_hidden_in_named_aliases() -> None:
    NaturalPower = TypeAliasType("NaturalPower", Annotated[float, infrasys.Unit("MW")])

    class UnitAwareLimits(BaseModel):
        minimum: NaturalPower

    with pytest.raises(TypeError, match="unit-free"):

        class InvalidDevice(infrasys.HasUnits, BaseModel):
            base_power: Annotated[float, infrasys.Unit("MW")]
            limits: Annotated[UnitAwareLimits, infrasys.PerUnit("MW", base="base_power")]


def test_per_unit_structures_reject_units_in_generic_alias_arguments() -> None:
    Item = TypeVar("Item")
    Items = TypeAliasType("Items", list[Item], type_params=(Item,))

    class UnitAwareLimits(BaseModel):
        safe_values: Items[float]
        values: Items[Annotated[float, infrasys.Unit("MW")]]

    with pytest.raises(TypeError, match="unit-free"):

        class InvalidDevice(infrasys.HasUnits, BaseModel):
            base_power: Annotated[float, infrasys.Unit("MW")]
            limits: Annotated[UnitAwareLimits, infrasys.PerUnit("MW", base="base_power")]


def test_per_unit_structures_reject_inner_unit_annotations() -> None:
    class UnitAwareLimits(BaseModel):
        minimum: Annotated[float, infrasys.Unit("MW")]

    with pytest.raises(TypeError, match="unit-free"):

        class InvalidDevice(infrasys.HasUnits, BaseModel):
            base_power: Annotated[float, infrasys.Unit("MVA")]
            limits: Annotated[UnitAwareLimits, infrasys.PerUnit("MW", base="base_power")]
