"""Helpers the tests and tests/conftest.py share: the tool loaded by path, `skip`, the run directory.

Stdlib only and OS-agnostic: these tests run on Linux, macOS and Windows in
CI, and a POSIX-only assumption here would be a platform failure reported as a
test failure.
"""
import glob
import importlib.util
import os
import shutil
import sys
import tempfile
import types
from contextlib import contextmanager, suppress
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(_PROJECT_ROOT / "usage_query_lib")
"""The package directory. The suites load the tool by path rather than by
import so that a broken `__init__` cannot mask a module defect as an
ImportError."""
_PACKAGE = sys.modules.setdefault("usage_query_lib_by_path", types.ModuleType("usage_query_lib_by_path"))
_PACKAGE.__path__ = [SCRIPTS]  # a loaded module's relative imports: this checkout's
URLOPEN = f"{_PACKAGE.__name__}.http_request.urlopen"


def script(name):
    return str(_PROJECT_ROOT / "usage_query_lib" / name)


def load(path, name=None):
    """Import the usage-query module by path without running its CLI block."""
    name = name or ("mod_" + os.path.splitext(os.path.basename(path))[0].replace("-", "_"))
    spec = importlib.util.spec_from_file_location(f"{_PACKAGE.__name__}.{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Skipped(Exception):
    """Raised by a test that cannot hold on this platform."""


def skip(reason):
    """End the running test as skipped, with a reason the log will show."""
    raise Skipped(reason)


_MARKER = "uqtests"  # holds everything the run writes, made once its lock is held: proof the directory is a run's
_LOCKS = load(script("locks.py"), "run_locks")


@contextmanager
def run_directory(parent=None):
    """A test run's directory: marked as this suite's and locked until the run ends or dies."""
    with tempfile.TemporaryDirectory(prefix="usagequerytests_", dir=parent) as run, _LOCKS.own_lock(os.path.join(run, "run"), "test run", wait=0):
        os.mkdir(marked := os.path.join(run, _MARKER))
        try:
            yield os.path.realpath(marked)
        finally:
            shutil.rmtree(marked)  # under the lock: no sweep takes a run that is ending


def sweep_dead_runs(parent):
    """Remove every run directory under `parent` whose run was killed; skip a live or foreign one; one not fully removed stays marked for the next sweep."""
    for marked in glob.glob(os.path.join(glob.escape(parent), "usagequerytests_*", _MARKER)):
        with suppress(OSError):
            with open(os.path.join(os.path.dirname(marked), "run" + _LOCKS.OWN_SUFFIX), "rb+") as lock:  # never created here: a claimed run is being removed
                if not _LOCKS._try_lock(lock.fileno()):
                    continue
                shutil.rmtree(marked)  # the claim: no later sweep takes a run without its marker
            shutil.rmtree(os.path.dirname(marked), ignore_errors=True)
