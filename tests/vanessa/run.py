"""Run the farm's Vanessa Automation UI tests in two native 1C sessions."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout, redirect_stderr
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".build" / "vanessa"
FIXTURE = ROOT / "deliverables" / "Farm_Lugovaya_v1.2.5.dt"
FEATURES = Path(__file__).resolve().with_name("features")
VANESSA = WORK / "tools" / "vanessa-automation-single.epf"
VANESSA_SHA256 = "d14080a8b87cebf907109d5acad6424a28dac644d12e13573315a80134f2ed48"

EXPECTED_CASES = 22

STARTUP_FLAGS = ["/DisableStartupDialogs", "/DisableStartupMessages"]


def platform_defaults(system: str | None = None) -> tuple[Path, Path]:
    system = system or sys.platform
    if system == "win32":
        roots = [Path(os.environ.get(key, default)) for key, default in (
            ("ProgramFiles(x86)", "C:/Program Files (x86)"),
            ("ProgramFiles", "C:/Program Files"),
        )]
        for root in roots:
            for product in ("1cv8t", "1cv8"):
                folder = root / product / "8.3.27.1688/bin"
                name = "1cv8t" if product == "1cv8t" else "1cv8"
                designer = folder / (name + ".exe")
                client = folder / ("1cv8ct.exe" if product == "1cv8t" else "1cv8c.exe")
                if designer.is_file() and client.is_file():
                    return designer, client
        folder = roots[0] / "1cv8t/8.3.27.1688/bin"
        return folder / "1cv8t.exe", folder / "1cv8ct.exe"
    if system == "darwin":
        folder = Path("/Applications/1cv8t.localized/8.3.27.1688")
        return folder / "1cv8t.app/Contents/MacOS/1cv8t", folder / "1cv8ct.app/Contents/MacOS/1cv8ct"
    raise RuntimeError("Поддерживаются Windows и macOS.")


@contextmanager
def run_lock(path: Path):
    with path.open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt
            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"0")
                lock.flush()
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise RuntimeError("Другой прогон Vanessa уже запущен.") from error
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Другой прогон Vanessa уже запущен.") from error
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)


def _create_base(executable: Path, base: Path, log: Path, template: Path | None = None) -> None:
    # Windows 1C parses the connection string itself; subprocess quotes the argument.
    connection = f"File={base};Locale=ru_RU;" if sys.platform == "win32" else f'File="{base}";Locale=ru_RU;'
    args = [str(executable), "CREATEINFOBASE", connection]
    args.extend([*STARTUP_FLAGS, "/Out", str(log)])

    result = subprocess.run(args, check=False, timeout=120)
    if result.returncode or not (base / "1Cv8.1CD").is_file():
        raise RuntimeError(f"1С не создала базу. Журнал {log}")
    if template is not None:
        _designer(executable, base, log.with_name("restore.log"), "/RestoreIB", str(template), user=False)


def _designer(executable: Path, base: Path, log: Path, *flags: str, user: bool = True) -> None:
    args = [str(executable), "DESIGNER", "/F", str(base)]
    if user:
        args.extend(["/N", "Администратор"])
    result = subprocess.run([*args, *flags, *STARTUP_FLAGS, "/Out", str(log)], check=False, timeout=180)
    if result.returncode:
        raise RuntimeError(f"Ошибка подготовки конфигурации. Журнал {log}")


def _write_params(run_dir: Path, client_base: Path) -> Path:
    reports = run_dir / "junit"
    reports.mkdir()
    profiles = [
        {
            "Имя": user,
            "ПутьКИнфобазе": f'File="{client_base}";',
            "ТипКлиента": "Тонкий",
            "ИмяКомпьютера": "localhost",
            "ПортЗапускаТестКлиента": port,
            "ДопПараметры": f'/N"{user}" /L ru',
        }
        for port, user in enumerate(("Администратор", "Покупка", "Продажа"), start=48150)
    ]
    settings = {
        "projectpath": str(ROOT),
        "GlobalVars": json.loads((run_dir / "fixtures.json").read_text(encoding="utf-8-sig")),
        "featurepath": str(FEATURES),
        "useaddin": False,
        "usethegherkinparserfromthevanessaextaddin": False,
        "runtestclientwithmaximizedwindow": False,
        "OnlyOneTestClientAllowedToRun": True,
        "testclienttimeout": 35,
        "ТаймаутЗапуска1С": 90,
        "ВыполнитьСценарии": True,
        "ЗавершитьРаботуСистемы": True,
        "closetestclient": True,
        "ЗакрыватьКлиентТестированияПринудительно": True,
        "stoponerror": True,
        "createlogs": True,
        "logpath": str(run_dir / "status.txt"),
        "junitcreatereport": True,
        "junitpath": str(reports),
        "logtotext": True,
        "logstepstotext": True,
        "textlogname": str(run_dir / "steps.log"),
        "datatestclients": profiles,
    }
    path = run_dir / "VAParams.json"
    path.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    return path


def read_reports(folder: Path) -> list[dict]:
    cases = []
    for path in sorted(folder.glob("*.xml")):
        for case in ET.parse(path).getroot().findall(".//testcase"):
            problem = next((child for child in case if child.tag in ("failure", "error", "skipped")), None)
            detail = ""
            if problem is not None:
                detail = "\n".join(filter(None, [problem.get("message", ""), *problem.itertext()])).strip()
            cases.append({"name": case.get("name", "Без названия"),
                          "status": "passed" if problem is None else "skipped" if problem.tag == "skipped" else "failed",
                          "duration": case.get("time", ""), "detail": detail})
    return cases


def take_ui_request(work: Path = WORK) -> Path | None:
    request = work / "ui/request.json"
    if not request.is_file():
        return None
    target = Path(json.loads(request.read_text(encoding="utf-8-sig"))["result"]).resolve()
    if target.parent != request.parent.resolve() or target.suffix != ".json":
        raise ValueError("Недопустимый путь результата интерфейса.")
    uuid.UUID(target.stem)
    request.unlink()
    return target


def write_ui_result(path: Path, result: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def fixture_session(executable: Path, base: Path, run_dir: Path, operation: str) -> None:
    error_file = run_dir / "fixture-error.txt"
    error_file.unlink(missing_ok=True)
    result = subprocess.run([str(executable), "ENTERPRISE", "/F", str(base), "/N", "Администратор",
                             "/C", f"FarmSmoke{operation}={run_dir}", *STARTUP_FLAGS,
                             "/Out", str(run_dir / f"{operation.lower()}.log")], timeout=180, check=False)
    if result.returncode or error_file.exists():
        detail = error_file.read_text(encoding="utf-8-sig") if error_file.exists() else str(result.returncode)
        raise RuntimeError(f"Ошибка {operation} фикстур: {detail}")
    expected = run_dir / ("fixtures.json" if operation == "Prepare" else "cleanup.txt")
    if not expected.is_file() or (operation == "Cleanup" and expected.read_text(encoding="utf-8-sig").strip() != "CLEAN"):
        raise RuntimeError(f"Не получено подтверждение {operation} фикстур.")


def close_fixture_clients(base: Path) -> None:
    """Close only clients explicitly attached to this disposable base after a failed run."""
    if sys.platform != "win32":
        return
    command = """
$ErrorActionPreference = 'Stop'
$quoted = '/F"' + $env:FARM_SMOKE_BASE + '"'
$spaced = '/F "' + $env:FARM_SMOKE_BASE + '"'
Get-CimInstance Win32_Process -Filter "Name='1cv8ct.exe' OR Name='1cv8c.exe'" |
    Where-Object { $_.CommandLine -and ($_.CommandLine.Contains($quoted) -or $_.CommandLine.Contains($spaced)) } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -ErrorAction SilentlyContinue }
"""
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                   env={**os.environ, "FARM_SMOKE_BASE": str(base)}, check=True, timeout=60,
                   capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)


def _run_suite(designer: Path, thin_client: Path, epf: Path, work: Path, publish=None) -> int:
    run_dir = Path(tempfile.mkdtemp(prefix="run-", dir=work))
    print(f"Каталог прогона {run_dir}", flush=True)
    if publish:
        publish(status="preparing", run_dir=str(run_dir))

    client_base = run_dir / "farm"
    _create_base(designer, client_base, run_dir / "create-farm.log", FIXTURE)
    _designer(designer, client_base, run_dir / "load.log", "/LoadConfigFromFiles", str(ROOT / "configuration"))
    _designer(designer, client_base, run_dir / "update.log", "/UpdateDBCfg")
    _designer(designer, client_base, run_dir / "check.log", "/CheckConfig", "-Server", "-ThinClient", "-ThickClientManagedApplication")
    (client_base / "farm-vanessa-smoke.json").write_text(json.dumps({
        "kind": "farm-vanessa-smoke-v1", "base": str(client_base),
    }, ensure_ascii=False), encoding="utf-8")
    (run_dir / "source.json").write_text(json.dumps({
        "base": str(client_base), "fixture": str(FIXTURE),
        "fixture_sha256": hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
        "configuration": str(ROOT / "configuration"),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        fixture_session(designer, client_base, run_dir, "Prepare")
        manager_base = work / "manager"
        if not (manager_base / "1Cv8.1CD").is_file():
            _create_base(designer, manager_base, run_dir / "create-manager.log")

        params = _write_params(run_dir, client_base)
        options = (
            "StartFeaturePlayer;ShowMainForm;DisableFirstRunHelper;DisableLoadConfig;"
            f"DisableUserSettingsLoader;DisableLoadTestClientsTable;VAParams={params}"
        )
        print("Открываю Vanessa Automation. При первом запуске 1С спросит разрешение открыть EPF.", flush=True)
        if publish:
            publish(status="running")
        with (run_dir / "manager-process.log").open("w", encoding="utf-8") as process_log:
            result = subprocess.run(
                [
                    str(designer if sys.platform == "win32" else thin_client), "ENTERPRISE", "/F", str(manager_base),
                    "/L", "ru", "/TestManager", *STARTUP_FLAGS, "/Execute", str(epf),
                    "/Out", str(run_dir / "manager.log"), "/C", options,
                ],
                stdout=process_log,
                stderr=subprocess.STDOUT,
                check=False,
                timeout=1200,
            )

        status_path = run_dir / "status.txt"
        if not status_path.is_file():
            raise RuntimeError(
                f"Vanessa не записала статус. Код процесса 1С {result.returncode}. Журналы в {run_dir}"
            )
        status = int(status_path.read_text(encoding="utf-8-sig").strip())
        cases = read_reports(run_dir / "junit")
        if publish:
            publish(cases=cases)
        if status == 0:
            validate_reports(run_dir / "junit")
        print(f"Код Vanessa Automation {status}. Журнал и JUnit в {run_dir}", flush=True)
    finally:
        close_fixture_clients(client_base)
        if (client_base / "farm-smoke-fixtures.bin").exists():
            fixture_session(designer, client_base, run_dir, "Cleanup")
    if publish:
        publish(status="passed" if status == 0 else "failed",
                error="" if status == 0 else f"Vanessa завершилась с кодом {status}.")
    return status



def validate_reports(folder: Path) -> None:
    cases = []
    for path in folder.glob("*.xml"):
        root = ET.parse(path).getroot()
        for suite in root.iter():
            if suite.tag in ("testsuite", "testsuites") and any(
                int(suite.get(key, "0")) for key in ("failures", "errors", "skipped")
            ):
                raise RuntimeError("JUnit содержит ошибку или пропущенный сценарий.")
        if any(root.findall(".//" + tag) for tag in ("failure", "error", "skipped")):
            raise RuntimeError("JUnit содержит ошибку или пропущенный сценарий.")
        cases.extend(root.findall(".//testcase"))
    # Three product examples, four original scenarios and fifteen independent operations.
    if len(cases) != EXPECTED_CASES:
        raise RuntimeError(f"Ожидалось {EXPECTED_CASES} результатов JUnit, получено {len(cases)}.")


def main() -> int:
    """Parse arguments, validate local inputs and run the smoke suite."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--epf", type=Path, default=VANESSA, help="Vanessa Automation Single 1.2.043.47")
    designer, thin_client = platform_defaults()
    parser.add_argument("--designer", type=Path, default=designer, help="исполняемый файл Конфигуратора")
    parser.add_argument("--thin-client", type=Path, default=thin_client, help="исполняемый файл тонкого клиента")
    args = parser.parse_args()

    ui_path = None
    receipt = {"status": "preparing", "cases": [], "total": EXPECTED_CASES, "error": "", "run_dir": ""}
    def publish(**changes):
        receipt.update(changes)
        if ui_path is not None:
            write_ui_result(ui_path, {**receipt, "request_id": ui_path.stem})

    try:
        ui_path = take_ui_request()
        publish()
        for path in (args.epf, args.designer, args.thin_client, FIXTURE):
            if not path.is_file():
                raise RuntimeError(f"Файл не найден {path}")
        with args.epf.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != VANESSA_SHA256:
                raise RuntimeError("Требуется официальный файл Vanessa Automation Single 1.2.043.47.")
        WORK.mkdir(parents=True, exist_ok=True)
        with run_lock(WORK / "run.lock"):
            return _run_suite(args.designer.resolve(), args.thin_client.resolve(), args.epf.resolve(), WORK, publish)
    except (OSError, RuntimeError, ValueError, ET.ParseError, subprocess.TimeoutExpired) as error:
        print(error, file=sys.stderr)
        publish(status="failed", error=str(error))
        return 1


if __name__ == "__main__":
    if Path(sys.executable).stem.lower() == "pythonw":
        WORK.mkdir(parents=True, exist_ok=True)
        with (WORK / "launcher.log").open("a", encoding="utf-8", buffering=1) as log:
            with redirect_stdout(log), redirect_stderr(log):
                raise SystemExit(main())
    raise SystemExit(main())
