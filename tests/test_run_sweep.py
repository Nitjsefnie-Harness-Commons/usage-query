"""A killed run's directory is removed by the next session; a live, unmarked or unremovable one is kept."""
import os
import subprocess
import sys
from unittest import mock

import _util

RUN = "import sys, _util\nwith _util.run_directory(sys.argv[1]) as run:\n    print(run, flush=True)\n    sys.stdin.read()\n"


def test_sweep_removes_only_killed_runs(tmp):
    unremovable, killed, live = runs = [subprocess.Popen([sys.executable, "-c", RUN, tmp], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": os.path.dirname(os.path.abspath(__file__))}, text=True) for _ in range(3)]
    dirs = [os.path.basename(run.stdout.readline().strip()) for run in runs]
    os.mkdir(os.path.join(tmp, "usagequerytests_unmarked"))
    for run in (unremovable, killed):
        run.kill()
        run.wait()
        with mock.patch.object(os, "unlink", side_effect=PermissionError("still open") if run is unremovable else os.unlink):  # shutil.rmtree's file removal
            _util.sweep_dead_runs(tmp)
    assert sorted(os.listdir(tmp)) == sorted([dirs[0], dirs[2], "usagequerytests_unmarked"])
    live.communicate("")
    assert sorted(os.listdir(tmp)) == sorted([dirs[0], "usagequerytests_unmarked"]), "a finished run removes its own directory"
