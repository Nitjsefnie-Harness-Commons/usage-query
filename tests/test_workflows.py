"""Check the repository's GitHub Actions workflow definitions."""
import itertools
import json
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import _util

WORKFLOWS = Path(_util.SCRIPTS).parent / ".github" / "workflows"
CI_GATE = (WORKFLOWS / "ci-gate.yml").read_text(encoding="utf-8")


def step_value(step, key):  # a step's `key: value`, unquoted; shortcut: one-line scalars only
    return (match[1].strip("'\"") if (match := re.search(rf"^\s*{key}: *(\S.*?)\s*(?:\s#.*)?$", step, re.M)) else "")


def jobs_of(text):
    parts = re.split(r"^  ([\w-]+):\s*$", text.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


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
        jobs = jobs_of(path.read_text(encoding="utf-8"))
        missing = [name for name, body in jobs.items() if not re.search(r"^    (uses:|timeout-minutes: *([1-9]|[1-9]\d|[12]\d\d|3[0-5]\d) *$)", body, re.M)]
        assert jobs and not missing, (path.name, missing)


def test_ci_jobs_call_distinct_workflows_and_a_blocking_scheduled_secret_scan(tmp):
    calls = {name: match.group(1).strip("'\"") for name, body in jobs_of(CI_GATE).items() if (match := re.search(r"^    uses: +(\S+)", body, re.M))}
    assert "secrets" in calls and len(calls) == len(set(calls.values())), calls
    called = (WORKFLOWS / Path(calls["secrets"]).name).read_text(encoding="utf-8")
    scans = [("".join(re.findall(r"^    \S.*\n", job, re.M)), step) for job in jobs_of(called).values() for step in re.split(r"^\s*- (?=\w)", job, flags=re.M)[1:] if step_value(step, "uses").startswith("Nitjsefnie-Actions/secret-scan@")]
    assert any(all(not step_value(keys, "if") and step_value(keys, "continue-on-error") in ("", "false") for keys in pair) for pair in scans), (calls["secrets"], scans)
    assert re.search(r"^  schedule:", called, re.M), calls["secrets"]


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


# GitHub as the wait step sees it: line N of `polls` answers poll N, and each sleep is an hour on bash's own clock.
FAKES = r"""poll=1
sleep() { SECONDS=$((poll * 3600)); poll=$((poll + 1)); [ "$poll" -le "$POLLS" ] || exit 9; }
git() { echo f00d; }
gh() { case "$*" in *check-runs*) sed -n "${poll}p" polls ;; */actions/jobs/5*) echo "$JOB" ;; */actions/runs/7*) echo "$RUN" ;; esac | jq -r "${@: -1}"; }
"""


def check(name, conclusion, job):
    return {"name": name, "status": "completed" if conclusion else "queued", "conclusion": conclusion, "html_url": f"https://github.com/o/r/actions/runs/7/job/{job}"}


def test_the_wait_outlasts_a_job_no_runner_took_but_no_real_failure(tmp):
    if os.name != "posix" or not shutil.which("bash") or not shutil.which("jq"):
        _util.skip("the Ubuntu wait step needs POSIX bash and jq")
    cell, fold, idle = check("cell", "cancelled", 5), check("aggregate", "failure", 6), {"runner_name": "", "steps": []}
    again, green = [check("cell", None, 8)], [check("cell", "success", 8), check("aggregate", "success", 9)]
    for job, run, polls, code in (  # 9: still waiting after the last poll
            (idle, "failure", [[cell, fold], again, again, again, green], 0), (idle, "failure", [[cell, fold]], 9),
            (idle, "failure", [[cell, fold, check("lint", "failure", 10)]], 1), (idle, "failure", [[check("lint", "failure", 10), *again]], 1),
            (idle, "cancelled", [[cell, fold]], 1), ({**idle, "runner_name": "hosted"}, "failure", [[cell, fold]], 1), (idle, "failure", [[fold]], 1)):
        for name in ("tag.yml", "release.yml"):
            Path(tmp, "polls").write_text("".join(json.dumps({"check_runs": rows}) + "\n" for rows in polls), encoding="utf-8")
            step = (WORKFLOWS / name).read_text(encoding="utf-8").split("- name: Wait for the other ", 1)[1]
            script = textwrap.dedent(re.search(r"run: \|\n((?: {10}.*\n|\n)+)", step)[1])
            env = {**os.environ, "USAGE_QUERY_REPO": "o/r", "USAGE_QUERY_SHA": "f00d", "USAGE_QUERY_SELF": "version", "USAGE_QUERY_SKIP": "verify tag", "POLLS": str(len(polls)), "JOB": json.dumps(job), "RUN": json.dumps({"conclusion": run})}
            done = subprocess.run(["bash", "-e", "-c", FAKES + script], cwd=tmp, env=env, capture_output=True, text=True, timeout=30, check=False)
            assert done.returncode == code, (run, polls, done.stdout, done.stderr)
            assert code != 9 or "gh run rerun 7 --failed --repo o/r" in done.stdout, done.stdout
