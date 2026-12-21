"""The Fire Protection suite (CSI Division 21): iSystem SNI sprinkler, standpipe/hydrant, fire-zone & fire-pump engineering.

Bridges 2D/3D fire-protection networks in ``mep_model.json`` with OpenTakeoff's canvas takeoff and Estimate Workbench.
Sprinkler hydraulics, Class I/II/III standpipes, high-rise break-tank zones, PN pressure classes, PRV hose valves and
fire water reserves run deterministically in ``mep_engine``; solved BOM lines project to pending ``isystem_mep_v1``
buildup rows under CSI 21 13 00.
"""
from __future__ import annotations

CSI_DIVISION = "21"
TRADES = ("fire sprinkler", "fire protection")
COST_CODES = (
    ("21 00 00", "Fire suppression"),
    ("21 13 00", "Fire-suppression sprinkler systems"),
)

CONDITION_DEFAULTS = {
    "trade": "fire sprinkler",
    "measure_kind": "linear",
    "unit": "m",
    "cost_code": "21 13 00",
}

PRESETS = (
    {"tag": "MEP-FP-SP", "measure": "linear", "what": "fire sprinkler mains, risers & branch lines (BS Sch 40, PN16/PN25)"},
    {"tag": "MEP-FP-FH", "measure": "linear", "what": "fire hydrant & standpipe risers/runs (BS Sch 40, PN16/PN25)"},
    {"tag": "MEP-FP-COMP", "measure": "count", "what": "sprinkler heads, hydrant boxes, hose reels, pillar hydrants, FDC & valves"},
    {"tag": "MEP-FP-EQ", "measure": "count", "what": "main/jockey fire pump sets & dedicated fire water reserve tanks"},
)

GUIDANCE = """\
# FIRE PROTECTION ENGINEERING (CSI Division 21 — Fire sprinkler / Fire protection package)

Never guess sprinkler pipe bores, standpipe residual pressures, fire pump duties or fire tank volumes. Delegate all fire
protection sizing and hydraulic verification to the iSystem MEP solver (`/api/projects/{id}/mep/solve`):
- Sprinkler & Standpipe Networks: route `fireSprinkler` and `fireHydrant` runs/risers with hazard class (`lightHazard`,
  `ordinaryHazard1`, `ordinaryHazard2`, `extraHazard1`, `extraHazard2`), sprinkler heads, hydrant boxes, hose reels, FDC
  and fire pump/tank plant nodes (or `seed-from-takeoff` from traced runs and counted heads).
- Hydraulics, High-Rise Zones & Safety Floors: `solve_project` enforces SNI pipe schedules, feed-main enlargement,
  Class I/II/III standpipe residual pressure floors, high-rise pressure zones & break tanks, PN16/PN25 pressure classes,
  pressure-regulating hose valves where static pressure exceeds limits, fire pump + jockey ratings and fire water reserve
  durations. Safety quantities are never clamped down.
- Compliance & Honesty Flags: surface all `design_issues` and preserve every `// VERIFY` (`verified=False`) standard note
  transparently for engineer sign-off.
- Estimating Bridge: call `push-estimate` (`propose: false` to preview, `propose: true` to stage pending rows) so solved
  black-steel pipes (with PN class), fittings, heads, hydrant boxes, valves and PTFE thread-tape rolls land on CSI
  `21 13 00` Conditions with `origin.reviewed = false` for estimator review.
- Metric & SHX Checks: preserve metric pipe sizes (`mm`), watch for SHX/OCR missing text on `FP`/hydrant tags and bore
  labels, deduplicate runs spatially across sheets, and flag routed riser lengths clearly as estimates.
"""

FIRE_PROTECTION_GUIDANCE = GUIDANCE


def _mep_model_exists(project_id: str | None) -> bool:
    if not project_id:
        return False
    import store
    if not store.is_safe_id(project_id):
        return False
    return (store.PROJECTS_DIR / project_id / "mep_model.json").exists()


def available(project_id: str | None, record: dict | None = None) -> bool:
    """True when the project bids Fire sprinkler / Fire protection or carries an engineered ``mep_model.json``."""
    import store
    import trade_catalog
    rec = record if record is not None else (store.get_project(project_id) if project_id and store.is_safe_id(project_id) else None)
    if rec is not None:
        if "fire_protection" in (rec.get("closed_suites") or []):
            return False
        if "fire_protection" in (rec.get("opened_suites") or []):
            return True
        trades = {t.lower() for t in trade_catalog.project_trades(rec)}
        if trades & {"fire sprinkler", "fire protection"}:
            return True
    return _mep_model_exists(project_id)


def guidance(project_id: str | None, record: dict | None = None) -> str:
    if available(project_id, record):
        return "\n\n" + GUIDANCE
    return ""
