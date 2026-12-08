"""Golden Oracle Parity Tests for `mep_engine.orchestrator.solve_project`.

Verifies 100% parity between `solve_project(doc).to_dict()` and Dart's
golden `<building>.oracle.json` across all 12 sections and all 5 reference
buildings (`house`, `shophouse`, `office`, `apartment`, `tower`), plus
empty-document handling and report / estimating integration.
"""
from __future__ import annotations

from functools import lru_cache
import json
import math
from pathlib import Path
from typing import Any

import pytest

from mep_engine.document.mechx_import import decode_mechx
from mep_engine.document.schema import ProjectDocument
from mep_engine.orchestrator import MepSolveResult, solve_project
from mep_engine.report import (
    build_electrical_sld_layout,
    build_riser_layout,
    generate_calc_report,
    render_calc_report_pdf,
)

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "isystem_oracles"
BUILDINGS = ("house", "shophouse", "office", "apartment", "tower")
ORACLE_SECTIONS = (
    "edge_lengths_m",
    "edge_fixture_units",
    "edge_sizing",
    "node_elevations_m",
    "water_solve",
    "tanks_and_reserve",
    "fire",
    "hvac_and_hw",
    "bom",
    "electrical",
    "design_issues",
    "compliance",
)


@lru_cache(maxsize=len(BUILDINGS))
def _solved_and_oracle(building_name: str) -> tuple[ProjectDocument, MepSolveResult, dict[str, Any], dict[str, Any]]:
    mechx_path = FIXTURES_DIR / f"{building_name}.mechx.json"
    oracle_path = FIXTURES_DIR / f"{building_name}.oracle.json"
    doc = decode_mechx(mechx_path.read_text(encoding="utf-8"))
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
    res = solve_project(doc)
    return doc, res, res.to_dict(), oracle


def _diff(path: str, got: Any, exp: Any) -> list[str]:
    diffs: list[str] = []
    if isinstance(exp, dict):
        if not isinstance(got, dict):
            return [f"{path}: expected dict, got {type(got).__name__}"]
        gk, ek = set(got.keys()), set(exp.keys())
        if gk != ek:
            missing = sorted(ek - gk)
            extra = sorted(gk - ek)
            if missing:
                diffs.append(f"{path}: missing keys {missing[:5]}")
            if extra:
                diffs.append(f"{path}: extra keys {extra[:5]}")
        for k in sorted(gk & ek):
            diffs.extend(_diff(f"{path}.{k}", got[k], exp[k]))
    elif isinstance(exp, list):
        if not isinstance(got, list):
            return [f"{path}: expected list, got {type(got).__name__}"]
        if len(got) != len(exp):
            diffs.append(f"{path}: len {len(got)} != {len(exp)}")
        for i in range(min(len(got), len(exp))):
            diffs.extend(_diff(f"{path}[{i}]", got[i], exp[i]))
    elif isinstance(exp, float):
        if got is None or isinstance(got, bool) or not isinstance(got, (int, float)):
            diffs.append(f"{path}: got {got!r} != {exp!r}")
        elif not math.isclose(float(got), exp, rel_tol=1e-6, abs_tol=1e-6):
            diffs.append(f"{path}: {got!r} != {exp!r}")
    else:
        if got != exp:
            diffs.append(f"{path}: {got!r} != {exp!r}")
    return diffs


@pytest.mark.parametrize("building_name", BUILDINGS)
@pytest.mark.parametrize("section", ORACLE_SECTIONS)
def test_oracle_section_parity(building_name: str, section: str) -> None:
    _doc, res, d, oracle = _solved_and_oracle(building_name)
    assert isinstance(res, MepSolveResult)
    diffs = _diff(f"{building_name}.{section}", d[section], oracle[section])
    assert not diffs, f"{len(diffs)} parity diffs:\n" + "\n".join(diffs[:10])


def test_empty_project_solves_cleanly() -> None:
    from mep_engine.geometry.building import Floor
    from mep_engine.network.network import Network
    from mep_engine.units import Length

    doc = ProjectDocument(
        project_name="Empty",
        floors=[Floor(name="L1", height=Length(3.5))],
        calibrations={},
        sheets=[],
        network=Network(),
    )
    res = solve_project(doc)
    assert isinstance(res, MepSolveResult)
    d = res.to_dict()
    assert d["edge_sizing"] == {}
    assert d["bom"]["mechanical_bom"] == []
    assert d["compliance"]
    assert res.node_pressures_kpa == {}


@pytest.mark.parametrize("building_name", ("house", "office", "tower"))
def test_solve_feeds_reports_riser_sld_and_estimating_bridge(building_name: str) -> None:
    import mep_api
    import mep_estimating_bridge as bridge

    doc, res, solved_dict, _oracle = _solved_and_oracle(building_name)

    md = generate_calc_report(doc, res, language="bilingual")
    assert len(md) > 500
    assert "VERIFY" in md.upper()

    pdf = render_calc_report_pdf(md, title=building_name)
    assert pdf.startswith(b"%PDF-")

    riser = build_riser_layout(doc, res, system="all")
    assert riser and "error" not in riser

    sld = build_electrical_sld_layout(doc, res)
    assert sld and "error" not in sld

    heat = mep_api.pressure_heatmap(doc, res, floor=None, resolution_m=1.0, max_cells=1200)
    assert "grids" in heat

    rows = bridge.extract_bom_rows(res)
    assert len(rows) > 0
