"""Core MEP network graph model, node/edge types, elevations, and lengths.

Ported verbatim from packages/mechx_engine/lib/network/network.dart, with:
- Pure-Python Point2D replacing Flutter Offset on NetNode.position
- Additive NetNode.z_offset_m (default 0.0 m) for 3D authoring gizmos
- Dual snake_case and Dart-parity camelCase identifiers across all APIs.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Iterable, Mapping, Sequence

from ..units import Diameter, FlowRate, Length, Roughness

if TYPE_CHECKING:
    from ..geometry.building import BuildingLevels, MountingHeights
    from ..geometry.calibration import ScaleCalibration
    from ..standards.products import DuctProduct, PipeProduct
    from ..standards.sni import PlumbingFixture


class _DartEnum(str, Enum):
    """(str, Enum) base providing Dart's 0-based declaration `.index`."""

    @property
    def index(self) -> int:  # type: ignore[override]
        return _ENUM_INDEX_CACHE.setdefault(
            type(self), {m: i for i, m in enumerate(type(self))}
        )[self]


_ENUM_INDEX_CACHE: dict[type[Enum], dict[Enum, int]] = {}


@dataclass(frozen=True, slots=True)
class Point2D:
    """Pure-Python 2D sheet coordinate replacing Flutter's Offset(dx, dy)."""

    dx: float
    dy: float

    @property
    def x(self) -> float:
        return self.dx

    @property
    def y(self) -> float:
        return self.dy


class FlowRegime(_DartEnum):
    """The sizing code path a service uses (§7): pressurized vs gravity vs air."""

    pressurized = "pressurized"
    gravity = "gravity"
    air = "air"


class ServiceType(_DartEnum):
    """Service a network element carries."""

    coldWater = "coldWater"
    hotWater = "hotWater"
    drainage = "drainage"
    vent = "vent"
    rainwater = "rainwater"
    duct = "duct"  # HVAC supply air
    returnAir = "returnAir"  # HVAC return air
    exhaust = "exhaust"  # HVAC exhaust air
    fireSprinkler = "fireSprinkler"
    fireHydrant = "fireHydrant"

    @property
    def regime(self) -> FlowRegime:
        if self in (
            ServiceType.coldWater,
            ServiceType.hotWater,
            ServiceType.fireSprinkler,
            ServiceType.fireHydrant,
        ):
            return FlowRegime.pressurized
        if self in (
            ServiceType.drainage,
            ServiceType.vent,
            ServiceType.rainwater,
        ):
            return FlowRegime.gravity
        return FlowRegime.air

    @property
    def is_air(self) -> bool:
        """True for the HVAC air services (supply / return / exhaust)."""
        return self.regime == FlowRegime.air

    @property
    def isAir(self) -> bool:
        return self.is_air

    @property
    def is_extract_air(self) -> bool:
        """True for the EXTRACT air services (return + exhaust)."""
        return self == ServiceType.returnAir or self == ServiceType.exhaust

    @property
    def isExtractAir(self) -> bool:
        return self.is_extract_air


def default_duct_product_for_service(service: ServiceType) -> DuctProduct:
    """Default duct PRODUCT for an air service when unset on the segment."""
    from ..standards.products import DuctProduct

    return DuctProduct.bjls if service == ServiceType.exhaust else DuctProduct.pu


defaultDuctProductForService = default_duct_product_for_service


def effective_duct_product_for(edge: NetEdge) -> DuctProduct:
    """Effective duct product for an air edge."""
    return (
        edge.duct_product
        if edge.duct_product is not None
        else default_duct_product_for_service(edge.service)
    )


effectiveDuctProductFor = effective_duct_product_for


def _duct_roughness_for(product: DuctProduct) -> Roughness:
    from ..standards import products as _products

    fn = getattr(_products, "duct_roughness_for", None) or getattr(
        _products, "ductRoughnessFor"
    )
    return fn(product)


def default_duct_roughness_for_service(service: ServiceType) -> Roughness:
    """Backlog F-1 — Darcy wall roughness ε of a duct of [service] when unset."""
    return _duct_roughness_for(default_duct_product_for_service(service))


defaultDuctRoughnessForService = default_duct_roughness_for_service


def effective_duct_roughness_for(edge: NetEdge) -> Roughness:
    """Backlog F-1 — Darcy wall roughness ε of a drawn duct [edge]."""
    return _duct_roughness_for(effective_duct_product_for(edge))


effectiveDuctRoughnessFor = effective_duct_roughness_for


class EdgeKind(_DartEnum):
    """Horizontal [run] or vertical [riser]."""

    run = "run"
    riser = "riser"


class NodeRole(_DartEnum):
    """What a node represents vertically: ceiling [main], [fixture], or [plant]."""

    main = "main"
    fixture = "fixture"
    plant = "plant"


class JunctionFitting(_DartEnum):
    """Pipe fitting a junction node represents where runs meet."""

    auto = "auto"
    coupling = "coupling"
    elbow = "elbow"
    tee = "tee"
    wye = "wye"
    teeWye = "teeWye"
    cross = "cross"
    cap = "cap"

    @property
    def label(self) -> str:
        return _JUNCTION_FITTING_LABELS[self]


_JUNCTION_FITTING_LABELS: dict[JunctionFitting, str] = {
    JunctionFitting.auto: "Auto",
    JunctionFitting.coupling: "Coupling",
    JunctionFitting.elbow: "Elbow",
    JunctionFitting.tee: "Tee",
    JunctionFitting.wye: "Wye (Y)",
    JunctionFitting.teeWye: "Tee-wye",
    JunctionFitting.cross: "Cross",
    JunctionFitting.cap: "End cap",
}


class NodeComponent(_DartEnum):
    """Placed equipment / component on the network."""

    # Plant (role: plant — a solve source / boundary).
    pump = "pump"
    roofTank = "roofTank"
    groundTank = "groundTank"
    boosterSet = "boosterSet"
    # Valves (role: main — inline on a run).
    gateValve = "gateValve"
    checkValve = "checkValve"
    prv = "prv"
    balancingValve = "balancingValve"
    # Drains (role: fixture — a drainage/storm endpoint).
    roofDrain = "roofDrain"
    floorDrain = "floorDrain"
    cleanout = "cleanout"
    # Riser start/connection marker (role: main).
    riser = "riser"
    # Meters & misc.
    waterMeter = "waterMeter"
    strainer = "strainer"
    expansionTank = "expansionTank"
    airVent = "airVent"
    # Clean-water OUTLET (role: fixture).
    waterOutlet = "waterOutlet"
    # Fire protection.
    sprinklerHead = "sprinklerHead"
    fireExtinguisher = "fireExtinguisher"
    hydrantBox = "hydrantBox"
    hoseReel = "hoseReel"
    fireDeptConnection = "fireDeptConnection"
    pillarHydrant = "pillarHydrant"
    # HVAC / ducting air terminals (role: fixture).
    supplyDiffuser = "supplyDiffuser"
    returnGrille = "returnGrille"
    exhaustGrille = "exhaustGrille"
    linearDiffuser = "linearDiffuser"
    # Dampers + VAV (role: main).
    volumeDamper = "volumeDamper"
    fireDamper = "fireDamper"
    motorizedDamper = "motorizedDamper"
    vavBox = "vavBox"
    # Air units (role: plant).
    ahu = "ahu"
    fcu = "fcu"
    supplyFan = "supplyFan"
    exhaustFan = "exhaustFan"
    # Air-conditioning indoor units (role: plant).
    acCassette = "acCassette"
    acSplitWall = "acSplitWall"
    acDucted = "acDucted"
    # Backlog G-2 — electric storage water heater (role: plant). Appended last.
    waterHeater = "waterHeater"

    @property
    def role(self) -> NodeRole:
        return _NODE_COMPONENT_ROLES.get(self, NodeRole.main)

    @property
    def label(self) -> str:
        return _NODE_COMPONENT_LABELS[self]

    @property
    def minor_loss_k(self) -> float:
        return _NODE_COMPONENT_MINOR_LOSS_K.get(self, 0.0)

    @property
    def minorLossK(self) -> float:
        return self.minor_loss_k

    @property
    def air_loss_c(self) -> float:
        return _NODE_COMPONENT_AIR_LOSS_C.get(self, 0.0)

    @property
    def airLossC(self) -> float:
        return self.air_loss_c

    @property
    def is_electrical_load(self) -> bool:
        return self in _ELECTRICAL_LOAD_COMPONENTS

    @property
    def isElectricalLoad(self) -> bool:
        return self.is_electrical_load

    @property
    def default_motor_kw(self) -> float:
        return _NODE_COMPONENT_DEFAULT_MOTOR_KW.get(self, 0.0)

    @property
    def defaultMotorKw(self) -> float:
        return self.default_motor_kw


_NODE_COMPONENT_ROLES: dict[NodeComponent, NodeRole] = {
    NodeComponent.pump: NodeRole.plant,
    NodeComponent.roofTank: NodeRole.plant,
    NodeComponent.groundTank: NodeRole.plant,
    NodeComponent.boosterSet: NodeRole.plant,
    NodeComponent.roofDrain: NodeRole.fixture,
    NodeComponent.floorDrain: NodeRole.fixture,
    NodeComponent.cleanout: NodeRole.fixture,
    NodeComponent.airVent: NodeRole.fixture,
    NodeComponent.sprinklerHead: NodeRole.fixture,
    NodeComponent.fireExtinguisher: NodeRole.fixture,
    NodeComponent.hydrantBox: NodeRole.fixture,
    NodeComponent.hoseReel: NodeRole.fixture,
    NodeComponent.pillarHydrant: NodeRole.fixture,
    NodeComponent.waterOutlet: NodeRole.fixture,
    NodeComponent.supplyDiffuser: NodeRole.fixture,
    NodeComponent.returnGrille: NodeRole.fixture,
    NodeComponent.exhaustGrille: NodeRole.fixture,
    NodeComponent.linearDiffuser: NodeRole.fixture,
    NodeComponent.ahu: NodeRole.plant,
    NodeComponent.fcu: NodeRole.plant,
    NodeComponent.supplyFan: NodeRole.plant,
    NodeComponent.exhaustFan: NodeRole.plant,
    NodeComponent.acCassette: NodeRole.plant,
    NodeComponent.acSplitWall: NodeRole.plant,
    NodeComponent.acDucted: NodeRole.plant,
    NodeComponent.waterHeater: NodeRole.plant,
}

_NODE_COMPONENT_LABELS: dict[NodeComponent, str] = {
    NodeComponent.pump: "Pump",
    NodeComponent.roofTank: "Roof tank",
    NodeComponent.groundTank: "Ground tank",
    NodeComponent.boosterSet: "Booster set",
    NodeComponent.gateValve: "Gate valve",
    NodeComponent.checkValve: "Check valve",
    NodeComponent.prv: "PRV",
    NodeComponent.balancingValve: "Balancing valve",
    NodeComponent.roofDrain: "Roof drain",
    NodeComponent.floorDrain: "Floor drain",
    NodeComponent.cleanout: "Cleanout",
    NodeComponent.riser: "Riser",
    NodeComponent.waterMeter: "Water meter",
    NodeComponent.strainer: "Strainer",
    NodeComponent.expansionTank: "Expansion tank",
    NodeComponent.airVent: "Air vent",
    NodeComponent.waterOutlet: "Water outlet",
    NodeComponent.sprinklerHead: "Sprinkler head",
    NodeComponent.fireExtinguisher: "Fire extinguisher",
    NodeComponent.hydrantBox: "Hydrant box",
    NodeComponent.hoseReel: "Hose reel",
    NodeComponent.fireDeptConnection: "Fire dept. connection",
    NodeComponent.pillarHydrant: "Pillar hydrant",
    NodeComponent.supplyDiffuser: "Supply diffuser",
    NodeComponent.returnGrille: "Return grille",
    NodeComponent.exhaustGrille: "Exhaust grille",
    NodeComponent.linearDiffuser: "Linear diffuser",
    NodeComponent.volumeDamper: "Volume damper",
    NodeComponent.fireDamper: "Fire damper",
    NodeComponent.motorizedDamper: "Motorized damper",
    NodeComponent.vavBox: "VAV box",
    NodeComponent.ahu: "AHU",
    NodeComponent.fcu: "FCU",
    NodeComponent.supplyFan: "Supply fan",
    NodeComponent.exhaustFan: "Exhaust fan",
    NodeComponent.acCassette: "Cassette AC",
    NodeComponent.acSplitWall: "Split wall AC",
    NodeComponent.acDucted: "Ducted AC",
    NodeComponent.waterHeater: "Water heater",
}

_NODE_COMPONENT_MINOR_LOSS_K: dict[NodeComponent, float] = {
    NodeComponent.gateValve: 0.2,
    NodeComponent.checkValve: 2.0,
    NodeComponent.balancingValve: 3.0,
    NodeComponent.strainer: 2.0,
    NodeComponent.waterMeter: 6.0,
}

_NODE_COMPONENT_AIR_LOSS_C: dict[NodeComponent, float] = {
    NodeComponent.volumeDamper: 0.2,
    NodeComponent.fireDamper: 0.3,
    NodeComponent.motorizedDamper: 0.4,
    NodeComponent.vavBox: 1.5,
}

_ELECTRICAL_LOAD_COMPONENTS: frozenset[NodeComponent] = frozenset(
    {
        NodeComponent.pump,
        NodeComponent.boosterSet,
        NodeComponent.supplyFan,
        NodeComponent.exhaustFan,
        NodeComponent.ahu,
        NodeComponent.fcu,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
        NodeComponent.waterHeater,
    }
)

_NODE_COMPONENT_DEFAULT_MOTOR_KW: dict[NodeComponent, float] = {
    NodeComponent.pump: 1.5,
    NodeComponent.boosterSet: 3.0,
    NodeComponent.supplyFan: 1.1,
    NodeComponent.exhaustFan: 0.75,
    NodeComponent.ahu: 5.5,
    NodeComponent.fcu: 0.25,
    NodeComponent.acSplitWall: 0.9,
    NodeComponent.acCassette: 1.8,
    NodeComponent.acDucted: 2.6,
    NodeComponent.waterHeater: 1.5,
}


def is_non_demand_terminal(c: NodeComponent | None) -> bool:
    """Round 33 (hydraulics-3-1) — non-demand terminal predicate."""
    return (
        c == NodeComponent.cleanout
        or c == NodeComponent.airVent
        or c == NodeComponent.fireExtinguisher
    )


isNonDemandTerminal = is_non_demand_terminal


def is_supply_inlet_component(c: NodeComponent | None) -> bool:
    """Round 34 — supply inlet (FDC siamese)."""
    return c == NodeComponent.fireDeptConnection


isSupplyInletComponent = is_supply_inlet_component


kInlineDeviceComponents: frozenset[NodeComponent] = frozenset(
    {
        NodeComponent.waterMeter,
        NodeComponent.expansionTank,
        NodeComponent.gateValve,
        NodeComponent.checkValve,
        NodeComponent.prv,
        NodeComponent.strainer,
        NodeComponent.balancingValve,
    }
)
K_INLINE_DEVICE_COMPONENTS = kInlineDeviceComponents


def is_inline_device_component(c: NodeComponent | None) -> bool:
    """Round 33 — whether [c] is one of [kInlineDeviceComponents]."""
    return c is not None and c in kInlineDeviceComponents


isInlineDeviceComponent = is_inline_device_component


def downfeed_source_rank(n: NetNode, hot_water_node_ids: set[str] | frozenset[str]) -> int:
    """Round 54 — how plant [n] ranks as the GRAVITY SOURCE of a downfeed water network."""
    if n.component == NodeComponent.roofTank:
        return 0
    if is_inline_device_component(n.component) or n.id in hot_water_node_ids:
        return 2
    return 1


downfeedSourceRank = downfeed_source_rank


def hot_water_node_ids_of(net: Network) -> set[str]:
    """The nodes a hot-water pipe of [net] touches (for [downfeedSourceRank])."""
    out: set[str] = set()
    for e in net.edges:
        if e.service == ServiceType.hotWater:
            out.add(e.from_id)
            out.add(e.to_id)
    return out


hotWaterNodeIdsOf = hot_water_node_ids_of


def is_delivery_fixture(n: NetNode | None) -> bool:
    """Round 33 (hydraulics-3-1) — a fixture-role node that is a real draw-off point."""
    return (
        n is not None
        and n.role == NodeRole.fixture
        and not is_non_demand_terminal(n.component)
    )


isDeliveryFixture = is_delivery_fixture


def is_supply_air_terminal(c: NodeComponent | None) -> bool:
    """Round 31 (hvac-5-1) — supply diffuser or linear diffuser."""
    return c == NodeComponent.supplyDiffuser or c == NodeComponent.linearDiffuser


isSupplyAirTerminal = is_supply_air_terminal


def is_air_source_unit_component(c: NodeComponent | None) -> bool:
    """Round 52 — air SOURCE unit (AHU, supply fan, exhaust fan)."""
    return (
        c == NodeComponent.ahu
        or c == NodeComponent.supplyFan
        or c == NodeComponent.exhaustFan
    )


isAirSourceUnitComponent = is_air_source_unit_component


_UNSET = object()


@dataclass(frozen=True, init=False)
class NetNode:
    """A connection point on [sheet_id] / [floor_index] at ([x], [y]) sheet pixels."""

    id: str
    sheet_id: str
    x: float
    y: float
    floor_index: int
    role: NodeRole = NodeRole.main
    elevation: Length | None = None
    mount_height: Length | None = None
    z_offset_m: float = 0.0
    fixture: PlumbingFixture | None = None
    airflow: FlowRate | None = None
    custom_fixture_id: str | None = None
    roof_area_m2: float | None = None
    component: NodeComponent | None = None
    tank_capacity_litres: float | None = None
    tank_refill_hours: float | None = None
    tank_capacity_auto: bool = False
    electrical_load_w: float | None = None
    face_width_mm: float | None = None
    face_height_mm: float | None = None
    fitting_type: JunctionFitting | None = None
    auto_placed_room_id: str | None = None
    tag_no: int | None = None

    def __init__(
        self,
        id: str,
        sheet_id: str | None = None,
        x: float | None = None,
        y: float | None = None,
        floor_index: int | None = None,
        role: NodeRole = NodeRole.main,
        elevation: Length | None = None,
        mount_height: Length | None = None,
        z_offset_m: float | None = None,
        fixture: PlumbingFixture | None = None,
        airflow: FlowRate | None = None,
        custom_fixture_id: str | None = None,
        roof_area_m2: float | None = None,
        component: NodeComponent | None = None,
        tank_capacity_litres: float | None = None,
        tank_refill_hours: float | None = None,
        tank_capacity_auto: bool | None = None,
        electrical_load_w: float | None = None,
        face_width_mm: float | None = None,
        face_height_mm: float | None = None,
        fitting_type: JunctionFitting | None = None,
        auto_placed_room_id: str | None = None,
        tag_no: int | None = None,
        *,
        position: Point2D | None = None,
        sheetId: str | None = None,
        floorIndex: int | None = None,
        mountHeight: Length | None = None,
        zOffsetM: float | None = None,
        customFixtureId: str | None = None,
        roofAreaM2: float | None = None,
        tankCapacityLitres: float | None = None,
        tankRefillHours: float | None = None,
        tankCapacityAuto: bool | None = None,
        electricalLoadW: float | None = None,
        faceWidthMm: float | None = None,
        faceHeightMm: float | None = None,
        fittingType: JunctionFitting | None = None,
        autoPlacedRoomId: str | None = None,
        tagNo: int | None = None,
    ) -> None:
        resolved_sheet = sheet_id if sheet_id is not None else sheetId
        if resolved_sheet is None:
            raise TypeError("NetNode requires 'sheet_id' (or 'sheetId')")
        if position is not None:
            rx = float(position.dx) if x is None else float(x)
            ry = float(position.dy) if y is None else float(y)
        else:
            if x is None or y is None:
                raise TypeError("NetNode requires 'x' and 'y' (or 'position')")
            rx = float(x)
            ry = float(y)
        resolved_floor = floor_index if floor_index is not None else floorIndex
        if resolved_floor is None:
            raise TypeError("NetNode requires 'floor_index' (or 'floorIndex')")

        object.__setattr__(self, "id", id)
        object.__setattr__(self, "sheet_id", resolved_sheet)
        object.__setattr__(self, "x", rx)
        object.__setattr__(self, "y", ry)
        object.__setattr__(self, "floor_index", int(resolved_floor))
        object.__setattr__(self, "role", role)
        object.__setattr__(self, "elevation", elevation)
        object.__setattr__(
            self,
            "mount_height",
            mount_height if mount_height is not None else mountHeight,
        )
        resolved_z_offset = (
            z_offset_m
            if z_offset_m is not None
            else (zOffsetM if zOffsetM is not None else 0.0)
        )
        object.__setattr__(self, "z_offset_m", float(resolved_z_offset))
        object.__setattr__(self, "fixture", fixture)
        object.__setattr__(self, "airflow", airflow)
        object.__setattr__(
            self,
            "custom_fixture_id",
            custom_fixture_id if custom_fixture_id is not None else customFixtureId,
        )
        resolved_roof = roof_area_m2 if roof_area_m2 is not None else roofAreaM2
        object.__setattr__(
            self,
            "roof_area_m2",
            float(resolved_roof) if resolved_roof is not None else None,
        )
        object.__setattr__(self, "component", component)
        resolved_cap = (
            tank_capacity_litres
            if tank_capacity_litres is not None
            else tankCapacityLitres
        )
        object.__setattr__(
            self,
            "tank_capacity_litres",
            float(resolved_cap) if resolved_cap is not None else None,
        )
        resolved_refill = (
            tank_refill_hours if tank_refill_hours is not None else tankRefillHours
        )
        object.__setattr__(
            self,
            "tank_refill_hours",
            float(resolved_refill) if resolved_refill is not None else None,
        )
        resolved_cap_auto = (
            tank_capacity_auto
            if tank_capacity_auto is not None
            else (tankCapacityAuto if tankCapacityAuto is not None else False)
        )
        object.__setattr__(self, "tank_capacity_auto", bool(resolved_cap_auto))
        resolved_elec = (
            electrical_load_w if electrical_load_w is not None else electricalLoadW
        )
        object.__setattr__(
            self,
            "electrical_load_w",
            float(resolved_elec) if resolved_elec is not None else None,
        )
        resolved_fw = face_width_mm if face_width_mm is not None else faceWidthMm
        object.__setattr__(
            self,
            "face_width_mm",
            float(resolved_fw) if resolved_fw is not None else None,
        )
        resolved_fh = face_height_mm if face_height_mm is not None else faceHeightMm
        object.__setattr__(
            self,
            "face_height_mm",
            float(resolved_fh) if resolved_fh is not None else None,
        )
        object.__setattr__(
            self,
            "fitting_type",
            fitting_type if fitting_type is not None else fittingType,
        )
        object.__setattr__(
            self,
            "auto_placed_room_id",
            auto_placed_room_id
            if auto_placed_room_id is not None
            else autoPlacedRoomId,
        )
        object.__setattr__(
            self,
            "tag_no",
            tag_no if tag_no is not None else tagNo,
        )

    @property
    def position(self) -> Point2D:
        return Point2D(dx=self.x, dy=self.y)

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    @property
    def floorIndex(self) -> int:
        return self.floor_index

    @property
    def mountHeight(self) -> Length | None:
        return self.mount_height

    @property
    def zOffsetM(self) -> float:
        return self.z_offset_m

    @property
    def customFixtureId(self) -> str | None:
        return self.custom_fixture_id

    @property
    def roofAreaM2(self) -> float | None:
        return self.roof_area_m2

    @property
    def tankCapacityLitres(self) -> float | None:
        return self.tank_capacity_litres

    @property
    def tankRefillHours(self) -> float | None:
        return self.tank_refill_hours

    @property
    def tankCapacityAuto(self) -> bool:
        return self.tank_capacity_auto

    @property
    def electricalLoadW(self) -> float | None:
        return self.electrical_load_w

    @property
    def faceWidthMm(self) -> float | None:
        return self.face_width_mm

    @property
    def faceHeightMm(self) -> float | None:
        return self.face_height_mm

    @property
    def fittingType(self) -> JunctionFitting | None:
        return self.fitting_type

    @property
    def autoPlacedRoomId(self) -> str | None:
        return self.auto_placed_room_id

    @property
    def tagNo(self) -> int | None:
        return self.tag_no

    def copy_with(
        self,
        *,
        sheet_id: str | None = None,
        sheetId: str | None = None,
        x: float | None = None,
        y: float | None = None,
        position: Point2D | None = None,
        floor_index: int | None = None,
        floorIndex: int | None = None,
        role: NodeRole | None = None,
        elevation: Length | None = None,
        clear_elevation: bool = False,
        clearElevation: bool = False,
        mount_height: Length | None = None,
        mountHeight: Length | None = None,
        clear_mount_height: bool = False,
        clearMountHeight: bool = False,
        z_offset_m: float | None = None,
        zOffsetM: float | None = None,
        fixture: PlumbingFixture | None = None,
        clear_fixture: bool = False,
        clearFixture: bool = False,
        airflow: FlowRate | None = None,
        clear_airflow: bool = False,
        clearAirflow: bool = False,
        custom_fixture_id: str | None = None,
        customFixtureId: str | None = None,
        clear_custom_fixture_id: bool = False,
        clearCustomFixtureId: bool = False,
        roof_area_m2: float | None = None,
        roofAreaM2: float | None = None,
        clear_roof_area_m2: bool = False,
        clearRoofAreaM2: bool = False,
        component: NodeComponent | None = None,
        clear_component: bool = False,
        clearComponent: bool = False,
        tank_capacity_litres: float | None = None,
        tankCapacityLitres: float | None = None,
        clear_tank_capacity: bool = False,
        clearTankCapacity: bool = False,
        tank_refill_hours: float | None = None,
        tankRefillHours: float | None = None,
        clear_tank_refill_hours: bool = False,
        clearTankRefillHours: bool = False,
        tank_capacity_auto: bool | None = None,
        tankCapacityAuto: bool | None = None,
        electrical_load_w: float | None = None,
        electricalLoadW: float | None = None,
        clear_electrical_load: bool = False,
        clearElectricalLoad: bool = False,
        face_width_mm: float | None = None,
        faceWidthMm: float | None = None,
        face_height_mm: float | None = None,
        faceHeightMm: float | None = None,
        clear_face: bool = False,
        clearFace: bool = False,
        fitting_type: JunctionFitting | None = None,
        fittingType: JunctionFitting | None = None,
        clear_junction_fitting: bool = False,
        clearJunctionFitting: bool = False,
        auto_placed_room_id: str | None = None,
        autoPlacedRoomId: str | None = None,
        clear_auto_placed_room_id: bool = False,
        clearAutoPlacedRoomId: bool = False,
        tag_no: int | None = None,
        tagNo: int | None = None,
        clear_tag_no: bool = False,
        clearTagNo: bool = False,
    ) -> NetNode:
        new_sheet = (
            sheet_id
            if sheet_id is not None
            else (sheetId if sheetId is not None else self.sheet_id)
        )
        new_x = (
            x
            if x is not None
            else (position.dx if position is not None else self.x)
        )
        new_y = (
            y
            if y is not None
            else (position.dy if position is not None else self.y)
        )
        new_floor = (
            floor_index
            if floor_index is not None
            else (floorIndex if floorIndex is not None else self.floor_index)
        )
        new_mount = mount_height if mount_height is not None else mountHeight
        new_z_offset = (
            z_offset_m
            if z_offset_m is not None
            else (zOffsetM if zOffsetM is not None else self.z_offset_m)
        )
        new_cfid = (
            custom_fixture_id if custom_fixture_id is not None else customFixtureId
        )
        new_roof = roof_area_m2 if roof_area_m2 is not None else roofAreaM2
        new_cap = (
            tank_capacity_litres
            if tank_capacity_litres is not None
            else tankCapacityLitres
        )
        new_refill = (
            tank_refill_hours if tank_refill_hours is not None else tankRefillHours
        )
        new_cap_auto = (
            tank_capacity_auto
            if tank_capacity_auto is not None
            else (
                tankCapacityAuto
                if tankCapacityAuto is not None
                else self.tank_capacity_auto
            )
        )
        new_elec = (
            electrical_load_w if electrical_load_w is not None else electricalLoadW
        )
        new_fw = face_width_mm if face_width_mm is not None else faceWidthMm
        new_fh = face_height_mm if face_height_mm is not None else faceHeightMm
        new_fit = fitting_type if fitting_type is not None else fittingType
        new_room = (
            auto_placed_room_id
            if auto_placed_room_id is not None
            else autoPlacedRoomId
        )
        new_tag = tag_no if tag_no is not None else tagNo

        return NetNode(
            id=self.id,
            sheet_id=new_sheet,
            x=new_x,
            y=new_y,
            floor_index=new_floor,
            role=role if role is not None else self.role,
            elevation=(
                None
                if (clear_elevation or clearElevation)
                else (elevation if elevation is not None else self.elevation)
            ),
            mount_height=(
                None
                if (clear_mount_height or clearMountHeight)
                else (new_mount if new_mount is not None else self.mount_height)
            ),
            z_offset_m=new_z_offset,
            fixture=(
                None
                if (clear_fixture or clearFixture)
                else (fixture if fixture is not None else self.fixture)
            ),
            airflow=(
                None
                if (clear_airflow or clearAirflow)
                else (airflow if airflow is not None else self.airflow)
            ),
            custom_fixture_id=(
                None
                if (clear_custom_fixture_id or clearCustomFixtureId)
                else (new_cfid if new_cfid is not None else self.custom_fixture_id)
            ),
            roof_area_m2=(
                None
                if (clear_roof_area_m2 or clearRoofAreaM2)
                else (new_roof if new_roof is not None else self.roof_area_m2)
            ),
            component=(
                None
                if (clear_component or clearComponent)
                else (component if component is not None else self.component)
            ),
            tank_capacity_litres=(
                None
                if (clear_tank_capacity or clearTankCapacity)
                else (new_cap if new_cap is not None else self.tank_capacity_litres)
            ),
            tank_refill_hours=(
                None
                if (clear_tank_refill_hours or clearTankRefillHours)
                else (new_refill if new_refill is not None else self.tank_refill_hours)
            ),
            tank_capacity_auto=new_cap_auto,
            electrical_load_w=(
                None
                if (clear_electrical_load or clearElectricalLoad)
                else (new_elec if new_elec is not None else self.electrical_load_w)
            ),
            face_width_mm=(
                None
                if (clear_face or clearFace)
                else (new_fw if new_fw is not None else self.face_width_mm)
            ),
            face_height_mm=(
                None
                if (clear_face or clearFace)
                else (new_fh if new_fh is not None else self.face_height_mm)
            ),
            fitting_type=(
                None
                if (clear_junction_fitting or clearJunctionFitting)
                else (new_fit if new_fit is not None else self.fitting_type)
            ),
            auto_placed_room_id=(
                None
                if (clear_auto_placed_room_id or clearAutoPlacedRoomId)
                else (new_room if new_room is not None else self.auto_placed_room_id)
            ),
            tag_no=(
                None
                if (clear_tag_no or clearTagNo)
                else (new_tag if new_tag is not None else self.tag_no)
            ),
        )

    copyWith = copy_with


def _cmp_int_or_str(a: int | str, b: int | str) -> int:
    return -1 if a < b else (1 if a > b else 0)  # type: ignore[operator]


def natural_id_compare(a: str, b: str) -> int:
    """Natural string order: runs of ASCII digits compare by numeric value, then length."""

    def is_digit(c: int) -> bool:
        return 0x30 <= c <= 0x39

    i = 0
    j = 0
    la = len(a)
    lb = len(b)
    while i < la and j < lb:
        ca = ord(a[i])
        cb = ord(b[j])
        if is_digit(ca) and is_digit(cb):
            si = i
            sj = j
            while i < la and is_digit(ord(a[i])):
                i += 1
            while j < lb and is_digit(ord(b[j])):
                j += 1
            da = a[si:i].lstrip("0") or "0"
            db = b[sj:j].lstrip("0") or "0"
            if len(da) != len(db):
                return _cmp_int_or_str(len(da), len(db))
            c = _cmp_int_or_str(da, db)
            if c != 0:
                return c
            l_cmp = _cmp_int_or_str(i - si, j - sj)
            if l_cmp != 0:
                return l_cmp
            continue
        if ca != cb:
            return _cmp_int_or_str(ca, cb)
        i += 1
        j += 1
    return _cmp_int_or_str(la - i, lb - j)


naturalIdCompare = natural_id_compare


def draw_order_compare(a: NetNode, b: NetNode) -> int:
    """Round 61 — persisted monotonic tagNo first (both set), then naturalIdCompare."""
    ta = a.tag_no
    tb = b.tag_no
    if ta is not None and tb is not None and ta != tb:
        return _cmp_int_or_str(ta, tb)
    n = natural_id_compare(a.id, b.id)
    if n != 0:
        return n
    return _cmp_int_or_str(a.id, b.id)


drawOrderCompare = draw_order_compare


def node_carries_content(n: NetNode) -> bool:
    """Round 45 (mech-convergence-1) — true when [n] carries design content."""
    return (
        n.component is not None
        or n.role != NodeRole.main
        or n.fixture is not None
        or n.custom_fixture_id is not None
        or n.airflow is not None
        or n.tank_capacity_litres is not None
        or n.tank_refill_hours is not None
        or n.roof_area_m2 is not None
        or n.electrical_load_w is not None
        or n.face_width_mm is not None
        or n.face_height_mm is not None
        or n.elevation is not None
        or n.mount_height is not None
        or n.z_offset_m != 0.0
    )


nodeCarriesContent = node_carries_content


kHoseOutletHeightM: float = 1.2
K_HOSE_OUTLET_HEIGHT_M: float = kHoseOutletHeightM

kWaterMeterHeightM: float = 0.5
K_WATER_METER_HEIGHT_M: float = kWaterMeterHeightM


def _default_mounting(mounting: MountingHeights | None) -> MountingHeights:
    if mounting is not None:
        return mounting
    from ..geometry.building import MountingHeights

    return MountingHeights()


def _with_z_offset(base: Length, z_offset_m: float) -> Length:
    if z_offset_m == 0.0:
        return base
    return Length(base.meters + z_offset_m)


def _base_node_elevation(
    node: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights,
) -> Length:
    explicit = node.elevation
    if explicit is not None:
        return explicit
    mount = node.mount_height
    if mount is not None:
        return Length(building.elevationOf(node.floor_index).meters + mount.meters)

    comp = node.component
    if comp in (NodeComponent.floorDrain, NodeComponent.cleanout):
        return building.elevationOf(node.floor_index)
    if comp == NodeComponent.roofDrain:
        top = building.levelCount - 1
        if building.levelCount > 0 and node.floor_index < top:
            return building.elevationOf(node.floor_index)
        return building.roofElevation
    if comp in (NodeComponent.hydrantBox, NodeComponent.hoseReel):
        return Length(
            building.elevationOf(node.floor_index).meters + kHoseOutletHeightM
        )
    if comp == NodeComponent.sprinklerHead:
        return building.ceilingElevationOf(node.floor_index, mounting)
    if comp == NodeComponent.waterMeter:
        return Length(
            building.elevationOf(node.floor_index).meters + kWaterMeterHeightM
        )

    if node.role == NodeRole.main:
        return building.ceilingElevationOf(node.floor_index, mounting)
    if node.role == NodeRole.fixture:
        return building.fixtureElevationOf(node.floor_index, mounting)

    # NodeRole.plant
    if comp in (
        NodeComponent.pump,
        NodeComponent.groundTank,
        NodeComponent.boosterSet,
        NodeComponent.ahu,
        NodeComponent.supplyFan,
        NodeComponent.exhaustFan,
    ):
        return building.elevationOf(node.floor_index)
    if comp in (
        NodeComponent.fcu,
        NodeComponent.acCassette,
        NodeComponent.acSplitWall,
        NodeComponent.acDucted,
        NodeComponent.waterHeater,
    ):
        return building.ceilingElevationOf(node.floor_index, mounting)
    if comp is None or comp == NodeComponent.roofTank:
        top = building.levelCount - 1
        if building.levelCount > 0 and node.floor_index < top:
            return building.elevationOf(node.floor_index)
        return building.roofElevation
    return building.roofElevation


def node_elevation(
    node: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> Length:
    """True elevation of [node] (§10), plus optional 3D `node.z_offset_m`."""
    m = _default_mounting(mounting)
    base = _base_node_elevation(node, building, m)
    return _with_z_offset(base, node.z_offset_m)


nodeElevation = node_elevation


def gravity_riser_end_elevation(
    node: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    service: ServiceType | None = None,
    net: Network | None = None,
) -> Length:
    """Round 21 / 22 / M1 — elevation a GRAVITY riser reads at [node]."""
    m = _default_mounting(mounting)
    bare_junction = (
        node.elevation is None
        and node.mount_height is None
        and node.component is None
        and node.role == NodeRole.main
        and building.levelCount > 0
    )
    if not bare_junction:
        return node_elevation(node, building, m)
    f = max(0, min(node.floor_index, building.levelCount - 1))
    if (
        service == ServiceType.vent
        and building.levelCount > 1
        and f == building.levelCount - 1
        and not (
            net is not None
            and any(e.service == ServiceType.drainage for e in net.edges_at(node.id))
        )
    ):
        return _with_z_offset(building.roofElevation, node.z_offset_m)
    if f == 0:
        return _with_z_offset(building.elevationOf(0), node.z_offset_m)
    return _with_z_offset(building.ceilingElevationOf(f - 1, m), node.z_offset_m)


gravityRiserEndElevation = gravity_riser_end_elevation


def riser_end_elevation(
    edge: NetEdge,
    node: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    net: Network | None = None,
) -> Length:
    """The elevation a RISER [edge] reads at its end [node]."""
    m = _default_mounting(mounting)
    if edge.service.regime == FlowRegime.gravity:
        return gravity_riser_end_elevation(node, building, m, edge.service, net)
    return run_connection_elevation(node, building, m)


riserEndElevation = riser_end_elevation


def displayed_node_elevation(
    net: Network,
    node: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> Length:
    """The elevation a node is SHOWN at (inspector readout, hover FFL chip)."""
    m = _default_mounting(mounting)
    pressurized: NetEdge | None = None
    for e in net.edges:
        if e.kind != EdgeKind.riser or (e.from_id != node.id and e.to_id != node.id):
            continue
        if e.service.regime == FlowRegime.gravity:
            return riser_end_elevation(e, node, building, m, net)
        if pressurized is None:
            pressurized = e
    if pressurized is not None:
        return riser_end_elevation(pressurized, node, building, m, net)
    return node_elevation(node, building, m)


displayedNodeElevation = displayed_node_elevation


def riser_elevation_delta(
    edge: NetEdge,
    a: NetNode,
    b: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
    net: Network | None = None,
) -> Length:
    """The vertical length of a riser [edge] between its ends [a] and [b]."""
    m = _default_mounting(mounting)
    return Length(
        abs(
            riser_end_elevation(edge, b, building, m, net).meters
            - riser_end_elevation(edge, a, building, m, net).meters
        )
    )


riserElevationDelta = riser_elevation_delta


@dataclass(frozen=True, init=False)
class NetEdge:
    """A pipe/duct/riser segment between two nodes, carrying one [service]."""

    id: str
    from_id: str
    to_id: str
    service: ServiceType
    kind: EdgeKind = EdgeKind.run
    pipe_product: PipeProduct | None = None
    duct_product: DuctProduct | None = None
    size_override: Diameter | None = None

    def __init__(
        self,
        id: str,
        from_id: str | None = None,
        to_id: str | None = None,
        service: ServiceType | None = None,
        kind: EdgeKind = EdgeKind.run,
        pipe_product: PipeProduct | None = None,
        duct_product: DuctProduct | None = None,
        size_override: Diameter | None = None,
        *,
        fromId: str | None = None,
        toId: str | None = None,
        pipeProduct: PipeProduct | None = None,
        ductProduct: DuctProduct | None = None,
        sizeOverride: Diameter | None = None,
    ) -> None:
        rf = from_id if from_id is not None else fromId
        rt = to_id if to_id is not None else toId
        if rf is None or rt is None:
            raise TypeError("NetEdge requires 'from_id'/'fromId' and 'to_id'/'toId'")
        if service is None:
            raise TypeError("NetEdge requires 'service'")

        object.__setattr__(self, "id", id)
        object.__setattr__(self, "from_id", rf)
        object.__setattr__(self, "to_id", rt)
        object.__setattr__(self, "service", service)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(
            self,
            "pipe_product",
            pipe_product if pipe_product is not None else pipeProduct,
        )
        object.__setattr__(
            self,
            "duct_product",
            duct_product if duct_product is not None else ductProduct,
        )
        object.__setattr__(
            self,
            "size_override",
            size_override if size_override is not None else sizeOverride,
        )

    @property
    def fromId(self) -> str:
        return self.from_id

    @property
    def toId(self) -> str:
        return self.to_id

    @property
    def pipeProduct(self) -> PipeProduct | None:
        return self.pipe_product

    @property
    def ductProduct(self) -> DuctProduct | None:
        return self.duct_product

    @property
    def sizeOverride(self) -> Diameter | None:
        return self.size_override

    def copy_with(
        self,
        *,
        from_id: str | None = None,
        fromId: str | None = None,
        to_id: str | None = None,
        toId: str | None = None,
        service: ServiceType | None = None,
        kind: EdgeKind | None = None,
        pipe_product: PipeProduct | None = None,
        pipeProduct: PipeProduct | None = None,
        clear_pipe_product: bool = False,
        clearPipeProduct: bool = False,
        duct_product: DuctProduct | None = None,
        ductProduct: DuctProduct | None = None,
        clear_duct_product: bool = False,
        clearDuctProduct: bool = False,
        size_override: Diameter | None = None,
        sizeOverride: Diameter | None = None,
        clear_size_override: bool = False,
        clearSizeOverride: bool = False,
    ) -> NetEdge:
        rf = (
            from_id
            if from_id is not None
            else (fromId if fromId is not None else self.from_id)
        )
        rt = (
            to_id
            if to_id is not None
            else (toId if toId is not None else self.to_id)
        )
        rp = pipe_product if pipe_product is not None else pipeProduct
        rd = duct_product if duct_product is not None else ductProduct
        rs = size_override if size_override is not None else sizeOverride
        return NetEdge(
            id=self.id,
            from_id=rf,
            to_id=rt,
            service=service if service is not None else self.service,
            kind=kind if kind is not None else self.kind,
            pipe_product=(
                None
                if (clear_pipe_product or clearPipeProduct)
                else (rp if rp is not None else self.pipe_product)
            ),
            duct_product=(
                None
                if (clear_duct_product or clearDuctProduct)
                else (rd if rd is not None else self.duct_product)
            ),
            size_override=(
                None
                if (clear_size_override or clearSizeOverride)
                else (rs if rs is not None else self.size_override)
            ),
        )

    copyWith = copy_with


class Network:
    """The drawn network — the single graph that sizing and pressure solves consume."""

    def __init__(
        self,
        nodes: Sequence[NetNode] = (),
        edges: Sequence[NetEdge] = (),
    ) -> None:
        self.nodes: list[NetNode] = list(nodes)
        self.edges: list[NetEdge] = list(edges)
        self._node_cache: tuple[int, dict[str, NetNode]] | None = None
        self._edge_cache: tuple[int, dict[str, NetEdge]] | None = None
        self._incidence_cache: tuple[int, dict[str, list[NetEdge]]] | None = None

    def node_by_id(self, node_id: str) -> NetNode | None:
        cache = self._node_cache
        if cache is None or cache[0] != len(self.nodes):
            m: dict[str, NetNode] = {}
            for n in self.nodes:
                if n.id not in m:
                    m[n.id] = n
            self._node_cache = cache = (len(self.nodes), m)
        return cache[1].get(node_id)

    nodeById = node_by_id

    def edge_by_id(self, edge_id: str) -> NetEdge | None:
        cache = self._edge_cache
        if cache is None or cache[0] != len(self.edges):
            m: dict[str, NetEdge] = {}
            for e in self.edges:
                if e.id not in m:
                    m[e.id] = e
            self._edge_cache = cache = (len(self.edges), m)
        return cache[1].get(edge_id)

    edgeById = edge_by_id

    def edges_at(self, node_id: str) -> Iterable[NetEdge]:
        """The edges touching [node_id], in edge-list order (a self-loop once)."""
        cache = self._incidence_cache
        if cache is None or cache[0] != len(self.edges):
            m: dict[str, list[NetEdge]] = {}
            for e in self.edges:
                m.setdefault(e.from_id, []).append(e)
                if e.to_id != e.from_id:
                    m.setdefault(e.to_id, []).append(e)
            self._incidence_cache = cache = (len(self.edges), m)
        return cache[1].get(node_id, ())

    edgesAt = edges_at

    def copy_with(
        self,
        *,
        nodes: Sequence[NetNode] | None = None,
        edges: Sequence[NetEdge] | None = None,
    ) -> Network:
        return Network(
            nodes=nodes if nodes is not None else self.nodes,
            edges=edges if edges is not None else self.edges,
        )

    copyWith = copy_with

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Network):
            return NotImplemented
        return self.nodes == other.nodes and self.edges == other.edges

    def __repr__(self) -> str:
        return f"Network(nodes={len(self.nodes)}, edges={len(self.edges)})"


def run_pixel_length(edge: NetEdge, net: Network) -> float:
    """Pixel span of a run between its endpoints (0 for a riser or broken edge)."""
    if edge.kind == EdgeKind.riser:
        return 0.0
    a = net.node_by_id(edge.from_id)
    b = net.node_by_id(edge.to_id)
    if a is None or b is None:
        return 0.0
    dx = b.x - a.x
    dy = b.y - a.y
    return math.sqrt(dx * dx + dy * dy)


runPixelLength = run_pixel_length


def run_connection_elevation(
    node: NetNode,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> Length:
    """The elevation a RUN connects to [node] at."""
    m = _default_mounting(mounting)
    if node.elevation is None and node.mount_height is None:
        if node.component in (
            NodeComponent.supplyDiffuser,
            NodeComponent.linearDiffuser,
            NodeComponent.returnGrille,
            NodeComponent.exhaustGrille,
            NodeComponent.sprinklerHead,
        ):
            return _with_z_offset(
                building.ceilingElevationOf(node.floor_index, m),
                node.z_offset_m,
            )
        if node.component in (
            NodeComponent.ahu,
            NodeComponent.supplyFan,
            NodeComponent.exhaustFan,
        ):
            surface = _base_node_elevation(node, building, m).meters
            ceiling = building.ceilingElevationOf(node.floor_index, m).meters
            return _with_z_offset(
                Length(min(surface + m.airUnitConnection.meters, ceiling)),
                node.z_offset_m,
            )
    return node_elevation(node, building, m)


runConnectionElevation = run_connection_elevation


def run_vertical_leg(
    edge: NetEdge,
    net: Network,
    *,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> Length:
    """The VERTICAL leg of a RUN (m)."""
    if edge.kind == EdgeKind.riser:
        return Length(0.0)
    a = net.node_by_id(edge.from_id)
    b = net.node_by_id(edge.to_id)
    if a is None or b is None:
        return Length(0.0)
    m = _default_mounting(mounting)
    if edge.service.regime == FlowRegime.gravity:
        # Round 30 — roof drain leader run to a bare rainwater junction.
        if edge.service != ServiceType.rainwater:
            return Length(0.0)
        drain: NetNode | None = None
        junction: NetNode | None = None
        for x_node, y_node in ((a, b), (b, a)):
            if (
                x_node.component == NodeComponent.roofDrain
                and x_node.elevation is None
                and x_node.mount_height is None
                and y_node.component is None
                and y_node.role == NodeRole.main
                and y_node.elevation is None
                and y_node.mount_height is None
            ):
                drain = x_node
                junction = y_node
        if drain is None or junction is None:
            return Length(0.0)
        dz = abs(
            node_elevation(drain, building, m).meters
            - gravity_riser_end_elevation(
                junction, building, m, ServiceType.rainwater
            ).meters
        )
        return Length(0.0 if dz < 1e-6 else dz)

    dz = abs(
        run_connection_elevation(b, building, m).meters
        - run_connection_elevation(a, building, m).meters
    )
    return Length(0.0 if dz < 1e-6 else dz)


runVerticalLeg = run_vertical_leg


def edge_length(
    edge: NetEdge,
    net: Network,
    *,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> Length:
    """Real length of [edge] from the §10 sources of truth."""
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    if cals is None:
        raise TypeError(
            "edge_length requires 'calibration_by_sheet' (or 'calibrationBySheet')"
        )
    a = net.node_by_id(edge.from_id)
    b = net.node_by_id(edge.to_id)
    if a is None or b is None:
        return Length(0.0)
    m = _default_mounting(mounting)
    if edge.kind == EdgeKind.riser:
        return riser_elevation_delta(edge, a, b, building, m, net)
    cal = cals.get(a.sheet_id)
    if cal is None:
        return Length(0.0)
    horizontal = cal.lengthForPixels(run_pixel_length(edge, net)).meters
    vertical = run_vertical_leg(edge, net, building=building, mounting=m).meters
    return Length(horizontal + vertical)


edgeLength = edge_length


def edge_blocks_export_as_zero_length(
    edge: NetEdge,
    net: Network,
    *,
    calibration_by_sheet: Mapping[str, ScaleCalibration] | None = None,
    calibrationBySheet: Mapping[str, ScaleCalibration] | None = None,
    building: BuildingLevels,
    mounting: MountingHeights | None = None,
) -> bool:
    """Drawing-review D7 — does [edge] count against the export ZERO-LENGTH guard?"""
    cals = (
        calibration_by_sheet
        if calibration_by_sheet is not None
        else calibrationBySheet
    )
    if cals is None:
        raise TypeError(
            "edge_blocks_export_as_zero_length requires 'calibration_by_sheet' (or 'calibrationBySheet')"
        )
    m = _default_mounting(mounting)
    length = edge_length(
        edge,
        net,
        calibration_by_sheet=cals,
        building=building,
        mounting=m,
    )
    if length.meters > 0:
        return False
    if edge.kind == EdgeKind.riser:
        return True
    a = net.node_by_id(edge.from_id)
    b = net.node_by_id(edge.to_id)
    if a is None or b is None:
        return False
    calibrated = cals.get(a.sheet_id) is not None and cals.get(b.sheet_id) is not None
    return not (calibrated and run_pixel_length(edge, net) == 0.0)


edgeBlocksExportAsZeroLength = edge_blocks_export_as_zero_length
