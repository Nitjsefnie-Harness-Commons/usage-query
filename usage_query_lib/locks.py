"""Locks usage-query's own runs take one at a time."""
import os
import secrets
import threading
import time
from contextlib import contextmanager, suppress

# Seconds between mtime touches of a held lock, inside each stale age.
LOCK_HEARTBEAT = 5
OWN_SUFFIX = ".usage-query.oslock"

try:
    import msvcrt
except ImportError:
    import fcntl

    def _try_lock(fd):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def _unlock(fd):
        fcntl.flock(fd, fcntl.LOCK_UN)
else:
    def _try_lock(fd):
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except PermissionError:
            return False
        return True

    def _unlock(fd):
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


class LockTimeout(TimeoutError):
    """Still held by someone else at its deadline: nothing was spent."""


@contextmanager
def own_lock(path, what, wait=30):
    """OS lock on `path` + OWN_SUFFIX; it dies with its holder, never stale."""
    fd = os.open(path + OWN_SUFFIX, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + wait
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                raise LockTimeout(f"{what} lock was not acquired within {wait} s: another usage-query run holds it")
            time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


@contextmanager
def heartbeat(*paths, touch=os.utime):
    stop = threading.Event()

    def beat():
        while not stop.wait(LOCK_HEARTBEAT):
            for path in paths:
                with suppress(OSError):
                    touch(path)

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def mkdir_lock(path, stale):
    """Create a lock directory, reclaiming a stale one once; False while held."""
    with suppress(FileExistsError):
        os.mkdir(path)
        return True
    with suppress(FileNotFoundError):
        if time.time() - os.stat(path).st_mtime <= stale:
            return False
        os.rmdir(path)
    try:
        os.mkdir(path)
        return True
    except FileExistsError:
        return False


def _stamp(path):
    """Set an mtime older than any directory made from now on, in even seconds every filesystem keeps exactly."""
    stamp = int(time.time()) // 2 * 2 - 2
    os.utime(path, (stamp, stamp))
    return stamp * 10**9


@contextmanager
def held_dirs(*paths):
    """On exit remove each lock directory only while it is still the one made."""
    made = {}

    def ours(path):
        found = os.stat(path)
        dev, ino, stamp = made[path]
        return (found.st_dev, found.st_ino) == (dev, ino) and found.st_mtime_ns <= stamp

    def touch(path):
        if ours(path):
            made[path] = made[path][:2] + (_stamp(path),)

    try:
        for path in paths:
            with suppress(OSError):
                found = os.stat(path)
                made[path] = found.st_dev, found.st_ino, found.st_mtime_ns
                touch(path)
        if len(made) < len(paths):
            raise FileNotFoundError(f"a lock directory among {paths} was gone before it was held")
        with heartbeat(*paths, touch=touch):
            yield
    finally:
        for path in reversed(made):
            with suppress(OSError):
                if ours(path):
                    os.rmdir(path)


@contextmanager
def exclusive_lock(path, what, wait=30):
    """O_EXCL file reclaimed after 30 s; removed only while it has our nonce."""
    deadline = time.monotonic() + wait
    with own_lock(path, what, wait):
        removed_stale = False
        while True:
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise LockTimeout(f"{what} lock was not acquired within {wait} s") from None
                with suppress(FileNotFoundError):
                    if not removed_stale and time.time() - os.stat(path).st_mtime > 30:
                        os.remove(path)
                        removed_stale = True
                        continue
                    time.sleep(min(0.1, max(0, deadline - time.monotonic())))
        owner = f"{os.getpid()} {time.time()} {secrets.token_hex(8)}\n"
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(owner)
        except BaseException:
            with suppress(OSError):
                os.remove(path)
            raise
        try:
            yield
        finally:
            with suppress(OSError):
                with open(path, encoding="utf-8") as stream:
                    ours = stream.read() == owner
                if ours:
                    os.remove(path)
