"""Regression tests for the 25.4x metric scale bug (INSUNITS=in mm CAD imports).

Verifies that metric ratio scales 1:50, 1:100, 1:150, 1:200, and 1:500 resolve to
exact ``units_per_px = N / 1728`` ft/px (``meters_per_px = N * 0.0254 / 144`` m/px)
at ``PX_PER_PT = 2.0`` (144 px/in), never inflated by 25.4x.
"""
from __future__ import annotations

import pytest

import scale_labels
import scale_warn

M_PER_FT = 0.3048
PX_PER_IN = 72.0 * scale_labels.PX_PER_PT  # 144.0 px/in


@pytest.mark.parametrize("ratio", [50, 100, 150, 200, 500])
def test_metric_label_upp_exact(ratio: int) -> None:
    label = f"1:{ratio}"
    expected_ft_per_px = ratio / 1728.0
    expected_m_per_px = (ratio * 0.0254) / PX_PER_IN

    upp = scale_labels.label_upp(label)
    assert upp is not None
    assert upp == pytest.approx(expected_ft_per_px, rel=1e-12)
    assert upp * M_PER_FT == pytest.approx(expected_m_per_px, rel=1e-12)

    # Explicitly assert NOT 25.4x too large (the erlass-bhexman-school-cipayung bug)
    buggy_upp = expected_ft_per_px * 25.4
    assert abs(upp - buggy_upp) / expected_ft_per_px > 20.0


@pytest.mark.parametrize("ratio", [50, 100, 150, 200, 500])
def test_metric_note_scales_exact(ratio: int) -> None:
    label = f"1:{ratio}"
    expected_ft_per_pt = ratio / (12.0 * 72.0)
    assert scale_labels.NOTE_SCALES[label] == pytest.approx(expected_ft_per_pt, rel=1e-12)
    assert scale_labels.NOTE_SCALES[label] / scale_labels.PX_PER_PT == pytest.approx(ratio / 1728.0, rel=1e-12)


@pytest.mark.parametrize(
    "raw,expected_label,expected_ratio",
    [
        ("1:50", "1:50", 50),
        ("1:100", "1:100", 100),
        ("1:150", "1:150", 150),
        ("1:200", "1:200", 200),
        ("1:500", "1:500", 500),
        ("SKALA 1:150", "1:150", 150),
        ("SCALE 1 : 100", "1:100", 100),
        ("1:300", "1:300", 300),
        ("1:400", "1:400", 400),
    ],
)
def test_vision_scale_upp_exact(raw: str, expected_label: str, expected_ratio: int) -> None:
    lbl, upp = scale_labels.vision_scale_upp(raw)
    assert lbl == expected_label
    assert upp is not None
    assert upp == pytest.approx(expected_ratio / 1728.0, rel=1e-12)
    assert upp * M_PER_FT == pytest.approx((expected_ratio * 0.0254) / PX_PER_IN, rel=1e-12)


@pytest.mark.parametrize("ratio", [50, 100, 150, 500])
def test_mixed_scale_warning_flags_254x_inflated_upp(ratio: int) -> None:
    label = f"1:{ratio}"
    true_upp = ratio / 1728.0
    inflated_upp = true_upp * 25.4
    notes = [{"label": label, "box": (10.0, 10.0, 60.0, 22.0)}]
    warn = scale_warn.mixed_scale_warning(notes, (0.0, 0.0, 200.0, 200.0), inflated_upp, adopted_label=f"1:{ratio * 25.4:g}")
    assert warn is not None
    assert label in warn
