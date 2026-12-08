"""HVAC grille / diffuser sizing module — face-velocity method.

Ported verbatim from packages/mechx_engine/lib/sizing/grille_sizing.dart.
Sizes supply or return grilles (or ceiling diffusers) so that the face velocity
through the effective free area stays at or below a noise-driven limit.
"""
from __future__ import annotations

import math

from ..units import Area, FlowRate, Length, Velocity
from ._types import DartStrEnum, dual_dataclass, dual_kwargs, export_camel_aliases


# ── Application enum ───────────────────────────────────────────────────────


class GrilleApplication(DartStrEnum):
    """Occupancy / application categories for grille / diffuser face-velocity limits."""

    bedroom = "bedroom"
    livingSpace = "livingSpace"
    office = "office"
    retail = "retail"
    industrial = "industrial"


# ── Recommended face velocities ────────────────────────────────────────────


@dual_kwargs
def recommended_face_velocity(app: GrilleApplication | str) -> Velocity:
    """Maximum face velocity recommended for app based on noise-driven practice."""
    resolved = GrilleApplication(app)
    if resolved == GrilleApplication.bedroom:
        return Velocity(2.0)
    if resolved == GrilleApplication.livingSpace:
        return Velocity(2.5)
    if resolved == GrilleApplication.office:
        return Velocity(3.0)
    if resolved == GrilleApplication.retail:
        return Velocity(3.5)
    return Velocity(5.0)


# ── Result type ────────────────────────────────────────────────────────────


@dual_dataclass
class GrilleSizingResult:
    """Outcome of a grille / diffuser sizing calculation."""

    free_area: Area
    gross_face_area: Area
    face_velocity: Velocity
    square_side: Length


# ── Standard grille face sizes ─────────────────────────────────────────────

standard_grille_faces_mm: tuple[tuple[float, float], ...] = (
    (150.0, 150.0),
    (200.0, 200.0),
    (300.0, 150.0),
    (300.0, 300.0),
    (450.0, 150.0),
    (450.0, 300.0),
    (600.0, 150.0),
    (600.0, 300.0),
    (600.0, 600.0),
)


# ── Sizing functions ───────────────────────────────────────────────────────


@dual_kwargs
def size_grille(
    airflow: FlowRate,
    max_face_velocity: Velocity,
    free_area_ratio: float = 0.8,
) -> GrilleSizingResult:
    """Size a grille / diffuser continuously so face velocity <= max_face_velocity."""
    assert airflow.cubic_meters_per_second > 0.0, "airflow must be positive"
    assert max_face_velocity.meters_per_second > 0.0, "maxFaceVelocity must be positive"
    assert 0.0 < free_area_ratio <= 1.0, "freeAreaRatio must be in (0, 1]"

    free_area_m2 = airflow.cubic_meters_per_second / max_face_velocity.meters_per_second
    gross_area_m2 = free_area_m2 / free_area_ratio
    square_side_m = math.sqrt(gross_area_m2)

    return GrilleSizingResult(
        free_area=Area(free_area_m2),
        gross_face_area=Area(gross_area_m2),
        face_velocity=max_face_velocity,
        square_side=Length(square_side_m),
    )


def _sorted_standard_faces() -> list[tuple[float, tuple[float, float]]]:
    entries = [
        ((face[0] / 1000.0) * (face[1] / 1000.0), face)
        for face in standard_grille_faces_mm
    ]
    entries.sort(key=lambda entry: entry[0])
    return entries


@dual_kwargs
def select_standard_grille(
    airflow: FlowRate,
    max_face_velocity: Velocity,
    free_area_ratio: float = 0.8,
) -> GrilleSizingResult:
    """Select the smallest standard grille face keeping face velocity <= max_face_velocity."""
    assert airflow.cubic_meters_per_second > 0.0, "airflow must be positive"
    assert max_face_velocity.meters_per_second > 0.0, "maxFaceVelocity must be positive"
    assert 0.0 < free_area_ratio <= 1.0, "freeAreaRatio must be in (0, 1]"

    sorted_faces = _sorted_standard_faces()

    chosen: tuple[float, tuple[float, float]] | None = None
    for entry in sorted_faces:
        gross_m2 = entry[0]
        velocity = airflow.cubic_meters_per_second / (gross_m2 * free_area_ratio)
        if velocity <= max_face_velocity.meters_per_second:
            chosen = entry
            break

    if chosen is None:
        chosen = sorted_faces[-1]

    chosen_gross_m2 = chosen[0]
    actual_velocity = airflow.cubic_meters_per_second / (
        chosen_gross_m2 * free_area_ratio
    )
    free_area_m2 = chosen_gross_m2 * free_area_ratio
    square_side_m = math.sqrt(chosen_gross_m2)

    return GrilleSizingResult(
        free_area=Area(free_area_m2),
        gross_face_area=Area(chosen_gross_m2),
        face_velocity=Velocity(actual_velocity),
        square_side=Length(square_side_m),
    )


@dual_kwargs
def standard_grille_face_for_gross_area(
    gross_face_area: Area,
) -> tuple[float, float]:
    """Round 27 — standard rectangular face (width, height mm) closest to gross_face_area."""
    target_m2 = gross_face_area.square_meters
    best = standard_grille_faces_mm[0]
    best_err = math.inf
    for f in standard_grille_faces_mm:
        gross_m2 = (f[0] / 1000.0) * (f[1] / 1000.0)
        err = abs(gross_m2 - target_m2)
        if err < best_err:
            best_err = err
            best = f
    return best


@dual_kwargs
def standard_grille_face_for(
    airflow: FlowRate,
    max_face_velocity: Velocity,
    free_area_ratio: float = 0.8,
) -> tuple[float, float]:
    """Standard rectangular face (width, height mm) picked by select_standard_grille."""
    sorted_faces = _sorted_standard_faces()
    for gross_m2, face in sorted_faces:
        velocity = airflow.cubic_meters_per_second / (gross_m2 * free_area_ratio)
        if velocity <= max_face_velocity.meters_per_second:
            return face
    return sorted_faces[-1][1]


export_camel_aliases(globals())
