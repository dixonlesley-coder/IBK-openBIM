"""Structural grid model: label rules, range rules, normaliser, and sheet transfer.

Ported from packages/mechx_engine/lib/geometry/structural_grid.dart.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from enum import Enum
from functools import cmp_to_key
import math


class GridFamily(str, Enum):
    """Which way a gridline runs."""
    column = "column"
    row = "row"

    @property
    def index(self) -> int:  # type: ignore[override]
        return list(type(self)).index(self)


@dataclass(frozen=True, init=False, slots=True)
class GridLine:
    """One labelled gridline of one sheet."""
    id: str
    sheet_id: str
    family: GridFamily
    position: float
    label: str

    def __init__(
        self,
        id: str,  # noqa: A002
        sheet_id: str | None = None,
        family: GridFamily | None = None,
        position: float | None = None,
        label: str | None = None,
        *,
        sheetId: str | None = None,
    ) -> None:
        sid = sheetId if sheetId is not None else sheet_id
        if sid is None or family is None or position is None or label is None:
            raise TypeError("GridLine requires id, sheet_id, family, position, and label")
        object.__setattr__(self, "id", id)
        object.__setattr__(self, "sheet_id", sid)
        object.__setattr__(self, "family", GridFamily(family))
        object.__setattr__(self, "position", float(position))
        object.__setattr__(self, "label", label)

    @property
    def sheetId(self) -> str:
        return self.sheet_id

    def copy_with(
        self,
        id: str | None = None,  # noqa: A002
        sheet_id: str | None = None,
        family: GridFamily | None = None,
        position: float | None = None,
        label: str | None = None,
        *,
        sheetId: str | None = None,
    ) -> GridLine:
        sid = sheetId if sheetId is not None else sheet_id
        return GridLine(
            id=id if id is not None else self.id,
            sheet_id=sid if sid is not None else self.sheet_id,
            family=family if family is not None else self.family,
            position=position if position is not None else self.position,
            label=label if label is not None else self.label,
        )

    copyWith = copy_with


K_GRID_LABEL_MAX_LENGTH: int = 3
k_grid_label_max_length: int = K_GRID_LABEL_MAX_LENGTH
kGridLabelMaxLength: int = K_GRID_LABEL_MAX_LENGTH

K_GRID_MIN_SEPARATION_PX: float = 1.0
k_grid_min_separation_px: float = K_GRID_MIN_SEPARATION_PX
kGridMinSeparationPx: float = K_GRID_MIN_SEPARATION_PX

K_GRID_OUTSIDE_SHEET_FRACTION: float = 0.10
k_grid_outside_sheet_fraction: float = K_GRID_OUTSIDE_SHEET_FRACTION
kGridOutsideSheetFraction: float = K_GRID_OUTSIDE_SHEET_FRACTION


def _is_digit(c: int) -> bool:
    return 0x30 <= c <= 0x39


def _is_upper(c: int) -> bool:
    return 0x41 <= c <= 0x5A


def _is_lower(c: int) -> bool:
    return 0x61 <= c <= 0x7A


def is_valid_grid_label(s: str) -> bool:
    """True when s, trimmed, is 1..3 characters of ASCII [A-Za-z0-9]."""
    t = s.strip()
    if not t or len(t) > K_GRID_LABEL_MAX_LENGTH:
        return False
    for ch in t:
        c = ord(ch)
        if not (_is_digit(c) or _is_upper(c) or _is_lower(c)):
            return False
    return True


isValidGridLabel = is_valid_grid_label


def canonical_grid_label(s: str) -> str | None:
    """The stored form of a label: trimmed and upper-case, or None when invalid."""
    return s.strip().upper() if is_valid_grid_label(s) else None


canonicalGridLabel = canonical_grid_label


def _all_digits(s: str) -> bool:
    return bool(s) and all(_is_digit(ord(ch)) for ch in s)


def _all_upper(s: str) -> bool:
    return bool(s) and all(_is_upper(ord(ch)) for ch in s)


def _cmp_int(a: int, b: int) -> int:
    return -1 if a < b else (1 if a > b else 0)


def _cmp_str(a: str, b: str) -> int:
    return -1 if a < b else (1 if a > b else 0)


def compare_grid_labels(a: str, b: str) -> int:
    """Total order on labels: all-digit labels first (numeric, then shorter, then ASCII),
    then non-digit labels (shorter first, then ASCII).
    """
    da = _all_digits(a)
    db = _all_digits(b)
    if da != db:
        return -1 if da else 1
    if da:
        n = _cmp_int(int(a), int(b))
        if n != 0:
            return n
    length_cmp = _cmp_int(len(a), len(b))
    if length_cmp != 0:
        return length_cmp
    return _cmp_str(a, b)


compareGridLabels = compare_grid_labels


def first_grid_label(f: GridFamily) -> str:
    """The first label of a family: columns 'A', rows '1'."""
    return "A" if f == GridFamily.column else "1"


firstGridLabel = first_grid_label


def grid_label_successor(label: str) -> str | None:
    """Next label ('7'->'8', '07'->'08', 'Z'->'AA', 'A1'->'A2') or None on overflow/invalid."""
    s = canonical_grid_label(label)
    if s is None:
        return None

    def bump_digits(d: str) -> str:
        nxt = str(int(d) + 1)
        return nxt if len(nxt) >= len(d) else nxt.zfill(len(d))

    if _all_digits(s):
        out = bump_digits(s)
    elif _all_upper(s):
        cu = [ord(ch) for ch in s]
        i = len(cu) - 1
        while i >= 0 and cu[i] == 0x5A:
            cu[i] = 0x41
            i -= 1
        if i >= 0:
            cu[i] += 1
            out = "".join(chr(c) for c in cu)
        else:
            out = "A" + "".join(chr(c) for c in cu)
    else:
        split = 0
        while split < len(s) and _is_upper(ord(s[split])):
            split += 1
        head = s[:split]
        tail = s[split:]
        if not head or not _all_digits(tail):
            return None
        out = f"{head}{bump_digits(tail)}"
    return None if len(out) > K_GRID_LABEL_MAX_LENGTH else out


gridLabelSuccessor = grid_label_successor


def canonical_grid_labels(f: GridFamily) -> Iterator[str]:
    """The family's canonical label sequence: columns A..ZZZ, rows 1..999."""
    s: str | None = first_grid_label(f)
    while s is not None:
        yield s
        s = grid_label_successor(s)


canonicalGridLabels = canonical_grid_labels


def next_grid_label(existing: Iterable[str], f: GridFamily) -> str | None:
    """The label a new line of family f takes beside existing labels."""
    used: set[str] = set()
    for e in existing:
        canon = canonical_grid_label(e)
        if canon is not None:
            used.add(canon)
    if not used:
        return first_grid_label(f)
    it = iter(used)
    max_label = next(it)
    for u in it:
        if compare_grid_labels(u, max_label) > 0:
            max_label = u
    nxt = grid_label_successor(max_label)
    while nxt is not None and nxt in used:
        nxt = grid_label_successor(nxt)
    if nxt is not None:
        return nxt
    for c in canonical_grid_labels(f):
        if c not in used:
            return c
    return None


nextGridLabel = next_grid_label


def grid_position_allowed(
    position: float,
    sheet_extent: float | None = None,
    *,
    sheetExtent: float | None = None,
) -> bool:
    """True when an axis may sit at position on a sheet sheet_extent px across."""
    ext = sheetExtent if sheetExtent is not None else sheet_extent
    if not math.isfinite(position):
        return False
    if ext is None or not math.isfinite(ext) or ext <= 0:
        return True
    f = K_GRID_OUTSIDE_SHEET_FRACTION * ext
    return -f <= position <= ext + f


gridPositionAllowed = grid_position_allowed


def grid_offset_px(
    offset_mm: float,
    meters_per_pixel: float | None,
) -> float | None:
    """Real offset of offset_mm millimetres in sheet px, or None when uncalibrated."""
    if (
        meters_per_pixel is None
        or not math.isfinite(meters_per_pixel)
        or meters_per_pixel <= 0
        or not math.isfinite(offset_mm)
    ):
        return None
    return offset_mm / 1000.0 / meters_per_pixel


gridOffsetPx = grid_offset_px


@dataclass(frozen=True, init=False, slots=True)
class NormalizedGrid:
    """One sheet's canonical grid: columns and rows sorted by position."""
    columns: list[GridLine]
    rows: list[GridLine]
    dropped_coincident: int
    dropped_label: int
    dropped_out_of_range: int

    def __init__(
        self,
        columns: Sequence[GridLine] = (),
        rows: Sequence[GridLine] = (),
        dropped_coincident: int = 0,
        dropped_label: int = 0,
        dropped_out_of_range: int = 0,
        *,
        droppedCoincident: int | None = None,
        droppedLabel: int | None = None,
        droppedOutOfRange: int | None = None,
    ) -> None:
        dc = droppedCoincident if droppedCoincident is not None else dropped_coincident
        dl = droppedLabel if droppedLabel is not None else dropped_label
        dr = droppedOutOfRange if droppedOutOfRange is not None else dropped_out_of_range
        object.__setattr__(self, "columns", list(columns))
        object.__setattr__(self, "rows", list(rows))
        object.__setattr__(self, "dropped_coincident", int(dc))
        object.__setattr__(self, "dropped_label", int(dl))
        object.__setattr__(self, "dropped_out_of_range", int(dr))

    @property
    def droppedCoincident(self) -> int:
        return self.dropped_coincident

    @property
    def droppedLabel(self) -> int:
        return self.dropped_label

    @property
    def droppedOutOfRange(self) -> int:
        return self.dropped_out_of_range

    @property
    def is_empty(self) -> bool:
        return not self.columns and not self.rows

    @property
    def isEmpty(self) -> bool:
        return self.is_empty

    @property
    def dropped(self) -> int:
        return self.dropped_coincident + self.dropped_label + self.dropped_out_of_range

    @property
    def lines(self) -> list[GridLine]:
        return [*self.columns, *self.rows]


def _cmp_grid_line(a: GridLine, b: GridLine) -> int:
    if a.position < b.position:
        return -1
    if a.position > b.position:
        return 1
    return compare_grid_labels(a.label, b.label)


_GRID_LINE_KEY = cmp_to_key(_cmp_grid_line)


def normalized_grid(
    lines: Iterable[GridLine],
    sheet_id: str,
    *,
    sheet_width_px: float | None = None,
    sheet_height_px: float | None = None,
    sheetWidthPx: float | None = None,
    sheetHeightPx: float | None = None,
) -> NormalizedGrid:
    """Compute the canonical grid of sheet_id out of lines."""
    width_px = sheetWidthPx if sheetWidthPx is not None else sheet_width_px
    height_px = sheetHeightPx if sheetHeightPx is not None else sheet_height_px
    all_lines = list(lines)

    coincident = 0
    bad_label = 0
    out_of_range = 0

    def process_family(f: GridFamily, extent: float | None) -> list[GridLine]:
        nonlocal coincident, bad_label, out_of_range
        valid: list[GridLine] = []
        for line in all_lines:
            if line.sheet_id != sheet_id or line.family != f:
                continue
            canon = canonical_grid_label(line.label)
            if canon is None:
                bad_label += 1
                continue
            if not grid_position_allowed(line.position, extent):
                out_of_range += 1
                continue
            valid.append(line if canon == line.label else line.copy_with(label=canon))

        valid.sort(key=_GRID_LINE_KEY)

        separated: list[GridLine] = []
        for line in valid:
            if separated and (line.position - separated[-1].position) < K_GRID_MIN_SEPARATION_PX:
                coincident += 1
                continue
            separated.append(line)

        seen: set[str] = set()
        out: list[GridLine] = []
        for line in separated:
            if line.label in seen:
                bad_label += 1
                continue
            seen.add(line.label)
            out.append(line)
        return out

    cols = process_family(GridFamily.column, width_px)
    rows = process_family(GridFamily.row, height_px)
    return NormalizedGrid(
        columns=cols,
        rows=rows,
        dropped_coincident=coincident,
        dropped_label=bad_label,
        dropped_out_of_range=out_of_range,
    )


normalizedGrid = normalized_grid


@dataclass(frozen=True, init=False, slots=True)
class GridTransfer:
    """Sheet-to-sheet affine map for grid positions: target = source * scale + offset."""
    scale_x: float
    offset_x: float
    scale_y: float
    offset_y: float

    identity: GridTransfer  # assigned after class definition

    def __init__(
        self,
        scale_x: float = 1.0,
        offset_x: float = 0.0,
        scale_y: float = 1.0,
        offset_y: float = 0.0,
        *,
        scaleX: float | None = None,
        offsetX: float | None = None,
        scaleY: float | None = None,
        offsetY: float | None = None,
    ) -> None:
        sx = scaleX if scaleX is not None else scale_x
        ox = offsetX if offsetX is not None else offset_x
        sy = scaleY if scaleY is not None else scale_y
        oy = offsetY if offsetY is not None else offset_y
        object.__setattr__(self, "scale_x", float(sx))
        object.__setattr__(self, "offset_x", float(ox))
        object.__setattr__(self, "scale_y", float(sy))
        object.__setattr__(self, "offset_y", float(oy))

    @property
    def scaleX(self) -> float:
        return self.scale_x

    @property
    def offsetX(self) -> float:
        return self.offset_x

    @property
    def scaleY(self) -> float:
        return self.scale_y

    @property
    def offsetY(self) -> float:
        return self.offset_y

    @property
    def is_identity(self) -> bool:
        return (
            self.scale_x == 1.0
            and self.offset_x == 0.0
            and self.scale_y == 1.0
            and self.offset_y == 0.0
        )

    @property
    def isIdentity(self) -> bool:
        return self.is_identity


GridTransfer.identity = GridTransfer()


@dataclass(frozen=True, slots=True)
class TransferredGridLine:
    """Result record of transfer_grid: (family, position, label)."""
    family: GridFamily
    position: float
    label: str


def transfer_grid(
    source: Iterable[GridLine],
    t: GridTransfer,
) -> list[TransferredGridLine]:
    """Map source lines through GridTransfer t without normalizing."""
    return [
        TransferredGridLine(
            family=line.family,
            position=(
                line.position * t.scale_x + t.offset_x
                if line.family == GridFamily.column
                else line.position * t.scale_y + t.offset_y
            ),
            label=line.label,
        )
        for line in source
    ]


transferGrid = transfer_grid
