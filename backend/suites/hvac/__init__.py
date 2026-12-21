"""The HVAC / Mechanical suite (CSI Division 23): iSystem SNI/ASHRAE duct, ventilation, cooling-load & fan engineering.

Bridges 2D/3D MEP networks and room polygons in ``mep_model.json`` with OpenTakeoff's canvas takeoff and Estimate
Workbench. Sizing, duct static pressure, fan duty, room ACH/CFM and cooling-load checks run deterministically in
``mep_engine``; solved BOM lines project to pending ``isystem_mep_v1`` buildup rows under CSI 23 31 00.
"""
from __future__ import annotations

CSI_DIVISION = "23"
TRADES = ("mechanical", "hvac")
COST_CODES = (
    ("23 00 00", "Heating, ventilating and air conditioning"),
    ("23 31 00", "HVAC ducts and casings"),
    ("23 36 00", "Air terminal units"),
    ("23 37 00", "Air outlets and inlets"),
)

CONDITION_DEFAULTS = {
    "trade": "mechanical",
    "measure_kind": "linear",
    "unit": "m",
    "cost_code": "23 31 00",
}

PRESETS = (
    {"tag": "MEP-HVAC-SA", "measure": "linear", "what": "supply air ductwork (BJLS / PU), sized by velocity or equal-friction"},
    {"tag": "MEP-HVAC-RA", "measure": "linear", "what": "return air ductwork (BJLS / PU)"},
    {"tag": "MEP-HVAC-EA", "measure": "linear", "what": "exhaust air ductwork (BJLS / PU)"},
    {"tag": "MEP-HVAC-EQ", "measure": "count", "what": "diffusers, grilles, dampers, VAV boxes, FCUs, AHUs, AC units & fans"},
)

GUIDANCE = """\
# HVAC & MECHANICAL ENGINEERING (CSI Division 23 — Mechanical / HVAC package)

Never invent duct dimensions, airflows, cooling loads or fan static pressures by hand. Delegate all HVAC engineering
to the project's deterministic iSystem MEP solver (`/api/projects/{id}/mep/solve`):
- Rooms & Cooling Loads: trace or seed room polygons (`seed-from-takeoff`) as `RoomArea`s with occupancy/room type and
  ceiling height so `SniVentilationProfile` and cooling-load checks compute required outdoor/supply L/s and kW / TR.
- Ductwork & Equipment: route supply (`duct`), return (`returnAir`) and exhaust (`exhaust`) runs/risers connecting
  AHUs/FCUs/fans to diffusers and grilles. `solve_project` sizes round (`Ø`) or rectangular (`W×H`) ducts in BJLS or PU,
  checks terminal face velocity limits, computes critical-path duct static loss (Pa) and selects fan motor kW.
- Compliance & Honesty Flags: report every `design_issues` warning/advisory and preserve all `// VERIFY` (`verified=False`)
  standard citations explicitly — never claim an unverified allowance is code-certified.
- Estimating Bridge: call `push-estimate` (`propose: false` to preview, `propose: true` to stage pending rows) so solved
  ducts, fittings, air terminals, dampers, equipment and duct-sealant cartridges land on CSI `23 31 00` Conditions with
  `origin.reviewed = false` for estimator acceptance.
- Metric & SHX Checks: preserve metric duct `WxH` (`mm`) for SMACNA sheet-metal area, watch for SHX/OCR missing text on
  duct sizes and diffuser tags, deduplicate branches spatially, and flag routed riser/run lengths clearly as estimates.
"""

HVAC_GUIDANCE = GUIDANCE


def _mep_model_exists(project_id: str | None) -> bool:
    if not project_id:
        return False
    import store
    if not store.is_safe_id(project_id):
        return False
    return (store.PROJECTS_DIR / project_id / "mep_model.json").exists()


def available(project_id: str | None, record: dict | None = None) -> bool:
    """True when the project bids Mechanical/HVAC or already carries an engineered ``mep_model.json``."""
    import store
    import trade_catalog
    rec = record if record is not None else (store.get_project(project_id) if project_id and store.is_safe_id(project_id) else None)
    if rec is not None:
        if "hvac" in (rec.get("closed_suites") or []):
            return False
        if "hvac" in (rec.get("opened_suites") or []):
            return True
        trades = {t.lower() for t in trade_catalog.project_trades(rec)}
        if trades & {"mechanical", "hvac"}:
            return True
    return _mep_model_exists(project_id)


def guidance(project_id: str | None, record: dict | None = None) -> str:
    if available(project_id, record):
        return "\n\n" + GUIDANCE
    return ""
