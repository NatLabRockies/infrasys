"""Keep the new unit API's configuration explicit at call sites."""

from collections.abc import Callable
from inspect import Parameter, signature
from typing import Annotated, Literal, SupportsFloat, assert_type, get_type_hints

import pytest
from pydantic import BaseModel, TypeAdapter

from infrasys import units
from infrasys.units import (
    HasUnits,
    PerUnit,
    Unit,
    UnitInput,
    UnitSpec,
    UnitSystem,
    convert_to_internal,
    format_for_display,
)
from infrasys.units.specs import PerUnitSpec


def test_conversion_helpers_are_exported_from_units_package() -> None:
    assert {"UnitInput", "convert_to_internal", "format_for_display"} <= set(units.__all__)


def test_unit_input_can_be_used_in_a_pydantic_schema() -> None:
    adapter = TypeAdapter(UnitInput[float, str])

    assert adapter.validate_python({"value": 2, "unit": "MW"}) == {"value": 2.0, "unit": "MW"}
    assert adapter.json_schema()["properties"]["value"]["type"] == "number"


def test_convert_to_internal_declares_supported_input_types() -> None:
    annotations = get_type_hints(convert_to_internal, localns={"UnitSpec": UnitSpec})
    assert annotations["value"] == int | float | UnitInput[SupportsFloat | str, str]


def test_unit_specs_can_be_forwarded_to_public_helpers() -> None:
    def convert(spec: UnitSpec[str | None]) -> float:
        return convert_to_internal(0.5, spec=spec)

    def display(spec: UnitSpec[str | None]) -> str:
        return format_for_display(
            0.5, spec=spec, unit_system=UnitSystem.COMPONENT_BASE, base_unit="MW"
        )

    assert_type(Unit("MW").unit, str)
    spec = PerUnit(base="base_power")
    assert convert(spec) == 0.5
    assert display(spec) == "0.5 pu"
    narrow: UnitSpec[Literal["MW"]] = UnitSpec("MW")
    assert convert_to_internal(0.5, spec=narrow) == 0.5
    assert format_for_display(0.5, spec=narrow, unit_system=UnitSystem.COMPONENT_BASE) == "0.5 MW"

    def convert_optional_unit(unit: str | None) -> float:
        return convert_to_internal(0.5, spec=PerUnit(unit, base="base_power"))

    def display_optional_unit(unit: str | None) -> str:
        return format_for_display(
            0.5,
            spec=PerUnit(unit, base="base_power"),
            unit_system=UnitSystem.COMPONENT_BASE,
            base_unit="MW",
        )

    assert convert_optional_unit(None) == convert_optional_unit("MW") == 0.5
    assert display_optional_unit(None) == display_optional_unit("MW") == "0.5 pu"

    def convert_either(spec: UnitSpec[str] | UnitSpec[str | None]) -> float:
        return convert_to_internal(0.5, spec=spec)

    assert convert_either(Unit("MW")) == convert_either(spec) == 0.5


def test_declared_and_bound_unit_metadata_are_typed_as_strings() -> None:
    explicit = PerUnit("MW", base="base_power")
    assert assert_type(explicit.unit, str) == "MW"

    class Device(HasUnits, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        rating: Annotated[float, PerUnit(base="base_power")]

    assert assert_type(Device.unit_specs["rating"].unit, str) == "MW"


@pytest.mark.parametrize(
    ("function", "configuration"),
    [
        (convert_to_internal, {"spec", "base_value", "base_unit"}),
        (
            format_for_display,
            {"spec", "unit_system", "base_value", "base_unit", "system_base"},
        ),
        (PerUnitSpec, {"base"}),
        (PerUnit, {"base"}),
        (
            PerUnitSpec.convert_structured_value,
            {"model_type", "input_unit", "base_value", "base_unit"},
        ),
    ],
)
def test_unit_configuration_parameters_are_keyword_only(
    function: Callable[..., object], configuration: set[str]
) -> None:
    parameters = signature(function).parameters
    for name in configuration:
        assert parameters[name].kind is Parameter.KEYWORD_ONLY


@pytest.mark.parametrize(
    ("function", "arguments"),
    [
        (convert_to_internal, (1.0, Unit("MW"))),
        (format_for_display, (1.0, Unit("MW"))),
        (UnitSpec, ("MW", "base_power")),
        (Unit, ("MW", "base_power")),
        (PerUnitSpec, ("MW", "base_power")),
        (PerUnit, ("MW", "base_power")),
    ],
)
def test_unit_configuration_rejects_positional_arguments(
    function: Callable[..., object], arguments: tuple[object, ...]
) -> None:
    with pytest.raises(TypeError, match="positional"):
        function(*arguments)
