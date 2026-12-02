"""Tests for the unit conversion and display functions."""

from typing import Annotated

import pytest
from pydantic import BaseModel, ValidationError

from infrasys import HasUnits, PerUnit, Unit
from infrasys.units import UnitSystem
from infrasys.units.conversion import convert_to_internal, format_for_display
from infrasys.units.specs import UnitSpec


class PowerModel(HasUnits, BaseModel):
    base_power: Annotated[float, Unit("MW")]
    power: Annotated[float, PerUnit("MW", base="base_power")]


def test_scalar_unit_validation_schema_includes_natural_and_enveloped_values() -> None:
    validation_schema = PowerModel.model_json_schema(mode="validation")
    power_schema = validation_schema["properties"]["power"]

    assert {"type": "number"} in power_schema["anyOf"]
    envelope = next(schema for schema in power_schema["anyOf"] if schema.get("type") == "object")
    assert envelope["properties"]["value"]["type"] == "number"
    assert envelope["properties"]["unit"]["type"] == "string"
    assert envelope["properties"]["unit"]["minLength"] == 1
    assert envelope["required"] == ["value", "unit"]
    assert envelope.get("additionalProperties") is not False

    serialization_schema = PowerModel.model_json_schema(mode="serialization")
    assert serialization_schema["properties"]["power"]["type"] == "number"

    model = PowerModel.model_validate_json('{"base_power":100,"power":{"value":5000,"unit":"kW"}}')
    assert model.power == 0.05
    assert model.model_dump(mode="json")["power"] == 0.05


def test_scalar_unit_schema_accepts_numeric_envelopes_for_integer_fields() -> None:
    class IntegerPower(HasUnits, BaseModel):
        power: Annotated[int, Unit("MW")]

    schema = IntegerPower.model_json_schema(mode="validation")["properties"]["power"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")

    assert envelope["properties"]["value"]["type"] == "number"
    assert IntegerPower.model_validate_json('{"power":{"value":0.001,"unit":"GW"}}').power == 1


def test_scalar_unit_schema_allows_runtime_supported_extra_envelope_fields() -> None:
    schema = PowerModel.model_json_schema(mode="validation")["properties"]["power"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    model = PowerModel.model_validate_json(
        '{"base_power":100,"power":{"value":1,"unit":"MW","note":"measured"}}'
    )

    assert envelope.get("additionalProperties") is not False
    assert model.power == 0.01


def test_optional_scalar_unit_validation_schema_keeps_null_and_envelope() -> None:
    class OptionalPower(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        power: Annotated[float | None, PerUnit("MW", base="base_power")] = None

    schema = OptionalPower.model_json_schema(mode="validation")["properties"]["power"]

    assert {"type": "number"} in schema["anyOf"]
    assert {"type": "null"} in schema["anyOf"]
    envelope = next(item for item in schema["anyOf"] if item.get("type") == "object")
    assert envelope["properties"]["value"]["type"] == "number"
    assert envelope["properties"]["unit"]["type"] == "string"
    assert envelope["required"] == ["value", "unit"]
    assert OptionalPower.model_validate_json('{"base_power":100,"power":null}').power is None
    assert (
        OptionalPower.model_validate_json(
            '{"base_power":100,"power":{"value":5000,"unit":"kW"}}'
        ).power
        == 0.05
    )


def test_convert_to_internal_with_int() -> None:
    spec = UnitSpec(unit="MVA")
    assert convert_to_internal(50, spec=spec) == 50.0


def test_convert_to_internal_with_float() -> None:
    spec = UnitSpec(unit="MVA")
    assert convert_to_internal(50.5, spec=spec) == 50.5


def test_convert_to_internal_rejects_boolean_number() -> None:
    with pytest.raises(ValueError, match="Boolean values"):
        convert_to_internal(True, spec=UnitSpec(unit="MW"))


def test_convert_to_internal_rejects_boolean_mapping_magnitude() -> None:
    with pytest.raises(ValueError, match="Boolean values"):
        convert_to_internal(
            {"value": True, "unit": "MW"},
            spec=UnitSpec(unit="MW"),  # type: ignore[arg-type]
        )


def test_convert_to_internal_with_invalid_type() -> None:
    spec = UnitSpec(unit="MVA")
    with pytest.raises(ValueError, match="Expected"):
        convert_to_internal("invalid", spec=spec)


def test_convert_to_internal_dict_missing_value_key() -> None:
    spec = UnitSpec(unit="MVA")
    with pytest.raises(ValueError, match=r"value.*unit"):
        convert_to_internal({"unit": "MVA"}, spec=spec)


def test_convert_to_internal_dict_missing_unit_key() -> None:
    spec = UnitSpec(unit="MVA")
    with pytest.raises(ValueError, match=r"value.*unit"):
        convert_to_internal({"value": 100.0}, spec=spec)


@pytest.mark.parametrize(
    ("value", "input_unit", "base_value", "base_unit", "expected"),
    [
        (5000.0, "kW", 100.0, "MW", 0.05),
        (50.0, "MVA", 100.0, "MVA", 0.5),
        (50000.0, "kVA", 100.0, "MVA", 0.5),
    ],
)
def test_convert_to_internal_normalizes_compatible_units(
    value: float, input_unit: str, base_value: float, base_unit: str, expected: float
) -> None:
    spec = PerUnit("MVA", base="base_power")

    assert (
        convert_to_internal(
            {"value": value, "unit": input_unit},
            spec=spec,
            base_value=base_value,
            base_unit=base_unit,
        )
        == expected
    )


def test_has_units_normalizes_prefixed_natural_unit_input() -> None:
    model = PowerModel(base_power=100.0, power={"value": 5000.0, "unit": "kW"})

    assert model.power == 0.05


@pytest.mark.parametrize("value", [True, {"value": True, "unit": "MW"}])
def test_has_units_rejects_boolean_magnitudes(value: object) -> None:
    with pytest.raises(ValidationError, match="Boolean values"):
        PowerModel(base_power=100.0, power=value)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("declared_unit", "value", "input_unit", "base_value", "base_unit", "expected"),
    [
        ("MW/min", 10.0, "MW/min", 100.0, "MW", 0.1),
        ("MW/min", 10000.0, "kW/min", 100.0, "MW", 0.1),
        ("MW/min", 600.0, "MW/hour", 100.0, "MW", 0.1),
        ("MW/min", 10.0, "MW/min", 100000.0, "kW", 0.1),
        ("kW/min", 10.0, "MW/min", 100.0, "MW", 0.1),
        ("MW/min**2", 10.0, "MW/min**2", 100.0, "MW", 0.1),
        ("kV", 50.0, "V", 100.0, "V", 0.5),
    ],
)
def test_convert_to_internal_normalizes_relative_quantities(
    declared_unit: str,
    value: float,
    input_unit: str,
    base_value: float,
    base_unit: str,
    expected: float,
) -> None:
    spec = PerUnit(declared_unit, base="base")

    assert (
        convert_to_internal(
            {"value": value, "unit": input_unit},
            spec=spec,
            base_value=base_value,
            base_unit=base_unit,
        )
        == expected
    )


def test_has_units_converts_scalar_rates_without_losing_time_units() -> None:
    class RateModel(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        ramp: Annotated[float, PerUnit("MW/min", base="base_power")]

    assert RateModel(base_power=100.0, ramp={"value": 10.0, "unit": "MW/min"}).ramp == 0.1
    assert RateModel(base_power=100.0, ramp={"value": 10000.0, "unit": "kW/min"}).ramp == 0.1


def test_convert_to_internal_translates_invalid_relative_units() -> None:
    value = {"value": 10.0, "unit": "MW/min"}

    with pytest.raises(ValueError, match="Unknown unit"):
        convert_to_internal(
            value, spec=PerUnit("InvalidUnit", base="base"), base_value=100.0, base_unit="MW"
        )

    with pytest.raises(ValueError, match="Unknown unit"):
        convert_to_internal(
            value,
            spec=PerUnit("MW/min", base="base"),
            base_value=100.0,
            base_unit="InvalidUnit",
        )


def test_has_units_rejects_incompatible_natural_unit_input() -> None:
    with pytest.raises(ValidationError, match="incompatible"):
        PowerModel(base_power=100.0, power={"value": 50.0, "unit": "kV"})


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"value": "not numeric", "unit": "MW"}, "value' must be numeric"),
        ({"value": 10**400, "unit": "MW"}, "value' must be numeric"),
        ({"value": 1.0, "unit": None}, "unit' must be a non-empty string"),
        ({"value": 1.0, "unit": ""}, "unit' must be a non-empty string"),
    ],
)
def test_convert_to_internal_rejects_invalid_mapping_values(
    value: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        convert_to_internal(value, spec=UnitSpec(unit="MW"))


def test_convert_to_internal_inherits_the_base_unit_when_omitted() -> None:
    spec = PerUnit(base="base_power")

    assert (
        convert_to_internal(
            {"value": 50000.0, "unit": "kW"}, spec=spec, base_value=100.0, base_unit="MW"
        )
        == 0.5
    )
    assert convert_to_internal({"value": 0.5, "unit": "pu"}, spec=spec) == 0.5
    with pytest.raises(ValueError, match="Base unit"):
        convert_to_internal({"value": 50.0, "unit": "MW"}, spec=spec, base_value=100.0)


def test_inherited_unit_rejects_an_empty_base_unit() -> None:
    spec = PerUnit(base="base_power")
    with pytest.raises(ValueError, match="base unit"):
        convert_to_internal(
            {"value": 50.0, "unit": "dimensionless"},
            spec=spec,
            base_value=100.0,
            base_unit="",
        )
    with pytest.raises(ValueError, match="base unit"):
        format_for_display(
            0.5,
            spec=spec,
            unit_system=UnitSystem.NATURAL_UNITS,
            base_value=100.0,
            base_unit="",
        )


def test_convert_to_internal_accepts_explicit_per_unit_value() -> None:
    spec = PerUnit("MW", base="base_power")

    assert convert_to_internal({"value": 0.8, "unit": "pu"}, spec=spec) == 0.8


def test_malformed_unit_expression_is_reported_as_a_validation_error() -> None:
    value = {"value": 1.0, "unit": "(MW"}

    with pytest.raises(ValueError, match="unit"):
        convert_to_internal(value, spec=Unit("MW"))
    with pytest.raises(ValidationError, match="unit"):
        PowerModel.model_validate({"base_power": 100.0, "power": value})


def test_convert_to_internal_rejects_unknown_units() -> None:
    spec = PerUnit("MW", base="base_power")

    with pytest.raises(ValueError, match="Unknown unit"):
        convert_to_internal(
            {"value": 100.0, "unit": "InvalidUnit"}, spec=spec, base_value=100.0, base_unit="MW"
        )


def test_convert_to_internal_rejects_zero_base() -> None:
    spec = PerUnit("MW", base="base_power")

    with pytest.raises(ValueError, match="non-zero"):
        convert_to_internal(
            {"value": 100.0, "unit": "MW"}, spec=spec, base_value=0.0, base_unit="MW"
        )


def test_convert_to_internal_rejects_base_outside_float_range() -> None:
    spec = PerUnit("MW", base="base_power")

    with pytest.raises(ValueError, match="finite and non-zero"):
        convert_to_internal(
            {"value": 100.0, "unit": "MW"},
            spec=spec,
            base_value=10**400,
            base_unit="MW",
        )


def test_convert_to_internal_converts_absolute_units() -> None:
    assert convert_to_internal({"value": 5000.0, "unit": "kW"}, spec=UnitSpec(unit="MW")) == 5.0
    assert convert_to_internal({"value": 13800.0, "unit": "V"}, spec=UnitSpec(unit="kV")) == 13.8


@pytest.mark.parametrize("unit", ["kg", "MW"])
def test_pu_is_reserved_for_per_unit_inputs(unit: str) -> None:
    class Measure(HasUnits, BaseModel):
        reading: Annotated[float, Unit(unit)]

    with pytest.raises(ValueError, match="reserved"):
        convert_to_internal({"value": 1.0, "unit": "pu"}, spec=Unit(unit))
    with pytest.raises(ValidationError, match="reserved"):
        Measure.model_validate({"reading": {"value": 1.0, "unit": " pu "}})


@pytest.mark.parametrize("natural_unit", ["MWh", "kWh", "kW * hour"])
def test_energy_over_a_power_base_is_not_per_unit(natural_unit: str) -> None:
    spec = PerUnit(natural_unit, base="base")
    with pytest.raises(ValueError, match="incompatible"):
        convert_to_internal({"value": 5, "unit": "MWh"}, spec=spec, base_value=100, base_unit="MW")
    with pytest.raises(ValueError, match="incompatible"):
        format_for_display(
            1, spec=spec, base_value=100, base_unit="MW", unit_system=UnitSystem.COMPONENT_BASE
        )
    # Energy relative to an energy base is a dimensionless ratio.
    assert convert_to_internal(
        {"value": 5, "unit": "MWh"}, spec=spec, base_value=100, base_unit="MWh"
    ) == pytest.approx(0.05)


def test_convert_to_internal_missing_base_value() -> None:
    spec = PerUnit("MVA", base="base_power")
    value = {"value": 1.0, "unit": "MVA"}

    with pytest.raises(ValueError, match=r"Base field 'base_power' is required.*not provided"):
        convert_to_internal(value, spec=spec, base_unit="MVA")


def test_convert_to_internal_missing_base_unit() -> None:
    spec = PerUnit("MVA", base="base_power")
    value = {"value": 1.0, "unit": "MVA"}

    with pytest.raises(
        ValueError, match=r"Base unit for field 'base_power' could not be determined"
    ):
        convert_to_internal(value, spec=spec, base_value=100.0)


def test_convert_to_internal_with_invalid_unit() -> None:
    spec = PerUnit("MVA", base="base_power")
    value = {"value": 100.0, "unit": "InvalidUnit"}

    with pytest.raises(ValueError, match="Unknown unit"):
        convert_to_internal(value, spec=spec, base_value=100.0, base_unit="MVA")


def test_convert_to_internal_with_dimensionality_error() -> None:
    spec = PerUnit("MVA", base="base_power")
    value = {"value": 100.0, "unit": "m"}

    with pytest.raises(ValueError, match="incompatible"):
        convert_to_internal(value, spec=spec, base_value=100.0, base_unit="MVA")


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        (UnitSystem.COMPONENT_BASE, "0.5 pu"),
        (UnitSystem.NATURAL_UNITS, "50 MW"),
        (UnitSystem.SYSTEM_BASE, "0.25 pu (system)"),
    ],
)
def test_format_for_display_inherits_the_base_unit(mode: UnitSystem, expected: str) -> None:
    assert (
        format_for_display(
            0.5,
            spec=PerUnit(base="base_power"),
            unit_system=mode,
            base_value=100,
            base_unit="MW",
            system_base=200,
        )
        == expected
    )


def test_format_for_display_component_base_no_base_value() -> None:
    spec = PerUnit("MVA", base="base_power")

    assert format_for_display(0.8, spec=spec, unit_system=UnitSystem.COMPONENT_BASE) == "0.8 pu"


def test_format_for_display_natural_units_no_base() -> None:
    spec = PerUnit("MVA", base="base_power")

    assert (
        format_for_display(0.8, spec=spec, unit_system=UnitSystem.NATURAL_UNITS, base_unit="MVA")
        == "0.8 pu"
    )


def test_format_for_display_system_base_no_base_value() -> None:
    spec = PerUnit("MVA", base="base_power")

    assert format_for_display(0.8, spec=spec, unit_system=UnitSystem.SYSTEM_BASE) == "0.8 pu"


def test_format_for_display_system_base_no_system_base() -> None:
    spec = PerUnit("MVA", base="base_power")

    assert (
        format_for_display(
            0.8,
            spec=spec,
            unit_system=UnitSystem.SYSTEM_BASE,
            base_value=100.0,
            base_unit="MVA",
        )
        == "0.8 pu"
    )


@pytest.mark.parametrize("system_base", [0.0, float("inf"), float("nan"), True])
@pytest.mark.parametrize("base_unit", ["MVA", "kV"])
def test_format_for_display_rejects_invalid_system_bases(
    system_base: float, base_unit: str
) -> None:
    with pytest.raises(ValueError, match="finite and non-zero"):
        format_for_display(
            0.8,
            spec=PerUnit(base="base_power"),
            unit_system=UnitSystem.SYSTEM_BASE,
            base_value=100.0,
            base_unit=base_unit,
            system_base=system_base,
        )
