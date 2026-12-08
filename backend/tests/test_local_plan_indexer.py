"""End-to-end integration tests for the 100% local on-device Plan & Specification Indexer.

Verifies that with ``OTP_LOCAL_PLAN_INDEXER=1`` and all test stand-ins cleared (``STANDIN = None``),
OpenTakeoff indexes multi-sheet drawing sets and CSI MasterFormat specification books locally on
the user's machine with zero registration and zero network calls to Kentucky AI:

- Account, desktop welcome gate (``OTP_DESKTOP=1``), and MCP connector checks require no sign-in.
- ``GET /api/ka/account`` reports ``signed_in: False`` and ``features.plan_indexer: True``.
- Drawing sheets, title blocks, printed scales, schedules, rooms, tags, legends, and door swings
  are indexed and stored in every reader store ``plan_indexer_client.store_result`` populates.
- ``served_reading`` job and page queries (``query-table``, ``extract_sheet_text``, ``find_tags``,
  ``native_words``, ``placed("doors")``) run locally and populate disk + memory caches.
- CSI MasterFormat specification PDFs are indexed locally into sections, parts, articles, clauses,
  and cross-references searchable via ``/api/projects/{id}/specifications/*``.
- ``project_record`` coverage, entity search, and ``refresh_record`` (canvas & user corrections)
  run locally end to end.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pdf_fixtures as fitz
import pytest
from fastapi.testclient import TestClient

import config
import connectors
import ka_account
import kentucky_ai
import kentucky_link
import main
import plan_index
import plan_indexer_client as pic
import plan_reading
import served_reading as sr
import store


def _draw_grid_table(page, x_cols: list[float], y_top: float, row_h: float, rows: list[tuple[str, ...]], fontsize: float = 8.0) -> None:
    """Draw a ruled schedule table with cell borders and text inside each cell."""
    y_bottom = y_top + row_h * len(rows)
    for r_idx, row in enumerate(rows):
        y0 = y_top + r_idx * row_h
        page.draw_line((x_cols[0], y0), (x_cols[-1], y0), width=0.7)
        for c_idx, cell in enumerate(row):
            if c_idx + 1 < len(x_cols):
                page.insert_text((x_cols[c_idx] + 4, y0 + row_h - 5), str(cell), fontsize=fontsize)
    page.draw_line((x_cols[0], y_bottom), (x_cols[-1], y_bottom), width=0.7)
    for x in x_cols:
        page.draw_line((x, y_top), (x, y_bottom), width=0.7)


def _build_drawing_set_pdf(path: Path) -> Path:
    """Create a 2-sheet architectural PDF: A-101 floor plan (rooms, tags, door swings, scale) + A-601 schedules & legend."""
    doc = fitz.open()

    # Sheet 1: A-101 FIRST FLOOR PLAN (1224 x 792 pt, 1/4" = 1'-0" -> 18 pt/ft)
    p1 = doc.new_page(width=1224, height=792)
    # Title block in bottom-right corner
    p1.draw_rect((960, 660, 1200, 775), width=1.0)
    p1.insert_text((975, 685), "ACME MEDICAL CLINIC", fontsize=10)
    p1.insert_text((975, 710), "FIRST FLOOR PLAN", fontsize=12)
    p1.insert_text((975, 735), 'SCALE: 1/4" = 1\'-0"', fontsize=9)
    p1.insert_text((1080, 765), "A-101", fontsize=18)

    # Room boxes, room names & numbers, door tags, and detail callout
    p1.draw_rect((100, 120, 420, 380), width=1.2)
    p1.insert_text((210, 240), "OFFICE", fontsize=10)
    p1.insert_text((225, 256), "101", fontsize=10)
    p1.insert_text((395, 365), "D101", fontsize=8)

    p1.draw_rect((420, 120, 760, 380), width=1.2)
    p1.insert_text((530, 240), "CONFERENCE", fontsize=10)
    p1.insert_text((560, 256), "102", fontsize=10)
    p1.insert_text((580, 365), "D102", fontsize=8)

    p1.draw_rect((100, 380, 760, 520), width=1.2)
    p1.insert_text((380, 450), "CORRIDOR", fontsize=10)
    p1.insert_text((405, 466), "103", fontsize=10)

    p1.insert_text((120, 580), "GENERAL NOTES:", fontsize=10)
    p1.insert_text((120, 598), "1. VERIFY ALL DIMENSIONS IN FIELD PRIOR TO CONSTRUCTION.", fontsize=8)
    p1.insert_text((120, 614), "2. SEE 3/A-601 FOR ROOM FINISH AND DOOR SCHEDULES.", fontsize=8)

    # Vector 3'-0" door swing at 1/4" = 1'-0" (18 pt/ft -> 54 pt leaf + quarter-circle Bezier arc)
    hx, hy, r, k = 340.0, 380.0, 54.0, 0.5523
    for y in (hy, hy + 6):
        p1.draw_line((220, y), (hx, y), width=1.2)
        p1.draw_line((hx + r, y), (hx + r + 140, y), width=1.2)
    p1.draw_line((hx, hy), (hx, hy + 6), width=1.2)
    p1.draw_line((hx + r, hy), (hx + r, hy + 6), width=1.2)
    p1.draw_line((hx, hy), (hx, hy - r), width=0.7)
    p1.draw_bezier((hx, hy - r), (hx + k * r, hy - r), (hx + r, hy - k * r), (hx + r, hy), width=0.5)

    # Sheet 2: A-601 SCHEDULES AND LEGENDS
    p2 = doc.new_page(width=1224, height=792)
    p2.draw_rect((960, 660, 1200, 775), width=1.0)
    p2.insert_text((975, 685), "ACME MEDICAL CLINIC", fontsize=10)
    p2.insert_text((975, 710), "SCHEDULES AND LEGENDS", fontsize=12)
    p2.insert_text((975, 735), 'SCALE: 1/4" = 1\'-0"', fontsize=9)
    p2.insert_text((1080, 765), "A-601", fontsize=18)

    # Room Finish Schedule
    p2.insert_text((80, 72), "ROOM FINISH SCHEDULE", fontsize=12)
    _draw_grid_table(
        p2,
        [80, 160, 320, 430, 540, 650, 770],
        84,
        22,
        [
            ("ROOM", "NAME", "FLOOR", "BASE", "WALL", "CEILING"),
            ("101", "OFFICE", "CPT-1", "RB-1", "PT-1", "ACT-1"),
            ("102", "CONFERENCE", "LVT-1", "RB-1", "PT-2", "ACT-1"),
            ("103", "CORRIDOR", "LVT-1", "RB-1", "PT-1", "GWB"),
        ],
    )

    # Door Schedule
    p2.insert_text((80, 232), "DOOR SCHEDULE", fontsize=12)
    _draw_grid_table(
        p2,
        [80, 170, 270, 370, 490, 610, 730],
        244,
        22,
        [
            ("MARK", "WIDTH", "HEIGHT", "MATERIAL", "FRAME", "HW SET"),
            ("D101", "3'-0\"", "7'-0\"", "WOOD", "HM", "HW-1"),
            ("D102", "3'-0\"", "7'-0\"", "HOLLOW METAL", "HM", "HW-2"),
        ],
    )

    # Finish Legend
    p2.insert_text((80, 380), "FINISH LEGEND", fontsize=11)
    p2.insert_text((80, 402), "CPT-1   MODULAR CARPET TILE 24X24", fontsize=8.5)
    p2.insert_text((80, 420), "LVT-1   LUXURY VINYL PLANK 20 MIL", fontsize=8.5)
    p2.insert_text((80, 438), "RB-1    RUBBER COVE BASE 4 INCH", fontsize=8.5)

    doc.save(path)
    return path


def _build_spec_book_pdf(path: Path) -> Path:
    """Create a 3-page CSI MasterFormat specification book PDF with Divisions 09 and 08."""
    doc = fitz.open()

    # Page 1: Section 09 65 00 Part 1
    s1 = doc.new_page(width=612, height=792)
    s1.insert_text((72, 72), "SECTION 09 65 00 - RESILIENT FLOORING", fontsize=12)
    s1.insert_text((72, 104), "PART 1 - GENERAL", fontsize=10)
    s1.insert_text((72, 128), "1.01 SUMMARY", fontsize=10)
    s1.insert_text((90, 148), "A. Section Includes: Luxury vinyl tile (LVT-1) and resilient rubber base (RB-1).", fontsize=9)
    s1.insert_text((90, 166), "B. Related Requirements: Section 08 71 00 for door hardware thresholds.", fontsize=9)
    s1.insert_text((72, 194), "1.02 REFERENCES", fontsize=10)
    s1.insert_text((90, 214), "A. ASTM F1700 - Standard Specification for Solid Vinyl Floor Tile.", fontsize=9)
    s1.insert_text((72, 756), "SECTION 09 65 00 - Page 1", fontsize=8)

    # Page 2: Section 09 65 00 Parts 2 & 3
    s2 = doc.new_page(width=612, height=792)
    s2.insert_text((72, 72), "PART 2 - PRODUCTS", fontsize=10)
    s2.insert_text((72, 96), "2.01 LUXURY VINYL TILE", fontsize=10)
    s2.insert_text((90, 116), "A. Commercial 20 mil wear layer plank flooring, 6 inch by 36 inch nominal.", fontsize=9)
    s2.insert_text((72, 148), "PART 3 - EXECUTION", fontsize=10)
    s2.insert_text((72, 172), "3.01 INSTALLATION", fontsize=10)
    s2.insert_text((90, 192), "A. Maintain ambient room temperature between 65 deg F and 85 deg F for 48 hours.", fontsize=9)
    s2.insert_text((72, 224), "END OF SECTION 09 65 00", fontsize=10)
    s2.insert_text((72, 756), "SECTION 09 65 00 - Page 2", fontsize=8)

    # Page 3: Section 08 71 00 Door Hardware
    s3 = doc.new_page(width=612, height=792)
    s3.insert_text((72, 72), "SECTION 08 71 00 - DOOR HARDWARE", fontsize=12)
    s3.insert_text((72, 104), "PART 1 - GENERAL", fontsize=10)
    s3.insert_text((72, 128), "1.01 HARDWARE SETS", fontsize=10)
    s3.insert_text((90, 148), "A. Provide ANSI A156.2 Grade 1 mortise locksets for Hardware Sets HW-1 and HW-2.", fontsize=9)
    s3.insert_text((72, 180), "END OF SECTION 08 71 00", fontsize=10)
    s3.insert_text((72, 756), "SECTION 08 71 00 - Page 3", fontsize=8)

    doc.save(path)
    return path


@pytest.fixture
def local_env(tmp_path, monkeypatch):
    """Enable OTP_LOCAL_PLAN_INDEXER=1 with all stand-ins cleared and all Kentucky AI network calls blocked."""
    monkeypatch.setenv("OTP_LOCAL_PLAN_INDEXER", "1")
    monkeypatch.setenv("OTP_LOCAL", "1")
    monkeypatch.setenv("OTP_MARKETPLACE_OPEN", "1")
    monkeypatch.delenv("OTP_REQUIRE_SIGN_IN", raising=False)
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path / "projects")
    monkeypatch.setattr(config, "WORKSPACE_DIR", tmp_path / "ws")
    (tmp_path / "projects").mkdir(parents=True, exist_ok=True)
    (tmp_path / "ws").mkdir(parents=True, exist_ok=True)

    # Clear every test stand-in so production routing in plan_indexer_client & served_reading executes
    monkeypatch.setattr(pic, "STANDIN", None)
    monkeypatch.setattr(pic, "REFRESH_STANDIN", None)
    monkeypatch.setattr(pic, "SPEC_STANDIN", None)
    monkeypatch.setattr(sr, "STANDIN", None)
    monkeypatch.setattr(sr, "JOB_STANDIN", None)
    sr._MEM.clear()
    sr._FREE_FOR.clear()

    # Signed out of Kentucky AI, and fail immediately if any network call to Kentucky AI is attempted
    ka_account.set_token_store(ka_account.MemoryStore())
    kentucky_link.forget()
    plan_reading.forget()

    def _no_network(*args, **kwargs):
        raise AssertionError(f"Unexpected Kentucky AI network call in local indexer mode: {args!r} {kwargs!r}")

    monkeypatch.setattr(kentucky_ai, "call", _no_network)
    monkeypatch.setattr(kentucky_ai.httpx, "request", _no_network)
    monkeypatch.setattr(ka_account, "_http", _no_network)
    monkeypatch.setattr(kentucky_link, "fetch_models", _no_network)
    yield tmp_path
    sr._MEM.clear()
    sr._FREE_FOR.clear()
    ka_account.set_token_store(None)
    kentucky_ai.forget()


@pytest.mark.plan_reading_locked
@pytest.mark.ka_signed_out_mcp
def test_no_registration_required_for_account_desktop_mcp_and_plan_reading(local_env, monkeypatch):
    """Signed-out desktop & MCP modes unlock plan_indexer locally without faking signed_in=True."""
    import local_plan_indexer

    assert local_plan_indexer.enabled() is True
    assert local_plan_indexer.use_local_indexer() is True

    # Desktop shell (OTP_DESKTOP=1) opens directly without forcing a Kentucky AI welcome gate
    monkeypatch.setenv("OTP_DESKTOP", "1")
    assert ka_account.sign_in_required() is False
    assert ka_account.sign_in_switched_off() is True
    assert connectors.account_refusal() is None

    # Plan reading and feature gates pass while signed out
    assert plan_reading.allowed() is True
    plan_reading.require()
    assert kentucky_ai.has("plan_indexer") is True
    kentucky_ai.require("plan_indexer")
    with pytest.raises(kentucky_ai.PaidFeatureLocked):
        kentucky_ai.require("cloud_backup")

    client = TestClient(main.app)
    ka_view = client.get("/api/ka/account").json()
    assert ka_view["signed_in"] is False
    assert ka_view["account"] is None
    assert ka_view["features"]["plan_indexer"] is True
    assert ka_view["features"]["hosted_models"] is False
    assert ka_view["features"]["teams"] is False
    assert ka_view["features"]["cloud_backup"] is False

    acct_view = client.get("/api/account").json()
    assert acct_view["state"] == "signed_out"
    assert acct_view["required"] is False
    skip_res = client.post("/api/account/skip")
    assert skip_res.status_code == 200 and skip_res.json()["skipped"] is True

    # Explicit enterprise override OTP_REQUIRE_SIGN_IN=1 is still respected
    monkeypatch.setenv("OTP_REQUIRE_SIGN_IN", "1")
    assert ka_account.sign_in_required() is True
    assert ka_account.sign_in_switched_off() is False
    assert connectors.account_refusal() == connectors.SIGN_IN

    # If a user IS signed into a cloud account with the paid plan-indexer extension, cloud takes precedence
    monkeypatch.delenv("OTP_REQUIRE_SIGN_IN", raising=False)
    monkeypatch.setattr(
        kentucky_link,
        "extensions",
        lambda force=False: {"connected": True, "extensions": ["plan-indexer"], "error": None, "source": "account"},
    )
    assert local_plan_indexer.use_local_indexer() is False


def test_local_multi_sheet_plan_indexing_served_queries_and_record_refresh(local_env, monkeypatch):
    """Upload a 2-sheet drawing PDF, index locally with zero network calls, query schedules/text/tags/doors, and refresh record."""
    import local_plan_indexer
    import project_record

    client = TestClient(main.app)
    pid = store.create_project("Local Clinic Plans", "", "", "")["id"]
    project_dir = store.PROJECTS_DIR / pid

    drawing_pdf = _build_drawing_set_pdf(local_env / "clinic-plans.pdf")
    with open(drawing_pdf, "rb") as fh:
        up = client.post(f"/api/projects/{pid}/upload", files={"files": ("clinic-plans.pdf", fh, "application/pdf")})
    assert up.status_code == 200, up.text

    # Wait for the background pass scheduled by upload, then verify deterministic build state
    import time

    deadline = time.monotonic() + 60.0
    while plan_index.running(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    st = plan_index.build(pid, project_dir)
    assert st["state"] == "ready", st

    rec = store.get_project(pid)
    files = plan_index.plan_files(project_dir, rec)
    assert len(files) == 1
    sha = files[0]["sha256"]

    # Ledger records LOCAL_UID ("local-on-device") and ready state
    led = pic.ledger(project_dir)
    key = pic.set_key(files)
    assert led["sets"][key]["state"] == "ready"
    assert led["sets"][key]["uid"] == local_plan_indexer.LOCAL_UID
    assert pic.status(project_dir, files)["state"] == "ready"

    # Second pass on unchanged set is a fast no-op
    assert pic.index_plans(pid, project_dir, files, index_version=plan_index.INDEX_VERSION,
                           graph_path=plan_index._graph_path(project_dir)) is None

    # GET /api/projects/{pid}/plan-index summary reports ready, sheet numbers, titles, scales, and graph counts
    summary = client.get(f"/api/projects/{pid}/plan-index").json()
    assert summary["state"] == "ready"
    assert "locked" not in summary
    sheets_by_page = {s["page"]: s for s in summary["sheets"]}
    assert sheets_by_page[1]["sheet_no"] == "A-101"
    assert sheets_by_page[2]["sheet_no"] == "A-601"
    assert sheets_by_page[1]["scale"] and '1/4"' in sheets_by_page[1]["scale"]["label"]
    assert summary["graph"]["available"] is True
    assert summary["graph"]["tables"] >= 1
    assert summary["graph"]["rooms"] >= 2

    # Plan search over the local index works via HTTP
    search_res = client.get(f"/api/projects/{pid}/canvas/plan-search", params={"q": "CPT-1"})
    assert search_res.status_code == 200
    assert search_res.json()["count"] >= 1
    assert any(h["sheet_id"] == "clinic-plans.pdf#2" for h in search_res.json()["hits"])

    # Sheet graph HTTP endpoint returns indexed schedules and rooms without 402
    graph_res = client.get(f"/api/projects/{pid}/sheet-graph")
    assert graph_res.status_code == 200
    assert graph_res.json()["state"] == "ready"
    assert len(graph_res.json()["tables"]) >= 1

    # served_reading job query (query-table) runs locally and caches under index/served/job/local-on-device/
    sr._MEM.clear()
    q_finish = sr.query_job(project_dir, "query-table", {"query": "CPT-1"})
    assert isinstance(q_finish, dict)
    assert "CPT-1" in str(q_finish) and "OFFICE" in str(q_finish)
    job_cache_files = list((project_dir / "index" / "served" / "job" / local_plan_indexer.LOCAL_UID).glob("query-table.*.json"))
    assert len(job_cache_files) >= 1

    q_door = sr.query_job(project_dir, "query-table", {"query": "D101"})
    assert "D101" in str(q_door)

    # served_reading page queries: extract_sheet_text, find_tags, native_words, plain_text, placed("doors")
    src_pdf = project_dir / "source" / "clinic-plans.pdf"
    sr._MEM.clear()
    extracted = sr.extract_sheet_text(src_pdf, 0)
    joined_lines = "\n".join(ln.get("text", "") for ln in extracted.get("lines") or [])
    assert "OFFICE" in joined_lines and "CONFERENCE" in joined_lines
    page_cache_files = list((project_dir / "index" / "served" / sha / "p1").glob("page-text.*.json"))
    assert len(page_cache_files) >= 1

    tags = sr.find_tags(src_pdf, 0, ["101", "102", "D101"])
    assert "101" in tags["marks"] and len(tags["marks"]["101"]) >= 1
    assert "D101" in tags["marks"] and len(tags["marks"]["D101"]) >= 1

    words = sr.native_words(src_pdf, 0)
    assert any(w["text"] == "OFFICE" for w in words)
    assert "FIRST FLOOR PLAN" in sr.plain_text(src_pdf, 0) or "OFFICE" in sr.plain_text(src_pdf, 0)

    placed_doors = sr.placed(src_pdf, 0, "doors")
    assert placed_doors is not None
    assert len(placed_doors.get("doors") or []) >= 1

    # Canvas sheet-words HTTP endpoint succeeds from local index
    sw_res = client.get(f"/api/projects/{pid}/canvas/sheet-words", params={"sheet": "clinic-plans.pdf"})
    assert sw_res.status_code == 200
    assert any(w["str"] == "OFFICE" for w in sw_res.json()["words"])

    # Project Record coverage, search, and local refresh with canvas takeoff + human correction
    cov = client.get(f"/api/projects/{pid}/record").json()
    assert cov["state"] == "ready"
    assert cov["counts"].get("sheet", 0) >= 2
    assert cov["counts"].get("room", 0) >= 2

    rec_search = client.get(f"/api/projects/{pid}/record", params={"search": "101"}).json()
    assert rec_search["total"] >= 1
    first_eid = rec_search["results"][0]["id"]
    ent_res = client.get(f"/api/projects/{pid}/record/{first_eid}")
    assert ent_res.status_code == 200 and ent_res.json()["found"] is True

    # Add a canvas condition + shape and trigger refresh_record locally
    from conftest import put_ann

    ann_put = put_ann(
        client,
        {
            "sheets": [{"sheet_id": "clinic-plans.pdf", "units_per_px": 1.0 / 36.0}],
            "conditions": [{"id": "cond-cpt1", "label": "Carpet Tile CPT-1", "finish_tag": "CPT-1",
                            "trade": "flooring", "measure_kind": "area", "flooring_type": "carpet_tile"}],
            "shapes": [{"id": "shp-1", "sheet_id": "clinic-plans.pdf", "condition_id": "cond-cpt1",
                        "measure_role": "floor_area", "verts_norm": [[0.1, 0.2], [0.3, 0.2], [0.3, 0.4], [0.1, 0.4]],
                        "computed": {"area_sf": 640.0, "perimeter_lf": 104.0}}],
        },
        pid,
    )
    assert ann_put.status_code == 200, ann_put.text

    corr = project_record.correct(pid, first_eid, "note", "Verified on A-101 locally", "Pat Manager")
    assert corr["found"] is True

    refreshed = project_record.storage.build(project_dir)
    assert refreshed is not None and refreshed.get("state") == "ready"

    # Local cancel() and fetch_result() work without touching the network
    led = pic.ledger(project_dir)
    led["sets"][key] = {"state": "pending", "uid": local_plan_indexer.LOCAL_UID, "at": 1.0}
    pic._save_ledger(project_dir, led)
    assert pic.cancel(project_dir, files) == {"state": "stopped"}
    assert pic.clear_stopped(project_dir) is True
    fetched = pic.fetch_result(project_dir, local_plan_indexer.LOCAL_UID)
    assert fetched.get("pages", 0) >= 1 and fetched.get("graph") == 1


def test_local_csi_specification_book_indexing_sections_and_search(local_env):
    """Upload and index a CSI MasterFormat specification book locally, then browse sections and search clauses."""
    import local_plan_indexer
    from specifications import service as spec_service

    client = TestClient(main.app)
    pid = store.create_project("Local Clinic Specs", "", "", "")["id"]
    project_dir = store.PROJECTS_DIR / pid

    spec_pdf = _build_spec_book_pdf(local_env / "project-manual-specs.pdf")
    spec_sha = hashlib.sha256(spec_pdf.read_bytes()).hexdigest()

    with open(spec_pdf, "rb") as fh:
        up = client.post(
            f"/api/projects/{pid}/upload",
            data={"document_role": "specification"},
            files={"files": ("project-manual-specs.pdf", fh, "application/pdf")},
        )
    assert up.status_code == 200, up.text

    # Run spec indexing synchronously via specifications.service.index -> plan_indexer_client.index_specs
    idx_out = spec_service.index(pid, spec_sha)
    assert "generation_id" in idx_out, idx_out
    assert idx_out["coverage"]["pages_total"] == 3
    assert idx_out["coverage"]["unread_or_partial_pages_total"] == 0

    led = pic.ledger(project_dir)
    assert led["files"][spec_sha]["specs_uid"] == local_plan_indexer.LOCAL_UID
    assert led["files"][spec_sha]["specs_published"] > 0

    # Inventory endpoint marks the spec book as indexed
    inv = client.get(f"/api/projects/{pid}/specifications")
    assert inv.status_code == 200, inv.text
    sources = inv.json()["sources"]
    spec_row = next(s for s in sources if s["source_sha256"] == spec_sha)
    assert spec_row["indexed"] is True
    assert spec_row["generation_id"] == idx_out["generation_id"]

    # Sections outline extracts CSI MasterFormat sections 09 65 00 and 08 71 00
    sec_res = client.get(f"/api/projects/{pid}/specifications/sections", params={"source_sha256": spec_sha})
    assert sec_res.status_code == 200, sec_res.text
    sections = sec_res.json()["sections"]
    by_num = {s["number"]: s for s in sections}
    assert "09 65 00" in by_num and "RESILIENT FLOORING" in by_num["09 65 00"]["title"]
    assert "08 71 00" in by_num and "DOOR HARDWARE" in by_num["08 71 00"]["title"]

    # Reading section transcript returns cited clauses with valid normalized bounding boxes
    read_sec = client.get(
        f"/api/projects/{pid}/specifications/section",
        params={"source_sha256": spec_sha, "section_id": by_num["09 65 00"]["section_id"]},
    )
    assert read_sec.status_code == 200, read_sec.text
    clauses = read_sec.json()["clauses"]
    assert any("20 mil wear layer" in c["text"] for c in clauses)
    assert all(
        0.0 <= coord <= 1.0
        for c in clauses
        for cit in c["citations"]
        for coord in cit["bbox_norm"]
    )

    # Full-text specification search finds ASTM standard and hardware sets
    hit_astm = client.get(
        f"/api/projects/{pid}/specifications/search",
        params={"source_sha256": spec_sha, "q": "ASTM F1700"},
    )
    assert hit_astm.status_code == 200, hit_astm.text
    results_astm = hit_astm.json()["evidence"]
    assert results_astm and "ASTM F1700" in str(results_astm)

    hit_hw = client.get(
        f"/api/projects/{pid}/specifications/search",
        params={"source_sha256": spec_sha, "q": "ANSI A156.2"},
    )
    assert hit_hw.status_code == 200, hit_hw.text
    assert hit_hw.json()["evidence"] and "A156.2" in str(hit_hw.json()["evidence"])
