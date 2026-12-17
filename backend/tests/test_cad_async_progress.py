"""Regression tests for fast adaptive CAD conversion, spatial partitioning, live progress & WebP previews,
and async background CAD upload/conversion/cancellation endpoints."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import ezdxf
from fastapi.testclient import TestClient
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import cad_jobs  # noqa: E402
import cad_sheets  # noqa: E402
import cad_to_pdf  # noqa: E402
import main  # noqa: E402
import pdfdoc  # noqa: E402
import store  # noqa: E402


def _make_dense_mm_structural_dxf(path: Path) -> None:
    """Create a realistic dense mm-scale ($INSUNITS=4) structural DXF with pattern hatches,
    solid column fills, circles, dense grid/rebar lines, and structural labels."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()

    # Drawing sheet frame (1:100 ISO A1 in mm)
    msp.add_lwpolyline([(0, 0), (84100, 0), (84100, 59400), (0, 59400)], close=True)

    # Dense grid + beam lines (>= 500 entities to trigger adaptive fast fidelity)
    for i in range(60):
        x = 4000 + i * 1200
        msp.add_line((x, 4000), (x, 54000), dxfattribs={"layer": "S-GRID"})
        for j in range(10):
            y = 5000 + j * 4500
            msp.add_line((x - 400, y), (x + 400, y + 300), dxfattribs={"layer": "S-BEAM"})

    # Rebar bar/stirrup circles (120 circles)
    for k in range(120):
        cx = 6000 + (k % 20) * 3500
        cy = 6000 + (k // 20) * 7000
        msp.add_circle((cx, cy), radius=250.0, dxfattribs={"layer": "S-REBAR"})

    # Pattern hatches that historically triggered huge pure-Python triangulation loops
    for h in range(8):
        hx = 5000 + h * 9000
        hatch = msp.add_hatch(dxfattribs={"layer": "S-SLAB-HATCH"})
        hatch.set_pattern_fill("ANSI31", scale=10.0)
        hatch.paths.add_polyline_path([(hx, 8000), (hx + 7000, 8000), (hx + 7000, 22000), (hx, 22000)], is_closed=True)

    # Solid concrete column fill (must remain filled under adaptive fast mode)
    solid = msp.add_hatch(color=2, dxfattribs={"layer": "S-COLS"})
    solid.set_solid_fill()
    solid.paths.add_polyline_path([(10000, 30000), (14000, 30000), (14000, 34000), (10000, 34000)], is_closed=True)

    # Structural labels & sheet title block text
    msp.add_text("S-101 STRUCTURAL PLAN", dxfattribs={"height": 1200, "layer": "S-ANNO"}).set_placement((52000, 2500))
    msp.add_text("C1 400x400", dxfattribs={"height": 800, "layer": "S-COLS"}).set_placement((10200, 34500))
    msp.add_text("B1 300x600", dxfattribs={"height": 800, "layer": "S-BEAM"}).set_placement((25000, 20000))

    doc.saveas(path)


def _make_two_frame_dxf(path: Path) -> None:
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
    doc.saveas(path)


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    monkeypatch.setattr(main.plan_index, "schedule", lambda *args, **kwargs: None)
    (tmp_path / "proj1").mkdir()
    (tmp_path / "proj1" / "project.json").write_text(
        json.dumps({"id": "proj1", "name": "Async CAD Proj", "source_files": []}),
        encoding="utf-8",
    )
    return TestClient(main.app)


def _post_chunk(client: TestClient, uid: str, name: str, index: int, total: int, blob: bytes, async_cad: str = "1"):
    data = {"upload_id": uid, "name": name, "index": str(index), "total": str(total)}
    if async_cad:
        data["async_cad"] = async_cad
    return client.post(
        "/api/projects/proj1/upload-chunk",
        data=data,
        files={"chunk": ("chunk", blob, "application/octet-stream")},
    )


def test_dense_mm_structural_dxf_fast_preserves_solid_fills_and_live_text(tmp_path: Path):
    dxf_path = tmp_path / "dense_structural.dxf"
    pdf_path = tmp_path / "dense_structural.pdf"
    texts_path = tmp_path / "dense_structural.texts.json"
    _make_dense_mm_structural_dxf(dxf_path)

    t0 = time.monotonic()
    rep = cad_to_pdf.convert(str(dxf_path), str(pdf_path), texts_out=str(texts_path))
    elapsed = time.monotonic() - t0

    assert elapsed < 5.0
    assert pdf_path.is_file()
    assert len(rep["sheets"]) == 1
    assert rep["sheets"][0]["fills"] > 0  # SOLID concrete fill preserved while ANSI31 outlines avoid stall

    with pdfdoc.open_pdf(pdf_path) as doc:
        assert len(doc) == 1
        page_text = doc[0].get_text()
    assert "S-101 STRUCTURAL PLAN" in page_text
    assert "C1 400x400" in page_text
    assert "B1 300x600" in page_text


def test_partition_geometry_by_frames_matches_crop_sheet_geometry():
    rec_lines = [
        (0.25, [(10.0, 10.0), (50.0, 40.0)], "S-BEAM"),
        (0.35, [(95.0, 20.0), (110.0, 30.0)], "S-BEAM"),  # crosses boundary of frame 1 & frame 2
        (0.25, [(150.0, 20.0), (180.0, 60.0)], "S-COLS"),
        (0.25, [(500.0, 500.0), (520.0, 520.0)], "OUTSIDE"),
    ]
    rec_fills = [
        ([[(12.0, 12.0), (20.0, 12.0), (20.0, 20.0), (12.0, 20.0)]], "S-COLS"),
        ([[(140.0, 15.0), (160.0, 15.0), (160.0, 35.0), (140.0, 35.0)]], "S-COLS"),
        ([[(310.0, 310.0), (320.0, 310.0), (320.0, 320.0), (310.0, 320.0)]], "OUTSIDE"),
    ]
    texts = [
        {"m": (1.0, 0.0, 0.0, 1.0, 25.0, 25.0), "text": "S-101", "layer": "S-ANNO", "width": 5.0, "cap": 3.0},
        {"m": (1.0, 0.0, 0.0, 1.0, 160.0, 40.0), "text": "S-102", "layer": "S-ANNO", "width": 5.0, "cap": 3.0},
        {"m": (1.0, 0.0, 0.0, 1.0, 400.0, 400.0), "text": "NOTE", "layer": "OUTSIDE", "width": 4.0, "cap": 3.0},
    ]
    frames = [
        {"frame_index": 0, "bbox": [0.0, 0.0, 100.0, 100.0], "name": "S-101"},
        {"frame_index": 1, "bbox": [105.0, 0.0, 205.0, 100.0], "name": "S-102"},
        {"frame_index": 2, "bbox": [210.0, 0.0, 300.0, 100.0], "name": "S-EMPTY"},
    ]

    partitioned = cad_sheets.partition_geometry_by_frames(rec_lines, rec_fills, texts, frames)
    expected = [
        cad_sheets.crop_sheet_geometry(rec_lines, rec_fills, texts, tuple(fr["bbox"]))
        for fr in frames
    ]

    assert len(partitioned) == len(expected) == 3
    for got, want in zip(partitioned, expected):
        assert got[0] == want[0]
        assert got[1] == want[1]
        assert got[2] == want[2]


def test_cad_scene_parse_cli_writes_progress_and_webp_previews(tmp_path: Path):
    dxf_path = tmp_path / "two_frames.dxf"
    cad_path = tmp_path / "two_frames.cad"
    prog_path = tmp_path / "progress.json"
    prev_dir = tmp_path / "previews"
    _make_two_frame_dxf(dxf_path)

    r = subprocess.run(
        [
            sys.executable,
            str(BACKEND_DIR / "cad_scene.py"),
            "parse",
            str(dxf_path),
            str(cad_path),
            "--bundle-dir",
            str(tmp_path),
            "--stem",
            "two_frames",
            "--progress-file",
            str(prog_path),
            "--preview-dir",
            str(prev_dir),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["ok"] is True
    assert len(payload["sheets"]) == 2
    assert cad_path.is_file()
    assert (tmp_path / "two_frames.cad.sheets" / "sheet_001.cad.json.gz").is_file()
    assert (tmp_path / "two_frames.cad.sheets" / "sheet_002.cad.json.gz").is_file()

    prog = json.loads(prog_path.read_text(encoding="utf-8"))
    assert prog["sheets_total"] == 2
    assert len(prog["sheets"]) == 2
    assert prog["sheets"][0]["preview_file"] == "sheet_001.webp"

    for idx in (1, 2):
        wp = prev_dir / f"sheet_{idx:03d}.webp"
        assert wp.is_file()
        raw = wp.read_bytes()
        assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        assert len(raw) > 100


def test_cad_to_pdf_cli_writes_progress_and_webp_previews(tmp_path: Path):
    dxf_path = tmp_path / "two_frames.dxf"
    pdf_path = tmp_path / "two_frames.pdf"
    prog_path = tmp_path / "progress.json"
    prev_dir = tmp_path / "previews"
    _make_two_frame_dxf(dxf_path)

    r = subprocess.run(
        [
            sys.executable,
            str(BACKEND_DIR / "cad_to_pdf.py"),
            str(dxf_path),
            str(pdf_path),
            "--progress-file",
            str(prog_path),
            "--preview-dir",
            str(prev_dir),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r.returncode == 0, r.stderr
    payload = json.loads(r.stdout)
    assert payload["ok"] is True
    assert len(payload["sheets"]) == 2

    prog = json.loads(prog_path.read_text(encoding="utf-8"))
    assert prog["sheets_total"] == 2
    assert len(prog["sheets"]) == 2
    assert prog["sheets"][0]["preview_file"] == "sheet_001.webp"

    for idx in (1, 2):
        wp = prev_dir / f"sheet_{idx:03d}.webp"
        assert wp.is_file()
        raw = wp.read_bytes()
        assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
        assert len(raw) > 100


def test_async_cad_chunk_upload_polls_progress_preview_and_commits(client: TestClient, tmp_path: Path):
    dxf_path = tmp_path / "StructSet.dxf"
    _make_two_frame_dxf(dxf_path)
    body = dxf_path.read_bytes()
    mid = len(body) // 2

    r1 = _post_chunk(client, "cad-u1", "StructSet.dxf", 0, 2, body[:mid], async_cad="1")
    assert r1.status_code == 200
    assert r1.json()["received"] == 1

    r2 = _post_chunk(client, "cad-u1", "StructSet.dxf", 1, 2, body[mid:], async_cad="1")
    assert r2.status_code == 200
    j2 = r2.json()
    assert j2["done"] is True
    assert j2["async_job"] is True
    assert j2["added"] == 0
    job_id = j2["job"]["job_id"]

    # Job appears in project CAD job listing
    listed = client.get("/api/projects/proj1/cad-jobs")
    assert listed.status_code == 200
    assert any(j["job_id"] == job_id for j in listed.json()["jobs"])

    # Poll until completed (should finish quickly on 2-sheet DXF)
    final_job = None
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        res = client.get(f"/api/projects/proj1/cad-jobs/{job_id}")
        assert res.status_code == 200
        st = res.json()
        if st["state"] in ("completed", "failed", "cancelled"):
            final_job = st
            break
        time.sleep(0.1)

    assert final_job is not None and final_job["state"] == "completed", final_job
    assert final_job["pct"] == 100
    assert final_job["stage"] == "done"
    assert final_job["sheets_total"] == 2
    assert final_job["sheets"][0]["preview_url"] == f"/api/projects/proj1/cad-jobs/{job_id}/preview/1"

    # Fetch streamed WebP thumbnail preview (crisp 2400px lossless base + 4096px zoomed on-demand)
    import io
    from PIL import Image
    import sheet_thumbs

    assert sheet_thumbs.MAX_W >= 4096
    prev = client.get(f"/api/projects/proj1/cad-jobs/{job_id}/preview/1")
    assert prev.status_code == 200
    assert prev.headers["content-type"].startswith("image/webp")
    assert prev.content[:4] == b"RIFF" and prev.content[8:12] == b"WEBP"
    with Image.open(io.BytesIO(prev.content)) as im_base:
        assert max(im_base.size) >= 2000, f"base preview too small: {im_base.size}"

    prev_hi = client.get(f"/api/projects/proj1/cad-jobs/{job_id}/preview/1", params={"w": 4096})
    assert prev_hi.status_code == 200
    assert prev_hi.headers["content-type"].startswith("image/webp")
    with Image.open(io.BytesIO(prev_hi.content)) as im_hi:
        assert max(im_hi.size) >= 3800, f"zoomed preview too small: {im_hi.size}"

    # Verify committed native .cad bundle and CAD metadata in project source directory (zero PDFs!)
    proj = store.get_project("proj1")
    src_names = [s["name"] for s in proj["source_files"]]
    assert "StructSet.cad" in src_names
    struct_entry = next(s for s in proj["source_files"] if s["name"] == "StructSet.cad")
    assert struct_entry["format"] == "cad"
    assert struct_entry["pages"] == 2
    assert struct_entry["converted_from"] == "dxf"
    src_dir = tmp_path / "proj1" / "source"
    assert not list(src_dir.glob("*.pdf"))
    assert (src_dir / "StructSet.cad.sheets" / "sheet_001.cad.json.gz").is_file()
    assert (src_dir / "StructSet.cad.sheets" / "sheet_002.cad.json.gz").is_file()
    meta_file = src_dir / "StructSet.cad_meta.json"
    assert meta_file.is_file()
    assert json.loads(meta_file.read_text(encoding="utf-8"))["split_mode"] == "model_frames"

    # Dismiss completed job cleanly
    d_res = client.delete(f"/api/projects/proj1/cad-jobs/{job_id}")
    assert d_res.status_code == 200 and d_res.json() == {"ok": True}
    assert client.get(f"/api/projects/proj1/cad-jobs/{job_id}").status_code == 404


def test_async_cad_cancel_and_duplicate_fast_skip(client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    dxf_path = tmp_path / "SlowSet.dxf"
    _make_two_frame_dxf(dxf_path)
    body = dxf_path.read_bytes()

    entered = threading.Event()
    finished = threading.Event()

    def slow_cad(data: bytes, **kwargs):
        cancel_ev = kwargs.get("cancel_event")
        entered.set()
        if cancel_ev is not None:
            cancel_ev.wait(timeout=5.0)
        finished.set()
        return {"sheets": []}, {"sheets": []}

    with monkeypatch.context() as mp:
        mp.setattr(main, "_cad_to_scene", slow_cad)

        res = _post_chunk(client, "cad-cancel-1", "SlowSet.dxf", 0, 1, body, async_cad="1")
        assert res.status_code == 200
        job_id = res.json()["job"]["job_id"]
        assert entered.wait(timeout=3.0)

        c_res = client.post(f"/api/projects/proj1/cad-jobs/{job_id}/cancel")
        assert c_res.status_code == 200
        assert c_res.json()["state"] == "cancelled"
        assert finished.wait(timeout=3.0)

    # Now upload DupSet.dxf cleanly once, then duplicate-upload with async_cad=1
    dup_path = tmp_path / "DupSet.dxf"
    _make_two_frame_dxf(dup_path)
    dup_bytes = dup_path.read_bytes()

    # Sync first upload so DupSet is already recorded in source_files
    r_sync = client.post(
        "/api/projects/proj1/upload-chunk",
        data={"upload_id": "dup-sync", "name": "DupSet.dxf", "index": "0", "total": "1"},
        files={"chunk": ("chunk", dup_bytes, "application/octet-stream")},
    )
    assert r_sync.status_code == 200 and r_sync.json()["added"] == 1
    assert r_sync.json()["source_files"][0]["name"] == "DupSet.cad"

    # Duplicate async upload returns fast-skip immediately without starting a job
    r_dup = _post_chunk(client, "dup-async", "DupSet.dxf", 0, 1, dup_bytes, async_cad="1")
    assert r_dup.status_code == 200
    j_dup = r_dup.json()
    assert j_dup["done"] is True
    assert not j_dup.get("async_job")
    assert j_dup["added"] == 0
    assert j_dup["skipped"] and "already in this project" in j_dup["skipped"][0]["reason"]


def _ink_coverage_ratio(webp_path: Path) -> tuple[int, int, float, float]:
    from PIL import Image

    with Image.open(webp_path) as raw:
        img = raw.convert("RGB")
        w, h = img.size
        px = img.load()
        min_x, min_y, max_x, max_y = w, h, -1, -1
        for y in range(h):
            for x in range(w):
                r, g, b = px[x, y]
                if r < 245 or g < 245 or b < 245:
                    if x < min_x:
                        min_x = x
                    if y < min_y:
                        min_y = y
                    if x > max_x:
                        max_x = x
                    if y > max_y:
                        max_y = y
        if max_x < min_x or max_y < min_y:
            return w, h, 0.0, 0.0
        return w, h, (max_x - min_x + 1) / float(w), (max_y - min_y + 1) / float(h)


def test_meters_paper_space_scales_to_full_sheet_not_black_dot(tmp_path: Path):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 6  # meters
    lay = doc.layouts.new("COVER")
    # Reproduces real-world CAD files whose Paper Space declares mm plot units (plot_paper_units=1)
    # while drawing entities in meters (0.841 x 0.594).
    lay.page_setup(size=(841, 594), margins=(0, 0, 0, 0), units="mm")
    lay.add_lwpolyline([(0.0, 0.0), (0.841, 0.0), (0.841, 0.594), (0.0, 0.594)], close=True)
    lay.add_viewport(center=(0.42, 0.30), size=(0.72, 0.48), view_center_point=(10.0, 10.0), view_height=20.0)
    for i in range(12):
        x = 0.05 + i * 0.065
        lay.add_line((x, 0.04), (x, 0.55), dxfattribs={"layer": "S-GRID"})
    lay.add_text("STRUCTURAL COVER", dxfattribs={"height": 0.025, "layer": "S-ANNO"}).set_placement((0.15, 0.06))

    dxf_path = tmp_path / "cover_meters.dxf"
    pdf_path = tmp_path / "cover_meters.pdf"
    preview_dir = tmp_path / "previews"
    doc.saveas(dxf_path)

    rep = cad_to_pdf.convert(str(dxf_path), str(pdf_path), preview_dir=str(preview_dir))
    assert len(rep["sheets"]) == 1
    assert rep["sheets"][0]["layout"] == "COVER"

    with pdfdoc.open_pdf(pdf_path) as pdoc:
        rect = pdoc[0].rect
        w_in = rect.width / 72.0
        h_in = rect.height / 72.0
    assert w_in > 12.0 and h_in > 8.0, f"tiny Paper Space page ({w_in:.2f}x{h_in:.2f} in)"

    webp = preview_dir / "sheet_001.webp"
    assert webp.is_file()
    pw, ph, cov_x, cov_y = _ink_coverage_ratio(webp)
    assert pw >= 700 and ph >= 450
    assert cov_x > 0.70 and cov_y > 0.70, f"collapsed preview coverage: {cov_x:.3f} x {cov_y:.3f}"


def test_wipeout_background_fill_not_painted_black(tmp_path: Path):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    lay = doc.layouts.new("SD1")
    lay.page_setup(size=(841, 594), margins=(0, 0, 0, 0), units="mm")
    lay.add_lwpolyline([(0.0, 0.0), (841.0, 0.0), (841.0, 594.0), (0.0, 594.0)], close=True)
    lay.add_viewport(center=(420.0, 300.0), size=(700.0, 480.0), view_center_point=(500.0, 500.0), view_height=1000.0)
    for i in range(12):
        lay.add_line((60.0 + i * 60.0, 60.0), (60.0 + i * 60.0, 520.0), dxfattribs={"layer": "S-GRID"})
    lay.add_wipeout([(120.0, 120.0), (500.0, 120.0), (500.0, 360.0), (120.0, 360.0)])

    dxf_path = tmp_path / "wipeout_sd1.dxf"
    pdf_path = tmp_path / "wipeout_sd1.pdf"
    doc.saveas(dxf_path)

    rep = cad_to_pdf.convert(str(dxf_path), str(pdf_path))
    assert len(rep["sheets"]) == 1
    assert rep["sheets"][0]["line_paths"] > 0
    assert rep["sheets"][0]["fills"] == 0, f"wipeout painted opaque fill: {rep['sheets'][0]}"


def test_stray_faraway_outlier_trimmed_in_paper_space(tmp_path: Path):
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    lay = doc.layouts.new("DG")
    lay.page_setup(size=(841, 594), margins=(0, 0, 0, 0), units="mm")
    lay.add_lwpolyline([(0.0, 0.0), (841.0, 0.0), (841.0, 594.0), (0.0, 594.0)], close=True)
    lay.add_viewport(center=(420.0, 297.0), size=(720.0, 500.0), view_center_point=(1000.0, 1000.0), view_height=2000.0)
    for i in range(50):
        x = 30.0 + (i % 25) * 32.0
        lay.add_line((x, 30.0), (x + 15.0, 560.0), dxfattribs={"layer": "S-GRID"})
    # Single stray far-away entity that would otherwise shrink the sheet to a tiny dot
    lay.add_line((100000.0, 100000.0), (100010.0, 100010.0), dxfattribs={"layer": "S-ANNO"})

    dxf_path = tmp_path / "outlier_dg.dxf"
    pdf_path = tmp_path / "outlier_dg.pdf"
    preview_dir = tmp_path / "previews"
    doc.saveas(dxf_path)

    rep = cad_to_pdf.convert(str(dxf_path), str(pdf_path), preview_dir=str(preview_dir))
    assert len(rep["sheets"]) == 1
    webp = preview_dir / "sheet_001.webp"
    assert webp.is_file()
    _pw, _ph, cov_x, cov_y = _ink_coverage_ratio(webp)
    assert cov_x > 0.60 and cov_y > 0.60, f"outlier collapsed preview coverage: {cov_x:.3f} x {cov_y:.3f}"

