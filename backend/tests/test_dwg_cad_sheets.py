"""Tests for DWG/DXF 1-sheet-per-page separation, ODA-first + ACadSharp fallback, CAD scale math, and Vision grounding."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import ezdxf
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import auto_scale
import cad_sheets
import cad_to_pdf
import local_plan_indexer
import pdfdoc
import scale_labels
import store
from reading import cad as reading_cad
from reading.settings import ReadingSettings


def _make_multi_frame_modelspace_dxf(path: Path) -> None:
    """Create 3 separate sheets arranged side-by-side in Model Space (100x scaled A1 borders at 1:100 in mm)."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    # Add an empty Paper Space layout stub to confirm is_real_paper_layout ignores empty Layout1 tabs
    # Block with ATTRIB for sheet number/title
    blk = doc.blocks.new("TITLE_KOP_A1")
    blk.add_lwpolyline([(0, 0), (84100, 0), (84100, 59400), (0, 59400)], close=True)
    blk.add_attdef("SHEET_NO", (72000, 3000))
    blk.add_attdef("SHEET_TITLE", (55000, 3000))

    specs = [
        (0, 80000, "S-101", "COLUMN LAYOUT PLAN"),
        (100000, 80000, "S-102", "BEAM LAYOUT PLAN"),
        (0, 0, "S-201", "COLUMN & BEAM REBAR DETAILS"),
    ]
    for ox, oy, sno, stitle in specs:
        ins = msp.add_blockref("TITLE_KOP_A1", (ox, oy))
        ins.add_auto_attribs({"SHEET_NO": sno, "SHEET_TITLE": stitle})
        msp.add_line((ox + 5000, oy + 5000), (ox + 45000, oy + 5000))
        msp.add_line((ox + 5000, oy + 5000), (ox + 5000, oy + 35000))
        msp.add_text(f"{sno} {stitle}", dxfattribs={"height": 1200}).set_placement((ox + 8000, oy + 20000))
        msp.add_aligned_dim((ox + 5000, oy + 40000), (ox + 11000, oy + 40000), distance=3000).render()
    doc.saveas(path)


def test_empty_paper_layout_ignored_and_model_frames_split_in_reading_order(tmp_path: Path):
    dxf_path = tmp_path / "structural_set.dxf"
    pdf_path = tmp_path / "structural_set.pdf"
    meta_path = tmp_path / "structural_set.cad_meta.json"
    _make_multi_frame_modelspace_dxf(dxf_path)

    rep = cad_to_pdf.convert(str(dxf_path), str(pdf_path), meta_out=str(meta_path))
    assert rep["split_mode"] == "model_frames"
    assert len(rep["sheets"]) == 3
    assert [s["layout"] for s in rep["sheets"]] == ["S-101", "S-102", "S-201"]

    with pdfdoc.open_pdf(pdf_path) as doc:
        assert len(doc) == 3

    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["insunits"] == "mm"
    assert meta["split_mode"] == "model_frames"
    assert len(meta["sheets"]) == 3
    for i, sno in enumerate(["S-101", "S-102", "S-201"]):
        sh = meta["sheets"][i]
        assert sh["sheet_no"] == sno
        assert sh["cad_scale_label"] == "1:100"
        assert sh["confidence"] == "high"
        assert sh["units_per_px"] and sh["units_per_px"] > 0
        # Exact 1:100 ISO A1 in Model Space (~84100mm wide at 36 in PDF): units_per_px must match true metric mm/pdf_pt
        expected_upp = (0.001 / sh["pdf_k"]) * cad_sheets.FEET_PER_METER / scale_labels.PX_PER_PT
        assert sh["units_per_px"] == pytest.approx(expected_upp, rel=1e-6)


def test_paper_space_viewport_exact_metric_scale(tmp_path: Path):
    dxf_path = tmp_path / "paperspace_1_100.dxf"
    pdf_path = tmp_path / "paperspace_1_100.pdf"
    meta_path = tmp_path / "paperspace_1_100.cad_meta.json"

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()
    msp.add_line((0, 0), (10000, 0))
    msp.add_text("10000 mm GRID", dxfattribs={"height": 300}).set_placement((1000, 500))

    lay = doc.layouts.new("A-101")
    lay.dxf_layout.dxf.plot_paper_units = 1  # mm paper units
    # Paper space 500x350 frame + main viewport 400x300 viewing 30,000 mm model height -> exactly 1:100
    lay.add_line((0, 0), (500, 0))
    lay.add_line((500, 0), (500, 350))
    lay.add_viewport(center=(250, 175), size=(500, 350), view_center_point=(250, 175), view_height=350)
    lay.add_viewport(center=(250, 175), size=(400, 300), view_center_point=(5000, 0), view_height=30000)
    doc.saveas(dxf_path)

    rep = cad_to_pdf.convert(str(dxf_path), str(pdf_path), meta_out=str(meta_path))
    assert rep["split_mode"] == "paper_space"
    assert len(rep["sheets"]) == 1
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    sh = meta["sheets"][0]
    assert sh["cad_scale_label"] == "1:100"
    assert sh["confidence"] == "high"
    # Must match scale_labels.METRIC["1:100"] / 2.0 exactly!
    assert sh["units_per_px"] == pytest.approx(scale_labels.METRIC["1:100"] / 2.0, rel=1e-4)


def test_dwg_to_dxf_prefers_oda_and_falls_back_to_acadsharp(monkeypatch, tmp_path: Path):
    calls: list[str] = []

    monkeypatch.setattr("reading.cad._run_oda", lambda data: (calls.append("oda") or (b"DXF-ODA", {"ok": True, "engine": "oda-file-converter"})))
    monkeypatch.setattr("reading.cad._run_acadsharp", lambda data, settings=None: (calls.append("acad") or (b"DXF-ACAD", {"ok": True, "engine": "acad"})))

    out_bytes, rep = reading_cad.dwg_to_dxf(b"AC1032", prefer_oda=True)
    assert out_bytes == b"DXF-ODA" and rep["engine"] == "oda-file-converter"
    assert calls == ["oda"]

    # When ODA unavailable, falls back to ACadSharp automatically
    calls.clear()
    monkeypatch.setattr("reading.cad._run_oda", lambda data: (calls.append("oda_none") or None))
    out_bytes2, rep2 = reading_cad.dwg_to_dxf(b"AC1032", prefer_oda=True)
    assert out_bytes2 == b"DXF-ACAD" and rep2["engine"] == "acad"
    assert calls == ["oda_none", "acad"]


def test_auto_scale_cad_plus_vision_and_indexer_hints(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    proj = tmp_path / "proj_cad"
    src = proj / "source"
    src.mkdir(parents=True)
    (proj / "project.json").write_text(json.dumps({"id": "proj_cad", "name": "CAD", "source_files": []}))

    dxf_path = tmp_path / "set.dxf"
    pdf_path = src / "set.pdf"
    meta_path = src / "set.cad_meta.json"
    _make_multi_frame_modelspace_dxf(dxf_path)
    cad_to_pdf.convert(str(dxf_path), str(pdf_path), meta_out=str(meta_path))

    # Vision grounding hints loader extracts lossless attributes, layers, dims & texts
    hints = local_plan_indexer._load_cad_grounding_hints(pdf_path, 1)
    assert "LOSSLESS CAD GROUNDING HINTS" in hints
    assert "S-101" in hints
    assert "COLUMN LAYOUT PLAN" in hints

    # auto_scale combines exact CAD geometry with AI Vision verification
    cad_sh0 = json.loads(meta_path.read_text(encoding="utf-8"))["sheets"][0]
    monkeypatch.setattr(auto_scale, "vision_scale_enabled", lambda: True)
    monkeypatch.setattr(auto_scale, "vision_parse_scale", lambda pid, sid: {"scale": "1:100", "scale_where": "title block"})
    res = auto_scale.ensure("proj_cad", "set.pdf", sheet_label="S-101")
    assert res is not None
    assert res["source"] == auto_scale.VIA_CAD_VISION
    assert res["units_per_px"] == pytest.approx(cad_sh0["units_per_px"], rel=1e-6)
    assert res["origin"] == auto_scale.ORIGIN_CAD_VISION_SAID
    assert "CAD geometry + AI Vision" in res["said"]
