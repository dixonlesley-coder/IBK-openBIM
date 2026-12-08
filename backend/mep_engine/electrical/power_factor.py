"""A8b — power-factor correction (capacitor bank) sizing.

Pure post-processing pass over the A4 result + the input project.

Ported from PanelMaker `engine/capacitor.ts` + `standards/capacitor.ts`. In
Indonesia PLN applies a reactive-energy (kVARh) penalty when the average power
factor falls below ~0.85; correction is typically designed to ~0.95.

Aggregates the installation's real (kW) and reactive (kvar) demand over the
REAL leaf loads (a leaf = a branch way that does not feed a sub-panel and is not
a spare/feeder/capacitor), derives the existing PF and, when it is below the
penalty threshold, sizes a capacitor bank to reach the target.

PROVENANCE: thresholds + ladders are local `// VERIFY` constants with a tier
note; the result carries a verify_items list.

Ported verbatim from packages/mechx_engine/lib/electrical/power_factor.dart.
"""
from __future__ import annotations

import math
from typing import NamedTuple

from ..sizing._types import dual_dataclass, dual_kwargs, export_camel_aliases
from .control.starter import StarterType
from .diversity_library import DiversityLibrary
from .load_kind import LoadKind, k_assumed_motor_efficiency
from .model import CircuitRole, ElectricalCircuit, ElectricalProject
from .panel_results import ElectricalSystemResult
from .sizing import _dart_fixed, _dart_round


class InstalledCapacitorBank(NamedTuple):
    """Round 39 — one INSTALLED capacitor bank (kvar); panel_id None = declared LV-bus bank."""
    panel_id: str | None
    kvar: float

    @property
    def panelId(self) -> str | None:
        return self.panel_id


def installed_capacitor_banks(project: ElectricalProject) -> list[InstalledCapacitorBank]:
    """Round 39 — the ONE definition of the installed capacitor banks. Pure."""
    banks: list[InstalledCapacitorBank] = []
    ids = sorted(p.id for p in project.panels)
    for pid in ids:
        p = next(x for x in project.panels if x.id == pid)
        w = 0.0
        for c in p.circuits:
            if c.load_kind is LoadKind.capacitor and c.load_w > 0:
                w += c.load_w
        if w > 0:
            banks.append(InstalledCapacitorBank(panel_id=pid, kvar=w / 1000))
    declared = project.capacitor_bank_kvar
    if not banks and declared is not None and declared > 0:
        banks.append(InstalledCapacitorBank(panel_id=None, kvar=declared))
    return banks


class ProcuredCapacitorBank(NamedTuple):
    """Round 41 — one capacitor bank to PROCURE (installed or recommended APFC)."""
    panel_id: str | None
    kvar: float
    recommended: bool
    units: int
    steps: int
    detuned: bool

    @property
    def panelId(self) -> str | None:
        return self.panel_id


# ── Local reference constants (VERIFY) ───────────────────────────────────────

# Power factor below which a PLN reactive-power penalty applies. VERIFY — secondary source.
pf_penalty_threshold: float = 0.85
# Default correction target power factor. VERIFY — secondary source.
pf_target_default: float = 0.95
# Displacement PF assumed for electronic / VFD-fed loads. VERIFY — secondary source.
electronic_load_pf: float = 0.95
# Standard automatic PFC bank ratings (kVAR), ascending. VERIFY — secondary source.
capacitor_bank_kvar_ladder: list[float] = [
    10.0, 25.0, 50.0, 75.0, 100.0, 150.0, 200.0, 250.0, 300.0, 400.0, 500.0, 600.0, 800.0, 1000.0,
]


def capacitor_step_kvar(bank_kvar: float) -> float:
    """Step size (kVAR) for an automatic bank of a given total."""
    if bank_kvar <= 50:
        return 5.0
    if bank_kvar <= 150:
        return 25.0
    return 50.0


class _CapacitorSelection(NamedTuple):
    kvar: float
    banks: int


def _select_capacitor_banks(required_kvar: float) -> _CapacitorSelection:
    """Smallest standard bank covering required_kvar, else n = ceil(required / top) top banks."""
    for k in capacitor_bank_kvar_ladder:
        if k >= required_kvar:
            return _CapacitorSelection(kvar=k, banks=1)
    top = capacitor_bank_kvar_ladder[-1]
    return _CapacitorSelection(kvar=top, banks=math.ceil(required_kvar / top))


def capacitor_banks_to_procure(
    project: ElectricalProject, pf: PowerFactorResult | None
) -> list[ProcuredCapacitorBank]:
    """Round 41 — the ONE list of capacitor banks the BOM buys / schedule tabulates."""
    out: list[ProcuredCapacitorBank] = [
        ProcuredCapacitorBank(
            panel_id=b.panel_id, kvar=b.kvar, recommended=False, units=1, steps=0, detuned=False
        )
        for b in installed_capacitor_banks(project)
    ]
    if pf is not None and pf.needed and pf.bank_kvar > 0:
        units = 1 if pf.banks < 1 else pf.banks
        out.append(
            ProcuredCapacitorBank(
                panel_id=None,
                kvar=float(_dart_fixed(pf.bank_kvar / units, 1)),
                recommended=True,
                units=units,
                steps=pf.steps,
                detuned=pf.detuned,
            )
        )
    return out


# ── Result type ──────────────────────────────────────────────────────────────

@dual_dataclass
class PowerFactorResult:
    """Power-factor / capacitor-bank result."""
    total_kw: float
    total_kvar: float
    existing_pf: float
    target_pf: float
    needed: bool
    required_kvar: float
    bank_kvar: float
    step_kvar: float
    steps: int
    detuned: bool
    note: str
    verify_items: tuple[str, ...]
    uncorrected_pf: float = 1.0
    installed_kvar: float = 0.0
    leading: bool = False
    banks: int = 1


# ── Aggregation + sizing ─────────────────────────────────────────────────────

def _clamp_pf(pf: float) -> float:
    return min(0.999, max(0.3, pf))


def _round(x: float, dp: int) -> float:
    f = float(math.pow(10, dp))
    return _dart_round(x * f) / f


def _is_electronic(c: ElectricalCircuit) -> bool:
    """UPS and EV chargers are electronically fed; so is every drive-fed motor way."""
    return (
        c.load_kind is LoadKind.ups
        or c.load_kind is LoadKind.evCharger
        or is_drive_fed_circuit(c)
    )


def is_drive_fed_circuit(c: ElectricalCircuit) -> bool:
    """Round 42 — a motor-like way (motor / pump / HVAC) fed through a VFD."""
    return c.starter_type is StarterType.vfd and (
        c.load_kind is LoadKind.motor
        or c.load_kind is LoadKind.pump
        or c.load_kind is LoadKind.hvac
    )


def _is_leaf_load(c: ElectricalCircuit) -> bool:
    """Whether a circuit contributes a real load to the PF aggregate."""
    return (
        c.role is CircuitRole.branch
        and not c.is_feeder
        and c.load_kind is not LoadKind.spare
        and c.load_kind is not LoadKind.capacitor
    )


def _hypot(a: float, b: float) -> float:
    return math.sqrt(a * a + b * b)


def _fmt(x: float) -> str:
    xf = float(x)
    if xf == float(_dart_round(xf)):
        return str(int(_dart_round(xf)))
    return _dart_fixed(xf, 1)


@dual_kwargs
def power_factor_correction(
    sys: ElectricalSystemResult,
    project: ElectricalProject,
    *,
    target_pf: float = pf_target_default,
    harmonic_rich: bool = False,
    diversity_library: DiversityLibrary | None = None,
) -> PowerFactorResult:
    """Aggregate the installation's real + reactive demand, derive the existing PF and,
    when below the penalty threshold, size a capacitor bank to reach target_pf.

    requiredKvar = kW·(tanφ₁ − tanφ₂), oversized for the worst panel ambient
    (IEC 60831 ~0.6 %/°C above 30 °C) then rounded up to the next standard bank.
    The pass is pure — it reads, never mutates, both inputs.
    """
    from .compute import effective_demand_factor  # lazy: compute imports this module

    kw = 0.0
    kvar = 0.0

    parent_of: dict[str, str] = {}
    for p in project.panels:
        for c in p.circuits:
            fed = c.feeds_panel_id
            if fed is not None and fed != "":
                parent_of[fed] = p.id
    by_id = {p.id: p for p in project.panels}

    def path_diversity(pid: str) -> float:
        f = 1.0
        seen: set[str] = set()
        cur: str | None = pid
        while cur is not None and cur not in seen:
            seen.add(cur)
            panel_c = by_id.get(cur)
            f *= panel_c.diversity_factor if panel_c is not None else 1.0
            cur = parent_of.get(cur)
        return f

    for panel in project.panels:
        board_diversity = path_diversity(panel.id)
        for c in panel.circuits:
            if not _is_leaf_load(c):
                continue
            motor_like = c.load_kind is LoadKind.motor or c.load_kind is LoadKind.pump
            if motor_like and c.motor_kw is not None:
                base_kw = c.motor_kw / k_assumed_motor_efficiency
            elif c.load_w > 0 or c.motor_kw is None:
                base_kw = c.load_w / 1000.0
            else:
                base_kw = c.motor_kw
            load_kw = (
                base_kw
                * effective_demand_factor(
                    c,
                    library=diversity_library,
                    diversity_library_id=panel.diversity_library_id,
                )
                * board_diversity
            )
            pf = _clamp_pf(electronic_load_pf if _is_electronic(c) else c.cos_phi)
            phi = math.acos(pf)
            kw += load_kw
            kvar += load_kw * math.tan(phi)

    ambient_c = 30.0
    for p in project.panels:
        if p.ambient_temp_c > ambient_c:
            ambient_c = p.ambient_temp_c
    temp_derate = max(0.85, 1 - 0.006 * (ambient_c - 30)) if ambient_c > 30 else 1.0

    installed_rated = 0.0
    for b in installed_capacitor_banks(project):
        installed_rated += b.kvar
    installed_kvar = installed_rated * temp_derate
    uncorrected_kva = _hypot(kw, kvar)
    uncorrected_pf = kw / uncorrected_kva if uncorrected_kva > 0 else 1.0
    residual_kvar = kvar - installed_kvar
    leading = installed_kvar > 0 and residual_kvar < 0
    kva = _hypot(kw, residual_kvar)
    existing_pf = kw / kva if kva > 0 else 1.0
    needed = (not leading) and existing_pf < pf_penalty_threshold

    required_kvar = 0.0
    bank_kvar = 0.0
    step_kvar = 0.0
    steps = 0
    banks = 1
    if not leading and existing_pf < target_pf and kw > 0:
        phi1 = math.acos(_clamp_pf(existing_pf))
        phi2 = math.acos(_clamp_pf(target_pf))
        required_kvar = kw * (math.tan(phi1) - math.tan(phi2))
        sel = _select_capacitor_banks(required_kvar / temp_derate)
        banks = sel.banks
        bank_kvar = sel.kvar * sel.banks
        step_kvar = capacitor_step_kvar(sel.kvar)
        steps = max(1, _dart_round(bank_kvar / step_kvar))
    below_smallest_step = False
    smallest_step_kvar = 0.0
    if bank_kvar > 0 and step_kvar * temp_derate > residual_kvar + 1e-9:
        below_smallest_step = True
        smallest_step_kvar = step_kvar
        bank_kvar = 0
        step_kvar = 0
        steps = 0
        banks = 1

    detuned = harmonic_rich and bank_kvar > 0

    existing_pf_r = _round(existing_pf, 2)
    if installed_kvar > 0:
        installed_text = (
            f"With the installed {_fmt(installed_rated)} kVAR of compensation "
            f"(load pf {_round(uncorrected_pf, 2)}), "
        )
    else:
        installed_text = ""
    if leading:
        note = (
            f"{installed_text}the bus runs LEADING at pf {existing_pf_r} — the "
            f"installed compensation exceeds the {_round(kvar, 1)} kvar reactive "
            "demand; reduce the bank (or its automatic steps)."
        )
    elif below_smallest_step:
        note = (
            f"{installed_text}Power factor {existing_pf_r} is below the {target_pf} "
            f"target, but the {_round(residual_kvar, 1)} kvar reactive demand is "
            "below the smallest standard capacitor step "
            f"({_fmt(smallest_step_kvar)} kVAR) — an automatic bank would run the "
            "bus leading, so none is recommended (correct at the load with a "
            f"fixed ~{_round(required_kvar, 1)} kvar capacitor if the PLN tariff "
            "requires it)."
        )
    else:
        if needed:
            if banks > 1:
                bank_txt = (
                    f"{banks} x {_fmt(bank_kvar / banks)} kVAR "
                    "automatic banks (exceeds the largest standard bank), total "
                    f"{_fmt(bank_kvar)} kVAR"
                )
            else:
                bank_txt = f"a {_fmt(bank_kvar)} kVAR automatic bank"
            body = (
                f"Power factor {existing_pf_r} is below the {pf_penalty_threshold} PLN penalty "
                f"threshold — fit {bank_txt} "
                f"({steps} x {_fmt(step_kvar)} kVAR) to reach {target_pf}."
            )
        elif existing_pf < target_pf:
            body = (
                f"Power factor {existing_pf_r} avoids the PLN penalty; a "
                f"{_fmt(bank_kvar)} kVAR bank would raise it to {target_pf} and cut "
                "losses."
            )
        else:
            further = "further " if installed_kvar > 0 else ""
            body = (
                f"Power factor {existing_pf_r} is already at/above target — no "
                f"{further}correction needed."
            )
        note = installed_text + body
    if detuned:
        note += (
            " The installation carries significant harmonic distortion — "
            "specify a DETUNED bank (~7% reactors) so the capacitors do not "
            "resonate with the supply."
        )
    if temp_derate < 1 and bank_kvar > 0:
        note += (
            f" Bank oversized for a {_fmt(ambient_c)} C ambient "
            f"(x{_round(1 / temp_derate, 2)}) so it still delivers "
            f"{_round(required_kvar, 1)} kVAR hot."
        )

    return PowerFactorResult(
        total_kw=_round(kw, 1),
        total_kvar=_round(kvar, 1),
        existing_pf=_round(existing_pf, 3),
        uncorrected_pf=_round(uncorrected_pf, 3),
        installed_kvar=_round(installed_kvar, 1),
        leading=leading,
        target_pf=target_pf,
        needed=needed,
        required_kvar=_round(required_kvar, 1),
        bank_kvar=float(bank_kvar),
        banks=banks,
        step_kvar=float(step_kvar),
        steps=steps,
        detuned=detuned,
        note=note,
        verify_items=(
            "PF penalty threshold 0.85 / target 0.95 — secondary source (verify vs "
            "PLN reactive-energy tariff).",
            "Capacitor bank kVAR ladder + step rule + ambient derate — secondary "
            "source (verify vs the chosen manufacturer / IEC 60831).",
            "Assumed motor efficiency 0.88 (shaft kW to electrical input kW) — "
            "secondary source (verify vs the motor nameplate).",
        ),
    )


export_camel_aliases(globals())
