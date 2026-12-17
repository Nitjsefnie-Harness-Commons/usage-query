"""Run a helper whose process group a timeout or a terminating signal kills"""
import os
import signal
import subprocess
import sys
import threading
from contextlib import suppress

# Default action ends the process on Linux and macOS; fault signals are ours
TRAPPED = tuple(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT", "SIGUSR1", "SIGUSR2", "SIGALRM", "SIGVTALRM", "SIGPROF", "SIGXCPU") if hasattr(signal, name))


def _stop(signum: int):
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    sys.exit(128 + signum)


def run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    posix, pending, armed = os.name == "posix", [], False

    def trap(signum, _frame):
        if armed:
            _stop(signum)
        pending.append(signum)  # raised inside Popen it would skip the group kill
    traps = TRAPPED if posix and threading.current_thread() is threading.main_thread() else ()
    saved = {sig: signal.signal(sig, trap) for sig in traps
             if signal.getsignal(sig) == (signal.default_int_handler if sig == signal.SIGINT else signal.SIG_DFL)}
    try:
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=posix) as proc:
            try:
                armed = True
                if pending:
                    _stop(pending[0])
                out, err = proc.communicate(timeout=timeout)
            except BaseException:
                if posix:
                    with suppress(ProcessLookupError, PermissionError):  # macOS: EPERM for an all-zombie group
                        os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
                    proc.communicate()
                raise
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, handler)
        if pending and not armed:  # Popen failed
            _stop(pending[0])
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)
