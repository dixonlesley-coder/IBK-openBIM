"""Actual ACadSharp DWG upload, source retention, and bounded malformed-input failure."""
import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
import store
from reading import cad, settings
from reading.launch import run_json
from reading.settings import ReadingSettings


@pytest.fixture
def configured(tmp_path, monkeypatch):
    binary = Path(settings.SETTINGS.dwg2dxf)
    if not binary.is_file():
        pytest.skip("actual ACadSharp executable is required (container self-test also runs this)")
    config = ReadingSettings.from_env({"OTP_DWG2DXF":str(binary), "OTP_READ_DWG":"on"})
    monkeypatch.setattr(settings, "SETTINGS", config)
    monkeypatch.setattr(main, "_CAD_TIMEOUT_S", 30)
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    import json
    project = tmp_path / "p"; project.mkdir()
    (project / "project.json").write_text(json.dumps({"id":"p", "name":"Fictional CAD", "source_files":[]}))
    path = tmp_path / "fixture.dwg"
    assert run_json("dwg-fixture", "", ("--fixture",str(path)), executable=str(binary), timeout_kind="cad")["ok"]
    return TestClient(main.app), path.read_bytes(), project, config


def test_actual_dwg_upload_preserves_original_and_deduplicates(configured):
    client, data, project, config = configured
    result = client.post("/api/projects/p/upload", files=[("files",("A101.dwg",data,"application/acad"))])
    assert result.status_code == 200, result.text
    entry = result.json()["source_files"][0]
    assert entry["name"] == "A101.cad" and entry["format"] == "cad"
    assert entry["converted_from"] == "dwg" and entry["cad"]["text_lines"] >= 1
    original = project / "source" / entry["original"]["path"]
    assert original.read_bytes() == data and entry["orig_sha256"] == hashlib.sha256(data).hexdigest()
    import cad_scene
    import sheet_image
    src_dir = project / "source"
    assert not list(src_dir.glob("*.pdf"))
    sc = cad_scene.load_cad_scene(src_dir, entry["name"])
    assert sc["schema"] == "ibk-cad-scene/1"
    extracted = sheet_image.extract_sheet_text(src_dir, entry["name"])
    assert "ROOM 101" in " ".join(ln["text"] for ln in extracted["lines"])
    again = client.post("/api/projects/p/upload",files=[("files",("renamed.dwg",data,"application/acad"))])
    assert again.json()["added"] == 0


def test_actual_malformed_dwg_has_clean_failure(configured):
    client, data, project, config = configured
    result = client.post("/api/projects/p/upload",files=[("files",("bad.dwg",b"AC1032 invalid","application/acad"))])
    assert result.status_code == 200 and result.json()["added"] == 0
    assert "DWG conversion failed" in result.json()["skipped"][0]["reason"]
    assert not list((project/"source").glob("*.pdf"))
    assert not list((project/"source").glob("*.cad"))


def test_dwg_with_the_reader_off_is_skipped_with_the_original_message(tmp_path, monkeypatch):
    """OTP_READ_DWG=off must answer exactly as before DWG support: skipped, with the export-as-DXF instruction."""
    import json
    monkeypatch.setattr(settings, "SETTINGS", ReadingSettings.from_env({"OTP_READ_DWG": "off"}))
    monkeypatch.setattr(store, "PROJECTS_DIR", tmp_path)
    project = tmp_path / "p"; project.mkdir()
    (project / "project.json").write_text(json.dumps({"id": "p", "name": "Fictional CAD", "source_files": []}))
    result = TestClient(main.app).post("/api/projects/p/upload", files=[("files", ("A101.dwg", b"AC1032 bytes", "application/acad"))])
    assert result.status_code == 200 and result.json()["added"] == 0
    assert result.json()["skipped"] == [{"name": "A101.dwg", "reason": "a DWG can't be read here — export it from AutoCAD as DXF (SAVEAS → DXF) or PDF and upload that"}]
    assert not list((project / "source").glob("*"))


def test_sidecar_exec_native_uses_subprocess_on_windows_and_execv_on_posix(monkeypatch):
    import subprocess
    from types import SimpleNamespace
    from reading.sidecar import run as sidecar_run

    win_exe = r"C:\Users\Dixon Lesley\AppData\Local\OpenTakeoff\resources\dwg2dxf\dwg2dxf.exe"
    calls = []
    monkeypatch.setattr(sidecar_run.os, "name", "nt")
    monkeypatch.setattr(
        sidecar_run.os,
        "execv",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("os.execv must not run on Windows")),
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, check=False: calls.append((cmd, check)) or SimpleNamespace(returncode=7),
    )
    with pytest.raises(SystemExit) as exc:
        sidecar_run._exec_native(win_exe, ["C:\\tmp\\in dir\\in.dwg", "C:\\tmp\\out dir\\out.dxf"])
    assert exc.value.code == 7
    assert calls == [([win_exe, "C:\\tmp\\in dir\\in.dwg", "C:\\tmp\\out dir\\out.dxf"], False)]

    posix_calls = []
    monkeypatch.setattr(sidecar_run.os, "name", "posix")
    monkeypatch.setattr(sidecar_run.os, "execv", lambda path, argv: posix_calls.append((path, argv)))
    sidecar_run._exec_native("/opt/otp/dwg2dxf", ["--version"])
    assert posix_calls == [("/opt/otp/dwg2dxf", ["/opt/otp/dwg2dxf", "--version"])]


def test_dotnet_gc_heap_hard_limit_hex_scales_for_large_dwgs():
    from reading.sidecar import run as sidecar_run

    # Default 1536 MiB budget -> 1024 MiB cap ("40000000")
    assert sidecar_run._dotnet_gc_heap_hard_limit_hex(1536 * 1024 * 1024) == "40000000"
    # Smaller 256 MiB cap -> 192 MiB ("c000000")
    assert sidecar_run._dotnet_gc_heap_hard_limit_hex(256 * 1024 * 1024) == "c000000"


def test_run_json_tolerates_utf8_bom_and_dwg_to_dxf_surfaces_sanitized_exit_detail(tmp_path, monkeypatch):
    import os
    import sys
    from reading import launch

    bom_script = tmp_path / "bom_dwg.py"
    bom_script.write_text(
        "import sys\n"
        "sys.stdout.buffer.write(b'\\xef\\xbb\\xbf{\"ok\":true,\"engine\":\"otp-dwg2dxf/1 ACadSharp/3.8.0\"}\\n')\n",
        encoding="utf-8",
    )
    probe = run_json(
        "dwg-bom-test",
        "",
        (str(bom_script),),
        executable=sys.executable,
        plan_content=False,
        timeout_s=5.0,
    )
    assert probe["ok"] is True and probe["engine"] == cad.ENGINE_VERSION

    fail_script = tmp_path / "fail_dwg.py"
    fail_script.write_text(
        "import json, sys\n"
        "if '--version' in sys.argv:\n"
        "    print(json.dumps({'ok': True, 'engine': 'otp-dwg2dxf/1 ACadSharp/3.8.0'}))\n"
        "    raise SystemExit(0)\n"
        "print(json.dumps({'ok': False, 'error': 'DWG reader failed (NotSupportedException); export it from AutoCAD as DXF or PDF'}))\n"
        "raise SystemExit(1)\n",
        encoding="utf-8",
    )

    real_run_json = launch.run_json

    def fake_run_json(engine, module, args=(), **kwargs):
        return real_run_json(
            engine,
            "",
            (str(fail_script), *args),
            executable=sys.executable,
            plan_content=False,
            timeout_s=5.0,
            settings=kwargs.get("settings", settings.SETTINGS),
        )

    monkeypatch.setattr(cad, "run_json", fake_run_json)
    with pytest.raises(ValueError) as exc:
        cad.dwg_to_dxf(b"AC1032-fake", prefer_oda=False)
    msg = str(exc.value)
    assert "DWG conversion failed (exit: DWG reader failed (NotSupportedException))" in msg

    # Verify Windows native executable Job Object headroom in launch.py
    s_default = ReadingSettings.from_env({"OTP_READING_MEMORY_MB": "1536"})
    adopted = []
    monkeypatch.setattr(launch.os, "name", "nt")
    monkeypatch.setattr(launch, "_kill", lambda child: None)
    monkeypatch.setattr(launch.platform_compat, "adopt", lambda child, memory_bytes=None: adopted.append(memory_bytes) or child)

    class _DummyChild:
        returncode = 0
        pid = 1234

        def __init__(self, stdout_f):
            self._stdout = stdout_f

        def communicate(self, input=None, timeout=None):
            self._stdout.write(b'{"ok":true}\n')
            self._stdout.flush()
            return (b"", b"")

    def fake_popen(cmd, **kwargs):
        return _DummyChild(kwargs["stdout"])

    monkeypatch.setattr(launch.subprocess, "Popen", fake_popen)
    res = real_run_json("dwg-headroom", "", ("--version",), executable="dwg2dxf.exe", settings=s_default, plan_content=False)
    assert res["ok"] is True
    assert adopted == [(1536 + 512) * 1024 * 1024]
