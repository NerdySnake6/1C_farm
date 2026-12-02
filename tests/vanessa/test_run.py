"""Portable launcher checks; no 1C base is opened or modified."""
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import json
import uuid
from pathlib import Path

import run


class LauncherTests(unittest.TestCase):
    def test_macos_paths_remain_available(self):
        designer, client = run.platform_defaults("darwin")
        self.assertTrue(str(designer).replace("\\", "/").endswith("1cv8t.app/Contents/MacOS/1cv8t"))
        self.assertTrue(str(client).replace("\\", "/").endswith("1cv8ct.app/Contents/MacOS/1cv8ct"))

    def check_report(self, content, success=False):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "junit.xml").write_text(content, encoding="utf-8")
            if success:
                run.validate_reports(folder)
            else:
                with self.assertRaises(RuntimeError):
                    run.validate_reports(folder)

    def test_complete_report(self):
        self.check_report('<testsuite>' + '<testcase name="ok"/>' * run.EXPECTED_CASES + '</testsuite>', True)

    def test_old_seven_case_report_is_not_22_case_success(self):
        self.check_report('<testsuite>' + '<testcase/>' * 7 + '</testsuite>')

    def test_incomplete_report_is_not_success(self):
        self.check_report('<testsuite>' + '<testcase/>' * (run.EXPECTED_CASES - 1) + '</testsuite>')
        self.check_report('<testsuite errors="1">' + '<testcase/>' * run.EXPECTED_CASES + '</testsuite>')

    def test_failed_or_skipped_case_is_not_success(self):
        for tag in ("failure", "error", "skipped"):
            with self.subTest(tag=tag):
                self.check_report('<testsuite>' + '<testcase/>' * (run.EXPECTED_CASES - 1) + f'<testcase><{tag}/></testcase></testsuite>')

    def test_lock_excludes_another_process_and_releases_after_error(self):
        with tempfile.TemporaryDirectory(prefix="Vanessa тест ") as name:
            lock = Path(name) / "run.lock"
            code = (
                "import run,sys; from pathlib import Path; "
                "ctx=run.run_lock(Path(sys.argv[1])); ctx.__enter__(); ctx.__exit__(None,None,None)"
            )
            def child():
                return subprocess.run([sys.executable, "-c", code, str(lock)],
                                      cwd=Path(__file__).parent, capture_output=True)
            with self.assertRaisesRegex(ValueError, "release"):
                with run.run_lock(lock):
                    self.assertNotEqual(child().returncode, 0)
                    raise ValueError("release")
            self.assertEqual(child().returncode, 0)

    def test_ui_result_keeps_error_detail_and_actual_duration(self):
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "junit.xml").write_text(
                '<testsuite><testcase name="Бронь" time="1.23"><error message="Отказ">Причина</error>'
                '</testcase><testcase name="Карточка" time="2"/></testsuite>', encoding="utf-8")
            cases = run.read_reports(folder)
            self.assertEqual(cases[0]["status"], "failed")
            self.assertIn("Причина", cases[0]["detail"])
            self.assertEqual(cases[0]["duration"], "1.23")
            self.assertEqual(cases[1]["status"], "passed")
            output = folder / "result.json"
            run.write_ui_result(output, {"cases": cases, "status": "failed"})
            self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["cases"], cases)
            self.assertFalse(output.with_suffix(".tmp").exists())

    def test_success_is_published_only_after_verified_cleanup(self):
        for cleanup_fails in (False, True):
            with self.subTest(cleanup_fails=cleanup_fails), tempfile.TemporaryDirectory() as name:
                work = Path(name)
                fixture = work / "fixture.dt"
                fixture.write_bytes(b"test fixture")
                events = []
                def create_base(executable, base, log, template=None):
                    base.mkdir()
                    (base / "1Cv8.1CD").touch()
                def fixture_session(executable, base, run_dir, operation):
                    events.append(operation)
                    if operation == "Prepare":
                        (base / "farm-smoke-fixtures.bin").touch()
                        (run_dir / "status.txt").write_text("0")
                    elif cleanup_fails:
                        raise RuntimeError("cleanup failed")
                def publish(**changes):
                    if "status" in changes:
                        events.append(changes["status"])
                with patch.multiple(run, FIXTURE=fixture, _create_base=create_base,
                                    _designer=lambda *a, **k: None,
                                    fixture_session=fixture_session,
                                    close_fixture_clients=lambda *a: None,
                                    _write_params=lambda directory, base: directory / "params.json",
                                    read_reports=lambda *a: [], validate_reports=lambda *a: None), \
                     patch.object(run.subprocess, "run", return_value=SimpleNamespace(returncode=0)):
                    if cleanup_fails:
                        with self.assertRaisesRegex(RuntimeError, "cleanup failed"):
                            run._run_suite(work / "designer", work / "client", work / "epf", work, publish)
                        self.assertNotIn("passed", events)
                    else:
                        self.assertEqual(run._run_suite(work / "designer", work / "client", work / "epf", work, publish), 0)
                        self.assertGreater(events.index("passed"), events.index("Cleanup"))

    def test_ui_request_is_consumed_once_and_cannot_write_outside_ui(self):
        with tempfile.TemporaryDirectory() as name:
            work = Path(name)
            ui = work / "ui"
            ui.mkdir()
            target = ui / (str(uuid.uuid4()) + ".json")
            request = ui / "request.json"
            request.write_text(json.dumps({"result": str(target)}), encoding="utf-8")
            self.assertEqual(run.take_ui_request(work), target.resolve())
            self.assertIsNone(run.take_ui_request(work))
            request.write_text(json.dumps({"result": str(work / target.name)}), encoding="utf-8")
            with self.assertRaises(ValueError):
                run.take_ui_request(work)


if __name__ == "__main__":
    unittest.main()
