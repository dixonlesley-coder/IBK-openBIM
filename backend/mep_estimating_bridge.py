"""Estimating & Commercial Bridge: iSystem Solved MEP BOM -> OpenTakeoff Conditions, Pending Buildup Rows & Costbook.

Projects solved iSystem mechanical, plumbing, fire-protection, HVAC and PUIL electrical BOM items onto per-discipline
OpenTakeoff Conditions in ``annotations.json`` tagged with CSI MasterFormat codes:
  - ``21 13 00`` Fire Protection (sprinklers, standpipes, hydrants, fire pumps/tanks, PTFE tape)
  - ``22 11 00`` Water Distribution (cold/hot water piping, fittings, valves, meters)
  - ``22 13 00`` Sanitary & Storm Drainage (drainage, vent, rainwater piping, fittings, drains, cleanouts, PVC cement)
  - ``22 40 00`` Plumbing Fixtures & Equipment (domestic pumps, booster sets, tanks, water heaters, fixtures)
  - ``23 31 00`` HVAC Ducts & Equipment (supply/return/exhaust ducts, fittings, terminals, dampers, AHU/FCU/fans, sealant)
  - ``26 05 19`` Electrical Conductors & Gear (cables, branch/feeder breakers, RCDs, lugs, control, earthing, SPD)
  - ``26 24 16`` Switchboards & Panelboards (enclosures, busbars, neutral/PE bars, main incomers, switchgear)

Every generated buildup row carries:
  ``source = {"method": "isystem_mep_v1", "row": stable_price_key, "provenance": {...}}``
  ``origin = {"method": "isystem_mep_v1", "reviewed": False, "op": "add", ...}``

Idempotency & Estimator Safety:
  - Re-running updates unreviewed pending ``isystem_mep_v1`` rows in place (or leaves unchanged rows untouched).
  - Already-accepted ``isystem_mep_v1`` rows whose solved quantity changed receive a non-destructive pending ``op="patch"``
    proposal instead of overwriting accepted figures silently.
  - Manual estimator rows (any row without ``source.method == "isystem_mep_v1"``) are NEVER modified or removed.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import sys
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

import company_library as lib
from collab.workspace import atomic_write
import costbook
from deps import AGENT_ACTOR
from money import SUPPORTED_CURRENCIES, decimal, format_currency
from project_lock import project_write_lock
import project_scope
import store

ROW_METHOD = "isystem_mep_v1"
MECH_PRICE_KEY_PREFIX = "mech:"
ELEC_PRICE_KEY_PREFIX = "elec:"
_ANN_SCHEMA = "spline.takeoff_canvas.v1"
_FALLBACK_ANN_LOCK = threading.RLock()


@dataclass(frozen=True)
class DisciplineSpec:
    csi_code: str
    csi_title: str
    finish_tag: str
    description: str
    trade: str
    suite: str
    measure_kind: str
    color: str


DISCIPLINES: dict[str, DisciplineSpec] = {
    "21 13 00": DisciplineSpec(
        csi_code="21 13 00",
        csi_title="Fire-suppression sprinkler systems",
        finish_tag="MEP-21-13-00",
        description="Fire Protection Systems (CSI 21 13 00)",
        trade="fire sprinkler",
        suite="fire_protection",
        measure_kind="linear",
        color="#e11d48",
    ),
    "22 11 00": DisciplineSpec(
        csi_code="22 11 00",
        csi_title="Facility water distribution",
        finish_tag="MEP-22-11-00",
        description="Facility Water Distribution (CSI 22 11 00)",
        trade="plumbing",
        suite="plumbing",
        measure_kind="linear",
        color="#0284c7",
    ),
    "22 13 00": DisciplineSpec(
        csi_code="22 13 00",
        csi_title="Facility sanitary sewerage",
        finish_tag="MEP-22-13-00",
        description="Sanitary & Storm Drainage (CSI 22 13 00)",
        trade="plumbing",
        suite="plumbing",
        measure_kind="linear",
        color="#16a34a",
    ),
    "22 40 00": DisciplineSpec(
        csi_code="22 40 00",
        csi_title="Plumbing fixtures",
        finish_tag="MEP-22-40-00",
        description="Plumbing Fixtures & Equipment (CSI 22 40 00)",
        trade="plumbing",
        suite="plumbing",
        measure_kind="count",
        color="#0891b2",
    ),
    "23 31 00": DisciplineSpec(
        csi_code="23 31 00",
        csi_title="HVAC ducts and casings",
        finish_tag="MEP-23-31-00",
        description="HVAC Ducts & Equipment (CSI 23 31 00)",
        trade="mechanical",
        suite="hvac",
        measure_kind="linear",
        color="#d97706",
    ),
    "26 05 19": DisciplineSpec(
        csi_code="26 05 19",
        csi_title="Low-voltage conductors and cables",
        finish_tag="MEP-26-05-19",
        description="Electrical Conductors & Gear (CSI 26 05 19)",
        trade="electrical",
        suite="electrical",
        measure_kind="linear",
        color="#9333ea",
    ),
    "26 24 16": DisciplineSpec(
        csi_code="26 24 16",
        csi_title="Panelboards",
        finish_tag="MEP-26-24-16",
        description="Switchboards & Panelboards (CSI 26 24 16)",
        trade="electrical",
        suite="electrical",
        measure_kind="count",
        color="#7c3aed",
    ),
}

_SERVICE_LABELS: dict[str, str] = {
    "coldWater": "Cold water",
    "hotWater": "Hot water",
    "drainage": "Drainage",
    "vent": "Vent",
    "rainwater": "Rainwater",
    "duct": "Supply air",
    "returnAir": "Return air",
    "exhaust": "Exhaust air",
    "fireSprinkler": "Sprinkler",
    "fireHydrant": "Hydrant",
}

_HVAC_SERVICES = frozenset({"duct", "returnAir", "exhaust"})
_FIRE_SERVICES = frozenset({"fireSprinkler", "fireHydrant"})
_WATER_SERVICES = frozenset({"coldWater", "hotWater"})
_DRAIN_STORM_SERVICES = frozenset({"drainage", "vent", "rainwater"})

_HVAC_COMPONENTS = frozenset({
    "ahu", "fcu", "supplyFan", "exhaustFan", "acCassette", "acSplitWall", "acDucted",
    "supplyDiffuser", "returnGrille", "exhaustGrille", "linearDiffuser",
    "volumeDamper", "fireDamper", "motorizedDamper", "vavBox",
})
_FIRE_COMPONENTS = frozenset({
    "sprinklerHead", "fireExtinguisher", "hydrantBox", "hoseReel",
    "fireDeptConnection", "pillarHydrant",
})
_PLUMBING_EQUIPMENT_COMPONENTS = frozenset({
    "pump", "boosterSet", "roofTank", "groundTank", "waterHeater", "expansionTank",
})

_COMPONENT_LABELS: dict[str, str] = {
    "gateValve": "Gate valve",
    "checkValve": "Check valve",
    "prv": "Pressure-reducing valve (PRV)",
    "balancingValve": "Balancing valve",
    "strainer": "Y-strainer",
    "waterMeter": "Water meter",
    "airVent": "Automatic air vent",
    "expansionTank": "Expansion tank",
    "roofDrain": "Roof drain",
    "floorDrain": "Floor drain",
    "cleanout": "Cleanout",
    "waterOutlet": "Water outlet",
    "sprinklerHead": "Sprinkler head",
    "fireExtinguisher": "Fire extinguisher",
    "hydrantBox": "Indoor hydrant box",
    "hoseReel": "Fire hose reel",
    "fireDeptConnection": "Fire department connection (Siamese FDC)",
    "pillarHydrant": "Pillar yard hydrant",
    "supplyDiffuser": "Supply air diffuser",
    "returnGrille": "Return air grille",
    "exhaustGrille": "Exhaust air grille",
    "linearDiffuser": "Linear slot diffuser",
    "volumeDamper": "Volume control damper",
    "fireDamper": "Fire damper",
    "motorizedDamper": "Motorized damper",
    "vavBox": "VAV terminal box",
    "pump": "Pump",
    "boosterSet": "Packaged booster pump set",
    "roofTank": "Roof water tank",
    "groundTank": "Ground water tank",
    "ahu": "Air handling unit (AHU)",
    "fcu": "Fan coil unit (FCU)",
    "supplyFan": "Supply air fan",
    "exhaustFan": "Exhaust air fan",
    "acCassette": "Ceiling cassette AC unit",
    "acSplitWall": "Wall-mounted split AC unit",
    "acDucted": "Ducted split AC unit",
    "waterHeater": "Electric storage water heater",
}


def _enum_val(v: Any) -> str:
    if v is None:
        return ""
    if hasattr(v, "value"):
        return str(v.value)
    if hasattr(v, "name"):
        return str(v.name)
    return str(v)


def _b36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if n <= 0:
        return "0"
    out = []
    while n:
        n, r = divmod(n, 36)
        out.append(digits[r])
    return "".join(reversed(out))


# ── Annotations storage bridge (works with or without main.py loaded) ─────────


def _ann_path(project_id: str) -> Path:
    return store.PROJECTS_DIR / project_id / "takeoff_canvas" / "annotations.json"


def read_project_annotations(project_id: str) -> dict[str, Any]:
    """Read project annotations.json using main._read_annotations when loaded, else crash-safe store.read_record."""
    main_mod = sys.modules.get("main")
    if main_mod is not None and hasattr(main_mod, "_read_annotations"):
        with project_write_lock(project_id), main_mod._ANN_LOCK:
            return main_mod._read_annotations(project_id)
    with project_write_lock(project_id), _FALLBACK_ANN_LOCK:
        p = _ann_path(project_id)
        empty = {
            "schema": _ANN_SCHEMA,
            "project_id": project_id,
            "sheets": [],
            "conditions": [],
            "shapes": [],
            "rev": 0,
        }
        if not p.exists():
            return empty
        doc = store.read_record(p, project_id, label="takeoff (annotations.json)")
        if not isinstance(doc.get("rev"), int):
            doc["rev"] = 0
        return doc


def _write_project_annotations_locked(project_id: str, ann: dict[str, Any]) -> int:
    """Write annotations.json atomically. Caller holds project_write_lock."""
    main_mod = sys.modules.get("main")
    if main_mod is not None and hasattr(main_mod, "_write_annotations"):
        with main_mod._ANN_LOCK:
            return int(main_mod._write_annotations(project_id, ann, server_state=True))
    with _FALLBACK_ANN_LOCK:
        ann["schema"] = _ANN_SCHEMA
        ann["project_id"] = project_id
        rec = store.get_project(project_id) or {}
        project_scope.assign_condition_packages(
            rec,
            [c for c in ann.get("conditions") or [] if isinstance(c, dict) and not c.get("work_package_id")],
        )
        p = _ann_path(project_id)
        prev_rev = 0
        if p.exists():
            prev = store.read_record(p, project_id, label="takeoff (annotations.json)")
            prev_rev = int(prev.get("rev") or 0)
        rev = prev_rev + 1
        ann["rev"] = rev
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, json.dumps(ann, ensure_ascii=False).encode("utf-8"), before_replace=store.keep_previous_save)
        return rev


# ── iSystem stable price_key generators (1:1 with mep_commercial.dart) ────────


def mech_pipe_key(
    service: str,
    kind: str,
    diameter_mm: int,
    *,
    material: str = "",
    width_mm: int | None = None,
    height_mm: int | None = None,
) -> str:
    rect = width_mm is not None and height_mm is not None
    if not material and not rect:
        return f"{MECH_PRICE_KEY_PREFIX}pipe:{service}:{kind}:{int(diameter_mm)}"
    size = f"{int(width_mm)}x{int(height_mm)}" if rect else f"{int(diameter_mm)}"
    mat = material if material else "-"
    return f"{MECH_PRICE_KEY_PREFIX}pipe:{service}:{kind}:{mat}:{size}"


def mech_fitting_key(
    service: str,
    fitting_type: str,
    diameter_mm: int,
    *,
    material: str = "",
    width_mm: int | None = None,
    height_mm: int | None = None,
) -> str:
    rect = width_mm is not None and height_mm is not None
    if not material and not rect:
        return f"{MECH_PRICE_KEY_PREFIX}fitting:{service}:{fitting_type}:{int(diameter_mm)}"
    size = f"{int(width_mm)}x{int(height_mm)}" if rect else f"{int(diameter_mm)}"
    mat = material if material else "-"
    return f"{MECH_PRICE_KEY_PREFIX}fitting:{service}:{fitting_type}:{mat}:{size}"


def mech_component_key(service: str, component: str, size_label: str = "") -> str:
    sz = size_label if size_label else "-"
    return f"{MECH_PRICE_KEY_PREFIX}component:{service}:{component}:{sz}"


def mech_equipment_key(component: str, duty: str = "") -> str:
    dt = duty if duty else "-"
    return f"{MECH_PRICE_KEY_PREFIX}equipment:{component}:{dt}"


def costbook_item_id_for_price_key(price_key: str) -> str:
    """Deterministic [a-z0-9]{20} costbook item ID for an iSystem price_key."""
    digest = hashlib.sha256(f"isystem_price_key:{price_key}".encode("utf-8")).hexdigest()[:17]
    return f"mep{digest}"


def _service_csi_pipe_fitting(service: str) -> str:
    if service in _FIRE_SERVICES:
        return "21 13 00"
    if service in _WATER_SERVICES:
        return "22 11 00"
    if service in _DRAIN_STORM_SERVICES:
        return "22 13 00"
    if service in _HVAC_SERVICES:
        return "23 31 00"
    return "22 11 00"


def _component_csi(service: str, component: str, equipment: bool = False) -> str:
    if service in _FIRE_SERVICES or component in _FIRE_COMPONENTS:
        return "21 13 00"
    if service in _HVAC_SERVICES or component in _HVAC_COMPONENTS:
        return "23 31 00"
    if equipment or component in _PLUMBING_EQUIPMENT_COMPONENTS:
        return "22 40 00"
    if service in _DRAIN_STORM_SERVICES or component in ("roofDrain", "floorDrain", "cleanout"):
        return "22 13 00"
    return "22 11 00"


def _electrical_csi(category: str, price_key: str, description: str) -> str:
    cat = (category or "").lower()
    pk = (price_key or "").lower()
    desc = (description or "").lower()
    if cat in ("enclosure", "busbar") or any(
        tok in pk for tok in ("elec:enclosure", "elec:busbar", "elec:neutral-bar", "elec:pe-bar")
    ):
        return "26 24 16"
    if cat == "breaker" and "incomer" in desc:
        return "26 24 16"
    if "panel" in pk or "switchboard" in desc:
        return "26 24 16"
    return "26 05 19"


def _electrical_unit(category: str, price_key: str, description: str, stated_unit: str | None = None) -> str:
    if stated_unit:
        return str(stated_unit).strip().lower()
    cat = (category or "").lower()
    pk = (price_key or "")
    pk_low = pk.lower()
    desc_low = (description or "").lower()
    if cat == "cable" or pk_low.startswith("elec:cable:") or "earthing:conductor" in pk_low or "containment:" in pk_low:
        return "m"
    if re.match(r"^(?:NYY|NYM|NYAF|NYFGbY|N2XSY|N2XY|FRC|BC)[-_]", pk, re.IGNORECASE):
        return "m"
    if desc_low.startswith("cable ") and "lug" not in desc_low and "gland" not in desc_low:
        return "m"
    return "ea"


def _component_description(service: str, component: str) -> str:
    svc = _SERVICE_LABELS.get(service, service or "MEP")
    comp = _COMPONENT_LABELS.get(component, component)
    svc_words = svc.split()
    comp_words = comp.split()
    if len(comp_words) > 1 and svc_words and svc_words[-1].lower() == comp_words[0].lower():
        return f"{svc} {' '.join(comp_words[1:])}"
    return f"{svc} {comp}"


def infer_price_key_metadata(price_key: str) -> dict[str, str]:
    """Infer default human name, unit ('m' or 'ea'), and CSI code from an iSystem price_key."""
    pk = str(price_key).strip()
    if pk.startswith("mech:pipe:"):
        parts = pk.split(":")
        # mech:pipe:<svc>:<kind>:<mat>:<size> or mech:pipe:<svc>:<kind>:<mm>
        svc = parts[2] if len(parts) > 2 else "coldWater"
        kind = parts[3] if len(parts) > 3 else "run"
        if len(parts) >= 6:
            mat, size = parts[4], parts[5]
        else:
            mat, size = "", (parts[4] if len(parts) > 4 else "")
        svc_label = _SERVICE_LABELS.get(svc, svc)
        is_air = svc in _HVAC_SERVICES
        noun = "duct" if is_air else "pipe"
        sz_disp = size if "x" in size else (f"Ø{size}" if is_air else f"DN{size}")
        mat_disp = f" {mat}" if mat and mat != "-" else ""
        return {
            "name": f"{svc_label}{mat_disp} {noun} {sz_disp} ({kind})",
            "unit": "m",
            "csi_code": _service_csi_pipe_fitting(svc),
        }
    if pk.startswith("mech:fitting:"):
        parts = pk.split(":")
        svc = parts[2] if len(parts) > 2 else "coldWater"
        ftype = parts[3] if len(parts) > 3 else "elbow"
        if len(parts) >= 6:
            mat, size = parts[4], parts[5]
        else:
            mat, size = "", (parts[4] if len(parts) > 4 else "")
        svc_label = _SERVICE_LABELS.get(svc, svc)
        is_air = svc in _HVAC_SERVICES
        sz_disp = size if "x" in size else (f"Ø{size}" if is_air else f"DN{size}")
        mat_disp = f" {mat}" if mat and mat != "-" else ""
        return {
            "name": f"{svc_label}{mat_disp} {ftype} {sz_disp}",
            "unit": "ea",
            "csi_code": _service_csi_pipe_fitting(svc),
        }
    if pk.startswith("mech:component:"):
        parts = pk.split(":")
        svc = parts[2] if len(parts) > 2 else "coldWater"
        comp = parts[3] if len(parts) > 3 else "component"
        size = parts[4] if len(parts) > 4 else "-"
        base = _component_description(svc, comp)
        name = f"{base} {size}" if size and size != "-" else base
        return {
            "name": name,
            "unit": "ea",
            "csi_code": _component_csi(svc, comp, equipment=False),
        }
    if pk.startswith("mech:equipment:"):
        parts = pk.split(":", 3)
        comp = parts[2] if len(parts) > 2 else "pump"
        duty = parts[3] if len(parts) > 3 else "-"
        comp_label = _COMPONENT_LABELS.get(comp, comp)
        name = f"{comp_label} ({duty})" if duty and duty != "-" else comp_label
        svc = "duct" if comp in _HVAC_COMPONENTS else "coldWater"
        return {
            "name": name,
            "unit": "ea",
            "csi_code": _component_csi(svc, comp, equipment=True),
        }
    if pk.startswith("mech:consumable:"):
        kind = pk.split(":", 2)[2]
        if "cement" in kind:
            return {"name": "PVC solvent cement (1 L tin)", "unit": "ea", "csi_code": "22 13 00"}
        if "sealant" in kind:
            return {"name": "Duct joint sealant (300 ml cartridge)", "unit": "ea", "csi_code": "23 31 00"}
        return {"name": "PTFE thread-seal tape roll", "unit": "ea", "csi_code": "21 13 00"}

    # Electrical price keys or vendor SKUs
    unit = _electrical_unit("", pk, pk)
    csi_code = _electrical_csi("", pk, pk)
    return {
        "name": f"Electrical item {pk}",
        "unit": unit,
        "csi_code": csi_code,
    }


# ── Extracting normalized BOM rows from MepSolveResult or dict ────────────────


def _get_field(obj: Any, *names: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, Mapping):
        for n in names:
            if n in obj and obj[n] is not None:
                return obj[n]
        return default
    for n in names:
        if hasattr(obj, n):
            val = getattr(obj, n)
            if val is not None:
                return val
    return default


def _length_meters(val: Any) -> float:
    if val is None:
        return 0.0
    if hasattr(val, "meters"):
        return float(val.meters)
    return float(val)


def extract_bom_rows(solve_result: Any) -> list[dict[str, Any]]:
    """Extract and group all solved BOM lines into normalized discipline rows keyed by (csi_code, price_key)."""
    raw = solve_result.to_dict() if hasattr(solve_result, "to_dict") and callable(solve_result.to_dict) else solve_result
    bom_container = _get_field(solve_result, "bom", default=None) or (
        raw.get("bom") if isinstance(raw, Mapping) else None
    )

    mech_lines = (
        _get_field(solve_result, "mechanical_bom", "mechanicalBom", "pipes_bom")
        or _get_field(bom_container, "mechanical_bom", "mechanicalBom", "lines", "pipes")
        or []
    )
    fitting_lines = (
        _get_field(solve_result, "fittings_bom", "fittingsBom", "fittings")
        or _get_field(bom_container, "fittings_bom", "fittingsBom", "fittings")
        or []
    )
    component_lines = (
        _get_field(solve_result, "component_takeoff", "componentTakeoff", "components_bom")
        or _get_field(bom_container, "component_takeoff", "componentTakeoff", "components")
        or []
    )
    equipment_lines = (
        _get_field(solve_result, "equipment_takeoff", "equipmentTakeoff", "equipment_bom")
        or _get_field(bom_container, "equipment_takeoff", "equipmentTakeoff", "equipment")
        or []
    )
    consumables = (
        _get_field(solve_result, "consumables_bom", "consumablesBom", "consumables")
        or _get_field(bom_container, "consumables_bom", "consumablesBom", "consumables")
    )

    elec_container = _get_field(solve_result, "electrical", default=None) or (
        raw.get("electrical") if isinstance(raw, Mapping) else None
    )
    elec_lines = (
        _get_field(solve_result, "electrical_bom", "electricalBom")
        or _get_field(elec_container, "electrical_bom", "electricalBom", "bom")
        or []
    )
    if hasattr(elec_lines, "lines"):
        elec_lines = elec_lines.lines
    elif isinstance(elec_lines, Mapping) and "lines" in elec_lines:
        elec_lines = elec_lines["lines"]

    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    has_fire_pipes = False

    def _accumulate(
        *,
        csi_code: str,
        price_key: str,
        item: str,
        unit: str,
        qty: float,
        how: str,
        provenance: dict[str, Any],
    ) -> None:
        if not math.isfinite(qty) or qty <= 0:
            return
        gkey = (csi_code, price_key)
        prev = grouped.get(gkey)
        if prev is None:
            grouped[gkey] = {
                "csi_code": csi_code,
                "price_key": price_key,
                "item": item,
                "unit": unit,
                "qty": round(float(qty), 4),
                "how": how,
                "provenance": copy.deepcopy(provenance),
            }
        else:
            prev["qty"] = round(float(prev["qty"]) + float(qty), 4)
            prev_prov = prev["provenance"]
            if "merged_count" in prev_prov:
                prev_prov["merged_count"] += 1
            else:
                prev_prov["merged_count"] = 2
            if provenance.get("variant") and provenance["variant"] not in prev_prov.get("variants", []):
                prev_prov.setdefault("variants", []).append(provenance["variant"])

    # 1. Mechanical pipes & ducts
    for line in mech_lines:
        svc = _enum_val(_get_field(line, "service"))
        if svc in _FIRE_SERVICES:
            has_fire_pipes = True
        kind = _enum_val(_get_field(line, "kind", default="run"))
        diam = int(round(float(_get_field(line, "diameter_mm", "diameterMm", default=0))))
        w_mm = _get_field(line, "width_mm", "widthMm")
        h_mm = _get_field(line, "height_mm", "heightMm")
        w_int = int(round(float(w_mm))) if w_mm is not None else None
        h_int = int(round(float(h_mm))) if h_mm is not None else None
        material = str(_get_field(line, "material", default="") or "")
        length_m = _length_meters(_get_field(line, "total_length", "totalLength", "length_m", "lengthM", default=0.0))
        seg_count = int(_get_field(line, "segment_count", "segmentCount", default=1) or 1)
        pclass = str(_get_field(line, "pressure_class", "pressureClass", default="") or "")
        tag = str(_get_field(line, "tag", default="") or "")
        assumed = bool(_get_field(line, "assumed", default=False))
        unmeasured = int(_get_field(line, "unmeasured_segments", "unmeasuredSegments", default=0) or 0)

        pkey = mech_pipe_key(svc, kind, diam, material=material, width_mm=w_int, height_mm=h_int)
        if pclass:
            row_key = f"{pkey}:{pclass}"
        else:
            row_key = pkey

        is_air = svc in _HVAC_SERVICES
        size_label = (
            f"{w_int}x{h_int} mm"
            if (w_int is not None and h_int is not None)
            else (f"Ø{diam} mm" if is_air else f"DN{diam}")
        )
        svc_label = _SERVICE_LABELS.get(svc, svc)
        noun = "duct" if is_air else "pipe"
        mat_part = f" {material}" if material else ""
        pn_part = f" {pclass}" if pclass else ""
        assumed_part = " (assumed recirc return)" if assumed else ""
        desc = f"{svc_label}{mat_part} {noun} {size_label}{pn_part} ({kind}){assumed_part}"
        how = f"iSystem solved {svc_label.lower()} {kind}: {length_m:.2f} m across {seg_count} segment(s)" + (
            f" [{tag}]" if tag else ""
        )
        csi = _service_csi_pipe_fitting(svc)
        _accumulate(
            csi_code=csi,
            price_key=row_key,
            item=desc,
            unit="m",
            qty=length_m,
            how=how,
            provenance={
                "category": "duct" if is_air else "pipe",
                "base_price_key": pkey,
                "service": svc,
                "kind": kind,
                "diameter_mm": diam,
                "width_mm": w_int,
                "height_mm": h_int,
                "material": material,
                "pressure_class": pclass,
                "segment_count": seg_count,
                "tag": tag,
                "assumed": assumed,
                "unmeasured_segments": unmeasured,
            },
        )

    # 2. Mechanical fittings
    for fline in fitting_lines:
        svc = _enum_val(_get_field(fline, "service"))
        ftype = _enum_val(_get_field(fline, "type", "fitting"))
        diam = int(round(float(_get_field(fline, "diameter_mm", "diameterMm", default=0))))
        w_mm = _get_field(fline, "width_mm", "widthMm")
        h_mm = _get_field(fline, "height_mm", "heightMm")
        w_int = int(round(float(w_mm))) if w_mm is not None else None
        h_int = int(round(float(h_mm))) if h_mm is not None else None
        material = str(_get_field(fline, "material", default="") or "")
        count = int(_get_field(fline, "count", default=0) or 0)
        pkey = mech_fitting_key(svc, ftype, diam, material=material, width_mm=w_int, height_mm=h_int)

        is_air = svc in _HVAC_SERVICES
        size_label = (
            f"{w_int}x{h_int} mm"
            if (w_int is not None and h_int is not None)
            else (f"Ø{diam} mm" if is_air else f"DN{diam}")
        )
        svc_label = _SERVICE_LABELS.get(svc, svc)
        mat_part = f" {material}" if material else ""
        desc = f"{svc_label}{mat_part} {ftype} {size_label}"
        how = f"iSystem topology fitting takeoff: {count} × {ftype} ({size_label})"
        _accumulate(
            csi_code=_service_csi_pipe_fitting(svc),
            price_key=pkey,
            item=desc,
            unit="ea",
            qty=float(count),
            how=how,
            provenance={
                "category": "fitting",
                "service": svc,
                "fitting_type": ftype,
                "diameter_mm": diam,
                "width_mm": w_int,
                "height_mm": h_int,
                "material": material,
            },
        )

    # 3. Drawn components & scheduled equipment
    for cline in [*component_lines, *equipment_lines]:
        svc = _enum_val(_get_field(cline, "service"))
        comp = _enum_val(_get_field(cline, "component"))
        size_label = str(_get_field(cline, "size_label", "sizeLabel", default="") or "")
        count = int(_get_field(cline, "count", default=0) or 0)
        is_eq = bool(_get_field(cline, "equipment", default=False)) or comp in _PLUMBING_EQUIPMENT_COMPONENTS or comp in {
            "ahu", "fcu", "supplyFan", "exhaustFan", "acCassette", "acSplitWall", "acDucted"
        }
        variant = str(_get_field(cline, "variant", default="") or "")
        assumed = bool(_get_field(cline, "assumed", default=False))

        if is_eq:
            pkey = mech_equipment_key(comp, size_label)
            comp_label = _COMPONENT_LABELS.get(comp, comp)
            desc = f"{comp_label} ({size_label})" if size_label else comp_label
        else:
            pkey = mech_component_key(svc, comp, size_label)
            base_desc = _component_description(svc, comp)
            desc = f"{base_desc} {size_label}" if size_label else base_desc
        if assumed:
            desc += " (assumed)"

        how = f"iSystem {'equipment' if is_eq else 'component'} takeoff: {count} EA" + (
            f" ({variant})" if variant else ""
        )
        csi = _component_csi(svc, comp, equipment=is_eq)
        prov: dict[str, Any] = {
            "category": "equipment" if is_eq else "component",
            "service": svc,
            "component": comp,
            "size_label": size_label,
            "assumed": assumed,
        }
        if variant:
            prov["variant"] = variant
            prov["variants"] = [variant]
        _accumulate(
            csi_code=csi,
            price_key=pkey,
            item=desc,
            unit="ea",
            qty=float(count),
            how=how,
            provenance=prov,
        )

    # 4. Jointing consumables
    if consumables is not None:
        cans = int(_get_field(consumables, "pvc_cement_cans", "pvcCementCans", default=0) or 0)
        solvent_joints = int(_get_field(consumables, "solvent_joints", "solventJoints", default=0) or 0)
        cement_ml = float(_get_field(consumables, "pvc_cement_ml", "pvcCementMl", default=0.0) or 0.0)
        if cans > 0:
            _accumulate(
                csi_code="22 13 00",
                price_key="mech:consumable:pvc_cement_can",
                item="PVC solvent cement (1 L tin) [VERIFY]",
                unit="ea",
                qty=float(cans),
                how=f"iSystem consumables: {solvent_joints} solvent-weld joint(s), {cement_ml:.1f} ml -> {cans} × 1 L tin(s)",
                provenance={
                    "category": "consumable",
                    "solvent_joints": solvent_joints,
                    "pvc_cement_ml": round(cement_ml, 2),
                    "verify": True,
                },
            )

        cartridges = int(_get_field(consumables, "duct_sealant_cartridges", "ductSealantCartridges", default=0) or 0)
        seal_m = float(_get_field(consumables, "duct_seal_metres", "ductSealMetres", default=0.0) or 0.0)
        if cartridges > 0:
            _accumulate(
                csi_code="23 31 00",
                price_key="mech:consumable:duct_sealant_cartridge",
                item="Duct joint sealant (300 ml cartridge) [VERIFY]",
                unit="ea",
                qty=float(cartridges),
                how=f"iSystem consumables: {seal_m:.2f} m duct seam -> {cartridges} × 300 ml cartridge(s)",
                provenance={
                    "category": "consumable",
                    "duct_seal_metres": round(seal_m, 2),
                    "verify": True,
                },
            )

        tape_rolls = int(_get_field(consumables, "thread_tape_rolls", "threadTapeRolls", default=0) or 0)
        threaded_joints = int(_get_field(consumables, "threaded_joints", "threadedJoints", default=0) or 0)
        if tape_rolls > 0:
            tape_csi = "21 13 00" if has_fire_pipes else "22 11 00"
            _accumulate(
                csi_code=tape_csi,
                price_key="mech:consumable:thread_tape_roll",
                item="PTFE thread-seal tape roll [VERIFY]",
                unit="ea",
                qty=float(tape_rolls),
                how=f"iSystem consumables: {threaded_joints} threaded joint(s) -> {tape_rolls} × PTFE tape roll(s)",
                provenance={
                    "category": "consumable",
                    "threaded_joints": threaded_joints,
                    "verify": True,
                },
            )

    # 5. Electrical PUIL BOM lines
    for eline in elec_lines:
        desc = str(_get_field(eline, "description", default="") or "").strip()
        cat = _enum_val(_get_field(eline, "category", default="accessory"))
        sku = _get_field(eline, "sku")
        pkey = str(_get_field(eline, "price_key", "priceKey") or sku or f"elec:{cat}:{desc[:40]}")
        qty = float(_get_field(eline, "qty", "quantity", default=0.0) or 0.0)
        runs = int(_get_field(eline, "runs", default=1) or 1)
        stated_unit = _get_field(eline, "unit")
        ka_short = bool(_get_field(eline, "breaking_capacity_short", "breakingCapacityShort", default=False))
        substituted = bool(_get_field(eline, "device_substituted", "deviceSubstituted", default=False))

        unit = _electrical_unit(cat, pkey, desc, stated_unit)
        csi = _electrical_csi(cat, pkey, desc)
        how = f"iSystem PUIL electrical BOM ({cat}): {qty:g} {unit.upper()} across {runs} circuit/panel run(s)"
        _accumulate(
            csi_code=csi,
            price_key=pkey,
            item=desc or f"Electrical {cat} ({pkey})",
            unit=unit,
            qty=qty,
            how=how,
            provenance={
                "category": f"electrical_{cat}",
                "sku": sku,
                "runs": runs,
                "breaking_capacity_short": ka_short,
                "device_substituted": substituted,
            },
        )

    return list(grouped.values())


# ── Condition & Buildup Reconciliation ────────────────────────────────────────


def _costbook_lookup_by_price_key() -> dict[str, dict[str, Any]]:
    """Map iSystem price_key -> costbook item row for automatic cost_item_ref binding."""
    book = costbook.load_for_pricing()
    items = book.get("items") or {}
    out: dict[str, dict[str, Any]] = {}
    for item_id, item in items.items():
        if not isinstance(item, Mapping):
            continue
        code = str(item.get("code") or "").strip()
        if code:
            out[code] = dict(item)
        for alias in item.get("aliases") or []:
            a = str(alias or "").strip()
            if a and a not in out:
                out[a] = dict(item)
        out[item_id] = dict(item)
    return out


def _find_or_build_discipline_condition(
    conditions: list[dict[str, Any]],
    spec: DisciplineSpec,
    record: Mapping[str, Any],
) -> tuple[dict[str, Any], bool]:
    """Find an existing discipline Condition by finish_tag or mep_csi_code, else create one."""
    for cond in conditions:
        if not isinstance(cond, dict):
            continue
        if str(cond.get("finish_tag") or "").strip().upper() == spec.finish_tag.upper():
            return cond, False
        if str(cond.get("mep_csi_code") or "").strip() == spec.csi_code:
            return cond, False

    work_package_id = ""
    if "work_packages" in record:
        ctx = project_scope.projection(dict(record))
        pkgs = ctx["work_packages"]
        match = next(
            (p for p in pkgs if spec.trade in (p.get("trade"), p.get("suite_id"))),
            None,
        ) or next(
            (p for p in pkgs if p.get("id") == "general" or p.get("trade") == "general"),
            None,
        ) or (pkgs[0] if pkgs else None)
        if match is not None:
            work_package_id = match["id"]

    cond_hash = hashlib.sha256(f"mep_condition:{spec.csi_code}".encode("utf-8")).hexdigest()[:8]
    new_cond: dict[str, Any] = {
        "id": f"cnd-mep-{cond_hash}",
        "finish_tag": spec.finish_tag,
        "description": spec.description,
        "trade": spec.trade,
        "cost_code": spec.csi_code,
        "mep_csi_code": spec.csi_code,
        "work_package_id": work_package_id,
        "measure_kind": spec.measure_kind,
        "params": {"csi_code": spec.csi_code, "csi_title": spec.csi_title},
        "parameter_metadata": {},
        "flooring_type": "unknown",
        "color": spec.color,
        "fill": spec.color,
        "hatch": "grid",
        "multiplier": 1,
        "created_via": ROW_METHOD,
        "buildup": [],
    }
    conditions.append(new_cond)
    return new_cond, True


def push_bom_to_estimate(
    project_id: str,
    solve_result: Any,
    *,
    propose: bool = False,
    actor: str = AGENT_ACTOR,
) -> dict[str, Any]:
    """Project solved iSystem BOM onto OpenTakeoff Conditions as idempotent pending buildup rows.

    When ``propose=False``, returns a non-mutating dry-run preview ``{propose, added, updated, patched, unchanged,
    withdrawn, rows, conditions, rev}``.
    When ``propose=True``, persists atomically under ``project_write_lock(project_id)``.
    """
    rows = extract_bom_rows(solve_result)
    rows_by_csi: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        rows_by_csi.setdefault(r["csi_code"], []).append(r)

    cb_index = _costbook_lookup_by_price_key()
    ts = datetime.now(timezone.utc).isoformat()
    ts36 = _b36(int(datetime.now(timezone.utc).timestamp() * 1000))

    added: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    patched: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    withdrawn: list[dict[str, Any]] = []
    no_longer_figured: list[dict[str, Any]] = []
    condition_summaries: list[dict[str, Any]] = []

    def _apply_on_annotations(ann: dict[str, Any], record: Mapping[str, Any]) -> bool:
        conds = ann.setdefault("conditions", [])
        dirty = False
        row_seq = 0

        for csi_code, spec in DISCIPLINES.items():
            wanted_rows = rows_by_csi.get(csi_code, [])
            existing_cond = next(
                (
                    c for c in conds
                    if isinstance(c, dict)
                    and (
                        str(c.get("finish_tag") or "").strip().upper() == spec.finish_tag.upper()
                        or str(c.get("mep_csi_code") or "").strip() == csi_code
                    )
                ),
                None,
            )
            if not wanted_rows and existing_cond is None:
                continue

            if existing_cond is None:
                cond, created = _find_or_build_discipline_condition(conds, spec, record)
                if created:
                    dirty = True
            else:
                cond = existing_cond

            buildup: list[dict[str, Any]] = cond.setdefault("buildup", [])
            mine: dict[str, dict[str, Any]] = {
                str((r.get("source") or {}).get("row")): r
                for r in buildup
                if isinstance(r, dict) and (r.get("source") or {}).get("method") == ROW_METHOD
            }

            cond_added, cond_updated, cond_patched, cond_unchanged, cond_withdrawn = 0, 0, 0, 0, 0

            for r in wanted_rows:
                row_seq += 1
                pkey = r["price_key"]
                qty = float(r["qty"])
                base_pkey = r["provenance"].get("base_price_key") or pkey
                cb_item = (
                    cb_index.get(pkey)
                    or cb_index.get(base_pkey)
                    or cb_index.get(costbook_item_id_for_price_key(pkey))
                    or cb_index.get(costbook_item_id_for_price_key(base_pkey))
                )
                cost_item_ref = cb_item["id"] if cb_item else None
                unit_price = cb_item.get("unit_cost") if cb_item else None
                r["cost_item_ref"] = cost_item_ref
                r["unit_cost"] = unit_price

                source_payload: dict[str, Any] = {
                    "method": ROW_METHOD,
                    "suite": spec.suite,
                    "tool": "mep_push_estimate",
                    "row": pkey,
                    "price_key": pkey,
                    "csi_code": csi_code,
                    "how": r["how"],
                    "provenance": r["provenance"],
                    "figured_ts": ts,
                }

                old = mine.get(pkey)
                if old is None:
                    bkey = f"bld-{ts36}-{_b36(row_seq)}"
                    new_row: dict[str, Any] = {
                        "key": bkey,
                        "item": r["item"],
                        "code": pkey,
                        "cost_code": csi_code,
                        "role": "material",
                        "unit": r["unit"],
                        "basis": "manual",
                        "manual_qty": qty,
                        "waste_pct": 0.0,
                        "waste_src": "condition",
                        "waste_note": "Engineered MEP BOM quantity from iSystem solver.",
                        "spec": r["how"][:300],
                        "src": "agent",
                        "source": source_payload,
                        "origin": {
                            "method": ROW_METHOD,
                            "actor": actor,
                            "reviewed": False,
                            "proposed_ts": ts,
                            "op": "add",
                            "by": ROW_METHOD,
                        },
                    }
                    if cost_item_ref:
                        new_row["cost_item_ref"] = cost_item_ref
                    if unit_price is not None:
                        new_row["unit_cost"] = unit_price
                    buildup.append(new_row)
                    entry = {
                        "key": bkey,
                        "condition": cond["finish_tag"],
                        "csi_code": csi_code,
                        "row": pkey,
                        "item": r["item"],
                        "qty": qty,
                        "unit": r["unit"],
                        "cost_item_ref": cost_item_ref,
                    }
                    added.append(entry)
                    cond_added += 1
                    dirty = True
                    continue

                origin = old.get("origin") or {}
                reviewed = origin.get("reviewed")
                op = origin.get("op")

                # Pending newly added row -> update in place if changed, else unchanged
                if reviewed is False and op in (None, "add"):
                    same_qty = math.isclose(float(old.get("manual_qty") or 0.0), qty, rel_tol=0.0, abs_tol=1e-6)
                    same_item = old.get("item") == r["item"] and old.get("unit") == r["unit"]
                    same_ref = (old.get("cost_item_ref") or None) == cost_item_ref
                    if same_qty and same_item and same_ref:
                        unchanged.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "qty": qty,
                            "unit": r["unit"],
                        })
                        cond_unchanged += 1
                    else:
                        prev_qty = old.get("manual_qty")
                        old.update({
                            "item": r["item"],
                            "code": pkey,
                            "cost_code": csi_code,
                            "unit": r["unit"],
                            "manual_qty": qty,
                            "spec": r["how"][:300],
                            "source": source_payload,
                        })
                        if cost_item_ref:
                            old["cost_item_ref"] = cost_item_ref
                        if unit_price is not None:
                            old["unit_cost"] = unit_price
                        updated.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "from": prev_qty,
                            "qty": qty,
                            "unit": r["unit"],
                        })
                        cond_updated += 1
                        dirty = True
                # Pending patch on an already-accepted row -> update patch or clear if reverted to accepted qty
                elif reviewed is False and op == "patch":
                    patch_obj = origin.get("patch") or {}
                    patched_qty = float(patch_obj.get("manual_qty") or 0.0)
                    accepted_qty = float(old.get("manual_qty") or 0.0)
                    if math.isclose(accepted_qty, qty, rel_tol=0.0, abs_tol=1e-6):
                        old["origin"] = {"method": ROW_METHOD, "actor": actor, "reviewed": True}
                        updated.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "qty": qty,
                            "unit": r["unit"],
                        })
                        cond_updated += 1
                        dirty = True
                    elif math.isclose(patched_qty, qty, rel_tol=0.0, abs_tol=1e-6):
                        unchanged.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "qty": qty,
                            "unit": r["unit"],
                        })
                        cond_unchanged += 1
                    else:
                        old["origin"] = {
                            "method": ROW_METHOD,
                            "actor": actor,
                            "reviewed": False,
                            "proposed_ts": ts,
                            "op": "patch",
                            "patch": {"manual_qty": qty, "spec": r["how"][:300]},
                            "by": ROW_METHOD,
                        }
                        patched.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "from": accepted_qty,
                            "to": qty,
                            "unit": r["unit"],
                        })
                        cond_patched += 1
                        dirty = True
                # Accepted row (reviewed is True or origin cleared) -> unchanged if equal, else pending patch
                else:
                    accepted_qty = float(old.get("manual_qty") or 0.0)
                    same_ref = (old.get("cost_item_ref") or None) == cost_item_ref
                    if cost_item_ref and not same_ref:
                        old["cost_item_ref"] = cost_item_ref
                        if unit_price is not None:
                            old["unit_cost"] = unit_price
                        dirty = True
                    if math.isclose(accepted_qty, qty, rel_tol=0.0, abs_tol=1e-6):
                        unchanged.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "qty": qty,
                            "unit": r["unit"],
                        })
                        cond_unchanged += 1
                    else:
                        old["origin"] = {
                            "method": ROW_METHOD,
                            "actor": actor,
                            "reviewed": False,
                            "proposed_ts": ts,
                            "op": "patch",
                            "patch": {"manual_qty": qty, "spec": r["how"][:300]},
                            "by": ROW_METHOD,
                        }
                        patched.append({
                            "key": old.get("key"),
                            "condition": cond["finish_tag"],
                            "csi_code": csi_code,
                            "row": pkey,
                            "item": r["item"],
                            "from": accepted_qty,
                            "to": qty,
                            "unit": r["unit"],
                        })
                        cond_patched += 1
                        dirty = True

            # Reconcile stale isystem_mep_v1 rows on this condition (never touch manual rows!)
            wanted_keys = {r["price_key"] for r in wanted_rows}
            stale_mine = {k: r for k, r in mine.items() if k not in wanted_keys}
            to_drop_keys: set[str] = set()
            for pkey, stale_row in stale_mine.items():
                st_origin = stale_row.get("origin") or {}
                if st_origin.get("reviewed") is False and st_origin.get("op") in (None, "add"):
                    to_drop_keys.add(str(stale_row.get("key")))
                    withdrawn.append({
                        "key": stale_row.get("key"),
                        "condition": cond["finish_tag"],
                        "csi_code": csi_code,
                        "row": pkey,
                        "item": stale_row.get("item"),
                    })
                    cond_withdrawn += 1
                    dirty = True
                else:
                    no_longer_figured.append({
                        "key": stale_row.get("key"),
                        "condition": cond["finish_tag"],
                        "csi_code": csi_code,
                        "row": pkey,
                        "item": stale_row.get("item"),
                    })
            if to_drop_keys:
                buildup[:] = [r for r in buildup if str(r.get("key")) not in to_drop_keys]

            condition_summaries.append({
                "condition_id": cond.get("id"),
                "finish_tag": cond.get("finish_tag"),
                "csi_code": csi_code,
                "trade": cond.get("trade"),
                "added": cond_added,
                "updated": cond_updated,
                "patched": cond_patched,
                "unchanged": cond_unchanged,
                "withdrawn": cond_withdrawn,
                "total_buildup_rows": len(buildup),
            })

        return dirty

    if not propose:
        ann_copy = copy.deepcopy(read_project_annotations(project_id))
        record = store.get_project(project_id) or {}
        _apply_on_annotations(ann_copy, record)
        return {
            "propose": False,
            "status": "preview",
            "added": added,
            "updated": updated,
            "patched": patched,
            "unchanged": unchanged,
            "withdrawn": withdrawn,
            "no_longer_figured": no_longer_figured,
            "rows": rows,
            "conditions": condition_summaries,
            "proposed_count": len(added) + len(updated) + len(patched),
            "rev": ann_copy.get("rev", 0),
        }

    with project_write_lock(project_id):
        ann = copy.deepcopy(read_project_annotations(project_id))
        record = store.get_project(project_id) or {}
        dirty = _apply_on_annotations(ann, record)
        rev = _write_project_annotations_locked(project_id, ann) if dirty else int(ann.get("rev") or 0)

    return {
        "propose": True,
        "status": "done" if (added or updated or patched or withdrawn) else "unchanged",
        "added": added,
        "updated": updated,
        "patched": patched,
        "unchanged": unchanged,
        "withdrawn": withdrawn,
        "no_longer_figured": no_longer_figured,
        "rows": rows,
        "conditions": condition_summaries,
        "proposed_count": len(added) + len(updated) + len(patched),
        "rev": rev,
    }


# ── iSystem price_key -> OpenTakeoff Costbook Importer ────────────────────────


def _parse_price_amount(raw_val: Any, currency: str) -> float:
    """Parse numeric or formatted IDR / USD currency strings into a non-negative finite float."""
    if isinstance(raw_val, bool) or raw_val is None:
        raise ValueError("Unit price must be a non-negative number")
    if isinstance(raw_val, (int, float)):
        val = float(raw_val)
        if not math.isfinite(val) or val < 0:
            raise ValueError(f"Unit price must be finite and >= 0 (got {raw_val!r})")
        return val

    s = str(raw_val).strip()
    if not s:
        raise ValueError("Unit price cannot be empty")
    code = currency.upper()
    if code == "IDR":
        s = re.sub(r"^(?:rp\.?|idr)\s*", "", s, flags=re.IGNORECASE).strip()
        # Indonesian dot-thousands + comma-decimal ("1.181.250" or "3.703,68")
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
            s = s.replace(".", "")
    else:
        s = re.sub(r"^(?:usd|us\$|\$)\s*", "", s, flags=re.IGNORECASE).strip()
        s = s.replace(",", "")

    val = float(decimal(s, negative=False))
    return val


def _ensure_csi_cost_codes(needed_csi_codes: set[str], by: str = "") -> dict[str, str]:
    """Ensure every needed CSI MasterFormat code exists in costbook['cost_codes']; return {csi_code -> cost_code_id}."""
    import trade_catalog

    book = costbook.load()
    by_code: dict[str, str] = {
        str(row.get("code") or "").strip(): cid
        for cid, row in (book.get("cost_codes") or {}).items()
        if isinstance(row, Mapping)
    }
    for csi in sorted(needed_csi_codes):
        if not csi or csi in by_code:
            continue
        spec = DISCIPLINES.get(csi)
        title = spec.csi_title if spec else f"MEP CSI {csi}"
        trade_id = spec.trade if spec else "general"
        trade_label = trade_catalog.label_for(trade_id)
        cid = hashlib.sha256(f"cost-code:{trade_id}:{csi}".encode("utf-8")).hexdigest()[:12]
        if cid in (book.get("cost_codes") or {}):
            cid = hashlib.sha256(f"mep-cost-code:{csi}".encode("utf-8")).hexdigest()[:12]
        costbook.put(
            "cost_codes",
            cid,
            {"name": title, "code": csi, "parent_id": "", "trade": trade_label},
            by=by,
        )
        by_code[csi] = cid
    return by_code


def import_isystem_pricelist(
    prices: Mapping[str, Any] | Sequence[Mapping[str, Any]],
    *,
    currency: str = "IDR",
    exchange_rate_to_usd: float | None = None,
    vendor: str = "",
    by: str = "isystem_mep",
) -> dict[str, Any]:
    """Import iSystem ``price_key -> unit_price`` mappings (IDR or USD) into OpenTakeoff's company costbook.

    Accepts either:
      - a flat mapping ``{"mech:pipe:coldWater:run:PPR:25": 45000, "NYY-16:5C": 85000}``
      - or a list of dicts ``[{"price_key": "...", "unit_price": 45000, "name": "...", "unit": "m", "csi_code": "..."}]``

    If ``exchange_rate_to_usd`` is provided when ``currency == "IDR"`` (e.g. ``16000.0`` IDR per USD),
    ``unit_cost`` is converted to USD on storage while preserving the formatted IDR source figure; otherwise the numeric
    ``unit_price`` is stored directly in ``costbook`` ``items``.
    """
    curr = str(currency or "IDR").strip().upper()
    if curr not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported currency {currency!r}; expected one of {SUPPORTED_CURRENCIES}")
    if exchange_rate_to_usd is not None and (not math.isfinite(exchange_rate_to_usd) or exchange_rate_to_usd <= 0):
        raise ValueError("exchange_rate_to_usd must be a positive finite number")

    normalized_entries: list[dict[str, Any]] = []
    if isinstance(prices, Mapping):
        for raw_key, raw_val in prices.items():
            pk = str(raw_key or "").strip()
            if not pk:
                continue
            if isinstance(raw_val, Mapping):
                entry = {"price_key": pk, **raw_val}
            else:
                entry = {"price_key": pk, "unit_price": raw_val}
            normalized_entries.append(entry)
    elif isinstance(prices, Sequence) and not isinstance(prices, (str, bytes)):
        for row in prices:
            if not isinstance(row, Mapping):
                raise ValueError("Each pricelist row must be an object")
            pk = str(row.get("price_key") or row.get("key") or row.get("code") or row.get("sku") or "").strip()
            if not pk:
                raise ValueError("Each pricelist row requires price_key (or key/code/sku)")
            normalized_entries.append({**row, "price_key": pk})
    else:
        raise ValueError("prices must be a mapping or a list of pricelist entry objects")

    prepared: list[dict[str, Any]] = []
    needed_codes: set[str] = set()
    for entry in normalized_entries:
        pk = entry["price_key"]
        raw_price = (
            entry.get("unit_price")
            if "unit_price" in entry
            else entry.get("unit_cost", entry.get("price"))
        )
        amount = _parse_price_amount(raw_price, curr)
        stored_cost = (
            round(amount / float(exchange_rate_to_usd), 4)
            if (curr == "IDR" and exchange_rate_to_usd is not None)
            else round(amount, 4)
        )
        inferred = infer_price_key_metadata(pk)
        name = str(entry.get("name") or entry.get("description") or inferred["name"]).strip()[:200]
        unit = str(entry.get("unit") or inferred["unit"]).strip().lower() or "ea"
        csi_code = str(entry.get("csi_code") or entry.get("cost_code") or inferred["csi_code"]).strip()
        if csi_code:
            needed_codes.add(csi_code)
        aliases = [pk]
        for extra_alias in entry.get("aliases") or []:
            ea = str(extra_alias or "").strip()
            if ea and ea not in aliases:
                aliases.append(ea)
        prepared.append({
            "item_id": costbook_item_id_for_price_key(pk),
            "price_key": pk,
            "name": name,
            "unit": unit,
            "raw_amount": amount,
            "formatted_price": format_currency(amount, curr),
            "stored_unit_cost": stored_cost,
            "csi_code": csi_code,
            "vendor": str(entry.get("vendor") or vendor or "").strip(),
            "aliases": aliases,
        })

    code_id_map = _ensure_csi_cost_codes(needed_codes, by=by)
    existing_items = (costbook.load().get("items") or {})

    imported: list[dict[str, Any]] = []
    created_count = 0
    updated_count = 0
    for item in prepared:
        existed = item["item_id"] in existing_items
        payload: dict[str, Any] = {
            "name": item["name"],
            "code": item["price_key"],
            "aliases": item["aliases"],
            "category": "material",
            "unit": item["unit"],
            "unit_cost": item["stored_unit_cost"],
            "cost_code": code_id_map.get(item["csi_code"], item["csi_code"]),
            "vendor": item["vendor"],
            "taxable": True,
            "suggested_waste": 0,
        }
        saved = costbook.put("items", item["item_id"], payload, by=by)
        if existed:
            updated_count += 1
        else:
            created_count += 1
        imported.append({
            "id": saved["id"],
            "price_key": item["price_key"],
            "name": saved["name"],
            "unit": saved["unit"],
            "unit_price": item["raw_amount"],
            "formatted_price": item["formatted_price"],
            "stored_unit_cost": saved["unit_cost"],
            "csi_code": item["csi_code"],
            "action": "updated" if existed else "created",
        })

    stored_currency = "USD" if (curr == "IDR" and exchange_rate_to_usd is not None) else curr
    return {
        "currency": curr,
        "stored_currency": stored_currency,
        "exchange_rate_to_usd": exchange_rate_to_usd,
        "created": created_count,
        "updated": updated_count,
        "total": len(imported),
        "items": imported,
        "costbook_revision": costbook.revision(),
    }
