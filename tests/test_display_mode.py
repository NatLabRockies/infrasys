import asyncio
from decimal import Decimal
from typing import Annotated, SupportsFloat

import numpy as np
import pytest
from pydantic import BaseModel

from infrasys import Component
from infrasys.units import (
    HasPerUnit,
    HasUnits,
    PerUnit,
    Unit,
    UnitSystem,
    format_for_display,
    get_unit_system,
    set_unit_system,
    unit_system,
)


class Demo(HasPerUnit, Component):
    name: str
    base_power: Annotated[float, Unit("MVA")]
    rating: Annotated[float, PerUnit("MVA", base="base_power")]
    optional_rating: Annotated[float | None, PerUnit("MVA", base="base_power")] = None


class DisplayFields(HasUnits, BaseModel):
    base_power: Annotated[float, Unit("MW")]
    rating: Annotated[float, PerUnit("MW", base="base_power")]
    optional_rating: Annotated[float | None, PerUnit("MW", base="base_power")] = None


class InheritedDisplayFields(DisplayFields):
    label: str = "inherited"


@pytest.mark.parametrize(
    "model_type",
    [
        pytest.param(DisplayFields, id="direct"),
        pytest.param(InheritedDisplayFields, id="inherited"),
    ],
)
@pytest.mark.parametrize(
    "mode", [UnitSystem.COMPONENT_BASE, UnitSystem.SYSTEM_BASE, UnitSystem.NATURAL_UNITS]
)
def test_optional_unit_fields_remain_none_in_direct_and_inherited_models(
    model_type: type[DisplayFields], mode: UnitSystem
) -> None:
    model = model_type(base_power=100.0, rating=0.5)
    expected_rating = {
        UnitSystem.COMPONENT_BASE: "0.5 pu",
        UnitSystem.SYSTEM_BASE: "0.5 pu",
        UnitSystem.NATURAL_UNITS: "50 MW",
    }[mode]

    with unit_system(mode):
        rendered = repr(model)

    assert "optional_rating=None" in rendered
    assert "base_power='100.0 MW'" in rendered
    assert f"rating='{expected_rating}'" in rendered


@pytest.mark.parametrize(
    "system_base",
    [0.0, float("inf"), float("nan"), True, np.bool_(True), np.complex128(100 + 2j), 10**400],
)
def test_system_base_binding_rejects_invalid_values(system_base: float) -> None:
    device = Demo(name="demo", base_power=100.0, rating=0.5)

    with pytest.raises(ValueError, match="finite and non-zero"):
        device.bind_system_base(system_base)

    assert device.system_base is None


@pytest.mark.parametrize("system_base", [np.int64(200), Decimal("200")])
def test_system_base_accepts_numeric_float_convertible_values(system_base: SupportsFloat) -> None:
    device = Demo(name="demo", base_power=100.0, rating=0.5)
    device.bind_system_base(system_base)

    assert device.system_base == 200.0
    assert isinstance(device.system_base, float)
    with unit_system(UnitSystem.SYSTEM_BASE):
        assert "rating='0.25 pu (system)'" in repr(device)
    assert (
        format_for_display(
            0.5,
            spec=PerUnit("MVA", base="base_power"),
            unit_system=UnitSystem.SYSTEM_BASE,
            base_value=100.0,
            base_unit="MVA",
            system_base=system_base,
        )
        == "0.25 pu (system)"
    )


def test_optional_per_unit_field_remains_none_after_system_binding() -> None:
    device = Demo(name="demo", base_power=100.0, rating=0.5)
    device.bind_system_base(200.0)

    assert device.system_base == 200.0
    for mode, expected_rating in (
        (UnitSystem.COMPONENT_BASE, "0.5 pu"),
        (UnitSystem.SYSTEM_BASE, "0.25 pu (system)"),
        (UnitSystem.NATURAL_UNITS, "50 MVA"),
    ):
        with unit_system(mode):
            rendered = repr(device)

        assert "optional_rating=None" in rendered
        assert "base_power='100.0 MVA'" in rendered
        assert f"rating='{expected_rating}'" in rendered


def test_unit_system_context_manager_restores() -> None:
    demo = Demo(name="demo", base_power=100.0, rating=0.8)
    assert "pu" in repr(demo)
    with unit_system(UnitSystem.NATURAL_UNITS):
        s = repr(demo)
        assert "MVA" in s or "100" in s
    assert "pu" in repr(demo)


def test_unit_system_context_manager_switch() -> None:
    demo = Demo(name="demo", base_power=100.0, rating=0.8)
    with unit_system(UnitSystem.SYSTEM_BASE):
        s = repr(demo)
        assert "system" in s or "pu" in s
    assert "pu" in repr(demo)


def test_display_contexts_are_isolated_between_tasks() -> None:
    async def overlap() -> None:
        entered = asyncio.Event()
        release = asyncio.Event()

        async def render() -> UnitSystem:
            with unit_system(UnitSystem.NATURAL_UNITS):
                entered.set()
                await release.wait()
                return get_unit_system()

        with unit_system(UnitSystem.SYSTEM_BASE):
            task = asyncio.create_task(render())
            await entered.wait()
            parent_mode = get_unit_system()
            release.set()
            assert await task is UnitSystem.NATURAL_UNITS
            assert parent_mode is get_unit_system() is UnitSystem.SYSTEM_BASE

    original = get_unit_system()
    asyncio.run(overlap())
    assert get_unit_system() is original


def test_system_display_uses_a_common_power_unit_and_leaves_voltage_on_its_base() -> None:
    class Meter(HasPerUnit):
        base: Annotated[float, Unit("kW")]
        voltage_base: Annotated[float, Unit("kV")]
        power: Annotated[float, PerUnit(base="base")]
        voltage: Annotated[float, PerUnit(base="voltage_base")]

    device = Meter(base=100_000, voltage_base=13.8, power=0.5, voltage=1.0)
    device.bind_system_base(200)
    with unit_system(UnitSystem.SYSTEM_BASE):
        assert "power='0.25 pu (system)'" in repr(device)
        assert "voltage='1.0 pu'" in repr(device)


def test_component_base_is_a_string_enum_without_the_old_name() -> None:
    assert isinstance(UnitSystem.COMPONENT_BASE, str)
    assert str(UnitSystem.COMPONENT_BASE) == "COMPONENT_BASE"
    assert UnitSystem("COMPONENT_BASE") is UnitSystem.COMPONENT_BASE
    assert not hasattr(UnitSystem, "DEVICE_BASE")
    with pytest.raises(ValueError):
        UnitSystem("DEVICE_BASE")


def test_set_unit_system_returns_effective_mode() -> None:
    previous = get_unit_system()
    try:
        selected = set_unit_system(UnitSystem.NATURAL_UNITS)
        assert selected is UnitSystem.NATURAL_UNITS
        assert get_unit_system() is selected
    finally:
        set_unit_system(previous)


@pytest.mark.parametrize("hidden_unit", [False, True])
def test_unit_models_respect_fields_hidden_from_repr(hidden_unit: bool) -> None:
    from pydantic import Field

    hidden_type = Annotated[float, Unit("MW")] if hidden_unit else float

    class Device(HasUnits, BaseModel):
        secret: hidden_type = Field(repr=False)
        power: Annotated[float, Unit("MW")]

    device = Device(secret=123456789, power=1)
    assert "secret" not in repr(device)
    assert "123456789" not in repr(device)
    assert "1.0 MW" in repr(device)
    assert device.model_dump()["secret"] == 123456789


def test_boolean_field_assignment_is_not_formatted_as_a_unit() -> None:
    model = DisplayFields(base_power=100.0, rating=0.5)
    model.rating = True

    with unit_system(UnitSystem.COMPONENT_BASE):
        rendered = repr(model)

    assert "rating=True" in rendered
    assert "True pu" not in rendered


@pytest.mark.parametrize("mode", list(UnitSystem))
def test_structured_values_remain_representable_in_every_display_mode(mode: UnitSystem) -> None:
    class Limits(BaseModel):
        minimum: float

    class Device(HasPerUnit, BaseModel):
        base_power: Annotated[float, Unit("MW")]
        limits: Annotated[Limits, PerUnit("MW", base="base_power")]

    device = Device.model_validate({"base_power": 100.0, "limits": {"minimum": 0.5}})
    device.bind_system_base(200.0)
    with unit_system(mode):
        assert "Limits(minimum=0.5)" in repr(device)
    assert device.limits.minimum == 0.5
