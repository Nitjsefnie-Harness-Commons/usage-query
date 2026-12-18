"""A killed run's directory is removed by the next session; a live or unmarked one is kept, an unremovable one retried."""
import os
import subprocess
import sys
from unittest import mock

import _util

RUN = "import sys, _util\nwith _util.run_directory(sys.argv[1]) as run:\n    print(run, flush=True)\n    sys.stdin.read()\n"


def test_sweep_removes_only_killed_runs(tmp):
    env = {**os.environ, "PYTHONPATH": os.path.dirname(os.path.abspath(__file__))}
    runs = [subprocess.Popen([sys.executable, "-c", RUN, tmp], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True) for _ in range(3)]
    dirs = [os.path.basename(os.path.dirname(run.stdout.readline().strip())) for run in runs]
    os.makedirs(os.path.join(tmp, "usagequerytests_unmarked"))
    open(os.path.join(tmp, "usagequerytests_unmarked", "run.usage-query.oslock"), "x", encoding="utf-8").close()  # free: only the marker check keeps it
    for run in runs[:2]:
        run.kill()
        run.communicate()
    with mock.patch.object(os, "rmdir", side_effect=PermissionError("still open")):  # shutil.rmtree's directory removal
        _util.sweep_dead_runs(tmp)
    assert sorted(os.listdir(tmp)) == sorted([*dirs, "usagequerytests_unmarked"])
    _util.sweep_dead_runs(tmp)
    assert sorted(os.listdir(tmp)) == sorted([dirs[2], "usagequerytests_unmarked"]), "a run left unremoved stays marked for the next"
    runs[2].communicate("")
    assert os.listdir(tmp) == ["usagequerytests_unmarked"], "a finished run removes its own directory"
