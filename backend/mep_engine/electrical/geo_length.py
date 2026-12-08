"""Geo-derived cable length for electrical circuits.

Ported verbatim from packages/mechx_engine/lib/electrical/geo_length.dart.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from ..geometry.building import BuildingLevels, MountingHeights
from ..geometry.scale_calibration import ScaleCalibration
from ..standards.profile import _DartStrEnum
from ..units import Length

if TYPE_CHECKING:
    from .model import ElectricalCircuit, ElectricalPanel


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


@dataclass(frozen=True, init=False, slots=True)
class LayoutPos:
    """Where a panel or circuit's load sits on the shared calibrated PDF substrate."""
    sheet_id: str
    floor_index: int
    x: float
    y: float

    def __init__(
        self,
        sheet_id: str | None = None,
        floor_index: int | None = None,
        x: float | None = None,
        y: float | None = None,
        *,
        sheetId: str | None = None,
        floorIndex: int | None = None,
    ) -> None:
        sid = sheetId if sheetId is not None else sheet_id
        fi = floorIndex if floorIndex is not None else floor_index
        if sid is None or fi is None or x is None or y is None:
            raise TypeError("LayoutPos requires sheet_id, floor_index, x, y")
        object.__setattr__(self, "sheet_id", str(sid))
        object.__setattr__(self, "floor_index", int(fi))
        object.__setattr__(self, "x", float(x))
        object.__setattr__(self, "y", float(y))

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    @property
    def floorIndex(self) -> int:
        return self.floor_index

    def copy_with(
        self,
        *,
        sheet_id: str | None = None,
        floor_index: int | None = None,
        x: float | None = None,
        y: float | None = None,
        sheetId: str | None = None,
        floorIndex: int | None = None,
    ) -> LayoutPos:
        sid = sheetId if sheetId is not None else sheet_id
        fi = floorIndex if floorIndex is not None else floor_index
        return LayoutPos(
            sheet_id=self.sheet_id if sid is None else sid,
            floor_index=self.floor_index if fi is None else fi,
            x=self.x if x is None else x,
            y=self.y if y is None else y,
        )

    copyWith = copy_with

    def to_json(self) -> dict[str, Any]:
        return {
            "sheetId": self.sheet_id,
            "floorIndex": self.floor_index,
            "x": self.x,
            "y": self.y,
        }

    toJson = to_json

    @staticmethod
    def from_json(json_map: Mapping[str, Any]) -> LayoutPos:
        sid = json_map.get("sheetId")
        fi = json_map.get("floorIndex")
        rx = json_map.get("x")
        ry = json_map.get("y")
        return LayoutPos(
            sheet_id=sid if isinstance(sid, str) else "",
            floor_index=int(fi) if _is_num(fi) else 0,
            x=float(rx) if _is_num(rx) else 0.0,
            y=float(ry) if _is_num(ry) else 0.0,
        )

    fromJson = from_json

    def __str__(self) -> str:
        return f"LayoutPos(sheet: {self.sheet_id}, floor: {self.floor_index}, x: {self.x}, y: {self.y})"


def layout_pixel_distance(a: LayoutPos, b: LayoutPos) -> float:
    dx = b.x - a.x
    dy = b.y - a.y
    return math.sqrt(dx * dx + dy * dy)


layoutPixelDistance = layout_pixel_distance


def electrical_cable_length(
    from_pos: LayoutPos,
    to_pos: LayoutPos,
    *,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
) -> Length:
    """Real geometric cable length of a panel->load (or panel->sub-panel) run."""
    _ = mounting
    cbs = calibrationBySheet if calibrationBySheet is not None else calibration_by_sheet
    if cbs is None:
        raise TypeError("electrical_cable_length requires calibration_by_sheet")
    cal = cbs.get(from_pos.sheet_id)
    if cal is None:
        return Length(0.0)
    planar = cal.length_for_pixels(layout_pixel_distance(from_pos, to_pos)).meters

    vertical = 0.0
    if from_pos.floor_index != to_pos.floor_index:
        levels = building.level_count
        if 0 <= from_pos.floor_index < levels and 0 <= to_pos.floor_index < levels:
            vertical = building.riser_length(from_pos.floor_index, to_pos.floor_index).meters

    return Length(planar + vertical)


electricalCableLength = electrical_cable_length


class CircuitLengthSource(_DartStrEnum):
    """Which basis produced a circuit's effective cable length."""
    manual = "manual"
    geo = "geo"
    autoVertical = "autoVertical"


@dataclass(frozen=True, slots=True)
class ResolvedCircuitLength:
    """Named record ({Length length, CircuitLengthSource source})."""
    length: Length
    source: CircuitLengthSource

    def __iter__(self) -> Iterator[Length | CircuitLengthSource]:
        yield self.length
        yield self.source


def auto_vertical_leg_m(
    circuit: ElectricalCircuit,
    panel: ElectricalPanel,
    building: BuildingLevels,
) -> float:
    """Vertical leg (m) an MEP-synced way adds to its minted allowance (T9)."""
    if circuit.length_user_set:
        return 0.0
    if circuit.source_equipment_id is None or circuit.feeds_panel_id is not None:
        return 0.0
    a = panel.floor_index
    b = circuit.load_pos.floor_index if circuit.load_pos is not None else None
    n = building.level_count
    if a is None or b is None or a == b:
        return 0.0
    if a < 0 or b < 0 or a >= n or b >= n:
        return 0.0
    return building.riser_length(a, b).meters


autoVerticalLegM = auto_vertical_leg_m


def resolve_circuit_length_detailed(
    circuit: ElectricalCircuit,
    panel: ElectricalPanel,
    *,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    panel_by_id: Mapping[str, ElectricalPanel] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    panelById: Mapping[str, ElectricalPanel] | None = None,
) -> ResolvedCircuitLength:
    cbs = calibrationBySheet if calibrationBySheet is not None else calibration_by_sheet
    if cbs is None:
        raise TypeError("resolve_circuit_length_detailed requires calibration_by_sheet")
    pbi = panelById if panelById is not None else (panel_by_id if panel_by_id is not None else {})

    from_pos = panel.layout_pos
    if from_pos is None:
        up = auto_vertical_leg_m(circuit, panel, building)
        if up > 0.0:
            return ResolvedCircuitLength(
                length=Length(circuit.length.meters + up),
                source=CircuitLengthSource.autoVertical,
            )
        return ResolvedCircuitLength(length=circuit.length, source=CircuitLengthSource.manual)

    if circuit.feeds_panel_id is not None:
        target_panel = pbi.get(circuit.feeds_panel_id)
        to_pos = target_panel.layout_pos if target_panel is not None else None
    else:
        to_pos = circuit.load_pos

    if to_pos is None:
        return ResolvedCircuitLength(length=circuit.length, source=CircuitLengthSource.manual)

    geo = electrical_cable_length(
        from_pos,
        to_pos,
        calibration_by_sheet=cbs,
        building=building,
        mounting=mounting,
    )
    if geo.meters <= 0.0:
        return ResolvedCircuitLength(length=circuit.length, source=CircuitLengthSource.manual)
    return ResolvedCircuitLength(length=geo, source=CircuitLengthSource.geo)


resolveCircuitLengthDetailed = resolve_circuit_length_detailed


def resolve_circuit_length(
    circuit: ElectricalCircuit,
    panel: ElectricalPanel,
    *,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    panel_by_id: Mapping[str, ElectricalPanel] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    panelById: Mapping[str, ElectricalPanel] | None = None,
) -> Length:
    return resolve_circuit_length_detailed(
        circuit,
        panel,
        calibration_by_sheet=calibration_by_sheet,
        building=building,
        mounting=mounting,
        panel_by_id=panel_by_id,
        calibrationBySheet=calibrationBySheet,
        panelById=panelById,
    ).length


resolveCircuitLength = resolve_circuit_length
