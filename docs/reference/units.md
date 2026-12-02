# Unit-aware models

Use unit annotations on Pydantic model fields to accept physical-unit inputs while
storing ordinary numeric values. Choose the declaration that matches the field:

- A plain `float` has no unit metadata or unit conversion.
- `Unit("MW")` stores a magnitude in a fixed natural unit.
- `PerUnit(base="base_power")` stores a value relative to another field.
- A {py:class}`~infrasys.base_quantity.BaseQuantity` subclass stores a Pint quantity
  when the value itself needs units and unit-aware arithmetic.

The helpers and mixins below are exported from `infrasys`. See the
[units API reference](api/units.md) for their signatures.

## Declare unit-aware fields

Use `typing.Annotated` to attach {py:func}`~infrasys.units.Unit` or
{py:func}`~infrasys.units.PerUnit` to a field. Put
{py:class}`~infrasys.units.HasUnits` before `BaseModel` or
{py:class}`~infrasys.component.Component` in the inheritance list.

```python
from typing import Annotated

from pydantic import BaseModel

from infrasys import HasUnits, PerUnit, Unit


class Generator(HasUnits, BaseModel):
    base_power: Annotated[float, Unit("MW")]
    output: Annotated[float, PerUnit(base="base_power")]
    ramp: Annotated[float, PerUnit("MW/min", base="base_power")]
    voltage: Annotated[float, Unit("kV")]


generator = Generator.model_validate(
    {
        "base_power": 100,
        "output": {"value": 50000, "unit": "kW"},
        "ramp": {"value": 600, "unit": "MW/hour"},
        "voltage": {"value": 13800, "unit": "V"},
    }
)
print(generator.model_dump())
```

```text
{'base_power': 100.0, 'output': 0.5, 'ramp': 0.1, 'voltage': 13.8}
```

A bare number is already in the field's declared representation. For `Unit`,
that is the declared natural unit. For `PerUnit`, it is relative to the base.
A labelled mapping converts from its `unit` before Pydantic validates the field.
For example, 50000 kW is 50 MW, or 0.5 on a 100 MW base.

A per-unit base must be a field annotated with a natural `Unit`, declared before
its dependent field. If the natural unit is omitted from `PerUnit`, it is inherited
from the base. Specify it for a rate such as `MW/min`. The natural unit divided
by the base unit must be dimensionless or an inverse-time rate. Converting a
natural-unit input requires a finite, non-zero base.

The label `"pu"` is reserved for an already-normalized per-unit input, such as
`{"value": 0.5, "unit": "pu"}`. It is not a natural unit for `Unit` or `PerUnit`.
`Unit` can also convert labelled scalar inputs without `HasUnits`. The mixin adds
unit-aware representations and resolves bases for `PerUnit` fields.

## Per-unit collections and models

A `PerUnit` field can contain a typed collection or a Pydantic model whose fields
have no unit annotations of their own. One input unit applies to the numeric
values in the collection or model. Bare structured values are already per-unit.

```python
from typing import Annotated

from pydantic import BaseModel

from infrasys import HasUnits, PerUnit, Unit


class Limits(BaseModel):
    minimum: float
    maximum: float


class Profile(HasUnits, BaseModel):
    base_power: Annotated[float, Unit("MW")]
    output: Annotated[float | list[float], PerUnit(base="base_power")]
    limits: Annotated[Limits, PerUnit(base="base_power")]


profile = Profile.model_validate(
    {
        "base_power": 100,
        "output": {"value": [25, 75], "unit": "MW"},
        "limits": {"value": {"minimum": 20, "maximum": 80}, "unit": "MW"},
    }
)
print(profile.model_dump(mode="json")["output"])
print(profile.model_dump(mode="json")["limits"])
print(Profile.model_validate_json(profile.model_dump_json()) == profile)

empty = Profile.model_validate(
    {"base_power": 100, "output": [], "limits": {"minimum": 0.2, "maximum": 0.8}}
)
print(empty.model_dump(mode="json")["output"])
```

```text
{'value': [0.25, 0.75], 'unit': 'pu'}
{'value': {'minimum': 0.2, 'maximum': 0.8}, 'unit': 'pu'}
True
{'value': [], 'unit': 'pu'}
```

Structured values serialize with a `"pu"` envelope so they can be reloaded without
converting them twice. A field declared as `float` serializes as a number, as does
the scalar branch of `float | list[float]`. An optional field set to `None` remains `None`.
For a labelled collection union, the mapping or sequence branch must be
unambiguous.

A bare mapping can be ambiguous if its `value` and `unit` entries themselves look
like a unit envelope. Such inputs are interpreted as envelopes. To preserve the
mapping as data, wrap it in an additional
`{"value": ..., "unit": "pu"}` envelope.

## Display unit-aware values

{py:class}`~infrasys.units.UnitSystem` selects how scalar fields appear in
`repr()`. It does not change stored values or Pydantic serialization.
{py:class}`~infrasys.units.HasPerUnit` adds an instance-local system base for
display.

```python
from typing import Annotated

from infrasys import HasPerUnit, PerUnit, Unit, UnitSystem, unit_system


class DisplayGenerator(HasPerUnit):
    base_power: Annotated[float, Unit("MVA")]
    output: Annotated[float, PerUnit("MW", base="base_power")]
    ramp: Annotated[float, PerUnit("MW/min", base="base_power")]


device = DisplayGenerator(base_power=100, output=0.5, ramp=0.1)
device.bind_system_base(200)
for mode in (UnitSystem.COMPONENT_BASE, UnitSystem.SYSTEM_BASE, UnitSystem.NATURAL_UNITS):
    with unit_system(mode):
        print(mode.value, repr(device))
```

```text
COMPONENT_BASE DisplayGenerator(base_power='100.0 MVA', output='0.5 pu', ramp='0.1 pu/min')
SYSTEM_BASE DisplayGenerator(base_power='100.0 MVA', output='0.25 pu (system)', ramp='0.05 pu/min (system)')
NATURAL_UNITS DisplayGenerator(base_power='100.0 MVA', output='50 MW', ramp='10 MW/min')
```

`COMPONENT_BASE` is the default. `SYSTEM_BASE` uses the system power base passed
to {py:meth}`~infrasys.units.HasPerUnit.bind_system_base` in MVA. If no system
base is bound, values remain on their component base. Fields with a non-power
base also remain on their component base. Pass `None` to clear the system base.
`NATURAL_UNITS` displays the declared natural unit, including the time unit of a rate.

{py:func}`~infrasys.units.unit_system` temporarily sets the strategy and restores
it on exit. The setting is local to the current execution context.
{py:func}`~infrasys.units.set_unit_system` and
{py:func}`~infrasys.units.get_unit_system` set and retrieve that context's strategy.
Only scalar values receive unit formatting. Structured values keep their native
model representation.

## Convert outside a model

{py:func}`~infrasys.units.convert_to_internal` accepts a number or a
{py:class}`~infrasys.units.UnitInput` mapping. Pass the unit specification and
any required base as keyword arguments:

```python
from infrasys import PerUnit
from infrasys.units import convert_to_internal


value = convert_to_internal(
    {"value": 50, "unit": "MW"},
    spec=PerUnit(base="base_power"),
    base_value=100,
    base_unit="MW",
)
print(value)
```

```text
0.5
```

{py:func}`~infrasys.units.format_for_display` formats an internal scalar using
an explicitly selected unit system. Both helpers use the shared
{py:data}`~infrasys.units.ureg` registry.
