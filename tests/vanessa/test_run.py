"""Portable launcher checks; no 1C base is opened or modified."""
import subprocess
import sys
import tempfile
import unittest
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
        self.check_report('<testsuite>' + '<testcase name="ok"/>' * 7 + '</testsuite>', True)

    def test_incomplete_report_is_not_success(self):
        self.check_report('<testsuite>' + '<testcase/>' * 6 + '</testsuite>')
        self.check_report('<testsuite errors="1">' + '<testcase/>' * 7 + '</testsuite>')

    def test_failed_or_skipped_case_is_not_success(self):
        for tag in ("failure", "error", "skipped"):
            with self.subTest(tag=tag):
                self.check_report('<testsuite>' + '<testcase/>' * 6 + f'<testcase><{tag}/></testcase></testsuite>')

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
