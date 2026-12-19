"""Focused unit tests for bim_levels level consolidation, sheet mapping, and 25.4x scale guard."""
from __future__ import annotations

import logging
import math
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import bim_levels  # noqa: E402
from export_units import M_PER_FT  # noqa: E402


# ── 1. Level deduplication & noisy spot-elevation consolidation ──────────────

def test_merge_duplicate_ffl_sfl_at_same_elevation():
    levels: list[dict] = []
    bim_levels._merge_level_candidate(
        levels,
        name="SFL (Grid A-B / 3-4, B-C / 1-2)",
        elevation_m=-3.65,
        ceiling_height_m=None,
        source="section_marker",
    )
    bim_levels._merge_level_candidate(
        levels,
        name="FFL (Grid A-B / 3-4, B-C / 1-2)",
        elevation_m=-3.65,
        ceiling_height_m=None,
        source="section_marker",
    )
    bim_levels._merge_level_candidate(
        levels,
        name="FFL (Grid D-E / 2-3)",
        elevation_m=-2.79,
        ceiling_height_m=None,
        source="section_marker",
    )
    bim_levels._merge_level_candidate(
        levels,
        name="SFL (Grid D-E / 2-3)",
        elevation_m=-2.79,
        ceiling_height_m=None,
        source="section_marker",
    )

    assert len(levels) == 2
    by_elev = {lv["elevation_m"]: lv["name"] for lv in levels}
    assert by_elev[-3.65] == "FFL (Grid A-B / 3-4, B-C / 1-2)"
    assert by_elev[-2.79] == "FFL (Grid D-E / 2-3)"


def test_merge_prefers_canonical_name_over_ffl_sfl():
    levels: list[dict] = []
    bim_levels._merge_level_candidate(
        levels,
        name="FFL (Grid A-D / 1-4)",
        elevation_m=0.0,
        ceiling_height_m=None,
        source="section_marker",
    )
    bim_levels._merge_level_candidate(
        levels,
        name="Ground Floor",
        elevation_m=-0.05,
        ceiling_height_m=None,
        source="plan_elevation",
    )
    assert len(levels) == 1
    assert levels[0]["name"] == "Ground Floor"
    assert levels[0]["elevation_m"] == 0.0


def test_finalize_filters_noisy_spot_elevations_and_preserves_real_storeys():
    candidates: list[dict] = []
    real_storeys = [
        ("FFL (Grid A-B / 3-4, B-C / 1-2)", -3.65),
        ("SFL (Grid A-B / 3-4, B-C / 1-2)", -3.65),
        ("FFL (Grid D-E / 2-3)", -2.79),
        ("SFL (Grid D-E / 2-3)", -2.79),
        ("Ground Floor", 0.0),
        ("Level 2", 5.21),
        ("Mezzanine", 9.21),
        ("MEP Floor", 13.21),
        ("Roof", 16.36),
    ]
    for name, elev in real_storeys:
        candidates.append({
            "name": name,
            "elevation_m": elev,
            "ceiling_height_m": None,
            "height_m": None,
            "source": "section_marker",
            "_prio": 1,
            "manual_edit": False,
        })

    # Inject noisy unnamed spot elevations and 1.0 m integer datum ticks
    for noisy_elev in (-5.05, -4.19, -4.0, -3.6, -3.31, -3.0, -2.0, -1.0, -0.75, 1.0, 1.21, 2.0, 3.0, 4.0, 5.0, 6.0):
        candidates.append({
            "name": "",
            "elevation_m": noisy_elev,
            "ceiling_height_m": None,
            "height_m": None,
            "source": "section_marker",
            "_prio": 1,
            "manual_edit": False,
        })

    levels, ground_idx = bim_levels._finalize_levels(candidates, {}, None)
    elevs = [lv["elevation_m"] for lv in levels]
    assert elevs == [-3.65, -2.79, 0.0, 5.21, 9.21, 13.21, 16.36]
    assert levels[ground_idx]["name"] == "Ground Floor"
    assert levels[ground_idx]["elevation_m"] == 0.0
    assert levels[ground_idx]["height_m"] == pytest.approx(5.21, abs=1e-4)
    assert levels[3]["height_m"] == pytest.approx(4.0, abs=1e-4)
    assert levels[4]["height_m"] == pytest.approx(4.0, abs=1e-4)
    assert levels[5]["height_m"] == pytest.approx(3.15, abs=1e-4)


def test_finalize_unnamed_only_filters_sub_2m_spot_elevations():
    candidates = [
        {"name": "", "elevation_m": elev, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False}
        for elev in (0.0, 0.75, 1.2, 3.5, 4.2, 7.0)
    ]
    levels, ground_idx = bim_levels._finalize_levels(candidates, {}, None)
    assert [lv["elevation_m"] for lv in levels] == [0.0, 3.5, 7.0]
    assert ground_idx == 0
    assert all(lv["height_m"] >= 2.0 for lv in levels)


def test_extract_level_markers_skips_non_storey_lines():
    lines = [
        "BORDES TANGGA EL. +1.75",
        "PARAPET EL. +17.20",
        "LANTAI 1 ±0.00",
        "LANTAI 2 EL. +4.00",
        "LANDING +2.00",
    ]
    markers = bim_levels._extract_level_markers_from_lines(lines)
    elevs = sorted(m["elevation_m"] for m in markers)
    assert elevs == [0.0, 4.0]


# ── 2. Plan sheet mapping to levels ──────────────────────────────────────────

def test_map_sheets_to_levels_uses_title_vision_elevation_and_aliases():
    levels = [
        {"index": 0, "name": "Lower Ground", "elevation_m": -3.65, "height_m": 3.65},
        {"index": 1, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 5.21},
        {"index": 2, "name": "Level 2", "elevation_m": 5.21, "height_m": 4.0},
        {"index": 3, "name": "Mezzanine", "elevation_m": 9.21, "height_m": 4.0},
        {"index": 4, "name": "MEP Floor", "elevation_m": 13.21, "height_m": 3.15},
        {"index": 5, "name": "Top Roof", "elevation_m": 16.36, "height_m": 3.15},
    ]
    sheets = [
        {"sheet_id": "s.pdf#9", "sheet_kind": "plan", "title": "DENAH PONDASI & TIE BEAM", "vision": {}},
        {"sheet_id": "s.pdf#10", "sheet_kind": "plan", "title": "DENAH LANTAI DASAR", "vision": {}},
        {"sheet_id": "s.pdf#11", "sheet_kind": "plan", "title": "STRUCTURAL PLAN", "vision": {"floor_name": "Level 2"}},
        {"sheet_id": "s.pdf#12", "sheet_kind": "plan", "title": "FRAMING PLAN", "vision": {"elevation_m": "+9.21 m"}},
        {"sheet_id": "s.pdf#13", "sheet_kind": "plan", "title": "BALOK EL. +13.21", "vision": {}},
        {"sheet_id": "s.pdf#14", "sheet_kind": "plan", "title": "DENAH ATAP", "vision": {}},
    ]

    # Legacy uniform all-"Ground Floor" annotations should NOT block re-mapping
    fake_ann = {
        "sheet_levels": {sh["sheet_id"]: "Ground Floor" for sh in sheets},
    }
    with patch("main._read_annotations", return_value=fake_ann):
        sf, sl = bim_levels._map_sheets_to_levels("proj", sheets, levels, ground_index=1, force=False)

    assert sf == {
        "s.pdf#9": 0,
        "s.pdf#10": 1,
        "s.pdf#11": 2,
        "s.pdf#12": 3,
        "s.pdf#13": 4,
        "s.pdf#14": 5,
    }
    assert sl["s.pdf#11"] == "Level 2"
    assert sl["s.pdf#12"] == "Mezzanine"
    assert sl["s.pdf#13"] == "MEP Floor"
    assert sl["s.pdf#14"] == "Top Roof"


def test_map_sheets_preserves_manual_override_when_not_forced():
    levels = [
        {"index": 0, "name": "Ground Floor", "elevation_m": 0.0, "height_m": 4.0},
        {"index": 1, "name": "Level 2", "elevation_m": 4.0, "height_m": 4.0},
        {"index": 2, "name": "Roof", "elevation_m": 8.0, "height_m": 4.0},
    ]
    sheets = [
        {"sheet_id": "s.pdf#1", "sheet_kind": "plan", "title": "DENAH LANTAI 2", "vision": {}},
        {"sheet_id": "s.pdf#2", "sheet_kind": "plan", "title": "DENAH LANTAI 2", "vision": {}},
    ]
    fake_ann = {
        "sheet_levels": {"s.pdf#1": "Roof", "s.pdf#2": "Ground Floor"},
        "_bim_auto_sheet_levels": {"s.pdf#2": "Ground Floor"},
    }
    with patch("main._read_annotations", return_value=fake_ann):
        sf, sl = bim_levels._map_sheets_to_levels("proj", sheets, levels, ground_index=0, force=False)

    assert sf["s.pdf#1"] == 2
    assert sl["s.pdf#1"] == "Roof"
    assert sf["s.pdf#2"] == 1
    assert sl["s.pdf#2"] == "Level 2"


# ── 3. Defensive 25.4x meters_per_px sanity guard ────────────────────────────

@pytest.mark.parametrize("scale_n,bad_mpp", [
    (150, 0.67204167),
    (100, 0.44802778),
    (50, 0.22401389),
    (500, 2.24013889),
])
def test_resolve_sheet_scale_corrects_25_4x_mep_calibration(scale_n, bad_mpp, caplog):
    sh = {
        "sheet_id": f"str.pdf#{scale_n}",
        "scale_label": f"1:{scale_n}",
        "pdf_path": None,
        "page": 1,
    }
    expected_mpp = scale_n * 0.0254 / 144.0
    with caplog.at_level(logging.WARNING, logger="spline.bim_levels"):
        mpp, _w, _h = bim_levels._resolve_sheet_scale_and_size("proj", sh, {sh["sheet_id"]: bad_mpp})

    assert math.isclose(mpp, expected_mpp, rel_tol=1e-6)
    assert "25.4x meters_per_px anomaly" in caplog.text


def test_resolve_sheet_scale_corrects_25_4x_ann_units_per_px(caplog):
    scale_n = 150
    expected_mpp = scale_n * 0.0254 / 144.0
    bad_upp = (25.4 * expected_mpp) / M_PER_FT
    sh = {
        "sheet_id": "str.pdf#10",
        "scale": {"label": "SCALE 1:150"},
        "ann_units_per_px": bad_upp,
        "pdf_path": None,
        "page": 1,
    }
    with caplog.at_level(logging.WARNING, logger="spline.bim_levels"):
        mpp, _w, _h = bim_levels._resolve_sheet_scale_and_size("proj", sh, {})

    assert math.isclose(mpp, expected_mpp, rel_tol=1e-6)
    assert "25.4x meters_per_px anomaly" in caplog.text


def test_resolve_sheet_scale_does_not_alter_normal_calibrated_scale():
    scale_n = 150
    normal_mpp = 0.0271  # slightly off printed scale due to real-world calibration, nowhere near 25.4x
    sh = {
        "sheet_id": "str.pdf#11",
        "scale_label": f"1:{scale_n}",
        "pdf_path": None,
        "page": 1,
    }
    mpp, _w, _h = bim_levels._resolve_sheet_scale_and_size("proj", sh, {sh["sheet_id"]: normal_mpp})
    assert math.isclose(mpp, normal_mpp, rel_tol=1e-9)


# ── 4. Erlass Bhexman regressions: auxiliary sheets, collapse, dedupe, map ───

def test_auxiliary_building_sheet_regex_matches_expected_sheets():
    aux_titles = [
        "SITE PLAN (1:500)",
        "DENAH SITUASI",
        "POS SATPAM",
        "GUARD HOUSE",
        "SECURITY POST",
        "RUANG UTILITAS POTONGAN BANGUNAN",
        "UTILITY ROOM SECTION",
        "UTILITY BUILDING",
        "UTILITY SHED",
        "DENAH PAGAR",
        "PERIMETER FENCE",
        "DENAH TANGGA LT. 1-2",
        "DETAIL TANGGA",
        "TITIK PANCANG",
        "PILING PLAN",
        "RANGKA ATAP",
    ]
    for title in aux_titles:
        assert bim_levels._is_auxiliary_sheet({"title": title}), f"expected auxiliary: {title}"

    main_titles = [
        "DENAH LT. UG",
        "DENAH LT. 1",
        "DENAH LT. 2",
        "DENAH LT. MEZZANINE",
        "DENAH LT. MEP",
        "DENAH LT. ATAP",
        "DENAH PILE CAP",
        "DENAH TIE BEAM",
        "DENAH KOLOM PEDESTAL",
        "POTONGAN A-A BANGUNAN UTAMA",
    ]
    for title in main_titles:
        assert not bim_levels._is_auxiliary_sheet({"title": title}), f"unexpected auxiliary: {title}"


def test_extract_project_levels_skips_auxiliary_sections_and_outputs_6_clean_storeys():
    sheets = [
        {
            "sheet_id": "site.pdf#1",
            "file": "site.pdf",
            "page": 1,
            "sheet_kind": "plan",
            "title": "SITE PLAN (1:500)",
            "vision": {"floor_name": "Ground Floor", "elevation_m": 0.0},
            "cad_meta": None,
        },
        {
            "sheet_id": "sec_util.pdf#1",
            "file": "sec_util.pdf",
            "page": 1,
            "sheet_kind": "section",
            "title": "RUANG UTILITAS POTONGAN BANGUNAN",
            "vision": {
                "level_markers": [
                    {"label": "Ground Floor", "elevation_m": 0.0},
                    {"label": "Roof", "elevation_m": 2.5},
                ]
            },
            "cad_meta": None,
        },
        {
            "sheet_id": "pos.pdf#1",
            "file": "pos.pdf",
            "page": 1,
            "sheet_kind": "plan",
            "title": "POS SATPAM",
            "vision": {"floor_name": "Roof", "elevation_m": 3.0},
            "cad_meta": None,
        },
        {
            "sheet_id": "sec_main.pdf#1",
            "file": "sec_main.pdf",
            "page": 1,
            "sheet_kind": "section",
            "title": "POTONGAN A-A BANGUNAN UTAMA",
            "vision": {
                "level_markers": [
                    {"label": "Upper Ground", "elevation_m": -3.65},
                    {"label": "FFL (Grid D-E / 2-3)", "elevation_m": -2.79},
                    {"label": "Level 1", "elevation_m": 0.0},
                    {"label": "Level 2", "elevation_m": 5.21},
                    {"label": "Mezzanine", "elevation_m": 9.21},
                    {"label": "MEP Floor", "elevation_m": 13.21},
                    {"label": "Roof", "elevation_m": 16.36},
                ]
            },
            "cad_meta": None,
        },
        {"sheet_id": "str.pdf#1", "file": "str.pdf", "page": 1, "sheet_kind": "plan", "title": "DENAH LT. UG", "vision": {}, "cad_meta": None},
        {"sheet_id": "str.pdf#2", "file": "str.pdf", "page": 2, "sheet_kind": "plan", "title": "DENAH LT. 1", "vision": {}, "cad_meta": None},
        {"sheet_id": "str.pdf#3", "file": "str.pdf", "page": 3, "sheet_kind": "plan", "title": "DENAH LT. 2", "vision": {}, "cad_meta": None},
        {"sheet_id": "str.pdf#4", "file": "str.pdf", "page": 4, "sheet_kind": "plan", "title": "DENAH LT. MEZZANINE", "vision": {}, "cad_meta": None},
        {"sheet_id": "str.pdf#5", "file": "str.pdf", "page": 5, "sheet_kind": "plan", "title": "DENAH LT. MEP", "vision": {}, "cad_meta": None},
        {"sheet_id": "str.pdf#6", "file": "str.pdf", "page": 6, "sheet_kind": "plan", "title": "DENAH LT. ATAP", "vision": {}, "cad_meta": None},
    ]

    saved_bim_holder: dict = {}

    def _fake_write_bim(_pid: str, bim: dict) -> dict:
        saved_bim_holder.clear()
        saved_bim_holder.update(bim)
        saved_bim_holder["rev"] = 1
        return saved_bim_holder

    with (
        patch.object(bim_levels, "_collect_project_sheets", return_value=sheets),
        patch.object(bim_levels, "_read_bim_unlocked", return_value=bim_levels._empty_bim("erlass")),
        patch.object(bim_levels, "_write_bim_locked", side_effect=_fake_write_bim),
        patch.object(bim_levels, "_extract_rebar_level_hints", return_value=({}, None)),
        patch.object(bim_levels, "_sync_mep_model_levels", return_value=False),
        patch.object(bim_levels, "_sync_annotations_sheet_levels", return_value={}),
        patch.object(bim_levels, "_sync_rebar_column_heights", return_value=0),
        patch.object(bim_levels, "project_write_lock"),
        patch("main._read_annotations", return_value={}),
    ):
        res = bim_levels.extract_project_levels("erlass", force=True)

    levels = res["levels"]
    assert [(lv["name"], lv["elevation_m"]) for lv in levels] == [
        ("Upper Ground", -3.65),
        ("Level 1", 0.0),
        ("Level 2", 5.21),
        ("Mezzanine", 9.21),
        ("MEP Floor", 13.21),
        ("Roof", 16.36),
    ]
    assert res["ground_index"] == 1
    assert res["sheet_floors"]["str.pdf#1"] == 0
    assert res["sheet_floors"]["str.pdf#2"] == 1
    assert res["sheet_floors"]["str.pdf#3"] == 2
    assert res["sheet_floors"]["str.pdf#4"] == 3
    assert res["sheet_floors"]["str.pdf#5"] == 4
    assert res["sheet_floors"]["str.pdf#6"] == 5


def test_finalize_collapses_grid_datum_near_canonical_and_renames_duplicate_top_level():
    candidates = [
        {"name": "Upper Ground", "elevation_m": -3.65, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
        {"name": "FFL (Grid D-E / 2-3)", "elevation_m": -2.79, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
        {"name": "Level 1", "elevation_m": 0.0, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
        {"name": "Level 2", "elevation_m": 5.21, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
        {"name": "Mezzanine", "elevation_m": 9.21, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
        {"name": "MEP Floor", "elevation_m": 13.21, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
        {"name": "", "elevation_m": 16.36, "ceiling_height_m": None, "height_m": None, "source": "section_marker", "_prio": 1, "manual_edit": False},
    ]
    levels, ground_idx = bim_levels._finalize_levels(candidates, {}, None, has_roof_sheet=True)
    # Without explicit name at 16.36 it must not duplicate "Level 2"
    names = [lv["name"] for lv in levels]
    assert len(levels) == 6
    assert "FFL (Grid D-E / 2-3)" not in names
    assert names.count("Level 2") == 1
    assert ground_idx == 1
    assert [lv["elevation_m"] for lv in levels] == [-3.65, 0.0, 5.21, 9.21, 13.21, 16.36]


def test_map_sheets_to_levels_maps_foundations_to_upper_ground_and_all_storeys_cleanly():
    levels = [
        {"index": 0, "name": "Upper Ground", "elevation_m": -3.65, "height_m": 3.65},
        {"index": 1, "name": "Level 1", "elevation_m": 0.0, "height_m": 5.21},
        {"index": 2, "name": "Level 2", "elevation_m": 5.21, "height_m": 4.0},
        {"index": 3, "name": "Mezzanine", "elevation_m": 9.21, "height_m": 4.0},
        {"index": 4, "name": "MEP Floor", "elevation_m": 13.21, "height_m": 3.15},
        {"index": 5, "name": "Roof", "elevation_m": 16.36, "height_m": 3.15},
    ]
    sheets = [
        {"sheet_id": "f1.pdf", "sheet_kind": "plan", "title": "DENAH PILE CAP", "vision": {}},
        {"sheet_id": "f2.pdf", "sheet_kind": "plan", "title": "DENAH TIE BEAM", "vision": {}},
        {"sheet_id": "f3.pdf", "sheet_kind": "plan", "title": "DENAH KOLOM PEDESTAL", "vision": {}},
        {"sheet_id": "p0.pdf", "sheet_kind": "plan", "title": "LT. UG", "vision": {}},
        {"sheet_id": "p1.pdf", "sheet_kind": "plan", "title": "LT. 1", "vision": {}},
        {"sheet_id": "p2.pdf", "sheet_kind": "plan", "title": "LT. 2", "vision": {}},
        {"sheet_id": "p3.pdf", "sheet_kind": "plan", "title": "LT. MEZZANINE", "vision": {}},
        {"sheet_id": "p4.pdf", "sheet_kind": "plan", "title": "LT. MEP", "vision": {}},
        {"sheet_id": "p5.pdf", "sheet_kind": "plan", "title": "LT. ATAP", "vision": {}},
    ]
    with patch("main._read_annotations", return_value={}):
        sf, sl = bim_levels._map_sheets_to_levels("erlass", sheets, levels, ground_index=1, force=True)

    assert sf == {
        "f1.pdf": 0,
        "f2.pdf": 0,
        "f3.pdf": 0,
        "p0.pdf": 0,
        "p1.pdf": 1,
        "p2.pdf": 2,
        "p3.pdf": 3,
        "p4.pdf": 4,
        "p5.pdf": 5,
    }
    assert sl["f1.pdf"] == "Upper Ground"
    assert sl["f2.pdf"] == "Upper Ground"
    assert sl["f3.pdf"] == "Upper Ground"
    assert sl["p0.pdf"] == "Upper Ground"
    assert sl["p1.pdf"] == "Level 1"
    assert sl["p2.pdf"] == "Level 2"
    assert sl["p3.pdf"] == "Mezzanine"
    assert sl["p4.pdf"] == "MEP Floor"
    assert sl["p5.pdf"] == "Roof"


def test_align_project_sheets_excludes_auxiliary_sheets():
    sheets = [
        {"sheet_id": "site.pdf", "file": "site.pdf", "page": 1, "sheet_kind": "plan", "title": "SITE PLAN (1:500)", "pdf_path": Path("site.pdf"), "vision": {}, "cad_meta": None},
        {"sheet_id": "pos.pdf", "file": "pos.pdf", "page": 1, "sheet_kind": "plan", "title": "POS SATPAM", "pdf_path": Path("pos.pdf"), "vision": {}, "cad_meta": None},
        {"sheet_id": "p1.pdf", "file": "p1.pdf", "page": 1, "sheet_kind": "plan", "title": "DENAH LT. 1", "pdf_path": Path("p1.pdf"), "vision": {}, "cad_meta": None},
    ]
    fake_bim = bim_levels._empty_bim("erlass")
    fake_bim["levels"] = [{"index": 0, "name": "Level 1", "elevation_m": 0.0, "height_m": 3.5}]

    with (
        patch.object(bim_levels, "_collect_project_sheets", return_value=sheets),
        patch.object(bim_levels, "_read_bim_unlocked", return_value=fake_bim),
        patch.object(bim_levels, "_write_bim_locked", side_effect=lambda _pid, b: {**b, "rev": 2}),
        patch.object(bim_levels, "project_write_lock"),
        patch("mep_api._read_model", return_value=None),
    ):
        res = bim_levels.align_project_sheets("erlass", force=True)

    assert list(res["sheet_alignments"].keys()) == ["p1.pdf"]


def test_sync_mep_model_levels_prunes_superseded_pdf_sheets():
    fake_proj = {
        "source_files": [
            {"name": "260803 SEB_DED_STR_R3.pdf", "superseded_by": "260803 SEB_DED_STR_R3-2.pdf"},
            {"name": "260803 SEB_DED_STR_R3-2.pdf"},
        ]
    }
    fake_mechx = {
        "project": {"floors": [{"name": "Level 1", "height_m": 3.5}], "ground_index": 0},
        "sheets": [
            {"id": "260803 SEB_DED_STR_R3.pdf#10", "name": "R3 p10", "w": 1000, "h": 800},
            {"id": "260803 SEB_DED_STR_R3.pdf#12", "name": "R3 p12", "w": 1000, "h": 800},
            {"id": "260803 SEB_DED_STR_R3-2.pdf#12", "name": "R3-2 p12", "w": 1000, "h": 800},
        ],
        "sheetFloors": {
            "260803 SEB_DED_STR_R3.pdf#10": 0,
            "260803 SEB_DED_STR_R3.pdf#12": 0,
            "260803 SEB_DED_STR_R3-2.pdf#12": 0,
        },
        "network": {
            "nodes": [{"id": "n1", "sheetId": "260803 SEB_DED_STR_R3.pdf#12"}],
            "edges": [],
        },
    }
    written = {}

    def _capture_write(pid, m, rev):
        written["pid"] = pid
        written["mechx"] = m
        written["rev"] = rev

    levels = [
        {"index": 0, "name": "Upper Ground", "elevation_m": -3.65, "height_m": 3.65},
        {"index": 1, "name": "Level 1", "elevation_m": 0.0, "height_m": 5.21},
    ]
    with (
        patch.object(bim_levels.store, "get_project", return_value=fake_proj),
        patch.object(bim_levels, "project_write_lock"),
        patch("mep_api._annotations", return_value={}),
        patch("mep_api._read_model", return_value={"rev": 5, "mechx": fake_mechx}),
        patch("mep_api._sheet_px", return_value=(1000.0, 800.0)),
        patch("mep_api._validate_mechx"),
        patch("mep_api.effective_mechx", side_effect=lambda _pid, m, _ann: m),
        patch("mep_api._write_model", side_effect=_capture_write),
    ):
        ok = bim_levels._sync_mep_model_levels("erlass", levels, 1, {"260803 SEB_DED_STR_R3-2.pdf#12": 1}, force=True)

    assert ok is True
    saved = written["mechx"]
    # Superseded R3#10 is pruned; R3#12 is kept because a network node references it; active R3-2#12 is kept
    assert sorted(s["id"] for s in saved["sheets"]) == [
        "260803 SEB_DED_STR_R3-2.pdf#12",
        "260803 SEB_DED_STR_R3.pdf#12",
    ]
    assert "260803 SEB_DED_STR_R3.pdf#10" not in saved["sheetFloors"]
    assert saved["sheetFloors"]["260803 SEB_DED_STR_R3-2.pdf#12"] == 1
