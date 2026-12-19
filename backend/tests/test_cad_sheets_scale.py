"""Unit tests for $INSUNITS=1 (mm-saved-as-inches) scale guards in cad_sheets."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from types import SimpleNamespace

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from cad_sheets import (
    FEET_PER_METER,
    PX_PER_PT,
    _should_correct_insunits_in_to_mm,
    compute_sheet_cad_meta,
)


class _FakeDxf:
    def __init__(self, data: dict):
        self._data = dict(data)
        for k, v in data.items():
            setattr(self, k, v)

    def get(self, key: str, default=None):
        return self._data.get(key, default)


class _FakeEntity:
    def __init__(self, dxf_data: dict, attribs: list | None = None):
        self.dxf = _FakeDxf(dxf_data)
        self.attribs = list(attribs or [])


class _FakeLayout:
    def __init__(
        self,
        name: str,
        *,
        plot_paper_units: int = 0,
        viewports: list | None = None,
        inserts: list | None = None,
        dimensions: list | None = None,
    ):
        self.name = name
        self.dxf_layout = SimpleNamespace(dxf=_FakeDxf({"plot_paper_units": plot_paper_units}))
        self._by_type = {
            "VIEWPORT": list(viewports or []),
            "INSERT": list(inserts or []),
            "DIMENSION": list(dimensions or []),
        }

    def query(self, entity_type: str):
        return list(self._by_type.get(entity_type, []))


class _FakeDoc:
    def __init__(self, header: dict, model_layout: _FakeLayout, layouts: dict[str, _FakeLayout] | None = None):
        self.header = dict(header)
        self._model = model_layout
        self._layouts = {"Model": model_layout, **(layouts or {})}
        self.layouts = self._layouts

    def modelspace(self):
        return self._model


def _make_insert(name: str, x: float, y: float, attribs: dict[str, str]):
    att_objs = [
        SimpleNamespace(dxf=_FakeDxf({"tag": k, "text": v}))
        for k, v in attribs.items()
    ]
    return _FakeEntity(
        {"name": name, "insert": SimpleNamespace(x=x, y=y)},
        attribs=att_objs,
    )


def _make_dim(actual: float, text: str = "", x: float = 100.0, y: float = 100.0):
    return _FakeEntity(
        {
            "actual_measurement": actual,
            "text": text,
            "text_midpoint": SimpleNamespace(x=x, y=y),
        }
    )


def test_paper_space_metric_scale_in_title_block_attribs():
    # Paper Space A1 viewport drawn at 1:150 in mm, mistakenly saved with $INSUNITS=1 (inches).
    # Without correction: cad_scale_ratio = 150 * 25.4 = 3810.
    viewport = _FakeEntity(
        {"status": 2, "width": 700.0, "height": 500.0, "view_height": 75000.0}
    )
    title_block = _make_insert(
        "TITLE_BLOCK",
        400.0,
        50.0,
        {"SHEET_NO": "A-101", "SCALE": "1:150"},
    )
    layout = _FakeLayout(
        "Layout1",
        plot_paper_units=0,
        viewports=[viewport],
        inserts=[title_block],
    )
    doc = _FakeDoc({"$INSUNITS": 1}, _FakeLayout("Model"), {"Layout1": layout})

    # 1 paper mm -> pdf_k pt/unit when 1 pt = 25.4/72 mm -> pdf_k = 72 / 25.4
    pdf_k = 72.0 / 25.4
    meta = compute_sheet_cad_meta(
        doc,
        layout,
        (0.0, 0.0, 841.0, 594.0),
        pdf_k,
        841.0 * pdf_k,
        594.0 * pdf_k,
        texts=[],
        used_layers=["0"],
    )

    assert meta["insunits"] == "mm (from in)", meta
    assert math.isclose(meta["meters_per_cad_unit"], 0.001, rel_tol=1e-9), meta
    assert meta["cad_scale_label"] == "1:150", meta
    assert math.isclose(meta["cad_scale_ratio"], 150.0, rel_tol=1e-3), meta
    assert meta["confidence"] == "medium", meta
    expected_units_per_px = ((150.0 * 0.001) / pdf_k) * FEET_PER_METER / PX_PER_PT
    assert math.isclose(meta["units_per_px"], expected_units_per_px, rel_tol=1e-5), meta


def test_model_space_mm_dims_triggers_correction():
    # A1 border at 1:100 in mm: 84100 x 59400, saved with $INSUNITS=1 (inches).
    # Uncorrected long_mm = 84100 * 25.4 = 2_136_140 mm.
    dims = [_make_dim(3600.0, "3600", 1000.0, 1000.0), _make_dim(4800.0, "", 2000.0, 1000.0)]
    model = _FakeLayout("Model", dimensions=dims)
    doc = _FakeDoc({"$INSUNITS": 1}, model)

    pdf_k = 0.01
    meta = compute_sheet_cad_meta(
        doc,
        model,
        (0.0, 0.0, 84100.0, 59400.0),
        pdf_k,
        84100.0 * pdf_k,
        59400.0 * pdf_k,
        texts=[],
        used_layers=["0"],
        split_mode="model_frames",
    )

    assert meta["insunits"] == "mm (from in)", meta
    assert math.isclose(meta["meters_per_cad_unit"], 0.001, rel_tol=1e-9), meta
    assert meta["cad_scale_label"] == "1:100", meta
    assert math.isclose(meta["cad_scale_ratio"], 100.0, rel_tol=1e-3), meta
    assert meta["confidence"] == "medium", meta
    expected_units_per_px = (0.001 / pdf_k) * FEET_PER_METER / PX_PER_PT
    assert math.isclose(meta["units_per_px"], expected_units_per_px, rel_tol=1e-5), meta


def test_model_space_metric_title_block_triggers_correction():
    # No dimensions; metric evidence is only in title_block_attribs.
    # A3 border at 1:50 in mm: 21000 x 14850, saved with $INSUNITS=1 (inches).
    # Uncorrected long_mm = 21000 * 25.4 = 533_400 mm; corrected = 21000 mm -> 1:50.
    title_block = _make_insert(
        "KOP_A3",
        10500.0,
        1000.0,
        {"SKALA": "1:50"},
    )
    model = _FakeLayout("Model", inserts=[title_block])
    doc = _FakeDoc({"$INSUNITS": 1}, model)

    pdf_k = 0.05
    meta = compute_sheet_cad_meta(
        doc,
        model,
        (0.0, 0.0, 21000.0, 14850.0),
        pdf_k,
        21000.0 * pdf_k,
        14850.0 * pdf_k,
        texts=[],
        used_layers=["0"],
        split_mode="model_frames",
    )

    assert meta["insunits"] == "mm (from in)", meta
    assert math.isclose(meta["meters_per_cad_unit"], 0.001, rel_tol=1e-9), meta
    assert meta["cad_scale_label"] == "1:50", meta
    assert meta["confidence"] == "medium", meta


def test_model_space_large_span_no_imperial_dims_triggers_correction():
    # No dims, no metric text, but long_mm = 84100 * 25.4 = 2_136_140 > 500_000 and no imperial dims.
    model = _FakeLayout("Model")
    doc = _FakeDoc({"$INSUNITS": 1}, model)

    pdf_k = 0.01
    meta = compute_sheet_cad_meta(
        doc,
        model,
        (0.0, 0.0, 84100.0, 59400.0),
        pdf_k,
        84100.0 * pdf_k,
        59400.0 * pdf_k,
        texts=[],
        used_layers=["0"],
        split_mode="model_frames",
    )

    assert meta["insunits"] == "mm (from in)", meta
    assert meta["cad_scale_label"] == "1:100", meta
    assert meta["confidence"] == "medium", meta


def test_genuine_us_imperial_paper_space_untouched():
    # Genuine US imperial drawing: 1/4" = 1'-0" (1:48), wait -> 48 * 25.4 doesn't snap,
    # so test with a viewport ratio that WOULD snap after /25.4 (e.g. 2540 -> 100)
    # to prove imperial dims block the correction.
    viewport = _FakeEntity(
        {"status": 2, "width": 24.0, "height": 18.0, "view_height": 18.0 * 2540.0}
    )
    dims = [_make_dim(1200.0, "100'-0\""), _make_dim(600.0, "50'-0\"")]
    layout = _FakeLayout(
        "A101",
        plot_paper_units=0,
        viewports=[viewport],
        dimensions=dims,
    )
    doc = _FakeDoc({"$INSUNITS": 1}, _FakeLayout("Model"), {"A101": layout})

    # Paper Space in inches: 1 CAD unit = 1 inch = 72 pt
    pdf_k = 72.0
    meta = compute_sheet_cad_meta(
        doc,
        layout,
        (0.0, 0.0, 36.0, 24.0),
        pdf_k,
        36.0 * pdf_k,
        24.0 * pdf_k,
        texts=[{"text": 'SCALE: 1/4" = 1\'-0"', "m": (1, 0, 0, 1, 10, 10), "layer": "0"}],
        used_layers=["0"],
    )

    assert meta["insunits"] != "mm (from in)", meta
    assert math.isclose(meta["meters_per_cad_unit"], 0.0254, rel_tol=1e-9), meta
    assert meta["confidence"] == "high", meta


def test_genuine_us_imperial_model_space_untouched():
    # Even if span matches 84100 (where corrected_long_mm would snap to 1:100 and long_mm > 500_000),
    # imperial feet-inches dimensions and imperial scale text must keep it untouched.
    dims = [_make_dim(2400.0, "200'-0\"", 1000.0, 1000.0), _make_dim(600.0, "50'-0\"", 2000.0, 1000.0)]
    model = _FakeLayout("Model", dimensions=dims)
    doc = _FakeDoc({"$INSUNITS": 1}, model)

    pdf_k = 0.01
    meta = compute_sheet_cad_meta(
        doc,
        model,
        (0.0, 0.0, 84100.0, 59400.0),
        pdf_k,
        84100.0 * pdf_k,
        59400.0 * pdf_k,
        texts=[{"text": 'SCALE: 1/8" = 1\'-0"', "m": (1, 0, 0, 1, 100, 100), "layer": "0"}],
        used_layers=["0"],
        split_mode="model_frames",
    )

    assert meta["insunits"] != "mm (from in)", meta
    assert math.isclose(meta["meters_per_cad_unit"], 0.0254, rel_tol=1e-9), meta
    assert meta["confidence"] == "high", meta


def test_should_correct_helper_direct():
    assert _should_correct_insunits_in_to_mm([], {"SCALE": "1:100"}, [], 0) is True
    assert _should_correct_insunits_in_to_mm(
        [],
        {"LABEL": "SCALE", "VAL": "1:50"},
        [],
        0,
    ) is True
    assert _should_correct_insunits_in_to_mm(
        [],
        {},
        [{"actual": 1200.0, "text": "100'-0\""}],
        0,
        long_mm=2_136_140.0,
    ) is False
    assert _should_correct_insunits_in_to_mm(
        [{"text": 'SCALE: 1/4" = 1\'-0"'}],
        {},
        [],
        0,
        long_mm=100_000.0,
    ) is False
    assert _should_correct_insunits_in_to_mm(
        [],
        {},
        [],
        0,
        long_mm=600_000.0,
    ) is True


if __name__ == "__main__":
    tests = [
        test_paper_space_metric_scale_in_title_block_attribs,
        test_model_space_mm_dims_triggers_correction,
        test_model_space_metric_title_block_triggers_correction,
        test_model_space_large_span_no_imperial_dims_triggers_correction,
        test_genuine_us_imperial_paper_space_untouched,
        test_genuine_us_imperial_model_space_untouched,
        test_should_correct_helper_direct,
    ]
    for fn in tests:
        fn()
        print(f"PASS: {fn.__name__}")
    print(f"ALL {len(tests)} TESTS PASSED")
