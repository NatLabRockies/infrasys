"""Public contracts for natural and per-unit annotations."""

import json
from typing import Annotated, Any, Generic, TypeVar, get_args

import pytest
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    GetCoreSchemaHandler,
    GetPydanticSchema,
    PlainSerializer,
    SerializationInfo,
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

    class OptionalDevice(infrasys.HasUnits, BaseModel):
        base_power: Annotated[float, infrasys.Unit("MW")]
        limits: Annotated[
            Limits | None,
            GetPydanticSchema(schema_for_source),
            infrasys.PerUnit("MW", base="base_power"),
        ]

    device = OptionalDevice.model_validate(
        {"base_power": 100, "limits": {"minimum": 0.2, "maximum": 0.8}}
    )
    assert device.model_dump(warnings="error")["limits"] == {"value": "optional", "unit": "pu"}
    schema = OptionalDevice.model_json_schema(mode="serialization")["properties"]["limits"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    assert envelope["properties"]["value"]["type"] == "string"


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


def test_per_unit_conversion_rejects_an_incompatible_base() -> None:
    class InvalidBase(infrasys.HasUnits, BaseModel):
        base_voltage: Annotated[float, infrasys.Unit("kV")]
        power: Annotated[float, infrasys.PerUnit("MW", base="base_voltage")]

    with pytest.raises(ValidationError, match="base"):
        InvalidBase.model_validate({"base_voltage": 100, "power": {"value": 20, "unit": "MW"}})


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
