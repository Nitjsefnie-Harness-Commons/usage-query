"""Optional OpenRouter helper execution and public balance output."""
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from unittest import mock

import _util

BALANCE = {"total_credits": 170.0, "total_usage": 166.6, "balance": 3.36}
SPAWNER = ("import os, subprocess, sys, time\n"  # hangs; its child ignores SIGTERM, writes its pid to `started` and holds none of the helper's pipes (a killed helper's reader would wait on them)
           "subprocess.Popen([sys.executable, '-c', \"import os, signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open(sys.argv[1] + '/started', 'w').write(str(os.getpid())); time.sleep(120)\", os.path.dirname(os.path.abspath(__file__))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
           "time.sleep(120)\n")


def setup(tmp, source=None):
    mod = _util.load(_util.script("query.py"))
    helper = Path(tmp) / ".agent-bundle" / "scripts" / "openrouter_key.py"
    if source is not None:
        helper.parent.mkdir(parents=True)
        helper.write_text(source, encoding="utf-8")
    return mod, helper


def run(mod, *flags):
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(mod, "query_claude", return_value={}), redirect_stdout(out), redirect_stderr(err):
        rc = mod.main(["--claude", *flags])
    return rc, out.getvalue(), err.getvalue()


def test_absent_script_is_silent_and_never_spawned(tmp):
    mod, helper = setup(tmp)
    assert not helper.exists()
    with mock.patch("subprocess.Popen", side_effect=AssertionError("absent script spawned")):
        rc, raw, err = run(mod, "--json")
        assert rc == 0 and err == ""
        assert json.loads(raw) == {"usage": {"claude": {}}, "errors": {}, "unconfigured": {}}
        assert run(mod) == (0, "", "")


def test_present_script_reports_exact_object_and_text_balance(tmp):
    mod, helper = setup(tmp, "import json, sys\n" "assert sys.argv[1:] == ['credits', '--json']\n" f"print(json.dumps({BALANCE!r}))\n")
    with ThreadPoolExecutor(1) as pool:  # off the main thread, where no signal can be trapped
        rc, raw, err = pool.submit(run, mod, "--json").result()
    got = json.loads(raw)
    assert rc == 0 and err == "" and got.get("openrouter") == BALANCE and set(got["usage"]) == {"claude"}, (rc, raw, err)
    assert run(mod) == (0, "OpenRouter balance $3.36\n", "")
    assert Path(mod.helper_process.__file__).samefile(_util.script("helper_process.py")), "not this checkout's helper_process"
    for reply, expected, shown in (('{"balance": NaN}', {"balance": None}, "unavailable"), ('{"balance": -Infinity}', {"balance": None}, "unavailable"), ('{"balance": 1, "other": [1e999]}', {"balance": 1, "other": None}, "$1.00")):
        helper.write_text(f"print('{reply}')\n", encoding="utf-8")
        rc, raw, _ = run(mod, "--json")
        assert (rc, json.loads(raw)) == (0, {"usage": {"claude": {}}, "errors": {}, "unconfigured": {}, "openrouter": expected}), raw
        assert run(mod) == (0, f"OpenRouter balance {shown}\n", ""), reply


def test_present_failing_script_records_one_error(tmp):
    mod, _ = setup(tmp, "import sys\nsys.stderr.write('first line\\nrefused key\\n')\nsys.exit(7)\n")
    rc, raw, err = run(mod, "--json")
    got = json.loads(raw)
    assert rc == 1 and err == "" and "openrouter" not in got, raw
    assert set(got["errors"]) == {"openrouter"} and "7" in got["errors"]["openrouter"]
    assert "refused key" in got["errors"]["openrouter"] and "first line" not in got["errors"]["openrouter"]
    rc, text, err = run(mod)
    assert rc == 1 and text == "" and "OpenRouter: ERROR" in err
    assert run(mod, "--quiet") == (1, "", "")


def wait_for_start(helper):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with suppress(OSError, ValueError):
            return int((helper.parent / "started").read_text())
        time.sleep(0.05)
    return None


def alive(pid):
    try:
        os.kill(pid, 0)
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] not in "ZX"  # a zombie no ancestor reaped is dead, as is one being removed
    except ProcessLookupError:
        return False
    except OSError:  # no /proc here, where os.kill's answer stands; with /proc, the pid was reaped since os.kill
        return not Path("/proc/self").exists()


def assert_child_stopped(helper):
    assert (pid := wait_for_start(helper)), "the helper's child never started"
    deadline = time.monotonic() + 30
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid), "the helper's child outlived it"


def test_timeout_stops_the_helper_and_its_children_and_keeps_usage(tmp):
    mod, helper = setup(tmp, SPAWNER)
    real = subprocess.Popen.communicate

    def communicate(proc, **kwargs):  # the timeout clock starts only once the child runs
        wait_for_start(helper)
        return real(proc, **kwargs)
    with mock.patch.object(mod, "TIMEOUT", 2), mock.patch.object(subprocess.Popen, "communicate", communicate):
        start = time.monotonic()
        rc, raw, _ = run(mod, "--json")
    got, elapsed = json.loads(raw), time.monotonic() - start
    assert rc == 1 and got["usage"] == {"claude": {}} and "openrouter" not in got and elapsed < 55, (elapsed, raw)
    assert set(got["errors"]) == {"openrouter"} and "TimeoutExpired" in got["errors"]["openrouter"]
    if os.name == "posix":
        assert_child_stopped(helper)
    else:  # Windows has no process group to kill: only the helper is stopped, so its child is stopped here (TerminateProcess)
        os.kill(wait_for_start(helper), signal.SIGTERM)


def signal_once_started(helper, sig, ended):
    wait_for_start(helper)
    if not ended.is_set():  # also when the child never started, so the run ends and assert_child_stopped says so
        os.kill(os.getpid(), sig)


def test_interrupt_or_terminating_signal_stops_the_helper_and_its_children(tmp):
    if os.name != "posix":
        _util.skip("signalling this process is POSIX-only")
    mod, helper = setup(tmp, SPAWNER)
    mod.TIMEOUT = 60  # beyond signal_once_started's deadline, so a slow start is never mistaken for the helper timing out
    for sig, raised in ((signal.SIGINT, KeyboardInterrupt), (signal.SIGTERM, SystemExit), (signal.SIGHUP, SystemExit), (signal.SIGQUIT, SystemExit), (signal.SIGUSR1, SystemExit), *((getattr(signal, name), SystemExit) for name in ("SIGPWR", "SIGSTKFLT", "SIGPOLL", "SIGRTMIN", "SIGRTMAX") if hasattr(signal, name))):
        (helper.parent / "started").unlink(missing_ok=True)
        inherited = signal.signal(sig, signal.default_int_handler if raised is KeyboardInterrupt else signal.SIG_DFL)  # as the interpreter sets it, also when this run inherited it ignored
        (sender := threading.Thread(target=signal_once_started, args=(helper, sig, ended := threading.Event()))).start()
        try:
            run(mod)
            raise AssertionError(f"{sig!r} did not end the query")
        except raised as stop:  # a trapped signal other than SIGINT exits 128 + signum, as the untrapped signal would
            assert raised is KeyboardInterrupt or (stop.code, signal.getsignal(sig)) == (128 + sig, signal.SIG_DFL), (sig, stop)
        finally:
            ended.set()
            sender.join()
            signal.signal(sig, inherited)
        assert_child_stopped(helper)


def test_signals_before_the_group_kill_is_armed_or_while_it_runs_still_stop_the_helper(tmp):
    if os.name != "posix":
        _util.skip("signalling this process is POSIX-only")
    mod, helper = setup(tmp, SPAWNER)
    real, real_killpg, sent, killed = os.read, os.killpg, [], []

    def read(fd, size):  # Popen's first read returns once the helper has exec'd, before Popen returns and the group kill is armed
        data = real(fd, size)
        if not sent:
            sent.append(wait_for_start(helper))
            os.kill(os.getpid(), signal.SIGTERM)
        return data

    def killpg(pgid, sig):  # a second signal while the first is handled, which must not skip this kill
        os.kill(os.getpid(), signal.SIGUSR1)
        killed.append(real_killpg(pgid, sig))
    with mock.patch.object(os, "read", read), mock.patch.object(os, "killpg", killpg):
        try:
            run(mod)
            raise AssertionError("SIGTERM did not end the query")
        except SystemExit as stop:  # the second signal, raised once the kill and the restore are done
            assert (stop.code, killed, signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGUSR1)) == (128 + signal.SIGUSR1, [None], signal.SIG_DFL, signal.SIG_DFL), (stop, killed)
    assert_child_stopped(helper)


def test_a_held_signal_waits_for_every_restore_and_dispositions_set_elsewhere_are_kept(tmp):
    if os.name != "posix":
        _util.skip("signalling this process is POSIX-only")
    mod, _ = setup(tmp, "")
    real, real_signal, got, original = subprocess.Popen.communicate, signal.signal, [], {sig: signal.getsignal(sig) for sig in mod.helper_process.TRAPPED}
    before = original | {signal.SIGINT: signal.default_int_handler, signal.SIGUSR1: signal.SIG_DFL, signal.SIGUSR2: signal.SIG_DFL, signal.SIGHUP: signal.SIG_IGN, signal.SIGTERM: lambda signum, _frame: got.append(signum)}  # SIGINT, SIGUSR1 and SIGUSR2 as the interpreter sets them, also when this run inherited them ignored

    def popen(*_args, **_kwargs):  # SIGUSR1 while the helper starts, which then fails
        os.kill(os.getpid(), signal.SIGUSR1)
        raise OSError("the helper did not start")

    def communicate(proc, **kwargs):  # signals this process ignores or handles itself, while the group kill is armed
        os.kill(os.getpid(), signal.SIGHUP)
        os.kill(os.getpid(), signal.SIGTERM)
        return real(proc, **kwargs)

    def restore(sig, handler):  # SIGUSR1 as SIGINT's disposition is restored, its own still trapped
        if handler is signal.default_int_handler:
            os.kill(os.getpid(), signal.SIGUSR1)
        return real_signal(sig, handler)
    try:
        for sig in (signal.SIGINT, signal.SIGUSR1, signal.SIGUSR2, signal.SIGHUP, signal.SIGTERM):
            real_signal(sig, before[sig])
        for target, name, fake, restoring, sent in ((subprocess, "Popen", popen, real_signal, []), (subprocess.Popen, "communicate", communicate, restore, [signal.SIGTERM])):
            try:
                with mock.patch.object(target, name, fake), mock.patch.object(signal, "signal", restoring):
                    mod.query_openrouter()
                raise AssertionError(f"SIGUSR1 did not end the query with {name} faked")
            except SystemExit as stop:
                assert (stop.code, got, {sig: signal.getsignal(sig) for sig in before}) == (128 + signal.SIGUSR1, sent, before), (name, stop, got)
        with mock.patch.object(signal, "signal", lambda sig, handler: real_signal(sig, handler if sig != signal.SIGUSR2 or handler is before[sig] else None)), suppress(TypeError):  # signal.signal refuses SIGUSR2's trap
            mod.query_openrouter()
        assert {sig: signal.getsignal(sig) for sig in before} == before, "a trap set before the refused one was left in place"
    finally:
        for sig, handler in original.items():
            real_signal(sig, handler)


def test_a_group_already_gone_at_the_kill_still_ends_the_query_in_its_timeout_or_interrupt(tmp):
    if os.name != "posix":
        _util.skip("process groups are POSIX-only")
    mod, _ = setup(tmp, "import time\ntime.sleep(5)\n")  # short, so a run that skips the kill leaves no helper for long
    killed = []
    for error, ending in ((ProcessLookupError, KeyboardInterrupt), (PermissionError, KeyboardInterrupt), (ProcessLookupError, subprocess.TimeoutExpired("helper", 5)), (PermissionError, subprocess.TimeoutExpired("helper", 5))):
        def killpg(pgid, sig, error=error, real=os.killpg):  # the kill finds the group gone, as macOS answers (EPERM) for an all-zombie one
            killed.append(real(pgid, sig) or os.waitpid(pgid, 0)[0])  # reaped here, as after an interrupt Popen waits only 0.25 s for it
            raise error
        with mock.patch.object(os, "killpg", killpg), mock.patch.object(subprocess.Popen, "communicate", side_effect=ending), suppress(KeyboardInterrupt):
            assert "TimeoutExpired" in json.loads(run(mod, "--json")[1])["errors"]["openrouter"], error  # or the interrupt propagates
    assert len(killed) == 4, killed


def test_a_handler_installed_from_c_survives_the_helper(tmp):
    if os.name != "posix":
        _util.skip("faulthandler.register is POSIX-only")
    setup(tmp, "print('{\"balance\": 1}')\n")
    code = "import faulthandler, os, signal\nfrom usage_query_lib import query\nsigs, log = (signal.SIGUSR1, signal.SIGINT), open('dumps', 'w')\nsignal.signal(sigs[0], signal.SIG_DFL), signal.signal(sigs[1], signal.default_int_handler)\n[faulthandler.register(sig, file=log) for sig in sigs]\nassert query.query_openrouter() == {'balance': 1}\n[os.kill(os.getpid(), sig) for sig in sigs]\n"  # both signals set, not inherited ignored, so the helper run traps them
    done = subprocess.run([sys.executable, "-c", code], cwd=tmp, env=dict(os.environ, PYTHONPATH=str(_util._PROJECT_ROOT)), capture_output=True, text=True, check=False, timeout=60)
    assert done.returncode == 0 and (Path(tmp) / "dumps").read_text().count("most recent call first") == 2, done


def test_invalid_json_or_balance_is_an_error(tmp):
    for name, source in (("invalid", "print('not json')\n"), ("missing", "print('{}')\n"), ("wrong", "print('{\"balance\":\"invalid\"}')\n")):
        (home := Path(tmp) / name).mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            mod, _ = setup(str(home), source)
            rc, raw, _ = run(mod, "--json")
        got = json.loads(raw)
        assert rc == 1 and got["usage"] == {"claude": {}} and "openrouter" not in got, raw
        assert set(got["errors"]) == {"openrouter"}
