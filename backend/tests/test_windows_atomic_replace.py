"""Tests for Windows transient-lock resilience in atomic file replacement."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from collab import workspace
import durable


def _make_winerror(cls, winerror: int, msg: str):
    exc = cls(13, msg)
    exc.winerror = winerror
    return exc


class WindowsAtomicReplaceTests(unittest.TestCase):
    def test_replace_with_retry_recovers_from_winerror_5(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "project.json.tmp"
            dst = Path(td) / "project.json"
            src.write_text('{"ok": true}', encoding="utf-8")
            dst.write_text('{"ok": false}', encoding="utf-8")

            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(s, d):
                calls["n"] += 1
                if calls["n"] <= 3:
                    raise _make_winerror(PermissionError, 5, "Access is denied")
                return real_replace(s, d)

            with mock.patch("durable.os.replace", side_effect=flaky_replace), mock.patch("durable.time.sleep") as sleep_mock:
                durable.replace_with_retry(src, dst)

            self.assertEqual(calls["n"], 4)
            self.assertEqual(sleep_mock.call_count, 3)
            self.assertEqual(json.loads(dst.read_text(encoding="utf-8")), {"ok": True})
            self.assertFalse(src.exists())

    def test_replace_with_retry_recovers_from_winerror_32(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "status.json.tmp"
            dst = Path(td) / "status.json"
            src.write_text('{"state": "done"}', encoding="utf-8")

            real_replace = os.replace
            calls = {"n": 0}

            def flaky_replace(s, d):
                calls["n"] += 1
                if calls["n"] <= 3:
                    exc = OSError("The process cannot access the file because it is being used by another process")
                    exc.winerror = 32
                    raise exc
                return real_replace(s, d)

            with mock.patch("durable.os.replace", side_effect=flaky_replace), mock.patch("durable.time.sleep") as sleep_mock:
                durable.replace_with_retry(src, dst)

            self.assertEqual(calls["n"], 4)
            self.assertEqual(sleep_mock.call_count, 3)
            self.assertEqual(json.loads(dst.read_text(encoding="utf-8")), {"state": "done"})

    def test_atomic_write_recovers_from_winerror_5_and_32(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "project.json"
            dst.write_text('{"v": 0}', encoding="utf-8")
            real_replace = os.replace

            for label, make_exc in (
                ("winerror_5", lambda: _make_winerror(PermissionError, 5, "Access is denied")),
                ("winerror_32", lambda: _make_winerror(OSError, 32, "Sharing violation")),
            ):
                with self.subTest(case=label):
                    calls = {"n": 0}

                    def flaky_replace(s, d, _make_exc=make_exc):
                        calls["n"] += 1
                        if calls["n"] <= 3:
                            raise _make_exc()
                        return real_replace(s, d)

                    payload = json.dumps({"case": label}).encode("utf-8")
                    with mock.patch("durable.os.replace", side_effect=flaky_replace), mock.patch("durable.time.sleep") as sleep_mock:
                        written = workspace.atomic_write(dst, payload)

                    self.assertEqual(written, len(payload))
                    self.assertEqual(calls["n"], 4)
                    self.assertEqual(sleep_mock.call_count, 3)
                    self.assertEqual(json.loads(dst.read_text(encoding="utf-8")), {"case": label})
                    self.assertEqual(list(Path(td).glob("*.tmp")), [])

    def test_durable_replace_retries_open_and_replace_on_transient_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "file.tmp"
            dst = Path(td) / "file.json"
            src.write_text('{"durable": true}', encoding="utf-8")

            real_open = open
            real_replace = os.replace
            open_calls = {"n": 0}
            replace_calls = {"n": 0}

            def flaky_open(file, mode="r", *args, **kwargs):
                if Path(file) == src and mode == "rb+":
                    open_calls["n"] += 1
                    if open_calls["n"] <= 2:
                        raise _make_winerror(PermissionError, 5, "Access is denied")
                return real_open(file, mode, *args, **kwargs)

            def flaky_replace(s, d):
                replace_calls["n"] += 1
                if replace_calls["n"] <= 2:
                    raise _make_winerror(OSError, 32, "Sharing violation")
                return real_replace(s, d)

            with (
                mock.patch("builtins.open", side_effect=flaky_open),
                mock.patch("durable.os.replace", side_effect=flaky_replace),
                mock.patch("durable.time.sleep") as sleep_mock,
            ):
                durable.replace(src, dst)

            self.assertEqual(open_calls["n"], 3)
            self.assertEqual(replace_calls["n"], 3)
            self.assertEqual(sleep_mock.call_count, 4)
            self.assertEqual(json.loads(dst.read_text(encoding="utf-8")), {"durable": True})

    def test_non_transient_file_not_found_fails_immediately(self) -> None:
        calls = {"n": 0}

        def missing_replace(s, d):
            calls["n"] += 1
            raise FileNotFoundError(2, "No such file or directory", str(s))

        with mock.patch("durable.os.replace", side_effect=missing_replace), mock.patch("durable.time.sleep") as sleep_mock:
            with self.assertRaises(FileNotFoundError):
                durable.replace_with_retry("missing.tmp", "target.json")

        self.assertEqual(calls["n"], 1)
        sleep_mock.assert_not_called()

    def test_concurrent_multithread_atomic_write_and_read_stress(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "project.json"
            workspace.atomic_write(target, json.dumps({"writer": -1, "seq": 0}).encode("utf-8"))

            stop_readers = threading.Event()
            errors: list[BaseException] = []
            errors_lock = threading.Lock()
            writes_completed = {"n": 0}
            reads_completed = {"n": 0}

            def record_error(exc: BaseException) -> None:
                with errors_lock:
                    errors.append(exc)

            def writer(writer_id: int) -> None:
                for seq in range(5):
                    try:
                        payload = json.dumps({"writer": writer_id, "seq": seq, "pad": "x" * 1024}).encode("utf-8")
                        workspace.atomic_write(target, payload)
                        with errors_lock:
                            writes_completed["n"] += 1
                    except BaseException as exc:  # noqa: BLE001
                        record_error(exc)

            def reader() -> None:
                while not stop_readers.is_set():
                    try:
                        raw = target.read_text(encoding="utf-8")
                    except PermissionError:
                        # Transient Windows sharing/delete-pending state during os.replace;
                        # verify readers never see torn/partial JSON once opened.
                        time.sleep(0.001)
                        continue
                    except BaseException as exc:  # noqa: BLE001
                        record_error(exc)
                        continue
                    try:
                        data = json.loads(raw)
                        if not isinstance(data, dict) or "writer" not in data:
                            raise AssertionError(f"Unexpected payload: {data!r}")
                        with errors_lock:
                            reads_completed["n"] += 1
                    except BaseException as exc:  # noqa: BLE001
                        record_error(exc)
                    time.sleep(0.001)

            reader_threads = [threading.Thread(target=reader, name=f"reader-{i}") for i in range(4)]
            writer_threads = [threading.Thread(target=writer, args=(i,), name=f"writer-{i}") for i in range(8)]

            for t in reader_threads:
                t.start()
            for t in writer_threads:
                t.start()
            for t in writer_threads:
                t.join()
            stop_readers.set()
            for t in reader_threads:
                t.join()

            self.assertEqual(errors, [], f"Concurrent atomic_write/read produced errors: {errors!r}")
            self.assertEqual(writes_completed["n"], 40)
            self.assertGreater(reads_completed["n"], 0)
            final_data = json.loads(target.read_text(encoding="utf-8"))
            self.assertIsInstance(final_data, dict)
            self.assertIn("writer", final_data)
            self.assertIn("seq", final_data)
            self.assertEqual(list(Path(td).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
