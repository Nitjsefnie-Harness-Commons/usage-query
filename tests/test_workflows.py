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


def test_codeql_analyses_the_python_code_and_the_workflow_files(tmp):
    text = (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8")
    assert (languages := sorted(re.findall(r"^ *- language: (\S+)$", text, re.M))) == ["actions", "python"], languages
    assert "languages: ${{ matrix.language }}" in text and "queries: security-extended" in text


def test_every_job_that_runs_steps_sets_a_timeout_under_the_360_minute_default(tmp):
    for path in sorted(WORKFLOWS.glob("*.yml")):  # a job calling a reusable workflow (`uses:`) cannot set one
        jobs = re.split(r"^  ([\w-]+):\s*$", path.read_text(encoding="utf-8").split("\njobs:\n", 1)[1], flags=re.M)
        missing = [name for name, body in zip(jobs[1::2], jobs[2::2]) if not re.search(r"^    (uses:|timeout-minutes: *([1-9]|[1-9]\d|[12]\d\d|3[0-5]\d) *$)", body, re.M)]
        assert jobs[1:] and not missing, (path.name, missing)


def test_ci_jobs_call_distinct_workflows(tmp):
    jobs = re.split(r"^  ([\w-]+):\s*$", CI_GATE.split("\njobs:\n", 1)[1], flags=re.M)
    calls = {name: match.group(1).strip("'\"") for name, body in zip(jobs[1::2], jobs[2::2])
             if (match := re.search(r"^    uses: +(\S+)", body, re.M))}
    assert "secrets" in calls and len(calls) == len(set(calls.values())), calls


def test_aggregate_requires_the_secret_scan(tmp):
    if os.name != "posix" or not shutil.which("bash") or not shutil.which("jq"):
        _util.skip("the Ubuntu aggregate step needs POSIX bash and jq")
    aggregate = CI_GATE.split("\n  aggregate:\n", 1)[1]
    assert re.search(r"^    needs: .*\bsecrets\b", aggregate, re.M)
    block = re.search(r"^        run: \|\n((?:          .*(?:\n|$)|\n)+)", aggregate, re.M)
    assert block, "missing aggregate script"
    script = textwrap.dedent(block.group(1))
    for non_main, docs_only in itertools.product((False, True), repeat=2):
        for result in ("success", "failure", "cancelled", "skipped"):
            needs = {"classify": {"result": "success", "outputs": {"docs_only": str(docs_only).lower()}}, "secrets": {"result": result}}
            env = dict(os.environ, NEEDS=json.dumps(needs), NON_MAIN_PUSH=str(non_main).lower(), GITHUB_STEP_SUMMARY="summary")
            run = subprocess.run(["bash", "-eo", "pipefail", "-c", script], cwd=tmp, env=env,
                                 capture_output=True, text=True, timeout=30, check=False)
            allowed = result == "success" or (non_main and result == "skipped")
            assert run.returncode == (0 if allowed else 1), (non_main, docs_only, result, run.stdout, run.stderr)


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "workflows_"))
