"""Focused unit tests for `bim_builder` structural grid fallback, opening snapping, and MEP handling."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import bim_builder
import bim_model
import config
import store


def _school_bim() -> dict:
    """Multi-level BIM fixture mirroring a school project with LG, L1, L2, Mezzanine, and Roof."""
    return {
        "levels": [
            {"index": 0, "name": "Lower Ground (LG)", "elevation_m": -3.5, "height_m": 3.5},
            {"index": 1, "name": "Lantai 1", "elevation_m": 0.0, "height_m": 4.0, "is_ground": True},
            {"index": 2, "name": "Lantai 2", "elevation_m": 4.0, "height_m": 3.8},
            {"index": 3, "name": "Mezzanine", "elevation_m": 7.8, "height_m": 3.2},
            {"index": 4, "name": "Roof / Atap", "elevation_m": 11.0, "height_m": 3.0},
        ],
        "ground_index": 1,
        "grids": [
            {"id": "gx_A", "label": "A", "axis": "x", "coord_m": 0.0},
            {"id": "gx_B", "label": "B", "axis": "x", "coord_m": 6.0},
            {"id": "gy_1", "label": "1", "axis": "y", "coord_m": 0.0},
            {"id": "gy_2", "label": "2", "axis": "y", "coord_m": 6.0},
        ],
        "sheet_alignments": {},
    }


def _empty_ann() -> dict:
    return {"sheets": [], "conditions": [], "shapes": []}


def test_floor_scoped_columns_and_kp_do_not_stack():
    bim = _school_bim()
    rebar_data = {
        "members": [
            {"code": "K1-LG", "type": "column", "width_mm": 400, "depth_mm": 400},
            {"code": "K1-1", "type": "column", "width_mm": 400, "depth_mm": 400},
            {"code": "K1-2", "type": "column", "width_mm": 350, "depth_mm": 350},
            {"code": "K1-M", "type": "column", "width_mm": 300, "depth_mm": 300},
            {"code": "KP", "type": "column", "width_mm": 150, "depth_mm": 150, "name": "Kolom Praktis"},
        ]
    }
    elements, _cids, _codes = bim_builder._build_structural_elements(
        "proj_school", bim, _empty_ann(), None, [], rebar_data
    )
    cols = [e for e in elements if e["kind"] == "column"]

    by_code: dict[str, list[int]] = {}
    for c in cols:
        by_code.setdefault(c["code"], []).append(int(c["floor_index"]))

    assert set(by_code["K1-LG"]) == {0}
    assert set(by_code["K1-1"]) == {1}
    assert set(by_code["K1-2"]) == {2}
    assert set(by_code["K1-M"]) == {3}
    assert "KP" not in by_code  # practical columns must not flood structural grids

    # Exactly 1 column per (floor_index, x, y) — zero stacking
    seen: set[tuple[int, float, float]] = set()
    for c in cols:
        key = (int(c["floor_index"]), round(float(c["x_m"]), 2), round(float(c["y_m"]), 2))
        assert key not in seen, f"duplicate stacked column at {key}"
        seen.add(key)

    # 2 x 2 grid = 4 columns on each of the 4 matched levels (16 total, not 5 * 4 * 5 = 100)
    assert len(cols) == 16


def test_secondary_beams_do_not_flood_floors_when_primary_beams_exist():
    bim = _school_bim()
    rebar_data = {
        "members": [
            {"code": "B1-1", "type": "beam", "width_mm": 300, "depth_mm": 600},
            {"code": "B1-2", "type": "beam", "width_mm": 300, "depth_mm": 600},
            {"code": "BA6-1", "type": "beam", "width_mm": 200, "depth_mm": 400, "name": "Balok Anak BA6-1"},
        ]
    }
    elements, _cids, _codes = bim_builder._build_structural_elements(
        "proj_school", bim, _empty_ann(), None, [], rebar_data
    )
    beams = [e for e in elements if e["kind"] == "beam"]
    codes = {b["code"] for b in beams}

    assert "BA6-1" not in codes
    assert codes == {"B1-1", "B1-2"}

    # B1-1 only on floor 1, B1-2 only on floor 2 (4 edges each on 2x2 grid = 8 total)
    assert {int(b["floor_index"]) for b in beams if b["code"] == "B1-1"} == {1}
    assert {int(b["floor_index"]) for b in beams if b["code"] == "B1-2"} == {2}
    assert len(beams) == 8


def test_duplicate_beam_edges_not_stacked_on_same_floor():
    bim = _school_bim()
    rebar_data = {
        "members": [
            {"code": "B1", "type": "beam", "width_mm": 300, "depth_mm": 600},
            {"code": "B2", "type": "beam", "width_mm": 250, "depth_mm": 500},
        ]
    }
    elements, _cids, _codes = bim_builder._build_structural_elements(
        "proj_school", bim, _empty_ann(), None, [], rebar_data
    )
    beams = [e for e in elements if e["kind"] == "beam"]

    # B1 occupies all 4 grid edges on all 5 levels; B2 must not stack duplicates on top of B1
    assert len(beams) == 4 * len(bim["levels"])
    assert {b["code"] for b in beams} == {"B1"}


def test_snap_openings_to_walls_preserves_short_wall_and_offset_tag():
    walls = [
        bim_model.normalize_element({
            "id": "w_long",
            "kind": "wall",
            "discipline": "architectural",
            "floor_index": 0,
            "x1_m": 0.0,
            "y1_m": 0.0,
            "x2_m": 6.0,
            "y2_m": 0.0,
            "thickness_m": 0.15,
            "height_m": 3.0,
            "openings": [],
        }),
        bim_model.normalize_element({
            "id": "w_short",
            "kind": "wall",
            "discipline": "architectural",
            "floor_index": 0,
            "x1_m": 0.0,
            "y1_m": 5.0,
            "x2_m": 0.75,
            "y2_m": 5.0,
            "thickness_m": 0.15,
            "height_m": 3.0,
            "openings": [],
        }),
    ]
    candidates = [
        # Tag offset slightly past a door swing (1.1m from wall)
        {"kind": "door", "x_m": 2.0, "y_m": 1.1, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0, "tag": "D1", "floor_index": 0},
        # Duplicate/overlapping door tag on the same wall should deduplicate
        {"kind": "door", "x_m": 2.1, "y_m": 0.1, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0, "tag": "D1", "floor_index": 0},
        # Window on the other end of long wall
        {"kind": "window", "x_m": 4.8, "y_m": 0.05, "width_m": 1.2, "height_m": 1.2, "sill_m": 0.9, "tag": "W1", "floor_index": 0},
        # Door on short 0.75m wall should clamp cleanly instead of being dropped
        {"kind": "door", "x_m": 0.375, "y_m": 5.05, "width_m": 0.9, "height_m": 2.1, "sill_m": 0.0, "tag": "D2", "floor_index": 0},
    ]

    attached = bim_builder._snap_openings_to_walls(walls, candidates)
    assert attached == 3
    assert len(walls[0]["openings"]) == 2
    assert {o["tag"] for o in walls[0]["openings"]} == {"D1", "W1"}
    assert len(walls[1]["openings"]) == 1
    assert walls[1]["openings"][0]["tag"] == "D2"
    assert walls[1]["openings"][0]["width_m"] <= 0.75 - 0.04 + 1e-4


def test_build_mep_discipline_graceful_on_structural_only_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(store, "PROJECTS_DIR", projects)
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path)

    pdir = projects / "p1"
    (pdir / "source").mkdir(parents=True)
    (pdir / "project.json").write_text(json.dumps({"id": "p1", "name": "Structural Only"}))

    info = bim_builder._build_mep_discipline("p1", [], _empty_ann())
    assert info["nodes"] == 0
    assert info["edges"] == 0
    assert info["sheets_processed"] == 0


def test_auxiliary_sheet_filter_matches_expected_titles():
    aux_samples = [
        {"sheet_id": "STR-01-39.pdf", "title": "SITE PLAN (1:500)"},
        {"sheet_id": "A-01.pdf", "title": "DENAH SITUASI"},
        {"sheet_id": "A-02.pdf", "title": "POS SATPAM"},
        {"sheet_id": "A-03.pdf", "title": "GUARD HOUSE"},
        {"sheet_id": "A-04.pdf", "title": "SECURITY POST"},
        {"sheet_id": "A-05.pdf", "title": "RUANG UTILITAS"},
        {"sheet_id": "A-06.pdf", "title": "UTILITY ROOM"},
        {"sheet_id": "A-07.pdf", "title": "DETAIL PAGAR"},
        {"sheet_id": "A-08.pdf", "title": "FENCE PLAN"},
        {"sheet_id": "A-09.pdf", "title": "DENAH TANGGA"},
        {"sheet_id": "A-10.pdf", "title": "DETAIL TANGGA"},
        {"sheet_id": "S-01.pdf", "title": "TITIK PANCANG"},
        {"sheet_id": "S-02.pdf", "title": "PILING PLAN"},
        {"sheet_id": "S-03.pdf", "title": "RANGKA ATAP"},
    ]
    for sh in aux_samples:
        assert bim_builder._is_auxiliary_sheet(sh), f"expected auxiliary match for {sh}"

    normal_samples = [
        {"sheet_id": "A-101.pdf", "title": "DENAH LANTAI 1"},
        {"sheet_id": "A-102.pdf", "title": "FLOOR PLAN LEVEL 2"},
        {"sheet_id": "S-101.pdf", "title": "DENAH BALOK LANTAI 2"},
    ]
    for sh in normal_samples:
        assert not bim_builder._is_auxiliary_sheet(sh), f"unexpected auxiliary match for {sh}"


def test_arch_skips_aux_sheet_and_unaligned_sheet_origin_outside_grid(monkeypatch: pytest.MonkeyPatch):
    bim = _school_bim()
    # Two grid-aligned sheets -> enables strong grid alignment guard
    bim["sheet_alignments"] = {
        "aligned_1.pdf": {
            "sheet_id": "aligned_1.pdf",
            "floor_index": 1,
            "origin_x_px": 0.0,
            "origin_y_px": 0.0,
            "meters_per_px": 0.02,
            "rotation_deg": 0.0,
            "method": "grid_match",
        },
        "aligned_2.pdf": {
            "sheet_id": "aligned_2.pdf",
            "floor_index": 2,
            "origin_x_px": 0.0,
            "origin_y_px": 0.0,
            "meters_per_px": 0.02,
            "rotation_deg": 0.0,
            "method": "grid_match",
        },
    }

    called_sheets: list[str] = []

    def _fake_extract(project_id, sheet_id, align, fl_idx, fl_h, existing_walls):
        called_sheets.append(sheet_id)
        if sheet_id == "unaligned_site.pdf":
            # Outside padded 6x6 grid envelope (pad = 12.0 -> valid range [-12, 18])
            return (
                [
                    bim_model.normalize_element({
                        "id": f"w_out_{i}",
                        "kind": "wall",
                        "discipline": "architectural",
                        "floor_index": fl_idx,
                        "x1_m": 40.0 + i,
                        "y1_m": 40.0,
                        "x2_m": 40.0 + i,
                        "y2_m": 50.0,
                        "thickness_m": 0.15,
                        "height_m": fl_h,
                        "source": "pdf_vector",
                        "source_sheet": sheet_id,
                    })
                    for i in range(4)
                ],
                [],
            )
        # Normal aligned sheet with 3 walls inside grid + 1 stray outlier wall far away
        return (
            [
                bim_model.normalize_element({
                    "id": "w_in_1", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": 0.0, "y1_m": 0.0, "x2_m": 6.0, "y2_m": 0.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
                bim_model.normalize_element({
                    "id": "w_in_2", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": 6.0, "y1_m": 0.0, "x2_m": 6.0, "y2_m": 6.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
                bim_model.normalize_element({
                    "id": "w_in_3", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": 0.0, "y1_m": 6.0, "x2_m": 6.0, "y2_m": 6.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
                bim_model.normalize_element({
                    "id": "w_outlier", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": 80.0, "y1_m": 80.0, "x2_m": 90.0, "y2_m": 80.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
            ],
            [],
        )

    monkeypatch.setattr(bim_builder, "_extract_cad_pdf_vector_walls", _fake_extract)

    target_sheets = [
        {"sheet_id": "site_plan.pdf", "title": "SITE PLAN (1:500)"},
        {"sheet_id": "pos_satpam.pdf", "title": "DENAH POS SATPAM"},
        {"sheet_id": "unaligned_site.pdf", "title": "DENAH LANTAI 1"},
        {"sheet_id": "aligned_1.pdf", "title": "DENAH LANTAI 1"},
    ]

    els = bim_builder._build_architectural_elements(
        "proj_school", bim, _empty_ann(), None, target_sheets, set(), set()
    )

    assert "site_plan.pdf" not in called_sheets
    assert "pos_satpam.pdf" not in called_sheets

    walls = [e for e in els if e["kind"] == "wall"]
    wall_ids = {w["id"] for w in walls}
    assert wall_ids == {"w_in_1", "w_in_2", "w_in_3"}

    slabs = [e for e in els if e["kind"] == "slab" and e.get("source") == "auto_footprint"]
    assert len(slabs) == 1
    assert slabs[0]["floor_index"] == 1
    xs = [p[0] for p in slabs[0]["polygon_m"]]
    ys = [p[1] for p in slabs[0]["polygon_m"]]
    assert (min(xs), max(xs), min(ys), max(ys)) == (0.0, 6.0, 0.0, 6.0)


def test_auto_footprint_slab_clamped_to_grid_when_area_exceeds_2_5x(monkeypatch: pytest.MonkeyPatch):
    bim = _school_bim()
    # Grid is 6 x 6 = 36 m^2; 2.5x = 90 m^2. Pad = 12.0 -> valid bbox [-12, 18] x [-12, 18].
    # Walls spanning [-10, 15] x [-10, 15] are inside padded envelope (area 625 m^2 > 90 m^2),
    # so auto_footprint slab must clamp to grid bounds [0, 6] x [0, 6].
    def _fake_extract(project_id, sheet_id, align, fl_idx, fl_h, existing_walls):
        return (
            [
                bim_model.normalize_element({
                    "id": "w1", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": -10.0, "y1_m": -10.0, "x2_m": 15.0, "y2_m": -10.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
                bim_model.normalize_element({
                    "id": "w2", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": 15.0, "y1_m": -10.0, "x2_m": 15.0, "y2_m": 15.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
                bim_model.normalize_element({
                    "id": "w3", "kind": "wall", "discipline": "architectural",
                    "floor_index": fl_idx, "x1_m": -10.0, "y1_m": 15.0, "x2_m": 15.0, "y2_m": 15.0,
                    "thickness_m": 0.15, "height_m": fl_h, "source": "pdf_vector", "source_sheet": sheet_id,
                }),
            ],
            [],
        )

    monkeypatch.setattr(bim_builder, "_extract_cad_pdf_vector_walls", _fake_extract)

    els = bim_builder._build_architectural_elements(
        "proj_school",
        bim,
        _empty_ann(),
        None,
        [{"sheet_id": "arch_1.pdf", "title": "DENAH LANTAI 1"}],
        set(),
        set(),
    )
    slabs = [e for e in els if e["kind"] == "slab" and e.get("source") == "auto_footprint"]
    assert len(slabs) == 1
    xs = [p[0] for p in slabs[0]["polygon_m"]]
    ys = [p[1] for p in slabs[0]["polygon_m"]]
    assert (min(xs), max(xs), min(ys), max(ys)) == (0.0, 6.0, 0.0, 6.0)


def test_plan_tags_skips_unaligned_sheet_origin_and_out_of_footprint_hits(tmp_path: Path, monkeypatch):
    proj_id = "plan-tags-filter-test"
    src_dir = tmp_path / proj_id / "source"
    src_dir.mkdir(parents=True)
    (src_dir / "aligned_1.pdf").write_bytes(b"%PDF-1.4")
    (src_dir / "aligned_2.pdf").write_bytes(b"%PDF-1.4")
    (src_dir / "unaligned_tb.pdf").write_bytes(b"%PDF-1.4")

    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    rebar_data = {
        "members": [
            {"code": "TB1", "type": "tie_beam", "width_mm": 300, "depth_mm": 600},
            {"code": "K1", "type": "column", "width_mm": 400, "depth_mm": 400},
        ],
    }

    # Aligned sheet has K1 inside the 0..6 x 0..6 grid AND a legend K1 far outside (> 5m)
    # Unaligned sheet_origin sheet has TB1 at offset coordinates; must be skipped so TB1 lands on the grid
    def _fake_words(pdf_path: Path, page: int = 1):
        name = Path(pdf_path).name
        if name == "aligned_1.pdf":
            return [
                (0.0, 0.0, 0.0, 0.0, "K1"),        # (0, 0) m -> inside grid
                (10.0, 10.0, 10.0, 10.0, "K1"),    # (20, 20) m -> > 5 m outside grid, must be skipped
            ]
        if name == "unaligned_tb.pdf":
            return [
                (5.0, 5.0, 5.0, 5.0, "TB1"),       # unaligned sheet_origin -> must be skipped
            ]
        return []

    import types
    monkeypatch.setattr(bim_builder, "pdfdoc", types.SimpleNamespace(page_words=_fake_words))

    bim = _school_bim()
    bim["sheet_alignments"] = {
        "aligned_1.pdf": {"origin_x_px": 0.0, "origin_y_px": 0.0, "meters_per_px": 1.0, "rotation_deg": 0.0, "floor_index": 1, "method": "grid_vision"},
        "aligned_2.pdf": {"origin_x_px": 0.0, "origin_y_px": 0.0, "meters_per_px": 1.0, "rotation_deg": 0.0, "floor_index": 2, "method": "grid_vision"},
        "unaligned_tb.pdf": {"origin_x_px": 0.0, "origin_y_px": 0.0, "meters_per_px": 1.0, "rotation_deg": 0.0, "floor_index": 1, "method": "sheet_origin"},
    }

    els, _conds, _codes = bim_builder._build_structural_elements(
        proj_id,
        bim,
        _empty_ann(),
        None,
        [
            {"sheet_id": "aligned_1.pdf", "title": "DENAH KOLOM LT. 1"},
            {"sheet_id": "aligned_2.pdf", "title": "DENAH KOLOM LT. 2"},
            {"sheet_id": "unaligned_tb.pdf", "title": "DENAH TIE BEAM"},
        ],
        rebar_data,
    )

    k1_tags = [e for e in els if e["kind"] == "column" and e.get("code") == "K1" and e.get("source") == "plan_tags"]
    assert len(k1_tags) == 1
    assert (k1_tags[0]["x_m"], k1_tags[0]["y_m"]) == (0.0, 0.0)

    tb_tags = [e for e in els if e["kind"] == "tie_beam" and e.get("source") == "plan_tags"]
    assert tb_tags == []
    tb_grid = [e for e in els if e["kind"] == "tie_beam" and e.get("source") == "structural_grid"]
    assert len(tb_grid) == 4
