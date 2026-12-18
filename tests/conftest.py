"""Each test's isolated `tmp` directory and the skip rule, as tests/_util.py's runner gave them."""
import os
import tempfile
from pathlib import Path
from unittest import mock

import pytest  # pylint: disable=import-error

import _util

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session", autouse=True)
def run_dir():
    stdin = os.dup(0)
    devnull = os.open(os.devnull, os.O_RDONLY)
    os.dup2(devnull, 0)  # a test's subprocesses inherit it
    os.close(devnull)
    try:
        with tempfile.TemporaryDirectory(prefix="usagequerytests_") as run:
            yield os.path.realpath(run)
    finally:
        os.dup2(stdin, 0)
        os.close(stdin)


@pytest.fixture
def tmp(request, monkeypatch, run_dir):
    """The test's own directory, resolved (macOS /var is /private/var), as HOME and the temp dir."""
    path = os.path.join(run_dir, request.function.__name__)
    os.makedirs(path, exist_ok=True)
    monkeypatch.chdir(ROOT)
    with mock.patch.dict(os.environ, {"HOME": path, "USERPROFILE": path}), mock.patch.object(tempfile, "tempdir", path):  # restores all of os.environ
        yield path


def _stray_skip(report, what):
    xfail = getattr(report, "wasxfail", None)
    if report.skipped or xfail is not None:
        why = report.longrepr[-1] if xfail is None else xfail
        report.outcome, report.longrepr = "failed", f"{what} gave {'a skip' if xfail is None else 'an xfail'} ({why}); only _util.skip may skip a test"
        vars(report).pop("wasxfail", None)
    return report


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    report = yield
    if call.excinfo is None or not call.excinfo.errisinstance(_util.Skipped):
        return _stray_skip(report, f"its {call.when}")
    path, line = item.reportinfo()[:2]
    report.outcome, report.longrepr = "skipped", (os.fspath(path), (line or 0) + 1, f"Skipped: {call.excinfo.value}")
    return report


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_make_collect_report(collector):
    return _stray_skip((yield), f"collecting {collector.nodeid}")
