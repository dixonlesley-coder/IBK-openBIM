"""A5 — the unified MEP → electrical auto-feed.

The payoff of the iSystem merge: a pump or fan that the mechanical engine has
ALREADY sized (`PumpDuty` / `FanDuty` in `sizing/{pump,fan}`) becomes an
electrical load automatically — no re-entry of the kW. This module is a PURE
MAPPING, not a parallel calculation (guardrail §12.5): the electrical full-load
current is DERIVED from the existing mechanical duty.

The mechanical duties carry power only — no voltage / phase / power-factor. So a
neutral descriptor (MepEquipmentLoad) is built from a duty plus the electrical
attributes (phases, cosφ, motor efficiency), the full-load amps are derived
(equipment_full_load_current), and the load is projected into an
ElectricalCircuit (equipment_to_circuit) carrying:
  * `source_equipment_id` — so a re-import updates the circuit in place, and
  * `fla_override_a` — so A4 `computePanel` sizes off MechX's derived current
    verbatim rather than re-deriving it from kW.

Ported verbatim from packages/mechx_engine/lib/electrical/load_list.dart.
"""
from __future__ import annotations

import math
from typing import Any

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..sizing.fan import FanDuty
from ..sizing.pump import PumpDuty
from ..standards.profile import _DartStrEnum
from ..units import Current, Length, Power, Voltage
from .geo_length import LayoutPos
from .load_kind import LoadKind
from .model import CircuitRole, ElectricalCircuit, ElectricalSystem
from .sizing import load_current, round_to

# ── source taxonomy ──────────────────────────────────────────────────────────


class MepLoadSource(_DartStrEnum):
    """The kind of MEP equipment an electrical load was derived from."""
    supplyPump = "supplyPump"
    boosterPump = "boosterPump"
    sumpPump = "sumpPump"
    transferPump = "transferPump"
    supplyFan = "supplyFan"
    exhaustFan = "exhaustFan"
    returnFan = "returnFan"
    firePump = "firePump"
    hotWaterRecircPump = "hotWaterRecircPump"
    hvacUnit = "hvacUnit"
    generic = "generic"
    # Backlog G-2 (2026-11-13) — appended last so stored indices never shift.
    waterHeater = "waterHeater"

    @property
    def is_pump(self) -> bool:
        """Is this source a pump (vs. a fan)? Drives the default LoadKind."""
        return self not in (
            MepLoadSource.supplyFan,
            MepLoadSource.exhaustFan,
            MepLoadSource.returnFan,
            MepLoadSource.waterHeater,
        )

    @property
    def isPump(self) -> bool:
        return self.is_pump

    @property
    def circuit_load_kind(self) -> LoadKind:
        """The LoadKind the derived circuit is minted with."""
        if self is MepLoadSource.waterHeater:
            return LoadKind.heating
        if self is MepLoadSource.hvacUnit:
            return LoadKind.hvac
        if self.is_pump:
            return LoadKind.pump
        return LoadKind.motor

    @property
    def circuitLoadKind(self) -> LoadKind:
        return self.circuit_load_kind

    @property
    def is_life_safety(self) -> bool:
        """Is this source a life-safety load (no RCD, fire-resistant cable)?"""
        return self is MepLoadSource.firePump

    @property
    def isLifeSafety(self) -> bool:
        return self.is_life_safety

    @property
    def label(self) -> str:
        return _LABELS[self]

    @property
    def label_id(self) -> str:
        """Backlog B-4 — the Indonesian twin of label."""
        return _LABELS_ID[self]

    @property
    def labelId(self) -> str:
        return self.label_id

    def label_for(self, *, indonesian: bool) -> str:
        return self.label_id if indonesian else self.label

    def labelFor(self, *, indonesian: bool) -> str:
        return self.label_for(indonesian=indonesian)


_LABELS: dict[MepLoadSource, str] = {
    MepLoadSource.supplyPump: "Supply pump",
    MepLoadSource.boosterPump: "Booster pump",
    MepLoadSource.sumpPump: "Sump pump",
    MepLoadSource.transferPump: "Transfer pump",
    MepLoadSource.supplyFan: "Supply fan",
    MepLoadSource.exhaustFan: "Exhaust fan",
    MepLoadSource.returnFan: "Return fan",
    MepLoadSource.firePump: "Fire pump",
    MepLoadSource.hotWaterRecircPump: "HW recirc pump",
    MepLoadSource.hvacUnit: "HVAC unit",
    MepLoadSource.generic: "Equipment",
    MepLoadSource.waterHeater: "Water heater",
}

_LABELS_ID: dict[MepLoadSource, str] = {
    MepLoadSource.supplyPump: "Pompa suplai",
    MepLoadSource.boosterPump: "Pompa booster",
    MepLoadSource.sumpPump: "Pompa sump",
    MepLoadSource.transferPump: "Pompa transfer",
    MepLoadSource.supplyFan: "Kipas suplai",
    MepLoadSource.exhaustFan: "Kipas buang",
    MepLoadSource.returnFan: "Kipas udara balik",
    MepLoadSource.firePump: "Pompa kebakaran",
    MepLoadSource.hotWaterRecircPump: "Pompa sirkulasi air panas",
    MepLoadSource.hvacUnit: "Unit HVAC",
    MepLoadSource.generic: "Peralatan",
    MepLoadSource.waterHeater: "Pemanas air",
}

# ── defaults ─────────────────────────────────────────────────────────────────

# Default power factor for a rotating-machine electrical load when the duty
# provider does not specify one. NOT a PUIL clause.
default_motor_cos_phi: float = 0.85
# Default motor efficiency used to convert mechanical power to electrical input
# power when the duty does not carry `motorInputPower` (0.90).
default_motor_efficiency: float = 0.90

# ── neutral descriptor ───────────────────────────────────────────────────────


@dual_dataclass
class MepEquipmentLoad:
    """A neutral, framework-free descriptor of ONE piece of rotating equipment as an
    electrical load. Built from a mechanical duty plus the electrical attributes."""
    id: str
    name: str
    source: MepLoadSource
    mechanical_power: Power
    electrical_input_power: Power | None = None
    demand_factor: float | None = None
    phases: int = 3
    cos_phi: float = default_motor_cos_phi
    motor_efficiency: float = default_motor_efficiency
    load_pos: LayoutPos | None = None

    @property
    def three_phase(self) -> bool:
        """True when supplied three-phase."""
        return self.phases == 3

    @classmethod
    def from_pump_duty(
        cls,
        duty: PumpDuty,
        *,
        id: str,
        name: str,
        source: MepLoadSource = MepLoadSource.supplyPump,
        phases: int = 3,
        cos_phi: float = default_motor_cos_phi,
        motor_efficiency: float = default_motor_efficiency,
        load_pos: LayoutPos | None = None,
    ) -> MepEquipmentLoad:
        """Build a load descriptor from an already-sized PumpDuty (nameplate-aware input)."""
        return cls(
            id=id,
            name=name,
            source=source,
            mechanical_power=duty.selected_motor,
            electrical_input_power=cls.nameplate_input(
                duty.motor_input_power, duty.selected_motor, motor_efficiency
            ),
            phases=phases,
            cos_phi=cos_phi,
            motor_efficiency=motor_efficiency,
            load_pos=load_pos,
        )

    @classmethod
    def from_fan_duty(
        cls,
        duty: FanDuty,
        *,
        id: str,
        name: str,
        source: MepLoadSource = MepLoadSource.supplyFan,
        phases: int = 3,
        cos_phi: float = default_motor_cos_phi,
        motor_efficiency: float = default_motor_efficiency,
        load_pos: LayoutPos | None = None,
    ) -> MepEquipmentLoad:
        """Build a load descriptor from an already-sized FanDuty."""
        return cls(
            id=id,
            name=name,
            source=source,
            mechanical_power=duty.selected_motor,
            electrical_input_power=cls.nameplate_input(
                duty.motor_input_power, duty.selected_motor, motor_efficiency
            ),
            phases=phases,
            cos_phi=cos_phi,
            motor_efficiency=motor_efficiency,
            load_pos=load_pos,
        )

    @staticmethod
    def nameplate_input(
        operating_input: Power, selected_motor: Power, motor_efficiency: float
    ) -> Power:
        """max(operating-point input, nameplate input = selected_motor ÷ efficiency)."""
        plate = selected_motor.watts / motor_efficiency if motor_efficiency > 0 else 0.0
        return Power(max(operating_input.watts, plate))

    @property
    def input_power(self) -> Power:
        """The electrical input power that drives the load current."""
        if self.electrical_input_power is not None:
            return self.electrical_input_power
        return Power(self.mechanical_power.watts / self.motor_efficiency)


# ── derivation ───────────────────────────────────────────────────────────────


@dual_kwargs
def equipment_full_load_current(e: MepEquipmentLoad, *, voltage: Voltage) -> Current:
    """Derive the full-load amps (FLA) for e at a panel voltage.

      P = electricalInputPower ?? mechanicalPower / η_m
      I = P / (√3·V·cosφ) (3-phase)  or  P / (V·cosφ) (1-phase)
    """
    return load_current(
        power=e.input_power,
        voltage=voltage,
        cos_phi=e.cos_phi,
        three_phase=e.three_phase,
    )


@dual_kwargs
def equipment_terminal_voltage(
    e: MepEquipmentLoad,
    *,
    panel_voltage: Voltage,
    panel_system: ElectricalSystem | None = None,
) -> Voltage:
    """The voltage a piece of equipment actually sees on a board whose LINE voltage is
    panel_voltage (single-phase on a 3-phase board runs at V_LL/√3, whole volt)."""
    if e.three_phase:
        return panel_voltage
    if panel_system is not None:
        board_three_phase = panel_system is ElectricalSystem.threePhase
    else:
        board_three_phase = panel_voltage.volts > 300
    if board_three_phase:
        return Voltage(round_to(panel_voltage.volts / math.sqrt(3), 0))
    return panel_voltage


def equipment_circuit_id(e: MepEquipmentLoad) -> str:
    """Stable circuit id for the circuit derived from equipment e."""
    return f"mep-{e.id}"


@dual_kwargs
def equipment_to_circuit(
    e: MepEquipmentLoad,
    *,
    panel_voltage: Voltage,
    panel_system: ElectricalSystem | None = None,
    length_m: float = 10,
    demand_factor: float = 1,
) -> ElectricalCircuit:
    """Project a sized piece of MEP equipment into a branch ElectricalCircuit."""
    fla = equipment_full_load_current(
        e,
        voltage=equipment_terminal_voltage(
            e, panel_voltage=panel_voltage, panel_system=panel_system
        ),
    )
    return ElectricalCircuit(
        id=equipment_circuit_id(e),
        name=e.name,
        role=CircuitRole.branch,
        load_w=e.input_power.watts,
        cos_phi=e.cos_phi,
        length=Length(max(0, length_m)),
        load_kind=e.source.circuit_load_kind,
        demand_factor=e.demand_factor if e.demand_factor is not None else demand_factor,
        # Backlog G-2 — a resistive heater is no motor (no shaft rating).
        motor_kw=None if e.source is MepLoadSource.waterHeater else e.mechanical_power.in_kilo_watts,
        phases=e.phases,
        life_safety=e.source.is_life_safety,
        # A life-safety machine (fire pump) is minted on fire-resistant cable.
        cable_type="FRC" if e.source.is_life_safety else None,
        source_equipment_id=e.id,
        fla_override_a=fla,
        load_pos=e.load_pos,
    )


@dual_kwargs
def build_equipment_circuits(
    loads: list[MepEquipmentLoad],
    *,
    panel_voltage: Voltage,
    panel_system: ElectricalSystem | None = None,
    length_m: float = 10,
    demand_factor: float = 1,
) -> list[ElectricalCircuit]:
    """Map a whole list of sized MEP equipment to electrical circuits (order preserved)."""
    return [
        equipment_to_circuit(
            e,
            panel_voltage=panel_voltage,
            panel_system=panel_system,
            length_m=length_m,
            demand_factor=demand_factor,
        )
        for e in loads
    ]


export_camel_aliases(globals())
