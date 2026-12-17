"""Unit & integration tests for automatic Floor/Height detection and multi-sheet Structural Grid X/Y alignment."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pdf_fixtures as fitz
import pytest

import ai_features
import bim_levels
import local_plan_indexer as lpi
import main
import mep_api
import plan_index
import plan_indexer_client as pic
import rebar_details
import scale_labels
import served_reading as sr
import store
from export_units import M_PER_FT


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _draw_plan_with_grids(
    page: fitz.Page,
    *,
    x_grids: list[tuple[str, float]],
    y_grids: list[tuple[str, float]],
    title: str = "",
    bubble_r: float = 12.0,
) -> None:
    """Draw a clean vector structural grid lattice with curved bubbles, labels, and long axis runs."""
    top_y = min(y for _, y in y_grids) - 55.0
    bot_y = max(y for _, y in y_grids) + 70.0
    left_x = min(x for _, x in x_grids) - 55.0
    right_x = max(x for _, x in x_grids) + 70.0

    # Vertical grid lines (constant X -> axis "v" in grids.py, "x" in bim_model.json)
    for lbl, gx in x_grids:
        page.draw_circle((gx, top_y), bubble_r, width=0.8)
        page.insert_text((gx - 4.0 * len(lbl), top_y + 4.0), lbl, fontsize=11.0)
        page.draw_line((gx, top_y + bubble_r + 1.0), (gx, bot_y), width=0.6)

    # Horizontal grid lines (constant Y -> axis "h" in grids.py, "y" in bim_model.json)
    for lbl, gy in y_grids:
        page.draw_circle((left_x, gy), bubble_r, width=0.8)
        page.insert_text((left_x - 4.0 * len(lbl), gy + 4.0), lbl, fontsize=11.0)
        page.draw_line((left_x + bubble_r + 1.0, gy), (right_x, gy), width=0.6)

    if title:
        page.insert_text((left_x, bot_y + 32.0), title, fontsize=14.0)


def _write_vision_cache(project_dir: Path, sha: str, page_1based: int, payload: dict, *, version: int = lpi.VISION_CACHE_VERSION) -> Path:
    cdir = project_dir / "index" / lpi.VISION_CACHE_DIRNAME
    cdir.mkdir(parents=True, exist_ok=True)
    path = cdir / f"{sha}_p{page_1based}.v{version}.json"
    path.write_text(json.dumps({"version": version, **payload}), encoding="utf-8")
    return path


# ── 1. Elevation & naming parsers ────────────────────────────────────────────

def test_elevation_and_floor_name_parsing():
    assert bim_levels.parse_elevation_m("-3.20") == pytest.approx(-3.2)
    assert bim_levels.parse_elevation_m("±0.00") == pytest.approx(0.0)
    assert bim_levels.parse_elevation_m("+/-0.00") == pytest.approx(0.0)
    assert bim_levels.parse_elevation_m("+4.00") == pytest.approx(4.0)
    assert bim_levels.parse_elevation_m("+7.50") == pytest.approx(7.5)
    assert bim_levels.parse_elevation_m("EL. +3500") == pytest.approx(3.5)
    assert bim_levels.parse_elevation_m("FFL +3500") == pytest.approx(3.5)
    assert bim_levels.parse_elevation_m("EL. -3200") == pytest.approx(-3.2)
    assert bim_levels.parse_elevation_m("SFL -0.05") == pytest.approx(-0.05)
    assert bim_levels.parse_elevation_m("TOC -1.20") == pytest.approx(-1.2)
    assert bim_levels.parse_elevation_m("3500 mm") == pytest.approx(3.5)
    assert bim_levels.parse_elevation_m("+3,50") == pytest.approx(3.5)
    assert bim_levels.parse_elevation_m("EL. +12'-0\"") == pytest.approx(12.0 * M_PER_FT, abs=1e-3)

    assert bim_levels.canonical_floor_name("BASEMENT 1") == "Basement 1"
    assert bim_levels.canonical_floor_name("SEMI BASEMENT") == "Semi Basement"
    assert bim_levels.canonical_floor_name("LANTAI DASAR") == "Ground Floor"
    assert bim_levels.canonical_floor_name("GROUND FLOOR PLAN") == "Ground Floor"
    assert bim_levels.canonical_floor_name("GF PLAN") == "Ground Floor"
    assert bim_levels.canonical_floor_name("MEZZANINE") == "Mezzanine"
    assert bim_levels.canonical_floor_name("DENAH LANTAI 2") == "Level 2"
    assert bim_levels.canonical_floor_name("LT. 3 STRUCTURAL PLAN") == "Level 3"
    assert bim_levels.canonical_floor_name("ATAP / DAK") == "Roof"
    assert bim_levels.canonical_floor_name("ROOF DECK PLAN") == "Roof"


# ── 2. Vision prompt extension & v2/v3 cache backward compatibility ──────────

def test_vision_prompt_and_v2_v3_cache_compatibility(tmp_path, monkeypatch):
    # Prompt includes all new BIM level & grid extraction keys
    for key in ("sheet_kind", "floor_name", "elevation_m", "ceiling_height_m", "level_markers", "grid_bubbles"):
        assert f'"{key}"' in lpi._VISION_INDEX_PROMPT

    pdir = tmp_path / "proj_vcache"
    (pdir / "source").mkdir(parents=True)
    doc = fitz.open()
    doc.new_page(width=1190, height=842)
    doc.new_page(width=1190, height=842)
    pdf_path = pdir / "source" / "set.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)

    # Pre-seed legacy v2 cache for page 1 (missing v3 fields)
    _write_vision_cache(
        pdir,
        sha,
        1,
        {
            "sheet": "set.pdf",
            "sheet_no": "A-101",
            "sheet_title": "GROUND FLOOR PLAN",
            "scale": "1:100",
            "is_not_to_scale": False,
            "scale_views": [],
            "tables": [],
            "rooms": [],
            "legends": [],
        },
        version=2,
    )

    calls = []

    def fake_vision(feature, image_bytes, mime_type, prompt, **kwargs):
        calls.append(feature)
        return {
            "sheet_no": "A-301",
            "sheet_title": "POTONGAN A-A",
            "sheet_kind": "section",
            "floor_name": None,
            "elevation_m": None,
            "ceiling_height_m": 2.8,
            "level_markers": [
                {"label": "BASEMENT 1", "elevation_m": "-3.20", "ceiling_height_m": None},
                {"label": "LANTAI DASAR", "elevation_m": "±0.00", "ceiling_height_m": 2.8},
                {"label": "LANTAI 2", "elevation_m": "EL. +3500", "ceiling_height_m": None},
            ],
            "grid_bubbles": [
                {"label": "A", "axis": "v", "pos_norm": 0.2},
                {"label": "1", "axis": "h", "pos_norm": 25},  # 0..100 tolerated -> 0.25
            ],
            "scale": "1:100",
            "is_not_to_scale": False,
            "tables": [],
            "rooms": [],
            "legends": [],
        }

    monkeypatch.setattr(ai_features, "vision_json", fake_vision)
    cache_dir = lpi._vision_cache_dir(pdir)

    # Page 1 reads legacy v2 cache without calling vision_json
    got_p1 = lpi._vision_index_sheet(pdf_path, 1, 1190, 842, "set.pdf", sha, cache_dir)
    assert got_p1 is not None
    assert len(calls) == 0
    assert got_p1["sheet_no"] == "A-101"
    assert got_p1["sheet_kind"] is None
    assert got_p1["level_markers"] == []
    assert got_p1["grid_bubbles"] == []

    # Page 2 misses cache -> calls vision_json -> writes v3 cache with normalized elevations & bubbles
    got_p2 = lpi._vision_index_sheet(pdf_path, 2, 1190, 842, "set.pdf#2", sha, cache_dir)
    assert len(calls) == 1
    assert got_p2 is not None
    assert got_p2["version"] == 3
    assert got_p2["sheet_kind"] == "section"
    assert got_p2["ceiling_height_m"] == pytest.approx(2.8)
    assert [m["elevation_m"] for m in got_p2["level_markers"]] == [-3.2, 0.0, 3.5]
    assert got_p2["grid_bubbles"] == [
        {"label": "A", "axis": "v", "pos_norm": 0.2},
        {"label": "1", "axis": "h", "pos_norm": 0.25},
    ]
    assert (cache_dir / f"{sha}_p2.v3.json").is_file()


# ── 3. Section markers priority, mm conversion, MEP/annotations/rebar sync ───

def test_extract_project_levels_section_priority_mm_and_syncs(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Tower Levels", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid

    # 5-page PDF: p1=Section POTONGAN A-A, p2=Basement 1, p3=Ground Floor, p4=Level 2, p5=Level 3
    doc = fitz.open()
    for _ in range(5):
        doc.new_page(width=1190, height=842)
    pdf_path = pdir / "source" / "tower.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)
    store.update_project(pid, source_files=[{"name": "tower.pdf", "sha256": sha}])

    # Tier 1 Section sheet with -3.20, ±0.00, +4.00, +7.50, and mm +11000 Roof
    _write_vision_cache(
        pdir,
        sha,
        1,
        {
            "sheet": "tower.pdf",
            "sheet_no": "A-301",
            "sheet_title": "POTONGAN A-A",
            "sheet_kind": "section",
            "level_markers": [
                {"label": "BASEMENT 1", "elevation_m": -3.2, "ceiling_height_m": 2.6},
                {"label": "LANTAI DASAR", "elevation_m": 0.0, "ceiling_height_m": 3.0},
                {"label": "LANTAI 2", "elevation_m": 4.0, "ceiling_height_m": 2.8},
                {"label": "LANTAI 3", "elevation_m": 7.5, "ceiling_height_m": 2.8},
                {"label": "ATAP", "elevation_m": 11000, "ceiling_height_m": None},  # mm -> 11.0 m
            ],
        },
    )
    # Tier 2 Plan sheets (Level 2 intentionally lists conflicting 3.8 m -> Section 4.0 m MUST win!)
    _write_vision_cache(pdir, sha, 2, {"sheet": "tower.pdf#2", "sheet_no": "A-100", "sheet_title": "DENAH BASEMENT 1", "sheet_kind": "plan", "floor_name": "Basement 1", "elevation_m": -3.2})
    _write_vision_cache(pdir, sha, 3, {"sheet": "tower.pdf#3", "sheet_no": "A-101", "sheet_title": "DENAH LANTAI DASAR", "sheet_kind": "plan", "floor_name": "Ground Floor", "elevation_m": 0.0})
    _write_vision_cache(pdir, sha, 4, {"sheet": "tower.pdf#4", "sheet_no": "A-102", "sheet_title": "DENAH LANTAI 2", "sheet_kind": "plan", "floor_name": "Level 2", "elevation_m": 3.8})
    _write_vision_cache(pdir, sha, 5, {"sheet": "tower.pdf#5", "sheet_no": "A-103", "sheet_title": "DENAH LANTAI 3", "sheet_kind": "plan", "floor_name": "Level 3", "elevation_m": 7.5})

    # Seed pre-existing structural_rebar.json: K1 (auto, 3.5m -> should become 4.0m), K2 (manual_edit=True -> stays 4.8m)
    rebar_details.save_raw(
        pid,
        {},
        [
            {"code": "K1", "type": "column", "name": "Kolom K1", "width_mm": 400, "depth_mm": 400, "height_m": 3.5, "source_sheet": "tower.pdf#3", "manual_edit": False},
            {"code": "K2", "type": "column", "name": "Kolom K2 Manual", "width_mm": 500, "depth_mm": 500, "height_m": 4.8, "source_sheet": "tower.pdf#3", "manual_edit": True},
        ],
    )
    # Seed a pre-existing BIM element to confirm extract_project_levels preserves elements!
    (pdir / "bim_model.json").write_text(
        json.dumps({
            "schema": "ibk.bim_model.v1",
            "project_id": pid,
            "rev": 1,
            "levels": [],
            "ground_index": 0,
            "manual_locked": False,
            "grids": [],
            "sheet_alignments": {},
            "elements": [{"id": "wall_keep_1", "kind": "wall"}],
            "updated_at": "",
        }),
        encoding="utf-8",
    )

    res = bim_levels.extract_project_levels(pid)
    lvls = res["levels"]
    assert res["ground_index"] == 1
    assert [l["name"] for l in lvls] == ["Basement 1", "Ground Floor", "Level 2", "Level 3", "Roof"]
    assert [l["elevation_m"] for l in lvls] == [-3.2, 0.0, 4.0, 7.5, 11.0]
    # Section elevation 4.0 m wins over plan elevation 3.8 m!
    assert lvls[2]["elevation_m"] == pytest.approx(4.0)
    assert lvls[2]["source"] == "section_marker"
    # Exact floor-to-floor heights: 3.2, 4.0, 3.5, 3.5, (top inherits 3.5)
    assert [l["height_m"] for l in lvls] == [3.2, 4.0, 3.5, 3.5, 3.5]
    assert lvls[1]["ceiling_height_m"] == pytest.approx(3.0)

    # Plan sheet mappings (section sheet p1 excluded from sheet_floors)
    assert res["sheet_floors"] == {
        "tower.pdf#2": 0,
        "tower.pdf#3": 1,
        "tower.pdf#4": 2,
        "tower.pdf#5": 3,
    }
    assert res["sheet_levels"] == {
        "tower.pdf#2": "Basement 1",
        "tower.pdf#3": "Ground Floor",
        "tower.pdf#4": "Level 2",
        "tower.pdf#5": "Level 3",
    }

    # Verify bim_model.json schema & preserved elements
    bim_disk = json.loads((pdir / "bim_model.json").read_text(encoding="utf-8"))
    assert bim_disk["schema"] == "ibk.bim_model.v1"
    assert bim_disk["ground_index"] == 1
    assert len(bim_disk["levels"]) == 5
    assert bim_disk["elements"] == [{"id": "wall_keep_1", "kind": "wall"}]

    # Verify mep_model.json synced cleanly with BuildingLevels ground_index=1
    mep_rec = mep_api._read_model(pid)
    assert mep_rec is not None
    mechx = mep_rec["mechx"]
    assert mechx["project"]["ground_index"] == 1
    assert [f["height_m"] for f in mechx["project"]["floors"]] == [3.2, 4.0, 3.5, 3.5, 3.5]
    assert mechx["sheetFloors"]["tower.pdf#2"] == 0
    assert mechx["sheetFloors"]["tower.pdf#3"] == 1
    assert mechx["sheetFloors"]["tower.pdf#4"] == 2
    assert mechx["sheetFloors"]["tower.pdf#5"] == 3

    # Verify annotations.json sheet_levels synced
    ann = main._read_annotations(pid)
    assert ann["sheet_levels"]["tower.pdf#4"] == "Level 2"

    # Verify structural_rebar.json: K1 updated to 4.0m, manually edited K2 preserved at 4.8m
    assert res["rebar_columns_updated"] == 1
    rebar_after = {m["code"]: m for m in rebar_details.load_raw(pid)["members"]}
    assert rebar_after["K1"]["height_m"] == pytest.approx(4.0)
    assert rebar_after["K2"]["height_m"] == pytest.approx(4.8)


def test_extract_levels_pdf_text_section_mm_and_default_fallback(tmp_path, monkeypatch):
    """Without Vision cache, PDF text lines on a Section sheet with mm elevations (EL. +3500) are parsed accurately;
    and a title-only project falls back to 3.50m floor-to-floor default."""
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)

    # Case A: PDF text-only section with mm elevations
    pid_a = store.create_project("Text Section MM", "", "", "")["id"]
    pdir_a = store.PROJECTS_DIR / pid_a
    doc = fitz.open()
    pg = doc.new_page(width=1190, height=842)
    pg.insert_text((400, 60), "POTONGAN A-A", fontsize=16)
    pg.insert_text((100, 180), "ATAP EL. +7000", fontsize=11)
    pg.insert_text((100, 260), "LANTAI 2 EL. +3500", fontsize=11)
    pg.insert_text((100, 340), "LANTAI DASAR ±0.00", fontsize=11)
    pg.insert_text((100, 420), "BASEMENT 1 EL. -3200", fontsize=11)
    pdf_a = pdir_a / "source" / "potongan.pdf"
    doc.save(pdf_a)
    store.update_project(pid_a, source_files=[{"name": "potongan.pdf", "sha256": _sha256(pdf_a)}])
    # Mark title in annotations so sheet_kind classifies as section
    with main.project_write_lock(pid_a), main._ANN_LOCK:
        ann = main._read_annotations(pid_a)
        ann["sheets"] = [{"sheet_id": "potongan.pdf", "label": "POTONGAN A-A"}]
        main._write_annotations(pid_a, ann)

    res_a = bim_levels.extract_project_levels(pid_a)
    assert res_a["ground_index"] == 1
    assert [l["name"] for l in res_a["levels"]] == ["Basement 1", "Ground Floor", "Level 2", "Roof"]
    assert [l["elevation_m"] for l in res_a["levels"]] == [-3.2, 0.0, 3.5, 7.0]
    assert [l["height_m"] for l in res_a["levels"]] == [3.2, 3.5, 3.5, 3.5]

    # Case B: Unstated elevations -> 3.50 m default floor-to-floor
    pid_b = store.create_project("Default 350", "", "", "")["id"]
    pdir_b = store.PROJECTS_DIR / pid_b
    doc_b = fitz.open()
    doc_b.new_page(width=842, height=595)
    doc_b.new_page(width=842, height=595)
    pdf_b = pdir_b / "source" / "plans.pdf"
    doc_b.save(pdf_b)
    store.update_project(pid_b, source_files=[{"name": "plans.pdf", "sha256": _sha256(pdf_b)}])
    with main.project_write_lock(pid_b), main._ANN_LOCK:
        ann_b = main._read_annotations(pid_b)
        ann_b["sheets"] = [
            {"sheet_id": "plans.pdf", "label": "GROUND FLOOR PLAN"},
            {"sheet_id": "plans.pdf#2", "label": "LEVEL 2 FLOOR PLAN"},
        ]
        main._write_annotations(pid_b, ann_b)

    res_b = bim_levels.extract_project_levels(pid_b)
    assert [l["name"] for l in res_b["levels"]] == ["Ground Floor", "Level 2"]
    assert [l["elevation_m"] for l in res_b["levels"]] == [0.0, 3.5]
    assert [l["height_m"] for l in res_b["levels"]] == [3.5, 3.5]


# ── 4. Manual-edit preservation & force=True refresh ─────────────────────────

def test_manual_edit_preservation_and_force_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Manual Preserve", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid

    doc = fitz.open()
    doc.new_page(width=1190, height=842)
    doc.new_page(width=1190, height=842)
    pdf_path = pdir / "source" / "arch.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)
    store.update_project(pid, source_files=[{"name": "arch.pdf", "sha256": sha}])

    _write_vision_cache(
        pdir,
        sha,
        1,
        {
            "sheet": "arch.pdf",
            "sheet_no": "A-301",
            "sheet_title": "SECTION A-A",
            "sheet_kind": "section",
            "level_markers": [
                {"label": "GROUND FLOOR", "elevation_m": 0.0, "ceiling_height_m": None},
                {"label": "LEVEL 2", "elevation_m": 4.0, "ceiling_height_m": None},
                {"label": "ROOF", "elevation_m": 7.5, "ceiling_height_m": None},
            ],
        },
    )
    _write_vision_cache(pdir, sha, 2, {"sheet": "arch.pdf#2", "sheet_no": "A-101", "sheet_title": "GROUND FLOOR PLAN", "sheet_kind": "plan", "floor_name": "Ground Floor"})

    # Initial extraction
    r1 = bim_levels.extract_project_levels(pid)
    assert [l["elevation_m"] for l in r1["levels"]] == [0.0, 4.0, 7.5]

    # Simulate user editing Level 2 manually (manual_edit=True) -> height 4.25m, elevation 4.25m
    bim_path = pdir / "bim_model.json"
    bim = json.loads(bim_path.read_text(encoding="utf-8"))
    bim["levels"][1]["elevation_m"] = 4.25
    bim["levels"][1]["height_m"] = 4.25
    bim["levels"][1]["manual_edit"] = True
    bim_path.write_text(json.dumps(bim), encoding="utf-8")

    # Non-forced re-run preserves per-floor manual_edit=True
    r2 = bim_levels.extract_project_levels(pid, force=False)
    l2_preserved = next(l for l in r2["levels"] if l["name"] == "Level 2")
    assert l2_preserved["elevation_m"] == pytest.approx(4.25)
    assert l2_preserved["height_m"] == pytest.approx(4.25)
    assert l2_preserved["manual_edit"] is True

    # Lock entire levels list (manual_locked=True) with custom floor
    bim = json.loads(bim_path.read_text(encoding="utf-8"))
    bim["manual_locked"] = True
    bim["levels"] = [{"index": 0, "name": "Custom Podium", "elevation_m": 0.0, "height_m": 5.2, "ceiling_height_m": None, "source": "manual", "manual_edit": True}]
    bim["ground_index"] = 0
    bim_path.write_text(json.dumps(bim), encoding="utf-8")

    r3 = bim_levels.extract_project_levels(pid, force=False)
    assert r3["manual_locked"] is True
    assert len(r3["levels"]) == 1 and r3["levels"][0]["name"] == "Custom Podium"

    # force=True clears lock & manual edits and restores drawing section elevations
    r4 = bim_levels.extract_project_levels(pid, force=True)
    assert r4["manual_locked"] is False
    assert [l["name"] for l in r4["levels"]] == ["Ground Floor", "Level 2", "Roof"]
    assert [l["elevation_m"] for l in r4["levels"]] == [0.0, 4.0, 7.5]
    assert all(not l["manual_edit"] for l in r4["levels"])


# ── 5. Cross-floor Structural Grid X/Y alignment ─────────────────────────────

def test_cross_floor_grid_alignment_shifts_offset_sheets_onto_a1_origin(tmp_path, monkeypatch):
    """Two floor plans shifted differently on their PDF pages align onto canonical Grid A-1 = (0.0, 0.0)."""
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Grid Align", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid

    # Use exact metric 1:100 scale: 1 m real = 10 mm on paper = (10 / 25.4) * 72 pt = 28.3464567 pt -> 56.6929134 px
    upp_100 = scale_labels.label_upp("1:100")
    mpp_100 = upp_100 * M_PER_FT
    pt_per_m = 1.0 / (mpp_100 * bim_levels.PX_PER_PT)

    # True building grid coordinates:
    # X grids: A=0m, B=6m, C=11m
    # Y grids: 1=0m, 2=5m, 3=9m
    doc = fitz.open()
    # Page 1: Ground Floor, A-1 placed at (150 pt, 140 pt)
    p1 = doc.new_page(width=1190, height=842)
    ox1_pt, oy1_pt = 150.0, 140.0
    _draw_plan_with_grids(
        p1,
        x_grids=[("A", ox1_pt), ("B", ox1_pt + 6.0 * pt_per_m), ("C", ox1_pt + 11.0 * pt_per_m)],
        y_grids=[("1", oy1_pt), ("2", oy1_pt + 5.0 * pt_per_m), ("3", oy1_pt + 9.0 * pt_per_m)],
        title="GROUND FLOOR PLAN",
    )

    # Page 2: Level 2, SHIFTED right by +190 pt and down by +115 pt -> A-1 at (340 pt, 255 pt)
    p2 = doc.new_page(width=1190, height=842)
    ox2_pt, oy2_pt = 340.0, 255.0
    _draw_plan_with_grids(
        p2,
        x_grids=[("A", ox2_pt), ("B", ox2_pt + 6.0 * pt_per_m), ("C", ox2_pt + 11.0 * pt_per_m)],
        y_grids=[("1", oy2_pt), ("2", oy2_pt + 5.0 * pt_per_m), ("3", oy2_pt + 9.0 * pt_per_m)],
        title="LEVEL 2 FLOOR PLAN",
    )

    # Page 3: Roof plan with NO vector grids -> Vision grid_bubbles fallback!
    p3 = doc.new_page(width=1190, height=842)
    p3.insert_text((120, 740), "ROOF PLAN", fontsize=14)

    pdf_path = pdir / "source" / "struct.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)
    store.update_project(pid, source_files=[{"name": "struct.pdf", "sha256": sha}])

    # Register scales & titles in annotations
    with main.project_write_lock(pid), main._ANN_LOCK:
        ann = main._read_annotations(pid)
        ann["sheets"] = [
            {"sheet_id": "struct.pdf", "label": "GROUND FLOOR PLAN", "units_per_px": upp_100},
            {"sheet_id": "struct.pdf#2", "label": "LEVEL 2 FLOOR PLAN", "units_per_px": upp_100},
            {"sheet_id": "struct.pdf#3", "label": "ROOF PLAN", "units_per_px": upp_100},
        ]
        main._write_annotations(pid, ann)

    # Vision grid_bubbles fallback on page 3 (shifted to x_A=200pt, y_1=180pt)
    w_pt, h_pt = 1190.0, 842.0
    _write_vision_cache(
        pdir,
        sha,
        3,
        {
            "sheet": "struct.pdf#3",
            "sheet_title": "ROOF PLAN",
            "sheet_kind": "plan",
            "floor_name": "Roof",
            "grid_bubbles": [
                {"label": "A", "axis": "v", "pos_norm": 200.0 / w_pt},
                {"label": "B", "axis": "v", "pos_norm": (200.0 + 6.0 * pt_per_m) / w_pt},
                {"label": "1", "axis": "h", "pos_norm": 180.0 / h_pt},
                {"label": "2", "axis": "h", "pos_norm": (180.0 + 5.0 * pt_per_m) / h_pt},
            ],
        },
    )

    res = bim_levels.align_project_sheets(pid)
    assert res["anchor"] == {"x": "A", "y": "1"}

    # Canonical grid lattice coordinates
    g_map = {(g["axis"], g["label"]): g for g in res["grids"]}
    assert g_map[("x", "A")]["coord_m"] == pytest.approx(0.0, abs=0.02)
    assert g_map[("x", "B")]["coord_m"] == pytest.approx(6.0, abs=0.05)
    assert g_map[("x", "C")]["coord_m"] == pytest.approx(11.0, abs=0.05)
    assert g_map[("y", "1")]["coord_m"] == pytest.approx(0.0, abs=0.02)
    assert g_map[("y", "2")]["coord_m"] == pytest.approx(5.0, abs=0.05)
    assert g_map[("y", "3")]["coord_m"] == pytest.approx(9.0, abs=0.05)

    al1 = res["sheet_alignments"]["struct.pdf"]
    al2 = res["sheet_alignments"]["struct.pdf#2"]
    al3 = res["sheet_alignments"]["struct.pdf#3"]
    assert al1["method"] == "grid_vector" and al1["confidence"] >= 0.9
    assert al2["method"] == "grid_vector" and al2["confidence"] >= 0.9
    assert al3["method"] == "grid_vision" and al3["confidence"] >= 0.7

    # Sheet 1 & Sheet 2 Grid A-1 pixels BOTH map to (0.0, 0.0) in world meters
    assert bim_levels.sheet_px_to_world_m(al1, ox1_pt * 2.0, oy1_pt * 2.0) == pytest.approx((0.0, 0.0), abs=0.05)
    assert bim_levels.sheet_px_to_world_m(al2, ox2_pt * 2.0, oy2_pt * 2.0) == pytest.approx((0.0, 0.0), abs=0.05)
    assert bim_levels.sheet_px_to_world_m(al3, 200.0 * 2.0, 180.0 * 2.0) == pytest.approx((0.0, 0.0), abs=0.05)

    # Sheet 1 & Sheet 2 Grid C-3 pixels BOTH stack at (11.0, 9.0) in world meters!
    c3_p1 = bim_levels.sheet_px_to_world_m(al1, (ox1_pt + 11.0 * pt_per_m) * 2.0, (oy1_pt + 9.0 * pt_per_m) * 2.0)
    c3_p2 = bim_levels.sheet_px_to_world_m(al2, (ox2_pt + 11.0 * pt_per_m) * 2.0, (oy2_pt + 9.0 * pt_per_m) * 2.0)
    assert c3_p1 == pytest.approx((11.0, 9.0), abs=0.05)
    assert c3_p2 == pytest.approx((11.0, 9.0), abs=0.05)

    # Verify bim_model.json persisted grids and sheet_alignments
    bim_disk = json.loads((pdir / "bim_model.json").read_text(encoding="utf-8"))
    assert len(bim_disk["grids"]) == 6
    assert set(bim_disk["sheet_alignments"].keys()) == {"struct.pdf", "struct.pdf#2", "struct.pdf#3"}


# ── 6. Manual 2-point alignment nudge & sheet_px_to_world_m round-trip ───────

def test_manual_two_point_alignment_nudge_and_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("Manual Align", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid

    doc = fitz.open()
    doc.new_page(width=1190, height=842)
    pdf_path = pdir / "source" / "site.pdf"
    doc.save(pdf_path)
    store.update_project(pid, source_files=[{"name": "site.pdf", "sha256": _sha256(pdf_path)}])

    # Pre-seed 2 levels so floor_index override can be tested
    bim_levels.extract_project_levels(pid)
    bim_path = pdir / "bim_model.json"
    bim = json.loads(bim_path.read_text(encoding="utf-8"))
    bim["levels"] = [
        {"index": 0, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 4.0, "ceiling_height_m": None, "source": "manual", "manual_edit": True},
        {"index": 1, "name": "Level 2", "elevation_m": 4.0, "height_m": 3.5, "ceiling_height_m": None, "source": "manual", "manual_edit": True},
    ]
    bim_path.write_text(json.dumps(bim), encoding="utf-8")

    # 2-point alignment pinning p1=(200, 150) -> (0, 0) and p2=(200, 450) -> (6.0, 0.0) (a -90° rotation + 0.02 m/px)
    r_2pt = bim_levels.set_sheet_manual_alignment(
        pid,
        "site.pdf",
        p1_px=(200.0, 150.0),
        p2_px=(200.0, 450.0),
        target1_m=(0.0, 0.0),
        target2_m=(6.0, 0.0),
        floor_index=1,
    )
    al = r_2pt["alignment"]
    assert al["manual_edit"] is True
    assert al["method"] == "manual"
    assert al["floor_index"] == 1 and al["floor_name"] == "Level 2"
    assert al["meters_per_px"] == pytest.approx(0.02, abs=1e-6)
    assert al["rotation_deg"] == pytest.approx(-90.0, abs=1e-4)

    # Exact target pinning
    assert bim_levels.sheet_px_to_world_m(al, 200.0, 150.0) == pytest.approx((0.0, 0.0), abs=1e-6)
    assert bim_levels.sheet_px_to_world_m(al, 200.0, 450.0) == pytest.approx((6.0, 0.0), abs=1e-6)

    # Round-trip across arbitrary points & angles
    for rot in (0.0, 30.0, -45.0, 90.0, -90.0, 180.0):
        sample_al = {"origin_x_px": 312.5, "origin_y_px": 198.25, "meters_per_px": 0.0176389, "rotation_deg": rot}
        for pt_px in ((0.0, 0.0), (312.5, 198.25), (1240.8, 765.4), (-50.0, 420.0)):
            wx, wy = bim_levels.sheet_px_to_world_m(sample_al, pt_px[0], pt_px[1])
            rx, ry = bim_levels.world_m_to_sheet_px(sample_al, wx, wy)
            assert (rx, ry) == pytest.approx(pt_px, abs=1e-6)

    # World-meter nudge shifts every point's world coordinate by (+2.5, -1.25)
    before_w = bim_levels.sheet_px_to_world_m(al, 250.0, 300.0)
    r_nudge = bim_levels.set_sheet_manual_alignment(pid, "site.pdf", dx_m=2.5, dy_m=-1.25)
    al_nudged = r_nudge["alignment"]
    after_w = bim_levels.sheet_px_to_world_m(al_nudged, 250.0, 300.0)
    assert after_w == pytest.approx((before_w[0] + 2.5, before_w[1] - 1.25), abs=1e-4)

    # align_project_sheets(force=False) preserves manual_edit=True; force=True overwrites it
    r_auto_keep = bim_levels.align_project_sheets(pid, force=False)
    assert r_auto_keep["sheet_alignments"]["site.pdf"]["manual_edit"] is True
    assert r_auto_keep["sheet_alignments"]["site.pdf"]["origin_x_px"] == pytest.approx(al_nudged["origin_x_px"], abs=1e-3)

    r_auto_force = bim_levels.align_project_sheets(pid, force=True)
    assert r_auto_force["sheet_alignments"]["site.pdf"]["manual_edit"] is False
    assert r_auto_force["sheet_alignments"]["site.pdf"]["method"] == "sheet_origin"


# ── 7. Post-index hook integration & sample project skip ─────────────────────

def test_apply_after_index_skips_sample_and_hooks_into_plan_index_build(tmp_path, monkeypatch):
    import auto_scale
    import floor_auto
    import takeoff_warm

    # Sample project is safely skipped without touching disk
    skipped = bim_levels.apply_after_index(pic.SAMPLE_PROJECT_ID)
    assert skipped["skipped"] is True

    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(pic, "STANDIN", None)
    monkeypatch.setattr(pic, "REFRESH_STANDIN", None)
    monkeypatch.setattr(sr, "STANDIN", None)
    monkeypatch.setattr(sr, "JOB_STANDIN", None)
    sr._MEM.clear()
    monkeypatch.setenv("OTP_INDEX_PREWARM", "0")
    monkeypatch.setattr(floor_auto, "on_index_ready", lambda pid, key: False)
    monkeypatch.setattr(takeoff_warm, "on_index_ready", lambda pid: False)
    monkeypatch.delenv(lpi.VISION_INDEX_ENV, raising=False)
    monkeypatch.delenv(auto_scale.VISION_SCALE_ENV, raising=False)

    pid = store.create_project("Post Index BIM Hook", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid

    upp_100 = scale_labels.label_upp("1:100")
    pt_per_m = 1.0 / (upp_100 * M_PER_FT * bim_levels.PX_PER_PT)

    doc = fitz.open()
    # Page 1: Section
    p1 = doc.new_page(width=1190, height=842)
    p1.insert_text((450, 60), "POTONGAN A-A", fontsize=14)
    # Page 2: Ground Floor Plan with vector grids
    p2 = doc.new_page(width=1190, height=842)
    _draw_plan_with_grids(
        p2,
        x_grids=[("A", 160.0), ("B", 160.0 + 5.0 * pt_per_m), ("C", 160.0 + 10.0 * pt_per_m)],
        y_grids=[("1", 150.0), ("2", 150.0 + 4.0 * pt_per_m), ("3", 150.0 + 8.0 * pt_per_m)],
        title="DENAH LANTAI DASAR",
    )
    pdf_path = pdir / "source" / "project_set.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)
    store.update_project(pid, source_files=[{"name": "project_set.pdf", "sha256": sha}])

    replies = [
        {
            "sheet_no": "A-301",
            "sheet_title": "POTONGAN A-A",
            "sheet_kind": "section",
            "scale": "1:100",
            "is_not_to_scale": False,
            "level_markers": [
                {"label": "LANTAI DASAR", "elevation_m": 0.0, "ceiling_height_m": 2.9},
                {"label": "LANTAI 2", "elevation_m": 3.8, "ceiling_height_m": None},
            ],
        },
        {
            "sheet_no": "A-101",
            "sheet_title": "DENAH LANTAI DASAR",
            "sheet_kind": "plan",
            "floor_name": "Ground Floor",
            "elevation_m": 0.0,
            "scale": "1:100",
            "is_not_to_scale": False,
        },
    ]

    orig_render = lpi.pdfdoc.render_png

    def tagged_render(path, page=1, *, scale=1):
        return orig_render(path, page=page, scale=scale) + f":P={page}".encode()

    def keyed_vision(feature, image_bytes, mime_type, prompt, **kwargs):
        pno = int(image_bytes.rsplit(b":P=", 1)[-1].decode())
        return replies[pno - 1]

    monkeypatch.setattr(ai_features, "vision_available", lambda: True)
    monkeypatch.setattr(lpi.pdfdoc, "render_png", tagged_render)
    monkeypatch.setattr(ai_features, "vision_json", keyed_vision)

    st = plan_index.build(pid, pdir)
    assert st["state"] == "ready"

    # bim_levels.apply_after_index ran automatically right after auto_scale!
    bim_disk = json.loads((pdir / "bim_model.json").read_text(encoding="utf-8"))
    assert bim_disk["schema"] == "ibk.bim_model.v1"
    assert [l["name"] for l in bim_disk["levels"]] == ["Ground Floor", "Level 2"]
    assert [l["elevation_m"] for l in bim_disk["levels"]] == [0.0, 3.8]
    assert bim_disk["levels"][0]["height_m"] == pytest.approx(3.8)
    assert "project_set.pdf#2" in bim_disk["sheet_alignments"]
    assert bim_disk["sheet_alignments"]["project_set.pdf#2"]["method"] == "grid_vector"
    assert len(bim_disk["grids"]) == 6


def test_non_storey_markers_generic_datums_indonesian_floors_and_uniform_ground_floor_remap(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    pid = store.create_project("School Levels", "", "", "")["id"]
    pdir = store.PROJECTS_DIR / pid

    assert bim_levels.canonical_floor_name("DENAH KOLOM LT. UG") == "Upper Ground"
    assert bim_levels.canonical_floor_name("DENAH BALOK LT. MEP") == "MEP Floor"
    assert bim_levels.canonical_floor_name("K1 550x550 LANTAI - M") == "MEP Floor"
    assert bim_levels.canonical_floor_name("DENAH KOLOM LT. LG") == "Semi Basement"

    doc = fitz.open()
    for _ in range(5):
        doc.new_page(width=1190, height=842)
    pdf_path = pdir / "source" / "school.pdf"
    doc.save(pdf_path)
    sha = _sha256(pdf_path)
    store.update_project(pid, source_files=[{"name": "school.pdf", "sha256": sha}])

    # Section with real storeys + noisy SFL/FFL/ELV/BORDES/TANGGA/BALOK markers
    _write_vision_cache(
        pdir,
        sha,
        1,
        {
            "sheet": "school.pdf",
            "sheet_no": "STR-01-30",
            "sheet_title": "POTONGAN A-A",
            "sheet_kind": "section",
            "level_markers": [
                {"label": "LANTAI LG", "elevation_m": -3.9},
                {"label": "SFL -0.050", "elevation_m": -0.05},
                {"label": "FFL ±0.000", "elevation_m": 0.0},
                {"label": "LANTAI 1", "elevation_m": 0.0},
                {"label": "BORDES SL+1.950", "elevation_m": 1.95},
                {"label": "TANGGA SL+3.950", "elevation_m": 3.95},
                {"label": "LANTAI 2", "elevation_m": 4.0},
                {"label": "ELV +4.050", "elevation_m": 4.05},
                {"label": "BALOK 350x700", "elevation_m": 3.3},
                {"label": "SLAB t=12cm", "elevation_m": 3.88},
                {"label": "LANTAI MEP", "elevation_m": 8.0},
                {"label": "ATAP", "elevation_m": 11.15},
            ],
        },
    )
    _write_vision_cache(pdir, sha, 2, {"sheet": "school.pdf#2", "sheet_no": "STR-01-10", "sheet_title": "DENAH KOLOM LT. LG", "sheet_kind": "plan"})
    _write_vision_cache(pdir, sha, 3, {"sheet": "school.pdf#3", "sheet_no": "STR-01-11", "sheet_title": "DENAH KOLOM LT. 1", "sheet_kind": "plan"})
    _write_vision_cache(pdir, sha, 4, {"sheet": "school.pdf#4", "sheet_no": "STR-01-12", "sheet_title": "DENAH KOLOM LT. 2", "sheet_kind": "plan"})
    _write_vision_cache(pdir, sha, 5, {"sheet": "school.pdf#5", "sheet_no": "STR-01-13", "sheet_title": "DENAH BALOK LT. MEP", "sheet_kind": "plan"})

    # Seed legacy uniform all-"Ground Floor" sheet_levels without _bim_auto_sheet_levels
    ann_dir = pdir / "takeoff_canvas"
    ann_dir.mkdir(parents=True, exist_ok=True)
    (ann_dir / "annotations.json").write_text(
        json.dumps({
            "sheet_levels": {
                "school.pdf#2": "Ground Floor",
                "school.pdf#3": "Ground Floor",
                "school.pdf#4": "Ground Floor",
                "school.pdf#5": "Ground Floor",
            }
        }),
        encoding="utf-8",
    )

    out = bim_levels.extract_project_levels(pid)
    names = [lv["name"] for lv in out["levels"]]
    assert names == ["Semi Basement", "Level 1", "Level 2", "MEP Floor", "Roof"], names
    heights = {lv["name"]: lv["height_m"] for lv in out["levels"]}
    assert heights["Semi Basement"] == pytest.approx(3.9, abs=0.1)
    assert heights["Level 1"] == pytest.approx(4.0, abs=0.1)
    assert heights["Level 2"] == pytest.approx(4.0, abs=0.1)
    assert heights["MEP Floor"] == pytest.approx(3.15, abs=0.1)
    # Uniform default "Ground Floor" must NOT lock sheets onto Ground Floor
    assert out["sheet_levels"]["school.pdf#2"] == "Semi Basement"
    assert out["sheet_levels"]["school.pdf#4"] == "Level 2"
    assert out["sheet_levels"]["school.pdf#5"] == "MEP Floor"
