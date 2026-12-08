"""Pure scalar-field module backing the pressure heatmap.

Ported from packages/mechx_engine/lib/pressure_field.dart.
Takes already-solved node values sampled at known plan coordinates and
interpolates them into a dense scalar grid via inverse-distance weighting (IDW).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from functools import reduce
import math

_COINCIDENCE_EPSILON: float = 1e-9


@dataclass(frozen=True, slots=True)
class FieldNode:
    """A solved value sampled at a plan coordinate."""
    x: float
    y: float
    value: float


@dataclass(frozen=True, init=False, slots=True)
class FieldBounds:
    """Rectangular sampling region in plan coordinates."""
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
        mx0 = minX if minX is not None else min_x
        my0 = minY if minY is not None else min_y
        mx1 = maxX if maxX is not None else max_x
        my1 = maxY if maxY is not None else max_y
        if mx0 is None or my0 is None or mx1 is None or my1 is None:
            raise TypeError("FieldBounds requires min_x, min_y, max_x, max_y")
        object.__setattr__(self, "min_x", float(mx0))
        object.__setattr__(self, "min_y", float(my0))
        object.__setattr__(self, "max_x", float(mx1))
        object.__setattr__(self, "max_y", float(my1))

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


def idw(
    nodes: Sequence[FieldNode],
    x: float,
    y: float,
    power: float = 2.0,
) -> float:
    """Inverse-distance-weighted interpolation of nodes at point (x, y)."""
    if not nodes:
        return math.nan
    weighted_sum = 0.0
    weight_total = 0.0
    for node in nodes:
        dx = node.x - x
        dy = node.y - y
        distance = math.sqrt(dx * dx + dy * dy)
        if distance < _COINCIDENCE_EPSILON:
            return float(node.value)
        weight = 1.0 / math.pow(distance, power)
        weighted_sum += weight * node.value
        weight_total += weight
    return weighted_sum / weight_total


def _dart_min(a: float, b: float) -> float:
    if math.isnan(a) or math.isnan(b):
        return math.nan
    return a if a < b else b


def _dart_max(a: float, b: float) -> float:
    if math.isnan(a) or math.isnan(b):
        return math.nan
    return a if a > b else b


@dataclass(frozen=True, init=False, slots=True)
class ScalarField:
    """A dense, row-major grid of interpolated scalar values."""
    cols: int
    rows: int
    cell_size: float
    origin_x: float
    origin_y: float
    values: list[float]

    def __init__(
        self,
        cols: int,
        rows: int,
        cell_size: float | None = None,
        origin_x: float | None = None,
        origin_y: float | None = None,
        values: Sequence[float] | None = None,
        *,
        cellSize: float | None = None,
        originX: float | None = None,
        originY: float | None = None,
    ) -> None:
        cs = cellSize if cellSize is not None else cell_size
        ox = originX if originX is not None else origin_x
        oy = originY if originY is not None else origin_y
        if cs is None or ox is None or oy is None or values is None:
            raise TypeError("ScalarField requires cols, rows, cell_size, origin_x, origin_y, and values")
        object.__setattr__(self, "cols", int(cols))
        object.__setattr__(self, "rows", int(rows))
        object.__setattr__(self, "cell_size", float(cs))
        object.__setattr__(self, "origin_x", float(ox))
        object.__setattr__(self, "origin_y", float(oy))
        object.__setattr__(self, "values", [float(v) for v in values])

    @property
    def cellSize(self) -> float:
        return self.cell_size

    @property
    def originX(self) -> float:
        return self.origin_x

    @property
    def originY(self) -> float:
        return self.origin_y

    def value_at(self, col: int, row: int) -> float:
        return self.values[row * self.cols + col]

    valueAt = value_at

    def center_x(self, col: int) -> float:
        return self.origin_x + (col + 0.5) * self.cell_size

    centerX = center_x

    def center_y(self, row: int) -> float:
        return self.origin_y + (row + 0.5) * self.cell_size

    centerY = center_y

    @property
    def min(self) -> float:
        return reduce(_dart_min, self.values)

    @property
    def max(self) -> float:
        return reduce(_dart_max, self.values)


def sample_field(
    nodes: Sequence[FieldNode],
    bounds: FieldBounds,
    resolution: float,
    power: float = 2.0,
) -> ScalarField:
    """Sample nodes onto a regular grid covering bounds with square cells of edge resolution."""
    assert resolution > 0, "resolution must be positive"
    cols = max(1, math.ceil(bounds.width / resolution))
    rows = max(1, math.ceil(bounds.height / resolution))
    values = [0.0] * (cols * rows)
    for row in range(rows):
        for col in range(cols):
            x = bounds.min_x + (col + 0.5) * resolution
            y = bounds.min_y + (row + 0.5) * resolution
            values[row * cols + col] = idw(nodes, x, y, power=power)
    return ScalarField(
        cols=cols,
        rows=rows,
        cell_size=resolution,
        origin_x=bounds.min_x,
        origin_y=bounds.min_y,
        values=values,
    )


sampleField = sample_field


def normalize(value: float, min: float, max: float) -> float:  # noqa: A002
    """Map raw value to [0, 1] given range [min, max], clamped at ends."""
    if abs(max - min) < _COINCIDENCE_EPSILON:
        return 0.5
    t = (value - min) / (max - min)
    if t < 0.0:
        return 0.0
    if t > 1.0:
        return 1.0
    return t


def normalize_field(field: ScalarField) -> list[float]:
    """Normalize an entire field against its own min/max."""
    mn = field.min
    mx = field.max
    return [normalize(v, mn, mx) for v in field.values]


normalizeField = normalize_field
