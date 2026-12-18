"""Check the repository's GitHub Actions workflow definitions."""
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import _util

WORKFLOWS = Path(_util.SCRIPTS).parent / ".github" / "workflows"
CI_GATE = (WORKFLOWS / "ci-gate.yml").read_text(encoding="utf-8")


def step_value(step, key):  # a step's `key: value`, unquoted; shortcut: one-line scalars only
    return (match[1].strip("'\"") if (match := re.search(rf"^\s*{key}: *(\S.*?)\s*(?:\s#.*)?$", step, re.M)) else "")


def test_codeql_analyses_the_python_code_and_the_workflow_files(tmp):
    text = (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8")
    matrix = re.sub(r"#.*", "", "".join(re.findall(r"^\s*matrix:(.*?)^\s*steps:", text, re.M | re.S)))  # `include:` mappings or a language list, block or flow style
    pairs = re.findall(r"(?:^|[{,-])\s*([\w-]+): *['\"]?(\w[\w-]*)", matrix, re.M) + [(key, item) for key, body in re.findall(r"([\w-]+):\s*(\[[^\]{}]*\]|(?:\n\s*-\s*['\"]?\w[\w-]*['\"]?[ \t]*$)+)", matrix, re.M) for item in re.findall(r"\w[\w-]*", body)]
    assert (keys := [key for key in {k for k, _ in pairs} if sorted(v for k, v in pairs if k == key) == ["actions", "python"]]) and len(keys) == 1, pairs
    inits = [(path, step) for path in WORKFLOWS.parent.rglob("*.y*ml") for step in re.split(r"^\s*- (?=\w)", path.read_text(encoding="utf-8"), flags=re.M) if re.search(r"uses: *['\"]?github/codeql-action/init@", step)]
    assert inits and all(step_value(step, "queries") == "security-extended" for _, step in inits), inits
    own = [step_value(step, "languages") for path, step in inits if path.name == "codeql.yml"]
    assert own and all(re.sub(r"\s", "", expr) == "${{matrix.%s}}" % keys[0] for expr in own), (keys, own)


def test_every_job_that_runs_steps_sets_a_timeout_under_the_360_minute_default(tmp):
    for path in sorted(WORKFLOWS.glob("*.yml")):  # a job calling a reusable workflow (`uses:`) cannot set one
        jobs = re.split(r"^  ([\w-]+):\s*$", path.read_text(encoding="utf-8").split("\njobs:\n", 1)[1], flags=re.M)
        missing = [name for name, body in zip(jobs[1::2], jobs[2::2]) if not re.search(r"^    (uses:|timeout-minutes: *([1-9]|[1-9]\d|[12]\d\d|3[0-5]\d) *$)", body, re.M)]
        assert jobs[1:] and not missing, (path.name, missing)


def test_ci_jobs_call_distinct_workflows(tmp):
    jobs = re.split(r"^  ([\w-]+):\s*$", CI_GATE.split("\njobs:\n", 1)[1], flags=re.M)
    calls = {name: match.group(1).strip("'\"") for name, body in zip(jobs[1::2], jobs[2::2]) if (match := re.search(r"^    uses: +(\S+)", body, re.M))}
    assert "secrets" in calls and len(calls) == len(set(calls.values())), calls


def test_aggregate_requires_the_secret_scan(tmp):
    if os.name != "posix" or not shutil.which("bash") or not shutil.which("jq"):
        _util.skip("the Ubuntu aggregate step needs POSIX bash and jq")
    aggregate = CI_GATE.split("\n  aggregate:\n", 1)[1]
    assert re.search(r"^    needs: .*\bsecrets\b", aggregate, re.M)
    block = re.search(r"Fold every leg's result\n(?:.*\n)*?        run: \|\n((?:          .*(?:\n|$)|\n)+)", aggregate)
    assert block, "missing aggregate script"
    script = textwrap.dedent(block.group(1))
    for non_main, docs_only in itertools.product((False, True), repeat=2):
        for result in ("success", "failure", "cancelled", "skipped"):
            needs = {"classify": {"result": "success", "outputs": {"docs_only": str(docs_only).lower()}}, "secrets": {"result": result}}
            env = dict(os.environ, USAGE_QUERY_NEEDS=json.dumps(needs), USAGE_QUERY_NON_MAIN_PUSH=str(non_main).lower(), GITHUB_STEP_SUMMARY="summary")
            run = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp, env=env, capture_output=True, text=True, timeout=30, check=False)
            allowed = result == "success" or (non_main and result == "skipped")
            assert run.returncode == (0 if allowed else 1), (non_main, docs_only, result, run.stdout, run.stderr)


def test_coverage_ratchet_raises_the_floor_to_measured_less_the_gap_and_never_lowers_it(tmp):
    if os.name != "posix" or not shutil.which("bash") or not shutil.which("jq"):
        _util.skip("the Ubuntu ratchet step needs POSIX bash and jq")
    assert (block := re.search(r"Compute the raised floor\n(?:.*\n)*?        run: \|\n((?:          .*(?:\n|$)|\n)+)", (WORKFLOWS / "coverage-ratchet.yml").read_text(encoding="utf-8"))), "missing compute script"
    record, path = '{\n  "schema_version": 1,\n  "gap": %s,\n  "coverage": {\n    "python": {\n      "floor": %s,\n      "measured": %s,\n      "cell": "c"\n    }\n  }\n}\n', Path(tmp, ".github", "ci-thresholds.json")
    path.parent.mkdir()
    for measured, floor, gap, want in (("97.3", "94.5", "1.5", "95.8"), ("97.3", "94.5", "2", "95.3"), ("100.0", "0", "1.5", "98.5"), ("96.0", "94.5", "1.5", None), ("90.0", "94.5", "1.5", None), ("1.0", "0", "1.5", None), ("97", "94.5", "1.5", 1), ("97.3", '"94.5"', "1.5", 1), ("97.3", "94.5", '"1.5"', 1)):
        for name, text in ((path, record % (gap, floor, "96.0")), ("coverage-total.txt", measured + "\n"), ("out", "")):
            Path(tmp, name).write_text(text, encoding="utf-8")
        run = subprocess.run(["bash", "-eo", "pipefail", "-c", textwrap.dedent(block.group(1))], cwd=tmp, env=dict(os.environ, RUNNER_TEMP=tmp, GITHUB_OUTPUT="out"), capture_output=True, text=True, timeout=30, check=False)
        raised = isinstance(want, str)  # a new floor, else None for a kept one or 1 for a refused input
        assert (run.returncode, path.read_text(encoding="utf-8"), "raised=true" in Path(tmp, "out").read_text(encoding="utf-8")) == (int(want == 1), record % ((gap, want, measured) if raised else (gap, floor, "96.0")), raised), (measured, floor, gap, run.stdout, run.stderr)


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "workflows_"))
