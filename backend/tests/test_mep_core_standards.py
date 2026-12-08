"""Comprehensive unit tests for MEP Core Hydraulics, Pressure Field, Geometry, and Standards.

Ported verbatim from packages/mechx_engine/test/:
  - electrical_units_test.dart (+ mechanical units)
  - hydraulics_test.dart
  - pressure_field_test.dart
  - geometry_test.dart
  - building_datum_test.dart
  - structural_grid_test.dart
  - sni_test.dart
  - puil_test.dart
  - ventilation_test.dart
  - mep_materials_test.dart
  - custom_fixture_test.dart
"""
from __future__ import annotations

import math
import random

import pytest

from mep_engine.geometry import (
    BuildingLevels,
    Floor,
    GridFamily,
    GridLine,
    GridTransfer,
    K_GRID_MIN_SEPARATION_PX,
    MountingHeights,
    NormalizedGrid,
    ScaleCalibration,
    TransferredGridLine,
    canonicalGridLabel,
    canonicalGridLabels,
    canonical_grid_label,
    compareGridLabels,
    compare_grid_labels,
    firstGridLabel,
    gridLabelSuccessor,
    gridOffsetPx,
    gridPositionAllowed,
    isValidGridLabel,
    is_valid_grid_label,
    nextGridLabel,
    normalizedGrid,
    normalized_grid,
    transferGrid,
)
from mep_engine.geometry.scale_calibration import ScaleCalibration as ShimScaleCalibration
from mep_engine.hydraulics import (
    circularArea,
    circular_area,
    darcyWeisbachHeadLoss,
    darcy_weisbach_head_loss,
    flowFromVelocity,
    flow_from_velocity,
    frictionFactorColebrook,
    frictionFactorSwameeJain,
    friction_factor_colebrook,
    friction_factor_swamee_jain,
    hazenWilliamsHeadLoss,
    hazen_williams_head_loss,
    headFromPressure,
    headLossDarcy,
    headLossHazenWilliams,
    head_from_pressure,
    head_loss_darcy,
    head_loss_hazen_williams,
    hydraulicPower,
    hydraulic_power,
    manningFlowFull,
    manningVelocity,
    manning_flow_full,
    manning_velocity,
    minorLossHead,
    minor_loss_head,
    pressureFromHead,
    pressure_from_head,
    reynolds,
    shaftPower,
    shaft_power,
    velocityFromFlow,
    velocity_from_flow,
)
from mep_engine.pressure_field import (
    FieldBounds,
    FieldNode,
    ScalarField,
    idw,
    normalize,
    normalizeField,
    normalize_field,
    sampleField,
    sample_field,
)
from mep_engine.standards import (
    BreakerClass,
    BreakerClassCode,
    BreakerCurve,
    CableInstallMethod,
    ConductorInsulation,
    ConductorMaterial,
    CopperBarSize,
    CustomFixture,
    DUCT_PRODUCTS_VERIFY_CHECKLIST,
    DuctProduct,
    ElectricalStandardsProfile,
    FixtureType,
    FlushSystem,
    GrilleApplication,
    NPS_INCHES,
    Occupancy,
    PIPE_PRODUCTS_VERIFY_CHECKLIST,
    PipeMaterial,
    PipeProduct,
    PipeRegime,
    PlumbingFixture,
    PuilProfile,
    RefMethod,
    Revision,
    RoomType,
    SniProfile,
    SniVentilationProfile,
    StandardValue,
    StandardsProfile,
    VentilationStandardsProfile,
    VerificationStatus,
    bjlsThicknessMm,
    bjls_thickness_mm,
    dailyDemandPerPersonDefault,
    dailyDemandUseNamed,
    ductLabelFor,
    ductProductsVerifyChecklist,
    ductRoughnessFor,
    ductSheetAreaM2,
    hazenWilliamsCFor,
    isExtractRoomType,
    isFlushValveFixture,
    labelFor,
    mmToNps,
    npsInches,
    npsToMm,
    pipeProductsVerifyChecklist,
    pressureRatingFor,
    puPanelThicknessMm,
    regimeFor,
    roomTypeLabel,
    roughnessFor,
    standardTankLitres,
)
from mep_engine.standards.custom_fixture import CustomFixture as ShimCustomFixture
from mep_engine.standards.duct_products import DuctProduct as ShimDuctProduct
from mep_engine.standards.pipe_products import PipeProduct as ShimPipeProduct
from mep_engine.units import (
    ApparentPower,
    Area,
    Current,
    Diameter,
    Energy,
    FlowRate,
    Head,
    Length,
    Power,
    Pressure,
    ReactivePower,
    Resistance,
    Roughness,
    Velocity,
    Voltage,
)


def _sign(x: int) -> int:
    return -1 if x < 0 else (1 if x > 0 else 0)


# ===========================================================================
# 1. Units (mechanical + electrical_units_test.dart)
# ===========================================================================


class TestUnits:
    def test_mechanical_quantities(self) -> None:
        assert Length.mm(1500).meters == pytest.approx(1.5, abs=1e-12)
        assert Length.cm(250).inCentimeters == pytest.approx(250.0, abs=1e-12)
        assert Length.km(0.5).in_millimeters == pytest.approx(500000.0, abs=1e-6)
        assert Diameter.mm(100).inMillimeters == pytest.approx(100.0, abs=1e-12)
        assert Area.squareMillimeters(1e6).squareMeters == pytest.approx(1.0, abs=1e-12)
        assert FlowRate.litersPerSecond(10).cubicMetersPerSecond == pytest.approx(0.01, abs=1e-12)
        assert FlowRate.litersPerMinute(60).inLitersPerSecond == pytest.approx(1.0, abs=1e-12)
        assert FlowRate.cubicMetersPerHour(3600).cubic_meters_per_second == pytest.approx(1.0, abs=1e-12)
        cfm = FlowRate.cubicFeetPerMinute(1000)
        assert cfm.inCubicFeetPerMinute == pytest.approx(1000.0, abs=1e-9)
        assert Pressure.bar(10).inKiloPascals == pytest.approx(1000.0, abs=1e-9)
        assert Roughness.mm(0.0015).inMillimeters == pytest.approx(0.0015, abs=1e-12)

    def test_electrical_current(self) -> None:
        assert Current.milliamperes(30).amperes == pytest.approx(0.030, abs=1e-12)
        assert Current.kiloamperes(16).amperes == pytest.approx(16000.0, abs=1e-9)
        i = Current(250.0)
        assert i.amperes == 250.0
        assert i.inKiloamperes == pytest.approx(0.25, abs=1e-12)
        assert i.inMilliamperes == pytest.approx(250000.0, abs=1e-6)
        assert Current.milliamperes(Current.kiloamperes(2.5).inMilliamperes).amperes == pytest.approx(
            2500.0, abs=1e-9
        )

    def test_electrical_voltage_power_resistance_energy(self) -> None:
        assert Voltage.kilovolts(20).volts == pytest.approx(20000.0, abs=1e-9)
        v = Voltage(400.0)
        assert v.volts == 400.0
        assert v.inKilovolts == pytest.approx(0.4, abs=1e-12)

        assert ApparentPower.kilovoltAmperes(200).voltAmperes == pytest.approx(200000.0, abs=1e-9)
        s = ApparentPower(160000.0)
        assert s.inKilovoltAmperes == pytest.approx(160.0, abs=1e-12)
        s100 = ApparentPower.kilovoltAmperes(100)
        p = Power.kiloWatts(s100.inKilovoltAmperes * 0.85)
        assert p.inKiloWatts == pytest.approx(85.0, abs=1e-9)

        assert ReactivePower.kilovar(50).voltAmperesReactive == pytest.approx(50000.0, abs=1e-9)
        assert ReactivePower(25000.0).inKilovar == pytest.approx(25.0, abs=1e-12)

        assert Resistance.milliohms(35).ohms == pytest.approx(0.035, abs=1e-12)
        assert Resistance(0.8).inMilliohms == pytest.approx(800.0, abs=1e-9)

        assert Energy.kilowattHours(1).joules == pytest.approx(3.6e6, abs=1.0)
        assert Energy(7.2e6).inKilowattHours == pytest.approx(2.0, abs=1e-12)


# ===========================================================================
# 2. Hydraulics (hydraulics_test.dart)
# ===========================================================================


class TestHydraulics:
    def test_geometry_and_continuity(self) -> None:
        assert circularArea(Diameter.mm(100)).squareMeters == pytest.approx(
            0.007853981633974483, abs=1e-12
        )
        assert circular_area(Diameter.mm(100)).square_meters == pytest.approx(
            0.007853981633974483, abs=1e-12
        )

        v = velocityFromFlow(FlowRate(0.01), Diameter.mm(100))
        assert v.metersPerSecond == pytest.approx(1.2732395447, abs=1e-9)

        q = flowFromVelocity(Velocity(2.0), Diameter.mm(50))
        assert q.cubicMetersPerSecond == pytest.approx(0.003926990817, abs=1e-9)

        d = Diameter(0.08)
        v0 = Velocity(1.6)
        back = velocity_from_flow(flow_from_velocity(v0, d), d)
        assert back.meters_per_second == pytest.approx(1.6, abs=1e-12)

    def test_pressurized_flow(self) -> None:
        re_explicit = reynolds(Velocity(2.0), Diameter.mm(50), kinematicViscosity=1e-6)
        assert re_explicit == pytest.approx(100000.0, abs=1e-6)

        re_default = reynolds(Velocity(2.0), Diameter.mm(50))
        assert re_default == pytest.approx(99601.5936, abs=1e-3)

        sj = frictionFactorSwameeJain(1e5, 1e-3)
        assert sj == pytest.approx(0.022342, abs=5e-5)

        cw = frictionFactorColebrook(1e5, 1e-3)
        assert cw == pytest.approx(sj, abs=0.0015)

        # Laminar regime uses f = 64/Re (Re <= 2300)
        assert friction_factor_swamee_jain(2000, 1e-3) == pytest.approx(64.0 / 2000.0, abs=1e-12)
        assert friction_factor_colebrook(2000, 1e-3) == pytest.approx(64.0 / 2000.0, abs=1e-12)

        # Zero flow -> zero friction
        assert frictionFactorSwameeJain(0, 1e-3) == 0.0
        assert frictionFactorColebrook(0, 1e-3) == 0.0
        hf0 = headLossHazenWilliams(
            flow=FlowRate(0),
            length=Length(50),
            diameter=Diameter.mm(50),
            hazenWilliamsC=150,
        )
        assert hf0.meters == 0.0

        f_turb = frictionFactorColebrook(5e5, 1e-4)
        assert math.isfinite(f_turb)
        assert f_turb > 0

        hf_darcy = headLossDarcy(
            frictionFactor=0.02,
            length=Length(100),
            diameter=Diameter.mm(50),
            velocity=Velocity(2.0),
        )
        assert hf_darcy.meters == pytest.approx(8.1549449, abs=1e-5)
        assert (
            darcy_weisbach_head_loss(
                friction_factor=0.02,
                length=Length(100),
                diameter=Diameter.mm(50),
                velocity=Velocity(2.0),
            ).meters
            == darcyWeisbachHeadLoss(
                frictionFactor=0.02,
                length=Length(100),
                diameter=Diameter.mm(50),
                velocity=Velocity(2.0),
            ).meters
        )

        # Minor loss
        hm = minorLossHead(k=2.5, velocity=Velocity(2.0))
        assert hm.meters == pytest.approx(2.5 * 4.0 / (2.0 * 9.81), abs=1e-9)
        assert minor_loss_head(k=0.0, velocity=Velocity(3.0)).meters == 0.0

        hf_hw = headLossHazenWilliams(
            flow=FlowRate(0.01),
            length=Length(100),
            diameter=Diameter.mm(100),
            hazenWilliamsC=130,
        )
        assert hf_hw.meters == pytest.approx(1.9036, abs=5e-3)
        assert (
            hazen_williams_head_loss(FlowRate(0.01), Length(100), Diameter.mm(100), 130).meters
            == hazenWilliamsHeadLoss(
                flow=FlowRate(0.01),
                length=Length(100),
                diameter=Diameter.mm(100),
                hazenWilliamsC=130,
            ).meters
        )
        assert head_loss_darcy(0.02, Length(100), Diameter.mm(50), Velocity(2.0)).meters == pytest.approx(
            8.1549449, abs=1e-5
        )
        assert head_loss_hazen_williams(FlowRate(0.01), Length(100), Diameter.mm(100), 130).meters == pytest.approx(
            1.9036, abs=5e-3
        )

    def test_gravity_flow_manning(self) -> None:
        v = manningVelocity(
            manningN=0.013,
            hydraulicRadius=Length(0.05),
            slope=0.01,
        )
        assert v.metersPerSecond == pytest.approx(1.044, abs=2e-3)

        q = manningFlowFull(
            Diameter.mm(100),
            manningN=0.013,
            slope=0.01,
        )
        assert q.cubicMetersPerSecond == pytest.approx(0.0051654, abs=1e-4)
        assert manning_velocity(0.013, Length(0.05), 0.01).meters_per_second == v.meters_per_second
        assert manning_flow_full(Diameter.mm(100), 0.013, 0.01).cubic_meters_per_second == q.cubic_meters_per_second

    def test_pump_and_pressure_head(self) -> None:
        p = hydraulicPower(flow=FlowRate(0.02), head=Head(30))
        assert p.watts == pytest.approx(5886.0, abs=1e-9)
        assert hydraulic_power(FlowRate(0.02), Head(30)).watts == pytest.approx(5886.0, abs=1e-9)

        ps = shaftPower(flow=FlowRate(0.02), head=Head(30), efficiency=0.7)
        assert ps.watts == pytest.approx(8408.5714286, abs=1e-6)
        assert shaft_power(FlowRate(0.02), Head(30), 0.7).watts == ps.watts

        assert pressureFromHead(Head(10)).pascals == pytest.approx(98100.0, abs=1e-6)
        assert headFromPressure(Pressure(98100)).meters == pytest.approx(10.0, abs=1e-9)
        back = head_from_pressure(pressure_from_head(Head(7.5)))
        assert back.meters == pytest.approx(7.5, abs=1e-9)


# ===========================================================================
# 3. Pressure Field (pressure_field_test.dart)
# ===========================================================================


class TestPressureField:
    def test_idw(self) -> None:
        nodes_single = [FieldNode(0, 0, 100)]
        assert idw(nodes_single, 0, 0) == 100.0
        assert idw(nodes_single, 5, 5) == 100.0

        nodes_two = [FieldNode(0, 0, 10), FieldNode(10, 0, 100)]
        assert idw(nodes_two, 0, 0) == 10.0

        nodes_eq = [FieldNode(0, 0, 0), FieldNode(10, 0, 100)]
        assert idw(nodes_eq, 5, 0) == pytest.approx(50.0, abs=1e-9)
        assert idw(nodes_eq, 2, 0, power=2) == pytest.approx(5.882352941, abs=1e-6)

        assert math.isnan(idw([], 0, 0))

    def test_normalize(self) -> None:
        assert normalize(50, 0, 100) == pytest.approx(0.5, abs=1e-12)
        assert normalize(0, 0, 100) == pytest.approx(0.0, abs=1e-12)
        assert normalize(100, 0, 100) == pytest.approx(1.0, abs=1e-12)
        assert normalize(150, 0, 100) == 1.0
        assert normalize(-50, 0, 100) == 0.0
        assert normalize(5, 5, 5) == 0.5

    def test_sample_field_and_scalar_field(self) -> None:
        field = sampleField(
            nodes=[FieldNode(0, 0, 42)],
            bounds=FieldBounds(0, 0, 10, 10),
            resolution=5,
        )
        assert field.cols == 2
        assert field.rows == 2
        assert len(field.values) == 4
        assert field.min == pytest.approx(42.0, abs=1e-9)
        assert field.max == pytest.approx(42.0, abs=1e-9)
        assert field.centerX(0) == pytest.approx(2.5, abs=1e-12)
        assert field.centerY(1) == pytest.approx(7.5, abs=1e-12)

        field2 = sample_field(
            nodes=[FieldNode(0, 0, 0), FieldNode(10, 10, 100)],
            bounds=FieldBounds(minX=0, minY=0, maxX=10, maxY=10),
            resolution=5,
        )
        assert field2.min >= 0.0
        assert field2.max <= 100.0

        sf = ScalarField(
            cols=2,
            rows=2,
            cellSize=1,
            originX=0,
            originY=0,
            values=[0, 25, 50, 100],
        )
        assert sf.valueAt(0, 0) == 0
        assert sf.valueAt(1, 0) == 25
        assert sf.valueAt(0, 1) == 50
        assert sf.valueAt(1, 1) == 100
        assert sf.value_at(1, 1) == 100
        assert normalizeField(sf) == [0.0, 0.25, 0.5, 1.0]
        assert normalize_field(sf) == [0.0, 0.25, 0.5, 1.0]


# ===========================================================================
# 4. Geometry: ScaleCalibration & BuildingLevels (geometry_test.dart + building_datum_test.dart)
# ===========================================================================


class TestGeometryBuildingAndScale:
    def test_scale_calibration(self) -> None:
        assert ShimScaleCalibration is ScaleCalibration
        cal = ScaleCalibration.fromReference(
            pixelDistance=200,
            realDistance=Length(5.0),
        )
        assert cal.metersPerPixel == pytest.approx(0.025, abs=1e-12)
        assert cal.meters_per_pixel == pytest.approx(0.025, abs=1e-12)
        assert cal.lengthForPixels(200).meters == pytest.approx(5.0, abs=1e-12)
        assert cal.pixelsForLength(Length(2.5)) == pytest.approx(100.0, abs=1e-12)
        assert cal.areaForPixels(10000).squareMeters == pytest.approx(6.25, abs=1e-12)
        assert str(ScaleCalibration(0.025)) == "ScaleCalibration(2.5000e-2 m/px)"

    def test_building_levels_basic_and_clamping(self) -> None:
        levels = BuildingLevels([
            Floor("Ground", Length(4.0)),
            Floor("Level 1", Length(3.5)),
            Floor("Level 2", Length(3.5)),
        ])
        assert levels.elevationOf(0).meters == 0.0
        assert levels.elevationOf(1).meters == pytest.approx(4.0, abs=1e-12)
        assert levels.elevationOf(2).meters == pytest.approx(7.5, abs=1e-12)

        assert levels.riserLength(0, 2).meters == pytest.approx(7.5, abs=1e-12)
        assert levels.riserLength(2, 0).meters == pytest.approx(7.5, abs=1e-12)
        assert levels.riserLength(1, 1).meters == 0.0

        assert levels.totalHeight.meters == pytest.approx(11.0, abs=1e-12)
        assert levels.levelCount == 3
        assert levels.floorHeightOf(0).meters == pytest.approx(4.0, abs=1e-12)
        assert levels.floorHeightOf(2).meters == pytest.approx(3.5, abs=1e-12)

        assert levels.ceilingElevationOf(0).meters == pytest.approx(3.7, abs=1e-12)
        assert levels.ceilingElevationOf(2).meters == pytest.approx(10.7, abs=1e-12)

        assert levels.fixtureElevationOf(0).meters == pytest.approx(1.1, abs=1e-12)
        assert levels.fixtureElevationOf(1).meters == pytest.approx(5.1, abs=1e-12)

        m = MountingHeights(ceilingDrop=Length(0.5), fixtureHeight=Length(0.9))
        assert m.copyWith(airUnitConnection=Length(2.2)).air_unit_connection.meters == pytest.approx(2.2, abs=1e-12)
        assert levels.ceilingElevationOf(0, m).meters == pytest.approx(3.5, abs=1e-12)
        assert levels.fixtureElevationOf(0, m).meters == pytest.approx(0.9, abs=1e-12)

        assert levels.roofElevation.meters == pytest.approx(11.0, abs=1e-12)

        # Out-of-range clamping (§10 safety)
        assert levels.elevationOf(99).meters == pytest.approx(levels.elevationOf(2).meters, abs=1e-12)
        assert levels.elevationOf(-3).meters == pytest.approx(levels.elevationOf(0).meters, abs=1e-12)
        assert levels.floorHeightOf(99).meters == pytest.approx(levels.floorHeightOf(2).meters, abs=1e-12)
        assert levels.ceilingElevationOf(99).meters == pytest.approx(levels.ceilingElevationOf(2).meters, abs=1e-12)
        assert levels.fixtureElevationOf(99).meters == pytest.approx(levels.fixtureElevationOf(2).meters, abs=1e-12)

    def test_building_datum_and_basements(self) -> None:
        with_basement = BuildingLevels(
            [
                Floor("Basement 1", Length(3.0)),
                Floor("Ground", Length(4.0)),
                Floor("Level 1", Length(3.5)),
            ],
            groundIndex=1,
        )
        assert with_basement.elevationOf(1).meters == 0.0
        assert with_basement.elevationOf(0).meters == pytest.approx(-3.0, abs=1e-9)
        assert with_basement.elevationOf(2).meters == pytest.approx(4.0, abs=1e-9)

        assert with_basement.totalHeight.meters == pytest.approx(10.5, abs=1e-9)
        assert with_basement.roofElevation.meters == pytest.approx(7.5, abs=1e-9)

        bottom = BuildingLevels([
            Floor("Basement 1", Length(3.0)),
            Floor("Ground", Length(4.0)),
            Floor("Level 1", Length(3.5)),
        ])
        for a in range(3):
            for b in range(3):
                d_bottom = bottom.elevation_of(b).meters - bottom.elevation_of(a).meters
                d_ground = with_basement.elevation_of(b).meters - with_basement.elevation_of(a).meters
                assert d_ground == pytest.approx(d_bottom, abs=1e-9)

        bad = BuildingLevels([Floor("Only", Length(3.0))], groundIndex=9)
        assert bad.elevationOf(0).meters == 0.0
        assert bad.roofElevation.meters == pytest.approx(3.0, abs=1e-9)


# ===========================================================================
# 5. Structural Grid (structural_grid_test.dart)
# ===========================================================================


def _gl(lid: str, fam: GridFamily, pos: float, label: str, sheet: str = "s") -> GridLine:
    return GridLine(id=lid, sheetId=sheet, family=fam, position=pos, label=label)


def _grid_shape(g: NormalizedGrid) -> list[str]:
    return [
        *[f"{line.family.value}:{line.position}:{line.label}" for line in g.lines],
        f"dc{g.droppedCoincident} dl{g.droppedLabel} dr{g.droppedOutOfRange}",
    ]


class TestStructuralGrid:
    def test_label_validity(self) -> None:
        for ok in ["A", "a", "1", "A1", "ZZZ", "999", " B ", "a1b"]:
            assert isValidGridLabel(ok) is True, ok
            assert is_valid_grid_label(ok) is True
        for bad in ["", "   ", "AAAA", "A'", "A-1", "A 1", "1.5", "É"]:
            assert isValidGridLabel(bad) is False, bad
        assert canonicalGridLabel(" b2 ") == "B2"
        assert canonical_grid_label("A'") is None

    def test_label_total_ordering(self) -> None:
        sequences = [
            ["1", "2", "9", "10", "99", "100"],
            ["A", "B", "Z", "AA", "AB", "ZZ", "AAA"],
            ["1", "01", "001"],
            ["9", "A", "A1", "B1"],
            ["010", "11", "ZZ"],
            ["10", "100", "A", "Z9", "AAA"],
        ]
        for asc in sequences:
            for i in range(len(asc)):
                for j in range(len(asc)):
                    assert _sign(compareGridLabels(asc[i], asc[j])) == _sign(i - j)
                    assert _sign(compare_grid_labels(asc[i], asc[j])) == _sign(i - j)

    def test_label_successor_and_sequences(self) -> None:
        table: dict[str, str | None] = {
            "7": "8",
            "9": "10",
            "99": "100",
            "999": None,
            "07": "08",
            "09": "10",
            "A": "B",
            "Z": "AA",
            "AZ": "BA",
            "ZZ": "AAA",
            "ZZZ": None,
            "A1": "A2",
            "A9": "A10",
            "A99": None,
            "AB9": None,
            "1A": None,
            "A'": None,
            "b": "C",
        }
        for k, v in table.items():
            assert gridLabelSuccessor(k) == v, k

        assert firstGridLabel(GridFamily.column) == "A"
        assert firstGridLabel(GridFamily.row) == "1"
        cols = list(canonicalGridLabels(GridFamily.column))
        assert len(cols) == 18278
        assert cols[:3] == ["A", "B", "C"]
        assert cols[26] == "AA"
        assert cols[-1] == "ZZZ"

        rows = list(canonicalGridLabels(GridFamily.row))
        assert len(rows) == 999
        assert rows[0] == "1"
        assert rows[-1] == "999"

    def test_next_grid_label(self) -> None:
        assert nextGridLabel([], GridFamily.column) == "A"
        assert nextGridLabel([], GridFamily.row) == "1"
        assert nextGridLabel(["A", "B"], GridFamily.column) == "C"
        assert nextGridLabel(["1", "2", "10"], GridFamily.row) == "11"
        assert nextGridLabel(["A", "C"], GridFamily.column) == "D"
        assert nextGridLabel(["A", "ZZZ"], GridFamily.column) == "B"
        assert nextGridLabel(["1", "2", "999"], GridFamily.row) == "3"
        assert nextGridLabel(["A", "B", "1A"], GridFamily.column) == "C"
        assert nextGridLabel(list(canonicalGridLabels(GridFamily.row)), GridFamily.row) is None

        rng = random.Random(20261128)
        alphabet = "ABYZ0189"
        for _ in range(400):
            used = {
                "".join(rng.choice(alphabet) for _ in range(1 + rng.randrange(3)))
                for _ in range(rng.randrange(12))
            }
            for fam in GridFamily:
                nxt = nextGridLabel(used, fam)
                assert nxt is not None
                assert isValidGridLabel(nxt)
                assert nxt not in used

    def test_range_and_offsets(self) -> None:
        assert gridPositionAllowed(-100, 1000) is True
        assert gridPositionAllowed(1100, 1000) is True
        assert gridPositionAllowed(-100.5, 1000) is False
        assert gridPositionAllowed(1100.5, 1000) is False
        assert gridPositionAllowed(500, 1000) is True
        assert gridPositionAllowed(math.nan, 1000) is False
        assert gridPositionAllowed(math.inf, None) is False
        assert gridPositionAllowed(1e7, None) is True
        assert gridPositionAllowed(-1e7, 0) is True

        assert gridOffsetPx(6000, 0.02) == pytest.approx(300.0, abs=1e-9)
        assert gridOffsetPx(-7200, 0.05) == pytest.approx(-144.0, abs=1e-9)
        assert gridOffsetPx(6000, None) is None
        assert gridOffsetPx(6000, 0) is None
        assert gridOffsetPx(math.nan, 0.02) is None

    def test_normalized_grid(self) -> None:
        g = normalizedGrid(
            [
                _gl("c", GridFamily.column, 300, "C"),
                _gl("a", GridFamily.column, 100, "a"),
                _gl("r1", GridFamily.row, 50, "1"),
                _gl("b", GridFamily.column, 200, "B"),
                _gl("x", GridFamily.column, 999, "X", sheet="other"),
            ],
            "s",
            sheetWidthPx=1000,
            sheetHeightPx=800,
        )
        assert [c.label for c in g.columns] == ["A", "B", "C"]
        assert [c.position for c in g.columns] == [100.0, 200.0, 300.0]
        assert [r.label for r in g.rows] == ["1"]
        assert g.dropped == 0
        assert g.isEmpty is False

        # Coincident lines
        g2 = normalizedGrid(
            [
                _gl("1", GridFamily.column, 100.4, "B"),
                _gl("2", GridFamily.column, 100.0, "C"),
                _gl("3", GridFamily.column, 101.0, "A"),
            ],
            "s",
        )
        assert [c.label for c in g2.columns] == ["C", "A"]
        assert g2.droppedCoincident == 1
        assert g2.droppedLabel == 0

        # Same position: smaller label wins across all 6 permutations of ['010', '11', 'ZZ']
        labels = ["010", "11", "ZZ"]
        for order in [(0, 1, 2), (0, 2, 1), (1, 0, 2), (1, 2, 0), (2, 0, 1), (2, 1, 0)]:
            gp = normalized_grid(
                [_gl(f"id{i}", GridFamily.row, 10, labels[i]) for i in order],
                "s",
            )
            assert [r.label for r in gp.rows] == ["010"]
            assert gp.dropped_coincident == 2

        # Duplicate label & combined step 3 before step 4
        g_comb = normalizedGrid(
            [
                _gl("1", GridFamily.column, 100, "A"),
                _gl("2", GridFamily.column, 300, "A"),
                _gl("3", GridFamily.column, 300.5, "B"),
                _gl("4", GridFamily.column, 500, "C"),
            ],
            "s",
        )
        assert [f"{c.label}@{c.position}" for c in g_comb.columns] == ["A@100.0", "C@500.0"]
        assert g_comb.droppedCoincident == 1
        assert g_comb.droppedLabel == 1

        # Invalid label and out-of-range position
        g_drop = normalizedGrid(
            [
                _gl("1", GridFamily.column, 100, "A'"),
                _gl("2", GridFamily.column, 100, "ABCD"),
                _gl("3", GridFamily.column, 1200, "B"),
                _gl("4", GridFamily.column, math.nan, "C"),
                _gl("5", GridFamily.row, -81, "1"),
                _gl("6", GridFamily.row, -80, "2"),
                _gl("7", GridFamily.column, 1100, "D"),
            ],
            "s",
            sheetWidthPx=1000,
            sheetHeightPx=800,
        )
        assert [c.label for c in g_drop.columns] == ["D"]
        assert [r.label for r in g_drop.rows] == ["2"]
        assert g_drop.droppedLabel == 2
        assert g_drop.droppedOutOfRange == 3
        assert g_drop.droppedCoincident == 0

        # Idempotent + 200 seeded shuffle/rename trials
        rng = random.Random(77)
        pool = ["A", "B", "C", "D", "1", "2", "3", "10", "X'", "AA"]
        for _ in range(200):
            lines = [
                _gl(
                    f"id{i}",
                    GridFamily.column if rng.choice([True, False]) else GridFamily.row,
                    (rng.randrange(24) - 4) * 50.0 + rng.randrange(3) * 0.4,
                    rng.choice(pool),
                )
                for i in range(4 + rng.randrange(14))
            ]
            base = normalizedGrid(lines, "s", sheetWidthPx=800, sheetHeightPx=600)
            twice = normalizedGrid(base.lines, "s", sheetWidthPx=800, sheetHeightPx=600)
            assert twice.dropped == 0
            shuffled = list(lines)
            rng.shuffle(shuffled)
            renamed = [shuffled[i].copyWith(id=f"zz{len(shuffled) - i}") for i in range(len(shuffled))]
            other = normalizedGrid(renamed, "s", sheetWidthPx=800, sheetHeightPx=600)
            assert _grid_shape(other) == _grid_shape(base)
            for fam_lines in (base.columns, base.rows):
                for i in range(1, len(fam_lines)):
                    assert fam_lines[i].position - fam_lines[i - 1].position >= K_GRID_MIN_SEPARATION_PX
                assert len({x.label for x in fam_lines}) == len(fam_lines)

    def test_grid_transfer(self) -> None:
        out = transferGrid(
            [
                _gl("a", GridFamily.column, 100, "A"),
                _gl("1", GridFamily.row, 50, "1"),
            ],
            GridTransfer(scaleX=2, offsetX=10, scaleY=0.5, offsetY=-5),
        )
        assert out[0] == TransferredGridLine(family=GridFamily.column, position=210.0, label="A")
        assert out[1] == TransferredGridLine(family=GridFamily.row, position=20.0, label="1")
        assert GridTransfer.identity.isIdentity is True
        id_out = transferGrid([_gl("a", GridFamily.column, 123.5, "A")], GridTransfer.identity)
        assert id_out[0].position == 123.5


# ===========================================================================
# 6. SNI Standards Profile (sni_test.dart)
# ===========================================================================


class TestSniProfile:
    def test_seeded_pressures_and_velocities(self) -> None:
        profile = SniProfile()
        assert isinstance(profile, StandardsProfile)
        assert FixtureType is PlumbingFixture

        v_faucet = profile.minResidualPressureFaucet
        assert v_faucet.value.inKiloPascals == pytest.approx(49.033, abs=1e-3)
        assert v_faucet.verified is True

        v_valve = profile.minResidualPressureFlushValve
        assert v_valve.value.inKiloPascals == pytest.approx(98.0665, abs=1e-3)
        assert v_valve.verified is True

        v_relief = profile.mandatoryPressureReliefThreshold
        assert v_relief.value.inKiloPascals == pytest.approx(490.33, abs=1e-2)
        assert v_relief.verified is True

        v_max = profile.maxFixtureStaticPressure
        assert v_max.value.inKiloPascals == pytest.approx(392.27, abs=1e-2)
        assert v_max.verified is True

        assert profile.maxSupplyVelocity.value.metersPerSecond == 2.0
        assert profile.maxSupplyVelocity.verified is True
        assert profile.maxDrainVelocity.verified is False
        assert profile.demandMethod.verified is True
        assert "UBAP" in profile.demandMethod.value

    def test_fixture_unit_loads(self) -> None:
        profile = SniProfile()
        assert profile.fixtureUnitLoad(PlumbingFixture.waterClosetFlushValve) == 6.0
        assert (
            profile.fixtureUnitLoad(
                PlumbingFixture.waterClosetFlushValve, occupancy=Occupancy.public
            )
            == 10.0
        )
        assert profile.fixtureUnitLoad(PlumbingFixture.waterClosetFlushTank) == 2.5
        assert (
            profile.fixtureUnitLoad(
                PlumbingFixture.waterClosetFlushTank, occupancy=Occupancy.assembly
            )
            == 3.5
        )
        assert profile.fixtureUnitLoad(PlumbingFixture.urinalFlushValve) == 5.0
        assert (
            profile.fixtureUnitLoad(PlumbingFixture.urinalFlushValve, occupancy=Occupancy.assembly)
            == 6.0
        )
        assert profile.fixtureUnitLoad(PlumbingFixture.lavatory) == 1.0
        assert profile.fixtureUnitLoad(PlumbingFixture.shower) == 2.0
        assert profile.fixtureUnitLoad(PlumbingFixture.bathtub) == 4.0
        for f in PlumbingFixture:
            for o in Occupancy:
                assert profile.fixture_unit_load(f, occupancy=o) > 0

        assert isFlushValveFixture(PlumbingFixture.waterClosetFlushValve) is True
        assert isFlushValveFixture(PlumbingFixture.urinalFlushValve) is True
        assert isFlushValveFixture(PlumbingFixture.waterClosetFlushTank) is False
        assert isFlushValveFixture(None) is False

    def test_demand_curve_and_extrapolation(self) -> None:
        profile = SniProfile()
        assert profile.probableFlowForFixtureUnits(0).cubicMetersPerSecond == 0.0
        assert profile.probableFlowForFixtureUnits(3000).inLitersPerSecond == pytest.approx(
            27.233, abs=1e-2
        )
        assert profile.demandCurveExceeded(3000) is False
        assert profile.demandCurveExceeded(3000.1) is True
        assert profile.probableFlowForFixtureUnits(100000).inLitersPerSecond == pytest.approx(
            27.23333 + 97000 * (27.23333 - 20.25) / 1000, abs=1e-2
        )
        assert profile.probableFlowForFixtureUnits(100).inLitersPerSecond == pytest.approx(
            3.0333, abs=1e-3
        )
        assert profile.probableFlowForFixtureUnits(
            100, system=FlushSystem.flushValve
        ).inLitersPerSecond == pytest.approx(4.0333, abs=1e-3)
        assert profile.probableFlowForFixtureUnits(75).inLitersPerSecond == pytest.approx(
            2.4333, abs=1e-3
        )
        assert (
            profile.probableFlowForFixtureUnits(50, system=FlushSystem.flushValve).cubicMetersPerSecond
            > profile.probableFlowForFixtureUnits(50).cubicMetersPerSecond
        )
        assert profile.probableFlowForFixtureUnits(
            1000, system=FlushSystem.flushValve
        ).cubicMetersPerSecond == pytest.approx(
            profile.probableFlowForFixtureUnits(1000).cubicMetersPerSecond, abs=1e-12
        )

        for sys in FlushSystem:
            prev = -1.0
            for fu in [0, 10, 50, 100, 200, 500, 1000, 2000, 3000]:
                q = profile.probable_flow_for_fixture_units(float(fu), system=sys).cubic_meters_per_second
                assert q >= prev
                prev = q

        for step in range(1, 101):
            fu = step * 10.0
            valve = profile.probable_flow_for_fixture_units(fu, system=FlushSystem.flushValve).cubic_meters_per_second
            tank = profile.probable_flow_for_fixture_units(fu, system=FlushSystem.flushTank).cubic_meters_per_second
            assert valve >= tank - 1e-12

    def test_verify_checklist_materials_and_tanks(self) -> None:
        profile = SniProfile()
        checklist = profile.verifyChecklist
        assert len(checklist) > 0
        assert all(v.isUnverified for v in checklist)
        assert not any("flush valve" in v.citation for v in checklist)
        assert profile.mandatoryPressureReliefThreshold.status is VerificationStatus.sniVerbatim
        assert profile.minResidualPressureFaucet.status is VerificationStatus.sniVerbatim
        assert profile.maxSupplyVelocity.status is VerificationStatus.sniVerbatim
        assert profile.maxFixtureStaticPressure.status is VerificationStatus.sniVerbatim
        assert profile.maxDrainVelocity.status is VerificationStatus.notAnSniClause

        for m in PipeMaterial:
            assert profile.hazenWilliamsC(m) > 0
            assert profile.absoluteRoughness(m).meters > 0

        # Tank ladder & daily demand helpers
        assert standardTankLitres(100) == 250.0
        assert standardTankLitres(1000) == 1000.0
        assert standardTankLitres(10001) == 15000.0
        assert standardTankLitres(105000) == 110000.0
        assert dailyDemandPerPersonDefault(Occupancy.private) == 120.0
        assert dailyDemandPerPersonDefault(Occupancy.public) == 50.0
        assert dailyDemandPerPersonDefault(Occupancy.assembly) == 10.0
        hotel = dailyDemandUseNamed("Hotel berbintang")
        assert hotel is not None and hotel.litres == 250.0 and hotel.unit == "tempat tidur"
        assert dailyDemandUseNamed("Nonexistent") is None


# ===========================================================================
# 7. PUIL Electrical Standards Profile (puil_test.dart)
# ===========================================================================


class TestPuilProfile:
    def test_identity_voltages_and_vd(self) -> None:
        p = PuilProfile()
        assert isinstance(p, ElectricalStandardsProfile)
        assert "PUIL" in p.name
        assert "SNI 0225:2011" in p.revision
        assert "PanelMaker" in p.provenanceNote

        assert p.nominalLineVoltage.value.volts == 400.0
        assert p.nominalSinglePhaseVoltage.value.volts == 220.0
        assert p.nominalPhaseVoltage.value.volts == 230.0
        assert p.nominalFrequencyHz.value == 50.0
        assert p.nominalLineVoltage.isUnverified is True

        assert p.maxVoltageDropGeneral.value == 0.05
        assert p.maxVoltageDropGeneral.isUnverified is False
        assert p.maxVoltageDropGeneral.status is VerificationStatus.sniVerbatim
        assert p.maxVoltageDropLighting.value == 0.03
        assert p.continuousLoadFactor.value == 1.25

    def test_sections_and_ampacity(self) -> None:
        p = PuilProfile()
        assert len(p.standardSectionsMm2) == 16
        assert p.standardSectionsMm2[0] == 1.5
        assert p.standardSectionsMm2[-1] == 300.0
        assert p.aluminiumMinSectionMm2 == 16.0

        assert p.minSectionMm2(lighting=True, trunk=False, threePhase=False) == 1.5
        assert p.minSectionMm2(lighting=False, trunk=False, threePhase=False) == 2.5
        assert p.minSectionMm2(lighting=False, trunk=True, threePhase=True) == 4.0
        assert p.minSectionMm2(lighting=False, trunk=True, threePhase=False) == 2.5

        assert p.ampacity(1.5).amperes == 15.5
        assert p.ampacity(16).amperes == 68.0
        assert p.ampacity(300).amperes == 394.0
        assert p.ampacity(1.5, method=CableInstallMethod.buried).amperes == 18.0
        assert p.ampacity(300, method=CableInstallMethod.buried).amperes == 316.0
        assert p.ampacity(16, insulation=ConductorInsulation.xlpe).amperes == 88.0
        assert p.ampacity(16, material=ConductorMaterial.aluminum).amperes == pytest.approx(
            53.04, abs=1e-9
        )
        assert p.ampacity(50, method=CableInstallMethod.wall).amperes == 144.0
        assert p.ampacity(50, method=CableInstallMethod.tray).amperes == 160.0
        assert p.ampacity(2.0).amperes == 0.0

        for csa in p.standardSectionsMm2:
            pvc_b1 = p.ampacity(csa, method=CableInstallMethod.conduit, insulation=ConductorInsulation.pvc).amperes
            pvc_c = p.ampacity(csa, method=CableInstallMethod.wall, insulation=ConductorInsulation.pvc).amperes
            pvc_e = p.ampacity(csa, method=CableInstallMethod.air, insulation=ConductorInsulation.pvc).amperes
            assert 0 < pvc_b1 < pvc_c < pvc_e
            for m in CableInstallMethod:
                assert (
                    p.ampacity(csa, method=m, insulation=ConductorInsulation.pvc).amperes
                    <= p.ampacity(csa, method=m, insulation=ConductorInsulation.xlpe).amperes
                )

    def test_impedance_derating_protection_earthing_busbar_and_checklist(self) -> None:
        p = PuilProfile()
        assert p.conductorResistanceOhmPerKm(50) == 0.463
        assert p.conductorResistanceOhmPerKm(1.5) == 14.5
        assert p.conductorResistanceOhmPerKm(
            50, material=ConductorMaterial.aluminum
        ) == pytest.approx(0.463 * 1.61, abs=1e-12)
        assert p.conductorReactanceOhmPerKm == 0.08

        assert p.ambientTempFactors(ConductorInsulation.pvc)[30.0] == 1.0
        assert p.ambientTempFactors(ConductorInsulation.pvc)[40.0] == 0.87
        assert p.ambientTempFactors(ConductorInsulation.xlpe)[40.0] == 0.91
        assert p.groupingFactors[1.0] == 1.0
        assert p.groupingFactors[9.0] == 0.5
        assert p.groupingFactors[12.0] == 0.45
        assert p.soilThermalResistivityFactors[2.5] == 1.0
        assert p.soilThermalResistivityReferenceKmW == 2.5
        assert p.groundTempFactors(ConductorInsulation.pvc)[20.0] == 1.0
        assert p.depthOfLayingFactors[0.5] == 1.0

        assert p.mcbRatingsA[0] == 6
        assert p.mcbRatingsA[-1] == 63
        assert p.mccbRatingsA[0] == 80
        assert p.mccbRatingsA[-1] == 1600
        assert p.acbRatingsA == [2000.0, 2500.0, 3200.0, 4000.0]
        ratings = p.standardBreakerRatingsA
        assert len(ratings) == len(p.mcbRatingsA) + len(p.mccbRatingsA) + len(p.acbRatingsA)
        assert all(ratings[i] > ratings[i - 1] for i in range(1, len(ratings)))

        assert p.breakerClassFor(63) is BreakerClass.mcb
        assert p.breakerClassFor(63).code == "MCB"
        assert p.breakerClassFor(63).hasTripCurve is True
        assert p.breakerClassFor(80) is BreakerClass.mccb
        assert p.breakerClassFor(80).has_trip_curve is False
        assert p.breakerClassFor(1600) is BreakerClass.mccb
        assert p.breakerClassFor(2000) is BreakerClass.acb
        assert p.breakerClassFor(2000).code == "ACB"
        assert BreakerClassCode is BreakerClass

        assert p.recommendedCurve(lighting=True, motor=False) is BreakerCurve.b
        assert p.recommendedCurve(lighting=False, motor=True) is BreakerCurve.d
        assert p.recommendedCurve(lighting=False, motor=False) is BreakerCurve.c

        assert p.peConductorSizeMm2(10) == 10
        assert p.peConductorSizeMm2(16) == 16
        assert p.peConductorSizeMm2(25) == 16
        assert p.peConductorSizeMm2(70) == 35
        assert p.peConductorSizeMm2(240) == 120

        assert p.neutralConductorSizeMm2(25) == 25
        assert p.neutralConductorSizeMm2(50, reduced=True) == 25
        assert p.neutralConductorSizeMm2(10, reduced=True) == 10

        assert p.mainEarthingConductorMm2(10) == 16
        assert p.mainEarthingConductorMm2(70) == 50
        assert p.mainBondingConductorMm2(10) == 6
        assert p.mainBondingConductorMm2(50) == 25
        assert p.mainBondingConductorMm2(120) == 25

        assert p.maxEarthResistance.value.ohms == 5.0
        assert p.maxEarthResistance.isUnverified is False

        assert len(p.copperBusbarTable) == 13
        assert isinstance(p.copperBusbarTable[0], CopperBarSize)
        assert p.maxBusbarSectionCurrentA.amperes == 1430.0
        assert p.busbarShortTimeDensityAPerMm2 == 80.0
        assert p.busbarPeakFactor(4.0) == 1.5
        assert p.busbarPeakFactor(15.0) == 2.0
        assert p.busbarPeakFactor(100.0) == 2.2

        assert len(p.verifyChecklist) > 0
        assert all(v.isUnverified for v in p.verifyChecklist)
        assert all(v.status is not VerificationStatus.sniVerbatim for v in p.verifyChecklist)
        assert any("Supreme Cable" in v.citation for v in p.verifyChecklist)


# ===========================================================================
# 8. Ventilation Standards Profile (ventilation_test.dart)
# ===========================================================================


class TestVentilationProfile:
    def test_recommended_ach_and_provenance(self) -> None:
        profile = SniVentilationProfile()
        assert isinstance(profile, VentilationStandardsProfile)
        assert profile.recommendedAch(RoomType.office).value == pytest.approx(6.0, abs=1e-9)
        assert (
            profile.recommendedAch(RoomType.commercialKitchen).value
            > profile.recommendedAch(RoomType.office).value
        )

        expected = {
            RoomType.office: 6.0,
            RoomType.restaurant: 6.0,
            RoomType.retail: 6.0,
            RoomType.classroom: 8.0,
            RoomType.lobby: 4.0,
            RoomType.corridor: 4.0,
            RoomType.toilet: 10.0,
            RoomType.commercialKitchen: 20.0,
        }
        for rt, ach in expected.items():
            assert profile.recommendedAch(rt).value == pytest.approx(ach, abs=1e-9)

        assert "Tabel 4.4.1" in profile.recommendedAch(RoomType.office).citation
        assert "Tabel 4.4.1" not in profile.recommendedAch(RoomType.bedroom).citation

        table_rooms = set(expected.keys())
        for rt in RoomType:
            v = profile.recommended_ach(rt)
            assert v.value > 0.0
            if rt in table_rooms:
                assert v.verified is True
                assert v.status is VerificationStatus.sniVerbatim
            else:
                assert v.verified is False
                assert v.status is VerificationStatus.notAnSniClause
                assert v.isUnverified is True

        v_off = profile.recommendedAch(RoomType.office)
        assert v_off.note is not None and "Office" in v_off.note

    def test_cooling_load_grille_application_and_extract(self) -> None:
        profile = SniVentilationProfile()
        assert profile.coolingLoadDensityBtuPerHrM2(RoomType.office).value == pytest.approx(
            600.0, abs=1e-9
        )
        assert (
            profile.coolingLoadDensityBtuPerHrM2(RoomType.serverRoom).value
            > profile.coolingLoadDensityBtuPerHrM2(RoomType.office).value
        )
        for rt in RoomType:
            v = profile.cooling_load_density_btu_per_hr_m2(rt)
            assert v.value > 0.0
            assert v.status is VerificationStatus.notAnSniClause
            assert v.verified is False
            assert roomTypeLabel(rt) != ""
            assert profile.grilleApplicationFor(rt) in list(GrilleApplication)

        assert profile.grilleApplicationFor(RoomType.bedroom) == GrilleApplication.bedroom
        assert profile.grilleApplicationFor(RoomType.office) == GrilleApplication.office
        assert profile.grilleApplicationFor(RoomType.serverRoom) == GrilleApplication.industrial
        assert roomTypeLabel(RoomType.commercialKitchen) == "Commercial kitchen"

        assert isExtractRoomType(RoomType.toilet) is True
        assert isExtractRoomType(RoomType.commercialKitchen) is True
        assert isExtractRoomType(RoomType.office) is False

        assert len(profile.verifyChecklist) > 0
        assert all(v.isUnverified for v in profile.verifyChecklist)


# ===========================================================================
# 9. Pipe Products, Duct Products, and Custom Fixtures
#    (mep_materials_test.dart + custom_fixture_test.dart)
# ===========================================================================


class TestProductsAndCustomFixture:
    def test_pipe_products(self) -> None:
        assert ShimPipeProduct is PipeProduct
        assert hazenWilliamsCFor(PipeProduct.pprPn16) == 150
        assert hazenWilliamsCFor(PipeProduct.pvcAw) == 150
        assert hazenWilliamsCFor(PipeProduct.hdpe) == 150
        assert hazenWilliamsCFor(PipeProduct.castIron) == 110
        assert hazenWilliamsCFor(PipeProduct.castIron) < hazenWilliamsCFor(PipeProduct.pvcAw)

        assert roughnessFor(PipeProduct.pprPn16).inMillimeters == pytest.approx(0.0015, abs=1e-9)
        assert roughnessFor(PipeProduct.acousticPvc).inMillimeters == pytest.approx(0.0015, abs=1e-9)
        assert roughnessFor(PipeProduct.castIron).inMillimeters == pytest.approx(0.25, abs=1e-9)
        assert roughnessFor(PipeProduct.castIron).meters > roughnessFor(PipeProduct.pvcAw).meters

        assert pressureRatingFor(PipeProduct.pprPn10).inBar == pytest.approx(10.0, abs=1e-9)  # type: ignore[union-attr]
        assert pressureRatingFor(PipeProduct.pprPn16).inBar == pytest.approx(16.0, abs=1e-9)  # type: ignore[union-attr]
        assert pressureRatingFor(PipeProduct.pprPn20).inBar == pytest.approx(20.0, abs=1e-9)  # type: ignore[union-attr]
        aw = pressureRatingFor(PipeProduct.pvcAw)
        assert aw is not None and aw.inBar == pytest.approx(9.80665, abs=1e-4)
        assert pressureRatingFor(PipeProduct.pvcD) is None
        assert pressureRatingFor(PipeProduct.pvcJis) is None
        assert pressureRatingFor(PipeProduct.castIron) is None
        assert pressureRatingFor(PipeProduct.acousticPvc) is None

        assert regimeFor(PipeProduct.pvcAw) is PipeRegime.pressurized
        assert regimeFor(PipeProduct.pvcD) is PipeRegime.gravity
        assert regimeFor(PipeProduct.castIron) is PipeRegime.gravity
        assert regimeFor(PipeProduct.hdpe) is PipeRegime.both
        assert labelFor(PipeProduct.pprPn16) == "PPR PN16"

        assert npsInches == NPS_INCHES
        assert npsInches[0] == 0.5
        assert npsInches[-1] == 12.0
        assert all(npsInches[i] > npsInches[i - 1] for i in range(1, len(npsInches)))
        assert npsToMm(0.5) == 15.0
        assert npsToMm(1.0) == 25.0
        assert npsToMm(2.0) == 50.0
        assert npsToMm(4.0) == 100.0
        assert npsToMm(12.0) == 300.0
        assert npsToMm(14.0) == 350.0
        assert mmToNps(npsToMm(1.0)) == 1.0
        assert mmToNps(npsToMm(4.0)) == 4.0
        assert mmToNps(50.0) == 2.0
        assert mmToNps(350.0) == 14.0

    def test_duct_products(self) -> None:
        assert ShimDuctProduct is DuctProduct
        assert ductLabelFor(DuctProduct.bjls) == "BJLS (galvanized steel)"
        assert ductLabelFor(DuctProduct.pu) == "PU pre-insulated panel"
        assert ductRoughnessFor(DuctProduct.pu).meters < ductRoughnessFor(DuctProduct.bjls).meters
        assert ductSheetAreaM2(DuctProduct.bjls) == pytest.approx(1.22 * 2.44, abs=1e-9)
        assert ductSheetAreaM2(DuctProduct.pu) == pytest.approx(1.2 * 4.0, abs=1e-9)

        assert bjlsThicknessMm(300.0) == 0.50
        assert bjlsThicknessMm(1000.0) == 0.70
        assert bjlsThicknessMm(2500.0) == 1.20
        assert bjlsThicknessMm(450.0) == 0.50
        assert bjlsThicknessMm(450.1) == 0.60
        assert bjlsThicknessMm(750.0) == 0.60
        assert bjlsThicknessMm(750.1) == 0.70
        assert bjlsThicknessMm(1200.0) == 0.70
        assert bjlsThicknessMm(1800.0) == 0.80
        assert bjlsThicknessMm(2100.0) == 1.00
        assert bjlsThicknessMm(2100.1) == 1.20

        prev = 0.0
        for side in [200.0, 450.0, 600.0, 900.0, 1500.0, 2000.0, 3000.0]:
            t = bjls_thickness_mm(side)
            assert t >= prev
            prev = t

        assert puPanelThicknessMm() == 20.0
        assert puPanelThicknessMm(panelThicknessMm=25.0) == 25.0

    def test_products_verify_checklists(self) -> None:
        assert pipeProductsVerifyChecklist is PIPE_PRODUCTS_VERIFY_CHECKLIST
        assert len(pipeProductsVerifyChecklist) == len(PipeProduct) + 1
        assert all(v.isUnverified and not v.verified for v in pipeProductsVerifyChecklist)
        assert all(v.status is not VerificationStatus.sniVerbatim for v in pipeProductsVerifyChecklist)
        assert any(v.status is VerificationStatus.notAnSniClause for v in pipeProductsVerifyChecklist)

        assert ductProductsVerifyChecklist is DUCT_PRODUCTS_VERIFY_CHECKLIST
        assert len(ductProductsVerifyChecklist) == 3
        assert all(v.isUnverified for v in ductProductsVerifyChecklist)
        assert all(v.status is not VerificationStatus.sniVerbatim for v in ductProductsVerifyChecklist)

    def test_custom_fixture(self) -> None:
        assert ShimCustomFixture is CustomFixture
        f = CustomFixture(
            id="cf1",
            name="Bidet spray",
            supplyUnits=1.5,
            drainageUnits=0.5,
            defaultMountingHeight=Length(0.4),
            isFlushValve=True,
        )
        back = CustomFixture.fromJson(f.toJson())
        assert back is not None
        assert back.id == "cf1"
        assert back.name == "Bidet spray"
        assert back.supplyUnits == 1.5
        assert back.drainageUnits == 0.5
        assert back.defaultMountingHeight is not None
        assert back.defaultMountingHeight.meters == 0.4
        assert back.isFlushValve is True

        f2 = CustomFixture(id="cf2", name="Mop sink", supplyUnits=2)
        j2 = f2.toJson()
        assert "mountingHeight_m" not in j2
        back2 = CustomFixture.fromJson(j2)
        assert back2 is not None
        assert back2.defaultMountingHeight is None
        assert back2.drainageUnits == 0.0
        assert back2.isFlushValve is False

        assert CustomFixture.fromJson(None) is None
        assert CustomFixture.fromJson("not a map") is None
        assert CustomFixture.fromJson({"name": "no id"}) is None
        assert CustomFixture.fromJson({"id": "x"}) is None
        assert CustomFixture.fromJson({"id": "", "name": "empty id"}) is None

        f3 = CustomFixture.fromJson({
            "id": "cf3",
            "name": "Plain",
            "supplyUnits": -5,
            "drainageUnits": True,  # bool must NOT be treated as num 1.0!
            "mountingHeight_m": False,
        })
        assert f3 is not None
        assert f3.supplyUnits == 0.0
        assert f3.drainageUnits == 0.0
        assert f3.defaultMountingHeight is None

        f4 = CustomFixture(id="cf4", name="Sink", defaultMountingHeight=Length(0.8))
        cleared = f4.copyWith(clearDefaultMountingHeight=True)
        assert cleared.defaultMountingHeight is None
        assert cleared.name == "Sink"

        wc = CustomFixture(id="cf9", name="Squat WC", drainageUnits=4, isWaterCloset=True)
        j_wc = wc.toJson()
        assert j_wc["isWaterCloset"] is True
        assert CustomFixture.fromJson(j_wc).isWaterCloset is True  # type: ignore[union-attr]

        plain = CustomFixture(id="cf10", name="Sink")
        assert "isWaterCloset" not in plain.toJson()
        assert CustomFixture.fromJson(plain.toJson()).isWaterCloset is False  # type: ignore[union-attr]
        assert CustomFixture.fromJson({"id": "a", "name": "A", "isWaterCloset": "yes"}).isWaterCloset is False  # type: ignore[union-attr]
        assert CustomFixture(id="a", name="A").copyWith(isWaterCloset=True).isWaterCloset is True


# ===========================================================================
# 10. Enum Serialization & Provenance Helpers
# ===========================================================================


class TestEnumsAndProvenance:
    def test_all_enums_are_str_enums_with_camel_case_and_index(self) -> None:
        assert PipeMaterial.galvanizedIron == "galvanizedIron"
        assert PipeMaterial.pvc.index == 0
        assert PipeMaterial.steel.index == 5
        assert FlushSystem.flushTank == "flushTank"
        assert FlushSystem.flushValve.index == 1
        assert VerificationStatus.sniVerbatim == "sniVerbatim"
        assert Occupancy.assembly.index == 2
        assert PlumbingFixture.waterClosetFlushValve == "waterClosetFlushValve"
        assert PipeProduct.pprPn16 == "pprPn16"
        assert DuctProduct.bjls == "bjls"
        assert RoomType.commercialKitchen == "commercialKitchen"
        assert GridFamily.column.index == 0
        assert GridFamily.row.index == 1

    def test_standard_value_str_and_revision(self) -> None:
        sv_unver = StandardValue(42.0, unit="kPa", citation="Test Cite", verified=False)
        assert "[UNVERIFIED]" in str(sv_unver)
        assert "42.0 kPa" in str(sv_unver)
        sv_ver = StandardValue(10.0, unit="m", citation="Verified Cite", verified=True, note="10 metres")
        assert "[UNVERIFIED]" not in str(sv_ver)
        assert str(sv_ver) == "Verified Cite — 10 metres"

        rev = Revision("2026-12-07", "Initial issue", rev="A")
        assert rev.date == "2026-12-07"
        assert rev.description == "Initial issue"
        assert rev.rev == "A"
