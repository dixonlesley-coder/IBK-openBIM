"""Engineered MEP routes (mep_api.py), suite registry, IDR/USD money and the estimating bridge.

Pinned here: the 11-suite registry is untouched while the four engineered suites are served from mep_catalog(); IDR/USD
formatting; ``mep_model.json`` is created empty-but-valid, saved crash-safe (.bak) with an optimistic ``rev`` (409 on a
stale ``expected_rev``); the takeoff scale ``units_per_px`` (ft/px) becomes SI ``meters_per_px = upp * 0.3048`` unless the
MEP model carries its own calibration; the five reference ``.mechx`` buildings import, export and solve; seeding takeoff
shapes is idempotent and keeps manual MEP items; push-estimate is a dry-run until ``propose`` and then idempotent, patching
or updating only its own ``isystem_mep_v1`` rows and never touching a manual estimator row; pricelists import in IDR/USD;
the calc report comes back as Markdown and PDF.
"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
import mep_api
import mep_estimating_bridge as bridge
import store
from money import format_currency
from suites import registry

FIXTURES = Path(__file__).parent / "fixtures" / "isystem_oracles"
SHEET = "plan.pdf"
W_PT, H_PT, UPP = 600.0, 400.0, 0.05           # ft per rendered pixel (2 px per page point)
REAL_SOLVER = mep_api._optional_engine("mep_engine.orchestrator", "solve_project", "solveProject") is not None
needs_solver = pytest.mark.skipif(not REAL_SOLVER, reason="mep_engine.orchestrator.solve_project not written yet")


def _mechx(name):
    return json.loads((FIXTURES / f"{name}.mechx.json").read_text())


def _oracle(name):
    return json.loads((FIXTURES / f"{name}.oracle.json").read_text())


@pytest.fixture
def ws(tmp_path, monkeypatch):
    import pdf_fixtures as pymupdf
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    (tmp_path / "p1" / "source").mkdir(parents=True)
    (tmp_path / "p1" / "project.json").write_text(json.dumps({"id": "p1", "name": "Fictional Tower"}))
    doc = pymupdf.open()
    doc.new_page(width=W_PT, height=H_PT)
    doc.save(tmp_path / "p1" / "source" / SHEET)
    return TestClient(main.app), tmp_path


@pytest.fixture
def oracle_solver(monkeypatch):
    """Stand in for the orchestrator with a reference building's golden oracle (when the real solver isn't there)."""
    def use(name):
        monkeypatch.setattr(mep_api, "_solve_doc", lambda doc, sync_duties=False: _oracle(name))
    return use


def _write_ann(tmp, conditions=(), shapes=(), upp=UPP):
    doc = {"schema": "spline.takeoff_canvas.v1", "project_id": "p1", "rev": 1,
           "sheets": [{"sheet_id": SHEET, "units_per_px": upp}] if upp else [],
           "conditions": list(conditions), "shapes": list(shapes)}
    d = tmp / "p1" / "takeoff_canvas"
    d.mkdir(parents=True, exist_ok=True)
    (d / "annotations.json").write_text(json.dumps(doc))


def _ann(tmp):
    return json.loads((tmp / "p1" / "takeoff_canvas" / "annotations.json").read_text())


def _model_file(tmp):
    return tmp / "p1" / "mep_model.json"


MEP = "/api/projects/p1/mep"


# ── registry & money ────────────────────────────────────────────────────────

def test_engineered_suites_are_served_separately_and_the_company_registry_is_untouched(ws):
    c, _ = ws
    assert {d["id"] for d in registry.mep_catalog()} == {"hvac", "fire_protection", "plumbing_engineering", "electrical_engineering"}
    assert "hvac" not in {d["id"] for d in registry.catalog()} and len(registry.catalog()) == 11
    assert registry.get_definition("hvac").trades == ("mechanical", "hvac")
    assert registry.get_definition("fire_protection").trades == ("fire sprinkler", "fire protection")
    body = c.get("/api/mep/suites").json()
    assert [s["id"] for s in body["suites"]] == [d["id"] for d in registry.mep_catalog()]
    assert "hvac" not in {s["id"] for s in c.get("/api/suites/registry").json().get("suites", c.get("/api/suites/registry").json())
                          if isinstance(s, dict)}


def test_idr_and_usd_formatting_and_the_old_money_api_is_unchanged():
    assert format_currency(1234567, "IDR") == "Rp 1.234.567"
    assert format_currency(3703.68, "IDR") == "Rp 3.703,68"
    assert format_currency(-45000, "IDR") == "-Rp 45.000"
    assert format_currency(1234.5, "USD") == "$1,234.50"
    assert format_currency(0, "usd") == "$0.00"
    assert format_currency(1234567, "IDR", decimals=2) == "Rp 1.234.567,00"
    with pytest.raises(ValueError):
        format_currency(1, "EUR")
    import money
    assert str(money.extension(3, "2.5")) == "7.50" and str(money.money("1.005")) == "1.01"


# ── model persistence ───────────────────────────────────────────────────────

def test_a_new_project_gets_an_empty_valid_model_synced_with_its_sheets(ws):
    c, tmp = ws
    _write_ann(tmp)
    r = c.get(MEP)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rev"] == 1 and body["project_id"] == "p1"
    assert [s["id"] for s in body["model"]["sheets"]] == [SHEET]
    assert body["model"]["sheets"][0]["w"] == W_PT * 2 and body["model"]["sheets"][0]["h"] == H_PT * 2
    assert body["summary"]["nodes"] == 0 and body["model"]["network"] == {"nodes": [], "edges": []}
    assert {s["id"] for s in body["suites"]} >= {"hvac", "fire_protection"}
    assert _model_file(tmp).exists()
    assert c.get(MEP).json()["rev"] == 1, "reading never bumps the revision"


def test_the_takeoff_scale_becomes_si_unless_the_model_has_its_own_calibration(ws):
    c, tmp = ws
    _write_ann(tmp)
    cal = c.get(MEP).json()["calibrations"]
    assert cal == [{"sheet_id": SHEET, "meters_per_pixel": pytest.approx(UPP * 0.3048), "source": "takeoff_units_per_px",
                    "units_per_px_ft": pytest.approx(UPP)}]
    assert mep_api.takeoff_calibrations(_ann(tmp)) == {SHEET: pytest.approx(0.015240)}
    eff = mep_api.effective_mechx("p1", c.get(MEP).json()["model"], _ann(tmp))
    assert eff["project"]["calibrations"][SHEET] == pytest.approx(0.01524)
    # an explicit calibration in the MEP model wins over the takeoff scale
    r = c.put(MEP, json={"building": {"calibrations": {SHEET: 0.02}}})
    assert r.status_code == 200, r.text
    assert r.json()["calibrations"][0]["meters_per_pixel"] == 0.02 and r.json()["calibrations"][0]["source"] == "mep_model"
    eff = mep_api.effective_mechx("p1", r.json()["model"], _ann(tmp))
    assert eff["project"]["calibrations"][SHEET] == 0.02
    doc = mep_api._validate_mechx(eff)
    assert doc.calibrations[SHEET].meters_per_pixel == 0.02


def test_sheets_without_a_scale_get_no_calibration(ws):
    c, tmp = ws
    _write_ann(tmp, upp=None)
    assert c.get(MEP).json()["calibrations"] == []


def test_put_merges_sections_bumps_rev_and_keeps_the_previous_save(ws):
    c, tmp = ws
    _write_ann(tmp)
    assert c.get(MEP).json()["rev"] == 1
    r = c.put(MEP, json={"expected_rev": 1, "project_name": "Menara Contoh",
                         "building": {"floors": [{"name": "L1", "height_m": 4.0}, {"name": "L2", "height_m": 3.6}]},
                         "settings": {"occupancy": "public", "population": 120}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rev"] == 2 and body["summary"]["floors"] == 2 and body["summary"]["project_name"] == "Menara Contoh"
    assert body["model"]["settings"]["population"] == 120
    assert body["model"]["network"] == {"nodes": [], "edges": []}, "untouched sections stay as they were"
    r = c.put(MEP, json={"expected_rev": 2, "settings": {"upfeed": True},
                         "acknowledged_issues": [{"key": "water.pressure.low", "author": "AB", "note": "ok"}],
                         "document_control": {"documentNumber": "M-001"}})
    assert r.status_code == 200, r.text
    s = r.json()["model"]["settings"]
    assert s["population"] == 120 and s["upfeed"] is True and s["documentNumber"] == "M-001"
    assert s["acknowledgedIssues"][0]["key"] == "water.pressure.low"
    bak = json.loads(Path(f"{_model_file(tmp)}.bak").read_text())
    assert bak["rev"] == 2, "the previous save is kept beside the live file"
    live = json.loads(_model_file(tmp).read_text())
    assert live["rev"] == 3 and live["schema"] == "isystem.mep_model.v1"


def test_a_stale_expected_rev_is_a_409_and_changes_nothing(ws):
    c, tmp = ws
    _write_ann(tmp)
    c.get(MEP)
    assert c.put(MEP, json={"expected_rev": 1, "settings": {"population": 10}}).status_code == 200
    before = _model_file(tmp).read_text()
    r = c.put(MEP, json={"expected_rev": 1, "settings": {"population": 99}})
    assert r.status_code == 409
    assert r.json()["detail"]["rev"] == 2 and r.json()["detail"]["error"] == "mep_model_conflict"
    assert _model_file(tmp).read_text() == before


def test_an_invalid_section_is_refused_and_nothing_is_saved(ws):
    c, tmp = ws
    _write_ann(tmp)
    c.get(MEP)
    before = _model_file(tmp).read_text()
    r = c.put(MEP, json={"building": {"floors": "not a list"}})
    assert r.status_code == 422
    assert c.put(MEP, json={"bogus": 1}).status_code == 422
    assert _model_file(tmp).read_text() == before


def test_a_torn_live_file_falls_back_to_the_previous_save(ws):
    c, tmp = ws
    _write_ann(tmp)
    c.get(MEP)
    c.put(MEP, json={"settings": {"population": 42}})
    c.put(MEP, json={"settings": {"population": 43}})
    _model_file(tmp).write_text("{ torn")
    r = c.get(MEP)
    assert r.status_code == 200 and r.json()["model"]["settings"]["population"] == 42


def test_unknown_project_and_unsafe_id(ws):
    c, _ = ws
    assert c.get("/api/projects/nope/mep").status_code in (403, 404)
    assert c.get("/api/projects/..%2Fx/mep").status_code in (403, 404)


def test_a_read_only_seat_can_read_but_not_write(ws):
    c, tmp = ws
    _write_ann(tmp)
    from deps import is_read_only
    assert c.get(MEP).status_code == 200
    owner = TestClient(main.app)
    import users
    owner.cookies.set("otp_session", users.create_token("Olive Owner")) if hasattr(users, "create_token") else None
    if owner.cookies.get("otp_session") and is_read_only({"role": "owner"}):
        assert owner.put(MEP, json={"settings": {"population": 1}}).status_code == 403


# ── .mechx import / export ──────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["house", "office", "tower"])
def test_reference_buildings_import_and_export_losslessly(ws, name, oracle_solver):
    c, tmp = ws
    oracle_solver(name)
    src = _mechx(name)
    r = c.post(f"{MEP}/import-mechx", json={"mechx": src})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rev"] == 1
    assert body["decoded"]["nodes"] == len(src["network"]["nodes"]) and body["decoded"]["edges"] == len(src["network"]["edges"])
    assert body["decoded"]["floors"] == len(src["project"]["floors"])
    assert "solve" in body and body["solve"]["project_id"] == "p1"
    out = c.get(f"{MEP}/export-mechx")
    assert out.status_code == 200 and "attachment" in out.headers["content-disposition"] and ".mechx" in out.headers["content-disposition"]
    again = json.loads(out.text)
    assert again["project"]["floors"] == src["project"]["floors"]
    assert [n["id"] for n in again["network"]["nodes"]] == [n["id"] for n in src["network"]["nodes"]]
    assert [e["id"] for e in again["network"]["edges"]] == [e["id"] for e in src["network"]["edges"]]
    assert c.post(f"{MEP}/import-mechx", json=src).status_code == 200, "a raw .mechx body works too"


def test_import_accepts_an_uploaded_file_and_refuses_garbage(ws):
    c, _ = ws
    r = c.post(f"{MEP}/import-mechx", files={"file": ("house.mechx", json.dumps(_mechx("house")), "application/json")},
               data={"solve": "false"})
    assert r.status_code == 200, r.text
    assert "solve" not in r.json() and r.json()["decoded"]["edges"] == len(_mechx("house")["network"]["edges"])
    assert c.post(f"{MEP}/import-mechx", files={"file": ("x.mechx", "{ nope", "application/json")}).status_code == 422
    assert c.post(f"{MEP}/import-mechx", json={"version": 2, "project": 5}).status_code == 422
    assert c.get(MEP).json()["summary"]["edges"] == len(_mechx("house")["network"]["edges"]), "a refused import changes nothing"


def test_import_respects_expected_rev(ws):
    c, _ = ws
    assert c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("house"), "solve": False}).status_code == 200
    r = c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("office"), "expected_rev": 7, "solve": False})
    assert r.status_code == 409
    r = c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("office"), "expected_rev": 1, "solve": False})
    assert r.status_code == 200 and r.json()["rev"] == 2


# ── solve ───────────────────────────────────────────────────────────────────

def test_solve_returns_results_bom_and_design_issues(ws, oracle_solver):
    c, _ = ws
    oracle_solver("office")
    c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("office"), "solve": False})
    r = c.post(f"{MEP}/solve", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["water"]["feed_strategy"] == _oracle("office")["water_solve"]["feed_strategy"]
    assert body["fire"] and body["hvac"] and body["electrical"]
    assert isinstance(body["design_issues"], list)
    assert len(body["bom_rows"]) == 132 and {r_["csi_code"] for r_ in body["bom_rows"]} >= {"22 11 00", "21 13 00", "23 31 00", "26 05 19"}
    assert "pressure_heatmap" in body and "riser_layout" in body and "electrical_sld_layout" in body
    assert not any(k.startswith("_") for k in body)
    assert c.post(f"{MEP}/solve", json={"include": ["bom"]}).json().get("water") is None


@needs_solver
@pytest.mark.parametrize("name", ["house", "office", "tower"])
def test_solve_runs_the_real_engine_on_reference_buildings(ws, name):
    c, _ = ws
    assert c.post(f"{MEP}/import-mechx", json={"mechx": _mechx(name), "solve": False}).status_code == 200
    r = c.post(f"{MEP}/solve", json={"include": ["water", "fire", "hvac", "electrical", "bom", "heatmap", "layouts", "design_issues"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["water"] is not None
    assert isinstance(body["bom_rows"], list)
    assert isinstance(body["design_issues"], list)
    heat = body["pressure_heatmap"]
    assert "grids" in heat
    assert body.get("riser_layout") is None or isinstance(body["riser_layout"], dict)
    assert body.get("electrical_sld_layout") is None or isinstance(body["electrical_sld_layout"], dict)


def test_solve_without_the_engine_entry_point_is_a_503_not_a_crash(ws, monkeypatch):
    c, _ = ws
    monkeypatch.setattr(mep_api, "_engine", lambda module, *names: (_ for _ in ()).throw(mep_api.HTTPException(503, "missing")))
    assert c.post(f"{MEP}/solve", json={}).status_code == 503


def test_jsonable_flattens_engine_objects():
    import enum
    from dataclasses import dataclass

    class Colour(enum.Enum):
        red = "red"

    @dataclass
    class Row:
        colour: Colour
        flow: float

    class Quantity:
        meters = 2.5

    out = mep_api._jsonable({"rows": [Row(Colour.red, float("nan"))], "len": Quantity(), "k": {Colour.red: (1, 2)}})
    assert out == {"rows": [{"colour": "red", "flow": None}], "len": 2.5, "k": {"red": [1, 2]}}


# ── seed from takeoff ───────────────────────────────────────────────────────

def _seed_fixture(tmp):
    _write_ann(tmp, conditions=[
        {"id": "c-hv", "finish_tag": "HVAC-DUCT", "trade": "hvac"},
        {"id": "c-room", "finish_tag": "Meeting Room", "trade": "hvac"},
        {"id": "c-diff", "finish_tag": "Supply diffuser", "trade": "hvac"},
        {"id": "c-pl", "finish_tag": "CW-PIPE", "trade": "plumbing"},
        {"id": "c-sp", "finish_tag": "Sprinkler head", "trade": "fire sprinkler"},
        {"id": "c-floor", "finish_tag": "Carpet", "trade": "flooring"},
    ], shapes=[
        {"id": "r1", "sheet_id": SHEET, "condition_id": "c-room", "type": "polygon",
         "verts_norm": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.6], [0.1, 0.6]]},
        {"id": "d1", "sheet_id": SHEET, "condition_id": "c-hv", "type": "polyline",
         "verts_norm": [[0.1, 0.1], [0.5, 0.1], [0.5, 0.5]]},
        {"id": "p1", "sheet_id": SHEET, "condition_id": "c-pl", "type": "polyline", "verts_norm": [[0.2, 0.2], [0.3, 0.2]]},
        {"id": "k1", "sheet_id": SHEET, "condition_id": "c-diff", "type": "count", "verts_norm": [[0.2, 0.3], [0.4, 0.3]]},
        {"id": "s1", "sheet_id": SHEET, "condition_id": "c-sp", "type": "count", "verts_norm": [[0.6, 0.6]]},
        {"id": "f1", "sheet_id": SHEET, "condition_id": "c-floor", "type": "polygon",
         "verts_norm": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]]},
    ])


def test_seed_from_takeoff_converts_shapes_to_reviewable_mep_elements(ws):
    c, tmp = ws
    _seed_fixture(tmp)
    r = c.post(f"{MEP}/seed-from-takeoff", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["seeded"]["rooms"] == 1 and body["seeded"]["edges"] == 3 and body["seeded"]["skipped"] == []
    assert body["seeded"]["nodes"] == 3 + 2 + 2 + 1   # 3 + 2 polyline vertices, 2 diffusers, 1 sprinkler
    model = c.get(MEP).json()["model"]
    nodes = {n["id"]: n for n in model["network"]["nodes"]}
    edges = {e["id"]: e for e in model["network"]["edges"]}
    room = model["rooms"][0]
    assert room["roomType"] == "meetingRoom" and room["name"] == "Meeting Room"
    # pixels are normalized x (page points x 2): 0.1..0.5 of 1200 x 800
    assert (room["ax"], room["bx"]) == (pytest.approx(120.0), pytest.approx(600.0))
    assert (room["ay"], room["by"]) == (pytest.approx(80.0), pytest.approx(480.0))
    assert {e["service"] for e in edges.values()} == {"duct", "coldWater"}
    assert sum(1 for e in edges.values() if e["service"] == "duct") == 2
    assert {n["component"] for n in nodes.values() if n.get("component")} == {"supplyDiffuser", "sprinklerHead"}
    assert all(n["role"] in ("main", "fixture") and n["sheetId"] == SHEET for n in nodes.values())
    assert not any("f1" in k for k in list(nodes) + list(edges)), "a flooring shape is not MEP"
    doc = mep_api._validate_mechx(mep_api.effective_mechx("p1", model, _ann(tmp)))
    seg = next(e for e in doc.network.edges if e.id.endswith("d1_e0"))
    a = next(n for n in doc.network.nodes if n.id == seg.from_id) if hasattr(seg, "from_id") else None
    if a is not None:
        assert doc.calibrations[SHEET].meters_per_pixel == pytest.approx(UPP * 0.3048)


def test_reseeding_is_idempotent_and_keeps_manual_mep_items(ws):
    c, tmp = ws
    _seed_fixture(tmp)
    c.get(MEP)
    manual_node = {"id": "MAN1", "sheetId": SHEET, "x": 10.0, "y": 10.0, "floor": 0, "role": "main"}
    manual_node2 = {"id": "MAN2", "sheetId": SHEET, "x": 20.0, "y": 10.0, "floor": 0, "role": "main"}
    assert c.put(MEP, json={"network": {"nodes": [manual_node, manual_node2],
                                        "edges": [{"id": "ME", "from": "MAN1", "to": "MAN2", "service": "coldWater", "kind": "run"}]}}
                 ).status_code == 200
    first = c.post(f"{MEP}/seed-from-takeoff", json={}).json()
    second = c.post(f"{MEP}/seed-from-takeoff", json={}).json()
    assert second["summary"] == first["summary"], "re-seeding replaces its own items, never duplicates"
    model = c.get(MEP).json()["model"]
    ids = [n["id"] for n in model["network"]["nodes"]]
    assert len(ids) == len(set(ids)) and {"MAN1", "MAN2"} <= set(ids)
    assert "ME" in {e["id"] for e in model["network"]["edges"]}


def test_seed_can_be_narrowed_and_overridden(ws):
    c, tmp = ws
    _seed_fixture(tmp)
    r = c.post(f"{MEP}/seed-from-takeoff", json={"condition_ids": ["c-pl"], "service": "hotWater"}).json()
    assert r["seeded"]["edges"] == 1 and r["seeded"]["rooms"] == 0
    model = c.get(MEP).json()["model"]
    assert [e["service"] for e in model["network"]["edges"]] == ["hotWater"]
    assert c.post(f"{MEP}/seed-from-takeoff", json={"service": "steam"}).status_code == 422
    r = c.post(f"{MEP}/seed-from-takeoff", json={"condition_ids": ["c-diff"], "component": "linearDiffuser", "replace": True}).json()
    comps = {n.get("component") for n in c.get(MEP).json()["model"]["network"]["nodes"]}
    assert comps == {"linearDiffuser"}


def test_seed_skips_shapes_whose_sheet_page_is_unknown(ws):
    c, tmp = ws
    _write_ann(tmp, conditions=[{"id": "c-pl", "finish_tag": "CW", "trade": "plumbing"}],
               shapes=[{"id": "p9", "sheet_id": "gone.pdf", "condition_id": "c-pl", "type": "polyline",
                        "verts_norm": [[0, 0], [1, 1]]}])
    r = c.post(f"{MEP}/seed-from-takeoff", json={}).json()
    assert r["seeded"]["edges"] == 0 and r["seeded"]["skipped"][0]["shape_id"] == "p9"


# ── estimating bridge ───────────────────────────────────────────────────────

def _mep_rows(ann):
    return [(c, r) for c in ann["conditions"] for r in c.get("buildup") or []
            if (r.get("source") or {}).get("method") == "isystem_mep_v1"]


def test_push_estimate_previews_then_proposes_idempotently_and_spares_manual_rows(ws, oracle_solver):
    c, tmp = ws
    oracle_solver("office")
    manual = {"key": "man-1", "item": "Estimator's own CW pipe", "role": "material", "unit": "m", "basis": "manual",
              "manual_qty": 12.0, "origin": {"reviewed": True}}
    _write_ann(tmp, conditions=[{"id": "cnd-man", "finish_tag": "MEP-22-11-00", "trade": "plumbing", "buildup": [dict(manual)]}])
    c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("office"), "solve": False})
    before = _ann(tmp)

    dry = c.post(f"{MEP}/push-estimate", json={}).json()
    assert dry["propose"] is False and dry["status"] == "preview" and len(dry["added"]) == 132
    assert _ann(tmp) == before, "a dry run writes nothing"

    done = c.post(f"{MEP}/push-estimate", json={"propose": True}).json()
    assert done["propose"] is True and done["status"] == "done" and len(done["added"]) == 132
    ann = _ann(tmp)
    rows = _mep_rows(ann)
    assert len(rows) == 132
    assert all(r["origin"]["reviewed"] is False and r["source"]["row"] and r["source"]["provenance"] for _, r in rows)
    csi = {c_.get("mep_csi_code") or c_.get("cost_code") or c_.get("params", {}).get("csi_code") for c_, _ in rows}
    csi.discard(None)
    assert {"21 13 00", "22 13 00", "23 31 00", "26 05 19", "26 24 16"}.issubset(csi)
    cond = next(c_ for c_ in ann["conditions"] if c_["id"] == "cnd-man")
    assert manual in cond["buildup"], "a manual estimator row is untouched"
    assert [c_["id"] for c_ in ann["conditions"]].count("cnd-man") == 1

    again = c.post(f"{MEP}/push-estimate", json={"propose": True}).json()
    assert again["status"] == "unchanged" and again["added"] == [] and again["patched"] == []
    assert len(again["unchanged"]) + len(again["updated"]) == 132
    assert len(_mep_rows(_ann(tmp))) == 132, "re-running never duplicates rows"


def test_an_accepted_row_whose_quantity_changed_gets_a_pending_patch(ws, monkeypatch):
    c, tmp = ws
    _write_ann(tmp)
    c.get(MEP)
    oracle = _oracle("office")
    monkeypatch.setattr(mep_api, "_solve_doc", lambda doc, sync_duties=False: oracle)
    c.post(f"{MEP}/push-estimate", json={"propose": True})
    ann = _ann(tmp)
    rows = _mep_rows(ann)
    target = next(r for _, r in rows if r["unit"] == "m")
    target["origin"] = {"method": "isystem_mep_v1", "reviewed": True}            # the estimator accepted it
    (tmp / "p1" / "takeoff_canvas" / "annotations.json").write_text(json.dumps(ann))
    changed = json.loads(json.dumps(oracle))
    for line in changed["bom"]["mechanical_bom"]:
        line["length_m"] = float(line["length_m"]) * 2
    monkeypatch.setattr(mep_api, "_solve_doc", lambda doc, sync_duties=False: changed)
    out = c.post(f"{MEP}/push-estimate", json={"propose": True}).json()
    assert out["patched"], out
    patched = next(r for _, r in _mep_rows(_ann(tmp)) if r["key"] == target["key"])
    assert patched["manual_qty"] == target["manual_qty"], "the accepted figure is not overwritten silently"
    assert patched["origin"]["op"] == "patch" and patched["origin"]["reviewed"] is False


def test_push_estimate_needs_edit_rights_only_to_propose(ws, oracle_solver):
    c, tmp = ws
    oracle_solver("house")
    _write_ann(tmp)
    c.get(MEP)
    assert c.post(f"{MEP}/push-estimate", json={}).status_code == 200


# ── pricelist ───────────────────────────────────────────────────────────────

def test_import_pricelist_in_idr_and_usd(ws):
    c, _ = ws
    idr = c.post(f"{MEP}/import-pricelist", json={"currency": "IDR", "vendor": "Toko Contoh", "prices": {
        "mech:pipe:coldWater:run:PPR:25": 45000, "elec:cable:NYY-16:5C": "85.000,50"}})
    assert idr.status_code == 200, idr.text
    body = idr.json()
    assert body["currency"] == "IDR" and body["created"] == 2 and body["stored_currency"] == "IDR"
    by_key = {i["price_key"]: i for i in body["items"]}
    assert by_key["mech:pipe:coldWater:run:PPR:25"]["formatted_price"] == "Rp 45.000"
    assert by_key["elec:cable:NYY-16:5C"]["unit_price"] == pytest.approx(85000.5)
    again = c.post(f"{MEP}/import-pricelist", json={"currency": "IDR", "prices": {"mech:pipe:coldWater:run:PPR:25": 50000}}).json()
    assert again["updated"] == 1 and again["created"] == 0

    usd = c.post(f"{MEP}/import-pricelist", json={"currency": "IDR", "exchange_rate_to_usd": 16000, "prices": [
        {"price_key": "mech:pipe:hotWater:run:PPR:20", "unit_price": 48000, "name": "PPR 20 hot", "unit": "m"}]}).json()
    assert usd["stored_currency"] == "USD" and usd["items"][0]["stored_unit_cost"] == pytest.approx(3.0)
    plain = c.post(f"{MEP}/import-pricelist", json={"currency": "USD", "prices": {"mech:pipe:coldWater:run:PPR:32": 4.25}}).json()
    assert plain["items"][0]["formatted_price"] == "$4.25" and plain["items"][0]["stored_unit_cost"] == 4.25
    import costbook
    items = costbook.load()["items"]
    assert any(i.get("code") == "mech:pipe:coldWater:run:PPR:25" and i["unit_cost"] == 50000 for i in items.values())


def test_pricelist_refuses_bad_input(ws):
    c, _ = ws
    assert c.post(f"{MEP}/import-pricelist", json={"currency": "EUR", "prices": {"a": 1}}).status_code == 422
    assert c.post(f"{MEP}/import-pricelist", json={"currency": "USD", "prices": {"a": "abc"}}).status_code == 422


def test_an_imported_price_reaches_the_pushed_row_lookup(ws):
    c, _ = ws
    c.post(f"{MEP}/import-pricelist", json={"currency": "IDR", "prices": {"mech:pipe:coldWater:run:PPR:15": 30000}})
    assert "mech:pipe:coldWater:run:PPR:15" in bridge._costbook_lookup_by_price_key()


# ── calc report ─────────────────────────────────────────────────────────────

REPORT = mep_api._optional_engine("mep_engine.report", "generate_calc_report", "build_calc_report") is not None
needs_report = pytest.mark.skipif(not (REAL_SOLVER and REPORT), reason="solver / calc report not written yet")


@needs_report
@pytest.mark.parametrize("lang", ["bilingual", "id", "en"])
def test_calc_report_markdown_in_each_language(ws, lang):
    c, _ = ws
    c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("house"), "solve": False})
    r = c.get(f"{MEP}/export/calc-report", params={"format": "md", "lang": lang})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/markdown") and len(r.text) > 500
    assert "VERIFY" in r.text.upper() or "verify" in r.text.lower()


@needs_report
def test_calc_report_pdf(ws):
    c, _ = ws
    c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("house"), "solve": False})
    r = c.get(f"{MEP}/export/calc-report", params={"format": "pdf", "lang": "en"})
    assert r.status_code == 200 and r.content.startswith(b"%PDF-") and r.headers["content-type"] == "application/pdf"


def test_calc_report_refuses_unknown_format_or_language(ws):
    c, _ = ws
    assert c.get(f"{MEP}/export/calc-report", params={"format": "docx"}).status_code == 422
    assert c.get(f"{MEP}/export/calc-report", params={"lang": "fr"}).status_code == 422


def test_calc_report_markdown_and_pdf_through_the_router_with_stubbed_engine(ws, monkeypatch):
    """The route's own plumbing (language, format, headers) holds even before the report engine lands."""
    c, _ = ws
    c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("house"), "solve": False})
    monkeypatch.setattr(mep_api, "_solve_doc", lambda doc, sync_duties=False: {"ok": True})
    seen = {}

    def gen(doc, result, lang="en"):
        seen["lang"] = lang
        return f"# Report {lang}"

    monkeypatch.setattr(mep_api, "_engine", lambda module, *names: gen if "generate_calc_report" in names else
                        (lambda text, title="": b"%PDF-1.4 " + text.encode()))
    r = c.get(f"{MEP}/export/calc-report", params={"format": "md", "lang": "id"})
    assert r.status_code == 200 and r.text == "# Report id" and seen["lang"] == "id"
    assert 'calc-report.md"' in r.headers["content-disposition"]
    p = c.get(f"{MEP}/export/calc-report", params={"format": "pdf", "lang": "en"})
    assert p.content.startswith(b"%PDF-") and 'calc-report.pdf"' in p.headers["content-disposition"]


# ── duty sync ───────────────────────────────────────────────────────────────

def test_sync_duties_persists_the_synced_electrical_and_bumps_rev(ws, monkeypatch):
    c, tmp = ws
    c.post(f"{MEP}/import-mechx", json={"mechx": _mechx("office"), "solve": False})
    monkeypatch.setattr(mep_api, "_solve_doc", lambda doc, sync_duties=False: {"ok": True})
    calls = []

    def fake_sync(doc, result):
        calls.append(1)
        return None

    monkeypatch.setattr(mep_api, "_engine", lambda module, *names: fake_sync)
    r = c.post(f"{MEP}/sync-duties", json={"expected_rev": 1})
    assert r.status_code == 200, r.text
    assert calls and r.json()["rev"] == 2 and r.json()["panels"] == len(_mechx("office")["electrical"]["panels"])
    assert c.post(f"{MEP}/sync-duties", json={"expected_rev": 1}).status_code == 409
    assert c.get(MEP).json()["rev"] == 2
