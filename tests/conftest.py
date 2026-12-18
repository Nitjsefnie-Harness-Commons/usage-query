"""Each test's isolated `tmp` directory, the sweep of killed runs' directories, and the skip rule."""
import os
import tempfile
from unittest import mock

import pytest  # pylint: disable=import-error

import _util


@pytest.fixture(scope="session", autouse=True)
def run_dir():
    stdin = os.dup(0)
    with open(os.devnull, "rb") as devnull:
        os.dup2(devnull.fileno(), 0)  # a test's subprocesses inherit it
    try:
        if os.environ.get("PYTEST_XDIST_WORKER", "gw0") == "gw0":  # one sweeper: concurrent Windows sweeps can strand an unmarked directory
            _util.sweep_dead_runs(tempfile.gettempdir())
        with _util.run_directory() as run:
            yield run
    finally:
        os.dup2(stdin, 0)
        os.close(stdin)


@pytest.fixture
def tmp(request, monkeypatch, run_dir):
    """The test's own directory, resolved (macOS /var is /private/var), as HOME and the temp dir."""
    path = os.path.join(run_dir, request.function.__name__)
    os.makedirs(path, exist_ok=True)
    monkeypatch.chdir(_util._PROJECT_ROOT)
    with mock.patch.dict(os.environ, {"HOME": path, "USERPROFILE": path}), mock.patch.object(tempfile, "tempdir", path):  # restores all of os.environ
        yield path


def _stray_skip(report, what):
    xfail = getattr(report, "wasxfail", None)
    if report.skipped or xfail is not None:
        why = report.longrepr[-1] if xfail is None else xfail
        report.outcome, report.longrepr = "failed", f"{what} gave {'a skip' if xfail is None else 'an xpass' if report.passed else 'an xfail'} ({why}); only _util.skip may skip a test"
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
