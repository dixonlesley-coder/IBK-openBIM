"""Tests for index cache stability across app updates and cache carry-over on PDF page edits."""
from __future__ import annotations

import gzip
import json
from pathlib import Path
from types import SimpleNamespace

import page_tools_api
import plan_index
import store


def test_package_lock_fingerprint_ignores_app_version_bump_only(tmp_path: Path):
    lock_a = tmp_path / "lock_a.json"
    lock_b = tmp_path / "lock_b.json"
    lock_c = tmp_path / "lock_c.json"

    base = {
        "name": "opentakeoff-mcp",
        "version": "1.8.1",
        "lockfileVersion": 3,
        "packages": {
            "": {
                "name": "opentakeoff-mcp",
                "version": "1.8.1",
                "dependencies": {"@opendataloader/pdf": "2.5.24"},
            },
            "node_modules/@opendataloader/pdf": {"version": "2.5.24"},
        },
    }
    lock_a.write_text(json.dumps(base), encoding="utf-8")

    bumped = json.loads(json.dumps(base))
    bumped["version"] = "1.8.2"
    bumped["packages"][""]["version"] = "1.8.2"
    lock_b.write_text(json.dumps(bumped), encoding="utf-8")

    dep_changed = json.loads(json.dumps(base))
    dep_changed["packages"]["node_modules/@opendataloader/pdf"]["version"] = "2.6.0"
    lock_c.write_text(json.dumps(dep_changed), encoding="utf-8")

    assert plan_index._package_lock_fingerprint(lock_a) == plan_index._package_lock_fingerprint(lock_b)
    assert plan_index._package_lock_fingerprint(lock_a) != plan_index._package_lock_fingerprint(lock_c)


def test_reading_suffix_ignores_ink_template_directory_path_changes(tmp_path: Path, monkeypatch):
    from reading import settings as reading_settings

    dir1 = tmp_path / "layers" / "app_code" / "aaaa1111" / "backend" / "reading"
    dir2 = tmp_path / "layers" / "app_code" / "bbbb2222" / "backend" / "reading"
    dir1.mkdir(parents=True)
    dir2.mkdir(parents=True)
    (dir1 / "ink_glyphs.json").write_text('{"glyphs": [1, 2, 3]}', encoding="utf-8")
    (dir2 / "ink_glyphs.json").write_text('{"glyphs": [1, 2, 3]}', encoding="utf-8")

    orig = reading_settings.SETTINGS
    try:
        s1 = SimpleNamespace(
            modes={"vectorgrid": "on"},
            python=orig.python,
            ink_templates=str(dir1 / "ink_glyphs.json"),
        )
        s2 = SimpleNamespace(
            modes={"vectorgrid": "on"},
            python=orig.python,
            ink_templates=str(dir2 / "ink_glyphs.json"),
        )
        s3 = SimpleNamespace(
            modes={"vectorgrid": "on"},
            python=orig.python,
            ink_templates=str(dir2 / "ink_glyphs.json"),
        )

        monkeypatch.setattr(reading_settings, "SETTINGS", s1)
        plan_index._reading_suffix.cache_clear()
        h1 = plan_index._reading_suffix()

        monkeypatch.setattr(reading_settings, "SETTINGS", s2)
        plan_index._reading_suffix.cache_clear()
        h2 = plan_index._reading_suffix()

        assert h1 == h2

        # Changing actual ink_glyphs.json bytes must still invalidate the cache
        (dir2 / "ink_glyphs.json").write_text('{"glyphs": [1, 2, 3, 4]}', encoding="utf-8")
        monkeypatch.setattr(reading_settings, "SETTINGS", s3)
        plan_index._reading_suffix.cache_clear()
        h3 = plan_index._reading_suffix()
        assert h3 != h1
    finally:
        plan_index._reading_suffix.cache_clear()


def test_carry_over_index_caches_on_page_delete_and_rotate(tmp_path: Path, monkeypatch):
    projects_dir = tmp_path / "projects"
    pid = "proj_cache_test"
    pdir = projects_dir / pid
    (pdir / "source").mkdir(parents=True)
    (pdir / "index" / "plan_index_vision_cache").mkdir(parents=True)
    (pdir / "index" / "vision_scale_cache").mkdir(parents=True)
    (pdir / "index" / "pages").mkdir(parents=True)
    monkeypatch.setattr(store, "PROJECTS_DIR", projects_dir)

    old_name = "STR_SET.pdf"
    new_name = "STR_SET-2.pdf"
    old_sha = "a" * 64
    new_sha = "b" * 64

    # Seed AI Vision cache for pages 1, 2, 3
    vdir = pdir / "index" / "plan_index_vision_cache"
    for p, sno in [(1, "COVER"), (2, "STR-01-01"), (3, "STR-01-02")]:
        (vdir / f"{old_sha}_p{p}.v3.json").write_text(
            json.dumps({"version": 3, "sheet": f"{old_name}#{p}" if p > 1 else old_name, "sheet_no": sno}),
            encoding="utf-8",
        )

    # Seed vision_scale_cache for page 2
    vsdir = pdir / "index" / "vision_scale_cache"
    (vsdir / f"{old_sha}_p2.v1.json").write_text(
        json.dumps({"sheet": f"{old_name}#2", "label": "1:100"}),
        encoding="utf-8",
    )

    # Seed scale_reads.json (using real <sha>:<0-based-page> keys)
    (pdir / "index" / "scale_reads.json").write_text(
        json.dumps({
            "version": 1,
            "reads": {
                f"{old_sha}:0": {"label": "NTS"},
                f"{old_sha}:1": {"label": "1:100", "upp": 0.05},
                f"{old_sha}:2": {"label": "1:150", "upp": 0.075},
            },
        }),
        encoding="utf-8",
    )

    # Seed .cad_meta.json (3 sheets)
    (pdir / "source" / "STR_SET.cad_meta.json").write_text(
        json.dumps({
            "version": 1,
            "sheets": [
                {"layout": "COVER", "frame_index": 0},
                {"layout": "K.1", "frame_index": 1},
                {"layout": "K.2", "frame_index": 2},
            ],
        }),
        encoding="utf-8",
    )

    # Seed cached page words for old_sha
    old_pages_path = plan_index._pages_path(pdir, old_sha)
    old_pages_path.parent.mkdir(parents=True, exist_ok=True)
    old_pages_path.write_bytes(
        gzip.compress(
            json.dumps({
                "pages": [
                    {"page": 1, "sheet_no": "COVER", "items": []},
                    {"page": 2, "sheet_no": "STR-01-01", "items": ["K1"]},
                    {"page": 3, "sheet_no": "STR-01-02", "items": ["K2"]},
                ]
            }).encode("utf-8"),
            6,
        )
    )

    # Seed structural_rebar.json referencing old_name pages
    (pdir / "structural_rebar.json").write_text(
        json.dumps({
            "schema": "ibk.rebar_details.v1",
            "members": [
                {
                    "code": "K1",
                    "type": "column",
                    "source_sheet": f"{old_name}#2",
                    "plan_lengths_m": {f"{old_name}#2": 12.0, f"{old_name}#3": 8.0},
                    "floor_breakdown": [
                        {"sheet_id": f"{old_name}#2", "count": 3, "length_m": 12.0},
                        {"sheet_id": f"{old_name}#3", "count": 2, "length_m": 8.0},
                    ],
                }
            ],
        }),
        encoding="utf-8",
    )

    # Simulate deleting page 1 (old p2 -> new p1, old p3 -> new p2)
    km = {old_name: None, f"{old_name}#1": None, f"{old_name}#2": new_name, f"{old_name}#3": f"{new_name}#2"}
    stats = page_tools_api._carry_over_index_caches(
        pid,
        pdir,
        [(old_name, old_sha, {2: 1, 3: 2})],
        new_name,
        new_sha,
        2,
        km=km,
    )
    assert stats["vision"] == 2
    assert stats["vision_scale"] == 1
    assert stats["scale_reads"] == 2
    assert stats["cad_meta"] == 2
    assert stats["pages"] == 2
    assert stats["rebar_details"] == 1

    # Check structural_rebar.json remapped cleanly to new_name
    rd = json.loads((pdir / "structural_rebar.json").read_text(encoding="utf-8"))
    m0 = rd["members"][0]
    assert m0["source_sheet"] == new_name
    assert m0["plan_lengths_m"] == {new_name: 12.0, f"{new_name}#2": 8.0}
    assert [fb["sheet_id"] for fb in m0["floor_breakdown"]] == [new_name, f"{new_name}#2"]

    # Check AI Vision cache remapped properly
    v1 = json.loads((vdir / f"{new_sha}_p1.v3.json").read_text(encoding="utf-8"))
    v2 = json.loads((vdir / f"{new_sha}_p2.v3.json").read_text(encoding="utf-8"))
    assert v1["sheet_no"] == "STR-01-01" and v1["sheet"] == new_name
    assert v2["sheet_no"] == "STR-01-02" and v2["sheet"] == f"{new_name}#2"
    assert not (vdir / f"{new_sha}_p3.v3.json").exists()

    # Check vision_scale_cache
    vs1 = json.loads((vsdir / f"{new_sha}_p1.v1.json").read_text(encoding="utf-8"))
    assert vs1["label"] == "1:100" and vs1["sheet"] == new_name

    # Check scale_reads.json preserved old keys AND added new <sha>:<p0> keys
    sr = json.loads((pdir / "index" / "scale_reads.json").read_text(encoding="utf-8"))
    assert sr["reads"][f"{old_sha}:1"]["label"] == "1:100"
    assert sr["reads"][f"{new_sha}:0"]["label"] == "1:100"
    assert sr["reads"][f"{new_sha}:1"]["label"] == "1:150"

    # Check .cad_meta.json remapped sheets & frame_index
    cm = json.loads((pdir / "source" / "STR_SET-2.cad_meta.json").read_text(encoding="utf-8"))
    assert [s["layout"] for s in cm["sheets"]] == ["K.1", "K.2"]
    assert [s["frame_index"] for s in cm["sheets"]] == [0, 1]

    # Check gzipped pages cache remapped page numbers
    new_pages = plan_index._pages_for(pdir, new_sha)
    assert new_pages is not None and len(new_pages) == 2
    assert [(p["page"], p["sheet_no"]) for p in new_pages] == [(1, "STR-01-01"), (2, "STR-01-02")]

    # Simulate rotating page 2 of STR_SET.pdf (p2 rotated -> skipped for vision & pages; p1 & p3 kept for vision)
    rot_sha = "c" * 64
    rot_stats = page_tools_api._carry_over_index_caches(
        pid,
        pdir,
        [(old_name, old_sha, {1: 1, 2: 2, 3: 3})],
        "STR_SET-3.pdf",
        rot_sha,
        3,
        rotated_sources={(old_name, 2)},
    )
    assert rot_stats["vision"] == 2
    assert rot_stats["pages"] == 0
    assert (vdir / f"{rot_sha}_p1.v3.json").is_file()
    assert not (vdir / f"{rot_sha}_p2.v3.json").exists()
    assert (vdir / f"{rot_sha}_p3.v3.json").is_file()
