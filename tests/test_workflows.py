import re
import sys
from pathlib import Path

import _util

WORKFLOWS = Path(_util.SCRIPTS).parent / ".github" / "workflows"


def test_codeql_analyses_the_python_code_and_the_workflow_files(tmp):
    text = (WORKFLOWS / "codeql.yml").read_text(encoding="utf-8")
    assert (languages := sorted(re.findall(r"^ *- language: (\S+)$", text, re.M))) == ["actions", "python"], languages
    assert "languages: ${{ matrix.language }}" in text and "queries: security-extended" in text


def test_every_job_that_runs_steps_sets_a_timeout_under_the_360_minute_default(tmp):
    for path in sorted(WORKFLOWS.glob("*.yml")):  # a job calling a reusable workflow (`uses:`) cannot set one
        jobs = re.split(r"^  ([\w-]+):\s*$", path.read_text(encoding="utf-8").split("\njobs:\n", 1)[1], flags=re.M)
        missing = [name for name, body in zip(jobs[1::2], jobs[2::2]) if not re.search(r"^    (uses:|timeout-minutes: *([1-9]|[1-9]\d|[12]\d\d|3[0-5]\d) *$)", body, re.M)]
        assert jobs[1:] and not missing, (path.name, missing)


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "workflows_"))
