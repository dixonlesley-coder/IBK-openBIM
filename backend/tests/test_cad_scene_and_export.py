"""Tests for native CAD scene engine (cad_scene.py) and DWG/DXF round-trip writer."""
from __future__ import annotations

import gzip
import io
import json
import math
import os
import stat
import subprocess
import sys
from pathlib import Path

import ezdxf
from PIL import Image
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import cad_scene  # noqa: E402
import cad_sheets  # noqa: E402
import dwg_converter  # noqa: E402
import scale_labels  # noqa: E402
from reading import cad as reading_cad  # noqa: E402
from reading.settings import ReadingSettings  # noqa: E402


def _ink_coverage(img_bytes: bytes) -> tuple[int, int, float, float]:
    with Image.open(io.BytesIO(img_bytes)) as raw:
        img = raw.convert("RGB")
        w, h = img.size
        px = img.load()
        min_x, min_y, max_x, max_y = w, h, -1, -1
        for y in range(h):
            for x in range(w):
                r, g, b = px[x, y]
                if r < 245 or g < 245 or b < 245:
                    min_x = min(min_x, x)
                    min_y = min(min_y, y)
                    max_x = max(max_x, x)
                    max_y = max(max_y, y)
        if max_x < min_x:
            return w, h, 0.0, 0.0
        return w, h, (max_x - min_x + 1) / float(w), (max_y - min_y + 1) / float(h)


def _make_rich_modelspace_dxf() -> bytes:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # mm
    doc.layers.add("S-WALL", color=3)
    doc.layers.add("S-ANNO", color=2)
    doc.layers.add("S-HIDDEN", color=8, linetype="DASHED")

    blk = doc.blocks.new("TITLE_A1")
    blk.add_lwpolyline([(0, 0), (84100, 0), (84100, 59400), (0, 59400)], close=True)
    blk.add_attdef("SHEET_NO", (72000, 3000))
    blk.add_attdef("SHEET_TITLE", (50000, 3000))

    msp = doc.modelspace()
    for ox, sno, stitle in [
        (0.0, "S-101", "FOUNDATION PLAN"),
        (100000.0, "S-102", "FRAMING PLAN"),
    ]:
        ins = msp.add_blockref("TITLE_A1", (ox, 0.0))
        ins.add_auto_attribs({"SHEET_NO": sno, "SHEET_TITLE": stitle})
        msp.add_line((ox + 5000, 5000), (ox + 15000, 5000), dxfattribs={"layer": "S-WALL"})
        # Bulge polyline (semi-circular bay)
        msp.add_lwpolyline([(ox + 20000, 10000, 1.0), (ox + 24000, 10000, 0.0)], format="xyb", dxfattribs={"layer": "S-WALL"})
        msp.add_circle((ox + 30000, 20000), radius=1500.0, dxfattribs={"layer": "S-WALL"})
        msp.add_arc((ox + 35000, 20000), radius=2000.0, start_angle=0.0, end_angle=90.0, dxfattribs={"layer": "S-WALL"})
        msp.add_ellipse((ox + 42000, 20000), major_axis=(2000.0, 0.0), ratio=0.5, dxfattribs={"layer": "S-WALL"})
        msp.add_open_spline([(ox + 46000, 18000, 0), (ox + 48000, 22000, 0), (ox + 50000, 18000, 0), (ox + 52000, 21000, 0)], degree=3, dxfattribs={"layer": "S-WALL"})
        hatch = msp.add_hatch(dxfattribs={"layer": "S-WALL"})
        hatch.set_solid_fill()
        hatch.paths.add_polyline_path([(ox + 10000, 30000), (ox + 14000, 30000), (ox + 14000, 34000), (ox + 10000, 34000)], is_closed=True)
        msp.add_text(f"{sno} {stitle}", dxfattribs={"height": 1200.0, "layer": "S-ANNO"}).set_placement((ox + 10000, 45000))
        msp.add_mtext("NOTE: CONCRETE 30 MPa", dxfattribs={"char_height": 800.0, "layer": "S-ANNO", "insert": (ox + 10000, 42000)})
        msp.add_aligned_dim((ox + 5000, 5000), (ox + 11000, 5000), distance=2000.0, text="6000 mm", dxfattribs={"layer": "S-ANNO"}).render()

    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode("utf-8")


def test_parse_rich_model_frames_preserves_entities_and_exact_scale():
    dxf_bytes = _make_rich_modelspace_dxf()
    scenes, report = cad_scene.parse_dxf_to_scenes(dxf_bytes, "StructSet.dxf")

    assert report["split_mode"] == "model_frames"
    assert len(scenes) == 2
    assert [s["sheet_id"] for s in scenes] == ["StructSet.cad", "StructSet.cad#2"]
    assert [s["sheet_no"] for s in scenes] == ["S-101", "S-102"]
    assert [s["sheet_title"] for s in scenes] == ["FOUNDATION PLAN", "FRAMING PLAN"]

    s0 = scenes[0]
    assert s0["schema"] == cad_scene.SCHEMA_SCENE
    assert s0["units"]["code"] == "mm"
    assert s0["units"]["meters_per_unit"] == 0.001
    assert s0["units"]["verified"] is True
    assert s0["units"]["verification_source"] == "dimension_match"
    assert s0["units"]["needs_verification"] is False
    assert s0["units"]["scale_hint"] == "1:100"

    # Check exact frame <-> logical <-> units_per_px identity
    fw = s0["frame"]["maxX"] - s0["frame"]["minX"]
    expected_upp = fw * 0.001 * cad_scene.FEET_PER_METER / s0["viewport"]["logical_w"]
    assert s0["viewport"]["units_per_px"] == pytest.approx(expected_upp, rel=1e-9)

    types = {e["type"] for e in s0["entities"]}
    assert {"LINE", "LWPOLYLINE", "CIRCLE", "ARC", "ELLIPSE", "SPLINE", "HATCH", "TEXT", "MTEXT", "DIMENSION", "INSERT"} <= types
    assert "TITLE_A1" in s0["blocks"]
    bulge_poly = next(e for e in s0["entities"] if e["type"] == "LWPOLYLINE")
    assert len(bulge_poly["pts"][0]) == 3 and bulge_poly["pts"][0][2] == pytest.approx(1.0)
    arc = next(e for e in s0["entities"] if e["type"] == "ARC")
    assert arc["startAngle"] == pytest.approx(0.0, abs=1e-6)
    assert arc["endAngle"] == pytest.approx(math.pi / 2.0, rel=1e-6)


def test_paper_space_viewport_exact_scale_detail_region_and_clip():
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    msp.add_line((0, 0), (10000, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_text("10000 mm WALL", dxfattribs={"height": 300}).set_placement((1000, 500))
    # Detail geometry at (50000, 50000) viewed only by detail viewport
    msp.add_line((50000, 50000), (51000, 50000), dxfattribs={"layer": "A-DET"})
    # Far outside all viewports (should be clipped/excluded)
    msp.add_line((99000, 99000), (105000, 99000), dxfattribs={"layer": "OUTSIDE"})

    lay = doc.layouts.new("A-101")
    lay.dxf_layout.dxf.plot_paper_units = 1  # mm paper units
    lay.add_lwpolyline([(0, 0), (500, 0), (500, 350), (0, 350)], close=True)
    lay.add_viewport(center=(250, 175), size=(500, 350), view_center_point=(250, 175), view_height=350)
    # Main plan viewport: 400x300 mm viewing 30,000 mm -> 1:100
    lay.add_viewport(center=(220, 175), size=(400, 300), view_center_point=(5000, 0), view_height=30000)
    # Detail viewport: 80x80 mm viewing 1,600 mm -> 1:20
    lay.add_viewport(center=(450, 250), size=(80, 80), view_center_point=(50500, 50000), view_height=1600)

    out = io.StringIO()
    doc.write(out)
    scenes, rep = cad_scene.parse_dxf_to_scenes(out.getvalue().encode("utf-8"), "Plan.dxf")

    assert rep["split_mode"] == "paper_space"
    assert len(scenes) == 1
    sc = scenes[0]
    assert sc["units"]["scale_hint"] == "1:100"
    assert sc["units"]["paper_scale_ratio"] == pytest.approx(100.0, rel=1e-3)
    assert sc["viewport"]["units_per_px"] == pytest.approx(scale_labels.METRIC["1:100"] / 2.0, rel=1e-4)

    # Check 10,000 mm wall retained exact 10,000.0 world mm length
    walls = [e for e in sc["entities"] if e["type"] == "LINE" and e["layer"] == "A-WALL"]
    assert len(walls) == 1
    wlen = math.hypot(walls[0]["x2"] - walls[0]["x1"], walls[0]["y2"] - walls[0]["y1"])
    assert wlen == pytest.approx(10000.0, rel=1e-6)

    # Outside line excluded
    assert not any(e["layer"] == "OUTSIDE" for e in sc["entities"])

    # Detail viewport recorded as detail_region with scale_multiplier = 0.2 (1:20 on 1:100 sheet)
    assert len(sc["units"]["detail_regions"]) == 1
    assert sc["units"]["detail_regions"][0]["scale_multiplier"] == pytest.approx(0.2, rel=1e-3)


def test_wipeout_suppressed_and_outliers_trimmed_and_meters_cover_rendered():
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 6  # m
    lay = doc.layouts.new("COVER")
    lay.page_setup(size=(841, 594), margins=(0, 0, 0, 0), units="mm")
    lay.add_lwpolyline([(0.0, 0.0), (0.841, 0.0), (0.841, 0.594), (0.0, 0.594)], close=True)
    lay.add_viewport(center=(0.42, 0.30), size=(0.72, 0.48), view_center_point=(10.0, 10.0), view_height=20.0)
    for i in range(25):
        x = 0.04 + i * 0.03
        lay.add_line((x, 0.04), (x, 0.55), dxfattribs={"layer": "S-GRID"})
    lay.add_wipeout([(0.1, 0.1), (0.5, 0.1), (0.5, 0.4), (0.1, 0.4)])
    lay.add_line((1000.0, 1000.0), (1005.0, 1005.0), dxfattribs={"layer": "STRAY"})

    out = io.StringIO()
    doc.write(out)
    scenes, _rep = cad_scene.parse_dxf_to_scenes(out.getvalue().encode("utf-8"), "Cover.dxf")
    sc = scenes[0]

    # Wipeout must not emit a solid fill entity; stray faraway line trimmed
    assert not any(e["type"] == "HATCH" for e in sc["entities"])
    assert not any(e["layer"] == "STRAY" for e in sc["entities"])

    webp = cad_scene.render_cad_scene_image(sc, width=1600, dark=False, fmt="WEBP")
    assert webp[:4] == b"RIFF" and webp[8:12] == b"WEBP"
    w, h, cov_x, cov_y = _ink_coverage(webp)
    assert w >= 1200 and h >= 800
    assert cov_x > 0.70 and cov_y > 0.70


@pytest.mark.parametrize(
    ("insunits", "dim_p2", "dim_text", "exp_code", "exp_verified", "exp_needs", "exp_src"),
    [
        (0, (6000, 0), "6000", "mm", False, True, "dimension_match"),
        (0, (10, 0), "10'-0\"", "ft", False, True, "dimension_match"),
        (6, (6000, 0), "6.0 m", "m", False, True, "insunits"),  # conflict: $INSUNITS=6(m) vs 6000 units = 6.0m(mm)
        (2, (24, 0), "24'-0\"", "ft", True, False, "dimension_match"),
    ],
)
def test_unit_verifier_insunits_and_dimension_cross_check(
    insunits, dim_p2, dim_text, exp_code, exp_verified, exp_needs, exp_src
):
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = insunits
    msp = doc.modelspace()
    msp.add_line((0, 0), dim_p2)
    msp.add_aligned_dim((0, 0), dim_p2, distance=2.0, text=dim_text).render()
    out = io.StringIO()
    doc.write(out)

    scenes, _ = cad_scene.parse_dxf_to_scenes(out.getvalue().encode("utf-8"), "Units.dxf")
    u = scenes[0]["units"]
    assert u["code"] == exp_code
    assert u["verified"] is exp_verified
    assert u["needs_verification"] is exp_needs
    assert u["verification_source"] == exp_src
    if insunits == 6 and exp_needs:
        assert u["suggested_codes"][0] == "mm"


def test_nested_block_bomb_raises_too_complex():
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("B0")
    blk.add_line((0, 0), (1, 0))
    for i in range(1, 7):
        blk = doc.blocks.new(f"B{i}")
        for k in range(10):
            blk.add_blockref(f"B{i - 1}", (k * 2.0, 0))
    doc.modelspace().add_blockref("B6", (0, 0))
    out = io.StringIO()
    doc.write(out)

    with pytest.raises(cad_scene.TooComplex):
        cad_scene.parse_dxf_to_scenes(out.getvalue().encode("utf-8"), "Bomb.dxf", max_entities=5000)


def test_create_blank_cad_scene_and_bundle_persistence_and_patch(tmp_path: Path):
    s_mm = cad_scene.create_blank_cad_scene("Draft.cad", "Floor 1", units_code="mm", sheet_no="A-101")
    assert s_mm["frame"] == {"minX": 0.0, "minY": 0.0, "maxX": 84100.0, "maxY": 59400.0}
    assert s_mm["viewport"]["units_per_px"] == pytest.approx(scale_labels.METRIC["1:100"] / 2.0, rel=1e-6)

    s_ft = cad_scene.create_blank_cad_scene("Draft.cad#2", "Site Plan", units_code="ft", sheet_no="C-101")
    assert s_ft["frame"] == {"minX": 0.0, "minY": 0.0, "maxX": 144.0, "maxY": 96.0}
    assert s_ft["units"]["meters_per_unit"] == 0.3048

    with pytest.raises(ValueError):
        cad_scene.create_blank_cad_scene("Bad.cad", units_code="parsecs")

    src_dir = tmp_path / "source"
    manifest = cad_scene.write_cad_bundle(
        src_dir,
        "Draft",
        [s_mm, s_ft],
        orig_name="Draft.cad",
        orig_sha256="abc123",
        converted_from="blank",
        split_mode="blank",
    )
    assert manifest["schema"] == cad_scene.SCHEMA_MANIFEST
    assert manifest["pages"] == 2
    assert (src_dir / "Draft.cad").is_file()
    assert (src_dir / "Draft.cad.sheets" / "sheet_001.cad.json.gz").is_file()
    assert (src_dir / "Draft.cad.sheets" / "sheet_002.cad.json.gz").is_file()

    assert cad_scene.read_cad_manifest(src_dir, "Draft.cad")["pages"] == 2
    p2 = cad_scene.resolve_cad_sheet_path(src_dir, "Draft.cad#2")
    assert p2.name == "sheet_002.cad.json.gz"

    loaded = cad_scene.load_cad_scene(src_dir, "Draft.cad")
    assert loaded["rev"] == 1

    patched = cad_scene.apply_cad_patch(src_dir, "Draft.cad", {
        "base_rev": 1,
        "add": [
            {"id": "w1", "type": "WALL", "layer": "A-WALL", "pts": [[1000, 1000], [9000, 1000]], "thickness": 200.0, "height": 3000.0, "justification": "center", "wall_type": "CMU-200", "openings": [{"offset": 2000.0, "width": 1000.0, "height": 2100.0, "sill": 0.0, "kind": "door"}]},
            {"id": "l1", "type": "LINE", "layer": "A-WALL", "x1": 1000, "y1": 2000, "x2": 5000, "y2": 2000},
        ],
        "layer_ops": [{"op": "add", "layer": {"name": "A-EQUIP", "aci": 6}}],
        "blocks_upsert": {"DOOR900": {"base": [0, 0], "entities": [{"id": "b1", "type": "LINE", "layer": "0", "x1": 0, "y1": 0, "x2": 0, "y2": 900}]}},
        "grid": {"spacing": 500.0},
    })
    assert patched["rev"] == 2
    assert len(patched["entities"]) == 2
    assert patched["grid"]["spacing"] == 500.0
    assert "DOOR900" in patched["blocks"]
    assert any(l["name"] == "A-EQUIP" for l in patched["layers"])

    # Stale base_rev raises ConflictError
    with pytest.raises(cad_scene.ConflictError):
        cad_scene.apply_cad_patch(src_dir, "Draft.cad", {"base_rev": 1, "delete": ["l1"]})

    # Update & delete
    patched2 = cad_scene.apply_cad_patch(src_dir, "Draft.cad", {
        "base_rev": 2,
        "update": [{"id": "l1", "x2": 7500}],
        "delete": ["l1"],
    })
    assert patched2["rev"] == 3
    assert [e["id"] for e in patched2["entities"]] == ["w1"]
    assert cad_scene.read_cad_manifest(src_dir, "Draft.cad")["sheets"][0]["entity_count"] == 1


def test_lossless_dxf_export_all_12_entities_takeoff_and_audit():
    sc = cad_scene.create_blank_cad_scene("Full.cad", "All Entities", units_code="m", width=40.0, height=30.0)
    sc["blocks"]["SYM_VALVE"] = {
        "base": [0.0, 0.0],
        "entities": [
            {"id": "bv1", "handle": "10", "type": "CIRCLE", "layer": "0", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "cx": 0.0, "cy": 0.0, "r": 0.4},
        ],
    }
    sc["entities"] = [
        {"id": "e1", "handle": "A1", "type": "LINE", "layer": "A-WALL", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": 0.35, "z": 0.0, "takeoff_binding": None, "x1": 2.0, "y1": 2.0, "x2": 12.0, "y2": 2.0},
        {"id": "e2", "handle": "A2", "type": "LWPOLYLINE", "layer": "A-WALL", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "pts": [[2.0, 4.0, 0.5], [8.0, 4.0], [8.0, 10.0]], "closed": True},
        {"id": "e3", "handle": "A3", "type": "CIRCLE", "layer": "A-WALL", "aci": 1, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "cx": 15.0, "cy": 8.0, "r": 2.0},
        {"id": "e4", "handle": "A4", "type": "ARC", "layer": "A-DOOR", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "cx": 20.0, "cy": 8.0, "r": 1.5, "startAngle": 0.0, "endAngle": math.pi / 2.0},
        {"id": "e5", "handle": "A5", "type": "ELLIPSE", "layer": "A-WALL", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "cx": 25.0, "cy": 8.0, "mx": 2.0, "my": 0.0, "ratio": 0.6, "startParam": 0.0, "endParam": 2.0 * math.pi},
        {"id": "e6", "handle": "A6", "type": "SPLINE", "layer": "A-WALL", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "controlPts": [[2.0, 14.0], [4.0, 17.0], [7.0, 13.0], [10.0, 16.0]], "degree": 3, "closed": False, "sampled": [[2.0, 14.0], [10.0, 16.0]]},
        {"id": "e7", "handle": "A7", "type": "HATCH", "layer": "A-WALL", "aci": 3, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "loops": [[[12.0, 14.0], [16.0, 14.0], [16.0, 18.0], [12.0, 18.0]]], "solid": True, "pattern": "SOLID", "scale": 1.0, "angle": 0.0},
        {"id": "e8", "handle": "A8", "type": "TEXT", "layer": "A-ANNO", "aci": 2, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "x": 5.0, "y": 22.0, "text": "ROOM 101", "height": 0.5, "rotation": 0.0, "align": "LEFT", "width": 1.0, "style": "Standard"},
        {"id": "e9", "handle": "A9", "type": "MTEXT", "layer": "A-ANNO", "aci": 2, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "x": 5.0, "y": 24.0, "text": "CEILING 3.0m", "height": 0.4, "rotation": 0.0, "align": "TOP_LEFT", "width": 5.0, "style": "Standard"},
        {"id": "e10", "handle": "AA", "type": "DIMENSION", "layer": "A-ANNO", "aci": 2, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "dimType": "aligned", "p1": [2.0, 2.0], "p2": [12.0, 2.0], "defPt": [2.0, 1.0], "textPos": [7.0, 1.0], "textOverride": "10.0 m", "measured": 10.0},
        {"id": "e11", "handle": "AB", "type": "INSERT", "layer": "A-DOOR", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "block": "SYM_VALVE", "x": 22.0, "y": 16.0, "sx": 1.0, "sy": 1.0, "rotation": 45.0, "attribs": {"TAG": "V-1"}},
        {"id": "e12", "handle": "AC", "type": "WALL", "layer": "A-WALL", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": None, "z": 0.0, "takeoff_binding": None, "pts": [[2.0, 26.0], [18.0, 26.0]], "thickness": 0.25, "height": 3.0, "justification": "center", "wall_type": "PART-A", "openings": [{"offset": 4.0, "width": 1.2, "height": 2.1, "sill": 0.0, "kind": "door"}]},
    ]
    annotations = {
        "conditions": [
            {"id": "c1", "finish_tag": "LVT-1"},
            {"id": "c2", "finish_tag": "RB-1"},
            {"id": "c3", "finish_tag": "WT-1"},
        ],
        "shapes": [
            {
                "id": "sh1", "sheet_id": "Full.cad", "condition_id": "c1", "measure_role": "floor_area",
                "verts_norm": [[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]],
                "verts_norm_holes": [[[0.2, 0.2], [0.25, 0.2], [0.25, 0.25], [0.2, 0.25]]],
                "label": "Lobby",
            },
            {
                "id": "d_cut", "sheet_id": "Full.cad", "condition_id": "c1", "measure_role": "deduct",
                "cuts_shape_id": "sh1",
                "verts_norm": [[0.2, 0.2], [0.25, 0.2], [0.25, 0.25], [0.2, 0.25]],
            },
            {"id": "sh2", "sheet_id": "Full.cad", "condition_id": "c2", "measure_role": "linear", "verts_norm": [[0.1, 0.6], [0.6, 0.6]]},
            {"id": "sh3", "sheet_id": "Full.cad", "condition_id": "c3", "measure_role": "surface_area", "verts_norm": [[0.1, 0.7], [0.5, 0.7]]},
            {"id": "sh4", "sheet_id": "Full.cad", "condition_id": "c1", "measure_role": "count", "verts_norm": [[0.5, 0.5]]},
        ],
    }

    dxf_bytes = cad_scene.scenes_to_dxf_bytes([sc], include_cad=True, include_takeoff=True, annotations=annotations)
    doc = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    audit = doc.audit()
    assert audit.errors == [], [str(e) for e in audit.errors]

    layer_names = {l.dxf.name for l in doc.layers}
    assert {"OT-LVT-1", "OT-LVT-1-HOLE", "OT-LABELS", "OT-RB-1-LINEAR", "OT-WT-1-WALL", "OT-LVT-1-COUNT"} <= layer_names
    assert "SYM_VALVE" in doc.blocks

    # Round-trip back into cad_scene
    rt_scenes, _ = cad_scene.parse_dxf_to_scenes(dxf_bytes, "Full.dxf")
    rt_types = {e["type"] for e in rt_scenes[0]["entities"]}
    assert {"LINE", "LWPOLYLINE", "CIRCLE", "ARC", "ELLIPSE", "SPLINE", "HATCH", "TEXT", "MTEXT", "DIMENSION", "INSERT"} <= rt_types

    # Test rendering light & dark + PNG crop + overlay + grid
    webp_dark = cad_scene.render_cad_scene_image(sc, width=1200, dark=True, fmt="WEBP")
    assert webp_dark[:4] == b"RIFF" and webp_dark[8:12] == b"WEBP"
    png_crop = cad_scene.render_cad_scene_image(
        sc, width=800, dark=False, crop=(0.05, 0.05, 0.6, 0.6), fmt="PNG", overlay_ann=annotations, grid_ppf=18.0
    )
    assert png_crop[:8] == b"\x89PNG\r\n\x1a\n"


def test_cli_parse_writes_bundle_progress_and_previews(tmp_path: Path):
    dxf_path = tmp_path / "TwoSheets.dxf"
    dxf_path.write_bytes(_make_rich_modelspace_dxf())
    out_manifest = tmp_path / "bundle" / "TwoSheets.cad"
    prog_file = tmp_path / "prog.json"
    prev_dir = tmp_path / "previews"
    meta_out = tmp_path / "cad_meta.json"

    r = subprocess.run(
        [
            sys.executable,
            str(BACKEND_DIR / "cad_scene.py"),
            "parse",
            str(dxf_path),
            str(out_manifest),
            "--max-entities",
            "50000",
            "--progress-file",
            str(prog_file),
            "--preview-dir",
            str(prev_dir),
            "--meta-out",
            str(meta_out),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    rep = json.loads(r.stdout)
    assert rep["ok"] is True
    assert rep["pages"] == 2
    assert out_manifest.is_file()
    assert json.loads(prog_file.read_text())["sheets_done"] == 2
    assert (prev_dir / "sheet_001.webp").is_file()
    assert (prev_dir / "sheet_002.webp").is_file()
    assert meta_out.is_file()


def test_oda_to_dwg_and_reading_dxf_to_dwg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert dwg_converter.OdaDwgConverter.oda_dxf_to_dwg_args("/in", "/out", version="ACAD2010") == [
        "/in", "/out", "ACAD2010", "DWG", "0", "1", "*.DXF"
    ]

    fake_oda = tmp_path / "fake_oda.py"
    fake_oda.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "in_dir, out_dir = Path(sys.argv[1]), Path(sys.argv[2])\n"
        "for f in in_dir.glob('*.dxf'):\n"
        "    if b'FAIL' in f.read_bytes():\n"
        "        sys.exit(2)\n"
        "    (out_dir / f'{f.stem}.dwg').write_bytes(b'AC1032FAKE_DWG_BYTES')\n"
    )
    wrapper = tmp_path / ("ODAFileConverter.bat" if os.name == "nt" else "ODAFileConverter")
    wrapper.write_text(
        f"#!/usr/bin/env python3\nimport runpy, sys\nsys.argv[0] = {str(fake_oda)!r}\nrunpy.run_path({str(fake_oda)!r}, run_name='__main__')\n"
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)

    dxf_file = tmp_path / "plan.dxf"
    dxf_file.write_bytes(b"0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n")
    monkeypatch.setenv("ODA_CONVERTER", str(wrapper))

    res = dwg_converter.OdaDwgConverter().to_dwg(dxf_file, tmp_path / "out")
    assert res.is_ok and (res.out_path or res.dwg_path)
    assert Path(res.out_path or res.dwg_path).read_bytes() == b"AC1032FAKE_DWG_BYTES"

    dwg_bytes, rep = reading_cad.dxf_to_dwg(dxf_file.read_bytes(), prefer_oda=True)
    assert dwg_bytes == b"AC1032FAKE_DWG_BYTES" and rep["engine"] == "oda-file-converter"

    # When ODA unavailable & ACadSharp binary missing, dxf_to_dwg raises clean ValueError
    monkeypatch.delenv("ODA_CONVERTER", raising=False)
    monkeypatch.setattr(dwg_converter.OdaDwgConverter, "resolve_binary", staticmethod(lambda **_kw: None))
    bad_settings = ReadingSettings.from_env({"OTP_DWG2DXF": str(tmp_path / "missing_dwg2dxf")})
    with pytest.raises(ValueError) as exc:
        reading_cad.dxf_to_dwg(dxf_file.read_bytes(), settings=bad_settings, prefer_oda=True)
    assert "DWG export failed" in str(exc.value)


def test_real_acadsharp_dxf_to_dwg_roundtrip_if_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Check either configured dwg2dxf or /tmp/test-dwg2dxf/dwg2dxf built in VM
    cand = Path(ReadingSettings.from_env().dwg2dxf)
    if not cand.is_file():
        tmp_bin = Path("/tmp/test-dwg2dxf/dwg2dxf")
        if tmp_bin.is_file():
            cand = tmp_bin
        else:
            pytest.skip("ACadSharp dwg2dxf binary not built on disk")

    monkeypatch.setattr(dwg_converter.OdaDwgConverter, "resolve_binary", staticmethod(lambda **_kw: None))
    cfg = ReadingSettings.from_env({"OTP_DWG2DXF": str(cand), "OTP_READ_DWG": "on"})
    sc = cad_scene.create_blank_cad_scene("Rt.cad", "RoundTrip", units_code="mm", width=10000.0, height=8000.0)
    sc["entities"] = [
        {"id": "l1", "handle": "10", "type": "LINE", "layer": "A-WALL", "aci": 3, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0, "takeoff_binding": None, "x1": 100.0, "y1": 100.0, "x2": 5100.0, "y2": 100.0},
        {"id": "t1", "handle": "11", "type": "TEXT", "layer": "A-ANNO", "aci": 2, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0, "takeoff_binding": None, "x": 500.0, "y": 500.0, "text": "ROOM 204", "height": 250.0, "rotation": 0.0, "align": "LEFT", "width": 1.0, "style": "Standard"},
    ]
    dxf_bytes = cad_scene.scenes_to_dxf_bytes([sc])
    dwg_bytes, rep = reading_cad.dxf_to_dwg(dxf_bytes, settings=cfg, version="ACAD2018", prefer_oda=False)
    assert rep["ok"] is True and dwg_bytes[:4] == b"AC10"

    rt_dxf, rt_rep = reading_cad.dwg_to_dxf(dwg_bytes, settings=cfg, prefer_oda=False)
    assert rt_rep["ok"] is True
    rt_scenes, _ = cad_scene.parse_dxf_to_scenes(rt_dxf, "Rt.dxf")
    texts = [e["text"] for e in rt_scenes[0]["entities"] if e["type"] in ("TEXT", "MTEXT")]
    assert any("ROOM 204" in t for t in texts)

    # Also verify export_cad_dwg_bytes delegates cleanly
    monkeypatch.setattr("reading.cad.SETTINGS", cfg)
    dwg_bytes2, rep2 = cad_scene.export_cad_dwg_bytes(dxf_bytes, version="ACAD2010")
    assert rep2["ok"] is True and dwg_bytes2[:4] == b"AC10"


def test_cad_world_takeoff_export_combined_and_units_override():
    s1 = cad_scene.create_blank_cad_scene("Multi.cad", "Sheet 1", units_code="m", width=20.0, height=15.0, sheet_no="A-101")
    s1["entities"] = [{"id": "l1", "handle": "1", "type": "LINE", "layer": "A-WALL", "aci": 7, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0, "takeoff_binding": None, "x1": 1.0, "y1": 1.0, "x2": 11.0, "y2": 1.0}]
    s2 = cad_scene.create_blank_cad_scene("Multi.cad#2", "Sheet 2", units_code="m", width=20.0, height=15.0, sheet_no="A-102")
    s2["entities"] = [{"id": "l2", "handle": "2", "type": "LINE", "layer": "A-WALL", "aci": 7, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0, "takeoff_binding": None, "x1": 2.0, "y1": 2.0, "x2": 8.0, "y2": 2.0}]

    ann = {
        "conditions": [{"id": "c1", "finish_tag": "CPT-1"}, {"id": "c2", "finish_tag": "PIPE-1"}],
        "shapes": [
            {
                "id": "r_room",
                "sheet_id": "Multi.cad",
                "condition_id": "c1",
                "measure_role": "floor_area",
                "verts_norm": [[0.1, 0.2], [0.5, 0.2], [0.5, 0.8], [0.1, 0.8]],
                "cad_world": {
                    "schema": "cad_world_v1",
                    "outer": [[2.0, 2.0, 0.5], [10.0, 2.0], [10.0, 10.0], [2.0, 10.0]],
                    "holes": [[[4.0, 4.0], [6.0, 4.0], [6.0, 6.0], [4.0, 6.0]]],
                },
                "label": "Office",
            },
            {
                "id": "r_pipe",
                "sheet_id": "Multi.cad#2",
                "condition_id": "c2",
                "measure_role": "linear",
                "verts_norm": [[0.1, 0.5], [0.5, 0.5]],
                "cad_world": {
                    "schema": "cad_world_v1",
                    "entities": [{"type": "LINE", "x1": 2.0, "y1": 5.0, "x2": 12.0, "y2": 5.0}],
                },
            },
        ],
    }

    # Combined DXF in mm (scales 10m -> 10000mm)
    dxf_comb = cad_scene.scenes_to_dxf_bytes(
        [s1, s2], include_cad=True, include_takeoff=True, annotations=ann, combined=True, units_override="mm"
    )
    doc_c = ezdxf.read(io.StringIO(dxf_comb.decode("utf-8")))
    assert doc_c.audit().errors == []
    assert doc_c.header["$INSUNITS"] == 4
    ot_polys = [e for e in doc_c.modelspace().query("LWPOLYLINE") if e.dxf.layer == "OT-CPT-1"]
    assert len(ot_polys) == 1
    assert ot_polys[0].get_points("xyb")[0][2] == pytest.approx(0.5)
    assert ot_polys[0].get_points("xyb")[0][0] == pytest.approx(2000.0)

    # Takeoff-only multi-sheet layout DXF (combined=False, include_cad=False)
    dxf_layouts = cad_scene.scenes_to_dxf_bytes(
        [s1, s2], include_cad=False, include_takeoff=True, annotations=ann, combined=False
    )
    doc_l = ezdxf.read(io.StringIO(dxf_layouts.decode("utf-8")))
    assert doc_l.audit().errors == []
    assert "A-101" in doc_l.layouts and "A-102" in doc_l.layouts
    assert not list(doc_l.layouts.get("A-101").query("LINE[layer=='A-WALL']"))
    assert len(list(doc_l.layouts.get("A-102").query("LINE[layer=='OT-PIPE-1-LINEAR']"))) == 1


def test_sparse_two_frame_dxf_splits_via_insert_attribs_and_cad_history_patch(tmp_path: Path):
    # Sparse 2-frame DXF matching test_cad_async_progress._make_two_frame_dxf (1 LWPOLYLINE + 1 LINE + 1 TEXT + 2 ATTRIBs)
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    blk = doc.blocks.new("FRAME_A1")
    blk.add_lwpolyline([(0, 0), (84100, 0), (84100, 59400), (0, 59400)], close=True)
    blk.add_attdef("SHEET_NO", (70000, 3000))
    blk.add_attdef("SHEET_TITLE", (48000, 3000))
    for ox, sno, stitle in [(0, "S-101", "FOUNDATION PLAN"), (100000, "S-102", "ROOF FRAMING PLAN")]:
        ins = msp.add_blockref("FRAME_A1", (ox, 0))
        ins.add_auto_attribs({"SHEET_NO": sno, "SHEET_TITLE": stitle})
        msp.add_line((ox + 5000, 5000), (ox + 45000, 40000), dxfattribs={"layer": "S-BEAM"})
        msp.add_text(f"{sno} {stitle}", dxfattribs={"height": 1200, "layer": "S-ANNO"}).set_placement((ox + 8000, 25000))
    out = io.StringIO()
    doc.write(out)

    scenes, rep = cad_scene.parse_dxf_to_scenes(out.getvalue().encode("utf-8"), "SparseTwo.dxf")
    assert rep["split_mode"] == "model_frames"
    assert len(scenes) == 2
    assert [s["sheet_no"] for s in scenes] == ["S-101", "S-102"]

    # Also test cadHistory.js patch compatibility (op="set", rename newName, blocks_upsert[name]=None)
    src_dir = tmp_path / "src"
    sc = cad_scene.create_blank_cad_scene("PatchCompat.cad", "Compat", units_code="mm")
    cad_scene.write_cad_bundle(src_dir, "PatchCompat", [sc], orig_name="PatchCompat.cad", orig_sha256="x", converted_from="blank", split_mode="blank")
    p1 = cad_scene.apply_cad_patch(src_dir, "PatchCompat.cad", {
        "layer_ops": [
            {"op": "set", "name": "A-NEW", "aci": 4},
            {"op": "rename", "name": "A-NEW", "newName": "A-RENAMED"},
        ],
        "blocks_upsert": {"BLK1": {"base": [0, 0], "entities": []}},
    })
    assert any(l["name"] == "A-RENAMED" and l["aci"] == 4 for l in p1["layers"])
    assert "BLK1" in p1["blocks"]
    p2 = cad_scene.apply_cad_patch(src_dir, "PatchCompat.cad", {"blocks_upsert": {"BLK1": None}})
    assert "BLK1" not in p2["blocks"]


def test_bound_lwpolyline_with_holes_emits_ot_hole_layer():
    sc = cad_scene.create_blank_cad_scene("SlabHoles.cad", "Slab", units_code="mm", width=20000.0, height=15000.0)
    sc["entities"] = [
        {
            "id": "poly_slab",
            "handle": "20",
            "type": "LWPOLYLINE",
            "layer": "A-SLAB",
            "aci": 3,
            "color": None,
            "linetype": "CONTINUOUS",
            "lineweight_mm": 0.25,
            "z": 0.0,
            "takeoff_binding": {"condition_id": "c_slab", "shape_id": "sh_slab"},
            "pts": [[1000.0, 1000.0, 0.5], [10000.0, 1000.0], [10000.0, 8000.0], [1000.0, 8000.0]],
            "holes": [[[3000.0, 3000.0], [6000.0, 3000.0], [6000.0, 5000.0], [3000.0, 5000.0]]],
            "closed": True,
        },
        {
            "id": "poly_pad",
            "handle": "21",
            "type": "LWPOLYLINE",
            "layer": "A-SLAB",
            "aci": 3,
            "color": None,
            "linetype": "CONTINUOUS",
            "lineweight_mm": 0.25,
            "z": 0.0,
            "takeoff_binding": {"condition_id": "c_pad", "shape_id": "sh_pad"},
            "pts": [[12000.0, 1000.0], [18000.0, 1000.0], [18000.0, 6000.0], [12000.0, 6000.0]],
            "closed": True,
        },
    ]
    ann = {
        "conditions": [
            {"id": "c_slab", "finish_tag": "SLAB-BULGE"},
            {"id": "c_pad", "finish_tag": "PAD-NORM"},
        ],
        "shapes": [
            {
                "id": "sh_slab",
                "sheet_id": "SlabHoles.cad",
                "condition_id": "c_slab",
                "measure_role": "floor_area",
                "verts_norm": [[0.05, 0.46], [0.5, 0.46], [0.5, 0.93], [0.05, 0.93]],
                "verts_norm_holes": [[[0.15, 0.66], [0.3, 0.66], [0.3, 0.8], [0.15, 0.8]]],
                "label": "Slab 1",
                "cad_world": {
                    "schema": "cad_world_v1",
                    "entities": [sc["entities"][0]],
                },
            },
            {
                "id": "sh_pad",
                "sheet_id": "SlabHoles.cad",
                "condition_id": "c_pad",
                "measure_role": "floor_area",
                "verts_norm": [[0.6, 0.6], [0.9, 0.6], [0.9, 0.93], [0.6, 0.93]],
                "verts_norm_holes": [[[0.7, 0.7], [0.8, 0.7], [0.8, 0.8], [0.7, 0.8]]],
                "cad_world": {
                    "schema": "cad_world_v1",
                    "entities": [sc["entities"][1]],
                },
            },
        ],
    }

    dxf_bytes = cad_scene.scenes_to_dxf_bytes([sc], include_cad=True, include_takeoff=True, annotations=ann)
    doc = ezdxf.read(io.StringIO(dxf_bytes.decode("utf-8")))
    assert doc.audit().errors == []

    msp = doc.modelspace()
    slab_holes = [e for e in msp.query("LWPOLYLINE") if e.dxf.layer == "OT-SLAB-BULGE-HOLE"]
    assert len(slab_holes) == 1
    assert slab_holes[0].closed is True
    assert slab_holes[0].dxf.color == 8
    pts = [(round(p[0], 3), round(p[1], 3)) for p in slab_holes[0].get_points("xy")]
    assert pts == [(3000.0, 3000.0), (6000.0, 3000.0), (6000.0, 5000.0), (3000.0, 5000.0)]

    # Verify fallback to verts_norm_holes when cad_ents LWPOLYLINE omits holes
    pad_holes = [e for e in msp.query("LWPOLYLINE") if e.dxf.layer == "OT-PAD-NORM-HOLE"]
    assert len(pad_holes) == 1 and pad_holes[0].closed is True and pad_holes[0].dxf.color == 8
    assert doc.layers.get("OT-SLAB-BULGE-HOLE").color == 8


def test_light_paper_contrast_remaps_bright_aci_colors():
    # Light-paper contrast remaps yellow/cyan/green; dark mode preserves original vibrant colors
    assert cad_scene._aci_to_rgb(2, dark=False) == (180, 83, 9)    # #B45309
    assert cad_scene._aci_to_rgb(4, dark=False) == (3, 105, 161)   # #0369A1
    assert cad_scene._aci_to_rgb(3, dark=False) == (21, 128, 61)   # #15803D
    assert cad_scene._aci_to_rgb(2, dark=True) == (255, 255, 0)

    sc = cad_scene.create_blank_cad_scene("Yellow.cad", "Yellow", units_code="mm", width=1000.0, height=1000.0)
    sc["layers"].append({"name": "Y-LAYER", "aci": 2, "color": None, "linetype": "CONTINUOUS", "lineweight_mm": 0.5, "on": True, "frozen": False, "locked": False, "is_base": True})
    sc["entities"] = [
        {"id": "yl1", "handle": "1", "type": "LINE", "layer": "Y-LAYER", "aci": 256, "color": None, "linetype": "BYLAYER", "lineweight_mm": 1.0, "z": 0.0, "takeoff_binding": None, "x1": 100.0, "y1": 500.0, "x2": 900.0, "y2": 500.0},
        {"id": "yt1", "handle": "2", "type": "TEXT", "layer": "0", "aci": 2, "color": "#FFFF00", "linetype": "CONTINUOUS", "lineweight_mm": 0.25, "z": 0.0, "takeoff_binding": None, "x": 200.0, "y": 700.0, "text": "YELLOW", "height": 100.0, "rotation": 0.0, "align": "LEFT", "width": 1.0, "style": "Standard"},
    ]
    png_bytes = cad_scene.render_cad_scene_image(sc, width=400, dark=False, fmt="PNG")
    with Image.open(io.BytesIO(png_bytes)) as im:
        rgb = im.convert("RGB")
        # Check rendered line row (y = 200) contains remapped dark amber (180, 83, 9), never faint (255, 255, 0)
        row_pixels = [rgb.getpixel((x, 200)) for x in range(60, 340)]
        assert any(r < 200 and g < 120 and b < 40 for (r, g, b) in row_pixels)
        assert not any(r > 240 and g > 240 and b < 30 for (r, g, b) in row_pixels)




