"""Shared helpers for the usage-query suites.

Not a suite itself -- run_tests.py only loads `test_*.py`.

Stdlib only and OS-agnostic: these suites run on Linux, macOS and Windows in
CI, and a POSIX-only assumption here would be a platform failure reported as a
test failure.
"""
import importlib.util
import os
import sys
import tempfile
import traceback
import types
from pathlib import Path
from unittest import mock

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
    name = name or ("mod_" + os.path.splitext(os.path.basename(path))[0]
                    .replace("-", "_"))
    spec = importlib.util.spec_from_file_location(f"{_PACKAGE.__name__}.{name}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Skipped(Exception):
    """Raised by a test that cannot hold on this platform."""


def skip(reason):
    """End the running test as skipped, with a reason the log will show."""
    raise Skipped(reason)


def _assertion_site(exc):
    """`file:line: source` of the assert that failed, for bare asserts."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{os.path.basename(last.filename)}:{last.lineno}: {last.line}"


def runner(tests, tmp_prefix="usagequerytests_"):
    """Shared main(): run every callable, print PASS/FAIL, return exit code.

    Each test takes one argument: an isolated temp dir, handed over fully
    resolved -- macOS resolves /var to /private/var, and a suite comparing a
    path it was given against a path the code produced would otherwise see two
    spellings of the same directory and call them different.
    """
    failed = []
    skipped = []
    with tempfile.TemporaryDirectory(prefix=tmp_prefix) as tmp:
        tmp = os.path.realpath(tmp)
        for t in tests:
            d = os.path.join(tmp, t.__name__)
            os.makedirs(d, exist_ok=True)
            try:
                with mock.patch.dict(os.environ, {"HOME": d, "USERPROFILE": d}), mock.patch.object(tempfile, "tempdir", d):
                    t(d)
                print(f"  PASS  {t.__name__}")
            except Skipped as e:
                skipped.append(t.__name__)
                print(f"  SKIP  {t.__name__}: {e}")
            except AssertionError as e:
                failed.append(t.__name__)
                # A bare `assert x == y` carries no message, which on a
                # platform you cannot run locally leaves nothing to go on.
                detail = str(e) or _assertion_site(e)
                print(f"  FAIL  {t.__name__}: {detail}")
            except Exception as e:  # noqa: BLE001
                failed.append(t.__name__)
                print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
    passed = len(tests) - len(failed) - len(skipped)
    summary = f"\n{passed}/{len(tests)} passed"
    if skipped:
        summary += f", {len(skipped)} skipped"
    print(summary)
    return 1 if failed else 0


def collect(namespace):
    return [v for k, v in sorted(namespace.items())
            if k.startswith("test_") and callable(v)]
