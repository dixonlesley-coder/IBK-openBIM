"""Tests for AI Vision Detail Finishes (`detail_finishes`), multi-surface height-band
opening deductions, CAD/BIM room extraction, and metric BOQ enrichment (`boq_export`).
"""
from __future__ import annotations

import io
import json
import math
from pathlib import Path

import openpyxl
import pytest

import ai_features
import bim_model
import boq_export
import cad_scene
import config
import detail_finishes
import main
import otp_users
import store
from conftest import TEST_ROSTER
from export_units import M_PER_FT


@pytest.fixture()
def df_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(otp_users, "ROLES", tuple(set(TEST_ROSTER.values())))
    otp_users.save([
        {"email": f"{n.split()[0].lower()}@acme.test", "name": n, "role": r, "pw": ""}
        for n, r in TEST_ROSTER.items()
    ])
    old_caller = detail_finishes.VISION_CALLER
    detail_finishes.VISION_CALLER = None

    pdir = tmp_path / "p-fin"
    (pdir / "source").mkdir(parents=True)
    (pdir / "project.json").write_text(
        json.dumps({"id": "p-fin", "name": "Bintang Residence Finishes", "owner": "Pat Manager", "source_files": []}),
        encoding="utf-8",
    )
    yield "p-fin", pdir
    detail_finishes.VISION_CALLER = old_caller


def _write_cad_sheet(src_dir: Path, filename: str, *, sheet_no: str, title: str, entities: list[dict], blocks: dict | None = None, width_mm: float = 20000.0, height_mm: float = 15000.0) -> str:
    sc = cad_scene.create_blank_cad_scene(
        filename, title, units_code="mm", width=width_mm, height=height_mm, sheet_no=sheet_no
    )
    sc["entities"] = entities
    if blocks:
        sc["blocks"] = blocks
    cad_scene.write_cad_bundle(
        src_dir, Path(filename).stem, [sc], orig_name=filename, orig_sha256="testsha", converted_from="blank", split_mode="blank"
    )
    return sc["sheet_id"]


def _wall_ent(eid: str, pts_mm: list[list[float]], *, thickness_mm: float = 150.0, height_mm: float = 3000.0, openings: list[dict] | None = None) -> dict:
    return {
        "id": eid,
        "handle": eid,
        "type": "WALL",
        "layer": "A-WALL",
        "aci": 7,
        "color": None,
        "linetype": "CONTINUOUS",
        "lineweight_mm": 0.25,
        "z": 0.0,
        "pts": pts_mm,
        "thickness": thickness_mm,
        "height": height_mm,
        "openings": openings or [],
    }


def _text_ent(eid: str, text: str, x_mm: float, y_mm: float, layer: str = "A-ANNO") -> dict:
    return {
        "id": eid,
        "handle": eid,
        "type": "TEXT",
        "layer": layer,
        "aci": 7,
        "color": None,
        "linetype": "CONTINUOUS",
        "lineweight_mm": 0.18,
        "z": 0.0,
        "text": text,
        "x": x_mm,
        "y": y_mm,
        "height": 250.0,
    }


def _sample_10_category_payload() -> dict:
    return {
        "materials": [
            {"code": "HT-1", "name": "Homogeneous Tile 60x60 Polished", "category": "floor_ceramic", "thickness_mm": 40.0, "color_hex": "#d9cfc1", "waste_pct": 10.0},
            {"code": "ST-1", "name": "Marmer Carrara Slab", "category": "floor_stone", "thickness_mm": 50.0, "color_hex": "#e5e7eb", "waste_pct": 10.0},
            {"code": "WD-1", "name": "Parquet Oak Engineered", "category": "floor_wood_vinyl", "thickness_mm": 12.0, "color_hex": "#b8864b", "waste_pct": 8.0},
            {"code": "EP-1", "name": "Epoxy Self-Leveling 3mm", "category": "floor_epoxy", "thickness_mm": 3.0, "color_hex": "#64748b", "waste_pct": 5.0},
            {"code": "WT-3060", "name": "Keramik Dinding 30x60", "category": "wall_ceramic", "thickness_mm": 20.0, "color_hex": "#e7dfd3", "waste_pct": 10.0},
            {"code": "PT-WR", "name": "Cat Weatherproof Bathroom", "category": "wall_paint", "thickness_mm": 1.0, "color_hex": "#dbeafe", "waste_pct": 5.0},
            {"code": "PT-INT", "name": "Cat Interior Acrylic", "category": "wall_paint", "thickness_mm": 1.0, "color_hex": "#f1f5f9", "waste_pct": 5.0},
            {"code": "WPC-1", "name": "WPC Fluted Wall Panel Teak", "category": "wall_panel", "thickness_mm": 18.0, "color_hex": "#a16207", "waste_pct": 8.0},
            {"code": "CLG-WR", "name": "Plafon Gypsum WR 9mm", "category": "ceiling", "thickness_mm": 12.0, "color_hex": "#f8fafc", "waste_pct": 8.0},
            {"code": "SK-1", "name": "Plint Kayu 100mm", "category": "skirting", "thickness_mm": 15.0, "color_hex": "#78350f", "waste_pct": 8.0},
            {"code": "WP-1", "name": "Waterproofing Cementitious", "category": "waterproofing", "thickness_mm": 3.0, "color_hex": "#0ea5e9", "waste_pct": 10.0},
        ],
        "assignments": [
            {
                "id": "asgn_bath",
                "room_match": "BATHROOM",
                "room_aliases": ["KAMAR MANDI", "TOILET", "WC"],
                "floor_code": "HT-1",
                "ceiling_code": "CLG-WR",
                "ceiling_height_m": 2.6,
                "drop_ceiling_riser_m": 0.2,
                "wall_bands": [
                    {"code": "WT-3060", "z_from_m": 0.0, "z_to_m": 2.4, "faces": ["ALL"]},
                    {"code": "PT-WR", "z_from_m": 2.4, "z_to_m": 2.6, "faces": ["ALL"]},
                ],
                "skirting_code": None,
                "skirting_height_m": 0.0,
                "waterproofing_code": "WP-1",
                "waterproofing_upturn_m": 0.3,
                "confidence": 0.96,
            },
            {
                "id": "asgn_bed",
                "room_match": "BEDROOM",
                "room_aliases": ["MASTER BEDROOM", "KAMAR TIDUR"],
                "floor_code": "WD-1",
                "ceiling_code": "CLG-WR",
                "ceiling_height_m": 3.0,
                "drop_ceiling_riser_m": 0.0,
                "wall_bands": [
                    {"code": "WPC-1", "z_from_m": 0.0, "z_to_m": 3.0, "faces": ["N"]},
                    {"code": "PT-INT", "z_from_m": 0.0, "z_to_m": 3.0, "faces": ["E", "S", "W"]},
                ],
                "skirting_code": "SK-1",
                "skirting_height_m": 0.10,
                "waterproofing_code": None,
                "waterproofing_upturn_m": 0.0,
                "confidence": 0.95,
            },
        ],
    }


def test_vision_models_registry_and_sign_in_required(df_ws, monkeypatch: pytest.MonkeyPatch):
    pid, _pdir = df_ws
    assert "detail_finishes" in ai_features.VISION_MODELS

    # Pre-seed a manual material to confirm sign_in_required preserves manual edits
    detail_finishes.save_detail_finishes(pid, {
        "status": "manual",
        "materials": [{"code": "MAN-1", "name": "Manual Marble", "category": "floor_stone", "manual_edit": True}],
        "assignments": [],
    })

    monkeypatch.setattr(ai_features, "vision_available", lambda: False)
    res = detail_finishes.extract_project_detail_finishes(pid)
    assert res["schema"] == "ibk-detail-finishes/1"
    assert res["status"] == "sign_in_required"
    assert res["sign_in_url"] == ai_features.SIGN_IN_URL
    assert [m["code"] for m in res["materials"]] == ["MAN-1"]


def test_vision_caller_extraction_sha_cache_and_manual_preservation(df_ws):
    pid, pdir = df_ws
    src = pdir / "source"
    _write_cad_sheet(src, "A-101.cad", sheet_no="A-101", title="GROUND FLOOR PLAN", entities=[])
    _write_cad_sheet(
        src, "A-201.cad", sheet_no="A-201", title="INTERIOR FINISH SCHEDULE & BATHROOM DETAIL",
        entities=[_text_ent("t1", "KAMAR MANDI WT-3060 0.0-2.4m", 2000, 2000)],
    )

    selected = detail_finishes.select_detail_sheets(pid)
    assert selected[0]["sheet_id"] == "A-201.cad"

    # Seed manual edit that must survive auto-extraction
    detail_finishes.save_detail_finishes(pid, {
        "status": "manual",
        "materials": [{"code": "HT-1", "name": "User Locked Tile", "category": "floor_ceramic", "thickness_mm": 55.0, "manual_edit": True}],
        "assignments": [],
    })

    calls: list[tuple[str, str, int, str]] = []
    payload = _sample_10_category_payload()

    def _caller(project_id: str, sheet_id: str, png_bytes: bytes, context: dict | None = None):
        calls.append((project_id, sheet_id, len(png_bytes), (context or {}).get("cad_hints", "")))
        if sheet_id == "A-201.cad":
            return {**payload, "provider": "claude"}
        return {"materials": [], "assignments": []}

    detail_finishes.VISION_CALLER = _caller
    res1 = detail_finishes.extract_project_detail_finishes(pid)
    assert res1["status"] == "ready"
    assert res1["provider"] == "claude"
    assert len(calls) == 2
    assert all(sz > 100 for _p, _s, sz, _h in calls)
    assert any("KAMAR MANDI WT-3060" in hints for _p, s, _sz, hints in calls if s == "A-201.cad")
    ht1 = next(m for m in res1["materials"] if m["code"] == "HT-1")
    assert ht1["name"] == "User Locked Tile"
    assert ht1["thickness_mm"] == 55.0
    assert len({m["category"] for m in res1["materials"]}) == 10

    # Second run without file edits hits sha256 cache -> 0 Vision calls
    calls.clear()
    res2 = detail_finishes.extract_project_detail_finishes(pid, force=False)
    assert res2["status"] == "ready"
    assert calls == []

    # Mutate A-201.cad -> only A-201.cad re-calls Vision
    _write_cad_sheet(
        src, "A-201.cad", sheet_no="A-201", title="INTERIOR FINISH SCHEDULE & BATHROOM DETAIL",
        entities=[_text_ent("t1", "KAMAR MANDI WT-3060 UPDATED", 2000, 2000)],
    )
    res3 = detail_finishes.extract_project_detail_finishes(pid, force=False)
    assert [s for _p, s, _sz, _h in calls] == ["A-201.cad"]
    assert res3["status"] == "ready"

    # force=True re-scans all selected sheets
    calls.clear()
    detail_finishes.extract_project_detail_finishes(pid, force=True)
    assert len(calls) == 2


def test_native_cad_room_extraction_height_bands_opening_deductions_and_volume(df_ws):
    pid, pdir = df_ws
    src = pdir / "source"

    # Note CAD Y-up -> in BIM Y-down world: CAD y=14000 is North (y_m=1.0), CAD y=12000 is South (y_m=3.0).
    # Room 1: BATHROOM (x=1000..4000mm -> 3.0m, y=12000..14000mm -> 2.0m) => Area = 6.0 m2, Perim = 10.0 m
    #   - South wall (y=12000): Door D1 800x2100mm sill=0mm
    #   - North wall (y=14000): Bovenlicht BV1 600x400mm sill=1800mm (top=2.2m, strictly below 2.4m!)
    #   - East wall (x=4000): Tall Window W2 1200x1800mm sill=900mm (spans 0.9..2.7m across dado & upper paint!)
    # Room 2: MASTER BEDROOM (x=6000..11000mm -> 5.0m, y=8000..12000mm -> 4.0m) => Area = 20.0 m2, Perim = 18.0 m
    #   - South wall (y=8000): INSERT door block DOOR-900 (900x2100mm, sill=0)
    #   - East wall (x=11000): INSERT window block WIN-1500 (1500x1200mm, sill=900mm)
    entities = [
        # Room 1 walls
        _wall_ent("w_b_n", [[1000, 14000], [4000, 14000]], openings=[{"kind": "window", "offset": 1000, "width": 600, "height": 400, "sill": 1800, "tag": "BV1"}]),
        _wall_ent("w_b_e", [[4000, 14000], [4000, 12000]], openings=[{"kind": "window", "offset": 400, "width": 1200, "height": 1800, "sill": 900, "tag": "W2"}]),
        _wall_ent("w_b_s", [[4000, 12000], [1000, 12000]], openings=[{"kind": "door", "offset": 1000, "width": 800, "height": 2100, "sill": 0, "tag": "D1"}]),
        _wall_ent("w_b_w", [[1000, 12000], [1000, 14000]]),
        _text_ent("lbl_bath", "KAMAR MANDI", 2500, 13000),
        # Room 2 walls
        _wall_ent("w_m_n", [[6000, 12000], [11000, 12000]]),
        _wall_ent("w_m_e", [[11000, 12000], [11000, 8000]]),
        _wall_ent("w_m_s", [[11000, 8000], [6000, 8000]]),
        _wall_ent("w_m_w", [[6000, 8000], [6000, 12000]]),
        _text_ent("lbl_bed", "MASTER BEDROOM", 8500, 10000),
        {
            "id": "ins_d900", "handle": "ins1", "type": "INSERT", "layer": "A-DOOR",
            "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": "DOOR-900", "x": 8500.0, "y": 8000.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0, "attribs": {},
        },
        {
            "id": "ins_w1500", "handle": "ins2", "type": "INSERT", "layer": "A-GLAZ",
            "aci": 4, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": "WIN-1500", "x": 11000.0, "y": 10000.0, "sx": 1.0, "sy": 1.0, "rotation": 90.0, "attribs": {},
        },
    ]
    _write_cad_sheet(src, "A-101.cad", sheet_no="A-101", title="FLOOR PLAN", entities=entities)

    doc = detail_finishes.save_detail_finishes(pid, {"status": "ready", **_sample_10_category_payload()})
    # Compute BEFORE bim_model.json exists!
    res = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc)
    summary = res["applied_summary"]
    assert summary["rooms_matched"] == 2
    by_mat = {t["code"]: t for t in summary["totals_by_material"]}

    # Bathroom floor HT-1: 6.0 m2 * 0.040m = 0.24 m3
    assert by_mat["HT-1"]["area_m2"] == pytest.approx(6.0, abs=1e-3)
    assert by_mat["HT-1"]["volume_m3"] == pytest.approx(0.24, abs=1e-5)

    # Bathroom ceramic dado WT-3060 (0..2.4m): 24.0 - 1.68 (D1) - 0.24 (BV1) - 1.80 (W2) = 20.28 m2
    assert by_mat["WT-3060"]["area_m2"] == pytest.approx(20.28, abs=1e-3)
    assert by_mat["WT-3060"]["volume_m3"] == pytest.approx(20.28 * 0.020, abs=1e-5)

    # Bathroom upper paint PT-WR (2.4..2.6m): 2.0 - 0.0 (D1) - 0.0 (BV1) - 0.24 (W2 top 2.4..2.6) = 1.76 m2
    assert by_mat["PT-WR"]["area_m2"] == pytest.approx(1.76, abs=1e-3)
    assert by_mat["PT-WR"]["volume_m3"] == pytest.approx(1.76 * 0.001, abs=1e-6)

    # Bathroom waterproofing WP-1: 6.0 + (10.0 - 0.8) * 0.3 = 8.76 m2, vol = 8.76 * 0.003 = 0.02628 m3
    assert by_mat["WP-1"]["area_m2"] == pytest.approx(8.76, abs=1e-3)
    assert by_mat["WP-1"]["volume_m3"] == pytest.approx(8.76 * 0.003, abs=1e-6)

    # Bedroom North feature wall WPC-1: 5.0 * 3.0 = 15.0 m2, vol = 15.0 * 0.018 = 0.27 m3
    assert by_mat["WPC-1"]["area_m2"] == pytest.approx(15.0, abs=1e-3)
    assert by_mat["WPC-1"]["volume_m3"] == pytest.approx(0.27, abs=1e-5)

    # Bedroom E/S/W paint PT-INT: (4+5+4)*3 = 39.0 - 0.9*2.1 (1.89) - 1.5*1.2 (1.80) = 35.31 m2
    assert by_mat["PT-INT"]["area_m2"] == pytest.approx(35.31, abs=1e-3)

    # Bedroom Skirting SK-1: 18.0 - 0.90 (door only, NOT window!) = 17.10 m; area = 1.71 m2; vol = 0.02565 m3
    assert by_mat["SK-1"]["length_m"] == pytest.approx(17.10, abs=1e-3)
    assert by_mat["SK-1"]["area_m2"] == pytest.approx(1.71, abs=1e-3)
    assert by_mat["SK-1"]["volume_m3"] == pytest.approx(1.71 * 0.015, abs=1e-5)

    # Ceiling CLG-WR: Bathroom (6.0 + 10.0*0.2 = 8.0) + Bedroom (20.0) = 28.0 m2
    assert by_mat["CLG-WR"]["area_m2"] == pytest.approx(28.0, abs=1e-3)
    bath_clg = next(c for c in res["bim_coverings"] if c["subtype"] == "ceiling" and c["room"] == "KAMAR MANDI")
    assert bath_clg["z_from_m"] == pytest.approx(2.6)


def test_cad_bulge_and_island_hole_room_area_and_feature_fallback(df_ws):
    pid, pdir = df_ws
    src = pdir / "source"
    # LWPOLYLINE room 6.0m x 4.0m with semicircular bay on East edge (bulge=1.0 on a 4.0m chord -> R=2m, area += 0.5*pi*4 = 6.283185 m2)
    # minus a 1.0m x 1.0m interior hole (1.0 m2) -> Net area = 24.0 + 6.283185 - 1.0 = 29.283185 m2!
    room_ent = {
        "id": "poly_lobby", "handle": "p1", "type": "LWPOLYLINE", "layer": "A-ROOM",
        "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
        "pts": [[2000.0, 2000.0], [8000.0, 2000.0, 1.0], [8000.0, 6000.0], [2000.0, 6000.0]],
        "holes": [[[3500.0, 3500.0], [4500.0, 3500.0], [4500.0, 4500.0], [3500.0, 4500.0]]],
        "closed": True,
    }
    _write_cad_sheet(
        src, "A-101.cad", sheet_no="A-101", title="LOBBY PLAN",
        entities=[room_ent, _text_ent("lbl_lob", "MAIN LOBBY", 5000, 4000), _text_ent("lbl_un", "STOREROOM", 13000, 4000)],
    )
    # Add an extra rectangular room for fallback test
    sc = cad_scene.load_cad_scene(src, "A-101.cad")
    sc["entities"].append({
        "id": "poly_store", "handle": "p2", "type": "LWPOLYLINE", "layer": "A-ROOM",
        "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
        "pts": [[11000.0, 2000.0], [15000.0, 2000.0], [15000.0, 6000.0], [11000.0, 6000.0]],
        "closed": True,
    })
    cad_scene.save_cad_scene(src, "A-101.cad", sc)

    doc = detail_finishes.save_detail_finishes(pid, {
        "status": "ready",
        "materials": [
            {"code": "ST-1", "name": "Marble Slab", "category": "floor_stone", "thickness_mm": 50.0},
            {"code": "WPC-1", "name": "WPC Accent", "category": "wall_panel", "thickness_mm": 18.0},
            {"code": "PT-1", "name": "General Paint", "category": "wall_paint", "thickness_mm": 1.0},
            {"code": "EP-1", "name": "Epoxy Store Floor", "category": "floor_epoxy", "thickness_mm": 3.0},
        ],
        "assignments": [
            {
                "id": "a_lob",
                "room_match": "LOBBY",
                "floor_code": "ST-1",
                "ceiling_height_m": 3.2,
                "wall_bands": [
                    {"code": "WPC-1", "z_from_m": 0.0, "z_to_m": 3.2, "faces": ["FEATURE"]},
                    {"code": "PT-1", "z_from_m": 0.0, "z_to_m": 3.2, "faces": ["OTHER"]},
                ],
            },
            {
                "id": "a_all",
                "room_match": "ALL",
                "floor_code": "EP-1",
                "ceiling_height_m": 2.8,
                "wall_bands": [{"code": "PT-1", "z_from_m": 0.0, "z_to_m": 2.8, "faces": ["ALL"]}],
            },
        ],
    })
    res = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc)
    assert res["applied_summary"]["rooms_matched"] == 2
    by_mat = {t["code"]: t for t in res["applied_summary"]["totals_by_material"]}
    expected_lobby_area = 24.0 + 0.5 * math.pi * 4.0 - 1.0
    assert by_mat["ST-1"]["area_m2"] == pytest.approx(expected_lobby_area, abs=1e-2)
    assert by_mat["EP-1"]["area_m2"] == pytest.approx(16.0, abs=1e-2)
    assert by_mat["WPC-1"]["area_m2"] > 0.0
    assert by_mat["PT-1"]["area_m2"] > 0.0


def test_aligned_bim_model_rooms_and_apply_preserves_user_shapes(df_ws):
    pid, pdir = df_ws
    # Pre-seed an existing user condition & shape in annotations.json
    ann_path = pdir / "takeoff_canvas" / "annotations.json"
    ann_path.parent.mkdir(parents=True, exist_ok=True)
    ann_path.write_text(json.dumps({
        "schema": "spline.takeoff_canvas.v1",
        "project_id": pid,
        "rev": 1,
        "sheets": [{"sheet_id": "A101.pdf", "units_per_px": 0.02 / M_PER_FT}],
        "conditions": [{"id": "c_user", "finish_tag": "USER-1", "name": "User Custom Countertop", "trade": "casework", "measure_role": "count"}],
        "shapes": [{"id": "sh_user", "sheet_id": "A101.pdf", "condition_id": "c_user", "measure_role": "count", "verts_norm": [[0.5, 0.5]], "computed": {"count": 2}}],
    }))

    # Seed an aligned bim_model with non-zero grid origin (origin_x_px=200, origin_y_px=150) & one 4m x 3m room
    bim = bim_model.save_bim(pid, {
        "levels": [{"index": 0, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 3.5, "ceiling_height_m": 2.8}],
        "sheet_alignments": {
            "A101.pdf": {
                "sheet_id": "A101.pdf", "floor_index": 0, "floor_name": "Ground Floor",
                "origin_x_px": 200.0, "origin_y_px": 150.0, "meters_per_px": 0.02, "rotation_deg": 0.0,
            }
        },
        "rooms": [{"name": "OFFICE 101", "floor_index": 0, "x_m": 2.0, "y_m": 1.5}],
        "elements": [
            {"id": "w1", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 4.0, "y2_m": 0.0, "thickness_m": 0.15, "height_m": 3.5, "source_sheet": "A101.pdf", "openings": []},
            {"id": "w2", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 4.0, "y1_m": 0.0, "x2_m": 4.0, "y2_m": 3.0, "thickness_m": 0.15, "height_m": 3.5, "source_sheet": "A101.pdf", "openings": []},
            {"id": "w3", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 4.0, "y1_m": 3.0, "x2_m": 0.0, "y2_m": 3.0, "thickness_m": 0.15, "height_m": 3.5, "source_sheet": "A101.pdf", "openings": [{"id": "d1", "kind": "door", "offset_m": 1.5, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0, "tag": "D1"}]},
            {"id": "w4", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 0.0, "y1_m": 3.0, "x2_m": 0.0, "y2_m": 0.0, "thickness_m": 0.15, "height_m": 3.5, "source_sheet": "A101.pdf", "openings": []},
        ],
    })

    doc = detail_finishes.save_detail_finishes(pid, {
        "status": "manual",
        "materials": [
            {"code": "FL-1", "name": "Vinyl Flooring LVT", "category": "floor_wood_vinyl", "thickness_mm": 12.0},
            {"code": "PT-1", "name": "Acrylic Wall Paint", "category": "wall_paint", "thickness_mm": 1.0},
            {"code": "SK-1", "name": "Wood Skirting", "category": "skirting", "thickness_mm": 15.0},
        ],
        "assignments": [
            {
                "id": "a_off",
                "room_match": "OFFICE",
                "floor_code": "FL-1",
                "ceiling_height_m": 2.8,
                "wall_bands": [{"code": "PT-1", "z_from_m": 0.0, "z_to_m": 2.8, "faces": ["ALL"]}],
                "skirting_code": "SK-1",
                "skirting_height_m": 0.10,
            }
        ],
    })

    out1 = detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc)
    assert out1["ok"] is True
    assert out1["applied_summary"]["rooms_matched"] == 1
    assert out1["coverings_count"] > 0

    # Check wall band inward normal points strictly into [0..4] x [0..3]
    north_cov = next(c for c in json.loads((pdir / "bim_model.json").read_text())["elements"] if c.get("subtype") == "wall_band" and c.get("face") == "N")
    assert north_cov["normal_m"] == [0.0, 1.0]
    assert north_cov["start_m"][1] == pytest.approx(0.075, abs=1e-4)  # offset inward by half wall thickness

    # Re-applying stays idempotent & preserves user shape
    out2 = detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc)
    ann_after = main._read_annotations(pid)
    assert any(s["id"] == "sh_user" for s in ann_after["shapes"])
    df_shapes = [s for s in ann_after["shapes"] if (s.get("origin") or {}).get("source") == "detail_finishes"]
    assert len(df_shapes) == out2["takeoff_shapes_count"]


def test_boq_classification_and_audit_volume_and_thickness(df_ws):
    pid, pdir = df_ws
    # Verify ALL finish keywords map to architectural while plumbing/electronics stay separated
    arch_samples = [
        "Keramik Dinding 30x60", "Homogeneous Tile 60x60", "HT 80x80", "Porcelain Slab",
        "Cat Dinding Interior", "WPC Wall Panel", "Fluted Panel Wood", "HPL Cladding",
        "Acoustic Wall Panel", "Plafon Gypsum 9mm", "Plafon PVC 8mm", "Plint Keramik 10cm",
        "Wood Skirting", "Waterproofing Membrane", "Batu Alam Andesit", "Parquet Oak",
        "Epoxy Floor Coating", "Terrazzo Cast In Situ",
    ]
    for desc in arch_samples:
        assert boq_export.classify_discipline(description=desc) == "architectural", desc

    assert boq_export.classify_discipline(description="PVC Pipe DN50") == "plumbing"
    assert boq_export.classify_discipline(description="Cat6A UTP Cable") == "electronics"

    src = pdir / "source"
    _write_cad_sheet(
        src, "A-101.cad", sheet_no="A-101", title="GROUND FLOOR PLAN",
        entities=[
            _wall_ent("w1", [[1000, 1000], [5000, 1000], [5000, 4000], [1000, 4000], [1000, 1000]],
                      openings=[{"kind": "door", "seg_index": 0, "offset": 1000, "width": 800, "height": 2100, "sill": 0, "tag": "D1"}]),
            _text_ent("t1", "KAMAR MANDI", 3000, 2500),
        ],
    )
    doc = detail_finishes.save_detail_finishes(pid, {"status": "ready", **_sample_10_category_payload()})
    detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc)

    boq = boq_export.build(pid, units="metric", include_audit=True)
    arch_disc = next(d for d in boq["disciplines"] if d["key"] == "architectural")
    arch_items = [it for ar in arch_disc["areas"] for it in ar["items"]]
    ht_item = next(it for it in arch_items if it["tag"] == "HT-1")
    assert ht_item["unit"] == "m²"
    assert ht_item["qty"] == pytest.approx(13.2, abs=1e-2)  # 12.0 m² net + 10% waste
    assert ht_item["thickness_mm"] == pytest.approx(40.0)
    assert ht_item["volume_m3"] == pytest.approx(0.48, abs=1e-4)
    assert "Vol: 0.4800 m³" in ht_item["remarks"]

    xlsx_bytes = boq_export.xlsx(boq, include_audit=True)
    wb = openpyxl.load_workbook(io.BytesIO(xlsx_bytes), data_only=False)
    assert "02_ARCHITECTURAL" in wb.sheetnames
    assert "Measurement_Audit" in wb.sheetnames

    ws_arch = wb["02_ARCHITECTURAL"]
    assert [ws_arch.cell(row=5, column=c).value for c in range(1, 13)] == [
        "No.", "Description", "Spec / Tag", "Qty", "Unit",
        "Material Rate", "Install Rate", "Unit Rate", "Total Price",
        "Remarks", "Base Material Cost", "Base Labor Cost",
    ]
    ws_aud = wb["Measurement_Audit"]
    aud_hdrs = [ws_aud.cell(row=1, column=c).value for c in range(1, 14)]
    assert aud_hdrs[9:11] == ["Thickness (mm)", "Volume (m³)"]
    ann = main._read_annotations(pid)
    assert ws_aud.max_row == 1 + len(ann["shapes"])

    # Measurement_Audit Net Qty stays net (12.0 m²) while 02_ARCHITECTURAL carries waste (13.2 m²), and ceiling reads "ceiling area"
    ht_aud = next(r for r in boq["audit_rows"] if r["tag"] == "HT-1")
    assert ht_aud["qty"] == pytest.approx(12.0, abs=1e-2)
    clg_aud = next(r for r in boq["audit_rows"] if r["tag"] == "CLG-WR")
    assert clg_aud["measure"] == "ceiling area"

    # With 0% waste, Bill Qty equals Net Qty (12.0 m²)
    zero_payload = _sample_10_category_payload()
    for m in zero_payload["materials"]:
        m["waste_pct"] = 0.0
    doc0 = detail_finishes.save_detail_finishes(pid, {"status": "ready", **zero_payload})
    detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc0)
    boq0 = boq_export.build(pid, units="metric", include_audit=False)
    arch0 = [it for ar in next(d for d in boq0["disciplines"] if d["key"] == "architectural")["areas"] for it in ar["items"]]
    assert next(it for it in arch0 if it["tag"] == "HT-1")["qty"] == pytest.approx(12.0, abs=1e-2)


def test_schedule_auto_detail_finishes_coalesces_and_completes(df_ws, monkeypatch: pytest.MonkeyPatch):
    pid, pdir = df_ws
    src = pdir / "source"
    _write_cad_sheet(
        src, "A-101.cad", sheet_no="A-101", title="FINISH PLAN",
        entities=[
            _wall_ent("w1", [[1000, 1000], [4000, 1000], [4000, 3000], [1000, 3000], [1000, 1000]]),
            _text_ent("t1", "BATHROOM", 2500, 2000),
        ],
    )

    # 1. Signed-out path writes sign_in_required cleanly without raising
    monkeypatch.setattr(ai_features, "vision_available", lambda: False)
    detail_finishes.schedule_auto_detail_finishes(pid)
    assert detail_finishes.wait_for_auto_detail_finishes(pid, timeout_s=5.0) is True
    assert detail_finishes.load_detail_finishes(pid)["status"] == "sign_in_required"

    # 2. Signed-in / VISION_CALLER path auto-extracts, applies BIM coverings & syncs takeoffs
    payload = _sample_10_category_payload()
    detail_finishes.VISION_CALLER = lambda *_a, **_kw: payload
    detail_finishes.schedule_auto_detail_finishes(pid, force=True)
    detail_finishes.schedule_auto_detail_finishes(pid, force=True)  # coalesces cleanly
    assert detail_finishes.wait_for_auto_detail_finishes(pid, timeout_s=10.0) is True

    loaded = detail_finishes.load_detail_finishes(pid)
    assert loaded["status"] == "ready"
    assert loaded["applied_summary"]["rooms_matched"] == 1
    assert loaded["applied_summary"]["coverings_count"] > 0
    ann = main._read_annotations(pid)
    assert any((s.get("origin") or {}).get("source") == "detail_finishes" for s in ann["shapes"])


def test_detail_sheet_exclusion_and_structured_label_filtering(df_ws):
    pid, pdir = df_ws
    src = pdir / "source"
    # Multi-sheet CAD bundle where Sheet 1 is floor plan and Sheet 2 is plural "INTERIOR FINISH DETAILS"
    sc1 = cad_scene.create_blank_cad_scene("fitout.cad", "GROUND FLOOR PLAN", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-101")
    sc1["sheet_id"] = "fitout.cad#1"
    sc1["entities"] = [
        _wall_ent("w_rec", [[1000, 1000], [6000, 1000], [6000, 5000], [1000, 5000], [1000, 1000]]),
        _wall_ent("w_brd", [[6000, 1000], [12000, 1000], [12000, 6000], [6000, 6000], [6000, 1000]]),
        _text_ent("t_rec", "RECEPTION", 3500, 3000),
        _text_ent("t_brd", "BOARDROOM", 9000, 3500),
    ]
    sc2 = cad_scene.create_blank_cad_scene("fitout.cad", "INTERIOR FINISH DETAILS", units_code="mm", width=20000.0, height=15000.0, sheet_no="A-201")
    sc2["sheet_id"] = "fitout.cad#2"
    sc2["entities"] = [
        # Closed detail elevation box + structured MAT|/BAND|/ASSIGN| lines that must NEVER leak into rooms!
        {"id": "elev_box", "handle": "eb1", "type": "LWPOLYLINE", "layer": "A-DETAIL", "aci": 7, "color": None,
         "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
         "pts": [[2000, 2000], [8000, 2000], [8000, 5000], [2000, 5000]], "closed": True},
        _text_ent("t_leak1", "MAT|WT-BACK|Keramik|wall_ceramic|20|#e2d6c3|10|Dado", 3000, 3000),
        _text_ent("t_leak2", "PANTRY WALL ELEVATION (WT-BACK z=0.90-1.50m)", 4000, 3500),
        _text_ent("t_leak3", "BAND|PANTRY|PT-OFF|0.0|0.90|ALL", 5000, 4000),
    ]
    cad_scene.write_cad_bundle(src, "fitout", [sc1, sc2], orig_name="fitout.dxf", orig_sha256="shafit", converted_from="dxf", split_mode="layouts")

    doc = detail_finishes.save_detail_finishes(pid, {
        "status": "ready",
        "materials": [{"code": "PT-1", "name": "Paint", "category": "wall_paint", "thickness_mm": 1.0}],
        "assignments": [
            {"id": "a1", "room_match": "RECEPTION", "ceiling_height_m": 3.0, "wall_bands": [{"code": "PT-1", "z_from_m": 0.0, "z_to_m": 3.0, "faces": ["ALL"]}]},
            {"id": "a2", "room_match": "BOARDROOM", "ceiling_height_m": 3.0, "wall_bands": [{"code": "PT-1", "z_from_m": 0.0, "z_to_m": 3.0, "faces": ["ALL"]}]},
        ],
    })
    res = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc)
    room_names = {rm["name"] for rm in res["rooms"]}
    assert room_names == {"RECEPTION", "BOARDROOM"}


def test_opening_specificity_sill_attrib_and_no_corner_bleed(df_ws):
    pid, pdir = df_ws
    src = pdir / "source"
    # Room: 5.0m x 4.0m (x=1000..6000mm, y=1000..5000mm), Area=20.0m2, Perim=18.0m
    # - South wall (y=1000): DOOR-800x2100 at x=2000 (TAG="P1"), plus WINDOW-2000x1500 with SILL="600" at x=4500 (1.5m from SE corner!)
    # - West wall (x=1000): DOOR-900 at y=4250 (0.75m from NW corner!)
    entities = [
        _wall_ent("w1", [[1000, 1000], [6000, 1000], [6000, 5000], [1000, 5000], [1000, 1000]]),
        _text_ent("lbl_rm", "KAMAR MANDI", 3500, 3000),
        {
            "id": "ins_d800", "handle": "d1", "type": "INSERT", "layer": "A-DOOR",
            "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": "DOOR-800x2100", "x": 2000.0, "y": 1000.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
            "attribs": {"TAG": "P1"},
        },
        {
            "id": "ins_w2000", "handle": "w2", "type": "INSERT", "layer": "A-GLAZ",
            "aci": 4, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": "WINDOW-2000x1500", "x": 4500.0, "y": 1000.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
            "attribs": {"SILL": "600"},
        },
        {
            "id": "ins_d900", "handle": "d2", "type": "INSERT", "layer": "A-DOOR",
            "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": "DOOR-900", "x": 1000.0, "y": 4250.0, "sx": 1.0, "sy": 1.0, "rotation": 90.0,
            "attribs": {},
        },
    ]
    _write_cad_sheet(src, "A-101.cad", sheet_no="A-101", title="FLOOR PLAN", entities=entities)

    # Also seed a stale bim_model whose South wall carries a generic 0.90m opening at x=2000 (must lose to 0.80m CAD INSERT!)
    bim_model.save_bim(pid, {
        "levels": [{"index": 0, "name": "Level 1", "elevation_m": 0.0, "height_m": 3.0, "ceiling_height_m": 2.6}],
        "elements": [
            {"id": "bw_s", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 1.0, "y1_m": 14.0, "x2_m": 6.0, "y2_m": 14.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad",
             "openings": [{"id": "op_gen", "kind": "door", "offset_m": 0.55, "width_m": 0.90, "height_m": 2.1, "sill_m": 0.0, "tag": "D"}]},
            {"id": "bw_e", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 6.0, "y1_m": 14.0, "x2_m": 6.0, "y2_m": 10.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
            {"id": "bw_n", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 6.0, "y1_m": 10.0, "x2_m": 1.0, "y2_m": 10.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
            {"id": "bw_w", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 1.0, "y1_m": 10.0, "x2_m": 1.0, "y2_m": 14.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        ],
    })

    doc = detail_finishes.save_detail_finishes(pid, {"status": "ready", **_sample_10_category_payload()})
    res = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc)
    assert len(res["rooms"]) == 1
    segs_by_face = {s["face"]: s for s in res["rooms"][0]["segments"]}

    # East & North walls must have ZERO phantom corner bleed openings!
    assert segs_by_face["E"]["openings"] == []
    assert segs_by_face["N"]["openings"] == []

    # South wall must keep exact 0.80m door (NOT 0.90m generic) and 2.0m window with sill=0.60m (NOT 0.90m)!
    s_ops = segs_by_face["S"]["openings"]
    assert len(s_ops) == 2
    s_by_kind = {o["kind"]: o for o in s_ops}
    assert s_by_kind["door"]["width_m"] == pytest.approx(0.80)
    assert s_by_kind["window"]["width_m"] == pytest.approx(2.00)
    assert s_by_kind["window"]["sill_m"] == pytest.approx(0.60)

    # West wall keeps 0.90m door
    assert len(segs_by_face["W"]["openings"]) == 1
    assert segs_by_face["W"]["openings"][0]["width_m"] == pytest.approx(0.90)


def test_finish_modifiers_top_level_fill_and_12_decimal_scale(df_ws):
    pid, pdir = df_ws
    src = pdir / "source"
    sid = _write_cad_sheet(
        src, "A-101.cad", sheet_no="A-101", title="FLOOR PLAN",
        entities=[
            _wall_ent("w1", [[1000, 1000], [5000, 1000], [5000, 4000], [1000, 4000], [1000, 1000]]),
            _text_ent("t1", "KAMAR MANDI", 3000, 2500),
        ],
    )
    sc = cad_scene.load_cad_scene(src, sid)
    cad_upp = round(float(sc["viewport"]["units_per_px"]), 12)

    doc = detail_finishes.save_detail_finishes(pid, {"status": "ready", **_sample_10_category_payload()})
    detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc)
    ann = main._read_annotations(pid)

    # 12-decimal units_per_px preserved identically to cad_scene
    sh_entry = next(s for s in ann["sheets"] if s["sheet_id"] == sid)
    assert sh_entry["units_per_px"] == cad_upp

    # Conditions carry fill == color for HatchSwatch
    df_conds = [c for c in ann["conditions"] if c.get("detail_finishes_source") == "detail_finishes"]
    assert df_conds and all(c.get("fill") == c.get("color") and str(c.get("fill")).startswith("#") for c in df_conds)

    # Top-level drop_ceiling_riser_m, upturn_m, and net_perimeter_m preserved on takeoff shapes
    ceil_sh = next(s for s in ann["shapes"] if (s.get("origin") or {}).get("subtype") == "ceiling")
    assert ceil_sh["drop_ceiling_riser_m"] == pytest.approx(0.2)
    wp_sh = next(s for s in ann["shapes"] if (s.get("origin") or {}).get("subtype") == "waterproofing")
    assert wp_sh["upturn_m"] == pytest.approx(0.3)
    assert wp_sh["net_perimeter_m"] == pytest.approx(14.0)


def test_superseded_cad_voids_detail_regions_and_curved_2pt_arcs(df_ws):
    import math
    pid, pdir = df_ws
    src = pdir / "source"

    # Rev 1 (marked superseded_by Rev2) has a bisecting wall at x=5000mm that MUST be skipped!
    _write_cad_sheet(
        src, "Rev1.cad", sheet_no="A-101", title="FLOOR PLAN REV 1",
        entities=[
            _wall_ent("w_old", [[1000, 1000], [5000, 1000], [5000, 7000], [1000, 7000], [1000, 1000]]),
            _text_ent("t_old", "ATRIUM WITH VOID HOLE ROOM C", 3000, 4000),
        ],
    )
    rec = store.get_project(pid)
    rec["source_files"] = [
        {"name": "Rev1.cad", "superseded_by": "Rev2.cad"},
        {"name": "Rev2.cad", "rev": 2},
    ]
    (pdir / "project.json").write_text(json.dumps(rec), encoding="utf-8")

    # Rev 2:
    # - ATRIUM WITH VOID HOLE ROOM C: 10x8m (1000..11000 x 1000..9000) enclosing 2x2m wall-enclosed "VOID SHAFT" (5000..7000 x 4000..6000) -> 76.0 m2
    # - 2-vertex closed bulge circle (diameter 4.0m, R=2.0m -> pi * 4 = 12.566 m2) on A-ROOM labeled "ROTUNDA"
    # - 1:20 detail_region box (15000..19000 x 1000..5000) + A-DETAIL layer box -> both excluded!
    sc2 = cad_scene.create_blank_cad_scene("Rev2.cad", "FLOOR PLAN REV 2", units_code="mm", width=25000.0, height=15000.0, sheet_no="A-101")
    sc2["units"]["detail_regions"] = [
        {"id": "vp_1", "label": "Detail (20)", "minX": 15000.0, "minY": 1000.0, "maxX": 19000.0, "maxY": 5000.0, "scale_multiplier": 0.2}
    ]
    sc2["entities"] = [
        _wall_ent("w_atr", [[1000, 1000], [11000, 1000], [11000, 9000], [1000, 9000], [1000, 1000]]),
        _wall_ent("w_void", [[5000, 4000], [7000, 4000], [7000, 6000], [5000, 6000], [5000, 4000]]),
        _text_ent("t_atr", "ATRIUM WITH VOID HOLE ROOM C", 3000, 2500),
        _text_ent("t_void", "VOID SHAFT", 6000, 5000),
        {
            "id": "rotunda_2pt", "handle": "rot1", "type": "LWPOLYLINE", "layer": "A-ROOM", "aci": 7, "color": None,
            "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "pts": [[20000.0, 4000.0, 1.0], [24000.0, 4000.0, 1.0]], "closed": True,
        },
        _text_ent("t_rot", "ROTUNDA", 22000, 4000),
        _wall_ent("w_vp_inset", [[15500, 1500], [18500, 1500], [18500, 4500], [15500, 4500], [15500, 1500]]),
        _text_ent("t_vp_inset", "DETAIL 1:20 WALL", 17000, 3000),
        {
            "id": "adet_box", "handle": "ad1", "type": "LWPOLYLINE", "layer": "A-DETAIL", "aci": 7, "color": None,
            "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "pts": [[15500, 6000], [18500, 6000], [18500, 8000], [15500, 8000]], "closed": True,
        },
        _text_ent("t_adet", "DETAIL 1:20 CALLOUT", 17000, 7000),
    ]
    cad_scene.write_cad_bundle(src, "Rev2", [sc2], orig_name="Rev2.dxf", orig_sha256="sharev2", converted_from="dxf", split_mode="layouts")

    # Seed bim_model from Rev2 walls (including the bisecting Rev2 atrium + shaft walls)
    bim_model.save_bim(pid, {
        "levels": [{"index": 0, "name": "Level 1", "elevation_m": 0.0, "height_m": 3.0, "ceiling_height_m": 2.8}],
        "elements": [
            {"id": "bw1", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 1.0, "y1_m": 14.0, "x2_m": 11.0, "y2_m": 14.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "bw2", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 11.0, "y1_m": 14.0, "x2_m": 11.0, "y2_m": 6.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "bw3", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 11.0, "y1_m": 6.0, "x2_m": 1.0, "y2_m": 6.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "bw4", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 1.0, "y1_m": 6.0, "x2_m": 1.0, "y2_m": 14.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "vs1", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 5.0, "y1_m": 11.0, "x2_m": 7.0, "y2_m": 11.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "vs2", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 7.0, "y1_m": 11.0, "x2_m": 7.0, "y2_m": 9.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "vs3", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 7.0, "y1_m": 9.0, "x2_m": 5.0, "y2_m": 9.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
            {"id": "vs4", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 5.0, "y1_m": 9.0, "x2_m": 5.0, "y2_m": 11.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "Rev2.cad", "openings": []},
        ],
    })

    doc = detail_finishes.save_detail_finishes(pid, {
        "status": "ready",
        "materials": [{"code": "HT-1", "name": "Tile", "category": "floor_ceramic", "thickness_mm": 40.0, "waste_pct": 10.0}],
        "assignments": [
            {"id": "a1", "room_match": "ATRIUM WITH VOID HOLE ROOM C", "floor_code": "HT-1"},
            {"id": "a2", "room_match": "ROTUNDA", "floor_code": "HT-1"},
        ],
    })
    res = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc)
    by_name = {rm["name"]: rm for rm in res["rooms"]}
    assert set(by_name.keys()) == {"ATRIUM WITH VOID HOLE ROOM C", "ROTUNDA"}
    assert by_name["ATRIUM WITH VOID HOLE ROOM C"]["area_m2"] == pytest.approx(76.0, abs=0.05)
    assert by_name["ROTUNDA"]["area_m2"] == pytest.approx(math.pi * 4.0, abs=0.05)


def test_imperial_cm_openings_skirting_commit_waste_and_overlap_guard(df_ws):
    import overlap_guard
    from modules.estimator_guide import pipeline
    from modules.estimator_guide.engines import takeoff as T

    pid, pdir = df_ws
    src = pdir / "source"

    # 1. cm sheet ($INSUNITS=5): STOREFRONT-450x300cm -> 4.5 x 3.0 m (NOT 0.45 x 0.30!)
    sc_cm = cad_scene.create_blank_cad_scene("mall.cad", "RETAIL CM", units_code="cm", width=2000.0, height=1500.0, sheet_no="A-101")
    sc_cm["entities"] = [
        _wall_ent("w_cm", [[200, 200], [1000, 200], [1000, 800], [200, 800], [200, 200]]),
        _text_ent("t_cm", "SHOWROOM", 600, 500),
        {
            "id": "sf1", "handle": "sf1", "type": "INSERT", "layer": "A-GLAZ", "aci": 4, "color": None,
            "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": "STOREFRONT-450x300cm", "x": 600.0, "y": 200.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
            "attribs": {"WIDTH": "450cm", "HEIGHT": "300cm", "SILL": "0"},
        },
    ]
    cad_scene.write_cad_bundle(src, "mall", [sc_cm], orig_name="mall.dxf", orig_sha256="shacm", converted_from="dxf", split_mode="layouts")
    doc_cm = detail_finishes.save_detail_finishes(pid, {
        "status": "ready",
        "materials": [{"code": "PT-1", "name": "Paint", "category": "wall_paint", "thickness_mm": 1.0}],
        "assignments": [{"id": "a_sr", "room_match": "SHOWROOM", "ceiling_height_m": 3.5,
                         "wall_bands": [{"code": "PT-1", "z_from_m": 0.0, "z_to_m": 3.5, "faces": ["S"]}]}],
    })
    res_cm = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc_cm)
    s_cm_ops = next(s["openings"] for s in res_cm["rooms"][0]["segments"] if s["face"] == "S")
    assert len(s_cm_ops) == 1
    assert s_cm_ops[0]["width_m"] == pytest.approx(4.50)
    assert s_cm_ops[0]["height_m"] == pytest.approx(3.00)
    assert s_cm_ops[0]["sill_m"] == pytest.approx(0.0)

    # 2. Imperial inches sheet ($INSUNITS=1): W1 60"x48" SILL="36\"" + D-ROLL 120"x120" + shared partition rooms
    (src / "mall.cad").unlink()
    sc_in = cad_scene.create_blank_cad_scene("wh.cad", "WAREHOUSE IN", units_code="in", width=600.0, height=400.0, sheet_no="A-101")
    sc_in["entities"] = [
        _wall_ent("w1", [[60, 60], [240, 60], [240, 204], [60, 204], [60, 60]]),
        _wall_ent("w2", [[240, 60], [336, 60], [336, 204], [240, 204], [240, 60]]),
        _text_ent("t1", "SITE OFFICE", 150, 132),
        _text_ent("t2", "RESTROOM", 288, 132),
        {
            "id": "win_in", "handle": "wi1", "type": "INSERT", "layer": "A-GLAZ", "aci": 4, "color": None,
            "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": 'WIN-60"x48"', "x": 150.0, "y": 60.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
            "attribs": {"SILL": '36"'},
        },
        {
            "id": "dr_in", "handle": "di1", "type": "INSERT", "layer": "A-DOOR", "aci": 3, "color": None,
            "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0,
            "block": 'D-ROLL-120"x120"', "x": 288.0, "y": 204.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
            "attribs": {},
        },
    ]
    cad_scene.write_cad_bundle(src, "wh", [sc_in], orig_name="wh.dxf", orig_sha256="shain", converted_from="dxf", split_mode="layouts")
    doc_in = detail_finishes.save_detail_finishes(pid, {
        "status": "ready",
        "materials": [
            {"code": "WT-1", "name": "Wall Ceramic", "category": "wall_ceramic", "thickness_mm": 20.0, "waste_pct": 10.0},
            {"code": "PT-1", "name": "Wall Paint", "category": "wall_paint", "thickness_mm": 1.0, "waste_pct": 5.0},
            {"code": "SK-1", "name": "Skirting 4in", "category": "skirting", "thickness_mm": 15.0, "waste_pct": 8.0},
            {"code": "HT-1", "name": "Floor Tile", "category": "floor_ceramic", "thickness_mm": 35.0, "waste_pct": 10.0},
            {"code": "CLG-1", "name": "Ceiling", "category": "ceiling", "thickness_mm": 12.0, "waste_pct": 8.0},
            {"code": "WP-1", "name": "Waterproofing", "category": "waterproofing", "thickness_mm": 3.0, "waste_pct": 12.0},
        ],
        "assignments": [
            {
                "id": "a_all", "room_match": "ALL", "floor_code": "HT-1", "ceiling_code": "CLG-1",
                "ceiling_height_m": 2.7432, "skirting_code": "SK-1", "skirting_height_m": 0.1016,
                "waterproofing_code": "WP-1", "waterproofing_upturn_m": 0.3048,
                "wall_bands": [
                    {"code": "WT-1", "z_from_m": 0.0, "z_to_m": 1.2192, "faces": ["ALL"]},
                    {"code": "PT-1", "z_from_m": 1.2192, "z_to_m": 2.7432, "faces": ["ALL"]},
                ],
            }
        ],
    })
    comp_in = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc_in)
    res_in = detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc_in)

    # Check 60"x48" sill=36" -> 1.524x1.2192 sill=0.9144, and 120"x120" -> 3.048x3.048
    off_rm = next(r for r in comp_in["rooms"] if r["name"] == "SITE OFFICE")
    off_s_op = next(s["openings"][0] for s in off_rm["segments"] if s["face"] == "S")
    assert off_s_op["width_m"] == pytest.approx(1.524, abs=1e-3)
    assert off_s_op["height_m"] == pytest.approx(1.2192, abs=1e-3)
    assert off_s_op["sill_m"] == pytest.approx(0.9144, abs=1e-3)

    # Check bim_coverings & conditions carry waste_pct + buildup + trade="wall covering"
    assert all(c.get("waste_pct") is not None and c["waste_pct"] > 0 for c in comp_in["bim_coverings"])
    wt_cond = next(c for c in comp_in["conditions"] if c["finish_tag"] == "WT-1")
    assert wt_cond["trade"] == "wall covering"
    assert wt_cond["waste_pct"] == pytest.approx(10.0)
    assert wt_cond["buildup"][0]["waste_pct"] == pytest.approx(0.10)

    # Check SK-1 computed has NO area_sf and ann["units"] == "imperial"
    ann = main._read_annotations(pid)
    assert ann["units"] == "imperial"
    sk_shs = [s for s in ann["shapes"] if (s.get("origin") or {}).get("subtype") == "skirting"]
    assert sk_shs and all("area_sf" not in (s.get("computed") or {}) for s in sk_shs)

    # Immediate ScopeItem commit of SK-1 buildup NEVER produces "Needs a quantity"
    from modules.estimator_guide.model import BuildupComponent, Measure, ScopeItem, WorksheetModel
    sk_cond = next(c for c in ann["conditions"] if c["finish_tag"] == "SK-1")
    sk_lf = sum(float(s["computed"]["perimeter_lf"]) for s in sk_shs)
    m = Measure(source="canvas", perimeter_lf=sk_lf)
    si = ScopeItem(
        id="si_sk1", finish_tag="SK-1", trade=sk_cond["trade"], measure=m,
        buildup=[BuildupComponent(**b) for b in sk_cond["buildup"]],
    )
    wm = WorksheetModel(project_id=pid, units_system="imperial", scope_items=[si])
    T.run_takeoff(wm)
    sk_el = next(ln for ln in wm.estimate_lines if ln.finish_tag == "SK-1")
    assert not sk_el.needs_qty
    assert sk_el.waste_pct == pytest.approx(0.08)
    assert sk_el.qty == pytest.approx(sk_lf * 1.08, rel=1e-3)

    # Overlap guard produces ZERO false double counts across stacked Z-bands & shared walls
    overlaps = overlap_guard.find_overlaps(
        ann["shapes"], ann["conditions"], {"wh.cad": {"aspect": 1.5, "ft_per_unit": 100.0}}, metric=False
    )
    assert overlaps == []


def test_sheet_image_attdef_coords_and_plan_indexer_sheet_no_title_protection(df_ws):
    import local_plan_indexer
    import sheet_image

    pid, pdir = df_ws
    src = pdir / "source"
    sc1 = cad_scene.create_blank_cad_scene("cafe.cad", "CAFE FLOOR PLAN", units_code="mm", width=21000.0, height=15000.0, sheet_no="A-101")
    sc1["sheet_id"] = "cafe.cad#1"
    sc1["blocks"] = {
        "TITLE_BLK": {
            "base": [0.0, 0.0],
            "entities": [
                {"type": "ATTDEF", "tag": "SHEET_NO", "x": 19500.0, "y": 1200.0, "height": 300.0, "layer": "A-TB"},
                {"type": "ATTDEF", "tag": "SHEET_TITLE", "x": 18000.0, "y": 2200.0, "height": 300.0, "layer": "A-TB"},
            ],
        }
    }
    sc1["entities"] = [
        {"id": "tb1", "type": "INSERT", "layer": "A-TB", "block": "TITLE_BLK", "x": 0.0, "y": 0.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
         "attribs": {"SHEET_NO": "A-101", "SHEET_TITLE": "CAFE FLOOR PLAN"}},
        # Door tag D3 inside lower-right floor area must NOT hijack A-101!
        {"id": "d3", "type": "INSERT", "layer": "A-DOOR", "block": "DOOR-800x2100", "x": 16250.0, "y": 3500.0, "sx": 1.0, "sy": 1.0, "rotation": 0.0,
         "attribs": {"TAG": "D3"}},
    ]
    sc2 = cad_scene.create_blank_cad_scene("cafe.cad", "SCHOOL FINISH DETAILS", units_code="mm", width=21000.0, height=15000.0, sheet_no="A-201")
    sc2["sheet_id"] = "cafe.cad#2"
    sc2["entities"] = [
        # Loose interior detail callout must NOT overwrite cad_title "SCHOOL FINISH DETAILS"!
        _text_ent("t_det", "Classroom 1 Wall Detail", 5000, 10000),
    ]
    cad_scene.write_cad_bundle(src, "cafe", [sc1, sc2], orig_name="cafe.dxf", orig_sha256="shacafe", converted_from="dxf", split_mode="layouts")

    # 1. sheet_image places SHEET_NO at ATTDEF x=19500 (nx ~ 0.93), NOT x=0 (nx=0.0)
    _words, lines_out, _blocks, _W, _H = sheet_image.cad_scene_words_and_lines(sc1)
    a101_line = next(ln for ln in lines_out if ln["text"] == "A-101")
    assert a101_line["bbox"][0] >= 0.85 and a101_line["bbox"][1] >= 0.80

    # 2. local_plan_indexer keeps A-101 (not D3) and SCHOOL FINISH DETAILS (not Classroom 1 Wall Detail)
    pi_res = local_plan_indexer.index_drawings_locally(pid, pdir, [{"name": "cafe.cad"}])
    rows = next(iter(pi_res["drawings"]["sheet_index"].values()))
    r1 = next(r for r in rows if r["page"] == 1)
    r2 = next(r for r in rows if r["page"] == 2)
    assert r1["sheet_no"] == "A-101"
    assert r2["sheet_no"] == "A-201"
    assert "FINISH DETAILS" in (r2.get("title") or "").upper()


def test_nested_wall_enclosed_void_shaft_not_reemitted_with_bim_room_centroid(df_ws):
    from shapely.geometry import Point, Polygon

    pid, pdir = df_ws
    src = pdir / "source"

    # Outer 10x8 m ATRIUM WITH VOID HOLE ROOM C -> BIM world [0..10] x [0..8], center (5.0, 4.0)
    # Inner 2x2 m wall-enclosed VOID SHAFT -> BIM world [4..6] x [3..5], center (5.0, 4.0)
    # Sheet is 20000 x 10000 mm -> CAD y in [2000..10000] maps to BIM y in [0.0..8.0].
    _write_cad_sheet(
        src,
        "A-101.cad",
        sheet_no="A-101",
        title="ATRIUM FLOOR PLAN",
        width_mm=20000.0,
        height_mm=10000.0,
        entities=[
            _wall_ent("w_atr", [[0, 2000], [10000, 2000], [10000, 10000], [0, 10000], [0, 2000]]),
            _wall_ent("w_void", [[4000, 5000], [6000, 5000], [6000, 7000], [4000, 7000], [4000, 5000]]),
            _text_ent("t_atr", "ATRIUM WITH VOID HOLE ROOM C", 2000, 8000),
            _text_ent("t_void", "VOID SHAFT", 5000, 6000),
        ],
    )

    bim_walls = [
        {"id": "bw1", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 10.0, "y2_m": 0.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "bw2", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 10.0, "y1_m": 0.0, "x2_m": 10.0, "y2_m": 8.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "bw3", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 10.0, "y1_m": 8.0, "x2_m": 0.0, "y2_m": 8.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "bw4", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 0.0, "y1_m": 8.0, "x2_m": 0.0, "y2_m": 0.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "vs1", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 4.0, "y1_m": 3.0, "x2_m": 6.0, "y2_m": 3.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "vs2", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 6.0, "y1_m": 3.0, "x2_m": 6.0, "y2_m": 5.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "vs3", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 6.0, "y1_m": 5.0, "x2_m": 4.0, "y2_m": 5.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
        {"id": "vs4", "kind": "wall", "discipline": "architectural", "floor_index": 0, "x1_m": 4.0, "y1_m": 5.0, "x2_m": 4.0, "y2_m": 3.0, "thickness_m": 0.15, "height_m": 3.0, "source_sheet": "A-101.cad", "openings": []},
    ]
    # Synthetic bim["rooms"] bbox centroid (5.0, 4.0) sits directly inside the 2x2 m VOID SHAFT!
    bim_doc = bim_model.save_bim(pid, {
        "levels": [{"index": 0, "name": "Level 1", "elevation_m": 0.0, "height_m": 3.0, "ceiling_height_m": 2.8}],
        "rooms": [{"name": "ATRIUM WITH VOID HOLE ROOM C", "floor_index": 0, "x_m": 5.0, "y_m": 4.0}],
        "elements": bim_walls,
    })

    doc = detail_finishes.save_detail_finishes(pid, {
        "status": "ready",
        "materials": [
            {"code": "HT-1", "name": "Homogeneous Tile 60x60", "category": "floor_ceramic", "thickness_mm": 40.0, "waste_pct": 10.0},
        ],
        "assignments": [
            {"id": "a_atr", "room_match": "ATRIUM WITH VOID HOLE ROOM C", "floor_code": "HT-1"},
        ],
    })

    # 1. Direct _extract_rooms_from_bim with synthetic bim["rooms"] centroid at (5.0, 4.0)
    bim_rooms_a = detail_finishes._extract_rooms_from_bim(
        pid,
        bim_doc,
        {"sheets": [], "conditions": [], "shapes": []},
        None,
        [(0, "ATRIUM WITH VOID HOLE ROOM C", 2.0, 2.0), (0, "VOID SHAFT", 5.0, 4.0)],
        {},
        void_polys_by_floor={0: [Point(5.0, 4.0).buffer(0.05)]},
    )
    assert len(bim_rooms_a) == 1
    assert bim_rooms_a[0]["name"] == "ATRIUM WITH VOID HOLE ROOM C"
    assert bim_rooms_a[0]["area_m2"] == pytest.approx(76.0, abs=0.05)
    assert bim_rooms_a[0]["perimeter_m"] == pytest.approx(44.0, abs=0.05)

    # 2. Fix 2 guard: even if void_markers missed the inner shaft, fl_void_geoms suppresses the 4.0 m2 polygon
    bim_rooms_b = detail_finishes._extract_rooms_from_bim(
        pid,
        bim_doc,
        {"sheets": [], "conditions": [], "shapes": []},
        None,
        [(0, "ATRIUM WITH VOID HOLE ROOM C", 2.0, 2.0)],
        {},
        void_polys_by_floor={0: [Polygon([(4.0, 3.0), (6.0, 3.0), (6.0, 5.0), (4.0, 5.0)])]},
    )
    assert len(bim_rooms_b) == 1
    assert bim_rooms_b[0]["name"] == "ATRIUM WITH VOID HOLE ROOM C"
    assert bim_rooms_b[0]["area_m2"] == pytest.approx(76.0, abs=0.05)

    # 3. Fix 1 fallback naming: with no real text label, bim_room_labels names the holed atrium cleanly
    bim_rooms_c = detail_finishes._extract_rooms_from_bim(
        pid,
        bim_doc,
        {"sheets": [], "conditions": [], "shapes": []},
        None,
        [(0, "VOID SHAFT", 5.0, 4.0)],
        {},
    )
    assert len(bim_rooms_c) == 1
    assert bim_rooms_c[0]["name"] == "ATRIUM WITH VOID HOLE ROOM C"
    assert bim_rooms_c[0]["area_m2"] == pytest.approx(76.0, abs=0.05)

    # 4. End-to-end compute + apply + BOQ: HT-1 net == 76.0 m2 (NOT 80.0 m2), gross w/ 10% waste == 83.6 m2, NO 4.0 m2 room
    comp = detail_finishes.compute_finish_takeoffs_and_coverings(pid, doc)
    assert len(comp["rooms"]) == 1
    assert comp["rooms"][0]["name"] == "ATRIUM WITH VOID HOLE ROOM C"
    assert comp["rooms"][0]["area_m2"] == pytest.approx(76.0, abs=0.05)
    assert comp["rooms"][0]["perimeter_m"] == pytest.approx(44.0, abs=0.05)
    assert not any(abs(float(rm.get("area_m2") or 0.0) - 4.0) < 0.5 for rm in comp["rooms"])

    applied = detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc)
    assert applied["applied_summary"]["rooms_total"] == 1
    assert applied["applied_summary"]["rooms_matched"] == 1
    by_mat = {t["code"]: t for t in applied["applied_summary"]["totals_by_material"]}
    assert by_mat["HT-1"]["area_m2"] == pytest.approx(76.0, abs=0.05)

    boq = boq_export.build(pid, units="metric", include_audit=True)
    arch_disc = next(d for d in boq["disciplines"] if d["key"] == "architectural")
    arch_items = [it for ar in arch_disc["areas"] for it in ar["items"]]
    ht_item = next(it for it in arch_items if it["tag"] == "HT-1")
    assert ht_item["qty"] == pytest.approx(83.6, abs=0.05)
    ht_aud = next(r for r in boq["audit_rows"] if r["tag"] == "HT-1")
    assert ht_aud["qty"] == pytest.approx(76.0, abs=0.05)

    # 5. Round-trip rebuild_bim=True (bim_builder writes synthetic outer centroid into bim["rooms"]) then re-apply
    rebuilt = detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=True, sync_takeoffs=True, finishes_doc=doc)
    assert rebuilt["applied_summary"]["rooms_total"] == 1
    assert rebuilt["applied_summary"]["rooms_matched"] == 1
    rebuilt_by_mat = {t["code"]: t for t in rebuilt["applied_summary"]["totals_by_material"]}
    assert rebuilt_by_mat["HT-1"]["area_m2"] == pytest.approx(76.0, abs=0.05)

    reapplied = detail_finishes.apply_detail_finishes_to_project(pid, rebuild_bim=False, sync_takeoffs=True, finishes_doc=doc)
    assert reapplied["applied_summary"]["rooms_total"] == 1
    reapplied_by_mat = {t["code"]: t for t in reapplied["applied_summary"]["totals_by_material"]}
    assert reapplied_by_mat["HT-1"]["area_m2"] == pytest.approx(76.0, abs=0.05)
