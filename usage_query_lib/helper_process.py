"""Run a helper whose process group a timeout or a terminating signal kills"""
import ctypes
import os
import signal
import subprocess
import sys
import threading
from contextlib import suppress
from typing import NoReturn

# Default action: end the process. SIGPOLL is Linux's SIGIO, which macOS ignores
TRAPPED = (*(getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGQUIT", "SIGUSR1", "SIGUSR2", "SIGALRM", "SIGVTALRM", "SIGPROF", "SIGXCPU", "SIGPWR", "SIGSTKFLT", "SIGPOLL") if hasattr(signal, name)),
           *range(getattr(signal, "SIGRTMIN", 0), getattr(signal, "SIGRTMAX", -1) + 1))


def _stop(signum: int) -> NoReturn:
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    sys.exit(128 + signum)


def _sigaction(sig: int, new, old) -> None:
    ctypes.CDLL(None).sigaction(sig, new, old)


def run(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    posix, pending, armed = os.name == "posix", [], False

    def trap(signum, _frame):
        if armed:
            _stop(signum)
        pending.append(signum)  # raised now, it would skip the kill or a restore
    traps = TRAPPED if posix and threading.current_thread() is threading.main_thread() else ()
    saved = {}
    try:
        for sig in traps:
            if signal.getsignal(sig) == (signal.default_int_handler if sig == signal.SIGINT else signal.SIG_DFL):
                action = ctypes.create_string_buffer(1024)  # struct sigaction: getsignal misses a C handler
                _sigaction(sig, None, action)
                saved[sig] = signal.signal(sig, trap), action
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=posix) as proc:
            try:
                armed = True
                if pending:
                    signum = pending[0]
                    pending.clear()
                    _stop(signum)
                out, err = proc.communicate(timeout=timeout)
            except BaseException:
                armed = False  # later signals wait for the kill and restore
                if posix:
                    with suppress(ProcessLookupError, PermissionError):  # macOS: EPERM for an all-zombie group
                        os.killpg(proc.pid, signal.SIGKILL)
                else:
                    proc.kill()
                    proc.communicate()
                raise
    finally:
        armed = False
        for sig, (handler, action) in saved.items():
            signal.signal(sig, handler)
            _sigaction(sig, action, None)
        if pending:
            _stop(pending[0])
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def check(name: str, done: subprocess.CompletedProcess) -> None:
    if done.returncode:
        detail = (done.stderr or "").strip().splitlines()
        tail = detail[-1].strip() if detail else ""
        raise RuntimeError(f"{name} failed (exit {done.returncode})" + (f": {tail}" if tail else ""))
