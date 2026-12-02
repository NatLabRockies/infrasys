"""Tests for structured types with unit conversion."""

from typing import Annotated

import pytest
from infrasys import Component
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

from infrasys.units import HasUnits, PerUnit, Unit


class UpDown(BaseModel):
    up: float
    down: float


class MinMax(BaseModel):
    min: float
    max: float


class IntLimits(BaseModel):
    min: int
    max: int


class MixedLimits(BaseModel):
    min_float: float
    max_int: int
    nominal: float


class OptionalFields(BaseModel):
    required: float
    optional: float | None = None


def test_annotation_before_validator_runs_before_unit_conversion() -> None:
    def parse_power(value: object) -> object:
        return {"value": float(value), "unit": "MW"} if isinstance(value, str) else value

    class CustomInput(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        power: Annotated[
            float,
            PerUnit("MW", base="base_power"),
            BeforeValidator(parse_power),
        ]

    assert CustomInput.model_validate({"base_power": 100.0, "power": "50"}).power == 0.5


def test_structured_type_with_unit_conversion() -> None:
    class Generator(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        ramp_limits: Annotated[UpDown, PerUnit("MW/min", base="base_power")]

    gen = Generator.model_validate(
        {
            "name": "Gen1",
            "base_power": 100.0,
            "ramp_limits": {"value": {"up": 10.0, "down": 8.0}, "unit": "MW/min"},
        },
    )

    assert gen.ramp_limits.up == 0.1
    assert gen.ramp_limits.down == 0.08


def test_nested_unit_aware_model_is_rejected() -> None:
    class UnitAwareLimits(HasUnits, BaseModel):
        power: Annotated[float, Unit("MW")]
        fraction: Annotated[float, PerUnit("MW", base="power")]

    with pytest.raises(TypeError, match="unit-free"):

        class Device(HasUnits, Component):
            base_power: Annotated[float, Unit("MVA")]
            limits: Annotated[UnitAwareLimits, PerUnit("MW", base="base_power")]


def test_structured_type_without_base() -> None:
    class Bus(HasUnits, Component):
        voltage_limits: Annotated[MinMax, Unit("kV")]

    bus = Bus(
        name="Bus1",
        voltage_limits=MinMax(min=132.0, max=138.0),
    )

    assert bus.voltage_limits.min == 132.0
    assert bus.voltage_limits.max == 138.0


def test_structured_type_optional() -> None:
    class Generator(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[MinMax | None, PerUnit("MW", base="base_power")] = None

    gen1 = Generator(name="Gen1", base_power=100.0)
    assert gen1.limits is None
    assert gen1.model_dump()["limits"] is None
    assert Generator.model_validate_json(gen1.model_dump_json()).limits is None

    gen2 = Generator.model_validate(
        {
            "name": "Gen2",
            "base_power": 100.0,
            "limits": {"value": {"min": 20.0, "max": 80.0}, "unit": "MW"},
        }
    )
    assert gen2.limits is not None
    assert gen2.limits.min == 0.2
    assert gen2.limits.max == 0.8


def test_structured_type_serialization() -> None:
    class Battery(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        power_limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    battery = Battery.model_validate(
        {
            "name": "Batt1",
            "base_power": 50.0,
            "power_limits": {"value": {"min": -40.0, "max": 40.0}, "unit": "MW"},
        }
    )

    serialized = battery.model_dump()

    assert serialized["power_limits"] == {
        "value": {"min": -0.8, "max": 0.8},
        "unit": "pu",
    }

    deserialized = Battery.model_validate(serialized)
    assert deserialized.power_limits.min == -0.8
    assert deserialized.power_limits.max == 0.8


def test_structured_natural_mapping_preserves_nonnumeric_fields() -> None:
    class DeclaredLimits(BaseModel):
        minimum: float
        maximum: float
        label: str

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        limits: Annotated[DeclaredLimits, PerUnit("MW", base="base_power")]

    natural = {"minimum": -40.0, "maximum": 40.0, "label": "limit"}
    device = Device.model_validate(
        {"base_power": 100.0, "limits": {"value": natural, "unit": "MW"}}
    )

    assert device.limits.minimum == -0.4
    assert device.limits.label == "limit"
    serialized = device.model_dump()
    assert serialized["limits"]["unit"] == "pu"
    assert Device.model_validate(serialized).limits == device.limits


def test_structured_value_and_unit_fields_are_bare_per_unit_input() -> None:
    class Reading(BaseModel):
        value: float
        unit: str

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        reading: Annotated[Reading, PerUnit("MW", base="base_power")]

    natural = {"value": 50.0, "unit": "MW"}
    from_model = Device(base_power=100.0, reading=Reading(**natural))
    from_mapping = Device(base_power=100.0, reading=natural)

    assert from_mapping.reading == from_model.reading
    assert from_mapping.reading.value == 50.0
    serialized = from_mapping.model_dump()
    assert serialized["reading"] == {"value": {"value": 50.0, "unit": "MW"}, "unit": "pu"}
    assert Device.model_validate(serialized).reading == from_mapping.reading
    assert (
        Device.model_validate_json(from_mapping.model_dump_json()).reading == from_mapping.reading
    )


@pytest.mark.parametrize(
    ("base_power", "expected_error"),
    [
        pytest.param(0.0, "finite and non-zero", id="zero"),
        pytest.param(float("inf"), "finite and non-zero", id="positive-infinity"),
        pytest.param(float("-inf"), "finite and non-zero", id="negative-infinity"),
        pytest.param(float("nan"), "finite and non-zero", id="nan"),
        pytest.param(None, "required", id="none"),
        pytest.param("missing", "required", id="missing"),
    ],
)
def test_structured_base_must_be_finite_and_nonzero(
    base_power: float | str | None, expected_error: str
) -> None:
    class Limits(BaseModel):
        minimum: float
        maximum: float

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        limits: Annotated[Limits, PerUnit("MW", base="base_power")]

    data: dict[str, object] = {
        "limits": {"value": {"minimum": -40.0, "maximum": 40.0}, "unit": "MW"}
    }
    if base_power != "missing":
        data["base_power"] = base_power
    with pytest.raises(ValidationError) as exc_info:
        Device.model_validate(data)
    assert expected_error in str(exc_info.value)


def test_structured_conversion_rejects_base_outside_float_range() -> None:
    class Limits(BaseModel):
        minimum: float

    class Device(HasUnits, BaseModel):
        base_power: Annotated[int, Unit("MW")]
        limits: Annotated[Limits, PerUnit("MW", base="base_power")]

    with pytest.raises(ValidationError, match="finite and non-zero"):
        Device.model_validate(
            {"base_power": 10**400, "limits": {"value": {"minimum": 1.0}, "unit": "MW"}}
        )


def test_structured_unit_serialization_preserves_aliases_and_exclusions() -> None:
    class AliasedLimits(BaseModel):
        model_config = ConfigDict(populate_by_name=True)
        minimum: float = Field(alias="lo")
        maximum: float = Field(alias="hi")

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        limits: Annotated[AliasedLimits, PerUnit("MW", base="base_power")]

    device = Device.model_validate(
        {"base_power": 50.0, "limits": {"value": {"lo": -40.0, "hi": 40.0}, "unit": "MW"}}
    )
    serialized = device.model_dump(by_alias=True, warnings="error")
    assert serialized["limits"] == {"value": {"lo": -0.8, "hi": 0.8}, "unit": "pu"}
    restored = Device.model_validate(serialized)
    assert restored.limits.minimum == -0.8
    assert restored.limits.maximum == 0.8
    assert device.model_dump(exclude={"limits": {"maximum"}}, by_alias=True)["limits"] == {
        "value": {"lo": -0.8},
        "unit": "pu",
    }


def test_same_structured_type_different_units() -> None:
    class Component1(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        power_limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    class Component2(HasUnits, Component):
        voltage_limits: Annotated[MinMax, Unit("kV")]

    comp1 = Component1(
        name="C1",
        base_power=100.0,
        power_limits=MinMax(min=0.2, max=0.8),
    )

    comp2 = Component2(
        name="C2",
        voltage_limits=MinMax(min=132.0, max=138.0),
    )

    assert comp1.power_limits.min == 0.2
    assert comp2.voltage_limits.min == 132.0


@pytest.mark.parametrize("raw_mapping", [False, True])
def test_nested_float_only(raw_mapping: bool) -> None:
    class ComplexLimits(BaseModel):
        value: float
        label: str
        enabled: bool

    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[ComplexLimits, PerUnit("MW", base="base_power")]

    limits = ComplexLimits(value=50.0, label="test", enabled=True)
    device = Device.model_validate(
        {
            "name": "Dev1",
            "base_power": 100.0,
            "limits": limits.model_dump() if raw_mapping else limits,
        }
    )

    assert device.limits.value == 50.0
    assert device.limits.label == "test"
    assert device.limits.enabled is True


def test_structured_type_with_int_fields() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        int_limits: Annotated[IntLimits, PerUnit("MW", base="base_power")]

    with pytest.raises(ValidationError) as exc_info:
        Device.model_validate(
            {
                "name": "Dev1",
                "base_power": 100.0,
                "int_limits": {"value": {"min": 10, "max": 90}, "unit": "MW"},
            }
        )

    assert "int_from_float" in str(exc_info.value)


def test_structured_type_with_mixed_types() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        mixed: Annotated[MixedLimits, PerUnit("MW", base="base_power")]

    with pytest.raises(ValidationError) as exc_info:
        Device.model_validate(
            {
                "name": "Dev1",
                "base_power": 50.0,
                "mixed": {
                    "value": {"min_float": 10.5, "max_int": 45, "nominal": 25.0},
                    "unit": "MW",
                },
            }
        )

    assert "int_from_float" in str(exc_info.value)


def test_structured_type_with_zero_values() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    device = Device(
        name="Dev1",
        base_power=100.0,
        limits=MinMax(min=0.0, max=1.0),
    )

    assert device.limits.min == 0.0
    assert device.limits.max == 1.0


def test_structured_type_with_negative_values() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    device = Device(
        name="Dev1",
        base_power=100.0,
        limits=MinMax(min=-0.5, max=0.75),
    )

    assert device.limits.min == -0.5
    assert device.limits.max == 0.75


def test_structured_serialized_envelope_rejects_invalid_marker() -> None:
    class Battery(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        power_limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    for envelope in (
        {"value": {"min": 1.0, "max": 2.0}, "unit": "kV"},
        {"value": {"min": 1.0, "max": 2.0}},
        {"value": {"min": 1.0, "max": 2.0}, "unit": "pu", "extra": True},
        {"value": None, "unit": "pu"},
        None,
    ):
        with pytest.raises(ValidationError):
            Battery.model_validate({"name": "bad", "base_power": 50.0, "power_limits": envelope})


def test_structured_type_json_round_trip() -> None:
    class Battery(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        power_limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    battery = Battery(
        name="Batt1",
        base_power=50.0,
        power_limits=MinMax(min=-0.8, max=0.8),
    )

    json_str = battery.model_dump_json()
    assert '"unit":"pu"' in json_str
    deserialized = Battery.model_validate_json(json_str)

    assert deserialized.power_limits.min == -0.8
    assert deserialized.power_limits.max == 0.8
    assert deserialized.base_power == 50.0


def test_multiple_structured_type_fields() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        power_limits: Annotated[MinMax, PerUnit("MW", base="base_power")]
        ramp_limits: Annotated[UpDown, PerUnit("MW/min", base="base_power")]

    device = Device(
        name="Dev1",
        base_power=100.0,
        power_limits=MinMax(min=0.2, max=0.8),
        ramp_limits=UpDown(up=0.1, down=0.08),
    )

    assert device.power_limits.min == 0.2
    assert device.power_limits.max == 0.8
    assert device.ramp_limits.up == 0.1
    assert device.ramp_limits.down == 0.08


def test_structured_type_different_base_values() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    device1 = Device.model_validate(
        {
            "name": "Dev1",
            "base_power": 100.0,
            "limits": {"value": {"min": 20.0, "max": 80.0}, "unit": "MW"},
        }
    )

    device2 = Device.model_validate(
        {
            "name": "Dev2",
            "base_power": 50.0,
            "limits": {"value": {"min": 20.0, "max": 40.0}, "unit": "MW"},
        }
    )

    assert device1.limits.min == 0.2
    assert device1.limits.max == 0.8
    assert device2.limits.min == 0.4
    assert device2.limits.max == 0.8


def test_structured_type_optional_fields_inside() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[OptionalFields, PerUnit("MW", base="base_power")]

    device1 = Device(
        name="Dev1",
        base_power=100.0,
        limits=OptionalFields(required=0.5),
    )

    assert device1.limits.required == 0.5
    assert device1.limits.optional is None

    device2 = Device(
        name="Dev2",
        base_power=100.0,
        limits=OptionalFields(required=0.5, optional=0.25),
    )

    assert device2.limits.required == 0.5
    assert device2.limits.optional == 0.25


def test_structured_type_reassignment() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    device = Device(
        name="Dev1",
        base_power=100.0,
        limits=MinMax(min=0.2, max=0.8),
    )

    assert device.limits.min == 0.2
    assert device.limits.max == 0.8

    device.limits = MinMax(min=0.3, max=0.7)

    assert device.limits.min == 0.3
    assert device.limits.max == 0.7


def test_structured_type_preserves_instance_type() -> None:
    class Device(HasUnits, Component):
        base_power: Annotated[float, Unit("MVA")]
        limits: Annotated[MinMax, PerUnit("MW", base="base_power")]

    device = Device(
        name="Dev1",
        base_power=100.0,
        limits=MinMax(min=20.0, max=80.0),
    )

    assert isinstance(device.limits, MinMax)
    assert type(device.limits) is MinMax


@pytest.mark.parametrize("serialize_aliases", [False, True])
def test_structured_conversion_accepts_alias_only_fields(serialize_aliases: bool) -> None:
    class AliasedLimits(BaseModel):
        model_config = ConfigDict(serialize_by_alias=serialize_aliases)
        minimum: float = Field(alias="lo")

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        limits: Annotated[AliasedLimits, PerUnit("MW", base="base_power")]

    device = Device.model_validate(
        {"base_power": 100.0, "limits": {"value": {"lo": 50.0}, "unit": "MW"}}
    )
    assert device.limits.minimum == 0.5
    dumped = device.model_dump(by_alias=True)
    assert dumped["limits"] == {"value": {"lo": 0.5}, "unit": "pu"}
    assert Device.model_validate(dumped).limits.minimum == 0.5


def test_structured_conversion_preserves_fields_excluded_from_serialization() -> None:
    class HiddenLimits(BaseModel):
        minimum: float = Field(exclude=True)
        maximum: float

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        limits: Annotated[HiddenLimits, PerUnit("MW", base="base_power")]

    device = Device.model_validate(
        {
            "base_power": 100.0,
            "limits": {"value": {"minimum": 20.0, "maximum": 80.0}, "unit": "MW"},
        }
    )
    assert device.limits.minimum == 0.2
    assert device.limits.maximum == 0.8
    assert device.model_dump()["limits"] == {"value": {"maximum": 0.8}, "unit": "pu"}
