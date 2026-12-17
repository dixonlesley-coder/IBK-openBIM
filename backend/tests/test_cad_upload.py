"""Native CAD (DXF/DWG) plan ingest: an uploaded DXF drawing becomes an editable native .cad scene bundle.

cad_scene.py (ezdxf) parses each paper-space layout (or detected Model-Space frame) into
<stem>.cad + <stem>.cad.sheets/sheet_NNN.cad.json.gz with zero PDF bytes created by default
(legacy PDF mode remains available behind OTP_CAD_MODE=pdf).

Pinned here:
- /upload stores a .dxf as <stem>.cad (kind plan, format cad, converted_from dxf, pages = layouts)
  whose scenes carry native CAD entities, live text, and layers, with zero .pdf bytes created;
- the same drawing uploaded twice is stored once (dedup on the ORIGINAL bytes);
- a revision upload with the same filename links revision lineage and rewrites the bundle cleanly;
- a DXF inside a planset .zip is parsed as .cad too;
- a .dwg (when off/invalid), and a .dxf that can't be read, are NAMED in `skipped` with a reason;
- oversize / nested-block-bomb drawings are refused cleanly, and child processes get a memory limit;
- slow CAD conversions never block the FastAPI event loop.
"""
import io
import json
import zipfile
from pathlib import Path

import ezdxf
import pdf_fixtures as fitz
import pytest
from fastapi.testclient import TestClient

import cad_scene
import main
import store

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    (tmp_path / "proj1").mkdir()
    (tmp_path / "proj1" / "project.json").write_text(json.dumps({"id": "proj1", "name": "P", "source_files": []}))
    return TestClient(main.app)


def _upload(client, *files):
    return client.post("/api/projects/proj1/upload", files=[("files", f) for f in files])


def _dxf(name="cad_sheet.dxf"):
    return (FIX / name).read_bytes()


def test_a_dxf_becomes_a_native_cad_scene_bundle_with_zero_pdf(client, tmp_path):
    r = _upload(client, ("M-601.dxf", _dxf(), "application/dxf"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] == 1 and "skipped" not in body
    entry = body["source_files"][0]
    assert entry["name"] == "M-601.cad"
    assert entry["kind"] == "plan"
    assert entry["format"] == "cad"
    assert entry["converted_from"] == "dxf"
    assert entry["pages"] == 1
    assert entry["cad"]["layouts"] == ["M-601"]
    assert entry["cad"]["text_lines"] >= 7
    assert entry["cad"]["entity_count"] > 0

    src_dir = tmp_path / "proj1" / "source"
    assert not list(src_dir.glob("*.pdf"))
    assert (src_dir / "M-601.cad").is_file()
    assert (src_dir / "M-601.cad.sheets" / "sheet_001.cad.json.gz").is_file()
    assert (src_dir / "M-601.cad_meta.json").is_file()
    assert (src_dir / entry["original"]["path"]).read_bytes() == _dxf()

    scene = cad_scene.load_cad_scene(src_dir, "M-601.cad")
    assert scene["schema"] == "ibk-cad-scene/1"
    import sheet_image
    _w, cad_lines, _b, _W, _H = sheet_image.cad_scene_words_and_lines(scene)
    texts = " ".join(ln["text"] for ln in cad_lines)
    assert "CONTROL DIAGRAMS" in texts and "VAV-3" in texts
    assert any(e.get("type") in ("LINE", "LWPOLYLINE") for e in scene["entities"])


def test_the_same_drawing_twice_is_stored_once(client):
    _upload(client, ("a.dxf", _dxf(), "application/dxf"))
    r = _upload(client, ("a-again.dxf", _dxf(), "application/dxf"))
    assert r.json()["added"] == 0 and len(r.json()["source_files"]) == 1


def test_cad_layers_are_preserved_in_native_scene(client, tmp_path):
    r = _upload(client, ("layers.dxf", _dxf("cad_layers.dxf"), "application/dxf"))
    assert r.status_code == 200 and r.json()["added"] == 1
    src_dir = tmp_path / "proj1" / "source"
    assert not list(src_dir.glob("*.pdf"))
    scene = cad_scene.load_cad_scene(src_dir, "layers.cad")
    assert len(scene["layers"]) >= 2
    assert any(l.get("is_base") for l in scene["layers"])


def test_a_dxf_inside_a_planset_zip_is_parsed(client, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("set/M-601.dxf", _dxf())
    r = _upload(client, ("set.zip", buf.getvalue(), "application/zip"))
    assert r.status_code == 200
    body = r.json()
    assert body["added"] == 1
    assert body["source_files"][0]["format"] == "cad"
    assert body["source_files"][0]["converted_from"] == "dxf"
    assert not list((tmp_path / "proj1" / "source").glob("*.pdf"))


def test_revision_upload_links_lineage_and_rewrites_cad_bundle(client, tmp_path):
    r1 = _upload(client, ("M-601.dxf", _dxf(), "application/dxf"))
    assert r1.status_code == 200 and r1.json()["added"] == 1

    # Modified DXF with the same filename triggers revision de-collision -> M-601-2.cad
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    msp.add_line((0, 0), (5000, 0))
    msp.add_text("REV 2 PLAN", dxfattribs={"height": 200}).set_placement((200, 200))
    buf = io.StringIO()
    doc.write(buf)
    rev2_bytes = buf.getvalue().encode()

    r2 = _upload(client, ("M-601.dxf", rev2_bytes, "application/dxf"))
    assert r2.status_code == 200, r2.text
    files = r2.json()["source_files"]
    assert len(files) == 2
    assert files[0]["name"] == "M-601.cad" and files[0]["superseded_by"] == "M-601-2.cad"
    assert files[1]["name"] == "M-601-2.cad" and files[1]["revises"] == "M-601.cad"

    src_dir = tmp_path / "proj1" / "source"
    sc2 = cad_scene.load_cad_scene(src_dir, "M-601-2.cad")
    assert sc2["sheet_id"] == "M-601-2.cad"
    assert any("REV 2 PLAN" in str(e.get("text") or "") for e in sc2["entities"])


def test_legacy_pdf_mode_fallback_with_env(client, tmp_path, monkeypatch):
    monkeypatch.setenv("OTP_CAD_MODE", "pdf")
    r = _upload(client, ("M-601.dxf", _dxf(), "application/dxf"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["added"] == 1
    entry = body["source_files"][0]
    assert entry["name"] == "M-601.pdf" and entry["converted_from"] == "dxf"
    doc = fitz.open(tmp_path / "proj1" / "source" / "M-601.pdf")
    assert "CONTROL DIAGRAMS" in doc[0].get_text()


def test_dwg_and_unreadable_dxf_are_named_not_dropped(client, tmp_path):
    r = _upload(
        client,
        ("A-101.dwg", b"AC1032\x00not really a dwg", "application/acad"),
        ("broken.dxf", b"this is not a drawing", "application/dxf"),
    )
    body = r.json()
    assert body["added"] == 0 and body["source_files"] == []
    by = {k["name"]: k["reason"] for k in body["skipped"]}
    assert "export it from AutoCAD as DXF" in by["A-101.dwg"]
    assert by["broken.dxf"]
    src_dir = tmp_path / "proj1" / "source"
    assert not any(src_dir.glob("*.pdf"))
    assert not any(src_dir.glob("*.cad"))


# ── hostile / slow drawings: the server stays up, the drawing is refused ──────


def _nested_dxf(depth=6, fan=10) -> bytes:
    """A few KB of DXF whose blocks each insert the previous block `fan` times: fan**depth lines."""
    doc = ezdxf.new("R2010")
    blk = doc.blocks.new("B0")
    blk.add_line((0, 0), (1, 0))
    for i in range(1, depth + 1):
        blk = doc.blocks.new(f"B{i}")
        for k in range(fan):
            blk.add_blockref(f"B{i - 1}", (k * 2.0, 0))
    doc.modelspace().add_blockref(f"B{depth}", (0, 0))
    out = io.StringIO()
    doc.write(out)
    return out.getvalue().encode()


def test_oversize_dxf_is_refused_before_a_child_is_started(client, monkeypatch):
    monkeypatch.setattr(main, "_CAD_MAX_BYTES", 1000)
    monkeypatch.setattr(main.subprocess, "run", lambda *a, **k: pytest.fail("child started for an oversize drawing"))
    r = _upload(client, ("big.dxf", _dxf(), "application/dxf"))
    body = r.json()
    assert body["added"] == 0 and body["source_files"] == []
    assert "too large" in body["skipped"][0]["reason"] and body["skipped"][0]["name"] == "big.dxf"


def test_a_nested_block_bomb_stops_at_the_path_cap(client, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "_CAD_MAX_PATHS", 5000)
    data = _nested_dxf(depth=6)
    assert len(data) < 100_000                                   # tiny file, a million lines when exploded
    r = _upload(client, ("bomb.dxf", data, "application/dxf"))
    body = r.json()
    assert body["added"] == 0 and body["source_files"] == []
    assert body["skipped"][0]["name"] == "bomb.dxf" and "too complex" in body["skipped"][0]["reason"]
    src_dir = tmp_path / "proj1" / "source"
    assert not any(src_dir.glob("*.pdf"))
    assert not any(src_dir.glob("*.cad"))


def test_the_child_gets_a_memory_limit(client, monkeypatch):
    seen = {}
    real = main.subprocess.run

    def spy(*a, **k):
        # only the drawing child: other subprocesses (the plan-index pass) run after an upload too
        if a and any(str(x).endswith("cad_scene.py") for x in a[0]):
            seen["pre"] = k.get("preexec_fn")
        return real(*a, **k)

    monkeypatch.setattr(main.subprocess, "run", spy)
    assert _upload(client, ("M-601.dxf", _dxf(), "application/dxf")).json()["added"] == 1
    assert seen["pre"] is main._cad_child_limits
    import resource

    calls = []
    monkeypatch.setattr(resource, "setrlimit", lambda *a: calls.append(a))
    monkeypatch.setattr(main, "_CAD_MEM_BYTES", 123 * 1024 * 1024)
    main._cad_child_limits()
    assert calls == [(resource.RLIMIT_AS, (123 * 1024 * 1024,) * 2)]
    monkeypatch.setattr(resource, "setrlimit", lambda *a: (_ for _ in ()).throw(ValueError("not enforceable")))
    main._cad_child_limits()                                      # macOS: ignored, dev still works


@pytest.mark.parametrize("via", ["upload", "zip", "chunk"])
def test_a_slow_conversion_does_not_block_other_requests(tmp_path, monkeypatch, via):
    import asyncio
    import threading
    import time

    import httpx
    import users

    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    (tmp_path / "proj1").mkdir()
    (tmp_path / "proj1" / "project.json").write_text(json.dumps({"id": "proj1", "name": "P", "source_files": []}))
    started, release = threading.Event(), threading.Event()
    real = main._cad_to_scene

    def slow(data, **kwargs):
        started.set()
        assert release.wait(timeout=10), "the event loop never got a request through"
        return real(data, **kwargs)

    monkeypatch.setattr(main, "_cad_to_scene", slow)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("set/M-601.dxf", _dxf())

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as c:
            c.cookies.set("spline_session", users.make_token("Pat Manager"))
            if via == "upload":
                req = c.post("/api/projects/proj1/upload", files=[("files", ("M-601.dxf", _dxf(), "application/dxf"))])
            elif via == "zip":
                req = c.post("/api/projects/proj1/upload", files=[("files", ("set.zip", buf.getvalue(), "application/zip"))])
            else:
                req = c.post(
                    "/api/projects/proj1/upload-chunk",
                    data={"upload_id": "u1", "name": "M-601.dxf", "index": "0", "total": "1"},
                    files={"chunk": ("c", _dxf(), "application/octet-stream")},
                )
            task = asyncio.create_task(req)
            try:
                assert await asyncio.to_thread(started.wait, 5)
                t0 = time.monotonic()
                health = await asyncio.wait_for(c.get("/api/health"), timeout=2)
                assert health.status_code == 200 and time.monotonic() - t0 < 2
                assert not task.done()
            finally:
                release.set()
                resp = await asyncio.wait_for(task, timeout=30)
            assert resp.status_code == 200 and resp.json()["added"] == 1, resp.text
            assert resp.json()["source_files"][0]["format"] == "cad"

    asyncio.run(exercise())
