"""usage-query's own runs hold a lock one at a time and release only what they still hold."""
import errno
import itertools
import os
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path
from unittest import mock

import _util
from test_refresh_coordination import WAIT, aged_then_touched, contend, fake_clock, started
from test_usage_query_oauth import _write_codex_auth, _write_kimi_cred

QUERY = _util.script("query.py")


def claude_home(tmp, name):
    mod = _util.load(QUERY, name)
    mod.CLAUDE_CRED = os.path.join(tmp, ".credentials.json")
    os.makedirs(os.path.join(tmp, "accounts"), exist_ok=True)
    return mod, os.path.join(tmp, "accounts", ".lock"), os.path.join(tmp, ".storage-write.lock")


def test_the_lock_module_is_this_checkouts(tmp):
    assert Path(_util.load(QUERY, "locks_origin").locks.__file__).samefile(_util.script("locks.py"))


def most_holders_reclaiming(path, take, remove):
    """(most holders at once, errors) of two `take()` runs that both find `path` stale."""
    real_stat, real_remove, both_stale, entered = os.stat, getattr(os, remove), threading.Barrier(2), threading.Event()
    removes, count, guard = itertools.count(), [0, 0], threading.Lock()

    def stat(target, *args, **kwargs):
        found = real_stat(target, *args, **kwargs)
        if os.fspath(target) == path:
            with suppress(threading.BrokenBarrierError):
                both_stale.wait(0.5)  # contenders taking turns never meet here
        return found

    def removing(target, *args, **kwargs):
        if os.fspath(target) == path and next(removes):
            entered.wait(2)  # a second reclaimer runs once the first one holds the lock
        return real_remove(target, *args, **kwargs)

    def hold():
        with take():
            with guard:
                count[0] += 1
                count[1] = max(count)
            entered.set()
            time.sleep(0.3)
            with guard:
                count[0] -= 1
    with mock.patch.object(os, "stat", side_effect=stat), mock.patch.object(os, remove, side_effect=removing):
        _, errors = contend(hold)
    return count[1], errors


def test_two_runs_reclaiming_one_stale_lock_hold_it_one_at_a_time(tmp):
    mod, lock, storage = claude_home(tmp, "locks_reclaim_race")
    Path(lock).write_text("1 0\n", encoding="utf-8")
    os.mkdir(storage)
    for path in (lock, storage):
        os.utime(path, (0, 0))
    with mock.patch.object(mod, "CLAUDE_CODE_LOCK_WAIT", WAIT):
        assert most_holders_reclaiming(lock, lambda: mod._claude_accounts_lock(os.path.dirname(lock)), "remove") == (1, [])
        assert most_holders_reclaiming(storage, mod._claude_storage_write_lock, "rmdir") == (1, [])


def test_a_holder_stopped_past_the_stale_age_keeps_its_lock(tmp):
    mod, lock, storage = claude_home(tmp, "locks_stopped")
    for take in (lambda: mod._claude_accounts_lock(os.path.dirname(lock)), mod._claude_storage_write_lock, mod._claude_code_refresh_lock):
        with take():
            for path in (lock, storage, os.path.join(tmp, ".oauth_refresh.lock"), tmp + ".lock"):
                with suppress(FileNotFoundError):
                    os.utime(path, (0, 0))
            monotonic, sleep = fake_clock()
            with mock.patch.object(time, "monotonic", side_effect=monotonic), mock.patch.object(time, "sleep", side_effect=sleep), suppress(TimeoutError), take():
                raise AssertionError(f"{take}: a second run took a lock a live run holds")


def test_a_release_leaves_a_lock_reclaimed_from_under_it_and_the_rest_renewed_and_released(tmp):
    mod, lock, _ = claude_home(tmp, "locks_release")
    current, legacy = os.path.join(tmp, ".oauth_refresh.lock"), tmp + ".lock"
    for gone in (True, False):
        with mod._claude_accounts_lock(os.path.dirname(lock)):
            os.remove(lock)
            if not gone:
                Path(lock).write_text("2 0 switcher\n", encoding="utf-8")
        with mock.patch.object(mod.locks, "LOCK_HEARTBEAT", 0.01), mod._claude_code_refresh_lock():
            os.rmdir(current)  # Claude Code's reclaim: on ext4 its new directory gets our freed inode
            if not gone:
                os.mkdir(current)
            assert aged_then_touched(legacy) and aged_then_touched(legacy), "a touch of a reclaimed lock stopped the heartbeat"  # twice: a beat already past `current` when it went renews `legacy` once
        assert (os.path.exists(lock), os.path.isdir(current), os.path.exists(legacy)) == (not gone, not gone, False), gone
    assert Path(lock).read_text(encoding="utf-8") == "2 0 switcher\n"


def test_a_release_on_a_two_second_mtime_filesystem_leaves_a_lock_made_again_in_its_second(tmp):
    mod, _, storage = claude_home(tmp, "locks_coarse")
    real, even = os.stat, 2 * 10**9  # FAT keeps mtimes in whole even seconds; one inode number stands for its reuse
    with mock.patch.object(os, "stat", lambda *a: os.stat_result((real(*a)[0], 1, *real(*a)[2:]), {"st_mtime": real(*a).st_mtime_ns // even * 2, "st_mtime_ns": real(*a).st_mtime_ns // even * even})), mod._claude_storage_write_lock():
        os.rmdir(storage)  # made again within the even second the release's stamp was taken in
        os.mkdir(storage)
    assert os.path.isdir(storage), "a release removed a lock made again in the second of its stamp"


def posts_beside_a_live_holder(tmp, name, call):
    """Refresh tokens POSTed by a run while a first run is mid-POST under the lock."""
    mod, posts, posting, release = _util.load(QUERY, "locks_held_" + name), [], threading.Event(), threading.Event()
    setattr(mod, name, os.path.join(tmp, name + ".json"))

    def post(req, timeout=None):
        posts.append(req)
        assert len(posts) == 1, f"{name}: posted while a live run held the lock"
        posting.set()
        assert release.wait(WAIT)
        raise OSError("released")
    with mock.patch(_util.URLOPEN, side_effect=post), mock.patch.object(mod, "_kimi_client_id", return_value="client"):
        first, _ = started(getattr(mod, call))
        assert posting.wait(WAIT), name
        for entry in Path(tmp).glob("*.lock"):  # a stopped holder's lock file ages past the reclaim age
            os.utime(entry, (0, 0))
        monotonic, sleep = fake_clock()
        try:
            with mock.patch.object(time, "monotonic", side_effect=monotonic), mock.patch.object(time, "sleep", side_effect=sleep):
                getattr(mod, call)()
        except TimeoutError as exc:
            assert "lock" in str(exc), exc
        else:
            raise AssertionError(f"{name}: refreshed while a live run held the lock")
        finally:
            release.set()
            first.join(WAIT)
    return len(posts)


def test_a_second_run_times_out_on_a_refresh_lock_a_live_run_holds(tmp):
    _write_kimi_cred(os.path.join(tmp, "KIMI_CRED.json"), {"refresh_token": "rt-old", "expires_at": 0})
    _write_codex_auth(os.path.join(tmp, "CODEX_AUTH.json"), -60)
    assert posts_beside_a_live_holder(tmp, "KIMI_CRED", "_kimi_access_token") == 1
    assert posts_beside_a_live_holder(tmp, "CODEX_AUTH", "_codex_rate_limits") == 1


def test_a_lock_directory_released_between_mkdir_and_stat_is_taken(tmp):
    mod, path, real_stat, released = _util.load(QUERY, "locks_vanished"), os.path.join(tmp, "held.lock"), os.stat, []
    os.mkdir(path)

    def stat(target, *args, **kwargs):
        if os.fspath(target) == path and not released:
            released.append(os.rmdir(path))
        return real_stat(target, *args, **kwargs)
    with mock.patch.object(os, "stat", side_effect=stat):
        assert mod.locks.mkdir_lock(path, 60) is True
    assert released and os.path.isdir(path)


def test_a_lock_taken_only_in_part_is_released_at_once(tmp):
    mod, path, made = _util.load(QUERY, "locks_partial"), os.path.join(tmp, ".lock"), os.path.join(tmp, "made.lock")
    os.mkdir(made)

    def full(fd, *args, **kwargs):
        os.close(fd)
        raise OSError(errno.ENOSPC, "No space left on device")
    with mock.patch.object(os, "fdopen", side_effect=full), suppress(OSError), mod.locks.exclusive_lock(path, "full"):
        raise AssertionError("held a lock whose owner was never written")
    with suppress(FileNotFoundError), mod.locks.held_dirs(os.path.join(tmp, "gone.lock"), made):
        raise AssertionError("held a lock directory that is gone")
    assert not os.path.exists(path) and not os.path.exists(made), "a lock this run made was left for the stale reclaim"


def test_an_os_lock_taken_at_the_deadline_still_tries_the_lock_file_once(tmp):
    with _util.load(QUERY, "locks_late").locks.exclusive_lock(os.path.join(tmp, ".lock"), "late", wait=0):
        assert os.path.exists(os.path.join(tmp, ".lock"))


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "locks_"))
