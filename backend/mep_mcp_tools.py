"""MCP & Assistant tools for iSystem Engineered MEP & Bidirectional IFC4 (22 tools).

Registered into ``agent_tools.TOOLS`` and exposed identically to the in-app
assistant and the ``opentakeoff-mcp`` server (``GET /api/mcp/tools`` and
``POST /api/mcp/tools/{name}``).

Tool groups:
  - Read (8): ``mep_get_summary``, ``mep_list_issues``, ``mep_list_clashes``,
    ``mep_get_panel_schedule``, ``mep_get_equipment_schedule``, ``mep_get_bom``,
    ``mep_get_riser_layout``, ``mep_get_electrical_sld``
  - Pencil Proposals (8): ``mep_propose_building_levels``, ``mep_propose_rooms``,
    ``mep_propose_network_runs``, ``mep_propose_elevation_offset``,
    ``mep_propose_electrical_panels``, ``mep_propose_from_takeoff``,
    ``mep_propose_from_plan_vectors``, ``mep_propose_bom_to_estimate``
  - Compute / BIM / Export (6): ``mep_solve``, ``mep_sync_electrical_duties``,
    ``mep_import_mechx``, ``mep_import_ifc``, ``mep_export_ifc``,
    ``mep_export_calc_report``
"""
from __future__ import annotations

import copy
import json
from typing import Any
from urllib.parse import quote


def _obj(props: dict[str, Any], required: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props,
        "required": list(required),
        "additionalProperties": False,
    }


_EXPECTED_REV = {
    "type": "integer",
    "minimum": 0,
    "description": "Optimistic MEP model revision from mep_get_summary; conflict returns 409",
}

_SERVICE_ENUM = [
    "coldWater",
    "hotWater",
    "drainage",
    "vent",
    "rainwater",
    "duct",
    "returnAir",
    "exhaust",
    "fireSprinkler",
    "fireHydrant",
]


TOOLS: list[dict[str, Any]] = [
    # ── 1-8: Read Tools (kind="read", method="GET") ─────────────────────────
    {
        "name": "mep_get_summary",
        "description": (
            "Read the project's engineered MEP model summary: revision, element counts "
            "(nodes, edges, rooms, panels, grids), pending pencil proposal count, building "
            "floors, sheet floor assignments, SI calibrations (meters_per_pixel), and "
            "engineered MEP suite descriptors."
        ),
        "input_schema": _obj({
            "include_elements": {
                "type": "boolean",
                "description": "true to include compact node/edge/room/panel/grid listings (default false)",
            },
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep",
        "kind": "read",
        "handler": "mep_get_summary",
    },
    {
        "name": "mep_list_issues",
        "description": (
            "List solved MEP engineering & compliance design issues (SNI, PUIL 2011, "
            "ASHRAE, NFPA 13/14) for the project, optionally filtered by severity, kind, "
            "or sheet_id."
        ),
        "input_schema": _obj({
            "severity": {"type": "string", "enum": ["critical", "warning", "info"]},
            "kind": {"type": "string", "maxLength": 80, "description": "filter by issue kind substring"},
            "sheet_id": {"type": "string", "maxLength": 200},
            "include_acknowledged": {"type": "boolean", "description": "default true"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/solve",
        "kind": "read",
        "handler": "mep_list_issues",
        "timeout": 60.0,
    },
    {
        "name": "mep_list_clashes",
        "description": (
            "Run 3D spatial clash & clearance detection across solved MEP pipe/duct runs "
            "(MEP-vs-MEP) and cached architectural/structural IFC obstacles "
            "(IfcBeam, IfcColumn, IfcSlab, IfcWall, IfcFooting). Returns witness coordinates, "
            "overlap_mm, clearance_mm, and DesignIssue items."
        ),
        "input_schema": _obj({
            "clearance_mm": {
                "type": "number",
                "minimum": 0,
                "maximum": 2000,
                "description": "minimum required 3D clearance margin in mm (default 0)",
            },
            "include_structure": {
                "type": "boolean",
                "description": "check against cached IFC structural obstacles (default true)",
            },
            "floor_index": {"type": "integer", "minimum": 0, "maximum": 200},
            "severity": {"type": "string", "enum": ["critical", "warning"]},
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/clashes",
        "kind": "read",
        "handler": "mep_list_clashes",
        "timeout": 60.0,
    },
    {
        "name": "mep_get_panel_schedule",
        "description": (
            "Read solved PUIL 2011 electrical panel schedules: connected & demand kW, "
            "feeder cables, incomer & branch breakers, cumulative voltage drop %, "
            "and short-circuit fault kA per panel and circuit."
        ),
        "input_schema": _obj({
            "panel_id": {"type": "string", "maxLength": 120, "description": "filter to one panel id"},
            "sync_duties": {"type": "boolean", "description": "sync mechanical equipment duties before reading (default false)"},
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/solve",
        "kind": "read",
        "handler": "mep_get_panel_schedule",
        "timeout": 60.0,
    },
    {
        "name": "mep_get_equipment_schedule",
        "description": (
            "Read solved MEP equipment & fixture schedule: pumps, booster sets, tanks, "
            "AHUs, FCUs, fans, water heaters, and solved duties (head, flow, power kW)."
        ),
        "input_schema": _obj({
            "discipline": {
                "type": "string",
                "enum": ["all", "water", "fire", "hvac", "plumbing"],
            },
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/solve",
        "kind": "read",
        "handler": "mep_get_equipment_schedule",
        "timeout": 60.0,
    },
    {
        "name": "mep_get_bom",
        "description": (
            "Read the grouped solved MEP Bill of Materials (pipes, ducts, fittings, valves, "
            "terminals, equipment, consumables, cables, breakers, switchboards) keyed by "
            "CSI MasterFormat division and stable iSystem price_key."
        ),
        "input_schema": _obj({
            "csi_code": {"type": "string", "maxLength": 20, "description": "e.g. '22 11 00', '23 31 00', '26 05 19'"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/solve",
        "kind": "read",
        "handler": "mep_get_bom",
        "timeout": 60.0,
    },
    {
        "name": "mep_get_riser_layout",
        "description": (
            "Read the computed schematic MEP riser diagram layout (nodes, columns, storey "
            "bands, tags, and vertical risers) for water, drainage, HVAC, or fire services."
        ),
        "input_schema": _obj({
            "riser_system": {
                "type": "string",
                "maxLength": 40,
                "description": "system filter or 'all' (default 'all')",
            },
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/solve",
        "kind": "read",
        "handler": "mep_get_riser_layout",
        "timeout": 60.0,
    },
    {
        "name": "mep_get_electrical_sld",
        "description": (
            "Read the computed PUIL 2011 electrical single-line diagram (SLD) schematic "
            "layout: source, main distribution boards, subpanels, feeders, and ratings."
        ),
        "input_schema": _obj({
            "sync_duties": {"type": "boolean", "description": "sync mechanical duties into SLD (default false)"},
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/solve",
        "kind": "read",
        "handler": "mep_get_electrical_sld",
        "timeout": 60.0,
    },

    # ── 9-16: Pencil Proposal Tools (kind="pencil") ─────────────────────────
    {
        "name": "mep_propose_building_levels",
        "description": (
            "Stage a reviewable pencil proposal for building storeys (floors, heights in m, "
            "ground_index), sheet-to-floor mapping, and mounting heights without silently "
            "discarding existing model data."
        ),
        "input_schema": _obj({
            "floors": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100,
                "items": _obj({
                    "name": {"type": "string", "minLength": 1, "maxLength": 80},
                    "height_m": {"type": "number", "exclusiveMinimum": 0, "maximum": 30},
                }, ["name", "height_m"]),
            },
            "ground_index": {"type": "integer", "minimum": 0, "maximum": 99},
            "sheet_floors": {
                "type": "object",
                "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 99},
                "description": "map of sheet_id -> 0-based floor index",
            },
            "ceiling_drop_m": {"type": "number", "minimum": 0, "maximum": 3},
            "fixture_height_m": {"type": "number", "minimum": 0, "maximum": 5},
            "expected_rev": _EXPECTED_REV,
        }),
        "method": "PUT",
        "path": "/api/projects/{project_id}/mep",
        "kind": "pencil",
        "handler": "mep_propose_building_levels",
    },
    {
        "name": "mep_propose_rooms",
        "description": (
            "Stage reviewable pencil RoomArea proposals (reviewed=false) on MEP sheets for "
            "SNI ventilation & cooling-load sizing. Preserves existing manual and accepted rooms."
        ),
        "input_schema": _obj({
            "rooms": {
                "type": "array",
                "minItems": 1,
                "maxItems": 500,
                "items": _obj({
                    "id": {"type": "string", "maxLength": 120},
                    "sheet_id": {"type": "string", "minLength": 1, "maxLength": 200},
                    "floor_index": {"type": "integer", "minimum": 0, "maximum": 99},
                    "ax": {"type": "number"},
                    "ay": {"type": "number"},
                    "bx": {"type": "number"},
                    "by": {"type": "number"},
                    "room_type": {"type": "string", "maxLength": 60},
                    "ceiling_height_m": {"type": "number", "exclusiveMinimum": 0, "maximum": 30},
                    "equipment_kind": {"type": "string", "enum": ["ahu", "fcu", "fan"]},
                    "name": {"type": "string", "maxLength": 120},
                }, ["sheet_id", "ax", "ay", "bx", "by"]),
            },
            "replace": {"type": "boolean", "description": "replace earlier unreviewed mcp_pencil rooms (default false)"},
            "expected_rev": _EXPECTED_REV,
        }, ["rooms"]),
        "method": "PUT",
        "path": "/api/projects/{project_id}/mep",
        "kind": "pencil",
        "handler": "mep_propose_rooms",
    },
    {
        "name": "mep_propose_network_runs",
        "description": (
            "Stage reviewable pencil MEP NetNodes and NetEdges (reviewed=false) for plumbing, "
            "HVAC, or fire-protection networks. Never overwrites manual or accepted items."
        ),
        "input_schema": _obj({
            "nodes": {
                "type": "array",
                "maxItems": 2000,
                "items": _obj({
                    "id": {"type": "string", "minLength": 1, "maxLength": 120},
                    "sheet_id": {"type": "string", "minLength": 1, "maxLength": 200},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "floor": {"type": "integer", "minimum": 0, "maximum": 99},
                    "role": {"type": "string", "enum": ["main", "fixture", "plant"]},
                    "component": {"type": "string", "maxLength": 60},
                    "fixture": {"type": "string", "maxLength": 60},
                    "z_offset_m": {"type": "number", "minimum": -50, "maximum": 50},
                    "airflow_lps": {"type": "number", "minimum": 0},
                    "elec_w": {"type": "number", "minimum": 0},
                }, ["id", "sheet_id", "x", "y"]),
            },
            "edges": {
                "type": "array",
                "maxItems": 2000,
                "items": _obj({
                    "id": {"type": "string", "minLength": 1, "maxLength": 120},
                    "from": {"type": "string", "minLength": 1, "maxLength": 120},
                    "to": {"type": "string", "minLength": 1, "maxLength": 120},
                    "service": {"type": "string", "enum": _SERVICE_ENUM},
                    "kind": {"type": "string", "enum": ["run", "riser"]},
                    "size_override_mm": {"type": "number", "exclusiveMinimum": 0, "maximum": 3000},
                }, ["id", "from", "to", "service"]),
            },
            "replace": {"type": "boolean", "description": "replace earlier unreviewed mcp_pencil runs (default false)"},
            "expected_rev": _EXPECTED_REV,
        }),
        "method": "PUT",
        "path": "/api/projects/{project_id}/mep",
        "kind": "pencil",
        "handler": "mep_propose_network_runs",
    },
    {
        "name": "mep_propose_elevation_offset",
        "description": (
            "Stage a reviewable 3D elevation offset (z_offset_m) proposal on specified MEP "
            "nodes (e.g., ducking a pipe under a structural beam to clear a 3D clash), "
            "recording previous_z_offset_m in pencil origin metadata."
        ),
        "input_schema": _obj({
            "offsets": {
                "type": "array",
                "minItems": 1,
                "maxItems": 500,
                "items": _obj({
                    "node_id": {"type": "string", "minLength": 1, "maxLength": 120},
                    "z_offset_m": {"type": "number", "minimum": -50, "maximum": 50},
                    "reason": {"type": "string", "maxLength": 240},
                }, ["node_id", "z_offset_m"]),
            },
            "expected_rev": _EXPECTED_REV,
        }, ["offsets"]),
        "method": "PUT",
        "path": "/api/projects/{project_id}/mep",
        "kind": "pencil",
        "handler": "mep_propose_elevation_offset",
    },
    {
        "name": "mep_propose_electrical_panels",
        "description": (
            "Stage reviewable pencil ElectricalPanel and branch/feeder ElectricalCircuit "
            "proposals (reviewed=false) without overwriting manual panels or circuits."
        ),
        "input_schema": _obj({
            "panels": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100,
                "items": _obj({
                    "id": {"type": "string", "minLength": 1, "maxLength": 120},
                    "name": {"type": "string", "minLength": 1, "maxLength": 120},
                    "tag": {"type": "string", "maxLength": 40},
                    "system": {"type": "string", "enum": ["singlePhase", "threePhase"]},
                    "voltage": {"type": "number", "exclusiveMinimum": 0, "maximum": 50000},
                    "floor_index": {"type": "integer", "minimum": 0, "maximum": 99},
                    "x": {"type": "number"},
                    "y": {"type": "number"},
                    "fed_by_circuit_id": {"type": "string", "maxLength": 120},
                    "circuits": {
                        "type": "array",
                        "maxItems": 200,
                        "items": _obj({
                            "id": {"type": "string", "minLength": 1, "maxLength": 120},
                            "name": {"type": "string", "minLength": 1, "maxLength": 160},
                            "load_w": {"type": "number", "minimum": 0},
                            "points": {"type": "integer", "minimum": 1, "maximum": 1000},
                            "length_m": {"type": "number", "minimum": 0, "maximum": 5000},
                            "phases": {"type": "integer", "enum": [1, 3]},
                            "load_kind": {"type": "string", "maxLength": 40},
                            "feeds_panel_id": {"type": "string", "maxLength": 120},
                        }, ["id", "name"]),
                    },
                }, ["id", "name"]),
            },
            "replace": {"type": "boolean", "description": "replace earlier unreviewed mcp_pencil panels (default false)"},
            "expected_rev": _EXPECTED_REV,
        }, ["panels"]),
        "method": "PUT",
        "path": "/api/projects/{project_id}/mep",
        "kind": "pencil",
        "handler": "mep_propose_electrical_panels",
    },
    {
        "name": "mep_propose_from_takeoff",
        "description": (
            "Seed reviewable pencil MEP rooms, linear runs, and fixtures/components from "
            "existing OpenTakeoff canvas conditions and shapes into mep_model.json. "
            "Preserves manual MEP elements."
        ),
        "input_schema": _obj({
            "condition_ids": {"type": "array", "maxItems": 200, "items": {"type": "string"}},
            "shape_ids": {"type": "array", "maxItems": 1000, "items": {"type": "string"}},
            "trades": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
            "sheet_floors": {
                "type": "object",
                "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 99},
            },
            "service": {"type": "string", "enum": _SERVICE_ENUM},
            "component": {"type": "string", "maxLength": 60},
            "fixture": {"type": "string", "maxLength": 60},
            "room_type": {"type": "string", "maxLength": 60},
            "replace": {"type": "boolean"},
            "expected_rev": _EXPECTED_REV,
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/mep/seed-from-takeoff",
        "body": (
            "condition_ids",
            "shape_ids",
            "trades",
            "sheet_floors",
            "service",
            "component",
            "fixture",
            "room_type",
            "replace",
            "expected_rev",
        ),
        "kind": "pencil",
    },
    {
        "name": "mep_propose_from_plan_vectors",
        "description": (
            "Extract reviewable pencil MEP proposals locally (free/offline open-source readers) "
            "from a vector PDF sheet: linear pipe/duct networks (CW, HW, SAN, V, ST, SA, RA, EA, SP, FH), "
            "column grids (grids.py), riser diagram vertical links & level hints (riser_diagrams.py), "
            "and local count markers from annotations.json."
        ),
        "input_schema": _obj({
            "sheet_id": {"type": "string", "minLength": 1, "maxLength": 200},
            "mode": {
                "type": "string",
                "enum": ["all", "runs", "grids", "risers", "devices"],
                "description": "which local readers to run (default 'all')",
            },
            "floor_index": {"type": "integer", "minimum": 0, "maximum": 99},
            "system_filter": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
            "min_pt": {"type": "number", "minimum": 0, "maximum": 500},
            "include_indexed_schedules": {
                "type": "boolean",
                "description": "opt-in to read indexed schedules (requires Plan Indexer feature; default false)",
            },
            "replace": {"type": "boolean", "description": "replace earlier unreviewed bridge proposals for this sheet (default true)"},
            "expected_rev": _EXPECTED_REV,
        }, ["sheet_id"]),
        "method": "PUT",
        "path": "/api/projects/{project_id}/mep",
        "kind": "pencil",
        "handler": "mep_propose_from_plan_vectors",
        "timeout": 90.0,
    },
    {
        "name": "mep_propose_bom_to_estimate",
        "description": (
            "Push the solved iSystem MEP Bill of Materials into OpenTakeoff's per-discipline "
            "conditions (CSI 21/22/23/26) as reviewable pending buildup rows (propose=true) "
            "or dry-run preview (propose=false). Never overwrites manual estimator rows."
        ),
        "input_schema": _obj({
            "propose": {
                "type": "boolean",
                "description": "true (default) writes pending isystem_mep_v1 proposals; false previews dry-run",
            },
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/mep/push-estimate",
        "kind": "pencil",
        "handler": "mep_propose_bom_to_estimate",
        "timeout": 60.0,
    },

    # ── 17-22: Compute / BIM / Export Tools ─────────────────────────────────
    {
        "name": "mep_solve",
        "description": (
            "Run the deterministic iSystem MEP engineering solver (water hydraulics, fire "
            "sprinkler/hydrant, HVAC duct/loads, PUIL 2011 electrical, sizing, design issues, "
            "BOM, pressure heatmap, riser & SLD layouts)."
        ),
        "input_schema": _obj({
            "sync_duties": {"type": "boolean"},
            "persist_duties": {"type": "boolean"},
            "riser_system": {"type": "string", "maxLength": 40},
            "heatmap_floor": {"type": "integer", "minimum": 0, "maximum": 99},
            "include": {
                "type": "array",
                "maxItems": 12,
                "items": {
                    "type": "string",
                    "enum": ["water", "fire", "hvac", "electrical", "sizing", "design_issues", "bom", "heatmap", "layouts"],
                },
            },
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/mep/solve",
        "body": ("sync_duties", "persist_duties", "riser_system", "heatmap_floor", "include"),
        "kind": "write",
        "timeout": 90.0,
    },
    {
        "name": "mep_sync_electrical_duties",
        "description": (
            "Sync solved mechanical/plumbing/fire equipment duties (pumps, fans, AHUs, FCUs, "
            "water heaters) onto electrical panels as motor/heater loads and persist."
        ),
        "input_schema": _obj({
            "expected_rev": _EXPECTED_REV,
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/mep/sync-duties",
        "body": ("expected_rev",),
        "kind": "pencil",
        "timeout": 60.0,
    },
    {
        "name": "mep_import_mechx",
        "description": (
            "Import an iSystem .mechx JSON project into the OpenTakeoff project's mep_model.json "
            "and optionally run the engineering solver."
        ),
        "input_schema": _obj({
            "mechx": {
                "type": "object",
                "description": "parsed .mechx JSON document object",
            },
            "solve": {"type": "boolean", "description": "run solver after import (default true)"},
            "expected_rev": _EXPECTED_REV,
        }, ["mechx"]),
        "method": "POST",
        "path": "/api/projects/{project_id}/mep/import-mechx",
        "body": ("mechx", "solve", "expected_rev"),
        "kind": "write",
        "timeout": 90.0,
    },
    {
        "name": "mep_import_ifc",
        "description": (
            "Import an IFC2x3 / IFC4 / IFC4x3 BIM file (base64 or STEP text). kind='arch' "
            "imports storeys, IfcSpace rooms, IfcGrid lines, structural obstacles, 3D storey GLBs, "
            "and 1.2m floor-cut PDFs; kind='mep' (default) imports pipes, ducts, terminals, "
            "equipment, and boards as pencil proposals (reviewed=false)."
        ),
        "input_schema": _obj({
            "kind": {"type": "string", "enum": ["arch", "mep"], "description": "default 'mep'"},
            "ifc_base64": {"type": "string", "description": "base64-encoded IFC STEP/ZIP payload"},
            "ifc_text": {"type": "string", "description": "UTF-8 IFC STEP text payload"},
            "meters_per_pixel": {"type": "number", "exclusiveMinimum": 0, "maximum": 10},
            "generate_floor_cuts": {"type": "boolean", "description": "arch only: generate 2D 1.2m cut PDFs (default true)"},
            "register_sheets": {"type": "boolean", "description": "arch only: register floor cuts on canvas (default true)"},
            "merge": {"type": "boolean", "description": "mep only: merge with existing model (default true)"},
            "solve": {"type": "boolean", "description": "mep only: solve after import (default false)"},
            "expected_rev": _EXPECTED_REV,
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/mep/ifc/import-mep",
        "kind": "pencil",
        "handler": "mep_import_ifc",
        "timeout": 120.0,
    },
    {
        "name": "mep_export_ifc",
        "description": (
            "Export the solved engineered MEP model as an IFC4 BIM file with true 3D swept "
            "solids, distribution ports, and Pset_iSystem_* property sets aligned to any "
            "imported architectural IFC origin."
        ),
        "input_schema": _obj({}),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/ifc/export",
        "kind": "binary",
        "timeout": 90.0,
    },
    {
        "name": "mep_export_calc_report",
        "description": (
            "Export the unified M+E+P+Fire engineering calculation report in Markdown ('md') "
            "or PDF ('pdf'), supporting bilingual Indonesian/English, Indonesian ('id'), or English ('en')."
        ),
        "input_schema": _obj({
            "format": {"type": "string", "enum": ["md", "pdf"], "description": "default 'md'"},
            "lang": {"type": "string", "enum": ["bilingual", "id", "en"], "description": "default 'bilingual'"},
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/mep/export/calc-report",
        "query": {"format": "format", "lang": "lang"},
        "kind": "binary",
        "timeout": 90.0,
    },

    # ── 23-26: Unified 3D BIM Pipeline Tools ────────────────────────────────
    {
        "name": "bim_detect_levels",
        "description": (
            "Automatically detect building floor levels, elevations (±0.00 ground datum), "
            "floor-to-floor heights, and sheet-to-floor mappings from section/elevation drawings, "
            "plan markings, and structural schedules. Preserves manual floor edits unless force=true."
        ),
        "input_schema": _obj({
            "force": {
                "type": "boolean",
                "description": "re-detect floors even when manual edits exist (default false)",
            },
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/bim/detect-levels",
        "body": ("force",),
        "kind": "write",
        "timeout": 60.0,
    },
    {
        "name": "bim_align_sheets",
        "description": (
            "Detect structural column grids across scaled plan sheets, build the canonical project "
            "grid lattice (anchored at Grid A-1 = (0,0)), and compute multi-sheet X/Y world-meter "
            "alignments. Preserves manual alignments unless force=true."
        ),
        "input_schema": _obj({
            "force": {
                "type": "boolean",
                "description": "re-align sheets even when manual alignments exist (default false)",
            },
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/bim/align-sheets",
        "body": ("force",),
        "kind": "write",
        "timeout": 60.0,
    },
    {
        "name": "bim_build_3d",
        "description": (
            "Run the 1-click 2D CAD/PDF -> 3D BIM builder across Architectural (walls with door/window "
            "openings, slabs), Structural (rebar-linked columns, beams, tie beams, footings, slabs), "
            "and MEP (runs, risers, devices, engineering solve), syncing ifc/obstacles.json and "
            "running 3D clash detection. Preserves manual and reviewed elements."
        ),
        "input_schema": _obj({
            "disciplines": {
                "type": "array",
                "items": {"type": "string", "enum": ["architectural", "structural", "mep"]},
                "description": "disciplines to build (default ['architectural', 'structural', 'mep'])",
            },
            "sheet_ids": {
                "type": "array",
                "items": {"type": "string", "maxLength": 200},
                "description": "optional subset of sheet_ids to process",
            },
            "force_levels": {
                "type": "boolean",
                "description": "force re-detection of building levels (default false)",
            },
            "force_align": {
                "type": "boolean",
                "description": "force re-alignment of sheets by structural grids (default false)",
            },
        }),
        "method": "POST",
        "path": "/api/projects/{project_id}/bim/build",
        "body": ("disciplines", "sheet_ids", "force_levels", "force_align"),
        "kind": "pencil",
        "timeout": 120.0,
    },
    {
        "name": "bim_export_unified_ifc",
        "description": (
            "Export the unified multi-discipline IFC4 BIM model containing Architectural "
            "(IfcWall + IfcOpeningElement + IfcDoor/IfcWindow, IfcSlab), Structural "
            "(IfcColumn, IfcBeam, IfcFooting, IfcSlab with Pset_IBK_StructuralRebar), "
            "IfcGrid structural axes, and engineered MEP (IfcDistributionSystem + Pset_iSystem_*)."
        ),
        "input_schema": _obj({
            "disciplines": {
                "type": "string",
                "maxLength": 80,
                "description": "comma-separated disciplines to export (default 'architectural,structural,mep')",
            },
        }),
        "method": "GET",
        "path": "/api/projects/{project_id}/bim/ifc/export",
        "query": {"disciplines": "disciplines"},
        "kind": "binary",
        "timeout": 90.0,
    },
]


# ── Loopback & Handler Helpers ──────────────────────────────────────────────

def _get_mep(tool_name: str, project_id: str, base_url: str, token: str) -> dict[str, Any]:
    import agent_tools

    pid = quote(project_id, safe="")
    resp = agent_tools._loopback(tool_name, "GET", f"/api/projects/{pid}/mep", base_url, token)
    return agent_tools._json_of(resp) or {}


def _put_mep(tool_name: str, project_id: str, base_url: str, token: str, body: dict[str, Any]) -> dict[str, Any]:
    import agent_tools

    pid = quote(project_id, safe="")
    resp = agent_tools._loopback(
        tool_name, "PUT", f"/api/projects/{pid}/mep", base_url, token, body=body, timeout=60.0
    )
    return agent_tools._json_of(resp) or {}


def _post_solve(
    tool_name: str,
    project_id: str,
    base_url: str,
    token: str,
    *,
    include: list[str] | None = None,
    sync_duties: bool = False,
    riser_system: str = "all",
) -> dict[str, Any]:
    import agent_tools

    pid = quote(project_id, safe="")
    body: dict[str, Any] = {"sync_duties": sync_duties, "riser_system": riser_system}
    if include is not None:
        body["include"] = include
    resp = agent_tools._loopback(
        tool_name, "POST", f"/api/projects/{pid}/mep/solve", base_url, token, body=body, timeout=60.0
    )
    return agent_tools._json_of(resp) or {}


def _count_pending(mechx: dict[str, Any]) -> dict[str, int]:
    net = mechx.get("network") or {}
    nodes = [n for n in (net.get("nodes") or []) if isinstance(n, dict) and n.get("reviewed") is False]
    edges = [e for e in (net.get("edges") or []) if isinstance(e, dict) and e.get("reviewed") is False]
    rooms = [r for r in (mechx.get("rooms") or []) if isinstance(r, dict) and r.get("reviewed") is False]
    grids = [g for g in (mechx.get("gridLines") or []) if isinstance(g, dict) and g.get("reviewed") is False]
    panels = [
        p for p in ((mechx.get("electrical") or {}).get("panels") or [])
        if isinstance(p, dict) and p.get("reviewed") is False
    ]
    return {
        "nodes": len(nodes),
        "edges": len(edges),
        "rooms": len(rooms),
        "grids": len(grids),
        "panels": len(panels),
        "total": len(nodes) + len(edges) + len(rooms) + len(grids) + len(panels),
    }


def _h_mep_get_summary(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    data = _get_mep("mep_get_summary", project_id, base_url, token)
    mechx = data.get("model") or {}
    proj = mechx.get("project") or {}
    out: dict[str, Any] = {
        "project_id": project_id,
        "rev": data.get("rev"),
        "project_name": proj.get("name"),
        "floors": proj.get("floors") or [],
        "ground_index": proj.get("ground_index", 0),
        "sheet_floors": mechx.get("sheetFloors") or {},
        "calibrations": data.get("calibrations") or [],
        "summary": data.get("summary") or {},
        "pending_proposals": _count_pending(mechx),
        "suites": [s.get("id") for s in (data.get("suites") or []) if isinstance(s, dict)],
    }
    if args.get("include_elements"):
        net = mechx.get("network") or {}
        out["elements"] = {
            "nodes": (net.get("nodes") or [])[:200],
            "edges": (net.get("edges") or [])[:200],
            "rooms": (mechx.get("rooms") or [])[:100],
            "grids": (mechx.get("gridLines") or [])[:100],
            "panels": [
                {"id": p.get("id"), "name": p.get("name"), "circuits": len(p.get("circuits") or []), "reviewed": p.get("reviewed")}
                for p in ((mechx.get("electrical") or {}).get("panels") or [])[:50]
                if isinstance(p, dict)
            ],
        }
    return {"json": out}


def _h_mep_list_issues(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    solved = _post_solve("mep_list_issues", project_id, base_url, token, include=["design_issues"])
    issues = list(solved.get("design_issues") or [])
    sev = args.get("severity")
    kind = (args.get("kind") or "").lower()
    sid = args.get("sheet_id")
    inc_ack = args.get("include_acknowledged", True)
    if sev:
        issues = [i for i in issues if isinstance(i, dict) and str(i.get("severity") or "").lower() == sev]
    if kind:
        issues = [i for i in issues if isinstance(i, dict) and kind in str(i.get("kind") or "").lower()]
    if sid:
        issues = [i for i in issues if isinstance(i, dict) and i.get("sheet_id") == sid]
    if not inc_ack:
        issues = [i for i in issues if isinstance(i, dict) and not i.get("acknowledged")]
    limit = int(args.get("limit") or 200)
    return {
        "json": {
            "project_id": project_id,
            "rev": solved.get("rev"),
            "total": len(issues),
            "issues": issues[:limit],
        }
    }


def _h_mep_list_clashes(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    import agent_tools

    pid = quote(project_id, safe="")
    body: dict[str, Any] = {
        "clearance_mm": float(args.get("clearance_mm") if args.get("clearance_mm") is not None else 0.0),
        "include_structure": bool(args.get("include_structure", True)),
    }
    if args.get("floor_index") is not None:
        body["floor_index"] = int(args["floor_index"])
    resp = agent_tools._loopback(
        "mep_list_clashes", "POST", f"/api/projects/{pid}/mep/clashes", base_url, token, body=body, timeout=60.0
    )
    data = agent_tools._json_of(resp) or {}
    sev = args.get("severity")
    if sev and isinstance(data.get("clashes"), list):
        data["clashes"] = [c for c in data["clashes"] if isinstance(c, dict) and c.get("severity") == sev]
    return {"json": data}


def _h_mep_get_panel_schedule(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    solved = _post_solve(
        "mep_get_panel_schedule",
        project_id,
        base_url,
        token,
        include=["electrical"],
        sync_duties=bool(args.get("sync_duties", False)),
    )
    elec = solved.get("electrical") or {}
    panels = elec.get("panels")
    if isinstance(panels, dict) and args.get("panel_id"):
        pid_key = args["panel_id"]
        panels = {pid_key: panels[pid_key]} if pid_key in panels else {}
    elif isinstance(panels, list) and args.get("panel_id"):
        panels = [p for p in panels if isinstance(p, dict) and p.get("id") == args["panel_id"]]
    return {
        "json": {
            "project_id": project_id,
            "rev": solved.get("rev"),
            "electrical": {**elec, "panels": panels} if isinstance(elec, dict) else elec,
        }
    }


def _h_mep_get_equipment_schedule(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    cur = _get_mep("mep_get_equipment_schedule", project_id, base_url, token)
    solved = _post_solve(
        "mep_get_equipment_schedule",
        project_id,
        base_url,
        token,
        include=["water", "fire", "hvac", "bom"],
    )
    mechx = cur.get("model") or {}
    nodes = [
        n for n in ((mechx.get("network") or {}).get("nodes") or [])
        if isinstance(n, dict) and (n.get("component") or n.get("role") == "plant")
    ]
    bom_eq = [
        r for r in (solved.get("bom_rows") or [])
        if isinstance(r, dict) and ((r.get("provenance") or {}).get("category") in ("equipment", "component") or r.get("csi_code") == "22 40 00")
    ]
    disc = args.get("discipline") or "all"
    return {
        "json": {
            "project_id": project_id,
            "rev": solved.get("rev"),
            "discipline": disc,
            "equipment_nodes": nodes[:200],
            "equipment_bom": bom_eq[:200],
            "water_duties": (solved.get("water") or {}) if disc in ("all", "water", "plumbing") else None,
            "fire_duties": (solved.get("fire") or {}) if disc in ("all", "fire") else None,
            "hvac_duties": (solved.get("hvac") or {}) if disc in ("all", "hvac") else None,
        }
    }


def _h_mep_get_bom(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    solved = _post_solve("mep_get_bom", project_id, base_url, token, include=["bom"])
    rows = list(solved.get("bom_rows") or [])
    csi = (args.get("csi_code") or "").strip()
    if csi:
        rows = [r for r in rows if isinstance(r, dict) and str(r.get("csi_code") or "") == csi]
    limit = int(args.get("limit") or 300)
    return {
        "json": {
            "project_id": project_id,
            "rev": solved.get("rev"),
            "total_rows": len(rows),
            "bom_rows": rows[:limit],
            **({"bom_error": solved["bom_error"]} if solved.get("bom_error") else {}),
        }
    }


def _h_mep_get_riser_layout(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    solved = _post_solve(
        "mep_get_riser_layout",
        project_id,
        base_url,
        token,
        include=["layouts"],
        riser_system=str(args.get("riser_system") or "all"),
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": solved.get("rev"),
            "riser_layout": solved.get("riser_layout"),
        }
    }


def _h_mep_get_electrical_sld(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    solved = _post_solve(
        "mep_get_electrical_sld",
        project_id,
        base_url,
        token,
        include=["layouts", "electrical"],
        sync_duties=bool(args.get("sync_duties", False)),
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": solved.get("rev"),
            "electrical_sld_layout": solved.get("electrical_sld_layout"),
        }
    }


def _h_mep_propose_building_levels(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    cur = _get_mep("mep_propose_building_levels", project_id, base_url, token)
    rev = args.get("expected_rev") if args.get("expected_rev") is not None else cur.get("rev")
    mechx = cur.get("model") or {}
    proj = mechx.get("project") or {}
    building: dict[str, Any] = {}
    if args.get("floors") is not None:
        building["floors"] = args["floors"]
    if args.get("ground_index") is not None:
        building["ground_index"] = int(args["ground_index"])
    if args.get("sheet_floors") is not None:
        building["sheet_floors"] = {**(mechx.get("sheetFloors") or {}), **args["sheet_floors"]}
    if args.get("ceiling_drop_m") is not None:
        building["ceiling_drop_m"] = float(args["ceiling_drop_m"])
    if args.get("fixture_height_m") is not None:
        building["fixture_height_m"] = float(args["fixture_height_m"])
    building["buildingProposalMeta"] = {
        "reviewed": False,
        "origin": {"method": "mcp_pencil", "reviewed": False},
        "previous_floors": copy.deepcopy(proj.get("floors") or []),
        "previous_ground_index": proj.get("ground_index", 0),
    }
    res = _put_mep(
        "mep_propose_building_levels",
        project_id,
        base_url,
        token,
        {"expected_rev": rev, "building": building},
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": res.get("rev"),
            "reviewed": False,
            "proposed": True,
            "floors": (res.get("model") or {}).get("project", {}).get("floors", []),
            "sheet_floors": (res.get("model") or {}).get("sheetFloors", {}),
        }
    }


def _merge_mcp_pencil(
    existing: list[dict[str, Any]],
    proposed: list[dict[str, Any]],
    *,
    replace: bool,
) -> tuple[list[dict[str, Any]], int, list[str]]:
    kept: list[dict[str, Any]] = []
    protected_ids: set[str] = set()
    for item in existing:
        if not isinstance(item, dict):
            continue
        is_mcp_pencil = (
            item.get("reviewed") is False
            and isinstance(item.get("origin"), dict)
            and item["origin"].get("method") == "mcp_pencil"
        )
        if replace and is_mcp_pencil:
            continue
        kept.append(copy.deepcopy(item))
        if item.get("id") and not is_mcp_pencil:
            protected_ids.add(str(item["id"]))

    by_id = {str(it["id"]): idx for idx, it in enumerate(kept) if it.get("id")}
    added = 0
    skipped_protected: list[str] = []
    for p in proposed:
        pid = str(p["id"])
        if pid in protected_ids:
            skipped_protected.append(pid)
            continue
        if pid in by_id:
            kept[by_id[pid]] = copy.deepcopy(p)
        else:
            by_id[pid] = len(kept)
            kept.append(copy.deepcopy(p))
        added += 1
    return kept, added, skipped_protected


def _h_mep_propose_rooms(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    cur = _get_mep("mep_propose_rooms", project_id, base_url, token)
    rev = args.get("expected_rev") if args.get("expected_rev") is not None else cur.get("rev")
    mechx = cur.get("model") or {}
    existing = list(mechx.get("rooms") or [])
    proposed: list[dict[str, Any]] = []
    for idx, r in enumerate(args.get("rooms") or [], 1):
        rid = str(r.get("id") or f"mcp_room_{len(existing) + idx}")
        proposed.append({
            "id": rid,
            "sheetId": r["sheet_id"],
            "floor": int(r.get("floor_index") if r.get("floor_index") is not None else (mechx.get("sheetFloors") or {}).get(r["sheet_id"], 0)),
            "ax": float(r["ax"]),
            "ay": float(r["ay"]),
            "bx": float(r["bx"]),
            "by": float(r["by"]),
            "roomType": str(r.get("room_type") or "office"),
            "ceiling_m": float(r.get("ceiling_height_m") or 3.0),
            "equipmentKind": str(r.get("equipment_kind") or "fcu"),
            "name": str(r.get("name") or rid),
            "reviewed": False,
            "origin": {"method": "mcp_pencil", "reviewed": False},
        })
    merged, added, skipped = _merge_mcp_pencil(existing, proposed, replace=bool(args.get("replace", False)))
    res = _put_mep(
        "mep_propose_rooms",
        project_id,
        base_url,
        token,
        {"expected_rev": rev, "rooms": merged},
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": res.get("rev"),
            "proposed_rooms": added,
            "skipped_protected_ids": skipped,
            "total_rooms": len((res.get("model") or {}).get("rooms") or []),
            "reviewed": False,
        }
    }


def _h_mep_propose_network_runs(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    cur = _get_mep("mep_propose_network_runs", project_id, base_url, token)
    rev = args.get("expected_rev") if args.get("expected_rev") is not None else cur.get("rev")
    mechx = cur.get("model") or {}
    net = mechx.get("network") or {}
    sf = mechx.get("sheetFloors") or {}

    p_nodes: list[dict[str, Any]] = []
    for n in args.get("nodes") or []:
        nd: dict[str, Any] = {
            "id": str(n["id"]),
            "sheetId": str(n["sheet_id"]),
            "x": float(n["x"]),
            "y": float(n["y"]),
            "floor": int(n.get("floor") if n.get("floor") is not None else sf.get(n["sheet_id"], 0)),
            "role": str(n.get("role") or "main"),
            "reviewed": False,
            "origin": {"method": "mcp_pencil", "reviewed": False},
        }
        for src_k, dst_k in (
            ("component", "component"),
            ("fixture", "fixture"),
            ("z_offset_m", "z_offset_m"),
            ("airflow_lps", "airflow_lps"),
            ("elec_w", "elec_w"),
        ):
            if n.get(src_k) is not None:
                nd[dst_k] = n[src_k]
        p_nodes.append(nd)

    p_edges: list[dict[str, Any]] = []
    for e in args.get("edges") or []:
        ed: dict[str, Any] = {
            "id": str(e["id"]),
            "from": str(e["from"]),
            "to": str(e["to"]),
            "service": str(e["service"]),
            "kind": str(e.get("kind") or "run"),
            "reviewed": False,
            "origin": {"method": "mcp_pencil", "reviewed": False},
        }
        if e.get("size_override_mm") is not None:
            ed["size_override_mm"] = float(e["size_override_mm"])
        p_edges.append(ed)

    replace = bool(args.get("replace", False))
    merged_nodes, added_n, skipped_n = _merge_mcp_pencil(list(net.get("nodes") or []), p_nodes, replace=replace)
    merged_edges, added_e, skipped_e = _merge_mcp_pencil(list(net.get("edges") or []), p_edges, replace=replace)
    res = _put_mep(
        "mep_propose_network_runs",
        project_id,
        base_url,
        token,
        {"expected_rev": rev, "network": {"nodes": merged_nodes, "edges": merged_edges}},
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": res.get("rev"),
            "proposed_nodes": added_n,
            "proposed_edges": added_e,
            "skipped_protected_ids": [*skipped_n, *skipped_e],
            "reviewed": False,
        }
    }


def _h_mep_propose_elevation_offset(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    import agent_tools

    cur = _get_mep("mep_propose_elevation_offset", project_id, base_url, token)
    rev = args.get("expected_rev") if args.get("expected_rev") is not None else cur.get("rev")
    mechx = cur.get("model") or {}
    net = mechx.get("network") or {}
    nodes = copy.deepcopy(list(net.get("nodes") or []))
    by_id = {str(n.get("id")): n for n in nodes if isinstance(n, dict) and n.get("id")}

    applied: list[dict[str, Any]] = []
    missing: list[str] = []
    for item in args.get("offsets") or []:
        nid = str(item["node_id"])
        node = by_id.get(nid)
        if node is None:
            missing.append(nid)
            continue
        prev_z = float(node.get("z_offset_m") or 0.0)
        new_z = float(item["z_offset_m"])
        node["z_offset_m"] = new_z
        node["reviewed"] = False
        prev_origin = dict(node.get("origin") or {}) if isinstance(node.get("origin"), dict) else {}
        node["origin"] = {
            **prev_origin,
            "method": prev_origin.get("method") or "mcp_pencil",
            "elevation_proposal": {
                "previous_z_offset_m": prev_z,
                "proposed_z_offset_m": new_z,
                "reason": str(item.get("reason") or ""),
            },
            "reviewed": False,
        }
        applied.append({"node_id": nid, "previous_z_offset_m": prev_z, "z_offset_m": new_z})

    if not applied and missing:
        raise agent_tools.ToolError(f"mep_propose_elevation_offset: node_id(s) not found: {', '.join(missing[:10])}")

    res = _put_mep(
        "mep_propose_elevation_offset",
        project_id,
        base_url,
        token,
        {"expected_rev": rev, "network": {"nodes": nodes, "edges": list(net.get("edges") or [])}},
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": res.get("rev"),
            "updated": applied,
            "missing": missing,
            "reviewed": False,
        }
    }


def _h_mep_propose_electrical_panels(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    cur = _get_mep("mep_propose_electrical_panels", project_id, base_url, token)
    rev = args.get("expected_rev") if args.get("expected_rev") is not None else cur.get("rev")
    mechx = cur.get("model") or {}
    elec = copy.deepcopy(mechx.get("electrical") or {"panels": []})
    existing = list(elec.get("panels") or [])

    p_panels: list[dict[str, Any]] = []
    for p in args.get("panels") or []:
        ckts = []
        for c in p.get("circuits") or []:
            ck: dict[str, Any] = {
                "id": str(c["id"]),
                "name": str(c["name"]),
                "role": "feeder" if c.get("feeds_panel_id") else "branch",
                "loadKind": str(c.get("load_kind") or "general"),
                "loadW": float(c.get("load_w") or 0.0),
                "points": int(c.get("points") or 1),
                "length": float(c.get("length_m") or 0.0),
                "reviewed": False,
                "origin": {"method": "mcp_pencil", "reviewed": False},
            }
            if c.get("phases") is not None:
                ck["phases"] = int(c["phases"])
            if c.get("feeds_panel_id"):
                ck["feedsPanelId"] = str(c["feeds_panel_id"])
            ckts.append(ck)

        pd: dict[str, Any] = {
            "id": str(p["id"]),
            "name": str(p["name"]),
            "system": str(p.get("system") or "threePhase"),
            "voltage": float(p.get("voltage") or (400.0 if p.get("system", "threePhase") == "threePhase" else 230.0)),
            "circuits": ckts,
            "reviewed": False,
            "origin": {"method": "mcp_pencil", "reviewed": False},
        }
        if p.get("tag"):
            pd["tag"] = str(p["tag"])
        if p.get("floor_index") is not None:
            pd["floorIndex"] = int(p["floor_index"])
        if p.get("x") is not None:
            pd["x"] = float(p["x"])
        if p.get("y") is not None:
            pd["y"] = float(p["y"])
        if p.get("fed_by_circuit_id"):
            pd["fedByCircuitId"] = str(p["fed_by_circuit_id"])
        p_panels.append(pd)

    merged, added, skipped = _merge_mcp_pencil(existing, p_panels, replace=bool(args.get("replace", False)))
    elec["panels"] = merged
    res = _put_mep(
        "mep_propose_electrical_panels",
        project_id,
        base_url,
        token,
        {"expected_rev": rev, "electrical": elec},
    )
    return {
        "json": {
            "project_id": project_id,
            "rev": res.get("rev"),
            "proposed_panels": added,
            "skipped_protected_ids": skipped,
            "reviewed": False,
        }
    }


def _h_mep_propose_from_plan_vectors(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    import agent_tools
    import mep_plan_bridge as plan_bridge

    sheet_id = str(args["sheet_id"])
    mode = str(args.get("mode") or "all")
    replace = bool(args.get("replace", True))

    # Enforce HTTP read & edit authorization through loopback first
    cur = _get_mep("mep_propose_from_plan_vectors", project_id, base_url, token)
    rev = args.get("expected_rev") if args.get("expected_rev") is not None else cur.get("rev")

    results: dict[str, Any] = {}
    mechx = copy.deepcopy(cur.get("model") or {})
    import mep_api
    import mep_estimating_bridge as est_bridge

    ann = est_bridge.read_project_annotations(project_id)

    def _run_step(name: str, fn, *fargs, **fkwargs) -> None:
        nonlocal mechx
        # Run with persist=False over a temporary snapshot, or persist via PUT /mep below
        # so FastAPI edit-user auth & optimistic rev checks govern the write.
        try:
            res = fn(*fargs, persist=False, **fkwargs)
            mechx = res.pop("mechx", mechx)
            results[name] = res
        except FileNotFoundError as exc:
            raise agent_tools.ToolError(f"mep_propose_from_plan_vectors: {exc}") from exc
        except Exception as exc:
            if type(exc).__name__ in {"AiSignInRequired", "PaidFeatureLocked"}:
                raise agent_tools.ToolError(f"mep_propose_from_plan_vectors: {exc}") from exc
            raise

    # Persist sequentially via PUT /mep or run steps sequentially over the in-memory mechx
    # Note: mep_plan_bridge reads from mep_model.json when persist=False, so when mode=="all"
    # we run each requested reader step and merge onto mechx cleanly via PUT /mep!
    # Even simpler: invoke mep_plan_bridge with persist=False for single-mode, and for "all"
    # merge each section into mechx before a single atomic PUT /mep!
    if mode in ("all", "runs"):
        res_runs = plan_bridge.propose_runs_from_linear_networks(
            project_id,
            sheet_id,
            floor_index=args.get("floor_index"),
            system_filter=args.get("system_filter"),
            min_pt=float(args.get("min_pt") if args.get("min_pt") is not None else 24.0),
            replace=replace,
            persist=False,
        )
        m_runs = res_runs.pop("mechx")
        mechx["network"] = m_runs["network"]
        mechx["sheetFloors"] = m_runs["sheetFloors"]
        results["runs"] = res_runs

    if mode in ("all", "grids"):
        res_grids = plan_bridge.propose_grids_from_sheet(
            project_id,
            sheet_id,
            replace=replace,
            persist=False,
        )
        m_grids = res_grids.pop("mechx")
        mechx["gridLines"] = m_grids["gridLines"]
        results["grids"] = res_grids

    if mode in ("all", "risers"):
        res_risers = plan_bridge.propose_risers_from_diagram(
            project_id,
            sheet_id,
            replace=replace,
            persist=False,
        )
        m_risers = res_risers.pop("mechx")
        # Merge riser nodes/edges onto mechx["network"] (preserving runs just added above!)
        net_cur = mechx.setdefault("network", {"nodes": [], "edges": []})
        riser_nodes = [
            n for n in (m_risers.get("network") or {}).get("nodes") or []
            if (n.get("origin") or {}).get("source") == "riser_diagrams"
        ]
        riser_edges = [
            e for e in (m_risers.get("network") or {}).get("edges") or []
            if (e.get("origin") or {}).get("source") == "riser_diagrams"
        ]
        net_cur["nodes"] = plan_bridge._merge_pencil_list(
            net_cur.get("nodes") or [], riser_nodes, source="riser_diagrams", sheet_id=sheet_id, replace=replace
        )
        net_cur["edges"] = plan_bridge._merge_pencil_list(
            net_cur.get("edges") or [], riser_edges, source="riser_diagrams", sheet_id=sheet_id, replace=replace
        )
        if (m_risers.get("project") or {}).get("buildingLevelHints"):
            mechx.setdefault("project", {})["buildingLevelHints"] = m_risers["project"]["buildingLevelHints"]
        results["risers"] = res_risers

    if mode in ("all", "devices"):
        res_dev = plan_bridge.propose_devices_from_annotations_or_schedules(
            project_id,
            sheet_id=sheet_id,
            include_indexed_schedules=bool(args.get("include_indexed_schedules", False)),
            replace=replace,
            persist=False,
        )
        m_dev = res_dev.pop("mechx")
        net_cur = mechx.setdefault("network", {"nodes": [], "edges": []})
        dev_nodes = [
            n for n in (m_dev.get("network") or {}).get("nodes") or []
            if (n.get("origin") or {}).get("source") == "annotations"
        ]
        net_cur["nodes"] = plan_bridge._merge_pencil_list(
            net_cur.get("nodes") or [], dev_nodes, source="annotations", sheet_id=sheet_id, replace=replace
        )
        mechx["electrical"] = m_dev.get("electrical") or mechx.get("electrical") or {"panels": []}
        results["devices"] = res_dev

    put_body: dict[str, Any] = {
        "expected_rev": rev,
        "network": mechx.get("network"),
        "grids": mechx.get("gridLines"),
        "electrical": mechx.get("electrical"),
        "building": {
            "sheet_floors": mechx.get("sheetFloors") or {},
            **({"buildingLevelHints": mechx["project"]["buildingLevelHints"]}
               if (mechx.get("project") or {}).get("buildingLevelHints") else {}),
        },
    }
    saved = _put_mep("mep_propose_from_plan_vectors", project_id, base_url, token, put_body)
    return {
        "json": {
            "project_id": project_id,
            "sheet_id": sheet_id,
            "mode": mode,
            "rev": saved.get("rev"),
            "reviewed": False,
            "results": results,
            "summary": saved.get("summary"),
        }
    }


def _h_mep_propose_bom_to_estimate(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    import agent_tools

    pid = quote(project_id, safe="")
    propose = True if args.get("propose") is None else bool(args["propose"])
    resp = agent_tools._loopback(
        "mep_propose_bom_to_estimate",
        "POST",
        f"/api/projects/{pid}/mep/push-estimate",
        base_url,
        token,
        body={"propose": propose},
        timeout=60.0,
    )
    return {"json": agent_tools._json_of(resp)}


def _h_mep_import_ifc(project_id: str, args: dict, base_url: str, token: str, attachments: list) -> dict[str, Any]:
    import agent_tools

    if not args.get("ifc_base64") and not args.get("ifc_text"):
        raise agent_tools.ToolError("mep_import_ifc: provide either 'ifc_base64' or 'ifc_text'")
    kind = str(args.get("kind") or "mep")
    pid = quote(project_id, safe="")
    sub = "import-arch" if kind == "arch" else "import-mep"
    body: dict[str, Any] = {
        k: args[k]
        for k in (
            "ifc_base64",
            "ifc_text",
            "meters_per_pixel",
            "generate_floor_cuts",
            "register_sheets",
            "merge",
            "solve",
            "expected_rev",
        )
        if args.get(k) is not None
    }
    resp = agent_tools._loopback(
        "mep_import_ifc",
        "POST",
        f"/api/projects/{pid}/mep/ifc/{sub}",
        base_url,
        token,
        body=body,
        timeout=agent_tools.DOC_TIMEOUT_S,
    )
    return {"json": agent_tools._json_of(resp)}


HANDLERS: dict[str, Any] = {
    "mep_get_summary": _h_mep_get_summary,
    "mep_list_issues": _h_mep_list_issues,
    "mep_list_clashes": _h_mep_list_clashes,
    "mep_get_panel_schedule": _h_mep_get_panel_schedule,
    "mep_get_equipment_schedule": _h_mep_get_equipment_schedule,
    "mep_get_bom": _h_mep_get_bom,
    "mep_get_riser_layout": _h_mep_get_riser_layout,
    "mep_get_electrical_sld": _h_mep_get_electrical_sld,
    "mep_propose_building_levels": _h_mep_propose_building_levels,
    "mep_propose_rooms": _h_mep_propose_rooms,
    "mep_propose_network_runs": _h_mep_propose_network_runs,
    "mep_propose_elevation_offset": _h_mep_propose_elevation_offset,
    "mep_propose_electrical_panels": _h_mep_propose_electrical_panels,
    "mep_propose_from_plan_vectors": _h_mep_propose_from_plan_vectors,
    "mep_propose_bom_to_estimate": _h_mep_propose_bom_to_estimate,
    "mep_import_ifc": _h_mep_import_ifc,
}
