"""Tests for Milestone 6A: run_straighten, mep_actions, and FastAPI /mep/actions/* endpoints."""
from __future__ import annotations

import json
import math
from pathlib import Path
import random

import pytest
from fastapi.testclient import TestClient

import main
import store
from mep_engine.document.schema import ProjectDocument, RoomArea, Sheet, Size2D
from mep_engine.geometry.building import BuildingLevels, Floor, MountingHeights
from mep_engine.geometry.calibration import ScaleCalibration
from mep_engine.geometry.run_straighten import (
    RunSquareness,
    StraightenRoute,
    StraightenSkip,
    apply_straighten_plan,
    flip_elbow,
    off_square_run_ids,
    plan_straighten_runs,
    run_squareness,
    straighten_min_leg_px,
)
from mep_engine.network.network import (
    EdgeKind,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    ServiceType,
    run_vertical_leg,
)
from mep_engine.network.run_chain import bend_turns, is_bend_node
from mep_engine.orchestrator.mep_actions import (
    auto_place_room_terminals,
    duplicate_floor_network,
    straighten_sheet_runs,
)
from mep_engine.standards.products import PipeProduct
from mep_engine.standards.sni import Occupancy, PlumbingFixture
from mep_engine.standards.ventilation import RoomType
from mep_engine.units import Diameter, Length

FIXTURES = Path(__file__).parent / "fixtures" / "isystem_oracles"
SHEET = "plan.pdf"


def _n(
    nid: str,
    x: float,
    y: float,
    *,
    sheet_id: str = "s1",
    floor: int = 0,
    role: NodeRole = NodeRole.main,
    component: NodeComponent | None = None,
    fixture: PlumbingFixture | None = None,
    roof_area_m2: float | None = None,
) -> NetNode:
    return NetNode(
        id=nid,
        sheet_id=sheet_id,
        x=x,
        y=y,
        floor_index=floor,
        role=component.role if component is not None else role,
        component=component,
        fixture=fixture,
        roof_area_m2=roof_area_m2,
    )


def _lav(nid: str, x: float, y: float, *, sheet_id: str = "s1", floor: int = 0) -> NetNode:
    return _n(nid, x, y, sheet_id=sheet_id, floor=floor, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory)


def _cw(eid: str, a: str, b: str, **kw) -> NetEdge:
    return NetEdge(id=eid, from_id=a, to_id=b, service=ServiceType.coldWater, **kw)


def _tee_and_branch(reversed_branch: bool = False) -> Network:
    return Network(
        nodes=[
            _n("W", -200, 0),
            _n("T", 0, 0),
            _n("E", 200, 0),
            _lav("F", 100, 40),
        ],
        edges=[
            _cw("w", "W", "T"),
            _cw("e", "T", "E"),
            NetEdge(
                id="b",
                from_id="F" if reversed_branch else "T",
                to_id="T" if reversed_branch else "F",
                service=ServiceType.coldWater,
                pipe_product=PipeProduct.pprPn16,
                size_override=Diameter.mm(20.0),
            ),
        ],
    )


def _build_diagonal_house_doc() -> ProjectDocument:
    """Port of packages/mechx_engine/test/reference/house_diagonal.dart."""
    house_raw = json.loads((FIXTURES / "house.mechx.json").read_text())
    base = ProjectDocument.from_json(house_raw)
    ox, oy = 400.0, 400.0
    mpp = 0.02

    def px(meters: float) -> float:
        return meters / mpp

    def on_circles(
        a: tuple[float, float],
        ra: float,
        b: tuple[float, float],
        rb: float,
        near: tuple[float, float],
    ) -> tuple[float, float]:
        dx, dy = b[0] - a[0], b[1] - a[1]
        d = math.hypot(dx, dy)
        along = (ra * ra - rb * rb + d * d) / (2.0 * d)
        h = math.sqrt(max(0.0, ra * ra - along * along))
        mx, my = a[0] + along * dx / d, a[1] + along * dy / d
        p1 = (mx + h * dy / d, my - h * dx / d)
        p2 = (mx - h * dy / d, my + h * dx / d)
        d1 = (p1[0] - near[0]) ** 2 + (p1[1] - near[1]) ** 2
        d2 = (p2[0] - near[0]) ** 2 + (p2[1] - near[1]) ** 2
        return p1 if d1 <= d2 else p2

    def node(nid: str, at: tuple[float, float], *, floor: int, **kw) -> NetNode:
        sid = base.sheets[0].id if floor == 0 else base.sheets[1].id
        return _n(nid, at[0] + ox, at[1] + oy, sheet_id=sid, floor=floor, **kw)

    def fix(nid: str, at: tuple[float, float], f: PlumbingFixture, *, floor: int) -> NetNode:
        return node(nid, at, floor=floor, role=NodeRole.fixture, fixture=f)

    def edge(svc: ServiceType, frm: str, to: str, kind: EdgeKind = EdgeKind.run) -> NetEdge:
        tag = {
            ServiceType.coldWater: "cw",
            ServiceType.drainage: "dr",
            ServiceType.vent: "vt",
            ServiceType.rainwater: "rw",
        }.get(svc, svc.name)
        return NetEdge(id=f"e_{tag}_{frm}_{to}", from_id=frm, to_id=to, service=svc, kind=kind)

    rt = (350.0, -50.0)
    a1 = (250.0, -50.0)
    b1 = (100.0, -50.0)
    d1 = (0.0, 25.0)
    wc1 = on_circles(b1, px(1.0), d1, px(1.5), (60.0, -20.0))
    lav1 = on_circles(b1, px(1.5), d1, px(1.5), (25.0, -46.0))
    sh1 = on_circles(b1, px(2.0), d1, px(1.5), (72.0, 46.0))
    rd = (600.0, 300.0)
    rw1 = (650.0, 300.0)

    a0 = (250.0, -50.0)
    b0 = (50.0, -50.0)
    c0 = (50.0, 100.0)
    ks0 = (0.0, 100.0)
    hb0 = (300.0, 100.0)
    d0 = (0.0, 0.0)
    out = (-300.0, 0.0)
    wc0 = on_circles(b0, px(1.0), d0, px(1.5), (6.5, -74.7))
    lav0 = on_circles(b0, px(1.5), d0, px(1.5), (71.8, 21.8))
    sh0 = on_circles(b0, px(2.0), d0, px(1.5), (-49.8, -56.1))
    rw0 = (650.0, 300.0)
    rwout = (650.0, 500.0)

    nodes = [
        node("RT", rt, floor=1, component=NodeComponent.roofTank),
        node("A1", a1, floor=1),
        node("B1", b1, floor=1),
        fix("WC1", wc1, PlumbingFixture.waterClosetFlushTank, floor=1),
        fix("LAV1", lav1, PlumbingFixture.lavatory, floor=1),
        fix("SH1", sh1, PlumbingFixture.shower, floor=1),
        node("D1", d1, floor=1),
        node("VTR", d1, floor=1),
        node("RD", rd, floor=1, component=NodeComponent.roofDrain, roof_area_m2=60.0),
        node("RW1", rw1, floor=1),
        node("A0", a0, floor=0),
        node("B0", b0, floor=0),
        fix("WC0", wc0, PlumbingFixture.waterClosetFlushTank, floor=0),
        fix("LAV0", lav0, PlumbingFixture.lavatory, floor=0),
        fix("SH0", sh0, PlumbingFixture.shower, floor=0),
        node("C0", c0, floor=0),
        fix("KS0", ks0, PlumbingFixture.kitchenSink, floor=0),
        fix("HB0", hb0, PlumbingFixture.hoseBibb, floor=0),
        node("D0", d0, floor=0),
        node("OUT", out, floor=0),
        node("RW0", rw0, floor=0),
        node("RWOUT", rwout, floor=0),
    ]
    cw, dr, rw = ServiceType.coldWater, ServiceType.drainage, ServiceType.rainwater
    edges = [
        edge(cw, "RT", "A1"),
        edge(cw, "A1", "B1"),
        edge(cw, "B1", "WC1"),
        edge(cw, "B1", "LAV1"),
        edge(cw, "B1", "SH1"),
        edge(cw, "A1", "A0", kind=EdgeKind.riser),
        edge(cw, "A0", "B0"),
        edge(cw, "B0", "WC0"),
        edge(cw, "B0", "LAV0"),
        edge(cw, "B0", "SH0"),
        edge(cw, "B0", "C0"),
        edge(cw, "C0", "KS0"),
        edge(cw, "C0", "HB0"),
        edge(dr, "WC1", "D1"),
        edge(dr, "LAV1", "D1"),
        edge(dr, "SH1", "D1"),
        edge(dr, "D1", "D0", kind=EdgeKind.riser),
        edge(dr, "WC0", "D0"),
        edge(dr, "LAV0", "D0"),
        edge(dr, "SH0", "D0"),
        edge(dr, "KS0", "D0"),
        edge(dr, "D0", "OUT"),
        edge(ServiceType.vent, "D1", "VTR", kind=EdgeKind.riser),
        edge(rw, "RD", "RW1"),
        edge(rw, "RW1", "RW0", kind=EdgeKind.riser),
        edge(rw, "RW0", "RWOUT"),
    ]
    return ProjectDocument(
        version=base.version,
        project_name="House Diagonal",
        floors=base.floors,
        ground_index=base.ground_index,
        mounting=base.mounting,
        calibrations=base.calibrations,
        sheets=base.sheets,
        network=Network(nodes=nodes, edges=edges),
        sheet_floors=base.sheet_floors,
        settings=base.settings,
    )


# ── run_straighten tests ────────────────────────────────────────────────────


def test_run_squareness_classifications():
    net = Network(
        nodes=[
            _n("A", 0, 0),
            _n("B", 100, 0),
            _n("C", 100, 100),
            _n("D", 140, 120),
            _n("E", 0, 0, floor=1),
            _n("F", 10, 20, sheet_id="s2"),
        ],
        edges=[
            _cw("ax", "A", "B"),
            _cw("diag", "A", "C"),
            _cw("off", "A", "D"),
            _cw("riser", "A", "E", kind=EdgeKind.riser),
            _cw("cross_floor", "A", "E"),
            _cw("cross_sheet", "A", "F"),
            _cw("zero", "A", "A"),
        ],
    )
    assert run_squareness(net.edge_by_id("ax"), net) == RunSquareness.axis
    assert run_squareness(net.edge_by_id("diag"), net) == RunSquareness.diagonal45
    assert run_squareness(net.edge_by_id("off"), net) == RunSquareness.offSquare
    assert run_squareness(net.edge_by_id("riser"), net) == RunSquareness.degenerate
    assert run_squareness(net.edge_by_id("cross_floor"), net) == RunSquareness.degenerate
    assert run_squareness(net.edge_by_id("cross_sheet"), net) == RunSquareness.degenerate
    assert run_squareness(net.edge_by_id("zero"), net) == RunSquareness.degenerate
    assert off_square_run_ids(net) == ["off"]


def test_straighten_tee_and_branch_idempotent_and_orientation_preserving():
    bld = BuildingLevels([Floor("L0", Length(4.0))])
    for rev in (False, True):
        before = _tee_and_branch(reversed_branch=rev)
        plan = plan_straighten_runs(before, edge_ids={e.id for e in before.edges})
        assert len(plan.runs) == 1
        assert plan.runs[0].edge_id == "b"
        assert (plan.runs[0].bend_x, plan.runs[0].bend_y) == (0.0, 40.0)
        assert plan.runs[0].kind == StraightenRoute.verticalFirst
        assert plan.runs[0].is_45 is False

        after = apply_straighten_plan(before, plan, building=bld)
        assert len(after.nodes) == len(before.nodes) + 1
        assert len(after.edges) == len(before.edges) + 1
        k = next(n for n in after.nodes if before.node_by_id(n.id) is None)
        assert (k.x, k.y) == (0.0, 40.0)
        assert k.mount_height is None and k.elevation is None
        assert is_bend_node(after, k.id) and bend_turns(after, k.id)

        b = after.edge_by_id("b")
        assert b is not None
        assert (b.from_id, b.to_id) == (("F", k.id) if rev else (k.id, "F"))
        clone = next(e for e in after.edges if before.edge_by_id(e.id) is None)
        assert (clone.from_id, clone.to_id) == ((k.id, "T") if rev else ("T", k.id))
        assert clone.pipe_product == PipeProduct.pprPn16
        assert clone.size_override == Diameter.mm(20.0)
        assert run_vertical_leg(clone, after, building=bld).meters == pytest.approx(0.0)
        assert run_vertical_leg(b, after, building=bld).meters == pytest.approx(2.6)

        # Idempotent
        assert off_square_run_ids(after) == []
        second = plan_straighten_runs(after)
        assert second.is_empty
        assert apply_straighten_plan(after, second, building=bld) is after


def test_straighten_shuffle_and_id_rename_invariance():
    base = _tee_and_branch()
    plan0 = plan_straighten_runs(base)
    assert len(plan0.runs) == 1
    expected_bend = (plan0.runs[0].bend_x, plan0.runs[0].bend_y)

    rng = random.Random(42)
    for trial in range(5):
        node_map = {n.id: f"rn_{trial}_{i}" for i, n in enumerate(base.nodes)}
        nodes = [
            NetNode(
                id=node_map[n.id],
                sheet_id=n.sheet_id,
                x=n.x,
                y=n.y,
                floor_index=n.floor_index,
                role=n.role,
                fixture=n.fixture,
            )
            for n in base.nodes
        ]
        edges = [
            NetEdge(
                id=f"re_{trial}_{i}",
                from_id=node_map[e.from_id],
                to_id=node_map[e.to_id],
                service=e.service,
                kind=e.kind,
            )
            for i, e in enumerate(base.edges)
        ]
        rng.shuffle(nodes)
        rng.shuffle(edges)
        shuffled = Network(nodes=nodes, edges=edges)
        p = plan_straighten_runs(shuffled)
        assert len(p.runs) == 1
        assert (p.runs[0].bend_x, p.runs[0].bend_y) == expected_bend


def test_straighten_locked_shallow_duplicate_and_45_knee():
    # Locked + shallow + duplicate
    net = Network(
        nodes=[_n("A", 0, 0), _lav("B", 100, 4.5), _n("C", 200, 0), _n("D", 250, 30)],
        edges=[
            _cw("ab", "A", "B"),
            _cw("cd1", "C", "D"),
            _cw("cd2", "D", "C"),
        ],
    )
    p = plan_straighten_runs(
        net,
        min_leg_px_of=lambda _sid: straighten_min_leg_px(ScaleCalibration(0.02)),  # 5 px
    )
    assert p.skipped["ab"] == StraightenSkip.tooShallow
    assert p.skipped["cd1"] == StraightenSkip.duplicate
    assert p.skipped["cd2"] == StraightenSkip.duplicate
    assert p.is_empty

    p_locked = plan_straighten_runs(net, locked_services={ServiceType.coldWater})
    assert p_locked.skipped == {
        "ab": StraightenSkip.locked,
        "cd1": StraightenSkip.locked,
        "cd2": StraightenSkip.locked,
    }

    # Crowded node -> 45-deg knee when allow_45=True, noClearRoute when allow_45=False
    crowded = Network(
        nodes=[
            _n("A", 100, 100),
            _n("B", 200, 140),
            _n("E", 130, 100),
            _n("W", 70, 100),
            _n("N", 100, 70),
            _n("S", 100, 130),
        ],
        edges=[
            _cw("ab", "A", "B"),
            _cw("e", "A", "E"),
            _cw("w", "A", "W"),
            _cw("n", "A", "N"),
            _cw("s", "A", "S"),
        ],
    )
    p45 = plan_straighten_runs(crowded, edge_ids={"ab"}, allow_45=True)
    assert len(p45.runs) == 1
    assert p45.runs[0].is_45 is True
    assert p45.knee_45_count == 1

    p90 = plan_straighten_runs(crowded, edge_ids={"ab"}, allow_45=False)
    assert p90.is_empty
    assert p90.skipped["ab"] == StraightenSkip.noClearRoute


def test_straighten_house_diagonal_matches_dart_round_l6():
    doc = _build_diagonal_house_doc()
    assert set(off_square_run_ids(doc.network)) == {
        "e_cw_B1_WC1",
        "e_cw_B1_LAV1",
        "e_cw_B1_SH1",
        "e_cw_B0_WC0",
        "e_cw_B0_LAV0",
        "e_cw_B0_SH0",
        "e_dr_WC1_D1",
        "e_dr_LAV1_D1",
        "e_dr_SH1_D1",
        "e_dr_WC0_D0",
        "e_dr_LAV0_D0",
        "e_dr_SH0_D0",
    }

    res = straighten_sheet_runs(doc, sheet_id=None, allow_45=True, preview=False)
    plan = res.plan
    assert {r.edge_id for r in plan.runs} == {
        "e_cw_B1_WC1",
        "e_cw_B0_WC0",
        "e_cw_B0_LAV0",
        "e_cw_B0_SH0",
        "e_dr_WC1_D1",
        "e_dr_LAV1_D1",
        "e_dr_SH1_D1",
        "e_dr_WC0_D0",
        "e_dr_LAV0_D0",
        "e_dr_SH0_D0",
    }
    assert plan.skipped == {
        "e_cw_B1_LAV1": StraightenSkip.tooShallow,
        "e_cw_B1_SH1": StraightenSkip.noClearRoute,
    }
    assert {r.edge_id for r in plan.runs if r.is_45} == {"e_cw_B0_LAV0", "e_dr_LAV0_D0"}
    assert plan.knee_45_count == 2

    after = res.document.network
    for n in doc.network.nodes:
        assert after.node_by_id(n.id) == n
    assert len(after.nodes) == len(doc.network.nodes) + 10
    assert len(after.edges) == len(doc.network.edges) + 10
    assert set(off_square_run_ids(after)) == {"e_cw_B1_LAV1", "e_cw_B1_SH1"}

    # Re-running straighten is idempotent (0 new bends planned)
    again = straighten_sheet_runs(res.document, sheet_id=None, allow_45=True, preview=False)
    assert again.plan.is_empty
    assert again.document.network == after


def test_flip_elbow_toggles_and_refuses_blocked_corner():
    bld = BuildingLevels([Floor("L0", Length(4.0))])
    base = Network(nodes=[_n("A", 0, 0), _lav("B", 100, 40)], edges=[_cw("ab", "A", "B")])
    straight = apply_straighten_plan(base, plan_straighten_runs(base), building=bld)
    k = next(n for n in straight.nodes if n.id not in ("A", "B"))
    assert (k.x, k.y) == (100.0, 0.0)

    flipped = flip_elbow(straight, k.id, building=bld)
    assert flipped is not None
    fk = flipped.node_by_id(k.id)
    assert fk is not None and (fk.x, fk.y) == (0.0, 40.0)
    assert flipped.edges == straight.edges

    back = flip_elbow(flipped, k.id, building=bld)
    assert back is not None
    bk = back.node_by_id(k.id)
    assert bk is not None and (bk.x, bk.y) == (100.0, 0.0)

    # Blocked opposite corner on tee_and_branch (100, 0 lies on T-E)
    tb = _tee_and_branch()
    tb_straight = apply_straighten_plan(tb, plan_straighten_runs(tb), building=bld)
    tb_k = next(n for n in tb_straight.nodes if n.id not in ("W", "T", "E", "F"))
    assert flip_elbow(tb_straight, tb_k.id, building=bld) is None
    assert flip_elbow(tb_straight, "T", building=bld) is None
    assert flip_elbow(tb_straight, "nope", building=bld) is None

    # Levelled bend preserves mount_height through flip
    plant = Network(
        nodes=[
            _n("P", 0, 0, component=NodeComponent.pump),
            _n("G", 100, 40, component=NodeComponent.groundTank),
        ],
        edges=[_cw("pg", "P", "G")],
    )
    p_straight = apply_straighten_plan(plant, plan_straighten_runs(plant), building=bld)
    pk = next(n for n in p_straight.nodes if n.id not in ("P", "G"))
    assert pk.mount_height is not None and pk.mount_height.meters == pytest.approx(0.0)
    p_flipped = flip_elbow(p_straight, pk.id, building=bld)
    assert p_flipped is not None
    assert p_flipped.node_by_id(pk.id).mount_height.meters == pytest.approx(0.0)


# ── mep_actions: auto_place & duplicate_floor ───────────────────────────────


def test_auto_place_room_terminals_idempotent_nested_and_extract():
    doc = ProjectDocument(
        project_name="HVAC Rooms",
        floors=[Floor("L1", Length(3.5))],
        calibrations={"s1": ScaleCalibration(0.05)},
        sheets=[Sheet(id="s1", name="L1", page_index=0, size_px=Size2D(1000, 800))],
        sheet_floors={"s1": 0},
        network=Network(nodes=[], edges=[]),
        rooms=[
            RoomArea(
                id="rm_office",
                sheet_id="s1",
                floor_index=0,
                ax=0.0,
                ay=0.0,
                bx=400.0,
                by=400.0,
                room_type=RoomType.office,
                name="Open Office",
            ),
            RoomArea(
                id="rm_wc",
                sheet_id="s1",
                floor_index=0,
                ax=0.0,
                ay=0.0,
                bx=100.0,
                by=100.0,
                room_type=RoomType.toilet,
                name="Toilet",
            ),
        ],
    )
    r1 = auto_place_room_terminals(doc, "rm_office")
    assert r1.supply_count >= 1
    assert r1.return_count >= 1
    assert r1.exhaust_count == 0
    assert len(r1.placed_node_ids) == r1.supply_count

    r2 = auto_place_room_terminals(r1.document, "rm_wc")
    assert r2.supply_count == 0
    assert r2.return_count == 0
    assert r2.exhaust_count >= 1
    assert len(r2.placed_node_ids) == r2.exhaust_count

    # Re-running office does not duplicate office diffusers AND preserves toilet exhaust grilles
    r3 = auto_place_room_terminals(r2.document, "rm_office")
    nodes = r3.document.network.nodes
    supply_nodes = [n for n in nodes if n.component == NodeComponent.supplyDiffuser]
    exhaust_nodes = [n for n in nodes if n.component == NodeComponent.exhaustGrille]
    assert len(supply_nodes) == r1.supply_count
    assert len(exhaust_nodes) == r2.exhaust_count


def test_duplicate_floor_network_excludes_risers_and_copies_loose_equipment():
    doc = ProjectDocument(
        project_name="Two Floors",
        floors=[Floor("L1", Length(3.5)), Floor("L2", Length(3.5))],
        calibrations={"s1": ScaleCalibration(0.02), "s2": ScaleCalibration(0.02)},
        sheets=[
            Sheet(id="s1", name="L1", page_index=0, size_px=Size2D(1000, 800)),
            Sheet(id="s2", name="L2", page_index=1, size_px=Size2D(1000, 800)),
        ],
        sheet_floors={"s1": 0, "s2": 1},
        network=Network(
            nodes=[
                _n("M1", 100, 100, sheet_id="s1", floor=0),
                _lav("F1", 200, 100, sheet_id="s1", floor=0),
                _n("LOOSE", 300, 150, sheet_id="s1", floor=0, component=NodeComponent.fireExtinguisher),
                _n("M2", 100, 100, sheet_id="s2", floor=1),
            ],
            edges=[
                _cw("run1", "M1", "F1", pipe_product=PipeProduct.pprPn16, size_override=Diameter.mm(25.0)),
                _cw("riser1", "M1", "M2", kind=EdgeKind.riser),
            ],
        ),
        rooms=[
            RoomArea(id="rm1", sheet_id="s1", floor_index=0, ax=50, ay=50, bx=250, by=250, name="Office L1"),
        ],
    )
    res = duplicate_floor_network(doc, 0, 1, "s2")
    assert res.copied_nodes == 3  # M1, F1, LOOSE
    assert res.copied_edges == 1  # run1 only (riser1 excluded)
    assert res.copied_rooms == 1
    net = res.document.network
    l2_edges = [
        e for e in net.edges
        if (net.node_by_id(e.from_id).floor_index == 1 and net.node_by_id(e.to_id).floor_index == 1)
    ]
    assert len(l2_edges) == 1
    assert l2_edges[0].pipe_product == PipeProduct.pprPn16
    assert l2_edges[0].size_override == Diameter.mm(25.0)
    assert len(res.document.rooms) == 2
    assert any(r.floor_index == 1 and r.sheet_id == "s2" for r in res.document.rooms)


# ── FastAPI action endpoints ────────────────────────────────────────────────


@pytest.fixture
def ws(tmp_path, monkeypatch):
    import pdf_fixtures as pymupdf

    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    (tmp_path / "p1" / "source").mkdir(parents=True)
    (tmp_path / "p1" / "project.json").write_text(json.dumps({"id": "p1", "name": "Actions Test"}))
    pdf = pymupdf.open()
    pdf.new_page(width=600.0, height=400.0)
    pdf.new_page(width=600.0, height=400.0)
    pdf.save(tmp_path / "p1" / "source" / SHEET)
    ann = {
        "schema": "spline.takeoff_canvas.v1",
        "project_id": "p1",
        "rev": 1,
        "sheets": [{"sheet_id": SHEET, "units_per_px": 0.05}],
        "conditions": [],
        "shapes": [],
    }
    (tmp_path / "p1" / "takeoff_canvas").mkdir(parents=True)
    (tmp_path / "p1" / "takeoff_canvas" / "annotations.json").write_text(json.dumps(ann))
    return TestClient(main.app), tmp_path


def test_api_actions_straighten_auto_place_and_duplicate_floor(ws):
    c, _ = ws
    mep = "/api/projects/p1/mep"
    assert c.get(mep).status_code == 200

    # Put a 2-floor model with an off-square run and an HVAC office room
    r_put = c.put(
        mep,
        json={
            "expected_rev": 1,
            "building": {
                "floors": [{"name": "L1", "height_m": 3.5}, {"name": "L2", "height_m": 3.5}],
                "calibrations": {SHEET: 0.02, "s2": 0.02},
                "sheetFloors": {SHEET: 0, "s2": 1},
            },
            "network": {
                "nodes": [
                    {"id": "A", "sheetId": SHEET, "x": 100.0, "y": 100.0, "floor": 0, "role": "main"},
                    {"id": "B", "sheetId": SHEET, "x": 200.0, "y": 140.0, "floor": 0, "role": "fixture", "fixture": "lavatory"},
                ],
                "edges": [
                    {"id": "e1", "from": "A", "to": "B", "service": "coldWater", "kind": "run"},
                ],
            },
            "rooms": [
                {
                    "id": "rm1",
                    "sheetId": SHEET,
                    "floor": 0,
                    "ax": 50.0,
                    "ay": 50.0,
                    "bx": 450.0,
                    "by": 350.0,
                    "roomType": "office",
                    "ceiling_m": 3.0,
                    "name": "Office 1",
                }
            ],
        },
    )
    assert r_put.status_code == 200, r_put.text
    rev = r_put.json()["rev"]

    # 1. Straighten preview (no rev bump)
    prev = c.post(f"{mep}/actions/straighten", json={"sheet_id": SHEET, "preview": True})
    assert prev.status_code == 200, prev.text
    pb = prev.json()
    assert pb["preview"] is True and pb["applied"] is False and pb["rev"] == rev
    assert pb["added_elbows"] == 1
    assert pb["added_meters"] > 0
    assert pb["runs"][0]["edge_id"] == "e1"

    # Stale expected_rev -> 409
    assert c.post(f"{mep}/actions/straighten", json={"sheet_id": SHEET, "preview": False, "expected_rev": 99}).status_code == 409

    # Apply straighten
    app = c.post(f"{mep}/actions/straighten", json={"sheet_id": SHEET, "preview": False, "expected_rev": rev})
    assert app.status_code == 200, app.text
    ab = app.json()
    assert ab["applied"] is True and ab["rev"] == rev + 1
    assert ab["summary"]["edges"] == 2 and ab["summary"]["nodes"] == 3
    rev = ab["rev"]

    # Idempotent re-apply does not bump rev
    app2 = c.post(f"{mep}/actions/straighten", json={"sheet_id": SHEET, "preview": False})
    assert app2.status_code == 200
    assert app2.json()["applied"] is False and app2.json()["rev"] == rev

    # 2. Auto-place room terminals
    assert c.post(f"{mep}/actions/auto-place-terminals", json={"room_id": "missing"}).status_code == 404
    ap = c.post(f"{mep}/actions/auto-place-terminals", json={"room_id": "rm1", "expected_rev": rev})
    assert ap.status_code == 200, ap.text
    apb = ap.json()
    assert apb["supply_count"] >= 1 and apb["return_count"] >= 1
    assert apb["rev"] == rev + 1
    rev = apb["rev"]

    # 3. Duplicate floor 0 -> 1
    assert c.post(f"{mep}/actions/duplicate-floor", json={"from_floor": 0, "to_floor": 9}).status_code == 422
    df = c.post(
        f"{mep}/actions/duplicate-floor",
        json={"from_floor": 0, "to_floor": 1, "to_sheet_id": "s2", "expected_rev": rev},
    )
    assert df.status_code == 200, df.text
    dfb = df.json()
    assert dfb["copied_edges"] == 2 and dfb["copied_rooms"] == 1
    assert dfb["copied_nodes"] == 3 + apb["supply_count"] + apb["return_count"]
    assert dfb["rev"] == rev + 1
