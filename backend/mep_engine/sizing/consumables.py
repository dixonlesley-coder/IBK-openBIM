"""Jointing-consumables estimate — PVC solvent cement, duct sealant, and PTFE thread-seal tape.

Ported verbatim from packages/mechx_engine/lib/sizing/consumables.dart.
"""
from __future__ import annotations

from collections.abc import Mapping
import math

from ..network.network import ServiceType
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases
from .bom import FittingType


class PipeJoinMethod(DartStrEnum):
    """How a pipe service's joints are made — driving the consumable (if any)."""

    solventWeld = "solventWeld"
    heatFusion = "heatFusion"
    threaded = "threaded"
    other = "other"


@dual_kwargs
def join_method_for_service(service: ServiceType) -> PipeJoinMethod:
    """Default jointing method for a pipe service."""
    svc = ServiceType(service)
    if svc in (
        ServiceType.drainage,
        ServiceType.vent,
        ServiceType.rainwater,
    ):
        return PipeJoinMethod.solventWeld
    if svc in (ServiceType.coldWater, ServiceType.hotWater):
        return PipeJoinMethod.heatFusion
    if svc in (ServiceType.fireSprinkler, ServiceType.fireHydrant):
        return PipeJoinMethod.threaded
    return PipeJoinMethod.other


@dual_kwargs
def join_method_for_material(code: str) -> PipeJoinMethod | None:
    """Jointing method implied by a pipe MATERIAL code (bom_material_for code)."""
    if code == "PVC":
        return PipeJoinMethod.solventWeld
    if code in ("PPR", "HDPE"):
        return PipeJoinMethod.heatFusion
    if code in ("BS", "GI"):
        return PipeJoinMethod.threaded
    if code == "CI":
        return PipeJoinMethod.other
    return None


@dual_kwargs
def join_method_for(service: ServiceType, material: str) -> PipeJoinMethod:
    """Jointing method for a pipe of service in material (material override or service default)."""
    by_mat = join_method_for_material(material)
    return by_mat if by_mat is not None else join_method_for_service(service)


@dual_kwargs
def fitting_sockets(type: FittingType) -> int:  # noqa: A002
    """Glued/threaded sockets a fitting presents (each is one made joint)."""
    ft = FittingType(type)
    if ft == FittingType.elbow:
        return 2
    if ft == FittingType.tee:
        return 3
    if ft == FittingType.cross:
        return 4
    if ft == FittingType.reducer:
        return 2
    raise ValueError(f"Unknown FittingType: {type!r}")


# ── Coverage figures (VERIFY — representative trade values) ─────────────────


@dual_kwargs
def pvc_cement_ml_per_joint(dn_mm: int) -> float:
    """PVC solvent cement used per solvent-weld joint (ml), scaling with nominal bore."""
    return max(2.0, 0.06 * dn_mm)


# One tin/can of PVC solvent cement (ml) — the 1 kg ≈ 1 L tin. // VERIFY
PVC_CEMENT_CAN_ML: float = 1000.0
pvc_cement_can_ml: float = PVC_CEMENT_CAN_ML

# Duct joint sealant a 300 ml cartridge lays as a bead (m). // VERIFY
DUCT_SEALANT_METRES_PER_CARTRIDGE: float = 11.0
duct_sealant_metres_per_cartridge: float = DUCT_SEALANT_METRES_PER_CARTRIDGE

# Threaded joints one roll of thread-seal (PTFE) tape makes. // VERIFY
THREAD_JOINTS_PER_TAPE_ROLL: int = 30
thread_joints_per_tape_roll: int = THREAD_JOINTS_PER_TAPE_ROLL


@dual_dataclass
class ConsumablesEstimate:
    """Quantities to buy plus the joint counts behind them."""

    solvent_joints: int
    pvc_cement_ml: float
    pvc_cement_cans: int
    duct_seal_metres: float
    duct_sealant_cartridges: int
    threaded_joints: int
    thread_tape_rolls: int

    @property
    def is_empty(self) -> bool:
        return (
            self.pvc_cement_cans == 0
            and self.duct_sealant_cartridges == 0
            and self.thread_tape_rolls == 0
        )


@dual_kwargs
def estimate_consumables(
    solvent_joints_by_dn: Mapping[int, int],
    duct_seal_metres: float,
    threaded_joints: int,
) -> ConsumablesEstimate:
    """Estimate jointing consumables from made-joint counts (each rounds UP to whole units)."""
    ml = 0.0
    joints = 0
    for dn, n in solvent_joints_by_dn.items():
        if n <= 0:
            continue
        ml += n * pvc_cement_ml_per_joint(int(dn))
        joints += n

    return ConsumablesEstimate(
        solvent_joints=joints,
        pvc_cement_ml=ml,
        pvc_cement_cans=0 if ml <= 0.0 else math.ceil(ml / pvc_cement_can_ml),
        duct_seal_metres=float(duct_seal_metres),
        duct_sealant_cartridges=(
            0
            if duct_seal_metres <= 0.0
            else math.ceil(duct_seal_metres / duct_sealant_metres_per_cartridge)
        ),
        threaded_joints=int(threaded_joints),
        thread_tape_rolls=(
            0
            if threaded_joints <= 0
            else math.ceil(threaded_joints / thread_joints_per_tape_roll)
        ),
    )


compute_consumables = estimate_consumables

export_camel_aliases(globals())
