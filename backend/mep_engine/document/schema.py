"""Versioned `.mechx` ProjectDocument schema, sheets, annotations, and document control.

Ported verbatim from:
- lib/data/project_document.dart
- lib/store/annotation_store.dart (Measurement, TankMaterial, TankArea, RoomArea, ownership helpers)
- lib/store/models/sheet.dart (Sheet)
- lib/store/document_control_store.dart (DocumentControl)
- lib/store/reference_line_store.dart (ReferenceLine)
- lib/ui/canvas/viewport.dart (ViewportTransform)
"""
from __future__ import annotations

import copy
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from ..geometry.building import BuildingLevels, Floor, MountingHeights
from ..geometry.calibration import ScaleCalibration
from ..geometry.structural_grid import GridFamily, GridLine, canonical_grid_label
from ..network.network import (
    EdgeKind,
    JunctionFitting,
    NetEdge,
    NetNode,
    Network,
    NodeComponent,
    NodeRole,
    Point2D,
    ServiceType,
    _DartEnum,
    is_supply_air_terminal,
)
from ..sizing._types import DuctShape, DuctSizingMethod
from ..standards import (
    CustomFixture,
    DuctProduct,
    Occupancy,
    PipeProduct,
    PlumbingFixture,
    Revision,
    RoomType,
    SniVentilationProfile,
    daily_demand_use_named,
    is_extract_room_type,
    kDefaultMainsHeadM,
    kGroundStorageDaysDefault,
    kRoofStorageFractionDefault,
)
from ..units import Area, Diameter, FlowRate, Length

K_DEFAULT_RUNOFF_COEFFICIENT: float = 0.9
kDefaultRunoffCoefficient: float = K_DEFAULT_RUNOFF_COEFFICIENT


def _is_num(v: Any) -> bool:
    """True for int/float, explicitly excluding bool (since bool subclasses int in Python)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _to_float_or_none(v: Any) -> float | None:
    return float(v) if _is_num(v) else None


def _to_int_or_none(v: Any) -> int | None:
    if not _is_num(v) or not math.isfinite(float(v)):
        return None
    return int(v)


def _decode_positive(raw: Any) -> float | None:
    v = _to_float_or_none(raw)
    return v if (v is not None and math.isfinite(v) and v > 0.0) else None


def _decode_non_negative(raw: Any) -> float | None:
    v = _to_float_or_none(raw)
    return v if (v is not None and math.isfinite(v) and v >= 0.0) else None


def _decode_clamped(raw: Any, fallback: float, lo: float, hi: float) -> float:
    v = _to_float_or_none(raw)
    if v is None or not math.isfinite(v):
        return fallback
    return max(lo, min(hi, v))


def _clamp_or(raw: Any, lo: float, hi: float, fallback: float) -> float:
    v = _to_float_or_none(raw)
    if v is None or math.isnan(v):
        return fallback
    return max(lo, min(hi, v))


def _seq_or_null(raw: Any) -> int | None:
    if not _is_num(raw) or not math.isfinite(float(raw)):
        return None
    v = int(raw)
    return v if v >= 0 else None


def _enum_or(enum_cls: type[Any], name: Any, fallback: Any) -> Any:
    if not isinstance(name, str):
        return fallback
    for member in enum_cls:
        if member.name == name or member.value == name:
            return member
    return fallback


def _enum_or_null(enum_cls: type[Any], name: Any) -> Any | None:
    if not isinstance(name, str):
        return None
    for member in enum_cls:
        if member.name == name or member.value == name:
            return member
    return None


class ProjectDocumentException(Exception):
    """Raised when a `.mechx` file is not a readable MechX document."""

    def __init__(
        self,
        message: str,
        *,
        torn_write: bool = False,
        tornWrite: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.message: str = message
        tw = tornWrite if tornWrite is not None else torn_write
        self.torn_write: bool = bool(tw)

    @property
    def tornWrite(self) -> bool:
        return self.torn_write

    def __str__(self) -> str:
        return f"ProjectDocumentException: {self.message}"


# ── Pure-Python UI / CAD geometry value types ──────────────────────────────


@dataclass(frozen=True, slots=True)
class Size2D:
    """Pure-Python 2D pixel extent replacing Flutter's Size(width, height)."""

    width: float
    height: float


@dataclass(frozen=True, init=False, slots=True)
class DxfBounds:
    """Axis-aligned DXF drawing bounding box."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float

    def __init__(
        self,
        min_x: float | None = None,
        min_y: float | None = None,
        max_x: float | None = None,
        max_y: float | None = None,
        *,
        minX: float | None = None,
        minY: float | None = None,
        maxX: float | None = None,
        maxY: float | None = None,
    ) -> None:
        x0 = min_x if min_x is not None else minX
        y0 = min_y if min_y is not None else minY
        x1 = max_x if max_x is not None else maxX
        y1 = max_y if max_y is not None else maxY
        if x0 is None or y0 is None or x1 is None or y1 is None:
            raise TypeError("DxfBounds requires min_x, min_y, max_x, max_y")
        object.__setattr__(self, "min_x", float(x0))
        object.__setattr__(self, "min_y", float(y0))
        object.__setattr__(self, "max_x", float(x1))
        object.__setattr__(self, "max_y", float(y1))

    @property
    def minX(self) -> float:
        return self.min_x

    @property
    def minY(self) -> float:
        return self.min_y

    @property
    def maxX(self) -> float:
        return self.max_x

    @property
    def maxY(self) -> float:
        return self.max_y

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    @property
    def is_usable(self) -> bool:
        return (
            math.isfinite(self.min_x)
            and math.isfinite(self.min_y)
            and math.isfinite(self.max_x)
            and math.isfinite(self.max_y)
            and (self.width > 0.0 or self.height > 0.0)
        )

    @property
    def isUsable(self) -> bool:
        return self.is_usable

    def differs_from(self, other: DxfBounds, *, tolerance: float = 1e-6) -> bool:
        ext = max(self.width, self.height, other.width, other.height)
        tol = (ext if ext > 0.0 else 1.0) * tolerance
        return (
            abs(self.min_x - other.min_x) > tol
            or abs(self.min_y - other.min_y) > tol
            or abs(self.max_x - other.max_x) > tol
            or abs(self.max_y - other.max_y) > tol
        )

    differsFrom = differs_from


def _dxf_frame_from_json(raw: Any) -> DxfBounds | None:
    if not isinstance(raw, list) or len(raw) != 4:
        return None
    vals: list[float] = []
    for item in raw:
        if not _is_num(item) or not math.isfinite(float(item)):
            return None
        vals.append(float(item))
    b = DxfBounds(vals[0], vals[1], vals[2], vals[3])
    return b if (b.width >= 0.0 and b.height >= 0.0 and b.is_usable) else None


class Brightness(_DartEnum):
    """Theme brightness setting."""

    dark = "dark"
    light = "light"


class FireHazardClass(_DartEnum):
    """Fire hazard classification (SNI 03-3989-2000)."""

    lightHazard = "lightHazard"
    ordinaryHazard1 = "ordinaryHazard1"
    ordinaryHazard2 = "ordinaryHazard2"
    extraHazard = "extraHazard"


class AirEquipmentKind(_DartEnum):
    """Air unit serving a RoomArea."""

    ahu = "ahu"
    fcu = "fcu"
    fan = "fan"


class CoolingLoadMethod(_DartEnum):
    """Cooling-load estimation basis."""

    simple = "simple"
    detailed = "detailed"


class DrawingLanguage(_DartEnum):
    """Language an issued drawing set prints in."""

    indonesian = "indonesian"
    english = "english"
    bilingual = "bilingual"

    @property
    def storage_name(self) -> str:
        if self == DrawingLanguage.indonesian:
            return "id"
        if self == DrawingLanguage.english:
            return "en"
        return "bilingual"

    @property
    def storageName(self) -> str:
        return self.storage_name

    @staticmethod
    def parse(raw: Any) -> DrawingLanguage:
        if raw == "id" or raw == "indonesian":
            return DrawingLanguage.indonesian
        if raw == "en" or raw == "english":
            return DrawingLanguage.english
        if raw == "bilingual":
            return DrawingLanguage.bilingual
        return kDefaultDrawingLanguage


kDefaultDrawingLanguage: DrawingLanguage = DrawingLanguage.bilingual
K_DEFAULT_DRAWING_LANGUAGE: DrawingLanguage = kDefaultDrawingLanguage


class TypicalDetail(_DartEnum):
    """One typical installation detail (`M-701` / `E-701`)."""

    pipeHanger = "pipeHanger"
    sleeveFireStop = "sleeveFireStop"
    floorDrainTrap = "floorDrainTrap"
    pumpSet = "pumpSet"
    firePumpSet = "firePumpSet"
    storageTank = "storageTank"
    hydrantBox = "hydrantBox"
    sprinklerHead = "sprinklerHead"
    panelEarthing = "panelEarthing"

    @property
    def storage_name(self) -> str:
        return self.value

    @property
    def storageName(self) -> str:
        return self.value

    @staticmethod
    def parse(raw: Any) -> TypicalDetail | None:
        if not isinstance(raw, str):
            return None
        for d in TypicalDetail:
            if d.storage_name == raw:
                return d
        return None


_TYPICAL_DETAIL_LETTERS: dict[TypicalDetail, tuple[str, ...]] = {
    TypicalDetail.pipeHanger: ("S", "R"),
    TypicalDetail.sleeveFireStop: ("A", "B"),
    TypicalDetail.floorDrainTrap: ("T",),
    TypicalDetail.pumpSet: (),
    TypicalDetail.firePumpSet: (),
    TypicalDetail.storageTank: ("G", "O"),
    TypicalDetail.hydrantBox: ("H",),
    TypicalDetail.sprinklerHead: ("D", "E"),
    TypicalDetail.panelEarthing: ("H", "L", "R"),
}

kTypicalDetailValueMaxChars: int = 32
K_TYPICAL_DETAIL_VALUE_MAX_CHARS: int = kTypicalDetailValueMaxChars
_WS_RE = re.compile(r"\s+")


class TypicalDetailMode(_DartEnum):
    """Whether a typical detail prints: auto, always, or never."""

    auto = "auto"
    always = "always"
    never = "never"

    @property
    def storage_name(self) -> str:
        return self.value

    @property
    def storageName(self) -> str:
        return self.value

    @staticmethod
    def parse(raw: Any) -> TypicalDetailMode:
        if isinstance(raw, str):
            for m in TypicalDetailMode:
                if m.storage_name == raw:
                    return m
        return TypicalDetailMode.auto


def typical_detail_value_key(detail: TypicalDetail, letter: str) -> str:
    return f"{detail.storage_name}.{letter}"


typicalDetailValueKey = typical_detail_value_key


def is_typical_detail_letter(detail: TypicalDetail, letter: str) -> bool:
    return letter in _TYPICAL_DETAIL_LETTERS.get(detail, ())


isTypicalDetailLetter = is_typical_detail_letter


def normalize_typical_detail_value(value: str | None) -> str | None:
    if value is None:
        return None
    v = _WS_RE.sub(" ", value.strip())
    if not v:
        return None
    if len(v) > kTypicalDetailValueMaxChars:
        return v[:kTypicalDetailValueMaxChars].rstrip()
    return v


normalizeTypicalDetailValue = normalize_typical_detail_value


@dataclass(frozen=True, init=False, slots=True)
class TypicalDetailOptions:
    """Engineer's typical-detail mode overrides and dimension values."""

    modes: dict[TypicalDetail, TypicalDetailMode]
    values: dict[str, str]

    def __init__(
        self,
        *,
        modes: Mapping[TypicalDetail, TypicalDetailMode] | None = None,
        values: Mapping[str, str] | None = None,
    ) -> None:
        object.__setattr__(self, "modes", dict(modes) if modes is not None else {})
        object.__setattr__(self, "values", dict(values) if values is not None else {})

    def mode_of(self, d: TypicalDetail) -> TypicalDetailMode:
        return self.modes.get(d, TypicalDetailMode.auto)

    modeOf = mode_of

    def value_of(self, d: TypicalDetail, letter: str) -> str | None:
        return normalize_typical_detail_value(
            self.values.get(typical_detail_value_key(d, letter))
        )

    valueOf = value_of


def typical_detail_modes_to_json(
    modes: Mapping[TypicalDetail, TypicalDetailMode],
) -> dict[str, str]:
    out: dict[str, str] = {}
    for d in TypicalDetail:
        m = modes.get(d, TypicalDetailMode.auto)
        if m != TypicalDetailMode.auto:
            out[d.storage_name] = m.storage_name
    return out


typicalDetailModesToJson = typical_detail_modes_to_json


def typical_detail_modes_from_json(raw: Any) -> dict[TypicalDetail, TypicalDetailMode]:
    out: dict[TypicalDetail, TypicalDetailMode] = {}
    if not isinstance(raw, Mapping):
        return out
    for k, v in raw.items():
        d = TypicalDetail.parse(k)
        m = TypicalDetailMode.parse(v)
        if d is not None and m != TypicalDetailMode.auto:
            out[d] = m
    return out


typicalDetailModesFromJson = typical_detail_modes_from_json


def typical_detail_values_from_json(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(raw, Mapping):
        return out
    for key, val in raw.items():
        if not isinstance(key, str) or not isinstance(val, str):
            continue
        dot = key.find(".")
        if dot < 0:
            continue
        d = TypicalDetail.parse(key[:dot])
        letter = key[dot + 1 :]
        if d is None or not is_typical_detail_letter(d, letter):
            continue
        norm = normalize_typical_detail_value(val)
        if norm is not None:
            out[typical_detail_value_key(d, letter)] = norm
    return out


typicalDetailValuesFromJson = typical_detail_values_from_json


# ── Sheet & ViewportTransform ──────────────────────────────────────────────


@dataclass(frozen=True, init=False, slots=True)
class Sheet:
    """A single drawing sheet (PDF page, DXF/DWG drawing, or placeholder)."""

    id: str
    name: str
    pdf_path: str | None
    dxf_path: str | None
    dwg_path: str | None
    page_index: int
    size_px: Size2D
    dxf_frame: DxfBounds | None
    dxf_live_frame_ack: DxfBounds | None
    dxf_ins_units: int | None

    def __init__(
        self,
        *,
        id: str,
        name: str,
        pdf_path: str | None = None,
        pdfPath: str | None = None,
        dxf_path: str | None = None,
        dxfPath: str | None = None,
        dwg_path: str | None = None,
        dwgPath: str | None = None,
        page_index: int | None = None,
        pageIndex: int | None = None,
        size_px: Size2D | tuple[float, float] | None = None,
        sizePx: Size2D | tuple[float, float] | None = None,
        dxf_frame: DxfBounds | None = None,
        dxfFrame: DxfBounds | None = None,
        dxf_live_frame_ack: DxfBounds | None = None,
        dxfLiveFrameAck: DxfBounds | None = None,
        dxf_ins_units: int | None = None,
        dxfInsUnits: int | None = None,
    ) -> None:
        raw_sz = size_px if size_px is not None else sizePx
        if raw_sz is None:
            sz = Size2D(1684.0, 1190.0)
        elif isinstance(raw_sz, Size2D):
            sz = raw_sz
        else:
            sz = Size2D(float(raw_sz[0]), float(raw_sz[1]))
        pi = page_index if page_index is not None else (pageIndex if pageIndex is not None else 0)
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "name", name)
        object.__setattr__(
            self, "pdf_path", pdf_path if pdf_path is not None else pdfPath
        )
        object.__setattr__(
            self, "dxf_path", dxf_path if dxf_path is not None else dxfPath
        )
        object.__setattr__(
            self, "dwg_path", dwg_path if dwg_path is not None else dwgPath
        )
        object.__setattr__(self, "page_index", int(pi))
        object.__setattr__(self, "size_px", sz)
        object.__setattr__(
            self, "dxf_frame", dxf_frame if dxf_frame is not None else dxfFrame
        )
        object.__setattr__(
            self,
            "dxf_live_frame_ack",
            dxf_live_frame_ack if dxf_live_frame_ack is not None else dxfLiveFrameAck,
        )
        object.__setattr__(
            self,
            "dxf_ins_units",
            dxf_ins_units if dxf_ins_units is not None else dxfInsUnits,
        )

    @property
    def pdfPath(self) -> str | None:
        return self.pdf_path

    @property
    def dxfPath(self) -> str | None:
        return self.dxf_path

    @property
    def dwgPath(self) -> str | None:
        return self.dwg_path

    @property
    def pageIndex(self) -> int:
        return self.page_index

    @property
    def sizePx(self) -> Size2D:
        return self.size_px

    @property
    def dxfFrame(self) -> DxfBounds | None:
        return self.dxf_frame

    @property
    def dxfLiveFrameAck(self) -> DxfBounds | None:
        return self.dxf_live_frame_ack

    @property
    def dxfInsUnits(self) -> int | None:
        return self.dxf_ins_units

    @property
    def dxf_content_per_world(self) -> float | None:
        f = self.dxf_frame
        if self.dxf_path is None or f is None:
            return None
        longest = f.width if f.width > f.height else f.height
        if not (longest > 0.0):
            return None
        content_longest = (
            self.size_px.width
            if self.size_px.width > self.size_px.height
            else self.size_px.height
        )
        return content_longest / longest

    @property
    def dxfContentPerWorld(self) -> float | None:
        return self.dxf_content_per_world

    @property
    def is_placeholder(self) -> bool:
        return self.pdf_path is None and self.dxf_path is None

    @property
    def isPlaceholder(self) -> bool:
        return self.is_placeholder

    def copy_with(
        self,
        *,
        id: str | None = None,
        name: str | None = None,
        pdf_path: str | None = None,
        pdfPath: str | None = None,
        dxf_path: str | None = None,
        dxfPath: str | None = None,
        dwg_path: str | None = None,
        dwgPath: str | None = None,
        page_index: int | None = None,
        pageIndex: int | None = None,
        size_px: Size2D | None = None,
        sizePx: Size2D | None = None,
        dxf_frame: DxfBounds | None = None,
        dxfFrame: DxfBounds | None = None,
        dxf_live_frame_ack: DxfBounds | None = None,
        dxfLiveFrameAck: DxfBounds | None = None,
        dxf_ins_units: int | None = None,
        dxfInsUnits: int | None = None,
    ) -> Sheet:
        pp = pdf_path if pdf_path is not None else pdfPath
        dp = dxf_path if dxf_path is not None else dxfPath
        wp = dwg_path if dwg_path is not None else dwgPath
        pi = page_index if page_index is not None else pageIndex
        sp = size_px if size_px is not None else sizePx
        df = dxf_frame if dxf_frame is not None else dxfFrame
        da = dxf_live_frame_ack if dxf_live_frame_ack is not None else dxfLiveFrameAck
        du = dxf_ins_units if dxf_ins_units is not None else dxfInsUnits
        return Sheet(
            id=id if id is not None else self.id,
            name=name if name is not None else self.name,
            pdf_path=pp if pp is not None else self.pdf_path,
            dxf_path=dp if dp is not None else self.dxf_path,
            dwg_path=wp if wp is not None else self.dwg_path,
            page_index=pi if pi is not None else self.page_index,
            size_px=sp if sp is not None else self.size_px,
            dxf_frame=df if df is not None else self.dxf_frame,
            dxf_live_frame_ack=da if da is not None else self.dxf_live_frame_ack,
            dxf_ins_units=du if du is not None else self.dxf_ins_units,
        )

    copyWith = copy_with


@dataclass(frozen=True, slots=True)
class ViewportTransform:
    """Affine view transform for the canvas: `screen = world * scale + offset`."""

    min_scale = 0.02
    max_scale = 64.0
    minScale = 0.02
    maxScale = 64.0

    scale: float = 1.0
    offset: Point2D = Point2D(0.0, 0.0)

    def world_to_screen(self, world: Point2D) -> Point2D:
        return Point2D(
            world.dx * self.scale + self.offset.dx,
            world.dy * self.scale + self.offset.dy,
        )

    worldToScreen = world_to_screen

    def screen_to_world(self, screen: Point2D) -> Point2D:
        return Point2D(
            (screen.dx - self.offset.dx) / self.scale,
            (screen.dy - self.offset.dy) / self.scale,
        )

    screenToWorld = screen_to_world

    def copy_with(
        self,
        *,
        scale: float | None = None,
        offset: Point2D | None = None,
    ) -> ViewportTransform:
        return ViewportTransform(
            scale=scale if scale is not None else self.scale,
            offset=offset if offset is not None else self.offset,
        )

    copyWith = copy_with

    def panned(self, delta_screen: Point2D) -> ViewportTransform:
        return self.copy_with(
            offset=Point2D(
                self.offset.dx + delta_screen.dx,
                self.offset.dy + delta_screen.dy,
            )
        )

    def zoomed_to(self, new_scale: float, focal_screen: Point2D) -> ViewportTransform:
        clamped = max(self.min_scale, min(self.max_scale, float(new_scale)))
        world = self.screen_to_world(focal_screen)
        new_offset = Point2D(
            focal_screen.dx - world.dx * clamped,
            focal_screen.dy - world.dy * clamped,
        )
        return ViewportTransform(scale=clamped, offset=new_offset)

    zoomedTo = zoomed_to

    def zoomed_by(self, factor: float, focal_screen: Point2D) -> ViewportTransform:
        return self.zoomed_to(self.scale * factor, focal_screen)

    zoomedBy = zoomed_by

    @staticmethod
    def fit(
        content_size: Size2D,
        viewport_size: Size2D,
        *,
        padding: float = 12.0,
    ) -> ViewportTransform:
        if (
            content_size.width <= 0.0
            or content_size.height <= 0.0
            or viewport_size.width <= 0.0
            or viewport_size.height <= 0.0
        ):
            return ViewportTransform()
        avail_w = max(1.0, viewport_size.width - padding * 2.0)
        avail_h = max(1.0, viewport_size.height - padding * 2.0)
        sc = max(
            ViewportTransform.min_scale,
            min(
                ViewportTransform.max_scale,
                min(avail_w / content_size.width, avail_h / content_size.height),
            ),
        )
        dx = (viewport_size.width - content_size.width * sc) / 2.0
        dy = (viewport_size.height - content_size.height * sc) / 2.0
        return ViewportTransform(scale=sc, offset=Point2D(dx, dy))


# ── Annotations: Measurement, TankArea, RoomArea, ReferenceLine ────────────


@dataclass(frozen=True, init=False, slots=True)
class Measurement:
    """Two-point dimension annotation on a sheet/floor, in sheet pixels."""

    id: str
    sheet_id: str
    floor_index: int
    ax: float
    ay: float
    bx: float
    by: float

    def __init__(
        self,
        *,
        id: str,
        sheet_id: str | None = None,
        sheetId: str | None = None,
        floor_index: int | None = None,
        floorIndex: int | None = None,
        ax: float,
        ay: float,
        bx: float,
        by: float,
    ) -> None:
        sid = sheet_id if sheet_id is not None else sheetId
        fi = floor_index if floor_index is not None else floorIndex
        if sid is None or fi is None:
            raise TypeError("Measurement requires sheet_id/sheetId and floor_index/floorIndex")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "sheet_id", sid)
        object.__setattr__(self, "floor_index", int(fi))
        object.__setattr__(self, "ax", float(ax))
        object.__setattr__(self, "ay", float(ay))
        object.__setattr__(self, "bx", float(bx))
        object.__setattr__(self, "by", float(by))

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    @property
    def floorIndex(self) -> int:
        return self.floor_index

    @property
    def pixel_length(self) -> float:
        return math.hypot(self.bx - self.ax, self.by - self.ay)

    @property
    def pixelLength(self) -> float:
        return self.pixel_length

    def with_floor_index(self, fi: int) -> Measurement:
        return Measurement(
            id=self.id,
            sheet_id=self.sheet_id,
            floor_index=fi,
            ax=self.ax,
            ay=self.ay,
            bx=self.bx,
            by=self.by,
        )

    withFloorIndex = with_floor_index

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sheetId": self.sheet_id,
            "floor": self.floor_index,
            "ax": self.ax,
            "ay": self.ay,
            "bx": self.bx,
            "by": self.by,
        }

    toJson = to_json

    @staticmethod
    def from_json(raw: Any) -> Measurement | None:
        if not isinstance(raw, Mapping):
            return None
        mid = raw.get("id")
        sid = raw.get("sheetId")
        ax, ay, bx, by = raw.get("ax"), raw.get("ay"), raw.get("bx"), raw.get("by")
        if (
            not isinstance(mid, str)
            or not isinstance(sid, str)
            or not _is_num(ax)
            or not _is_num(ay)
            or not _is_num(bx)
            or not _is_num(by)
        ):
            return None
        fl = _to_int_or_none(raw.get("floor"))
        return Measurement(
            id=mid,
            sheet_id=sid,
            floor_index=fl if fl is not None else 0,
            ax=float(ax),
            ay=float(ay),
            bx=float(bx),
            by=float(by),
        )

    fromJson = from_json


class TankMaterial(_DartEnum):
    """Construction material of a designated tank/reservoir area."""

    concrete = "concrete"
    panel = "panel"
    steel = "steel"
    hdpe = "hdpe"
    fibreglass = "fibreglass"

    @property
    def label(self) -> str:
        return _TANK_MATERIAL_LABELS[self]


_TANK_MATERIAL_LABELS: dict[TankMaterial, str] = {
    TankMaterial.concrete: "Concrete",
    TankMaterial.panel: "Panel (FRP)",
    TankMaterial.steel: "Steel",
    TankMaterial.hdpe: "HDPE / PVC",
    TankMaterial.fibreglass: "Fibreglass",
}


@dataclass(frozen=True, init=False, slots=True)
class TankArea:
    """Rectangular tank / reservoir area drawn on the calibrated plan."""

    id: str
    sheet_id: str
    floor_index: int
    ax: float
    ay: float
    bx: float
    by: float
    depth_m: float
    material: TankMaterial
    name: str

    def __init__(
        self,
        *,
        id: str,
        sheet_id: str | None = None,
        sheetId: str | None = None,
        floor_index: int | None = None,
        floorIndex: int | None = None,
        ax: float,
        ay: float,
        bx: float,
        by: float,
        depth_m: float | None = None,
        depthM: float | None = None,
        material: TankMaterial = TankMaterial.concrete,
        name: str = "Tank",
    ) -> None:
        sid = sheet_id if sheet_id is not None else sheetId
        fi = floor_index if floor_index is not None else floorIndex
        if sid is None or fi is None:
            raise TypeError("TankArea requires sheet_id/sheetId and floor_index/floorIndex")
        dm = depth_m if depth_m is not None else (depthM if depthM is not None else 2.0)
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "sheet_id", sid)
        object.__setattr__(self, "floor_index", int(fi))
        object.__setattr__(self, "ax", float(ax))
        object.__setattr__(self, "ay", float(ay))
        object.__setattr__(self, "bx", float(bx))
        object.__setattr__(self, "by", float(by))
        object.__setattr__(self, "depth_m", float(dm))
        object.__setattr__(self, "material", material)
        object.__setattr__(self, "name", name)

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    @property
    def floorIndex(self) -> int:
        return self.floor_index

    @property
    def depthM(self) -> float:
        return self.depth_m

    @property
    def width_px(self) -> float:
        return abs(self.bx - self.ax)

    @property
    def widthPx(self) -> float:
        return self.width_px

    @property
    def height_px(self) -> float:
        return abs(self.by - self.ay)

    @property
    def heightPx(self) -> float:
        return self.height_px

    def contains_point(
        self, p_sheet_id: str, p_floor: int, px: float, py: float
    ) -> bool:
        if p_sheet_id != self.sheet_id or p_floor != self.floor_index:
            return False
        lo_x = min(self.ax, self.bx)
        hi_x = max(self.ax, self.bx)
        lo_y = min(self.ay, self.by)
        hi_y = max(self.ay, self.by)
        return lo_x <= px <= hi_x and lo_y <= py <= hi_y

    containsPoint = contains_point

    def area_m2(self, meters_per_pixel: float) -> float:
        return self.width_px * self.height_px * meters_per_pixel * meters_per_pixel

    areaM2 = area_m2

    def volume_m3(self, meters_per_pixel: float) -> float:
        return self.area_m2(meters_per_pixel) * self.depth_m

    volumeM3 = volume_m3

    def litres(self, meters_per_pixel: float) -> float:
        return self.volume_m3(meters_per_pixel) * 1000.0

    def copy_with(
        self,
        *,
        ax: float | None = None,
        ay: float | None = None,
        bx: float | None = None,
        by: float | None = None,
        depth_m: float | None = None,
        depthM: float | None = None,
        material: TankMaterial | None = None,
        name: str | None = None,
    ) -> TankArea:
        dm = depth_m if depth_m is not None else depthM
        return TankArea(
            id=self.id,
            sheet_id=self.sheet_id,
            floor_index=self.floor_index,
            ax=ax if ax is not None else self.ax,
            ay=ay if ay is not None else self.ay,
            bx=bx if bx is not None else self.bx,
            by=by if by is not None else self.by,
            depth_m=dm if dm is not None else self.depth_m,
            material=material if material is not None else self.material,
            name=name if name is not None else self.name,
        )

    copyWith = copy_with

    def with_floor_index(self, fi: int) -> TankArea:
        return TankArea(
            id=self.id,
            sheet_id=self.sheet_id,
            floor_index=fi,
            ax=self.ax,
            ay=self.ay,
            bx=self.bx,
            by=self.by,
            depth_m=self.depth_m,
            material=self.material,
            name=self.name,
        )

    withFloorIndex = with_floor_index

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "sheetId": self.sheet_id,
            "floor": self.floor_index,
            "ax": self.ax,
            "ay": self.ay,
            "bx": self.bx,
            "by": self.by,
            "depth_m": self.depth_m,
            "material": self.material.name,
            "name": self.name,
        }

    toJson = to_json

    @staticmethod
    def from_json(raw: Any) -> TankArea | None:
        if not isinstance(raw, Mapping):
            return None
        tid = raw.get("id")
        sid = raw.get("sheetId")
        ax, ay, bx, by = raw.get("ax"), raw.get("ay"), raw.get("bx"), raw.get("by")
        if (
            not isinstance(tid, str)
            or not isinstance(sid, str)
            or not _is_num(ax)
            or not _is_num(ay)
            or not _is_num(bx)
            or not _is_num(by)
        ):
            return None
        fl = _to_int_or_none(raw.get("floor"))
        dm = _to_float_or_none(raw.get("depth_m"))
        return TankArea(
            id=tid,
            sheet_id=sid,
            floor_index=fl if fl is not None else 0,
            ax=float(ax),
            ay=float(ay),
            bx=float(bx),
            by=float(by),
            depth_m=dm if dm is not None else 2.0,
            material=_enum_or(TankMaterial, raw.get("material"), TankMaterial.concrete),
            name=raw["name"] if isinstance(raw.get("name"), str) else "Tank",
        )

    fromJson = from_json


_ROOM_UNSET = object()


def _room_num(raw: Any, *, positive: bool = False) -> float | None:
    v = _to_float_or_none(raw)
    if v is None or not math.isfinite(v):
        return None
    if positive and v <= 0.0:
        return None
    return v


@dataclass(frozen=True, init=False, slots=True)
class RoomArea:
    """Rectangular ROOM/ZONE drawn on the calibrated plan, sized by ACH / cooling load."""

    id: str
    sheet_id: str
    floor_index: int
    ax: float
    ay: float
    bx: float
    by: float
    room_type: RoomType
    ceiling_height_m: float
    ach_override: float | None
    equipment_kind: AirEquipmentKind
    name: str

    def __init__(
        self,
        *,
        id: str,
        sheet_id: str | None = None,
        sheetId: str | None = None,
        floor_index: int | None = None,
        floorIndex: int | None = None,
        ax: float,
        ay: float,
        bx: float,
        by: float,
        room_type: RoomType | None = None,
        roomType: RoomType | None = None,
        ceiling_height_m: float | None = None,
        ceilingHeightM: float | None = None,
        ach_override: float | None = None,
        achOverride: float | None = None,
        equipment_kind: AirEquipmentKind | None = None,
        equipmentKind: AirEquipmentKind | None = None,
        name: str = "Room",
    ) -> None:
        sid = sheet_id if sheet_id is not None else sheetId
        fi = floor_index if floor_index is not None else floorIndex
        if sid is None or fi is None:
            raise TypeError("RoomArea requires sheet_id/sheetId and floor_index/floorIndex")
        rt = (
            room_type
            if room_type is not None
            else (roomType if roomType is not None else RoomType.office)
        )
        ch = (
            ceiling_height_m
            if ceiling_height_m is not None
            else (ceilingHeightM if ceilingHeightM is not None else 3.0)
        )
        ach = ach_override if ach_override is not None else achOverride
        ek = (
            equipment_kind
            if equipment_kind is not None
            else (equipmentKind if equipmentKind is not None else AirEquipmentKind.fcu)
        )
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "sheet_id", sid)
        object.__setattr__(self, "floor_index", int(fi))
        object.__setattr__(self, "ax", float(ax))
        object.__setattr__(self, "ay", float(ay))
        object.__setattr__(self, "bx", float(bx))
        object.__setattr__(self, "by", float(by))
        object.__setattr__(self, "room_type", rt)
        object.__setattr__(self, "ceiling_height_m", float(ch))
        object.__setattr__(
            self, "ach_override", float(ach) if ach is not None else None
        )
        object.__setattr__(self, "equipment_kind", ek)
        object.__setattr__(self, "name", name)

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    @property
    def floorIndex(self) -> int:
        return self.floor_index

    @property
    def roomType(self) -> RoomType:
        return self.room_type

    @property
    def ceilingHeightM(self) -> float:
        return self.ceiling_height_m

    @property
    def achOverride(self) -> float | None:
        return self.ach_override

    @property
    def equipmentKind(self) -> AirEquipmentKind:
        return self.equipment_kind

    @property
    def width_px(self) -> float:
        return abs(self.bx - self.ax)

    @property
    def widthPx(self) -> float:
        return self.width_px

    @property
    def height_px(self) -> float:
        return abs(self.by - self.ay)

    @property
    def heightPx(self) -> float:
        return self.height_px

    def area_m2(self, meters_per_pixel: float) -> float:
        return self.width_px * self.height_px * meters_per_pixel * meters_per_pixel

    areaM2 = area_m2

    def is_smaller_room(self, other: RoomArea) -> bool:
        return other.width_px * other.height_px < self.width_px * self.height_px

    isSmallerRoom = is_smaller_room

    def smaller_rooms_inside(self, rooms: Iterable[RoomArea]) -> list[RoomArea]:
        lo_x, hi_x = min(self.ax, self.bx), max(self.ax, self.bx)
        lo_y, hi_y = min(self.ay, self.by), max(self.ay, self.by)
        out: list[RoomArea] = []
        for r in rooms:
            if (
                r.id != self.id
                and r.sheet_id == self.sheet_id
                and r.floor_index == self.floor_index
                and self.is_smaller_room(r)
                and min(hi_x, max(r.ax, r.bx)) > max(lo_x, min(r.ax, r.bx))
                and min(hi_y, max(r.ay, r.by)) > max(lo_y, min(r.ay, r.by))
            ):
                out.append(r)
        return out

    smallerRoomsInside = smaller_rooms_inside

    def net_area_m2(
        self,
        meters_per_pixel: float,
        rooms: Iterable[RoomArea],
    ) -> float:
        """Round 27 (hvac-4-2) — NET floor area subtracting union of smaller overlapping rooms."""
        gross = self.area_m2(meters_per_pixel)
        lo_x, hi_x = min(self.ax, self.bx), max(self.ax, self.bx)
        lo_y, hi_y = min(self.ay, self.by), max(self.ay, self.by)
        clips: list[tuple[float, float, float, float]] = []
        for r in rooms:
            if (
                r.id == self.id
                or r.sheet_id != self.sheet_id
                or r.floor_index != self.floor_index
                or not self.is_smaller_room(r)
            ):
                continue
            x0 = max(lo_x, min(r.ax, r.bx))
            x1 = min(hi_x, max(r.ax, r.bx))
            y0 = max(lo_y, min(r.ay, r.by))
            y1 = min(hi_y, max(r.ay, r.by))
            if x1 > x0 and y1 > y0:
                clips.append((x0, y0, x1, y1))
        if not clips:
            return gross
        xs = sorted({x for c in clips for x in (c[0], c[2])})
        ys = sorted({y for c in clips for y in (c[1], c[3])})
        covered_px = 0.0
        for i in range(len(xs) - 1):
            cx = (xs[i] + xs[i + 1]) / 2.0
            dx = xs[i + 1] - xs[i]
            for j in range(len(ys) - 1):
                cy = (ys[j] + ys[j + 1]) / 2.0
                if any(c[0] < cx < c[2] and c[1] < cy < c[3] for c in clips):
                    covered_px += dx * (ys[j + 1] - ys[j])
        return max(0.0, gross - covered_px * meters_per_pixel * meters_per_pixel)

    netAreaM2 = net_area_m2

    def effective_ach(
        self,
        *,
        ventilation_profile: Any = None,
    ) -> float:
        if self.ach_override is not None:
            return self.ach_override
        prof = (
            ventilation_profile
            if ventilation_profile is not None
            else SniVentilationProfile()
        )
        return float(prof.recommended_ach(self.room_type).value)

    effectiveAch = effective_ach

    def sizing(
        self,
        meters_per_pixel: float | None,
        *,
        duct_shape: DuctShape = DuctShape.round,
        ductShape: DuctShape | None = None,
        duct_method: DuctSizingMethod = DuctSizingMethod.velocity,
        ductMethod: DuctSizingMethod | None = None,
        rooms: Iterable[RoomArea] = (),
        ventilation_profile: Any = None,
    ) -> Any | None:
        if meters_per_pixel is None:
            return None
        area = self.net_area_m2(meters_per_pixel, rooms)
        if area <= 0.0 or self.ceiling_height_m <= 0.0:
            return None
        from ..sizing import room_air as _ra

        fn = getattr(_ra, "size_room_air", None) or getattr(_ra, "sizeRoomAir")
        ds = ductShape if ductShape is not None else duct_shape
        dm = ductMethod if ductMethod is not None else duct_method
        profile = (
            ventilation_profile
            if ventilation_profile is not None
            else SniVentilationProfile()
        )
        return fn(
            floorArea=Area(area),
            ceilingHeight=Length(self.ceiling_height_m),
            airChangesPerHour=self.effective_ach(ventilation_profile=profile),
            equipmentKind=self.equipment_kind,
            grilleApplication=profile.grille_application_for(self.room_type),
            ductShape=ds,
            ductMethod=dm,
            extractOnly=is_extract_room_type(self.room_type),
        )

    def cooling_load(
        self,
        meters_per_pixel: float | None,
        *,
        method: CoolingLoadMethod | str = CoolingLoadMethod.simple,
        rooms: Iterable[RoomArea] = (),
        ventilation_profile: Any = None,
    ) -> Any | None:
        if meters_per_pixel is None:
            return None
        area = self.net_area_m2(meters_per_pixel, rooms)
        if area <= 0.0 or self.ceiling_height_m <= 0.0:
            return None
        from ..sizing import cooling_load as _cl

        CoolingLoadCls = getattr(_cl, "CoolingLoad")
        est_fn = getattr(_cl, "estimate_cooling_load", None) or getattr(
            _cl, "estimateCoolingLoad"
        )
        if str(getattr(method, "value", method)) == "detailed":
            from ..sizing import cooling_load_detailed as _cld

            InputsCls = getattr(_cld, "DetailedCoolingLoadInputs")
            det_fn = getattr(
                _cld, "estimate_detailed_cooling_load", None
            ) or getattr(_cld, "estimateDetailedCoolingLoad")
            d = det_fn(
                InputsCls(
                    floorArea=Area(area),
                    ceilingHeight=Length(self.ceiling_height_m),
                )
            )
            return CoolingLoadCls(
                btuPerHr=getattr(d, "total_btu_per_hr", getattr(d, "totalBtuPerHr")),
                watts=getattr(d, "total_w", getattr(d, "totalW")),
                pk=getattr(d, "total_pk", getattr(d, "totalPk")),
                recommended=d.recommended,
            )
        profile = (
            ventilation_profile
            if ventilation_profile is not None
            else SniVentilationProfile()
        )
        density = float(
            profile.cooling_load_density_btu_per_hr_m2(self.room_type).value
        )
        return est_fn(
            floorArea=Area(area),
            ceilingHeight=Length(self.ceiling_height_m),
            densityBtuPerHrPerM2=density,
        )

    coolingLoad = cooling_load

    @staticmethod
    def is_ac_component(component: NodeComponent | None) -> bool:
        return component in (
            NodeComponent.acCassette,
            NodeComponent.acSplitWall,
            NodeComponent.acDucted,
        )

    isAcComponent = is_ac_component

    def contains_point(
        self, p_sheet_id: str, p_floor: int, px: float, py: float
    ) -> bool:
        if p_sheet_id != self.sheet_id or p_floor != self.floor_index:
            return False
        lo_x = min(self.ax, self.bx)
        hi_x = max(self.ax, self.bx)
        lo_y = min(self.ay, self.by)
        hi_y = max(self.ay, self.by)
        return lo_x <= px <= hi_x and lo_y <= py <= hi_y

    containsPoint = contains_point

    def contains_node(
        self, node_sheet_id: str, node_floor: int, nx: float, ny: float
    ) -> bool:
        return self.contains_point(node_sheet_id, node_floor, nx, ny)

    containsNode = contains_node

    def copy_with(
        self,
        *,
        ax: float | None = None,
        ay: float | None = None,
        bx: float | None = None,
        by: float | None = None,
        room_type: RoomType | None = None,
        roomType: RoomType | None = None,
        ceiling_height_m: float | None = None,
        ceilingHeightM: float | None = None,
        ach_override: Any = _ROOM_UNSET,
        achOverride: Any = _ROOM_UNSET,
        equipment_kind: AirEquipmentKind | None = None,
        equipmentKind: AirEquipmentKind | None = None,
        name: str | None = None,
    ) -> RoomArea:
        rt = room_type if room_type is not None else roomType
        ch = ceiling_height_m if ceiling_height_m is not None else ceilingHeightM
        ek = equipment_kind if equipment_kind is not None else equipmentKind
        if ach_override is not _ROOM_UNSET:
            new_ach = ach_override
        elif achOverride is not _ROOM_UNSET:
            new_ach = achOverride
        else:
            new_ach = self.ach_override
        return RoomArea(
            id=self.id,
            sheet_id=self.sheet_id,
            floor_index=self.floor_index,
            ax=ax if ax is not None else self.ax,
            ay=ay if ay is not None else self.ay,
            bx=bx if bx is not None else self.bx,
            by=by if by is not None else self.by,
            room_type=rt if rt is not None else self.room_type,
            ceiling_height_m=ch if ch is not None else self.ceiling_height_m,
            ach_override=new_ach,
            equipment_kind=ek if ek is not None else self.equipment_kind,
            name=name if name is not None else self.name,
        )

    copyWith = copy_with

    def with_floor_index(self, fi: int) -> RoomArea:
        return RoomArea(
            id=self.id,
            sheet_id=self.sheet_id,
            floor_index=fi,
            ax=self.ax,
            ay=self.ay,
            bx=self.bx,
            by=self.by,
            room_type=self.room_type,
            ceiling_height_m=self.ceiling_height_m,
            ach_override=self.ach_override,
            equipment_kind=self.equipment_kind,
            name=self.name,
        )

    withFloorIndex = with_floor_index

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "sheetId": self.sheet_id,
            "floor": self.floor_index,
            "ax": self.ax,
            "ay": self.ay,
            "bx": self.bx,
            "by": self.by,
            "roomType": self.room_type.name,
            "ceiling_m": self.ceiling_height_m,
        }
        if self.ach_override is not None:
            out["ach"] = self.ach_override
        out["equipment"] = self.equipment_kind.name
        out["name"] = self.name
        return out

    toJson = to_json

    @staticmethod
    def from_json(raw: Any) -> RoomArea | None:
        if not isinstance(raw, Mapping):
            return None
        rid = raw.get("id")
        sid = raw.get("sheetId")
        ax, ay, bx, by = raw.get("ax"), raw.get("ay"), raw.get("bx"), raw.get("by")
        if (
            not isinstance(rid, str)
            or not isinstance(sid, str)
            or not _is_num(ax)
            or not _is_num(ay)
            or not _is_num(bx)
            or not _is_num(by)
        ):
            return None
        fl = _to_int_or_none(raw.get("floor"))
        ch_raw = _room_num(raw.get("ceiling_m"), positive=True)
        ceiling_m = max(1.5, min(12.0, ch_raw)) if ch_raw is not None else 3.0
        ach_raw = _room_num(raw.get("ach"), positive=True)
        ach = max(0.5, min(60.0, ach_raw)) if ach_raw is not None else None
        return RoomArea(
            id=rid,
            sheet_id=sid,
            floor_index=fl if fl is not None else 0,
            ax=float(ax),
            ay=float(ay),
            bx=float(bx),
            by=float(by),
            room_type=_enum_or(RoomType, raw.get("roomType"), RoomType.office),
            ceiling_height_m=ceiling_m,
            ach_override=ach,
            equipment_kind=_enum_or(
                AirEquipmentKind, raw.get("equipment"), AirEquipmentKind.fcu
            ),
            name=raw["name"] if isinstance(raw.get("name"), str) else "Room",
        )

    fromJson = from_json


# ── Room terminal & AC unit ownership helpers ──────────────────────────────


def room_terminal_owner_id(
    component: NodeComponent | None,
    sheet_id: str,
    floor: int,
    x: float,
    y: float,
    rooms: Iterable[RoomArea],
) -> str | None:
    """Round 19 — owning room id of an air terminal at ([x], [y]) on [sheet_id]/[floor]."""
    best: RoomArea | None = None
    best_compatible: RoomArea | None = None

    def area_of(r: RoomArea) -> float:
        return r.width_px * r.height_px

    def smaller(a: RoomArea, b: RoomArea | None) -> bool:
        if b is None:
            return True
        d = area_of(a) - area_of(b)
        if abs(d) > 1e-9:
            return d < 0.0
        return a.id < b.id

    for r in rooms:
        if not r.contains_node(sheet_id, floor, x, y):
            continue
        if smaller(r, best):
            best = r
        extract_room = is_extract_room_type(r.room_type)
        compatible = (
            extract_room
            if component == NodeComponent.exhaustGrille
            else not extract_room
        )
        if compatible and smaller(r, best_compatible):
            best_compatible = r
    winner = best_compatible if best_compatible is not None else best
    return winner.id if winner is not None else None


roomTerminalOwnerId = room_terminal_owner_id


def inside_nested_same_kind_room(
    room: RoomArea,
    x: float,
    y: float,
    rooms: Iterable[RoomArea],
) -> bool:
    """Round 20 — true when ([x], [y]) falls inside a smaller room of the same air kind."""
    kind = is_extract_room_type(room.room_type)
    area = room.width_px * room.height_px
    for r in rooms:
        if r.id == room.id:
            continue
        if is_extract_room_type(r.room_type) != kind:
            continue
        if r.width_px * r.height_px >= area:
            continue
        if r.contains_node(room.sheet_id, room.floor_index, x, y):
            return True
    return False


insideNestedSameKindRoom = inside_nested_same_kind_room


def _raw_room_terminal_owner_of(
    node: NetNode,
    rooms: Sequence[RoomArea],
) -> str | None:
    tag = node.auto_placed_room_id
    if tag is not None:
        for r in rooms:
            if (
                r.id == tag
                and r.contains_node(node.sheet_id, node.floor_index, node.x, node.y)
                and not inside_nested_same_kind_room(r, node.x, node.y, rooms)
            ):
                return r.id
    return room_terminal_owner_id(
        node.component, node.sheet_id, node.floor_index, node.x, node.y, rooms
    )


def room_terminal_owner_of(
    node: NetNode,
    rooms: Iterable[RoomArea],
) -> str | None:
    """Round 20 / 21 / 54 — owning room id of an air-terminal [node]."""
    room_list = list(rooms)
    owner = _raw_room_terminal_owner_of(node, room_list)
    if owner is None or node.auto_placed_room_id == owner:
        return owner
    for r in room_list:
        if r.id != owner:
            continue
        extract_room = is_extract_room_type(r.room_type)
        compatible = (
            extract_room
            if node.component == NodeComponent.exhaustGrille
            else not extract_room
        )
        return owner if compatible else None
    return owner


roomTerminalOwnerOf = room_terminal_owner_of


def room_served_by_drawn_air(
    room: RoomArea,
    rooms: Iterable[RoomArea],
    net: Network,
    sized_edge_ids: set[str] | frozenset[str],
    *,
    extract: bool,
) -> bool:
    """Round 27 (hvac-4-3) — whether a drawn air system actually serves [room]."""
    room_list = list(rooms)

    def is_terminal(c: NodeComponent | None) -> bool:
        if extract:
            return c == NodeComponent.exhaustGrille
        return is_supply_air_terminal(c) or c == NodeComponent.returnGrille

    services = (
        {ServiceType.exhaust}
        if extract
        else {ServiceType.duct, ServiceType.returnAir}
    )
    for n in net.nodes:
        if not is_terminal(n.component):
            continue
        if room_terminal_owner_of(n, room_list) != room.id:
            continue
        for e in net.edges:
            if (
                (e.from_id == n.id or e.to_id == n.id)
                and e.service in services
                and e.id in sized_edge_ids
            ):
                return True
    return False


roomServedByDrawnAir = room_served_by_drawn_air


def room_unit_owner_id(
    node: NetNode,
    rooms: Iterable[RoomArea],
) -> str | None:
    """Round 20 (hvac-3-1) — smallest room containing placed AC indoor unit [node]."""
    best: RoomArea | None = None
    for r in rooms:
        if not r.contains_node(node.sheet_id, node.floor_index, node.x, node.y):
            continue
        if best is None:
            best = r
            continue
        d = r.width_px * r.height_px - best.width_px * best.height_px
        if d < -1e-9 or (abs(d) <= 1e-9 and r.id < best.id):
            best = r
    return best.id if best is not None else None


roomUnitOwnerId = room_unit_owner_id


@dataclass(frozen=True, init=False, slots=True)
class ReferenceLine:
    """Two-point construction snap/reference line on a sheet."""

    id: str
    sheet_id: str
    x1: float
    y1: float
    x2: float
    y2: float
    label: str | None

    def __init__(
        self,
        *,
        id: str,
        sheet_id: str | None = None,
        sheetId: str | None = None,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        label: str | None = None,
    ) -> None:
        sid = sheet_id if sheet_id is not None else sheetId
        if sid is None:
            raise TypeError("ReferenceLine requires sheet_id/sheetId")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "sheet_id", sid)
        object.__setattr__(self, "x1", float(x1))
        object.__setattr__(self, "y1", float(y1))
        object.__setattr__(self, "x2", float(x2))
        object.__setattr__(self, "y2", float(y2))
        object.__setattr__(self, "label", label)

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    @property
    def pixel_length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)

    @property
    def pixelLength(self) -> float:
        return self.pixel_length

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "sheetId": self.sheet_id,
            "x1": self.x1,
            "y1": self.y1,
            "x2": self.x2,
            "y2": self.y2,
        }
        if self.label is not None:
            out["label"] = self.label
        return out

    toJson = to_json

    @staticmethod
    def from_json(raw: Any) -> ReferenceLine | None:
        if not isinstance(raw, Mapping):
            return None
        rid = raw.get("id")
        sid = raw.get("sheetId")
        x1, y1, x2, y2 = raw.get("x1"), raw.get("y1"), raw.get("x2"), raw.get("y2")
        if (
            not isinstance(rid, str)
            or not isinstance(sid, str)
            or not _is_num(x1)
            or not _is_num(y1)
            or not _is_num(x2)
            or not _is_num(y2)
        ):
            return None
        return ReferenceLine(
            id=rid,
            sheet_id=sid,
            x1=float(x1),
            y1=float(y1),
            x2=float(x2),
            y2=float(y2),
            label=raw["label"] if isinstance(raw.get("label"), str) else None,
        )

    fromJson = from_json


# ── GridLine JSON helpers (lib/store/grid_store.dart) ──────────────────────


def grid_line_to_json(line: GridLine) -> dict[str, Any]:
    return {
        "id": line.id,
        "sheetId": line.sheet_id,
        "axis": "col" if line.family == GridFamily.column else "row",
        "pos": line.position,
        "label": line.label,
    }


gridLineToJson = grid_line_to_json


def grid_line_from_json(raw: Any) -> GridLine | None:
    if not isinstance(raw, Mapping):
        return None
    gid = raw.get("id")
    sid = raw.get("sheetId")
    axis = raw.get("axis")
    pos = raw.get("pos")
    label = raw.get("label")
    if (
        not isinstance(gid, str)
        or not isinstance(sid, str)
        or not _is_num(pos)
        or not isinstance(label, str)
    ):
        return None
    if axis == "col":
        family: GridFamily | None = GridFamily.column
    elif axis == "row":
        family = GridFamily.row
    else:
        family = None
    canonical = canonical_grid_label(label)
    if family is None or not math.isfinite(float(pos)) or canonical is None:
        return None
    return GridLine(
        id=gid,
        sheet_id=sid,
        family=family,
        position=float(pos),
        label=canonical,
    )


gridLineFromJson = grid_line_from_json


# ── Shared network node/edge JSON serialization ────────────────────────────


def net_node_to_json(n: NetNode) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": n.id,
        "sheetId": n.sheet_id,
        "x": n.x,
        "y": n.y,
        "floor": n.floor_index,
        "role": n.role.name,
    }
    if n.elevation is not None:
        out["elev_m"] = n.elevation.meters
    if n.mount_height is not None:
        out["mount_h_m"] = n.mount_height.meters
    if n.z_offset_m != 0.0:
        out["z_offset_m"] = n.z_offset_m
    if n.fixture is not None:
        out["fixture"] = n.fixture.name
    if n.airflow is not None:
        out["airflow_lps"] = n.airflow.in_liters_per_second
    if n.custom_fixture_id is not None:
        out["customFixtureId"] = n.custom_fixture_id
    if n.roof_area_m2 is not None:
        out["roof_area_m2"] = n.roof_area_m2
    if n.component is not None:
        out["component"] = n.component.name
    if n.tank_capacity_litres is not None:
        out["tank_l"] = n.tank_capacity_litres
    if n.tank_refill_hours is not None:
        out["tank_refill_h"] = n.tank_refill_hours
    if n.electrical_load_w is not None:
        out["elec_w"] = n.electrical_load_w
    if n.face_width_mm is not None:
        out["face_w_mm"] = n.face_width_mm
    if n.face_height_mm is not None:
        out["face_h_mm"] = n.face_height_mm
    if n.fitting_type is not None and n.fitting_type != JunctionFitting.auto:
        out["fitting"] = n.fitting_type.name
    if n.auto_placed_room_id is not None:
        out["auto_room"] = n.auto_placed_room_id
    if n.tag_no is not None:
        out["tag_no"] = n.tag_no
    return out


netNodeToJson = net_node_to_json


def net_node_from_json(n: Mapping[str, Any]) -> NetNode:
    elev_raw = _to_float_or_none(n.get("elev_m"))
    mount_raw = _to_float_or_none(n.get("mount_h_m"))
    z_off_raw = _to_float_or_none(n.get("z_offset_m"))
    z_off = z_off_raw if (z_off_raw is not None and math.isfinite(z_off_raw)) else 0.0
    airflow_lps = _decode_non_negative(n.get("airflow_lps"))
    tag_raw = n.get("tag_no")
    tag_no = (
        int(tag_raw)
        if (_is_num(tag_raw) and math.isfinite(float(tag_raw)) and tag_raw >= 1)
        else None
    )
    return NetNode(
        id=str(n["id"]),
        sheet_id=str(n["sheetId"]),
        x=float(n["x"]),
        y=float(n["y"]),
        floor_index=int(n["floor"]),
        role=_enum_or(NodeRole, n.get("role"), NodeRole.main),
        elevation=Length(elev_raw) if elev_raw is not None else None,
        mount_height=Length(mount_raw) if mount_raw is not None else None,
        z_offset_m=z_off,
        fixture=_enum_or_null(PlumbingFixture, n.get("fixture")),
        airflow=(
            FlowRate.liters_per_second(airflow_lps)
            if airflow_lps is not None
            else None
        ),
        custom_fixture_id=(
            n["customFixtureId"]
            if isinstance(n.get("customFixtureId"), str)
            else None
        ),
        roof_area_m2=_decode_non_negative(n.get("roof_area_m2")),
        component=_enum_or_null(NodeComponent, n.get("component")),
        tank_capacity_litres=_decode_non_negative(n.get("tank_l")),
        tank_refill_hours=_decode_positive(n.get("tank_refill_h")),
        electrical_load_w=_decode_non_negative(n.get("elec_w")),
        face_width_mm=_decode_positive(n.get("face_w_mm")),
        face_height_mm=_decode_positive(n.get("face_h_mm")),
        fitting_type=_enum_or_null(JunctionFitting, n.get("fitting")),
        auto_placed_room_id=(
            n["auto_room"] if isinstance(n.get("auto_room"), str) else None
        ),
        tag_no=tag_no,
    )


netNodeFromJson = net_node_from_json


def net_edge_to_json(e: NetEdge) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": e.id,
        "from": e.from_id,
        "to": e.to_id,
        "service": e.service.name,
        "kind": e.kind.name,
    }
    if e.pipe_product is not None:
        out["pipe_product"] = e.pipe_product.name
    if e.duct_product is not None:
        out["duct_product"] = e.duct_product.name
    if e.size_override is not None:
        out["size_override_mm"] = e.size_override.in_millimeters
    return out


netEdgeToJson = net_edge_to_json


def net_edge_from_json(e: Mapping[str, Any]) -> NetEdge:
    so_mm = _decode_positive(e.get("size_override_mm"))
    return NetEdge(
        id=str(e["id"]),
        from_id=str(e["from"]),
        to_id=str(e["to"]),
        service=_enum_or(ServiceType, e.get("service"), ServiceType.coldWater),
        kind=_enum_or(EdgeKind, e.get("kind"), EdgeKind.run),
        pipe_product=_enum_or_null(PipeProduct, e.get("pipe_product")),
        duct_product=_enum_or_null(DuctProduct, e.get("duct_product")),
        size_override=Diameter.mm(so_mm) if so_mm is not None else None,
    )


netEdgeFromJson = net_edge_from_json


# ── IssueAck, SavedAssembly, DocumentControl, DesignSettings ──────────────


@dataclass(frozen=True, slots=True)
class IssueAck:
    """I4 audit metadata attached to an acknowledged advisory."""

    key: str
    author: str = ""
    note: str = ""
    date: str = ""

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {"key": self.key}
        if self.author:
            out["author"] = self.author
        if self.note:
            out["note"] = self.note
        if self.date:
            out["date"] = self.date
        return out

    toJson = to_json

    @staticmethod
    def from_json(raw: Any) -> IssueAck | None:
        if isinstance(raw, str):
            return IssueAck(key=raw)
        if isinstance(raw, Mapping):
            k = raw.get("key")
            if not isinstance(k, str) or not k:
                return None
            return IssueAck(
                key=k,
                author=raw["author"] if isinstance(raw.get("author"), str) else "",
                note=raw["note"] if isinstance(raw.get("note"), str) else "",
                date=raw["date"] if isinstance(raw.get("date"), str) else "",
            )
        return None

    fromJson = from_json


@dataclass(frozen=True, init=False, slots=True)
class SavedAssembly:
    """Named, re-stampable group of drawn nodes + edges (E5)."""

    id: str
    name: str
    nodes: list[NetNode]
    edges: list[NetEdge]

    def __init__(
        self,
        *,
        id: str,
        name: str,
        nodes: Sequence[NetNode] = (),
        edges: Sequence[NetEdge] = (),
    ) -> None:
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "name", name)
        object.__setattr__(self, "nodes", list(nodes))
        object.__setattr__(self, "edges", list(edges))

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "nodes": [net_node_to_json(n) for n in self.nodes],
            "edges": [net_edge_to_json(e) for e in self.edges],
        }

    toJson = to_json

    @staticmethod
    def from_json(raw: Any) -> SavedAssembly | None:
        if not isinstance(raw, Mapping):
            return None
        aid = raw.get("id")
        name = raw.get("name")
        if not isinstance(aid, str) or not isinstance(name, str):
            return None
        raw_nodes = raw.get("nodes")
        raw_edges = raw.get("edges")
        nodes = [
            net_node_from_json(n)
            for n in (raw_nodes if isinstance(raw_nodes, list) else ())
            if isinstance(n, Mapping)
        ]
        edges = [
            net_edge_from_json(e)
            for e in (raw_edges if isinstance(raw_edges, list) else ())
            if isinstance(e, Mapping)
        ]
        return SavedAssembly(id=aid, name=name, nodes=nodes, edges=edges)

    fromJson = from_json


kIssueStatusPresets: tuple[str, ...] = (
    "UNTUK TENDER",
    "UNTUK KONSTRUKSI",
    "UNTUK PERSETUJUAN",
    "AS BUILT",
)
K_ISSUE_STATUS_PRESETS = kIssueStatusPresets


@dataclass(frozen=True, init=False)
class DocumentControl:
    """User-editable document-control identity for title blocks & report headers."""

    document_number: str | None
    revision_tag: str | None
    client_name: str | None
    prepared_by: str | None
    checked_by: str | None
    approved_by: str | None
    owner_name: str | None
    consultant_name: str | None
    project_address: str | None
    issue_status: str | None
    revisions: list[Revision]
    drawing_language: DrawingLanguage
    general_notes: list[str]
    hide_default_general_notes: bool
    typical_detail_modes: dict[TypicalDetail, TypicalDetailMode]
    typical_detail_values: dict[str, str]

    def __init__(
        self,
        *,
        document_number: str | None = None,
        documentNumber: str | None = None,
        revision_tag: str | None = None,
        revisionTag: str | None = None,
        client_name: str | None = None,
        clientName: str | None = None,
        prepared_by: str | None = None,
        preparedBy: str | None = None,
        checked_by: str | None = None,
        checkedBy: str | None = None,
        approved_by: str | None = None,
        approvedBy: str | None = None,
        owner_name: str | None = None,
        ownerName: str | None = None,
        consultant_name: str | None = None,
        consultantName: str | None = None,
        project_address: str | None = None,
        projectAddress: str | None = None,
        issue_status: str | None = None,
        issueStatus: str | None = None,
        revisions: Sequence[Revision] = (),
        drawing_language: DrawingLanguage | None = None,
        drawingLanguage: DrawingLanguage | None = None,
        general_notes: Sequence[str] | None = None,
        generalNotes: Sequence[str] | None = None,
        hide_default_general_notes: bool | None = None,
        hideDefaultGeneralNotes: bool | None = None,
        typical_detail_modes: Mapping[TypicalDetail, TypicalDetailMode] | None = None,
        typicalDetailModes: Mapping[TypicalDetail, TypicalDetailMode] | None = None,
        typical_detail_values: Mapping[str, str] | None = None,
        typicalDetailValues: Mapping[str, str] | None = None,
    ) -> None:
        dl = (
            drawing_language
            if drawing_language is not None
            else (
                drawingLanguage
                if drawingLanguage is not None
                else kDefaultDrawingLanguage
            )
        )
        gn = general_notes if general_notes is not None else generalNotes
        hd = (
            hide_default_general_notes
            if hide_default_general_notes is not None
            else (
                hideDefaultGeneralNotes
                if hideDefaultGeneralNotes is not None
                else False
            )
        )
        tdm = (
            typical_detail_modes
            if typical_detail_modes is not None
            else typicalDetailModes
        )
        tdv = (
            typical_detail_values
            if typical_detail_values is not None
            else typicalDetailValues
        )
        object.__setattr__(
            self,
            "document_number",
            document_number if document_number is not None else documentNumber,
        )
        object.__setattr__(
            self,
            "revision_tag",
            revision_tag if revision_tag is not None else revisionTag,
        )
        object.__setattr__(
            self,
            "client_name",
            client_name if client_name is not None else clientName,
        )
        object.__setattr__(
            self,
            "prepared_by",
            prepared_by if prepared_by is not None else preparedBy,
        )
        object.__setattr__(
            self,
            "checked_by",
            checked_by if checked_by is not None else checkedBy,
        )
        object.__setattr__(
            self,
            "approved_by",
            approved_by if approved_by is not None else approvedBy,
        )
        object.__setattr__(
            self,
            "owner_name",
            owner_name if owner_name is not None else ownerName,
        )
        object.__setattr__(
            self,
            "consultant_name",
            consultant_name if consultant_name is not None else consultantName,
        )
        object.__setattr__(
            self,
            "project_address",
            project_address if project_address is not None else projectAddress,
        )
        object.__setattr__(
            self,
            "issue_status",
            issue_status if issue_status is not None else issueStatus,
        )
        object.__setattr__(self, "revisions", list(revisions))
        object.__setattr__(self, "drawing_language", dl)
        object.__setattr__(
            self, "general_notes", list(gn) if gn is not None else []
        )
        object.__setattr__(self, "hide_default_general_notes", bool(hd))
        object.__setattr__(
            self,
            "typical_detail_modes",
            dict(tdm) if tdm is not None else {},
        )
        object.__setattr__(
            self,
            "typical_detail_values",
            dict(tdv) if tdv is not None else {},
        )

    @property
    def documentNumber(self) -> str | None:
        return self.document_number

    @property
    def revisionTag(self) -> str | None:
        return self.revision_tag

    @property
    def clientName(self) -> str | None:
        return self.client_name

    @property
    def preparedBy(self) -> str | None:
        return self.prepared_by

    @property
    def checkedBy(self) -> str | None:
        return self.checked_by

    @property
    def approvedBy(self) -> str | None:
        return self.approved_by

    @property
    def ownerName(self) -> str | None:
        return self.owner_name

    @property
    def consultantName(self) -> str | None:
        return self.consultant_name

    @property
    def projectAddress(self) -> str | None:
        return self.project_address

    @property
    def issueStatus(self) -> str | None:
        return self.issue_status

    @property
    def drawingLanguage(self) -> DrawingLanguage:
        return self.drawing_language

    @property
    def generalNotes(self) -> list[str]:
        return self.general_notes

    @property
    def hideDefaultGeneralNotes(self) -> bool:
        return self.hide_default_general_notes

    @property
    def typicalDetailModes(self) -> dict[TypicalDetail, TypicalDetailMode]:
        return self.typical_detail_modes

    @property
    def typicalDetailValues(self) -> dict[str, str]:
        return self.typical_detail_values

    @property
    def typical_detail_options(self) -> TypicalDetailOptions:
        return TypicalDetailOptions(
            modes=self.typical_detail_modes,
            values=self.typical_detail_values,
        )

    @property
    def typicalDetailOptions(self) -> TypicalDetailOptions:
        return self.typical_detail_options

    def copy_with_revisions(self, revisions: Sequence[Revision]) -> DocumentControl:
        return DocumentControl(
            document_number=self.document_number,
            revision_tag=self.revision_tag,
            client_name=self.client_name,
            prepared_by=self.prepared_by,
            checked_by=self.checked_by,
            approved_by=self.approved_by,
            owner_name=self.owner_name,
            consultant_name=self.consultant_name,
            project_address=self.project_address,
            issue_status=self.issue_status,
            revisions=revisions,
            drawing_language=self.drawing_language,
            general_notes=self.general_notes,
            hide_default_general_notes=self.hide_default_general_notes,
            typical_detail_modes=self.typical_detail_modes,
            typical_detail_values=self.typical_detail_values,
        )

    copyWithRevisions = copy_with_revisions

    @staticmethod
    def from_settings(settings: DesignSettings) -> DocumentControl:
        return DocumentControl(
            document_number=settings.document_number,
            revision_tag=settings.revision_tag,
            client_name=settings.client_name,
            prepared_by=settings.prepared_by,
            checked_by=settings.checked_by,
            approved_by=settings.approved_by,
            owner_name=settings.owner_name,
            consultant_name=settings.consultant_name,
            project_address=settings.project_address,
            issue_status=settings.issue_status,
            revisions=settings.revisions,
            drawing_language=settings.drawing_language,
            general_notes=settings.general_notes,
            hide_default_general_notes=settings.hide_default_general_notes,
            typical_detail_modes=settings.typical_detail_modes,
            typical_detail_values=settings.typical_detail_values,
        )

    fromSettings = from_settings


@dataclass(frozen=True, init=False)
class DesignSettings:
    """Persisted project-wide design inputs, commercial settings, and document control."""

    occupancy: Occupancy
    upfeed: bool
    mep_duty_feed_enabled: bool
    duct_shape: DuctShape
    duct_method: DuctSizingMethod
    rainfall_mm_per_hr: float
    runoff_coefficient_storm: float
    fire_hazard: FireHazardClass
    brightness: Brightness
    locale_code: str
    price_list: dict[str, float]
    labour_rate_per_hour: float
    overhead_pct: float
    contingency_pct: float
    margin_pct: float
    fixture_library: list[CustomFixture]
    cooling_load_method: str
    drainage_slope: float
    mains_head_m: float
    population: int | None
    demand_per_person_l: float | None
    ground_storage_days: float
    demand_use: str | None
    roof_storage_fraction: float
    hot_water_flow_temp_c: float
    hot_water_delta_t_k: float
    anthropic_api_key: str
    ai_model: str
    ai_provider: str
    document_number: str | None
    revision_tag: str | None
    client_name: str | None
    prepared_by: str | None
    checked_by: str | None
    approved_by: str | None
    owner_name: str | None
    consultant_name: str | None
    project_address: str | None
    issue_status: str | None
    drawing_language: DrawingLanguage
    general_notes: list[str]
    hide_default_general_notes: bool
    typical_detail_modes: dict[TypicalDetail, TypicalDetailMode]
    typical_detail_values: dict[str, str]
    revisions: list[Revision]
    saved_assemblies: list[SavedAssembly]
    acknowledged_issues: list[IssueAck]
    equipment_model_specs: dict[str, str]
    standards_profile: str

    def __init__(
        self,
        *,
        occupancy: Occupancy = Occupancy.private,
        upfeed: bool = False,
        mep_duty_feed_enabled: bool | None = None,
        mepDutyFeedEnabled: bool | None = None,
        duct_shape: DuctShape | None = None,
        ductShape: DuctShape | None = None,
        duct_method: DuctSizingMethod | None = None,
        ductMethod: DuctSizingMethod | None = None,
        rainfall_mm_per_hr: float | None = None,
        rainfallMmPerHr: float | None = None,
        runoff_coefficient_storm: float | None = None,
        runoffCoefficientStorm: float | None = None,
        fire_hazard: FireHazardClass | None = None,
        fireHazard: FireHazardClass | None = None,
        brightness: Brightness = Brightness.dark,
        locale_code: str | None = None,
        localeCode: str | None = None,
        price_list: Mapping[str, float] | None = None,
        priceList: Mapping[str, float] | None = None,
        labour_rate_per_hour: float | None = None,
        labourRatePerHour: float | None = None,
        overhead_pct: float | None = None,
        overheadPct: float | None = None,
        contingency_pct: float | None = None,
        contingencyPct: float | None = None,
        margin_pct: float | None = None,
        marginPct: float | None = None,
        fixture_library: Sequence[CustomFixture] | None = None,
        fixtureLibrary: Sequence[CustomFixture] | None = None,
        cooling_load_method: str | None = None,
        coolingLoadMethod: str | None = None,
        drainage_slope: float | None = None,
        drainageSlope: float | None = None,
        mains_head_m: float | None = None,
        mainsHeadM: float | None = None,
        population: int | None = None,
        demand_per_person_l: float | None = None,
        demandPerPersonL: float | None = None,
        ground_storage_days: float | None = None,
        groundStorageDays: float | None = None,
        demand_use: str | None = None,
        demandUse: str | None = None,
        roof_storage_fraction: float | None = None,
        roofStorageFraction: float | None = None,
        hot_water_flow_temp_c: float | None = None,
        hotWaterFlowTempC: float | None = None,
        hot_water_delta_t_k: float | None = None,
        hotWaterDeltaTK: float | None = None,
        anthropic_api_key: str | None = None,
        anthropicApiKey: str | None = None,
        ai_model: str | None = None,
        aiModel: str | None = None,
        ai_provider: str | None = None,
        aiProvider: str | None = None,
        document_number: str | None = None,
        documentNumber: str | None = None,
        revision_tag: str | None = None,
        revisionTag: str | None = None,
        client_name: str | None = None,
        clientName: str | None = None,
        prepared_by: str | None = None,
        preparedBy: str | None = None,
        checked_by: str | None = None,
        checkedBy: str | None = None,
        approved_by: str | None = None,
        approvedBy: str | None = None,
        owner_name: str | None = None,
        ownerName: str | None = None,
        consultant_name: str | None = None,
        consultantName: str | None = None,
        project_address: str | None = None,
        projectAddress: str | None = None,
        issue_status: str | None = None,
        issueStatus: str | None = None,
        drawing_language: DrawingLanguage | None = None,
        drawingLanguage: DrawingLanguage | None = None,
        general_notes: Sequence[str] | None = None,
        generalNotes: Sequence[str] | None = None,
        hide_default_general_notes: bool | None = None,
        hideDefaultGeneralNotes: bool | None = None,
        typical_detail_modes: Mapping[TypicalDetail, TypicalDetailMode] | None = None,
        typicalDetailModes: Mapping[TypicalDetail, TypicalDetailMode] | None = None,
        typical_detail_values: Mapping[str, str] | None = None,
        typicalDetailValues: Mapping[str, str] | None = None,
        revisions: Sequence[Revision] = (),
        saved_assemblies: Sequence[SavedAssembly] | None = None,
        savedAssemblies: Sequence[SavedAssembly] | None = None,
        acknowledged_issues: Sequence[IssueAck] | None = None,
        acknowledgedIssues: Sequence[IssueAck] | None = None,
        equipment_model_specs: Mapping[str, str] | None = None,
        equipmentModelSpecs: Mapping[str, str] | None = None,
        standards_profile: str | None = None,
        standardsProfile: str | None = None,
    ) -> None:
        def pick(a: Any, b: Any, default: Any) -> Any:
            return a if a is not None else (b if b is not None else default)

        object.__setattr__(self, "occupancy", occupancy)
        object.__setattr__(self, "upfeed", bool(upfeed))
        object.__setattr__(
            self,
            "mep_duty_feed_enabled",
            bool(pick(mep_duty_feed_enabled, mepDutyFeedEnabled, False)),
        )
        object.__setattr__(
            self, "duct_shape", pick(duct_shape, ductShape, DuctShape.round)
        )
        object.__setattr__(
            self,
            "duct_method",
            pick(duct_method, ductMethod, DuctSizingMethod.velocity),
        )
        object.__setattr__(
            self,
            "rainfall_mm_per_hr",
            float(pick(rainfall_mm_per_hr, rainfallMmPerHr, 200.0)),
        )
        object.__setattr__(
            self,
            "runoff_coefficient_storm",
            float(
                pick(
                    runoff_coefficient_storm,
                    runoffCoefficientStorm,
                    kDefaultRunoffCoefficient,
                )
            ),
        )
        object.__setattr__(
            self,
            "fire_hazard",
            pick(fire_hazard, fireHazard, FireHazardClass.ordinaryHazard1),
        )
        object.__setattr__(self, "brightness", brightness)
        object.__setattr__(
            self, "locale_code", pick(locale_code, localeCode, "en")
        )
        pl = pick(price_list, priceList, None)
        object.__setattr__(
            self, "price_list", dict(pl) if pl is not None else {}
        )
        object.__setattr__(
            self,
            "labour_rate_per_hour",
            float(pick(labour_rate_per_hour, labourRatePerHour, 150000.0)),
        )
        object.__setattr__(
            self, "overhead_pct", float(pick(overhead_pct, overheadPct, 10.0))
        )
        object.__setattr__(
            self,
            "contingency_pct",
            float(pick(contingency_pct, contingencyPct, 5.0)),
        )
        object.__setattr__(
            self, "margin_pct", float(pick(margin_pct, marginPct, 15.0))
        )
        fl = pick(fixture_library, fixtureLibrary, None)
        object.__setattr__(
            self, "fixture_library", list(fl) if fl is not None else []
        )
        object.__setattr__(
            self,
            "cooling_load_method",
            pick(cooling_load_method, coolingLoadMethod, "simple"),
        )
        object.__setattr__(
            self,
            "drainage_slope",
            float(pick(drainage_slope, drainageSlope, 0.01)),
        )
        object.__setattr__(
            self,
            "mains_head_m",
            float(pick(mains_head_m, mainsHeadM, kDefaultMainsHeadM)),
        )
        object.__setattr__(
            self,
            "population",
            int(population) if population is not None else None,
        )
        dpp = pick(demand_per_person_l, demandPerPersonL, None)
        object.__setattr__(
            self, "demand_per_person_l", float(dpp) if dpp is not None else None
        )
        object.__setattr__(
            self,
            "ground_storage_days",
            float(
                pick(
                    ground_storage_days,
                    groundStorageDays,
                    kGroundStorageDaysDefault,
                )
            ),
        )
        object.__setattr__(
            self, "demand_use", pick(demand_use, demandUse, None)
        )
        object.__setattr__(
            self,
            "roof_storage_fraction",
            float(
                pick(
                    roof_storage_fraction,
                    roofStorageFraction,
                    kRoofStorageFractionDefault,
                )
            ),
        )
        object.__setattr__(
            self,
            "hot_water_flow_temp_c",
            float(pick(hot_water_flow_temp_c, hotWaterFlowTempC, 60.0)),
        )
        object.__setattr__(
            self,
            "hot_water_delta_t_k",
            float(pick(hot_water_delta_t_k, hotWaterDeltaTK, 5.0)),
        )
        object.__setattr__(
            self,
            "anthropic_api_key",
            pick(anthropic_api_key, anthropicApiKey, ""),
        )
        object.__setattr__(
            self, "ai_model", pick(ai_model, aiModel, "claude-sonnet-4-6")
        )
        object.__setattr__(
            self, "ai_provider", pick(ai_provider, aiProvider, "anthropic")
        )
        object.__setattr__(
            self, "document_number", pick(document_number, documentNumber, None)
        )
        object.__setattr__(
            self, "revision_tag", pick(revision_tag, revisionTag, None)
        )
        object.__setattr__(
            self, "client_name", pick(client_name, clientName, None)
        )
        object.__setattr__(
            self, "prepared_by", pick(prepared_by, preparedBy, None)
        )
        object.__setattr__(
            self, "checked_by", pick(checked_by, checkedBy, None)
        )
        object.__setattr__(
            self, "approved_by", pick(approved_by, approvedBy, None)
        )
        object.__setattr__(
            self, "owner_name", pick(owner_name, ownerName, None)
        )
        object.__setattr__(
            self, "consultant_name", pick(consultant_name, consultantName, None)
        )
        object.__setattr__(
            self, "project_address", pick(project_address, projectAddress, None)
        )
        object.__setattr__(
            self, "issue_status", pick(issue_status, issueStatus, None)
        )
        object.__setattr__(
            self,
            "drawing_language",
            pick(drawing_language, drawingLanguage, kDefaultDrawingLanguage),
        )
        gn = pick(general_notes, generalNotes, None)
        object.__setattr__(
            self, "general_notes", list(gn) if gn is not None else []
        )
        object.__setattr__(
            self,
            "hide_default_general_notes",
            bool(
                pick(
                    hide_default_general_notes,
                    hideDefaultGeneralNotes,
                    False,
                )
            ),
        )
        tdm = pick(typical_detail_modes, typicalDetailModes, None)
        object.__setattr__(
            self, "typical_detail_modes", dict(tdm) if tdm is not None else {}
        )
        tdv = pick(typical_detail_values, typicalDetailValues, None)
        object.__setattr__(
            self, "typical_detail_values", dict(tdv) if tdv is not None else {}
        )
        object.__setattr__(self, "revisions", list(revisions))
        sa = pick(saved_assemblies, savedAssemblies, None)
        object.__setattr__(
            self, "saved_assemblies", list(sa) if sa is not None else []
        )
        ai = pick(acknowledged_issues, acknowledgedIssues, None)
        object.__setattr__(
            self, "acknowledged_issues", list(ai) if ai is not None else []
        )
        ems = pick(equipment_model_specs, equipmentModelSpecs, None)
        object.__setattr__(
            self,
            "equipment_model_specs",
            dict(ems) if ems is not None else {},
        )
        raw_sp = pick(standards_profile, standardsProfile, "sni_puil")
        sp = str(raw_sp) if raw_sp in ("sni_puil", "us_ipc_nec") else "sni_puil"
        object.__setattr__(self, "standards_profile", sp)

    @property
    def mepDutyFeedEnabled(self) -> bool:
        return self.mep_duty_feed_enabled

    @property
    def ductShape(self) -> DuctShape:
        return self.duct_shape

    @property
    def ductMethod(self) -> DuctSizingMethod:
        return self.duct_method

    @property
    def rainfallMmPerHr(self) -> float:
        return self.rainfall_mm_per_hr

    @property
    def runoffCoefficientStorm(self) -> float:
        return self.runoff_coefficient_storm

    @property
    def fireHazard(self) -> FireHazardClass:
        return self.fire_hazard

    @property
    def localeCode(self) -> str:
        return self.locale_code

    @property
    def priceList(self) -> dict[str, float]:
        return self.price_list

    @property
    def labourRatePerHour(self) -> float:
        return self.labour_rate_per_hour

    @property
    def overheadPct(self) -> float:
        return self.overhead_pct

    @property
    def contingencyPct(self) -> float:
        return self.contingency_pct

    @property
    def marginPct(self) -> float:
        return self.margin_pct

    @property
    def fixtureLibrary(self) -> list[CustomFixture]:
        return self.fixture_library

    @property
    def coolingLoadMethod(self) -> str:
        return self.cooling_load_method

    @property
    def drainageSlope(self) -> float:
        return self.drainage_slope

    @property
    def mainsHeadM(self) -> float:
        return self.mains_head_m

    @property
    def demandPerPersonL(self) -> float | None:
        return self.demand_per_person_l

    @property
    def groundStorageDays(self) -> float:
        return self.ground_storage_days

    @property
    def demandUse(self) -> str | None:
        return self.demand_use

    @property
    def roofStorageFraction(self) -> float:
        return self.roof_storage_fraction

    @property
    def hotWaterFlowTempC(self) -> float:
        return self.hot_water_flow_temp_c

    @property
    def hotWaterDeltaTK(self) -> float:
        return self.hot_water_delta_t_k

    @property
    def anthropicApiKey(self) -> str:
        return self.anthropic_api_key

    @property
    def aiModel(self) -> str:
        return self.ai_model

    @property
    def aiProvider(self) -> str:
        return self.ai_provider

    @property
    def documentNumber(self) -> str | None:
        return self.document_number

    @property
    def revisionTag(self) -> str | None:
        return self.revision_tag

    @property
    def clientName(self) -> str | None:
        return self.client_name

    @property
    def preparedBy(self) -> str | None:
        return self.prepared_by

    @property
    def checkedBy(self) -> str | None:
        return self.checked_by

    @property
    def approvedBy(self) -> str | None:
        return self.approved_by

    @property
    def ownerName(self) -> str | None:
        return self.owner_name

    @property
    def consultantName(self) -> str | None:
        return self.consultant_name

    @property
    def projectAddress(self) -> str | None:
        return self.project_address

    @property
    def issueStatus(self) -> str | None:
        return self.issue_status

    @property
    def drawingLanguage(self) -> DrawingLanguage:
        return self.drawing_language

    @property
    def generalNotes(self) -> list[str]:
        return self.general_notes

    @property
    def hideDefaultGeneralNotes(self) -> bool:
        return self.hide_default_general_notes

    @property
    def typicalDetailModes(self) -> dict[TypicalDetail, TypicalDetailMode]:
        return self.typical_detail_modes

    @property
    def typicalDetailValues(self) -> dict[str, str]:
        return self.typical_detail_values

    @property
    def savedAssemblies(self) -> list[SavedAssembly]:
        return self.saved_assemblies

    @property
    def acknowledgedIssues(self) -> list[IssueAck]:
        return self.acknowledged_issues

    @property
    def equipmentModelSpecs(self) -> dict[str, str]:
        return self.equipment_model_specs

    @property
    def standardsProfile(self) -> str:
        return self.standards_profile

    @property
    def document_control(self) -> DocumentControl:
        return DocumentControl.from_settings(self)

    @property
    def documentControl(self) -> DocumentControl:
        return self.document_control

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "occupancy": self.occupancy.name,
            "upfeed": self.upfeed,
        }
        if self.mep_duty_feed_enabled:
            out["mepDutyFeed"] = True
        out["ductShape"] = self.duct_shape.name
        out["ductMethod"] = self.duct_method.name
        out["rainfall_mmhr"] = self.rainfall_mm_per_hr
        out["runoff_c"] = self.runoff_coefficient_storm
        out["fireHazard"] = self.fire_hazard.name
        out["brightness"] = (
            "dark" if self.brightness == Brightness.dark else "light"
        )
        out["locale"] = self.locale_code
        out["priceList"] = dict(self.price_list)
        out["labourRatePerHour"] = self.labour_rate_per_hour
        out["overheadPct"] = self.overhead_pct
        out["contingencyPct"] = self.contingency_pct
        out["marginPct"] = self.margin_pct
        out["fixtureLibrary"] = [f.to_json() for f in self.fixture_library]
        out["coolingLoadMethod"] = self.cooling_load_method
        out["drainageSlope"] = self.drainage_slope
        if self.mains_head_m != kDefaultMainsHeadM:
            out["mainsHead_m"] = self.mains_head_m
        if self.population is not None:
            out["population"] = self.population
        if self.demand_per_person_l is not None:
            out["demand_lpd"] = self.demand_per_person_l
        if self.demand_use is not None:
            out["demand_use"] = self.demand_use
        if self.ground_storage_days != kGroundStorageDaysDefault:
            out["ground_storage_days"] = self.ground_storage_days
        if self.roof_storage_fraction != kRoofStorageFractionDefault:
            out["roof_storage_frac"] = self.roof_storage_fraction
        out["hotWaterFlowTempC"] = self.hot_water_flow_temp_c
        out["hotWaterDeltaTK"] = self.hot_water_delta_t_k
        # B8: anthropicApiKey is intentionally NEVER written out to shareable .mechx
        out["aiModel"] = self.ai_model
        out["aiProvider"] = self.ai_provider

        for key, val in (
            ("documentNumber", self.document_number),
            ("revisionTag", self.revision_tag),
            ("clientName", self.client_name),
            ("preparedBy", self.prepared_by),
            ("checkedBy", self.checked_by),
            ("approvedBy", self.approved_by),
            ("ownerName", self.owner_name),
            ("consultantName", self.consultant_name),
            ("projectAddress", self.project_address),
            ("issueStatus", self.issue_status),
        ):
            if val is not None and len(val) > 0:
                out[key] = val

        if self.drawing_language != kDefaultDrawingLanguage:
            out["drawingLanguage"] = self.drawing_language.storage_name
        if self.general_notes:
            out["generalNotes"] = list(self.general_notes)
        if self.hide_default_general_notes:
            out["hideDefaultGeneralNotes"] = True

        modes_json = typical_detail_modes_to_json(self.typical_detail_modes)
        if modes_json:
            out["typicalDetailModes"] = modes_json
        if self.typical_detail_values:
            out["typicalDetailValues"] = {
                k: self.typical_detail_values[k]
                for k in sorted(self.typical_detail_values.keys())
            }
        if self.revisions:
            rev_list: list[dict[str, Any]] = []
            for r in self.revisions:
                row: dict[str, Any] = {
                    "date": r.date,
                    "description": r.description,
                }
                if r.rev:
                    row["rev"] = r.rev
                rev_list.append(row)
            out["revisions"] = rev_list
        if self.saved_assemblies:
            out["savedAssemblies"] = [a.to_json() for a in self.saved_assemblies]
        if self.acknowledged_issues:
            out["acknowledgedIssues"] = [
                a.to_json() for a in self.acknowledged_issues
            ]
        if self.equipment_model_specs:
            out["equipmentModelSpecs"] = dict(self.equipment_model_specs)
        if self.standards_profile != "sni_puil":
            out["standardsProfile"] = self.standards_profile
        return out

    toJson = to_json

    @staticmethod
    def from_json(raw_json: Mapping[Any, Any]) -> DesignSettings:
        pop_raw = raw_json.get("population")
        population: int | None = None
        if _is_num(pop_raw) and math.isfinite(float(pop_raw)) and pop_raw >= 1:
            population = int(math.floor(float(pop_raw) + 0.5))

        du_raw = raw_json.get("demand_use")
        demand_use: str | None = None
        if isinstance(du_raw, str):
            matched_use = daily_demand_use_named(du_raw)
            if matched_use is not None:
                demand_use = matched_use.name

        dlpd_raw = raw_json.get("demand_lpd")
        demand_lpd: float | None = None
        if _is_num(dlpd_raw) and math.isfinite(float(dlpd_raw)) and dlpd_raw > 0:
            demand_lpd = max(1.0, min(2000.0, float(dlpd_raw)))

        ai_model_raw = raw_json.get("aiModel")
        ai_model = (
            ai_model_raw
            if (isinstance(ai_model_raw, str) and len(ai_model_raw) > 0)
            else "claude-sonnet-4-6"
        )
        ai_provider_raw = raw_json.get("aiProvider")
        ai_provider = (
            ai_provider_raw
            if ai_provider_raw in ("openai", "glm")
            else "anthropic"
        )

        raw_gn = raw_json.get("generalNotes")
        general_notes = (
            [n for n in raw_gn if isinstance(n, str)]
            if isinstance(raw_gn, list)
            else []
        )

        rf = _to_float_or_none(raw_json.get("rainfall_mmhr"))
        rc = _to_float_or_none(raw_json.get("runoff_c"))

        return DesignSettings(
            occupancy=_enum_or(
                Occupancy, raw_json.get("occupancy"), Occupancy.private
            ),
            upfeed=(raw_json.get("upfeed") is True),
            mep_duty_feed_enabled=(raw_json.get("mepDutyFeed") is True),
            duct_shape=_enum_or(
                DuctShape, raw_json.get("ductShape"), DuctShape.round
            ),
            duct_method=_enum_or(
                DuctSizingMethod,
                raw_json.get("ductMethod"),
                DuctSizingMethod.velocity,
            ),
            rainfall_mm_per_hr=rf if rf is not None else 200.0,
            runoff_coefficient_storm=(
                rc if rc is not None else kDefaultRunoffCoefficient
            ),
            fire_hazard=_enum_or(
                FireHazardClass,
                raw_json.get("fireHazard"),
                FireHazardClass.ordinaryHazard1,
            ),
            brightness=(
                Brightness.light
                if raw_json.get("brightness") == "light"
                else Brightness.dark
            ),
            locale_code="id" if raw_json.get("locale") == "id" else "en",
            price_list=_price_list_from_json(raw_json.get("priceList")),
            labour_rate_per_hour=_decode_clamped(
                raw_json.get("labourRatePerHour"),
                150000.0,
                0.0,
                sys.float_info.max,
            ),
            overhead_pct=_decode_clamped(
                raw_json.get("overheadPct"), 10.0, 0.0, 100.0
            ),
            contingency_pct=_decode_clamped(
                raw_json.get("contingencyPct"), 5.0, 0.0, 100.0
            ),
            margin_pct=_decode_clamped(
                raw_json.get("marginPct"), 15.0, 0.0, 99.9
            ),
            fixture_library=_fixture_library_from_json(
                raw_json.get("fixtureLibrary")
            ),
            cooling_load_method=(
                "detailed"
                if raw_json.get("coolingLoadMethod") == "detailed"
                else "simple"
            ),
            drainage_slope=_clamp_or(
                raw_json.get("drainageSlope"), 0.001, 0.1, 0.01
            ),
            mains_head_m=_clamp_or(
                raw_json.get("mainsHead_m"), 0.0, 100.0, kDefaultMainsHeadM
            ),
            population=population,
            demand_use=demand_use,
            ground_storage_days=_clamp_or(
                raw_json.get("ground_storage_days"),
                0.1,
                30.0,
                kGroundStorageDaysDefault,
            ),
            roof_storage_fraction=_clamp_or(
                raw_json.get("roof_storage_frac"),
                0.05,
                5.0,
                kRoofStorageFractionDefault,
            ),
            demand_per_person_l=demand_lpd,
            hot_water_flow_temp_c=_clamp_or(
                raw_json.get("hotWaterFlowTempC"), 40.0, 90.0, 60.0
            ),
            hot_water_delta_t_k=_clamp_or(
                raw_json.get("hotWaterDeltaTK"), 1.0, 20.0, 5.0
            ),
            anthropic_api_key=(
                raw_json["anthropicApiKey"]
                if isinstance(raw_json.get("anthropicApiKey"), str)
                else ""
            ),
            ai_model=ai_model,
            ai_provider=ai_provider,
            document_number=(
                raw_json["documentNumber"]
                if isinstance(raw_json.get("documentNumber"), str)
                else None
            ),
            revision_tag=(
                raw_json["revisionTag"]
                if isinstance(raw_json.get("revisionTag"), str)
                else None
            ),
            client_name=(
                raw_json["clientName"]
                if isinstance(raw_json.get("clientName"), str)
                else None
            ),
            prepared_by=(
                raw_json["preparedBy"]
                if isinstance(raw_json.get("preparedBy"), str)
                else None
            ),
            checked_by=(
                raw_json["checkedBy"]
                if isinstance(raw_json.get("checkedBy"), str)
                else None
            ),
            approved_by=(
                raw_json["approvedBy"]
                if isinstance(raw_json.get("approvedBy"), str)
                else None
            ),
            owner_name=(
                raw_json["ownerName"]
                if isinstance(raw_json.get("ownerName"), str)
                else None
            ),
            consultant_name=(
                raw_json["consultantName"]
                if isinstance(raw_json.get("consultantName"), str)
                else None
            ),
            project_address=(
                raw_json["projectAddress"]
                if isinstance(raw_json.get("projectAddress"), str)
                else None
            ),
            issue_status=(
                raw_json["issueStatus"]
                if isinstance(raw_json.get("issueStatus"), str)
                else None
            ),
            drawing_language=DrawingLanguage.parse(
                raw_json.get("drawingLanguage")
            ),
            general_notes=general_notes,
            hide_default_general_notes=(
                raw_json.get("hideDefaultGeneralNotes") is True
            ),
            typical_detail_modes=typical_detail_modes_from_json(
                raw_json.get("typicalDetailModes")
            ),
            typical_detail_values=typical_detail_values_from_json(
                raw_json.get("typicalDetailValues")
            ),
            revisions=_revisions_from_json(raw_json.get("revisions")),
            saved_assemblies=_saved_assemblies_from_json(
                raw_json.get("savedAssemblies")
            ),
            acknowledged_issues=_acknowledged_issues_from_json(raw_json),
            equipment_model_specs=_equipment_model_specs_from_json(
                raw_json.get("equipmentModelSpecs")
            ),
            standards_profile=(
                raw_json.get("standardsProfile")
                if raw_json.get("standardsProfile") in ("sni_puil", "us_ipc_nec")
                else (
                    raw_json.get("standards_profile")
                    if raw_json.get("standards_profile") in ("sni_puil", "us_ipc_nec")
                    else "sni_puil"
                )
            ),
        )

    fromJson = from_json


def _acknowledged_issues_from_json(raw_json: Mapping[Any, Any]) -> list[IssueAck]:
    rich = raw_json.get("acknowledgedIssues")
    raw = rich if isinstance(rich, list) else raw_json.get("acknowledgedIssueKeys")
    if not isinstance(raw, list):
        return []
    out: list[IssueAck] = []
    for e in raw:
        ack = IssueAck.from_json(e)
        if ack is not None:
            out.append(ack)
    return out


def _fixture_library_from_json(raw: Any) -> list[CustomFixture]:
    if not isinstance(raw, list):
        return []
    out: list[CustomFixture] = []
    for e in raw:
        f = CustomFixture.from_json(e)
        if f is not None:
            out.append(f)
    return out


def _revisions_from_json(raw: Any) -> list[Revision]:
    if not isinstance(raw, list):
        return []
    out: list[Revision] = []
    for e in raw:
        if (
            isinstance(e, Mapping)
            and isinstance(e.get("date"), str)
            and isinstance(e.get("description"), str)
        ):
            out.append(
                Revision(
                    e["date"],
                    e["description"],
                    rev=e["rev"] if isinstance(e.get("rev"), str) else "",
                )
            )
    return out


def _saved_assemblies_from_json(raw: Any) -> list[SavedAssembly]:
    if not isinstance(raw, list):
        return []
    out: list[SavedAssembly] = []
    for e in raw:
        try:
            a = SavedAssembly.from_json(e)
            if a is not None:
                out.append(a)
        except Exception:
            pass
    return out


def _price_list_from_json(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        if isinstance(k, str) and _is_num(v) and v > 0:
            out[k] = float(v)
    return out


def _equipment_model_specs_from_json(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        if isinstance(k, str) and isinstance(v, str) and v.strip():
            out[k] = v
    return out


# ── ElectricalProject container (lossless JSON + Wave 2 bridge) ────────────


class ElectricalProjectContainer:
    """Light typed container holding electrical project JSON losslessly.

    Forwards cleanly to `mep_engine.electrical.ElectricalProject` once Wave 2 lands
    while preserving 100% lossless `.mechx` JSON round-trip and dict-like reads.
    """

    def __init__(self, data: Mapping[str, Any]) -> None:
        self._raw: dict[str, Any] = copy.deepcopy(dict(data))

    @property
    def raw(self) -> dict[str, Any]:
        return self._raw

    @property
    def panels(self) -> list[Any]:
        p = self._raw.get("panels")
        return list(p) if isinstance(p, list) else []

    @property
    def earthing(self) -> Any:
        return self._raw.get("earthing")

    def to_typed(self) -> Any:
        """Convert to `mep_engine.electrical.ElectricalProject` when available."""
        from .. import electrical as _elec

        cls = getattr(_elec, "ElectricalProject", None)
        if cls is None:
            from ..electrical import model as _emodel  # type: ignore[attr-defined]

            cls = getattr(_emodel, "ElectricalProject")
        fn = getattr(cls, "from_json", None) or getattr(cls, "fromJson")
        return fn(copy.deepcopy(self._raw))

    toTyped = to_typed

    def to_json(self) -> dict[str, Any]:
        return copy.deepcopy(self._raw)

    toJson = to_json

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> ElectricalProjectContainer:
        return cls(raw)

    fromJson = from_json

    def __getitem__(self, key: str) -> Any:
        return self._raw[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._raw.get(key, default)

    def __contains__(self, key: object) -> bool:
        return key in self._raw

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ElectricalProjectContainer):
            return self._raw == other._raw
        if isinstance(other, Mapping):
            return self._raw == dict(other)
        return NotImplemented

    def __repr__(self) -> str:
        return f"ElectricalProjectContainer(panels={len(self.panels)})"


def _serialize_electrical(electrical: Any) -> dict[str, Any]:
    if isinstance(electrical, ElectricalProjectContainer):
        return electrical.to_json()
    if hasattr(electrical, "to_json"):
        return dict(electrical.to_json())
    if hasattr(electrical, "toJson"):
        return dict(electrical.toJson())
    if isinstance(electrical, Mapping):
        return copy.deepcopy(dict(electrical))
    raise TypeError(f"Unsupported electrical project payload: {type(electrical)!r}")


def _deserialize_electrical(raw: Any) -> Any:
    if not isinstance(raw, Mapping):
        return None
    try:
        from .. import electrical as _elec

        cls = getattr(_elec, "ElectricalProject", None)
        if cls is not None:
            fn = getattr(cls, "from_json", None) or getattr(cls, "fromJson", None)
            if fn is not None:
                return fn(raw)
    except Exception:
        pass
    return ElectricalProjectContainer.from_json(raw)


# ── ProjectDocument ────────────────────────────────────────────────────────


@dataclass(frozen=True, init=False)
class ProjectDocument:
    """Versioned iSystem `.mechx` project document."""

    current_version = 2
    currentVersion = 2

    version: int
    project_name: str
    floors: list[Floor]
    ground_index: int
    mounting: MountingHeights
    calibrations: dict[str, ScaleCalibration]
    stale_calibrations: set[str]
    sheets: list[Sheet]
    network: Network
    viewports: dict[str, ViewportTransform]
    sheet_floors: dict[str, int]
    settings: DesignSettings
    measurements: list[Measurement]
    tanks: list[TankArea]
    rooms: list[RoomArea]
    reference_lines: list[ReferenceLine]
    grid_lines: list[GridLine]
    electrical: Any | None
    assets: dict[str, str]
    network_next_seq: int | None
    network_tag_seq: dict[str, int]
    room_next_seq: int | None

    def __init__(
        self,
        *,
        version: int = 2,
        project_name: str | None = None,
        projectName: str | None = None,
        floors: Sequence[Floor],
        ground_index: int | None = None,
        groundIndex: int | None = None,
        mounting: MountingHeights | None = None,
        calibrations: Mapping[str, ScaleCalibration],
        stale_calibrations: Iterable[str] | None = None,
        staleCalibrations: Iterable[str] | None = None,
        sheets: Sequence[Sheet],
        network: Network,
        viewports: Mapping[str, ViewportTransform] | None = None,
        sheet_floors: Mapping[str, int] | None = None,
        sheetFloors: Mapping[str, int] | None = None,
        settings: DesignSettings | None = None,
        electrical: Any | None = None,
        measurements: Sequence[Measurement] = (),
        tanks: Sequence[TankArea] = (),
        rooms: Sequence[RoomArea] = (),
        reference_lines: Sequence[ReferenceLine] | None = None,
        referenceLines: Sequence[ReferenceLine] | None = None,
        grid_lines: Sequence[GridLine] | None = None,
        gridLines: Sequence[GridLine] | None = None,
        assets: Mapping[str, str] | None = None,
        network_next_seq: int | None = None,
        networkNextSeq: int | None = None,
        network_tag_seq: Mapping[str, int] | None = None,
        networkTagSeq: Mapping[str, int] | None = None,
        room_next_seq: int | None = None,
        roomNextSeq: int | None = None,
    ) -> None:
        pn = project_name if project_name is not None else projectName
        if pn is None:
            raise TypeError("ProjectDocument requires project_name/projectName")
        gi = (
            ground_index
            if ground_index is not None
            else (groundIndex if groundIndex is not None else 0)
        )
        sc = (
            stale_calibrations
            if stale_calibrations is not None
            else staleCalibrations
        )
        sf = sheet_floors if sheet_floors is not None else sheetFloors
        rl = reference_lines if reference_lines is not None else referenceLines
        gl = grid_lines if grid_lines is not None else gridLines
        nns = network_next_seq if network_next_seq is not None else networkNextSeq
        nts = network_tag_seq if network_tag_seq is not None else networkTagSeq
        rns = room_next_seq if room_next_seq is not None else roomNextSeq

        object.__setattr__(self, "version", int(version))
        object.__setattr__(self, "project_name", pn)
        object.__setattr__(self, "floors", list(floors))
        object.__setattr__(self, "ground_index", int(gi))
        object.__setattr__(
            self,
            "mounting",
            mounting if mounting is not None else MountingHeights(),
        )
        object.__setattr__(self, "calibrations", dict(calibrations))
        object.__setattr__(
            self, "stale_calibrations", set(sc) if sc is not None else set()
        )
        object.__setattr__(self, "sheets", list(sheets))
        object.__setattr__(self, "network", network)
        object.__setattr__(
            self, "viewports", dict(viewports) if viewports is not None else {}
        )
        object.__setattr__(
            self, "sheet_floors", dict(sf) if sf is not None else {}
        )
        object.__setattr__(
            self,
            "settings",
            settings if settings is not None else DesignSettings(),
        )
        object.__setattr__(self, "electrical", electrical)
        object.__setattr__(self, "measurements", list(measurements))
        object.__setattr__(self, "tanks", list(tanks))
        object.__setattr__(self, "rooms", list(rooms))
        object.__setattr__(
            self, "reference_lines", list(rl) if rl is not None else []
        )
        object.__setattr__(
            self, "grid_lines", list(gl) if gl is not None else []
        )
        object.__setattr__(
            self, "assets", dict(assets) if assets is not None else {}
        )
        object.__setattr__(self, "network_next_seq", nns)
        object.__setattr__(
            self, "network_tag_seq", dict(nts) if nts is not None else {}
        )
        object.__setattr__(self, "room_next_seq", rns)

    @property
    def projectName(self) -> str:
        return self.project_name

    @property
    def groundIndex(self) -> int:
        return self.ground_index

    @property
    def staleCalibrations(self) -> set[str]:
        return self.stale_calibrations

    @property
    def sheetFloors(self) -> dict[str, int]:
        return self.sheet_floors

    @property
    def referenceLines(self) -> list[ReferenceLine]:
        return self.reference_lines

    @property
    def gridLines(self) -> list[GridLine]:
        return self.grid_lines

    @property
    def networkNextSeq(self) -> int | None:
        return self.network_next_seq

    @property
    def networkTagSeq(self) -> dict[str, int]:
        return self.network_tag_seq

    @property
    def roomNextSeq(self) -> int | None:
        return self.room_next_seq

    @property
    def building(self) -> BuildingLevels:
        return BuildingLevels(self.floors, ground_index=self.ground_index)

    @property
    def building_levels(self) -> BuildingLevels:
        return self.building

    @property
    def buildingLevels(self) -> BuildingLevels:
        return self.building

    def with_sheets(
        self,
        sheets: Sequence[Sheet],
        *,
        assets: Mapping[str, str] | None = None,
    ) -> ProjectDocument:
        return ProjectDocument(
            version=self.version,
            project_name=self.project_name,
            floors=self.floors,
            ground_index=self.ground_index,
            mounting=self.mounting,
            calibrations=self.calibrations,
            stale_calibrations=self.stale_calibrations,
            sheets=sheets,
            network=self.network,
            viewports=self.viewports,
            sheet_floors=self.sheet_floors,
            settings=self.settings,
            electrical=self.electrical,
            measurements=self.measurements,
            tanks=self.tanks,
            rooms=self.rooms,
            reference_lines=self.reference_lines,
            grid_lines=self.grid_lines,
            assets=assets if assets is not None else self.assets,
            network_next_seq=self.network_next_seq,
            network_tag_seq=self.network_tag_seq,
            room_next_seq=self.room_next_seq,
        )

    withSheets = with_sheets

    def to_json(self) -> dict[str, Any]:
        default_mounting = MountingHeights()
        project_block: dict[str, Any] = {
            "name": self.project_name,
            "floors": [
                {"name": f.name, "height_m": f.height.meters}
                for f in self.floors
            ],
        }
        if self.ground_index != 0:
            project_block["ground_index"] = self.ground_index
        if self.mounting.ceiling_drop.meters != default_mounting.ceiling_drop.meters:
            project_block["ceilingDropM"] = self.mounting.ceiling_drop.meters
        if self.mounting.fixture_height.meters != default_mounting.fixture_height.meters:
            project_block["fixtureHeightM"] = self.mounting.fixture_height.meters
        project_block["calibrations"] = {
            k: v.meters_per_pixel for k, v in self.calibrations.items()
        }
        if self.stale_calibrations:
            project_block["staleCalibrations"] = sorted(self.stale_calibrations)

        sheets_list: list[dict[str, Any]] = []
        for s in self.sheets:
            s_dict: dict[str, Any] = {
                "id": s.id,
                "name": s.name,
                "pdfPath": s.pdf_path,
            }
            if s.dxf_path is not None:
                s_dict["dxfPath"] = s.dxf_path
            if s.dwg_path is not None:
                s_dict["dwgPath"] = s.dwg_path
            s_dict["pageIndex"] = s.page_index
            s_dict["w"] = s.size_px.width
            s_dict["h"] = s.size_px.height
            if s.dxf_frame is not None:
                s_dict["dxfFrame"] = [
                    s.dxf_frame.min_x,
                    s.dxf_frame.min_y,
                    s.dxf_frame.max_x,
                    s.dxf_frame.max_y,
                ]
            if s.dxf_live_frame_ack is not None:
                s_dict["dxfLiveFrameAck"] = [
                    s.dxf_live_frame_ack.min_x,
                    s.dxf_live_frame_ack.min_y,
                    s.dxf_live_frame_ack.max_x,
                    s.dxf_live_frame_ack.max_y,
                ]
            if s.dxf_ins_units is not None:
                s_dict["dxfInsUnits"] = s.dxf_ins_units
            sheets_list.append(s_dict)

        out: dict[str, Any] = {
            "version": self.version,
            "project": project_block,
            "sheets": sheets_list,
            "viewports": {
                k: {
                    "scale": v.scale,
                    "dx": v.offset.dx,
                    "dy": v.offset.dy,
                }
                for k, v in self.viewports.items()
            },
            "sheetFloors": dict(self.sheet_floors),
            "settings": self.settings.to_json(),
            "measurements": [m.to_json() for m in self.measurements],
            "tanks": [t.to_json() for t in self.tanks],
            "rooms": [r.to_json() for r in self.rooms],
        }
        if self.room_next_seq is not None:
            out["roomNextSeq"] = self.room_next_seq
        out["referenceLines"] = [r.to_json() for r in self.reference_lines]
        if self.grid_lines:
            out["gridLines"] = [grid_line_to_json(g) for g in self.grid_lines]
        if self.electrical is not None:
            out["electrical"] = _serialize_electrical(self.electrical)
        if self.assets:
            out["assets"] = dict(self.assets)

        net_block: dict[str, Any] = {
            "nodes": [net_node_to_json(n) for n in self.network.nodes],
            "edges": [net_edge_to_json(e) for e in self.network.edges],
        }
        if self.network_next_seq is not None:
            net_block["nextSeq"] = self.network_next_seq
        if self.network_tag_seq:
            net_block["tagSeq"] = dict(self.network_tag_seq)
        out["network"] = net_block
        return out

    toJson = to_json

    def encode(self) -> str:
        return json.dumps(self.to_json(), indent=2, ensure_ascii=False)

    @classmethod
    def from_json(cls, raw_json: Mapping[str, Any]) -> ProjectDocument:
        v_raw = raw_json.get("version")
        version = int(v_raw) if _is_num(v_raw) else cls.current_version
        if version > cls.current_version:
            raise ProjectDocumentException(
                f"This project was saved by a newer MechX (file format v{version}; "
                f"this build reads up to v{cls.current_version}). Please update MechX."
            )
        project = raw_json.get("project")
        if not isinstance(project, Mapping):
            raise ProjectDocumentException(
                'Not an iSystem project file (missing "project" section).'
            )

        def floor_height(raw_h: Any) -> float:
            v = _to_float_or_none(raw_h)
            if v is None or not math.isfinite(v) or v <= 0.0:
                return 3.5
            return max(0.5, min(20.0, v))

        raw_floors = project.get("floors")
        if not isinstance(raw_floors, list):
            raise ProjectDocumentException("Missing or invalid 'project.floors' list.")
        floors: list[Floor] = []
        for f in raw_floors:
            if not isinstance(f, Mapping) or not isinstance(f.get("name"), str):
                raise ProjectDocumentException("Invalid floor entry in 'project.floors'.")
            floors.append(Floor(f["name"], Length(floor_height(f.get("height_m")))))

        gi_raw = _to_int_or_none(project.get("ground_index"))
        ground_index = (
            0
            if not floors
            else max(0, min(gi_raw if gi_raw is not None else 0, len(floors) - 1))
        )

        default_mounting = MountingHeights()

        def mount_m(raw_m: Any, fallback: float, max_val: float) -> float:
            v = _to_float_or_none(raw_m)
            if v is None or not math.isfinite(v) or v < 0.0 or v > max_val:
                return fallback
            return v

        mounting = MountingHeights(
            ceiling_drop=Length(
                mount_m(
                    project.get("ceilingDropM"),
                    default_mounting.ceiling_drop.meters,
                    1.5,
                )
            ),
            fixture_height=Length(
                mount_m(
                    project.get("fixtureHeightM"),
                    default_mounting.fixture_height.meters,
                    2.5,
                )
            ),
        )

        raw_cals = project.get("calibrations")
        if not isinstance(raw_cals, Mapping):
            raise ProjectDocumentException("Missing or invalid 'project.calibrations'.")
        calibrations: dict[str, ScaleCalibration] = {}
        for skey, sval in raw_cals.items():
            pos = _decode_positive(sval)
            if isinstance(skey, str) and pos is not None:
                calibrations[skey] = ScaleCalibration(pos)

        raw_stale = project.get("staleCalibrations")
        stale_calibrations: set[str] = {
            sid
            for sid in (raw_stale if isinstance(raw_stale, list) else ())
            if isinstance(sid, str) and sid in calibrations
        }

        raw_sheets = raw_json.get("sheets")
        if not isinstance(raw_sheets, list):
            raise ProjectDocumentException("Missing or invalid 'sheets' list.")
        sheets: list[Sheet] = []
        for s in raw_sheets:
            if not isinstance(s, Mapping):
                raise ProjectDocumentException("Invalid sheet entry.")
            if (
                not isinstance(s.get("id"), str)
                or not isinstance(s.get("name"), str)
                or not _is_num(s.get("pageIndex"))
                or not _is_num(s.get("w"))
                or not _is_num(s.get("h"))
            ):
                raise ProjectDocumentException("Sheet missing required fields.")
            ins_u = s.get("dxfInsUnits")
            sheets.append(
                Sheet(
                    id=s["id"],
                    name=s["name"],
                    pdf_path=s["pdfPath"] if isinstance(s.get("pdfPath"), str) else None,
                    dxf_path=s["dxfPath"] if isinstance(s.get("dxfPath"), str) else None,
                    dwg_path=s["dwgPath"] if isinstance(s.get("dwgPath"), str) else None,
                    page_index=int(s["pageIndex"]),
                    size_px=Size2D(float(s["w"]), float(s["h"])),
                    dxf_frame=_dxf_frame_from_json(s.get("dxfFrame")),
                    dxf_live_frame_ack=_dxf_frame_from_json(
                        s.get("dxfLiveFrameAck")
                    ),
                    dxf_ins_units=int(ins_u) if _is_num(ins_u) else None,
                )
            )

        raw_net = raw_json.get("network")
        if not isinstance(raw_net, Mapping):
            raise ProjectDocumentException("Missing or invalid 'network' section.")
        raw_nodes = raw_net.get("nodes")
        raw_edges = raw_net.get("edges")
        if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
            raise ProjectDocumentException("Missing 'network.nodes' or 'network.edges'.")
        nodes = [net_node_from_json(n) for n in raw_nodes]
        edges = [net_edge_from_json(e) for e in raw_edges]

        viewports: dict[str, ViewportTransform] = {}
        raw_viewports = raw_json.get("viewports")
        if isinstance(raw_viewports, Mapping):
            for vkey, vval in raw_viewports.items():
                if (
                    isinstance(vkey, str)
                    and isinstance(vval, Mapping)
                    and _is_num(vval.get("scale"))
                ):
                    sc = float(vval["scale"])
                    dx = _to_float_or_none(vval.get("dx"))
                    dy = _to_float_or_none(vval.get("dy"))
                    dx_v = dx if dx is not None else 0.0
                    dy_v = dy if dy is not None else 0.0
                    if (
                        math.isfinite(sc)
                        and ViewportTransform.min_scale <= sc <= ViewportTransform.max_scale
                        and math.isfinite(dx_v)
                        and math.isfinite(dy_v)
                    ):
                        viewports[vkey] = ViewportTransform(
                            scale=sc,
                            offset=Point2D(dx_v, dy_v),
                        )

        sheet_floors: dict[str, int] = {}
        raw_sf = raw_json.get("sheetFloors")
        if isinstance(raw_sf, Mapping):
            for skey, sval in raw_sf.items():
                if isinstance(skey, str) and _is_num(sval):
                    sheet_floors[skey] = int(sval)

        raw_settings = raw_json.get("settings")
        settings = (
            DesignSettings.from_json(raw_settings)
            if isinstance(raw_settings, Mapping)
            else DesignSettings()
        )

        electrical = _deserialize_electrical(raw_json.get("electrical"))

        raw_meas = raw_json.get("measurements")
        measurements = [
            m
            for item in (raw_meas if isinstance(raw_meas, list) else ())
            if (m := Measurement.from_json(item)) is not None
        ]

        raw_tanks = raw_json.get("tanks")
        tanks = [
            t
            for item in (raw_tanks if isinstance(raw_tanks, list) else ())
            if (t := TankArea.from_json(item)) is not None
        ]

        raw_rooms = raw_json.get("rooms")
        rooms = [
            r
            for item in (raw_rooms if isinstance(raw_rooms, list) else ())
            if (r := RoomArea.from_json(item)) is not None
        ]

        raw_refs = raw_json.get("referenceLines")
        reference_lines = [
            r
            for item in (raw_refs if isinstance(raw_refs, list) else ())
            if (r := ReferenceLine.from_json(item)) is not None
        ]

        grid_lines: list[GridLine] = []
        grid_ids: set[str] = set()
        raw_grid = raw_json.get("gridLines")
        if isinstance(raw_grid, list):
            for g in raw_grid:
                line = grid_line_from_json(g)
                if line is not None and line.id not in grid_ids:
                    grid_ids.add(line.id)
                    grid_lines.append(line)

        raw_assets = raw_json.get("assets")
        assets: dict[str, str] = (
            {
                k: v
                for k, v in raw_assets.items()
                if isinstance(k, str) and isinstance(v, str)
            }
            if isinstance(raw_assets, Mapping)
            else {}
        )

        raw_tag_seq = raw_net.get("tagSeq")
        network_tag_seq: dict[str, int] = (
            {
                k: int(v)
                for k, v in raw_tag_seq.items()
                if isinstance(k, str) and _is_num(v) and math.isfinite(float(v)) and v >= 1
            }
            if isinstance(raw_tag_seq, Mapping)
            else {}
        )

        pname = project.get("name")
        return ProjectDocument(
            version=version,
            project_name=pname if isinstance(pname, str) else "Untitled project",
            floors=floors,
            ground_index=ground_index,
            mounting=mounting,
            calibrations=calibrations,
            stale_calibrations=stale_calibrations,
            sheets=sheets,
            network=Network(nodes=nodes, edges=edges),
            viewports=viewports,
            sheet_floors=sheet_floors,
            settings=settings,
            electrical=electrical,
            measurements=measurements,
            tanks=tanks,
            rooms=rooms,
            reference_lines=reference_lines,
            grid_lines=grid_lines,
            assets=assets,
            network_next_seq=_seq_or_null(raw_net.get("nextSeq")),
            network_tag_seq=network_tag_seq,
            room_next_seq=_seq_or_null(raw_json.get("roomNextSeq")),
        )

    fromJson = from_json

    @classmethod
    def decode(cls, source: str | bytes) -> ProjectDocument:
        text = source.decode("utf-8") if isinstance(source, bytes) else source
        try:
            raw = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProjectDocumentException(
                f"File is not valid JSON: {exc}",
                torn_write=True,
            ) from exc
        if not isinstance(raw, Mapping):
            raise ProjectDocumentException("Not an iSystem project file.")
        try:
            return cls.from_json(raw)
        except ProjectDocumentException:
            raise
        except Exception as exc:
            raise ProjectDocumentException(
                f"Could not read project: {exc}"
            ) from exc
