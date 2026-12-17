"""Check that the installed package, its metadata and its CLI agree."""
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import _util


ROOT = Path(_util.SCRIPTS).parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PACKAGE = "usage_query_lib"
MODULES = ("query",)


def _run(tmp, args):
    """Exercise package imports from outside the checkout."""
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
    return subprocess.run([sys.executable, *args], cwd=tmp, env=env, capture_output=True,
                          text=True, check=False, timeout=120)


def test_every_module_is_importable_by_name(tmp):
    for name in MODULES:
        r = _run(tmp, ["-m", f"{PACKAGE}.{name}", "--version"])
        assert r.returncode == 0, f"{name} --version exited {r.returncode}: {r.stderr}"


def test_the_module_reports_its_own_version(tmp):
    """Compare the CLI version with the one declared by the module."""
    mod = _util.load(_util.script("query.py"), "contract_version")
    r = _run(tmp, ["-m", f"{PACKAGE}.query", "--version"])
    out = (r.stdout + r.stderr).strip()
    assert out == f"usage_query {mod.__version__}", out


def test_the_module_has_a_main_the_entry_point_can_call(tmp):
    mod = _util.load(_util.script("query.py"), "contract_query")
    main = getattr(mod, "main", None)
    assert callable(main), "query has no callable main()"
    # setuptools console scripts call it with no arguments.
    params = main.__code__.co_argcount - len(main.__defaults__ or ())
    assert params == 0, f"query.main requires {params} positional argument(s)"


def test_declared_console_scripts_resolve(tmp):
    """A typo here ships a wheel whose command does not exist."""
    del tmp
    scripts = PYPROJECT["project"]["scripts"]
    assert scripts, "the wheel declares no commands"
    for command, target in scripts.items():
        module, _, func = target.partition(":")
        path = ROOT / (module.replace(".", os.sep) + ".py")
        assert path.is_file(), f"{command} points at missing module {module}"
        mod = _util.load(str(path), f"entry_{command.replace('-', '_')}")
        assert callable(getattr(mod, func, None)), (
            f"{command} points at {target}, which is not callable")


def test_the_distribution_version_is_the_one_setuptools_reads(tmp):
    del tmp
    attr = PYPROJECT["tool"]["setuptools"]["dynamic"]["version"]["attr"]
    assert attr == "usage_query_lib.__version__", attr
    init = (ROOT / PACKAGE / "__init__.py").read_text(encoding="utf-8")
    found = re.search(r'^__version__\s*=\s*"(\d+\.\d+\.\d+)"', init, re.MULTILINE)
    assert found, f"no SemVer __version__ in {PACKAGE}/__init__.py"
    # Two literals, one release: setuptools reads __init__ and the CLI prints
    # query.py's, so a bump that misses one ships a wheel whose version the
    # installed command denies.
    mod = _util.load(_util.script("query.py"), "contract_version_agreement")
    assert mod.__version__ == found.group(1), (mod.__version__, found.group(1))


def test_the_package_ships_the_query_module(tmp):
    del tmp
    assert PYPROJECT["tool"]["setuptools"]["packages"] == [PACKAGE]
    assert (ROOT / PACKAGE / "query.py").is_file()
    assert (ROOT / PACKAGE / "__init__.py").is_file()


def main():
    return _util.runner(_util.collect(globals()), tmp_prefix="pkgcontract_")


if __name__ == "__main__":
    raise SystemExit(main())
