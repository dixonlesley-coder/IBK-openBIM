"""Electrical protection / fault study (A8a) — pure post-processing pass.

Ported verbatim from packages/mechx_engine/lib/electrical/fault.dart.
"""
from __future__ import annotations

import math
from typing import Any

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from ..standards.profile import _DartStrEnum
from ..standards.puil import (
    BreakerClass,
    BreakerCurve,
    ConductorInsulation,
    ConductorMaterial,
    ElectricalStandardsProfile,
)
from ..units import ApparentPower, Current
from .earthing import EarthingSystem
from .load_kind import LoadKind
from .panel_results import (
    ElectricalCircuitResult,
    ElectricalPanelResult,
    ElectricalSystemResult,
    ElectricalWarning,
    SelectivityRefusal,
    WarningSeverity,
    k_selectivity_growth_max_rungs,
)
from .results import k_star_delta_internal_wiring_m
from .sizing import _dart_fixed, _dart_round, round_to
from .sources import k_alternator_subtransient_xd_pu
from .supply_design import (
    SupplyDesign,
    declared_service_transformer,
    determine_supply,
    pln_lv_service_ceiling_va,
    service_sections,
    transformer_impedance_pct,
)

# ───────────────────────────────────────────────────────────────────────────
# Local standards constants (all // VERIFY)
# ───────────────────────────────────────────────────────────────────────────

default_lv_utility_fault_ka: float = 16.0
service_fault_line_voltage_v: float = 400.0
representative_transformer_zpu: float = transformer_impedance_pct / 100.0
max_estimated_service_fault_ka: float = 50.0
small_service_capacity_ceiling_va: float = 16500.0
small_service_fault_ka: float = 6.0
lv_service_fault_ka: float = 10.0
u0_phase_voltage_v: float = 230.0
source_xr_ratio: float = 7.0
zs_voltage_factor: float = 0.95
zs_fault_temp_factor: float = 1.28


def conductor_beta_c(material: ConductorMaterial) -> float:
    return 228.0 if material == ConductorMaterial.aluminum else 234.5


def cold_conductor_resistance_factor(material: ConductorMaterial) -> float:
    beta = conductor_beta_c(material)
    return (beta + 20.0) / (beta + 70.0)


@dual_dataclass
class Impedance:
    """A series cable / source impedance (Ohm): R + jX."""
    r_ohm: float
    x_ohm: float

    @property
    def magnitude(self) -> float:
        return math.sqrt(self.r_ohm * self.r_ohm + self.x_ohm * self.x_ohm)

    def __add__(self, other: Impedance) -> Impedance:
        return Impedance(self.r_ohm + other.r_ohm, self.x_ohm + other.x_ohm)


def cold_max_fault_impedance(z70: Impedance, material: ConductorMaterial) -> Impedance:
    return Impedance(z70.r_ohm * cold_conductor_resistance_factor(material), z70.x_ohm)


selectivity_ratio: float = 1.6
total_selectivity_ratio: float = 2.5
motor_fault_contribution_multiple: float = 6.0
motor_fault_pulse_ms: float = 100.0

curve_trip_multiple: dict[BreakerCurve, float] = {
    BreakerCurve.b: 5.0,
    BreakerCurve.c: 10.0,
    BreakerCurve.d: 20.0,
}

k_mccb_magnetic_trip_multiple: float = 10.0

breaking_capacity_ka: dict[BreakerClass, list[float]] = {
    BreakerClass.mcb: [6.0, 10.0, 15.0, 25.0],
    BreakerClass.mccb: [16.0, 25.0, 36.0, 50.0, 70.0, 100.0, 150.0],
    BreakerClass.acb: [50.0, 65.0, 80.0, 100.0],
}

pe_adiabatic_k: dict[ConductorMaterial, dict[ConductorInsulation, float]] = {
    ConductorMaterial.copper: {
        ConductorInsulation.pvc: 115.0,
        ConductorInsulation.xlpe: 143.0,
    },
    ConductorMaterial.aluminum: {
        ConductorInsulation.pvc: 76.0,
        ConductorInsulation.xlpe: 94.0,
    },
}

fault_study_u0_verify_item: str = "phase voltage U0 (230 V) for Zs / ADS limits"

fault_study_verify_items: list[str] = [
    "default LV utility prospective fault level (16 kA)",
    fault_study_u0_verify_item,
    "source X/R ratio (7) for the earth-fault loop split",
    "ADS voltage factor (0.95) and fault-temperature factor (1.28)",
    "MCB curve trip multiples (B 5× / C 10× / D 20×) and the MCCB magnetic "
    "release (10×) the ADS check judges a non-MCB device at",
    "breaker breaking-capacity ladders (MCB 6–25 kA / MCCB 16–150 kA)",
    "selectivity discrimination ratios (partial 1.6× / total 2.5×) — a simplified "
    "time-current zone model, not manufacturer let-through / selectivity tables",
    "Ics vs Icu service/ultimate breaking-capacity check (IEC 60947-2)",
    "PE adiabatic-k table (IEC 60364-5-54 Table 54.3)",
]

fault_study_motor_verify_item: str = (
    "estimated motor fault contribution (~6× FLA sub-transient pulse, ~100 ms) "
    "folded into the prospective fault level"
)

# ───────────────────────────────────────────────────────────────────────────
# Service-size-derived prospective fault level
# ───────────────────────────────────────────────────────────────────────────

k_alternator_xd_pu: float = k_alternator_subtransient_xd_pu
inverter_fault_multiple: float = 1.5


@dual_kwargs
def on_site_source_fault_a(
    kind: Any,
    s_va: float,
    *,
    single_phase_u0: float | None = None,
) -> float:
    """Round 39 / Round 71 — prospective fault (A) at the terminals of an on-site primary source."""
    kind_s = str(getattr(kind, "value", kind))
    on_site_1ph = (
        single_phase_u0 is not None
        and single_phase_u0 > 0.0
        and kind_s != "pln"
    )
    rated_a = (
        s_va / single_phase_u0
        if on_site_1ph  # type: ignore[operator]
        else s_va / (math.sqrt(3.0) * service_fault_line_voltage_v)
    )
    if kind_s == "generator":
        return rated_a / k_alternator_xd_pu
    if kind_s == "solar":
        return rated_a * inverter_fault_multiple
    return rated_a / representative_transformer_zpu


service_fault_estimate_verify_items: list[str] = [
    f"representative transformer impedance ({_dart_fixed(transformer_impedance_pct, 0)} % p.u.) "
    "behind the service-size fault estimate — the nameplate Z% governs",
    "service-entrance prospective-fault rungs by declared connection capacity "
    "(up to 16.5 kVA: 6 kA / up to 197 kVA: 10 kA / above: the declared "
    "capacity's own transformer fault at the representative Z%, at least "
    "16 kA)",
    "service-size fault estimate review threshold (50 kA) and its 400 V LV "
    "reference voltage",
    f"generator / solar primary-supply fault estimate: alternator Xd'' "
    f"{_dart_fixed(k_alternator_xd_pu, 2)} p.u. / inverter "
    f"{_dart_fixed(inverter_fault_multiple, 1)} x rated current — the "
    "source datasheet governs",
]


def _round(v: float, dp: int) -> float:
    return round_to(v, dp)


def _ceil3(v: float) -> float:
    return float(math.ceil(v * 1000.0 - 1e-9)) / 1000.0


def _floor3(v: float) -> float:
    return float(math.floor(v * 1000.0 + 1e-9)) / 1000.0


def _fmt(v: float) -> str:
    vf = float(v)
    if math.isfinite(vf) and vf == float(_dart_round(vf)):
        return _dart_fixed(vf, 0)
    return str(vf)


@dual_kwargs
def estimated_service_fault_level_a(
    project: Any,
    *,
    demand: ApparentPower | None = None,
    supply: SupplyDesign | None = None,
    on_site_plant_va: float | None = None,
    single_phase_u0: float | None = None,
) -> Current | None:
    """Estimate prospective 3-phase symmetrical fault current at SERVICE ENTRANCE."""
    tx_ap = getattr(project, "transformer_kva", None)
    tx_va = tx_ap.volt_amperes if tx_ap is not None else None
    if tx_va is not None and tx_va > 0.0:
        isc_a = tx_va / (
            math.sqrt(3.0) * service_fault_line_voltage_v * representative_transformer_zpu
        )
        return Current(_round(isc_a, 1))

    sk = getattr(project, "supply_kind", "pln")
    sk_str = str(getattr(sk, "value", sk))
    cap_ap = getattr(project, "supply_capacity_va", None)
    cap_va = cap_ap.volt_amperes if cap_ap is not None else None

    if sk_str != "pln":
        if cap_va is not None and cap_va > 0.0:
            s_va: float | None = cap_va
        elif on_site_plant_va is not None and on_site_plant_va > 0.0:
            s_va = on_site_plant_va
        else:
            s_va = demand.volt_amperes if demand is not None else None
        if s_va is None or s_va <= 0.0:
            return None
        return Current(
            _round(on_site_source_fault_a(sk, s_va, single_phase_u0=single_phase_u0), 1)
        )

    if cap_va is not None and cap_va > 0.0:
        if cap_va <= small_service_capacity_ceiling_va:
            return Current.kiloamperes(small_service_fault_ka)
        if cap_va <= pln_lv_service_ceiling_va:
            return Current.kiloamperes(lv_service_fault_ka)
        declared_tx = declared_service_transformer(project)
        tx_kva = (
            cap_va
            if declared_tx is None
            else declared_tx.kva.volt_amperes
            * max(1, declared_tx.units // service_sections(project))
        )
        declared_a = tx_kva / (
            math.sqrt(3.0) * service_fault_line_voltage_v * representative_transformer_zpu
        )
        study_a = (
            None
            if demand is None
            else _study_transformer_fault_a(project, demand, supply)
        )
        return Current(
            _round(
                max(
                    max(declared_a, study_a if study_a is not None else 0.0),
                    default_lv_utility_fault_ka * 1000.0,
                ),
                1,
            )
        )

    if demand is not None:
        study_a = _study_transformer_fault_a(project, demand, supply)
        if study_a is not None:
            return Current(_round(study_a, 1))

    return None


def _study_transformer_fault_a(
    project: Any,
    demand: ApparentPower,
    studied: SupplyDesign | None = None,
) -> float | None:
    if demand.volt_amperes <= 0.0:
        return None
    sup = (
        studied
        if (studied is not None and not studied.declared)
        else determine_supply(
            demand,
            dual_transformer=bool(getattr(project, "dual_transformer", False)),
            sections=service_sections(project),
        )
    )
    kva = sup.transformer_kva
    if not sup.is_mv or kva is None or kva <= 0.0:
        return None
    per_section = sup.units // service_sections(project)
    va = kva * 1000.0 * max(1, per_section)
    z_pct = sup.impedance_pct if sup.impedance_pct is not None else transformer_impedance_pct
    return va / (math.sqrt(3.0) * service_fault_line_voltage_v * z_pct / 100.0)


def has_declared_service_size(project: Any) -> bool:
    """Round 25 — true when project DECLARES its service size."""
    tx = getattr(project, "transformer_kva", None)
    cap = getattr(project, "supply_capacity_va", None)
    return (tx is not None and tx.volt_amperes > 0.0) or (
        cap is not None and cap.volt_amperes > 0.0
    )


# ───────────────────────────────────────────────────────────────────────────
# Impedance helpers
# ───────────────────────────────────────────────────────────────────────────


def conductor_impedance(
    profile: ElectricalStandardsProfile,
    csa_mm2: float,
    length_m: float,
    material: ConductorMaterial,
) -> Impedance:
    if csa_mm2 <= 0.0 or length_m <= 0.0:
        return Impedance(0.0, 0.0)
    km = length_m / 1000.0
    return Impedance(
        profile.conductor_resistance_ohm_per_km(csa_mm2, material=material) * km,
        profile.conductor_reactance_ohm_per_km * km,
    )


def source_impedance_from_isc(isc_a: float, line_voltage_v: float) -> Impedance:
    if isc_a <= 0.0 or line_voltage_v <= 0.0:
        return Impedance(0.0, 0.0)
    z = line_voltage_v / (math.sqrt(3.0) * isc_a)
    r = z / math.sqrt(1.0 + source_xr_ratio * source_xr_ratio)
    return Impedance(r, source_xr_ratio * r)


def downstream_fault_a(
    line_voltage_v: float,
    total_z: Impedance,
    upstream_isc_a: float,
) -> float:
    z = total_z.magnitude
    if z <= 0.0:
        return upstream_isc_a
    isc = line_voltage_v / (math.sqrt(3.0) * z)
    return min(isc, upstream_isc_a)


def _panel_is_three_phase(panel: Any) -> bool:
    sys_v = getattr(panel, "system", None)
    return str(getattr(sys_v, "value", sys_v)) == "threePhase"


def fault_basis_line_voltage_v(panel: Any) -> float:
    return (
        panel.voltage.volts
        if _panel_is_three_phase(panel)
        else service_fault_line_voltage_v
    )


def sub_panel_bus_fault_a(
    panel: Any,
    phase_path_z: Impedance,
    neutral_path_z: Impedance,
    upstream_isc_a: float,
) -> float:
    if _panel_is_three_phase(panel):
        return downstream_fault_a(panel.voltage.volts, phase_path_z, upstream_isc_a)
    z = (phase_path_z + neutral_path_z).magnitude
    if z <= 0.0:
        return upstream_isc_a
    return min(panel.voltage.volts / z, upstream_isc_a)


def feeder_neutral_impedance(
    profile: ElectricalStandardsProfile,
    phase_csa_mm2: float,
    neutral_csa_mm2: float,
    length_m: float,
    material: ConductorMaterial,
    runs: int,
) -> Impedance:
    csa = neutral_csa_mm2 if neutral_csa_mm2 > 0.0 else phase_csa_mm2
    z = conductor_impedance(profile, csa, length_m, material)
    return Impedance(z.r_ohm / runs, z.x_ohm / runs)


service_capacity_fraction: dict[BreakerClass, float] = {
    BreakerClass.mcb: 1.0,
    BreakerClass.mccb: 0.75,
    BreakerClass.acb: 1.0,
}


def breaker_ka(
    rating_a: float,
    device_class: BreakerClass,
    prospective_ka: float,
) -> float:
    options = breaking_capacity_ka[BreakerClass(device_class)]
    floor_ka = (
        36.0
        if (BreakerClass(device_class) != BreakerClass.mcb and rating_a >= 400.0)
        else 0.0
    )
    pool = [k for k in options if k >= floor_ka]
    candidates = pool if pool else options
    for k in candidates:
        if k >= prospective_ka:
            return k
    return candidates[-1]


def specified_breaker_ka(
    rating_a: float,
    device_class: BreakerClass,
    prospective_ka: float,
) -> float:
    dc = BreakerClass(device_class)
    options = breaking_capacity_ka[dc]
    floor_ka = 36.0 if (dc != BreakerClass.mcb and rating_a >= 400.0) else 0.0
    pool = [k for k in options if k >= floor_ka]
    candidates = pool if pool else options
    ics = service_capacity_fraction.get(dc, 1.0)
    for k in candidates:
        if k + 1e-9 >= prospective_ka and k * ics + 1e-9 >= prospective_ka:
            return k
    return candidates[-1]


@dual_kwargs
def cascade_backup_available(
    *,
    way_class: BreakerClass,
    way_overridden: bool,
    bus_fault_ka: float,
    incomer_class: BreakerClass,
    incomer_ka: float,
) -> bool:
    """Round 44/45 — the ONE 'engine-kept MCB on back-up (cascade) protection' predicate."""
    return (
        BreakerClass(way_class) == BreakerClass.mcb
        and not way_overridden
        and bus_fault_ka > breaking_capacity_ka[BreakerClass.mcb][-1] + 1e-9
        and BreakerClass(incomer_class) == BreakerClass.mccb
        and incomer_ka + 1e-9 >= bus_fault_ka
    )


def non_selective(upstream_in_a: float, downstream_in_a: float) -> bool:
    if downstream_in_a <= 0.0:
        return False
    return upstream_in_a < selectivity_ratio * downstream_in_a


class SelectivityZone(_DartStrEnum):
    """Coarse selectivity classification by upstream/downstream rating band."""
    nonSelective = "nonSelective"
    partial = "partial"
    total = "total"

    @property
    def label(self) -> str:
        if self is SelectivityZone.nonSelective:
            return "non-selective"
        if self is SelectivityZone.partial:
            return "partial"
        return "total"


def classify_selectivity(upstream_in_a: float, downstream_in_a: float) -> SelectivityZone:
    if downstream_in_a <= 0.0:
        return SelectivityZone.total
    ratio = upstream_in_a / downstream_in_a
    if ratio < selectivity_ratio:
        return SelectivityZone.nonSelective
    if ratio < total_selectivity_ratio:
        return SelectivityZone.partial
    return SelectivityZone.total


def estimated_motor_fault_a(motor_fla_a: float) -> float:
    if motor_fla_a <= 0.0:
        return 0.0
    return motor_fault_contribution_multiple * motor_fla_a


def system_motor_fault_contribution_a(sys: ElectricalSystemResult) -> float:
    total = 0.0
    for panel in sys.panels.values():
        for c in panel.circuits:
            if c.load_kind in (LoadKind.motor, LoadKind.pump, LoadKind.hvac):
                total += estimated_motor_fault_a(c.design_current.amperes)
    return total


# ───────────────────────────────────────────────────────────────────────────
# Result records
# ───────────────────────────────────────────────────────────────────────────


@dual_dataclass
class PanelFaultResult:
    """Per-panel fault result."""
    panel_id: str
    prospective_fault_ka: float
    incomer_adequate: bool
    incomer_ka: float

    @property
    def prospectiveFaultkA(self) -> float:
        return self.prospective_fault_ka


@dual_dataclass
class CircuitFaultResult:
    """Per-circuit fault result."""
    circuit_id: str
    panel_id: str
    fault_ka: float
    breaker_adequate: bool
    breaker_ka: float
    zs_ohm: float | None = None
    zs_max_ohm: float | None = None
    ads_ok: bool | None = None
    ads_by_rcd: bool = False
    disconnection_time_s: float | None = None

    @property
    def faultkA(self) -> float:
        return self.fault_ka


curve_trip_multiple_5s: dict[BreakerCurve, float] = {
    BreakerCurve.b: 5.0,
    BreakerCurve.c: 10.0,
    BreakerCurve.d: 10.0,
}

k_ads_04s_max_final_rating_a: float = 32.0


@dual_kwargs
def ads_disconnection_time_s(*, is_feeder: bool, rating_a: float) -> float:
    return 5.0 if (is_feeder or rating_a > k_ads_04s_max_final_rating_a + 1e-9) else 0.4


@dual_dataclass
class SelectivityResult:
    """One upstream->downstream breaker pair examined for current discrimination."""
    upstream_circuit_id: str
    downstream_panel_id: str
    upstream_rating_a: float
    downstream_rating_a: float
    non_selective: bool
    zone: SelectivityZone = SelectivityZone.total
    icu_adequate: bool = True
    ics_adequate: bool = True
    icw_adequate: bool = True


@dual_dataclass
class FaultStudyResult:
    """The whole-project fault study."""
    origin_fault_ka: float
    panels: dict[str, PanelFaultResult]
    circuits: dict[str, CircuitFaultResult]
    selectivity: list[SelectivityResult]
    warnings: list[ElectricalWarning]
    verify_items: list[str]

    @property
    def originFaultkA(self) -> float:
        return self.origin_fault_ka


# ───────────────────────────────────────────────────────────────────────────
# The study
# ───────────────────────────────────────────────────────────────────────────


def solved_run_length_m(
    result: ElectricalCircuitResult | None,
    model: Any | None,
) -> float:
    """The run length (m) a circuit's impedance must be computed on."""
    if result is not None and result.length_m > 0.0:
        return result.length_m
    if model is not None:
        ln = getattr(model, "length", None)
        if ln is not None:
            return float(ln.meters)
    return 0.0


def _circuit_by_id(
    panel: ElectricalPanelResult | None,
    cid: str,
) -> ElectricalCircuitResult | None:
    if panel is None:
        return None
    for c in panel.circuits:
        if c.circuit_id == cid:
            return c
    return None


def _model_circuit_by_id(panel_model: Any | None, cid: str) -> Any | None:
    if panel_model is None:
        return None
    for c in panel_model.circuits:
        if c.id == cid:
            return c
    return None


def _ics_shortfall(
    *,
    label: str,
    icu_ka: float,
    device_class: BreakerClass,
    fault_ka: float,
    panel_id: str | None,
    circuit_id: str | None = None,
) -> ElectricalWarning | None:
    ics_fraction = service_capacity_fraction.get(BreakerClass(device_class), 1.0)
    if icu_ka * ics_fraction + 1e-9 >= fault_ka:
        return None
    return ElectricalWarning(
        code="service-capacity-inadequate",
        severity=WarningSeverity.warning,
        message=(
            f"{label}: DEVICE rated service short-circuit breaking "
            f"capacity Ics (~{_fmt(_round(icu_ka * ics_fraction, 1))} kA, "
            f"{_dart_round(ics_fraction * 100)} % of Icu {_fmt(icu_ka)} kA, IEC "
            f"60947-2) is below the {_fmt(_round(fault_ka, 2))} kA "
            f"prospective fault at its bus — the breaker may survive one "
            f"clearance (Icu) but is not rated to remain in service afterwards; "
            f"specify a 100 % Ics device. (A device rating, not the PLN supply "
            f"connection capacity.)"
        ),
        panel_id=panel_id,
        circuit_id=circuit_id,
    )


@dual_kwargs
def fault_study(
    sys: ElectricalSystemResult,
    project: Any,
    profile: ElectricalStandardsProfile,
    *,
    origin_fault_level: Current = Current(16000.0),
    estimated_motor_fault_contribution_a: Current = Current(0.0),
    engine_floored_feeder_ids: set[str] | None = None,
) -> FaultStudyResult:
    """Compute the protection / fault study over an already-solved system."""
    floored_feeders = (
        engine_floored_feeder_ids
        if engine_floored_feeder_ids is not None
        else sys.feeder_floors_applied
    )
    capped_feeders = sys.feeder_floors_capped
    warnings: list[ElectricalWarning] = []
    ics_warned: set[str] = set()
    panel_results: dict[str, PanelFaultResult] = {}
    circuit_results: dict[str, CircuitFaultResult] = {}
    selectivity: list[SelectivityResult] = []

    base_isc_a = origin_fault_level.amperes if origin_fault_level.amperes > 0.0 else 0.0
    motor_a = (
        estimated_motor_fault_contribution_a.amperes
        if estimated_motor_fault_contribution_a.amperes > 0.0
        else 0.0
    )
    origin_isc_a = base_isc_a + motor_a if base_isc_a > 0.0 else base_isc_a

    model_by_id = {p.id: p for p in project.panels}

    feeder_to_panel: dict[str, str] = {}
    panel_feeder_circuit: dict[str, str] = {}
    panel_parent: dict[str, str] = {}
    for p in project.panels:
        for c in p.circuits:
            if c.feeds_panel_id is not None:
                feeder_to_panel[c.id] = c.feeds_panel_id
                panel_feeder_circuit[c.feeds_panel_id] = c.id
                panel_parent[c.feeds_panel_id] = p.id

    panel_fault_a: dict[str, float] = {}
    panel_source_z: dict[str, Impedance] = {}
    panel_neutral_z: dict[str, Impedance] = {}
    panel_source_z_hot: dict[str, Impedance] = {}
    panel_pe_z: dict[str, Impedance] = {}

    is_tn = sys.earthing.system in (EarthingSystem.tnS, EarthingSystem.tnCs)

    for panel_id in sys.order:
        panel_result = sys.panels.get(panel_id)
        panel_model = model_by_id.get(panel_id)
        if panel_result is None or panel_model is None:
            continue

        basis_v = fault_basis_line_voltage_v(panel_model)

        feeder_id = panel_feeder_circuit.get(panel_id)
        parent_id = panel_parent.get(panel_id)
        if feeder_id is None or parent_id is None:
            fault_a = origin_isc_a
            source_z = source_impedance_from_isc(origin_isc_a, basis_v)
            neutral_z = Impedance(0.0, 0.0)
            source_z_hot = source_z
            pe_return_z = Impedance(0.0, 0.0)
        else:
            upstream_isc_a = panel_fault_a.get(parent_id, origin_isc_a)
            upstream_source_z = panel_source_z.get(
                parent_id, source_impedance_from_isc(origin_isc_a, basis_v)
            )
            feeder_result = _circuit_by_id(sys.panels.get(parent_id), feeder_id)
            feeder_model = _model_circuit_by_id(model_by_id.get(parent_id), feeder_id)
            csa = feeder_result.cable.csa_mm2 if feeder_result is not None else 0.0
            runs_raw = feeder_result.cable.runs_per_phase if feeder_result is not None else None
            runs = runs_raw if (runs_raw is not None and runs_raw > 1) else 1
            length_m = solved_run_length_m(feeder_result, feeder_model)
            parent_model = model_by_id.get(parent_id)
            feeder_material = (
                parent_model.material if parent_model is not None else panel_model.material
            )
            single = conductor_impedance(profile, csa, length_m, feeder_material)
            feeder_z = Impedance(single.r_ohm / runs, single.x_ohm / runs)
            source_z = upstream_source_z + cold_max_fault_impedance(feeder_z, feeder_material)
            neutral_csa = (
                feeder_result.grounding.neutral_csa_mm2
                if feeder_result is not None
                else 0.0
            )
            neutral_z = panel_neutral_z.get(parent_id, Impedance(0.0, 0.0)) + cold_max_fault_impedance(
                feeder_neutral_impedance(
                    profile, csa, neutral_csa, length_m, feeder_material, runs
                ),
                feeder_material,
            )
            fault_a = sub_panel_bus_fault_a(
                panel_model, source_z, neutral_z, upstream_isc_a
            )
            source_z_hot = panel_source_z_hot.get(parent_id, upstream_source_z) + Impedance(
                feeder_z.r_ohm * zs_fault_temp_factor, feeder_z.x_ohm
            )
            pe_csa = (
                feeder_result.grounding.pe_csa_mm2 if feeder_result is not None else 0.0
            )
            pe0 = conductor_impedance(profile, pe_csa, length_m, feeder_material)
            pe_return_z = panel_pe_z.get(parent_id, Impedance(0.0, 0.0)) + Impedance(
                pe0.r_ohm * zs_fault_temp_factor / runs, pe0.x_ohm / runs
            )

        panel_fault_a[panel_id] = fault_a
        panel_source_z[panel_id] = source_z
        panel_neutral_z[panel_id] = neutral_z
        panel_source_z_hot[panel_id] = source_z_hot
        panel_pe_z[panel_id] = pe_return_z

        fault_ka_rounded = _round(fault_a / 1000.0, 2)

        # ── Incomer breaking-capacity adequacy ─────────────────────────────
        incomer = panel_result.incomer.breaker
        incomer_ka = specified_breaker_ka(
            incomer.rating_a.amperes,
            incomer.device_class,
            fault_a / 1000.0,
        )
        incomer_adequate = incomer_ka + 1e-9 >= fault_a / 1000.0
        panel_results[panel_id] = PanelFaultResult(
            panel_id=panel_id,
            prospective_fault_ka=fault_ka_rounded,
            incomer_adequate=incomer_adequate,
            incomer_ka=incomer_ka,
        )
        incomer_ics = (
            _ics_shortfall(
                label=f"{panel_result.name} incomer",
                icu_ka=incomer_ka,
                device_class=incomer.device_class,
                fault_ka=fault_a / 1000.0,
                panel_id=panel_id,
            )
            if incomer_adequate
            else None
        )
        if incomer_ics is not None:
            warnings.append(incomer_ics)
        if not incomer_adequate:
            warnings.append(
                ElectricalWarning(
                    code="breaking-capacity-inadequate",
                    severity=WarningSeverity.error,
                    message=(
                        f"{panel_result.name}: incomer breaking capacity "
                        f"{_fmt(incomer_ka)} kA is below the prospective fault "
                        f"{_fmt(fault_ka_rounded)} kA — specify a higher-Icu "
                        f"device or add a current-limiting upstream."
                    ),
                    panel_id=panel_id,
                )
            )

        # ── Per-circuit: kA adequacy + Zs/ADS (TN) ─────────────────────────
        for c in panel_result.circuits:
            c_model = _model_circuit_by_id(panel_model, c.circuit_id)
            ka = specified_breaker_ka(
                c.breaker.rating_a.amperes,
                c.breaker.device_class,
                fault_a / 1000.0,
            )
            adequate = ka + 1e-9 >= fault_a / 1000.0
            way_ics = (
                _ics_shortfall(
                    label=f"{panel_result.name} / {c.name}",
                    icu_ka=ka,
                    device_class=c.breaker.device_class,
                    fault_ka=fault_a / 1000.0,
                    panel_id=panel_id,
                    circuit_id=c.circuit_id,
                )
                if adequate
                else None
            )
            if way_ics is not None:
                warnings.append(way_ics)
                ics_warned.add(f"{panel_id}|{c.circuit_id}")

            cascade_kept = not adequate and cascade_backup_available(
                way_class=c.breaker.device_class,
                way_overridden=c.breaker.overridden,
                bus_fault_ka=fault_a / 1000.0,
                incomer_class=incomer.device_class,
                incomer_ka=incomer_ka,
            )
            kept_without_backup = (
                not adequate
                and not cascade_kept
                and c.breaker.device_class == BreakerClass.mcb
                and not c.breaker.overridden
                and fault_a / 1000.0 > breaking_capacity_ka[BreakerClass.mcb][-1] + 1e-9
            )
            if cascade_kept:
                warnings.append(
                    ElectricalWarning(
                        code="cascade-combination-unverified",
                        severity=WarningSeverity.warning,
                        message=(
                            f"{panel_result.name} / {c.name}: the "
                            f"{_fmt(c.breaker.rating_a.amperes)} A MCB "
                            f"({_fmt(ka)} kA) relies on back-up (cascade) "
                            f"protection by the {_fmt(incomer.rating_a.amperes)} A "
                            f"{incomer.device_class.code} incomer to reach the "
                            f"{_fmt(fault_ka_rounded)} kA prospective fault — "
                            f"confirm the combination in the manufacturer's "
                            f"cascade table (IEC 60898-1 Annex D / IEC 60947-2 Annex A)."
                        ),
                        panel_id=panel_id,
                        circuit_id=c.circuit_id,
                    )
                )
            elif not adequate:
                backup_tail = (
                    f" Back-up (cascade) protection needs a current-limiting "
                    f"MCCB upstream whose own breaking capacity covers the fault: "
                    f"the {_fmt(incomer.rating_a.amperes)} A "
                    f"{incomer.device_class.code} incomer"
                    f"{'' if incomer_adequate else ' (itself inadequate)'} cannot "
                    f"back it up; specify a higher-Icu device."
                    if kept_without_backup
                    else ""
                )
                warnings.append(
                    ElectricalWarning(
                        code="breaking-capacity-inadequate",
                        severity=WarningSeverity.error,
                        message=(
                            f"{panel_result.name} / {c.name}: breaker breaking "
                            f"capacity {_fmt(ka)} kA is below the prospective "
                            f"fault {_fmt(fault_ka_rounded)} kA.{backup_tail}"
                        ),
                        panel_id=panel_id,
                        circuit_id=c.circuit_id,
                    )
                )

            zs_ohm: float | None = None
            zs_max_ohm: float | None = None
            ads_ok: bool | None = None
            ads_by_rcd = False
            disconnection_time_s: float | None = None

            if is_tn:
                c_runs_raw = c.cable.runs_per_phase
                runs = c_runs_raw if (c_runs_raw is not None and c_runs_raw > 1) else 1
                length_m = solved_run_length_m(c, c_model)
                leads = c.motor_leads
                if leads is None:
                    phase_z0 = conductor_impedance(
                        profile, c.cable.csa_mm2, length_m, panel_model.material
                    )
                    pe_z0 = conductor_impedance(
                        profile, c.grounding.pe_csa_mm2, length_m, panel_model.material
                    )
                    phase_z = Impedance(
                        phase_z0.r_ohm * zs_fault_temp_factor / runs,
                        phase_z0.x_ohm / runs,
                    )
                    pe_z = Impedance(
                        pe_z0.r_ohm * zs_fault_temp_factor / runs,
                        pe_z0.x_ohm / runs,
                    )
                else:
                    lead_runs_raw = leads.runs_per_phase
                    lead_runs = (
                        lead_runs_raw
                        if (lead_runs_raw is not None and lead_runs_raw > 1)
                        else 1
                    )
                    lead_phase_paths = lead_runs
                    lead_pe_paths = 2 * lead_runs
                    lead_pe = (
                        c.motor_leads_pe_csa_mm2
                        if c.motor_leads_pe_csa_mm2 is not None
                        else leads.csa_mm2
                    )
                    l_ph = conductor_impedance(
                        profile, leads.csa_mm2, length_m, panel_model.material
                    )
                    l_pe = conductor_impedance(
                        profile, lead_pe, length_m, panel_model.material
                    )
                    i_ph = conductor_impedance(
                        profile,
                        c.cable.csa_mm2,
                        k_star_delta_internal_wiring_m,
                        panel_model.material,
                    )
                    i_pe = conductor_impedance(
                        profile,
                        c.grounding.pe_csa_mm2,
                        k_star_delta_internal_wiring_m,
                        panel_model.material,
                    )
                    phase_z = Impedance(
                        l_ph.r_ohm * zs_fault_temp_factor / lead_phase_paths
                        + i_ph.r_ohm * zs_fault_temp_factor / runs,
                        l_ph.x_ohm / lead_phase_paths + i_ph.x_ohm / runs,
                    )
                    pe_z = Impedance(
                        l_pe.r_ohm * zs_fault_temp_factor / lead_pe_paths
                        + i_pe.r_ohm * zs_fault_temp_factor / runs,
                        l_pe.x_ohm / lead_pe_paths + i_pe.x_ohm / runs,
                    )

                loop = source_z_hot + pe_return_z + phase_z + pe_z
                zs = loop.magnitude
                is_feeder = (
                    bool(c_model.is_feeder)
                    if c_model is not None
                    else (c.load_kind == LoadKind.feeder)
                )
                t_disc = ads_disconnection_time_s(
                    is_feeder=is_feeder,
                    rating_a=c.breaker.rating_a.amperes,
                )
                disconnection_time_s = t_disc
                multiples = (
                    curve_trip_multiple_5s if t_disc >= 5.0 else curve_trip_multiple
                )
                m0 = multiples.get(c.breaker.curve, 10.0)
                mult = (
                    m0
                    if c.breaker.device_class == BreakerClass.mcb
                    else max(k_mccb_magnetic_trip_multiple, m0)
                )
                ia = mult * c.breaker.rating_a.amperes
                zs_max_ocpd = (
                    (zs_voltage_factor * u0_phase_voltage_v) / ia
                    if ia > 0.0
                    else math.inf
                )
                idn_a = (
                    c.rcd.rating_ma / 1000.0
                    if (c.rcd.required and c.rcd.rating_ma > 0)
                    else 0.0
                )
                zs_max_rcd = (
                    (zs_voltage_factor * u0_phase_voltage_v) / idn_a
                    if idn_a > 0.0
                    else 0.0
                )
                zs_max = zs_max_rcd if zs_max_rcd > zs_max_ocpd else zs_max_ocpd
                ads_ok = zs <= zs_max + 1e-9
                zs_ohm = _floor3(zs) if ads_ok else _ceil3(zs)
                zs_max_ohm = (
                    (_ceil3(zs_max) if ads_ok else _floor3(zs_max))
                    if math.isfinite(zs_max)
                    else zs_max
                )
                ads_by_rcd = ads_ok and zs > zs_max_ocpd + 1e-9
                if not ads_ok:
                    csa_advice = (
                        "increase the CSA (cable override)"
                        if leads is None
                        else "increase the motor-lead CSA (the cable override sizes the motor leads)"
                    )
                    brk_advice = (
                        ", or a lower trip curve / rating (breaker override)"
                        if c.breaker.device_class == BreakerClass.mcb
                        else ", or a lower rating (breaker override)"
                    )
                    warnings.append(
                        ElectricalWarning(
                            code="ads-disconnection",
                            severity=WarningSeverity.error,
                            message=(
                                f"{panel_result.name} / {c.name}: earth-fault loop Zs "
                                f"{_fmt(zs_ohm)} Ω exceeds the {_fmt(zs_max_ohm)} Ω "
                                f"limit for disconnection in {_fmt(t_disc)} s — "
                                f"shorten the run, {csa_advice}{brk_advice}."
                            ),
                            panel_id=panel_id,
                            circuit_id=c.circuit_id,
                        )
                    )
            elif not c.rcd.required:
                upstream_rcd: ElectricalCircuitResult | None = None
                upstream_board: str | None = None
                pid_cur = panel_id
                for _ in range(len(sys.order)):
                    if upstream_rcd is not None:
                        break
                    fid = panel_feeder_circuit.get(pid_cur)
                    par = panel_parent.get(pid_cur)
                    if fid is None or par is None:
                        break
                    fr = _circuit_by_id(sys.panels.get(par), fid)
                    if fr is not None and fr.rcd.required:
                        upstream_rcd = fr
                        par_p = sys.panels.get(par)
                        upstream_board = par_p.name if par_p is not None else par
                    pid_cur = par

                if upstream_rcd is None:
                    tt_msg = (
                        f"{panel_result.name} / {c.name}: TT circuit with no modelled "
                        f"earth-fault protection — the high TT earth-loop impedance gives "
                        f"no ADS by overcurrent and this way carries no RCD. Fit a "
                        f"time-delayed/S-type RCD or verify the earth-loop disconnection."
                    )
                else:
                    pump_note = (
                        " (a life-safety pump stops with it)"
                        if c.load_kind in (LoadKind.pump, LoadKind.motor)
                        else ""
                    )
                    tt_msg = (
                        f"{panel_result.name} / {c.name}: TT circuit with no RCD of its "
                        f"own — its earth fault is cleared only by the upstream "
                        f"{upstream_rcd.rcd.rating_ma} mA RCD on {upstream_board} / "
                        f"{upstream_rcd.name}, which disconnects that whole feeder"
                        f"{pump_note}. Fit a selective RCD on this way, or feed it "
                        f"from a board with no tripping RCD upstream."
                    )
                warnings.append(
                    ElectricalWarning(
                        code="tt-no-earth-fault-protection",
                        severity=WarningSeverity.warning,
                        message=tt_msg,
                        panel_id=panel_id,
                        circuit_id=c.circuit_id,
                    )
                )

            circuit_results[c.circuit_id] = CircuitFaultResult(
                circuit_id=c.circuit_id,
                panel_id=panel_id,
                fault_ka=fault_ka_rounded,
                breaker_adequate=adequate,
                breaker_ka=ka,
                zs_ohm=zs_ohm,
                zs_max_ohm=zs_max_ohm,
                ads_by_rcd=ads_by_rcd,
                disconnection_time_s=disconnection_time_s,
                ads_ok=ads_ok,
            )

    # ── Selectivity: each feeder way vs the incomer of the panel it feeds ───
    for feeder_circuit_id, child_panel_id in feeder_to_panel.items():
        parent_id = panel_parent.get(child_panel_id)
        feeder = _circuit_by_id(
            sys.panels.get(parent_id) if parent_id is not None else None,
            feeder_circuit_id,
        )
        child = sys.panels.get(child_panel_id)
        if feeder is None or child is None:
            continue
        upstream_in = feeder.breaker.rating_a.amperes
        downstream_in = child.incomer.breaker.rating_a.amperes
        ns = non_selective(upstream_in, downstream_in)
        zone = classify_selectivity(upstream_in, downstream_in)

        upstream_fault_ka = (
            panel_fault_a.get(parent_id, origin_isc_a)  # type: ignore[arg-type]
            if parent_id is not None
            else origin_isc_a
        ) / 1000.0
        icu = specified_breaker_ka(
            upstream_in,
            feeder.breaker.device_class,
            upstream_fault_ka,
        )
        ics_fraction = service_capacity_fraction.get(feeder.breaker.device_class, 1.0)
        icu_adequate = icu + 1e-9 >= upstream_fault_ka
        ics_adequate = icu * ics_fraction + 1e-9 >= upstream_fault_ka
        parent_panel_res = sys.panels.get(parent_id) if parent_id is not None else None
        parent_busbar = parent_panel_res.busbar if parent_panel_res is not None else None
        icw_ka = (
            parent_busbar.withstand.icw_ka
            if (parent_busbar is not None and parent_busbar.withstand is not None)
            else None
        )
        icw_adequate = True if icw_ka is None else (icw_ka + 1e-9 >= upstream_fault_ka)

        selectivity.append(
            SelectivityResult(
                upstream_circuit_id=feeder_circuit_id,
                downstream_panel_id=child_panel_id,
                upstream_rating_a=upstream_in,
                downstream_rating_a=downstream_in,
                non_selective=ns,
                zone=zone,
                icu_adequate=icu_adequate,
                ics_adequate=ics_adequate,
                icw_adequate=icw_adequate,
            )
        )

        capped = feeder_circuit_id in capped_feeders
        refused = sys.feeder_selectivity_refused.get(feeder_circuit_id)
        upstream_incomer_a = (
            parent_panel_res.incomer.breaker.rating_a.amperes
            if parent_panel_res is not None
            else None
        )
        if refused == SelectivityRefusal.upstreamIncomer:
            up_str = f"{_fmt(upstream_incomer_a)} A " if upstream_incomer_a is not None else ""
            refused_where = f"under the upstream {up_str}incomer"
        elif refused == SelectivityRefusal.disconnection:
            refused_where = (
                f"with automatic disconnection held within "
                f"{k_selectivity_growth_max_rungs} cable sizes"
            )
        else:
            refused_where = (
                f"within {k_selectivity_growth_max_rungs} cable sizes of "
                f"the feeder's own {_fmt(feeder.cable.csa_mm2)} mm2 cable"
            )
        refused_note = (
            f"the {_fmt(selectivity_ratio)}x ratio cannot be reached {refused_where} "
            f"- use a selective (time-delayed / category B, electronic-trip) device "
            f"or check the manufacturer's discrimination tables."
        )
        target_a = selectivity_ratio * downstream_in
        ladder_top_a = (
            math.inf
            if not profile.standard_breaker_ratings_a
            else float(profile.standard_breaker_ratings_a[-1])
        )
        cap_head = (
            f"the device is already at the largest rung the "
            f"{_fmt(feeder.cable.csa_mm2)} mm2 feeder cable protects (Iz "
            f"{_dart_fixed(feeder.cable.derated_iz.amperes, 1)} A). "
        )
        if not capped:
            cap_note = ""
        elif target_a > ladder_top_a:
            cap_note = (
                f"{cap_head}The {_fmt(selectivity_ratio)}x target ({_fmt(target_a)} A) "
                f"is itself beyond the largest standard frame ({_fmt(ladder_top_a)} A), "
                f"so no cable increase reaches it - split the load or verify against "
                f"manufacturer curves."
            )
        else:
            cap_note = (
                f"{cap_head}To reach the {_fmt(selectivity_ratio)}x target, increase "
                f"the feeder cable (then the device can rise); verify against "
                f"manufacturer curves otherwise."
            )

        ups_decoupled = any(
            p.id == child_panel_id and bool(p.ups_backed) for p in project.panels
        )
        if ups_decoupled:
            pass
        elif ns:
            if refused is not None and not (capped and target_a > ladder_top_a):
                ns_msg = (
                    f"{feeder.name} ({_fmt(upstream_in)} A) may not discriminate with "
                    f"{child.name} incomer ({_fmt(downstream_in)} A): {refused_note}"
                )
            elif capped:
                ns_msg = (
                    f"{feeder.name} ({_fmt(upstream_in)} A) may not discriminate with "
                    f"{child.name} incomer ({_fmt(downstream_in)} A): {cap_note}"
                )
            else:
                ns_msg = (
                    f"{feeder.name} ({_fmt(upstream_in)} A) may not discriminate with "
                    f"{child.name} incomer ({_fmt(downstream_in)} A): ratio < "
                    f"{_fmt(selectivity_ratio)}× — verify against the manufacturer "
                    f"time-current / let-through curves."
                )
            warnings.append(
                ElectricalWarning(
                    code="non-selective",
                    severity=WarningSeverity.warning,
                    message=ns_msg,
                    panel_id=parent_id,
                    circuit_id=feeder_circuit_id,
                )
            )
        elif zone == SelectivityZone.partial and capped:
            tail = (
                refused_note
                if (refused is not None and not (capped and target_a > ladder_top_a))
                else cap_note
            )
            warnings.append(
                ElectricalWarning(
                    code="selectivity-partial",
                    severity=WarningSeverity.info,
                    message=(
                        f"{feeder.name} ({_fmt(upstream_in)} A) over {child.name} "
                        f"incomer ({_fmt(downstream_in)} A): partial selectivity - {tail}"
                    ),
                    panel_id=parent_id,
                    circuit_id=feeder_circuit_id,
                )
            )
        elif zone == SelectivityZone.partial and feeder_circuit_id not in floored_feeders:
            warnings.append(
                ElectricalWarning(
                    code="selectivity-partial",
                    severity=WarningSeverity.info,
                    message=(
                        f"{feeder.name} ({_fmt(upstream_in)} A) over {child.name} "
                        f"incomer ({_fmt(downstream_in)} A): partial selectivity (ratio "
                        f"{_fmt(selectivity_ratio)}×..{_fmt(total_selectivity_ratio)}×) — "
                        f"the short-circuit zone may overlap on a high fault; confirm "
                        f"against the manufacturer selectivity tables."
                    ),
                    panel_id=parent_id,
                    circuit_id=feeder_circuit_id,
                )
            )

        if (
            icu_adequate
            and not ics_adequate
            and f"{parent_id}|{feeder_circuit_id}" not in ics_warned
        ):
            w = _ics_shortfall(
                label=feeder.name,
                icu_ka=icu,
                device_class=feeder.breaker.device_class,
                fault_ka=upstream_fault_ka,
                panel_id=parent_id,
                circuit_id=feeder_circuit_id,
            )
            if w is not None:
                warnings.append(w)

    ver_items = (
        [*fault_study_verify_items, fault_study_motor_verify_item]
        if (motor_a > 0.0 and base_isc_a > 0.0)
        else list(fault_study_verify_items)
    )
    return FaultStudyResult(
        origin_fault_ka=_round(origin_isc_a / 1000.0, 2),
        panels=panel_results,
        circuits=circuit_results,
        selectivity=selectivity,
        warnings=warnings,
        verify_items=ver_items,
    )


def ads_failed_circuit_ids_of(fault: FaultStudyResult) -> set[str]:
    """Round 43 — the way ids whose earth-fault loop FAILS automatic disconnection."""
    return {
        cid
        for cid, res in fault.circuits.items()
        if res.ads_ok is False
    }


export_camel_aliases(globals())
