"""Unit tests for raw CAD vs. expanded DXF size limits."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import main


class _FakeSizedPayload:
    """Lightweight bytes-like stub that reports an arbitrary len() without allocating RAM."""

    def __init__(self, size: int) -> None:
        self._size = size

    def __len__(self) -> int:
        return self._size


class CadSizeLimitTests(unittest.TestCase):
    def test_default_cad_and_dxf_limits(self) -> None:
        self.assertEqual(main._CAD_MAX_BYTES, 100 * 1024 * 1024)
        self.assertGreaterEqual(main._CAD_DXF_MAX_BYTES, 300 * 1024 * 1024)

    def test_cad_to_pdf_allows_105mb_expanded_dxf(self) -> None:
        payload = _FakeSizedPayload(105 * 1024 * 1024)

        def fake_subprocess(cmd, **_kwargs):
            # cmd: [python, cad_to_pdf.py, src, dst, ...]
            Path(cmd[3]).write_bytes(b"%PDF-1.4\n%%EOF\n")
            report = {"ok": True, "sheets": [{"layout": "Model"}]}
            return json.dumps(report), "", 0

        orig_write_bytes = Path.write_bytes

        def fake_write_bytes(self: Path, data):
            if isinstance(data, _FakeSizedPayload):
                return orig_write_bytes(self, b"0\nEOF\n")
            return orig_write_bytes(self, data)

        with (
            mock.patch.object(Path, "write_bytes", fake_write_bytes),
            mock.patch.object(main, "_run_cad_subprocess", side_effect=fake_subprocess) as sub_mock,
        ):
            pdf_bytes, report = main._cad_to_pdf(payload)  # type: ignore[arg-type]

        sub_mock.assert_called_once()
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertTrue(report["ok"])

    def test_cad_to_scene_allows_105mb_expanded_dxf(self) -> None:
        payload = _FakeSizedPayload(105 * 1024 * 1024)

        def fake_subprocess(cmd, **_kwargs):
            # cmd: [python, cad_scene.py, "parse", src, out_manifest, ...]
            Path(cmd[4]).write_text(json.dumps({"format": "ibk-cad-scene/1", "sheets": [{}]}), encoding="utf-8")
            report = {"ok": True, "sheets": [{"layout": "Model"}]}
            return json.dumps(report), "", 0

        orig_write_bytes = Path.write_bytes

        def fake_write_bytes(self: Path, data):
            if isinstance(data, _FakeSizedPayload):
                return orig_write_bytes(self, b"0\nEOF\n")
            return orig_write_bytes(self, data)

        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(Path, "write_bytes", fake_write_bytes),
                mock.patch.object(main, "_run_cad_subprocess", side_effect=fake_subprocess) as sub_mock,
            ):
                manifest, report = main._cad_to_scene(
                    payload,  # type: ignore[arg-type]
                    bundle_dir=Path(td),
                    stem="expanded",
                    orig_name="expanded.dwg",
                    orig_sha256="0" * 64,
                    converted_from="dwg",
                )

        sub_mock.assert_called_once()
        self.assertEqual(manifest["format"], "ibk-cad-scene/1")
        self.assertTrue(report["ok"])

    def test_cad_to_pdf_rejects_over_dxf_limit(self) -> None:
        limit_mb = main._CAD_DXF_MAX_BYTES // (1024 * 1024)
        oversize = _FakeSizedPayload(main._CAD_DXF_MAX_BYTES + 1024 * 1024)

        with mock.patch.object(main, "_run_cad_subprocess") as sub_mock:
            with self.assertRaises(ValueError) as ctx:
                main._cad_to_pdf(oversize)  # type: ignore[arg-type]

        sub_mock.assert_not_called()
        msg = str(ctx.exception)
        self.assertIn(f"the limit is {limit_mb} MB", msg)
        self.assertIn(f"{limit_mb + 1} MB", msg)

    def test_cad_to_scene_rejects_over_dxf_limit(self) -> None:
        limit_mb = main._CAD_DXF_MAX_BYTES // (1024 * 1024)
        oversize = _FakeSizedPayload(main._CAD_DXF_MAX_BYTES + 1024 * 1024)

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(main, "_run_cad_subprocess") as sub_mock:
                with self.assertRaises(ValueError) as ctx:
                    main._cad_to_scene(
                        oversize,  # type: ignore[arg-type]
                        bundle_dir=Path(td),
                        stem="huge",
                        orig_name="huge.dwg",
                        orig_sha256="0" * 64,
                        converted_from="dwg",
                    )

        sub_mock.assert_not_called()
        msg = str(ctx.exception)
        self.assertIn(f"the limit is {limit_mb} MB", msg)
        self.assertIn(f"{limit_mb + 1} MB", msg)


if __name__ == "__main__":
    unittest.main()
