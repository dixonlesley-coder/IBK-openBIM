"""Cable-containment sizing (A8c, post-processing pass): per-circuit conduit fill
and the per-panel cable-tray width.

Ported from PanelMaker `engine/containment.ts` + `standards/containment.ts`. The
cable outer diameter is estimated from the conductor CSA and core count (a
circular-layup approximation), then the smallest standard conduit whose usable
bore satisfies the single-cable fill rule is chosen. Per panel, the outgoing
cables are laid side-by-side in one tray layer to pick a standard tray width.

This is a NEW pure function reading the already-computed ElectricalPanelResult.
These are first-pass take-off / routing estimates — verify against manufacturer
cable diameters and the installation layout.

Ported verbatim from packages/mechx_engine/lib/electrical/containment.dart.
"""
from __future__ import annotations

import math
from typing import Callable, NamedTuple

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..standards.puil import CableInstallMethod
from .load_kind import LoadKind
from .model import ElectricalCircuit, ElectricalPanel
from .panel_results import ElectricalCircuitResult, ElectricalPanelResult
from .sizing import _dart_round


class ContainmentRoute(_DartStrEnum):
    """Round 44 — the route a way's cable is ISSUED on (follows its sizing method)."""
    conduit = "conduit"
    tray = "tray"
    clipped = "clipped"


def effective_install_method(c: ElectricalCircuit, panel: ElectricalPanel) -> CableInstallMethod:
    """The installation method a way's conductor is SIZED on (Round 44)."""
    if c.laying == "ground":
        return CableInstallMethod.buried
    if c.laying == "air" and panel.install_method is CableInstallMethod.buried:
        return CableInstallMethod.conduit
    return panel.install_method


def route_for_install_method(method: CableInstallMethod) -> ContainmentRoute:
    """The route the sizing basis `method` implies."""
    if method is CableInstallMethod.tray or method is CableInstallMethod.air:
        return ContainmentRoute.tray
    if method is CableInstallMethod.wall:
        return ContainmentRoute.clipped
    return ContainmentRoute.conduit


# ---------------------------------------------------------------------------
# Local standards constants. Tier: notAnSniClause engineering estimates.
# ---------------------------------------------------------------------------

@dual_dataclass
class ConduitSize:
    """A standard rigid-conduit trade size and its usable internal bore (mm)."""
    nominal_mm: float
    internal_dia_mm: float


# VERIFY (notAnSniClause): representative metric rigid-conduit bores.
conduit_sizes: list[ConduitSize] = [
    ConduitSize(nominal_mm=16, internal_dia_mm=12.5),
    ConduitSize(nominal_mm=20, internal_dia_mm=16.9),
    ConduitSize(nominal_mm=25, internal_dia_mm=21.4),
    ConduitSize(nominal_mm=32, internal_dia_mm=27.8),
    ConduitSize(nominal_mm=40, internal_dia_mm=35.4),
    ConduitSize(nominal_mm=50, internal_dia_mm=44.3),
    ConduitSize(nominal_mm=63, internal_dia_mm=56.5),
]

# Single-cable conductor-fill limit (fraction of conduit bore).
# VERIFY (notAnSniClause): IEC 60364-5-52 / NEC Ch.9 Table 1 single-cable 53%.
conduit_fill_single: float = 0.53

# Standard cable-tray (ladder / perforated) widths (mm), ascending.
# VERIFY (notAnSniClause): representative tray widths.
cable_tray_widths_mm: list[float] = [50.0, 75.0, 100.0, 150.0, 200.0, 300.0, 450.0, 600.0]

# Spacing allowance for cables laid side-by-side in a single tray layer.
# VERIFY (notAnSniClause): engineering packing allowance.
tray_packing_factor: float = 1.1

# Circular cabling lay-up factors (overall-over-core diameter) for n cores.
# VERIFY (notAnSniClause): standard circular-layup multipliers (1..5 cores).
layup_factor: dict[int, float] = {1: 1.0, 2: 2.0, 3: 2.16, 4: 2.42, 5: 2.7}


def _circle_area_mm2(dia_mm: float) -> float:
    return (math.pi / 4) * dia_mm * dia_mm


def conduit_internal_area_mm2(c: ConduitSize) -> float:
    """Internal cross-sectional area of a conduit (mm²)."""
    return (math.pi / 4) * c.internal_dia_mm * c.internal_dia_mm


def _round(v: float, dp: int = 1) -> float:
    f = math.pow(10, dp)
    return _dart_round(v * f) / f


# ---------------------------------------------------------------------------
# Result types.
# ---------------------------------------------------------------------------

@dual_dataclass
class ConduitSpec:
    """Conduit sizing result for one cable."""
    cable_od_mm: float
    conduit_size_mm: float
    fill_pct: float
    route: ContainmentRoute = ContainmentRoute.conduit

    @property
    def issues_conduit(self) -> bool:
        """True when a conduit is actually ISSUED: conduit route and within fill limit."""
        return (
            self.route is ContainmentRoute.conduit
            and self.fill_pct <= conduit_fill_single * 100
        )


@dual_dataclass
class CableTraySpec:
    """Cable-tray sizing result for one panel's outgoing cables."""
    width_mm: float
    fill_pct: float
    cable_count: int


@dual_dataclass
class CircuitConduit:
    """One circuit's conduit entry inside a ContainmentResult (count = parallel runs)."""
    circuit_id: str
    name: str
    conduit: ConduitSpec
    count: int = 1


@dual_dataclass
class ContainmentResult:
    """Bundled per-panel containment: per-circuit conduit + the panel tray."""
    panel_id: str
    conduits: list[CircuitConduit]
    tray: CableTraySpec
    verify_items: tuple[str, ...]

    @property
    def total_conduit_count(self) -> int:
        """Total conduits to procure — Σ CircuitConduit.count."""
        return sum(c.count for c in self.conduits)


# ---------------------------------------------------------------------------
# Sizing functions.
# ---------------------------------------------------------------------------

def cable_outer_diameter_mm(csa_mm2: float, cores: int) -> float:
    """Estimated overall outer diameter (mm) of a PVC multi-core cable (rounded 1 dp)."""
    if csa_mm2 <= 0:
        return 0
    conductor_dia_mm = 2 * math.sqrt(csa_mm2 / math.pi)
    insulation_thk_mm = 0.7 + 0.05 * math.sqrt(csa_mm2)
    core_dia_mm = conductor_dia_mm + 2 * insulation_thk_mm
    n = max(1, min(5, int(cores)))
    layup = layup_factor.get(n, math.sqrt(n) + 1)
    sheath_thk_mm = 1.0 + 0.05 * core_dia_mm
    return _round(core_dia_mm * layup + 2 * sheath_thk_mm, 1)


def size_conduit(csa_mm2: float, cores: int) -> ConduitSpec:
    """Smallest standard conduit housing a single cable at ≤ conduit_fill_single fill."""
    cable_od_mm = cable_outer_diameter_mm(csa_mm2, cores)
    cable_area = _circle_area_mm2(cable_od_mm)
    for c in conduit_sizes:
        bore = conduit_internal_area_mm2(c)
        if cable_area <= bore * conduit_fill_single:
            return ConduitSpec(
                cable_od_mm=_round(cable_od_mm, 1),
                conduit_size_mm=c.nominal_mm,
                fill_pct=_round((cable_area / bore) * 100, 1),
            )
    largest = conduit_sizes[-1]
    return ConduitSpec(
        cable_od_mm=_round(cable_od_mm, 1),
        conduit_size_mm=largest.nominal_mm,
        fill_pct=_round((cable_area / conduit_internal_area_mm2(largest)) * 100, 1),
    )


class FieldCables(NamedTuple):
    """Dart record ({double csaMm2, int cores, int count})."""
    csa_mm2: float
    cores: int
    count: int

    @property
    def csaMm2(self) -> float:
        return self.csa_mm2


def field_cables_of(c: ElectricalCircuitResult) -> FieldCables:
    """Round 42 — the cables a way lays in the FIELD (board → load)."""
    leads = c.motor_leads
    if leads is not None:
        rpp = leads.runs_per_phase
        runs = rpp if (rpp if rpp is not None else 1) > 1 else 1
        return FieldCables(csa_mm2=leads.csa_mm2, cores=4, count=2 * runs)
    rpp = c.cable.runs_per_phase
    runs = rpp if (rpp if rpp is not None else 1) > 1 else 1
    return FieldCables(csa_mm2=c.cable.csa_mm2, cores=c.grounding.cores, count=runs)


def size_cable_tray(panel: ElectricalPanelResult) -> CableTraySpec:
    """Smallest standard tray holding the panel's outgoing cables in a single layer."""
    ods: list[float] = []
    for c in panel.circuits:
        if c.load_kind is LoadKind.spare:
            continue
        f = field_cables_of(c)
        od = cable_outer_diameter_mm(f.csa_mm2, f.cores)
        if od <= 0:
            continue
        for _ in range(f.count):
            ods.append(od)
    total = 0.0
    for d in ods:
        total = total + d
    required_width = total * tray_packing_factor
    for w in cable_tray_widths_mm:
        if required_width <= w:
            return CableTraySpec(
                width_mm=w,
                fill_pct=_round((required_width / w) * 100, 1),
                cable_count=len(ods),
            )
    widest = cable_tray_widths_mm[-1]
    return CableTraySpec(
        width_mm=widest,
        fill_pct=_round((required_width / widest) * 100, 1),
        cable_count=len(ods),
    )


@dual_kwargs
def containment_for(
    panel: ElectricalPanelResult,
    *,
    method_of: Callable[[str], CableInstallMethod | None] | None = None,
) -> ContainmentResult:
    """Containment take-off for a panel: a conduit per outgoing circuit CABLE plus the
    single tray that carries them all. method_of routes each way (Round 44)."""
    conduits: list[CircuitConduit] = []
    for c in panel.circuits:
        if c.cable.csa_mm2 <= 0:
            continue
        if c.load_kind is LoadKind.spare:
            continue
        f = field_cables_of(c)
        method = method_of(c.circuit_id) if method_of is not None else None
        route = ContainmentRoute.conduit if method is None else route_for_install_method(method)
        spec = size_conduit(f.csa_mm2, f.cores)
        conduits.append(
            CircuitConduit(
                circuit_id=c.circuit_id,
                name=c.name,
                conduit=spec
                if route is ContainmentRoute.conduit
                else ConduitSpec(
                    cable_od_mm=spec.cable_od_mm,
                    conduit_size_mm=spec.conduit_size_mm,
                    fill_pct=spec.fill_pct,
                    route=route,
                ),
                count=f.count,
            )
        )
    return ContainmentResult(
        panel_id=panel.panel_id,
        conduits=conduits,
        tray=size_cable_tray(panel),
        verify_items=(
            "Conduit bores + 53% single-cable fill — verify vs the conduit datasheet "
            "(IEC 60364-5-52 / NEC Ch.9 Table 1).",
            "Cable outer diameters are estimated from CSA + cores — verify vs the "
            "cable manufacturer data.",
            "Cable-tray widths + 1.1 packing — verify vs the tray system and the "
            "grouping derating.",
        ),
    )


export_camel_aliases(globals())
