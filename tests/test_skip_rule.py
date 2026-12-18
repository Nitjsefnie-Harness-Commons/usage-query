"""Only `_util.skip` skips a test: any other skip or xfail fails it."""
import os
import subprocess
import sys

CASES = """import pytest
import _util


def test_util_skip(tmp):
    _util.skip("not on this platform")


def test_pytest_skip(tmp):
    pytest.skip("a stray skip")


@pytest.mark.skip(reason="marked")
def test_marked(tmp):
    pass


@pytest.mark.xfail(reason="expected")
def test_xfail(tmp):
    assert False
"""


def test_only_util_skip_skips(tmp):
    with open(os.path.join(tmp, "test_cases.py"), "w", encoding="utf-8") as cases:
        cases.write(CASES)
    env = {**os.environ, "PYTHONPATH": os.path.dirname(os.path.abspath(__file__))}
    run = subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "conftest", "-rfEs", "test_cases.py"], cwd=tmp, env=env, capture_output=True, text=True, check=False)
    out = run.stdout
    assert run.returncode == 1 and "SKIPPED [1] test_cases.py:5: not on this platform" in out, out
    for name in ("test_pytest_skip", "test_xfail"):
        assert f"FAILED test_cases.py::{name} - " in out, out
    assert "ERROR test_cases.py::test_marked - " in out and "2 failed, 1 skipped, 1 error" in out, out
