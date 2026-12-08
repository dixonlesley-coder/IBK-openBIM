"""Per-sheet pixel <-> real-world scale calibration.

Ported from packages/mechx_engine/lib/geometry/scale_calibration.dart.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..units import Area, Length


@dataclass(frozen=True, init=False, slots=True)
class ScaleCalibration:
    """Per-sheet pixel <-> real-world mapping (horizontal length = pixels * scale)."""
    meters_per_pixel: float

    def __init__(
        self,
        meters_per_pixel: float | None = None,
        *,
        metersPerPixel: float | None = None,
    ) -> None:
        mpp = metersPerPixel if metersPerPixel is not None else meters_per_pixel
        if mpp is None:
            raise TypeError("ScaleCalibration() requires meters_per_pixel")
        assert mpp > 0, "scale must be positive"
        object.__setattr__(self, "meters_per_pixel", float(mpp))

    @property
    def metersPerPixel(self) -> float:
        return self.meters_per_pixel

    @classmethod
    def from_reference(
        cls,
        pixel_distance: float | None = None,
        real_distance: Length | None = None,
        *,
        pixelDistance: float | None = None,
        realDistance: Length | None = None,
    ) -> ScaleCalibration:
        """Calibrate from a reference segment of known real_distance spanning pixel_distance."""
        px = pixelDistance if pixelDistance is not None else pixel_distance
        rd = realDistance if realDistance is not None else real_distance
        if px is None or rd is None:
            raise TypeError("ScaleCalibration.from_reference() requires pixel_distance and real_distance")
        assert px > 0, "reference pixel distance must be positive"
        return cls(rd.meters / px)

    fromReference = from_reference

    def length_for_pixels(self, pixels: float) -> Length:
        """Real length of a pixels span on this sheet."""
        return Length(pixels * self.meters_per_pixel)

    lengthForPixels = length_for_pixels

    def pixels_for_length(self, length: Length) -> float:
        """Pixel span representing a real length on this sheet."""
        return length.meters / self.meters_per_pixel

    pixelsForLength = pixels_for_length

    def area_for_pixels(
        self,
        pixel_area: float | None = None,
        *,
        pixelArea: float | None = None,
    ) -> Area:
        """Real area of a pixel_area (px^2) region — for room/zone areas."""
        pa = pixelArea if pixelArea is not None else pixel_area
        if pa is None:
            raise TypeError("area_for_pixels() requires pixel_area")
        return Area(pa * self.meters_per_pixel * self.meters_per_pixel)

    areaForPixels = area_for_pixels

    def __str__(self) -> str:
        # Match Dart's toStringAsExponential(4) (no leading zero on single-digit exponent).
        mant, exp = f"{self.meters_per_pixel:.4e}".split("e")
        sign = "-" if exp.startswith("-") else "+"
        digits = exp.lstrip("+-").lstrip("0") or "0"
        exp_str = f"-{digits}" if sign == "-" else f"+{digits}"
        return f"ScaleCalibration({mant}e{exp_str} m/px)"
