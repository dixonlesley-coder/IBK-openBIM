"""Comprehensive unit tests for MEP Network Graph, Solvers, and `.mechx` Document Schema.

Covers all 10 network modules (`network`, `run_chain`, `oriented_paths`, `biconnected`,
`hardy_cross`, `pressure_solve`, `hot_water_pressure`, `duct_static`, `zoning`,
`connectivity`) and `document` (`schema`, `mechx_import`), plus golden `.mechx.json`
oracle fixture round-trip & geometry/elevation parity checks.
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

import pytest

from mep_engine.document import (
    AirEquipmentKind,
    Brightness,
    DesignSettings,
    DocumentControl,
    DrawingLanguage,
    DxfBounds,
    ElectricalProjectContainer,
    FireHazardClass,
    IssueAck,
    Measurement,
    ProjectDocument,
    ProjectDocumentException,
    ReferenceLine,
    RoomArea,
    SavedAssembly,
    Sheet,
    Size2D,
    TankArea,
    TankMaterial,
    TypicalDetail,
    TypicalDetailMode,
    ViewportTransform,
    decode_mechx,
    encode_mechx,
    load_mechx_file,
    room_served_by_drawn_air,
    room_terminal_owner_of,
    room_unit_owner_id,
    save_mechx_file,
)
from mep_engine.geometry import (
    BuildingLevels,
    Floor,
    GridFamily,
    GridLine,
    MountingHeights,
    ScaleCalibration,
)
from mep_engine.hydraulics import (
    head_from_pressure,
    head_loss_hazen_williams,
    minor_loss_head,
    pressure_from_head,
    velocity_from_flow,
)
from mep_engine.network import (
    AdjacencyLink,
    DownfeedSolution,
    EdgeKind,
    FlowRegime,
    HotWaterField,
    JunctionFitting,
    NetEdge,
    NetNode,
    Network,
    NetworkDefectKind,
    NetworkElementDefectKind,
    NodeComponent,
    NodeRole,
    Point2D,
    PressureSolution,
    PressureZone,
    ServiceType,
    assumed_pump_source_elevation,
    balance_flows,
    bend_node_between,
    bend_turns,
    chain_head_by_edge,
    chain_head_edge_id,
    compute_downfeed_zones,
    contract_bend_chains,
    cycle_blocks,
    default_prv_setpoint,
    displayed_node_elevation,
    downfeed_over_pressure,
    downfeed_source_rank,
    downfeed_tank_regions,
    downfeed_zone_statics,
    draw_order_compare,
    edge_blocks_export_as_zero_length,
    edge_length,
    gravity_riser_end_elevation,
    hardy_cross,
    hot_water_heaters,
    hot_water_node_ids_of,
    is_air_open_boundary_leaf,
    is_bend_node,
    max_zone_height_metres,
    merge_hot_water_downfeed,
    merge_hot_water_field,
    merge_least_residual,
    merge_worst_static,
    natural_id_compare,
    neighbours_through_bends,
    network_connectivity_defects,
    network_element_defects,
    node_carries_content,
    node_elevation,
    oriented_path_cost,
    pipe_ends_by_edge,
    prv_held_nodes,
    prv_inlet_owed_pressure,
    run_bend_chains,
    run_pixel_length,
    run_vertical_leg,
    solve_downfeed,
    solve_duct_static,
    solve_hot_water_from_heaters,
    solve_pressurized,
    upfeed_over_pressure,
)
from mep_engine.sizing._types import DuctShape, DuctSizingMethod, EdgeSizing
from mep_engine.sizing.duct_sizing import duct_fitting_loss_pa, duct_friction_pa_per_metre
from mep_engine.standards import (
    CustomFixture,
    DuctProduct,
    Occupancy,
    PipeMaterial,
    PipeProduct,
    PlumbingFixture,
    Revision,
    RoomType,
    SniProfile,
    duct_roughness_for,
    hazen_williams_c_for,
)
from mep_engine.units import Diameter, FlowRate, Head, Length, Pressure, Velocity


# ===========================================================================
# 1. network.py — Enums, Point2D, z_offset_m, Elevations & Lengths
# ===========================================================================


class TestNetworkModelAndElevations:
    BUILDING = BuildingLevels(
        [
            Floor("Ground", Length(4.0)),
            Floor("Level 1", Length(3.5)),
            Floor("Level 2", Length(3.5)),
        ]
    )

    def test_service_regimes_and_enum_indices(self) -> None:
        assert ServiceType.coldWater == "coldWater"
        assert ServiceType.coldWater.index == 0
        assert ServiceType.fireHydrant.index == 9
        assert ServiceType.coldWater.regime == FlowRegime.pressurized
        assert ServiceType.fireSprinkler.regime == FlowRegime.pressurized
        assert ServiceType.drainage.regime == FlowRegime.gravity
        assert ServiceType.vent.regime == FlowRegime.gravity
        assert ServiceType.rainwater.regime == FlowRegime.gravity
        assert ServiceType.duct.regime == FlowRegime.air
        assert ServiceType.duct.is_air and ServiceType.duct.isAir
        assert not ServiceType.duct.is_extract_air
        assert ServiceType.returnAir.is_extract_air and ServiceType.returnAir.isExtractAir
        assert ServiceType.exhaust.is_extract_air

    def test_point2d_and_dual_casing_on_net_node_and_edge(self) -> None:
        p = Point2D(12.5, 34.0)
        assert p.dx == 12.5 and p.x == 12.5
        assert p.dy == 34.0 and p.y == 34.0

        n_pos = NetNode(id="n1", sheetId="s1", position=p, floorIndex=1)
        assert n_pos.x == 12.5 and n_pos.y == 34.0
        assert n_pos.position == p
        assert n_pos.sheet_id == "s1" and n_pos.sheetId == "s1"
        assert n_pos.floor_index == 1 and n_pos.floorIndex == 1
        assert n_pos.z_offset_m == 0.0 and n_pos.zOffsetM == 0.0

        e = NetEdge(
            id="e1",
            fromId="a",
            toId="b",
            service=ServiceType.coldWater,
            kind=EdgeKind.riser,
            pipeProduct=PipeProduct.pprPn16,
            sizeOverride=Diameter(0.05),
        )
        assert e.from_id == "a" and e.fromId == "a"
        assert e.to_id == "b" and e.toId == "b"
        assert e.pipe_product == PipeProduct.pprPn16
        assert e.size_override == Diameter(0.05)

        moved = e.copyWith(fromId="x", toId="y", ductProduct=DuctProduct.bjls)
        assert moved.from_id == "x" and moved.to_id == "y"
        assert moved.pipe_product == PipeProduct.pprPn16
        assert moved.duct_product == DuctProduct.bjls

        cleared = moved.copy_with(
            clear_pipe_product=True,
            clearDuctProduct=True,
            clear_size_override=True,
        )
        assert cleared.pipe_product is None
        assert cleared.duct_product is None
        assert cleared.size_override is None

    def test_edge_lengths_and_node_elevations(self) -> None:
        net = Network(
            nodes=[
                NetNode(id="a", sheetId="s1", x=0, y=0, floorIndex=0),
                NetNode(id="b", sheetId="s1", x=300, y=400, floorIndex=0),
                NetNode(id="c", sheetId="s3", x=10, y=10, floorIndex=2),
            ],
            edges=[
                NetEdge(id="e1", fromId="a", toId="b", service=ServiceType.coldWater),
                NetEdge(
                    id="r1",
                    fromId="a",
                    toId="c",
                    service=ServiceType.coldWater,
                    kind=EdgeKind.riser,
                ),
            ],
        )
        calib = {"s1": ScaleCalibration(0.01)}
        assert math.isclose(run_pixel_length(net.edges[0], net), 500.0, abs_tol=1e-9)
        assert math.isclose(
            edge_length(
                net.edges[0], net, calibrationBySheet=calib, building=self.BUILDING
            ).meters,
            5.0,
            abs_tol=1e-9,
        )
        # Riser spans ceiling(0)=3.7 -> ceiling(2)=10.7 => 7.0 m
        assert math.isclose(
            edge_length(
                net.edges[1], net, calibration_by_sheet=calib, building=self.BUILDING
            ).meters,
            7.0,
            abs_tol=1e-9,
        )
        assert run_pixel_length(net.edges[1], net) == 0.0
        # Uncalibrated run -> 0 m
        assert (
            edge_length(
                net.edges[0], net, calibration_by_sheet={}, building=self.BUILDING
            ).meters
            == 0.0
        )

    def test_z_offset_m_additive_3d_gizmo_elevation(self) -> None:
        base_node = NetNode(id="n", sheetId="s1", x=0, y=0, floorIndex=1)
        gizmo_node = base_node.copy_with(z_offset_m=0.45)
        assert math.isclose(node_elevation(base_node, self.BUILDING).meters, 7.2, abs_tol=1e-12)
        assert math.isclose(
            node_elevation(gizmo_node, self.BUILDING).meters, 7.65, abs_tol=1e-12
        )

    def test_component_roles_elevations_and_gravity_riser_datums(self) -> None:
        assert len(list(NodeComponent)) == 39
        for c in NodeComponent:
            assert c.label
        assert NodeComponent.pump.role == NodeRole.plant
        assert NodeComponent.waterHeater.role == NodeRole.plant
        assert NodeComponent.gateValve.minorLossK == 0.2
        assert NodeComponent.vavBox.airLossC == 1.5
        assert NodeComponent.pump.isElectricalLoad
        assert not NodeComponent.roofTank.isElectricalLoad

        # Round 71: roofTank below top storey sits on its own floor surface (4.0 m)
        break_rt = NetNode(
            id="bt",
            sheetId="s1",
            x=0,
            y=0,
            floorIndex=1,
            role=NodeRole.plant,
            component=NodeComponent.roofTank,
        )
        top_rt = break_rt.copy_with(floor_index=2)
        assert math.isclose(node_elevation(break_rt, self.BUILDING).meters, 4.0, abs_tol=1e-9)
        assert math.isclose(node_elevation(top_rt, self.BUILDING).meters, 11.0, abs_tol=1e-9)

        # Round 22 & M1: top-storey bare vent junction reads roof (11.0 m), UNLESS also on drainage
        top_j = NetNode(id="vj", sheetId="s1", x=0, y=0, floorIndex=2)
        bot_j = NetNode(id="vj0", sheetId="s1", x=0, y=0, floorIndex=0)
        vent_only_net = Network(
            nodes=[bot_j, top_j],
            edges=[
                NetEdge(
                    id="vr",
                    fromId="vj0",
                    toId="vj",
                    service=ServiceType.vent,
                    kind=EdgeKind.riser,
                )
            ],
        )
        assert math.isclose(
            gravity_riser_end_elevation(
                top_j, self.BUILDING, None, ServiceType.vent, vent_only_net
            ).meters,
            11.0,
            abs_tol=1e-9,
        )
        mixed_net = Network(
            nodes=[bot_j, top_j],
            edges=[
                *vent_only_net.edges,
                NetEdge(
                    id="dr",
                    fromId="vj0",
                    toId="vj",
                    service=ServiceType.drainage,
                    kind=EdgeKind.riser,
                ),
            ],
        )
        # Under-slab of floor 2 = ceiling of floor 1 = 4.0 + 3.5 - 0.3 = 7.2 m
        assert math.isclose(
            gravity_riser_end_elevation(
                top_j, self.BUILDING, None, ServiceType.vent, mixed_net
            ).meters,
            7.2,
            abs_tol=1e-9,
        )
        assert math.isclose(
            displayed_node_elevation(mixed_net, top_j, self.BUILDING).meters,
            7.2,
            abs_tol=1e-9,
        )

    def test_natural_id_and_draw_order_compare_and_zero_length_guard(self) -> None:
        assert natural_id_compare("n9", "n10") < 0
        assert natural_id_compare("n1", "n01") < 0
        a = NetNode(id="n10", sheetId="s1", x=0, y=0, floorIndex=0, tagNo=1)
        b = NetNode(id="n2", sheetId="s1", x=0, y=0, floorIndex=0, tagNo=2)
        assert draw_order_compare(a, b) < 0

        # D7: 0 px splice on a calibrated sheet does NOT block export, uncalibrated does
        n1 = NetNode(id="p1", sheetId="s1", x=50, y=50, floorIndex=0)
        n2 = NetNode(id="p2", sheetId="s1", x=50, y=50, floorIndex=0)
        splice = NetEdge(id="sp", fromId="p1", toId="p2", service=ServiceType.coldWater)
        snet = Network(nodes=[n1, n2], edges=[splice])
        assert not edge_blocks_export_as_zero_length(
            splice,
            snet,
            calibration_by_sheet={"s1": ScaleCalibration(0.01)},
            building=self.BUILDING,
        )
        assert edge_blocks_export_as_zero_length(
            splice,
            snet,
            calibration_by_sheet={},
            building=self.BUILDING,
        )

        # Round 54: downfeed_source_rank ranks roofTank (0) < cold plant (1) < heater on hotWater (2)
        rt = NetNode(
            id="rt",
            sheetId="s1",
            x=0,
            y=0,
            floorIndex=2,
            role=NodeRole.plant,
            component=NodeComponent.roofTank,
        )
        wh = NetNode(id="wh", sheetId="s1", x=0, y=0, floorIndex=2, role=NodeRole.plant)
        hw_net = Network(
            nodes=[rt, wh],
            edges=[NetEdge(id="h1", fromId="wh", toId="rt", service=ServiceType.hotWater)],
        )
        hw_ids = hot_water_node_ids_of(hw_net)
        assert downfeed_source_rank(rt, hw_ids) == 0
        assert downfeed_source_rank(wh, hw_ids) == 2


# ===========================================================================
# 2. run_chain.py — Bend Detection, Chains, ULP Leveling & Contraction
# ===========================================================================


class TestRunChain:
    B1 = BuildingLevels([Floor("L1", Length(4.0))])
    M = MountingHeights()

    @staticmethod
    def _n(
        nid: str,
        x: float,
        y: float,
        *,
        role: NodeRole = NodeRole.main,
        component: NodeComponent | None = None,
        fixture: PlumbingFixture | None = None,
        mount_height: Length | None = None,
    ) -> NetNode:
        return NetNode(
            id=nid,
            sheet_id="s",
            x=x,
            y=y,
            floor_index=0,
            role=role,
            component=component,
            fixture=fixture,
            mount_height=mount_height,
        )

    @staticmethod
    def _e(
        eid: str,
        a: str,
        b: str,
        s: ServiceType = ServiceType.coldWater,
        kind: EdgeKind = EdgeKind.run,
    ) -> NetEdge:
        return NetEdge(id=eid, from_id=a, to_id=b, service=s, kind=kind)

    def test_is_bend_node_and_bend_turns(self) -> None:
        net = Network(
            nodes=[
                self._n("T", 0, 0),
                self._n("K", 100, 0),
                self._n("F", 100, 100, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
                self._n("X", 0, 100),
                self._n("V", 200, 0, component=NodeComponent.gateValve),
                self._n("W", 300, 0),
                self._n("L", 300, 100, mount_height=Length(1.0)),
                self._n("M", 400, 100),
            ],
            edges=[
                self._e("a", "T", "K"),
                self._e("b", "K", "F"),
                self._e("c", "T", "X"),
                self._e("d", "T", "V"),
                self._e("f", "V", "W"),
                self._e("g", "W", "L"),
                self._e("h", "L", "M"),
            ],
        )
        assert is_bend_node(net, "K")
        assert bend_turns(net, "K")
        assert not is_bend_node(net, "T")
        assert not is_bend_node(net, "X")
        assert not is_bend_node(net, "F")
        assert not is_bend_node(net, "V")
        assert is_bend_node(net, "V", allowInlineDevice=True)
        assert not bend_turns(net, "V")
        assert is_bend_node(net, "L")
        assert node_carries_content(net.node_by_id("L"))  # type: ignore[arg-type]

    def test_run_bend_chains_and_contract_bend_chains(self) -> None:
        net = Network(
            nodes=[
                self._n("T", 0, 0),
                self._n("K1", 100, 0),
                self._n("K2", 100, 100),
                self._n("F", 200, 100, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
                self._n("X", 0, 100),
                self._n("Y", -100, 0),
            ],
            edges=[
                self._e("a", "T", "K1"),
                self._e("b", "K1", "K2"),
                self._e("c", "K2", "F"),
                self._e("d", "T", "X"),
                self._e("r", "T", "Y"),
            ],
        )
        chains = run_bend_chains(net)
        assert len(chains) == 3
        bent = next(c for c in chains if len(c.edge_ids) == 3)
        assert bent.edge_ids == ["a", "b", "c"]
        assert bent.node_ids == ["T", "K1", "K2", "F"]
        assert bent.bend_ids == ["K1", "K2"]
        assert chain_head_edge_id(bent, net) == "c"
        assert chain_head_by_edge(net) == {
            "a": "c",
            "b": "c",
            "c": "c",
            "d": "d",
            "r": "r",
        }
        assert pipe_ends_by_edge(net)["b"] == ("T", "F")
        assert neighbours_through_bends(net, "F") == {"T"}
        assert neighbours_through_bends(net, "T") == {"F", "X", "Y"}

        contracted = contract_bend_chains(net)
        assert {n.id for n in contracted.network.nodes} == {"T", "F", "X", "Y"}
        assert {e.id for e in contracted.network.edges} == {"c", "d", "r"}
        c_edge = contracted.network.edge_by_id("c")
        assert c_edge is not None and (c_edge.from_id, c_edge.to_id) == ("T", "F")
        assert contracted.legs_by_edge == {"c": ["a", "b", "c"]}
        assert contracted.end_of_bend == {"K1": "T", "K2": "T"}

    def test_bend_node_between_ieee754_ulp_exact_leveling(self) -> None:
        b = BuildingLevels(
            [Floor("B1", Length(1.64)), Floor("L1", Length(4.0))],
            ground_index=1,
        )
        assert b.elevation_of(0).meters == -1.64
        assert (-1.64 + (2.0 - -1.64)) != 2.0  # IEEE-754 ULP trap
        hi_end = NetNode(
            id="H", sheet_id="s", x=100, y=100, floor_index=0, elevation=Length(2.0)
        )
        p = self._n("P", 0, 0, role=NodeRole.plant, component=NodeComponent.pump)
        k = bend_node_between(
            id="k",
            a=p,
            b=hi_end,
            x=50,
            y=50,
            service=ServiceType.coldWater,
            building=b,
        )
        assert node_elevation(k, b, self.M).meters == 2.0  # Exact IEEE equality!
        split = Network(
            nodes=[p, hi_end, k],
            edges=[self._e("e", "P", "k"), self._e("e2", "k", "H")],
        )
        assert math.isclose(
            run_vertical_leg(split.edges[0], split, building=b, mounting=self.M).meters,
            3.64,
            abs_tol=1e-12,
        )
        assert run_vertical_leg(split.edges[1], split, building=b, mounting=self.M).meters == 0.0


# ===========================================================================
# 3. oriented_paths.py, biconnected.py & hardy_cross.py
# ===========================================================================


class TestGraphAlgorithmsAndHardyCross:
    def test_cycle_blocks_separates_cycles_at_articulation_point(self) -> None:
        # Yard ring J0-J1-J2-J3 + sprinkler loop J3-X1-X2-J3 + bridge GT-P-J0
        edges = [
            ("g", "GT", "P"),
            ("d", "P", "J0"),
            ("r1", "J0", "J1"),
            ("r2", "J1", "J2"),
            ("r3", "J2", "J3"),
            ("r4", "J3", "J0"),
            ("q1", "J3", "X1"),
            ("q2", "X1", "X2"),
            ("q3", "X2", "J3"),
            ("self", "J0", "J0"),
        ]
        blocks = cycle_blocks(edges)
        block_sets = [set(b) for b in blocks]
        assert len(block_sets) == 2
        assert {"r1", "r2", "r3", "r4"} in block_sets
        assert {"q1", "q2", "q3"} in block_sets

    def test_oriented_path_cost_order_independent_on_ring(self) -> None:
        e1 = NetEdge(id="e1", from_id="S", to_id="A", service=ServiceType.coldWater)
        e2 = NetEdge(id="e2", from_id="A", to_id="T", service=ServiceType.coldWater)
        e3 = NetEdge(id="e3", from_id="S", to_id="T", service=ServiceType.coldWater)
        losses = {"e1": 3.0, "e2": 4.0, "e3": 5.0}
        flow_from = {"e1": "S", "e2": "A", "e3": "S"}

        adj_a = {
            "S": [AdjacencyLink(e3, "T"), AdjacencyLink(e1, "A")],
            "A": [AdjacencyLink(e1, "S"), AdjacencyLink(e2, "T")],
            "T": [AdjacencyLink(e3, "S"), AdjacencyLink(e2, "A")],
        }
        adj_b = {
            "S": [AdjacencyLink(e1, "A"), AdjacencyLink(e3, "T")],
            "A": [AdjacencyLink(e2, "T"), AdjacencyLink(e1, "S")],
            "T": [AdjacencyLink(e2, "A"), AdjacencyLink(e3, "S")],
        }
        c_a = oriented_path_cost(
            source_id="S",
            adjacency=adj_a,
            flow_from_of=lambda e: flow_from[e.id],
            edge_cost=lambda e, _arr: losses[e.id],
        )
        c_b = oriented_path_cost(
            source_id="S",
            adjacency=adj_b,
            flow_from_of=lambda e: flow_from[e.id],
            edge_cost=lambda e, _arr: losses[e.id],
        )
        assert c_a["T"] == 7.0 and c_b["T"] == 7.0  # Governing max(3+4, 5) = 7

    def test_hardy_cross_analytic_splits_and_7x7_grid(self) -> None:
        assert hardy_cross([]) == 0

        # Parallel pipes: kA=1, kB=4, n=2, Q=100 => 66.667 / 33.333
        r = balance_flows(
            edges=[("a", "S", "D"), ("b", "S", "D")],
            root="S",
            demand={"D": 100.0},
            resistance=lambda eid: {"a": 1.0, "b": 4.0}[eid],
            exponent=2.0,
        )
        assert r.loop_count == 1 and r.converged
        assert math.isclose(abs(r.edge_flow["a"]), 200.0 / 3.0, abs_tol=1e-4)
        assert math.isclose(abs(r.edge_flow["b"]), 100.0 / 3.0, abs_tol=1e-4)

        # Triangle loop: X->Z direct (e3) vs X->Y->Z (e1+e2), all k=1, n=2, Q=60
        tri = balance_flows(
            edges=[
                {"id": "e1", "from": "X", "to": "Y"},
                {"id": "e2", "from": "Y", "to": "Z"},
                {"id": "e3", "from": "X", "to": "Z"},
            ],
            root="X",
            demand={"Z": 60.0},
            resistance=lambda _eid: 1.0,
            exponent=2.0,
        )
        assert math.isclose(abs(tri.edge_flow["e1"]), 60.0 / (1.0 + math.sqrt(2.0)), abs_tol=1e-3)
        assert math.isclose(abs(tri.edge_flow["e3"]), 60.0 * math.sqrt(2.0) / (1.0 + math.sqrt(2.0)), abs_tol=1e-3)

        # 7x7 mixed-length grid (36 loops)
        seed = 12345

        def next_rand() -> float:
            nonlocal seed
            seed = (seed * 1103515245 + 12345) & 0x7FFFFFFF
            return seed / 0x7FFFFFFF

        n = 7
        g_edges: list[tuple[str, str, str]] = []
        g_k: dict[str, float] = {}
        g_demand: dict[str, float] = {}
        for row in range(n):
            for col in range(n):
                if row != 0 or col != 0:
                    g_demand[f"n{row}_{col}"] = 0.2
                if col + 1 < n:
                    eid = f"h{row}_{col}"
                    g_edges.append((eid, f"n{row}_{col}", f"n{row}_{col + 1}"))
                    g_k[eid] = 1.0 + 29.0 * next_rand()
                if row + 1 < n:
                    eid = f"v{row}_{col}"
                    g_edges.append((eid, f"n{row}_{col}", f"n{row + 1}_{col}"))
                    g_k[eid] = 1.0 + 29.0 * next_rand()

        res7 = balance_flows(
            edges=g_edges,
            root="n0_0",
            demand=g_demand,
            resistance=lambda eid: g_k[eid],
            exponent=2.0,
        )
        assert res7.loop_count == 36
        assert res7.converged
        assert math.isclose(
            res7.edge_flow["h0_0"] + res7.edge_flow["v0_0"], 9.6, abs_tol=1e-9
        )


# ===========================================================================
# 4. pressure_solve.py & hot_water_pressure.py
# ===========================================================================


class TestPressureAndHotWaterSolvers:
    BUILDING = BuildingLevels(
        [Floor("G", Length(4.0)), Floor("L1", Length(3.0)), Floor("L2", Length(3.0))]
    )
    CALIB = {"s1": ScaleCalibration(0.1)}
    TARGET = Pressure(49033.25)

    def test_solve_pressurized_tree_products_and_minor_loss(self) -> None:
        flow = FlowRate(0.005)
        dn65 = Diameter(0.065)
        edge_flows = {"e1": flow, "r1": flow}
        sizing = {
            "e1": EdgeSizing(
                edge_id="e1",
                service=ServiceType.coldWater,
                flow=flow,
                diameter=dn65,
                velocity=Velocity(1.507),
            ),
            "r1": EdgeSizing(
                edge_id="r1",
                service=ServiceType.coldWater,
                flow=flow,
                diameter=dn65,
                velocity=Velocity(1.507),
            ),
        }

        def make_net(
            product: PipeProduct | None = None,
            comp: NodeComponent | None = None,
        ) -> Network:
            return Network(
                nodes=[
                    NetNode(id="s", sheetId="s1", x=0, y=0, floorIndex=0),
                    NetNode(
                        id="n1",
                        sheetId="s1",
                        x=500,
                        y=0,
                        floorIndex=0,
                        component=comp,
                    ),
                    NetNode(id="n2", sheetId="s1", x=500, y=0, floorIndex=2),
                ],
                edges=[
                    NetEdge(
                        id="e1",
                        fromId="s",
                        toId="n1",
                        service=ServiceType.coldWater,
                        pipeProduct=product,
                    ),
                    NetEdge(
                        id="r1",
                        fromId="n1",
                        toId="n2",
                        service=ServiceType.coldWater,
                        kind=EdgeKind.riser,
                    ),
                ],
            )

        net = make_net()
        hw_c = SniProfile().hazen_williams_c(PipeMaterial.pvc)
        hf_e1 = head_loss_hazen_williams(
            flow=flow,
            length=edge_length(net.edges[0], net, calibration_by_sheet=self.CALIB, building=self.BUILDING),
            diameter=dn65,
            hazen_williams_c=hw_c,
        ).meters
        hf_r1 = head_loss_hazen_williams(
            flow=flow,
            length=edge_length(net.edges[1], net, calibration_by_sheet=self.CALIB, building=self.BUILDING),
            diameter=dn65,
            hazen_williams_c=hw_c,
        ).meters
        expected_head = hf_e1 + hf_r1 + 6.0 + head_from_pressure(self.TARGET).meters

        sol = solve_pressurized(
            net=net,
            service=ServiceType.coldWater,
            source_id="s",
            edge_flows=edge_flows,
            sizing=sizing,
            calibration_by_sheet=self.CALIB,
            building=self.BUILDING,
            target_residual=self.TARGET,
        )
        assert math.isclose(sol.required_pump_head.meters, expected_head, abs_tol=1e-6)
        assert sol.critical_node_id == "n2"
        assert math.isclose(
            sol.residual_pressure["n2"].pascals, self.TARGET.pascals, abs_tol=1e-3
        )

        # Cast iron on e1 raises head by exact HW C=110 difference
        cast_sol = solve_pressurized(
            net=make_net(product=PipeProduct.castIron),
            service=ServiceType.coldWater,
            source_id="s",
            edge_flows=edge_flows,
            sizing=sizing,
            calibration_by_sheet=self.CALIB,
            building=self.BUILDING,
            target_residual=self.TARGET,
        )
        assert cast_sol.required_pump_head.meters > sol.required_pump_head.meters

        # Gate valve on n1 adds exact K * v^2 / 2g
        valve_sol = solve_pressurized(
            net=make_net(comp=NodeComponent.gateValve),
            service=ServiceType.coldWater,
            source_id="s",
            edge_flows=edge_flows,
            sizing=sizing,
            calibration_by_sheet=self.CALIB,
            building=self.BUILDING,
            target_residual=self.TARGET,
        )
        v = velocity_from_flow(flow, dn65)
        expected_k_head = minor_loss_head(
            k=NodeComponent.gateValve.minor_loss_k, velocity=v
        ).meters
        assert math.isclose(
            valve_sol.required_pump_head.meters - sol.required_pump_head.meters,
            expected_k_head,
            abs_tol=1e-9,
        )

    def test_solve_downfeed_break_tank_and_fill_prv(self) -> None:
        # Round 70 / 71 / 72: 40-storey tower (40 x 3.5 m = 140 m roof) with break tank BT on L20 (70 m)
        b40 = BuildingLevels([Floor(f"L{i}", Length(3.5)) for i in range(40)])
        nodes = [
            NetNode(id="RT", sheetId="s1", x=0, y=0, floorIndex=39, role=NodeRole.plant, component=NodeComponent.roofTank),
            NetNode(id="PRV_FILL", sheetId="s1", x=10, y=0, floorIndex=25, component=NodeComponent.prv),
            NetNode(id="BT", sheetId="s1", x=20, y=0, floorIndex=20, role=NodeRole.plant, component=NodeComponent.roofTank),
            NetNode(id="WB10", sheetId="s1", x=30, y=0, floorIndex=10, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
            NetNode(id="WR25", sheetId="s1", x=40, y=0, floorIndex=25, role=NodeRole.fixture, fixture=PlumbingFixture.lavatory),
        ]
        edges = [
            NetEdge(id="e_rt_prv", fromId="RT", toId="PRV_FILL", service=ServiceType.coldWater, kind=EdgeKind.riser),
            NetEdge(id="e_prv_bt", fromId="PRV_FILL", toId="BT", service=ServiceType.coldWater, kind=EdgeKind.riser),
            NetEdge(id="e_bt_wb10", fromId="BT", toId="WB10", service=ServiceType.coldWater, kind=EdgeKind.riser),
            NetEdge(id="e_rt_wr25", fromId="RT", toId="WR25", service=ServiceType.coldWater, kind=EdgeKind.riser),
        ]
        net = Network(nodes=nodes, edges=edges)
        sz = {
            e.id: EdgeSizing(
                edge_id=e.id,
                service=ServiceType.coldWater,
                flow=FlowRate(0.0),
                diameter=Diameter(0.05),
                velocity=Velocity(0.0),
                flow_from_id=e.from_id,
            )
            for e in edges
        }
        regions = downfeed_tank_regions(
            net=net,
            service=ServiceType.coldWater,
            source_tank_id="RT",
            sizing=sz,
            delivery_node_ids={"WB10", "WR25"},
        )
        assert regions == {"BT": {"WB10"}}

        # PRV on BT's fill line holds PRV_FILL & BT, NEVER WB10 (Round 72)
        held = prv_held_nodes(net, service=ServiceType.coldWater, source_id="RT")
        assert "PRV_FILL" in held.held_by
        assert "WB10" not in held.held_by
        owed = prv_inlet_owed_pressure(
            net=net,
            service=ServiceType.coldWater,
            held=held,
            sizing=sz,
            setpoint=Pressure.kilo_pascals(225.0),
            calibration_by_sheet={"s1": ScaleCalibration(0.01)},
            building=b40,
        )
        assert owed["PRV_FILL"].inlet == "RT"

        sol = solve_downfeed(
            net=net,
            service=ServiceType.coldWater,
            tank_id="RT",
            edge_flows={},
            sizing=sz,
            calibration_by_sheet={"s1": ScaleCalibration(0.01)},
            building=b40,
            target_residual=Pressure.kilo_pascals(225.0),
        )
        # WB10 static is measured from BT (70 m) - (35 + 1.1 = 36.1 m) = 33.9 m, NOT from RT (140 m) or PRV_FILL!
        assert math.isclose(
            sol.no_flow_static_pressure["WB10"].in_kilo_pascals,
            pressure_from_head(Head(70.0 - 36.1)).in_kilo_pascals,
            abs_tol=0.05,
        )
        assert assumed_pump_source_elevation(nodes[1], b40) == b40.elevation_of(25)

    def test_hot_water_pressure_merge_and_seeded_properties(self) -> None:
        rnd = random.Random(5704)
        for _ in range(200):
            a = {f"n{k}": Pressure(rnd.random() * 6e5) for k in range(6) if rnd.choice((True, False))}
            b = {f"n{k}": Pressure(rnd.random() * 6e5) for k in range(6) if rnd.choice((True, False))}
            lo = merge_least_residual(a, b)
            hi = merge_worst_static(a, b)
            assert lo == merge_least_residual(b, a)
            assert hi == merge_worst_static(b, a)
            for nid in lo:
                vals = [m[nid].pascals for m in (a, b) if nid in m]
                assert lo[nid].pascals == min(vals)
                assert hi[nid].pascals == max(vals)

        # Round 57 dual-fed shower: hot-side PRV never masks cold 503 kPa over-pressure
        net = Network(
            nodes=[
                NetNode(id="C", sheetId="s1", x=0, y=0, floorIndex=0, elevation=Length(0)),
                NetNode(id="H", sheetId="s1", x=0, y=0, floorIndex=0, role=NodeRole.plant, elevation=Length(0)),
                NetNode(id="V", sheetId="s1", x=0, y=0, floorIndex=0, component=NodeComponent.prv, elevation=Length(0)),
                NetNode(id="S", sheetId="s1", x=0, y=0, floorIndex=0, role=NodeRole.fixture, elevation=Length(0)),
            ],
            edges=[
                NetEdge(id="cs", fromId="C", toId="S", service=ServiceType.coldWater),
                NetEdge(id="ch", fromId="C", toId="H", service=ServiceType.coldWater),
                NetEdge(id="hv", fromId="H", toId="V", service=ServiceType.hotWater),
                NetEdge(id="vs", fromId="V", toId="S", service=ServiceType.hotWater),
            ],
        )
        assert hot_water_heaters(net) == {"H": {"H", "V", "S"}}
        b1 = BuildingLevels([Floor("L0", Length(3.5))])
        target = Pressure(225000.0)
        cold = PressureSolution(
            residual_pressure={"C": Pressure(503000), "H": Pressure(503000), "S": Pressure(503000)},
            required_pump_head=Head(52.35),
            critical_node_id="S",
            target_held_by_design=True,
            no_flow_static_pressure={"C": Pressure(503000), "H": Pressure(503000), "S": Pressure(503000)},
            delivery_node_ids={"S"},
        )
        sz = {
            "hv": EdgeSizing(edge_id="hv", service=ServiceType.hotWater, flow=FlowRate(0), diameter=Diameter(0.025), velocity=Velocity(0), flow_from_id="H"),
            "vs": EdgeSizing(edge_id="vs", service=ServiceType.hotWater, flow=FlowRate(0), diameter=Diameter(0.025), velocity=Velocity(0), flow_from_id="V"),
        }
        hot = solve_hot_water_from_heaters(
            net=net,
            cold_residual=cold.residual_pressure,
            cold_no_flow=cold.no_flow_static_pressure,
            sizing=sz,
            calibration_by_sheet={},
            building=b1,
            target_residual=target,
            prv_setpoint=Pressure(275000.0),
        )
        assert hot.no_flow_static["S"].pascals < 503000.0
        merged = merge_hot_water_field(cold, hot, target_residual=target)
        assert merged.no_flow_static_pressure["S"].pascals == 503000.0
        over = upfeed_over_pressure(merged)
        assert [o.node_id for o in over] == ["S"]
        assert over[0].over_relief

        dcold = DownfeedSolution(
            residual_pressure={"S": Pressure(503000)},
            critical_node_id="S",
            min_residual=Pressure(503000),
            booster_head_required=Head(0),
            no_flow_static_pressure={"S": Pressure(503000)},
            delivery_node_ids={"S"},
        )
        dmerged = merge_hot_water_downfeed(dcold, hot, target_residual=target)
        assert [o.node_id for o in downfeed_over_pressure(dmerged)] == ["S"]
        assert HotWaterField.empty.is_empty


# ===========================================================================
# 5. duct_static.py, zoning.py & connectivity.py
# ===========================================================================


class TestDuctStaticZoningAndConnectivity:
    def test_solve_duct_static_products_dampers_and_intake_series(self) -> None:
        b = BuildingLevels([Floor("G", Length(4.0))])
        calib = {"s1": ScaleCalibration(0.1)}
        flow = FlowRate(1.0)
        dia = Diameter(0.4)

        net = Network(
            nodes=[
                NetNode(id="oa", sheetId="s1", x=-200, y=0, floorIndex=0),
                NetNode(id="f", sheetId="s1", x=0, y=0, floorIndex=0, role=NodeRole.plant),
                NetNode(id="vav", sheetId="s1", x=500, y=0, floorIndex=0, component=NodeComponent.vavBox),
                NetNode(id="d", sheetId="s1", x=1000, y=0, floorIndex=0, role=NodeRole.fixture),
            ],
            edges=[
                NetEdge(id="e_in", fromId="oa", toId="f", service=ServiceType.duct),
                NetEdge(id="e1", fromId="f", toId="vav", service=ServiceType.duct),
                NetEdge(id="e2", fromId="vav", toId="d", service=ServiceType.duct),
            ],
        )
        eflows = {"e_in": flow, "e1": flow, "e2": flow}
        sizing = {
            eid: EdgeSizing(
                edge_id=eid,
                service=ServiceType.duct,
                flow=flow,
                diameter=dia,
                velocity=Velocity(7.96),
                flow_from_id=frm,
            )
            for eid, frm in (("e_in", "oa"), ("e1", "f"), ("e2", "vav"))
        }
        sol = solve_duct_static(
            net=net,
            service=ServiceType.duct,
            fan_node_id="f",
            edge_flows=eflows,
            sizing=sizing,
            calibration_by_sheet=calib,
            building=b,
        )
        assert sol.intake_static_pressure.pascals > 0.0
        assert sol.critical_node_id == "d"

        per_m_pu = duct_friction_pa_per_metre(
            flow, dia, roughness=duct_roughness_for(DuctProduct.pu)
        )
        len_in = edge_length(net.edges[0], net, calibration_by_sheet=calib, building=b).meters
        len_1 = edge_length(net.edges[1], net, calibration_by_sheet=calib, building=b).meters
        len_2 = edge_length(net.edges[2], net, calibration_by_sheet=calib, building=b).meters
        vav_loss = duct_fitting_loss_pa(c=1.5, flow=flow, diameter=dia)
        expected = (len_in + len_1 + len_2) * per_m_pu * 1.3 + vav_loss + 30.0
        assert math.isclose(sol.total_static_pressure.pascals, expected, abs_tol=1e-6)

    def test_compute_downfeed_zones_and_statics(self) -> None:
        ten_floor = BuildingLevels([Floor("floor", Length(3.5)) for _ in range(10)])
        max_static = Pressure(196133.0)
        assert math.isclose(max_zone_height_metres(max_static), 19.993, abs_tol=1e-2)

        zones = compute_downfeed_zones(
            building=ten_floor, max_static_pressure=max_static
        )
        assert zones == [PressureZone(9, 4), PressureZone(3, 0)]
        assert zones[0].floors == [4, 5, 6, 7, 8, 9]

        max_fix = Pressure(392266.0)
        prv = default_prv_setpoint(
            target_residual=Pressure(195000.0), max_fixture_static=max_fix
        )
        assert prv.pascals == 225000.0
        z_prv = compute_downfeed_zones(
            building=ten_floor,
            max_static_pressure=Pressure(max_fix.pascals - prv.pascals),
        )
        statics = downfeed_zone_statics(
            building=ten_floor,
            zones=z_prv,
            prv_setpoint=prv,
            max_static=max_fix,
        )
        assert all(s.within_limit for s in statics)

        # Tank-fed top zone has via_prv=False
        tank_zones = compute_downfeed_zones(
            building=ten_floor,
            max_static_pressure=Pressure(max_fix.pascals - prv.pascals),
            tank_elevation=ten_floor.roof_elevation,
            max_fixture_static=max_fix,
        )
        tank_statics = downfeed_zone_statics(
            building=ten_floor,
            zones=tank_zones,
            prv_setpoint=prv,
            max_static=max_fix,
            tank_elevation=ten_floor.roof_elevation,
        )
        assert not tank_statics[0].via_prv

    def test_connectivity_and_element_defects(self) -> None:
        # Unfed coldWater -> noSource
        unfed = Network(
            nodes=[
                NetNode(id="A", sheetId="s1", x=0, y=0, floorIndex=0),
                NetNode(id="B", sheetId="s1", x=10, y=0, floorIndex=0, role=NodeRole.fixture),
            ],
            edges=[NetEdge(id="e1", fromId="A", toId="B", service=ServiceType.coldWater)],
        )
        c_def = network_connectivity_defects(unfed)
        assert len(c_def) == 1 and c_def[0].kind == NetworkDefectKind.noSource
        e_def = network_element_defects(unfed)
        assert len(e_def) == 1 and e_def[0].kind == NetworkElementDefectKind.looseEnd

        # Degree-1 water meter -> mainsFed advisory, NOT looseEnd
        meter_net = Network(
            nodes=[
                NetNode(id="M", sheetId="s1", x=0, y=0, floorIndex=0, component=NodeComponent.waterMeter),
                NetNode(id="F", sheetId="s1", x=10, y=0, floorIndex=0, role=NodeRole.fixture),
            ],
            edges=[NetEdge(id="e1", fromId="M", toId="F", service=ServiceType.coldWater)],
        )
        m_def = network_connectivity_defects(meter_net)
        assert len(m_def) == 1 and m_def[0].is_mains_fed
        assert network_element_defects(meter_net) == []

        # Round 48 combined standpipe: firePump on hydrant feeds tapped sprinkler branch -> 0 defects
        comb_fire = Network(
            nodes=[
                NetNode(id="FP", sheetId="s1", x=0, y=0, floorIndex=0, role=NodeRole.plant, component=NodeComponent.pump),
                NetNode(id="J", sheetId="s1", x=10, y=0, floorIndex=0),
                NetNode(id="HB", sheetId="s1", x=20, y=0, floorIndex=0, role=NodeRole.fixture, component=NodeComponent.hydrantBox),
                NetNode(id="SH", sheetId="s1", x=20, y=10, floorIndex=0, role=NodeRole.fixture, component=NodeComponent.sprinklerHead),
            ],
            edges=[
                NetEdge(id="h1", fromId="FP", toId="J", service=ServiceType.fireHydrant),
                NetEdge(id="h2", fromId="J", toId="HB", service=ServiceType.fireHydrant),
                NetEdge(id="s1", fromId="J", toId="SH", service=ServiceType.fireSprinkler),
            ],
        )
        assert network_connectivity_defects(comb_fire) == []
        assert network_element_defects(comb_fire) == []

        # Air open boundary leaf (AHU intake through motorized damper) & self-contained AC in room
        air_net = Network(
            nodes=[
                NetNode(id="OA", sheetId="s1", x=0, y=0, floorIndex=0),
                NetNode(id="MD", sheetId="s1", x=10, y=0, floorIndex=0, component=NodeComponent.motorizedDamper),
                NetNode(id="AHU", sheetId="s1", x=20, y=0, floorIndex=0, role=NodeRole.plant, component=NodeComponent.ahu),
                NetNode(id="SD", sheetId="s1", x=30, y=0, floorIndex=0, role=NodeRole.fixture, component=NodeComponent.supplyDiffuser),
                NetNode(id="AC_IN", sheetId="s1", x=50, y=50, floorIndex=0, role=NodeRole.plant, component=NodeComponent.acSplitWall),
                NetNode(id="AC_OUT", sheetId="s1", x=90, y=90, floorIndex=0, role=NodeRole.plant, component=NodeComponent.acSplitWall),
            ],
            edges=[
                NetEdge(id="d1", fromId="OA", toId="MD", service=ServiceType.duct),
                NetEdge(id="d2", fromId="MD", toId="AHU", service=ServiceType.duct),
                NetEdge(id="d3", fromId="AHU", toId="SD", service=ServiceType.duct),
            ],
        )
        assert is_air_open_boundary_leaf(air_net, "OA")
        el_defs = network_element_defects(
            air_net, self_contained_units_in_rooms={"AC_IN"}
        )
        assert [(d.node_id, d.kind) for d in el_defs] == [
            ("AC_OUT", NetworkElementDefectKind.orphan)
        ]


# ===========================================================================
# 6. document/schema.py & document/mechx_import.py + Golden Oracles
# ===========================================================================


class TestProjectDocumentAndMechxImport:
    def test_full_project_document_lossless_round_trip(self, tmp_path: Path) -> None:
        doc = ProjectDocument(
            projectName="Tower A",
            floors=[
                Floor("Basement 1", Length(3.2)),
                Floor("Ground", Length(4.0)),
                Floor("L1", Length(3.5)),
            ],
            groundIndex=1,
            mounting=MountingHeights(
                ceiling_drop=Length(0.4), fixture_height=Length(1.15)
            ),
            calibrations={"s1": ScaleCalibration(0.02)},
            staleCalibrations={"s1"},
            sheets=[
                Sheet(id="s1", name="Ground Floor", sizePx=Size2D(1684, 1190)),
                Sheet(
                    id="cad#0",
                    name="CAD Plan",
                    dxfPath="/x/plan.dxf",
                    dwgPath="/x/plan.dwg",
                    sizePx=Size2D(1684, 900),
                    dxfFrame=DxfBounds(0, 0, 16840, 9000),
                    dxfInsUnits=4,
                ),
            ],
            viewports={"s1": ViewportTransform(scale=0.5, offset=Point2D(12.0, 34.0))},
            sheetFloors={"cad#0": 2},
            settings=DesignSettings(
                occupancy=Occupancy.assembly,
                upfeed=True,
                mepDutyFeedEnabled=True,
                ductShape=DuctShape.rectangular,
                ductMethod=DuctSizingMethod.equalFriction,
                rainfallMmPerHr=275.0,
                runoffCoefficientStorm=0.75,
                fireHazard=FireHazardClass.ordinaryHazard2,
                brightness=Brightness.light,
                localeCode="id",
                priceList={"SKU-1": 125000.0},
                fixtureLibrary=[
                    CustomFixture(
                        id="cf1",
                        name="Bidet",
                        supplyUnits=2.0,
                        drainageUnits=1.5,
                        defaultMountingHeight=Length(0.45),
                        isWaterCloset=True,
                    )
                ],
                coolingLoadMethod="detailed",
                drainageSlope=0.02,
                mainsHeadM=18.0,
                population=120,
                demandPerPersonL=65.0,
                demandUse="Kantor / pabrik",
                groundStorageDays=1.5,
                roofStorageFraction=0.30,
                documentNumber="MEP-001",
                revisionTag="A",
                ownerName="PT Contoh",
                drawingLanguage=DrawingLanguage.indonesian,
                generalNotes=["All dimensions in mm."],
                hideDefaultGeneralNotes=True,
                typicalDetailModes={TypicalDetail.pumpSet: TypicalDetailMode.always},
                typicalDetailValues={"pipeHanger.S": "2000 mm"},
                revisions=[Revision("2026-11-28", "Issued for tender", rev="A")],
                savedAssemblies=[
                    SavedAssembly(
                        id="asm1",
                        name="WC Block",
                        nodes=[NetNode(id="an1", sheetId="s1", x=0, y=0, floorIndex=0)],
                        edges=[],
                    )
                ],
                acknowledgedIssues=[
                    IssueAck(key="adv.1", author="Ir. Budi", note="Verified", date="2026-11-28")
                ],
                equipmentModelSpecs={"P-01": "Grundfos CR 10-4"},
            ),
            measurements=[
                Measurement(id="m0", sheetId="s1", floorIndex=1, ax=0, ay=0, bx=30, by=40)
            ],
            tanks=[
                TankArea(
                    id="t0",
                    sheetId="s1",
                    floorIndex=0,
                    ax=0,
                    ay=0,
                    bx=200,
                    by=150,
                    depthM=2.5,
                    material=TankMaterial.panel,
                    name="GWT",
                )
            ],
            rooms=[
                RoomArea(
                    id="r_outer",
                    sheetId="s1",
                    floorIndex=1,
                    ax=0,
                    ay=0,
                    bx=1000,
                    by=1000,
                    roomType=RoomType.office,
                    ceilingHeightM=3.2,
                    equipmentKind=AirEquipmentKind.ahu,
                    name="Open Office",
                ),
                RoomArea(
                    id="r_inner",
                    sheetId="s1",
                    floorIndex=1,
                    ax=100,
                    ay=100,
                    bx=300,
                    by=300,
                    roomType=RoomType.meetingRoom,
                    ceilingHeightM=3.0,
                    achOverride=8.0,
                    equipmentKind=AirEquipmentKind.fcu,
                    name="Meeting",
                ),
            ],
            referenceLines=[
                ReferenceLine(id="rl0", sheetId="s1", x1=0, y1=0, x2=100, y2=0, label="Axis")
            ],
            gridLines=[
                GridLine(id="g1", sheet_id="s1", family=GridFamily.column, position=100.0, label="A"),
                GridLine(id="g2", sheet_id="s1", family=GridFamily.row, position=200.0, label="1"),
            ],
            electrical=__import__("mep_engine.electrical.model", fromlist=["ElectricalProject"]).ElectricalProject.from_json(
                {"id": "ep1", "name": "Office Elec", "earthingSystem": "tt", "panels": [{"id": "MDP", "name": "MDP"}]}
            ),
            network=Network(
                nodes=[
                    NetNode(
                        id="n0",
                        sheetId="s1",
                        x=10,
                        y=20,
                        floorIndex=1,
                        role=NodeRole.plant,
                        elevation=Length(30.0),
                        component=NodeComponent.roofTank,
                        electricalLoadW=1500.0,
                        tagNo=1,
                    ),
                    NetNode(
                        id="n1",
                        sheetId="s1",
                        x=150,
                        y=150,
                        floorIndex=1,
                        role=NodeRole.fixture,
                        component=NodeComponent.supplyDiffuser,
                        airflow=FlowRate.liters_per_second(45.0),
                        fittingType=JunctionFitting.wye,
                        z_offset_m=-0.15,
                    ),
                ],
                edges=[
                    NetEdge(
                        id="e0",
                        fromId="n0",
                        toId="n1",
                        service=ServiceType.duct,
                        ductProduct=DuctProduct.pu,
                        sizeOverride=Diameter.mm(250),
                    )
                ],
            ),
            networkNextSeq=10,
            networkTagSeq={"P": 3},
            roomNextSeq=5,
        )

        encoded = encode_mechx(doc)
        decoded = decode_mechx(encoded)
        assert decoded.to_json() == doc.to_json()
        assert decoded.ground_index == 1
        assert decoded.network.node_by_id("n1").z_offset_m == -0.15  # type: ignore[union-attr]
        assert decoded.network.node_by_id("n0").z_offset_m == 0.0  # type: ignore[union-attr]
        assert "z_offset_m" not in decoded.to_json()["network"]["nodes"][0]
        assert decoded.to_json()["electrical"]["earthingSystem"] == "tt"
        assert decoded.to_json()["electrical"]["panels"][0]["id"] == "MDP"
        assert decoded.settings.document_control.document_number == "MEP-001"

        # Nested room net_area_m2 & ownership helpers
        r_outer, r_inner = decoded.rooms[0], decoded.rooms[1]
        # Gross outer = (1000*0.02)^2 = 400 m2; inner = (200*0.02)^2 = 16 m2 => net outer = 384 m2
        assert math.isclose(r_outer.net_area_m2(0.02, decoded.rooms), 384.0, abs_tol=1e-9)
        diffuser = decoded.network.node_by_id("n1")
        assert diffuser is not None
        assert room_terminal_owner_of(diffuser, decoded.rooms) == "r_inner"
        assert room_served_by_drawn_air(
            r_inner, decoded.rooms, decoded.network, {"e0"}, extract=False
        )
        ac_node = NetNode(
            id="ac1",
            sheetId="s1",
            x=150,
            y=150,
            floorIndex=1,
            role=NodeRole.plant,
            component=NodeComponent.acCassette,
        )
        assert room_unit_owner_id(ac_node, decoded.rooms) == "r_inner"

        # Round 48 torn-write backup fallback vs schema-version rejection
        target_path = tmp_path / "tower.mechx"
        save_mechx_file(doc, target_path)
        save_mechx_file(doc, target_path, write_backup=True)
        assert (tmp_path / "tower.mechx.bak").exists()

        # Torn/truncated write falls back to .bak
        target_path.write_text("{corrupt truncated json", encoding="utf-8")
        recovered = load_mechx_file(target_path, allow_backup_fallback=True)
        assert recovered.project_name == "Tower A"

        # Readable JSON from a newer format version MUST NOT fall back to .bak
        newer = doc.to_json()
        newer["version"] = 99
        target_path.write_text(json.dumps(newer), encoding="utf-8")
        with pytest.raises(ProjectDocumentException) as exc_info:
            load_mechx_file(target_path, allow_backup_fallback=True)
        assert not exc_info.value.torn_write

    def test_golden_isystem_oracle_mechx_fixtures(self) -> None:
        oracle_dir = Path(__file__).resolve().parent / "fixtures" / "isystem_oracles"
        mechx_files = sorted(oracle_dir.glob("*.mechx.json"))
        if not mechx_files:
            pytest.skip("Golden .mechx.json fixtures not yet generated by @oracle-exporter")

        for mechx_path in mechx_files:
            raw_text = mechx_path.read_text(encoding="utf-8")
            raw_dict = json.loads(raw_text)
            doc = load_mechx_file(mechx_path)

            # 1. Lossless re-encode / re-decode structural round-trip
            redecoded = decode_mechx(encode_mechx(doc))
            assert redecoded.to_json() == doc.to_json(), f"Round-trip mismatch on {mechx_path.name}"
            assert len(doc.network.nodes) == len(raw_dict["network"]["nodes"])
            assert len(doc.network.edges) == len(raw_dict["network"]["edges"])

            # 2. Cross-check against companion <name>.oracle.json when present
            stem = mechx_path.name[: -len(".mechx.json")]
            oracle_path = oracle_dir / f"{stem}.oracle.json"
            if not oracle_path.exists():
                continue
            oracle = json.loads(oracle_path.read_text(encoding="utf-8"))
            building = doc.building

            if "edge_lengths_m" in oracle:
                for eid, expected_len_m in oracle["edge_lengths_m"].items():
                    edge = doc.network.edge_by_id(eid)
                    assert edge is not None, f"{stem}: missing edge {eid}"
                    actual_len_m = edge_length(
                        edge,
                        doc.network,
                        calibration_by_sheet=doc.calibrations,
                        building=building,
                        mounting=doc.mounting,
                    ).meters
                    assert math.isclose(
                        actual_len_m, float(expected_len_m), abs_tol=1e-6
                    ), f"{stem} edge {eid}: {actual_len_m} != {expected_len_m}"

            if "node_elevations_m" in oracle:
                for nid, elev_info in oracle["node_elevations_m"].items():
                    node = doc.network.node_by_id(nid)
                    assert node is not None, f"{stem}: missing node {nid}"
                    if isinstance(elev_info, dict):
                        if "raw_m" in elev_info:
                            actual_raw = node_elevation(
                                node, building, doc.mounting
                            ).meters
                            assert math.isclose(
                                actual_raw, float(elev_info["raw_m"]), abs_tol=1e-6
                            ), f"{stem} node {nid} raw_m: {actual_raw} != {elev_info['raw_m']}"
                        if "displayed_m" in elev_info:
                            actual_disp = displayed_node_elevation(
                                doc.network, node, building, doc.mounting
                            ).meters
                            assert math.isclose(
                                actual_disp,
                                float(elev_info["displayed_m"]),
                                abs_tol=1e-6,
                            ), f"{stem} node {nid} displayed_m: {actual_disp} != {elev_info['displayed_m']}"
                    elif isinstance(elev_info, (int, float)):
                        actual_raw = node_elevation(node, building, doc.mounting).meters
                        assert math.isclose(
                            actual_raw, float(elev_info), abs_tol=1e-6
                        ), f"{stem} node {nid}: {actual_raw} != {elev_info}"
