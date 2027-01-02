"""Cache files only this user can have written; others are never read."""
import json
import math
import os
import stat
import tempfile
import time
import urllib.error
from contextlib import suppress
from datetime import datetime, timezone

_OPEN_FLAGS = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


def _mine(info) -> bool:
    return not hasattr(os, "geteuid") or info.st_uid == os.geteuid()


def _trusted(folder) -> bool:
    if not hasattr(os, "geteuid"):
        return True
    info = os.stat(folder)
    return _mine(info) and not info.st_mode & stat.S_IWOTH


def _epoch(reset):
    """Seconds since the epoch of a provider's ISO, second or millisecond reset time; NaN for anything else."""
    try:
        if isinstance(reset, str):
            at = datetime.fromisoformat(reset.replace("Z", "+00:00"))
            return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()
        return float(reset) / (1000 if reset > 1e11 else 1)
    except (TypeError, ValueError, OverflowError):
        return math.nan


def _window_ended(data, since, now) -> bool:
    nodes = [data]
    while nodes:
        node = nodes.pop()
        if isinstance(node, dict):
            if any(since < _epoch(node.get(key)) <= now for key in ("resets_at", "resetsAt", "resetTime", "nextResetTime")):
                return True
            nodes.extend(node.values())
        elif isinstance(node, list):
            nodes.extend(node)
    return False


def read(path, ttl, account):
    """(record, fresh data, (stale data, age s)); data is stale past `ttl` or once a window in it has reset. A file
    not this user's own, or another account's, is ({}, None, None)."""
    try:
        if not _trusted(os.path.dirname(path) or "."):
            return {}, None, None
        with os.fdopen(os.open(path, os.O_RDONLY | _OPEN_FLAGS), encoding="utf-8") as stream:
            info = os.fstat(stream.fileno())
            record = json.load(stream) if stat.S_ISREG(info.st_mode) and _mine(info) else None
    except (OSError, ValueError, RecursionError):
        return {}, None, None
    if not isinstance(record, dict) or record.get("account", account) != account:
        return {}, None, None
    fetched, data = record.get("fetched_at"), record.get("data")
    now = time.time()
    try:
        age = now - float(fetched) if isinstance(fetched, (int, float)) else math.nan
    except OverflowError:
        age = math.nan
    if not isinstance(data, dict) or not 0 <= age < math.inf:
        return record, None, None
    if age < ttl and not _window_ended(data, fetched, now):
        return record, data, None
    return record, None, (data, int(age))


def cached_age(record, now):
    return int(now - record["fetched_at"])


def write(path, record, account) -> None:
    """Replace `path` through a fresh 0600 temp file; a failure never fails a reading."""
    folder = os.path.dirname(path) or "."
    try:
        os.makedirs(folder, mode=0o700, exist_ok=True)
        if not _trusted(folder):
            return
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".", suffix=".tmp")
    except OSError:
        return
    try:
        try:
            stream = os.fdopen(fd, "w", encoding="utf-8")
        except Exception:
            os.close(fd)
            raise
        with stream:
            json.dump({**record, "account": account}, stream)
        os.replace(tmp, path)
    except OSError:
        pass
    finally:
        with suppress(OSError):
            os.remove(tmp)


BACKOFF_BASE = 300
BACKOFF_CAP = 3600


def retry_after_header(error):
    value = (getattr(error, "headers", None) or {}).get("Retry-After")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def back_off_on_429(path, cached, account, error) -> None:
    """Record a backoff if `error` or its __cause__ is a 429."""
    for http_error in (error, error.__cause__):
        if isinstance(http_error, urllib.error.HTTPError) and http_error.code == 429:
            write_backoff(path, cached, account, retry_after_header(http_error))
            return


def hold_note(record):
    """The note while `record`'s backoff holds."""
    until, now = ((record or {}).get("backoff") or {}).get("until"), time.time()
    # Past the cap or not finite would hold for good.
    if isinstance(until, (int, float)) and now < until <= now + BACKOFF_CAP:
        return time.strftime("HTTPError: HTTP Error 429: backing off until %H:%M:%S", time.localtime(until))
    return None


def serve_held(record, data, stale):
    """(data, 0, None), or in a hold without data (*stale, note) or RuntimeError(note)."""
    note = None if data is not None else hold_note(record)
    if note is None:
        return data, 0, None
    if stale is None:
        raise RuntimeError(note)
    return (*stale, note)


def write_backoff(path, cached, account, retry_after=None):
    """Atomically record the next 429 backoff in the cache file, keeping its payload."""
    record = {k: v for k, v in (cached or {}).items() if k in ("fetched_at", "data", "probe_failed_at")}
    try:
        streak = min(max(int(((cached or {}).get("backoff") or {}).get("streak") or 0), 0), 16) + 1
    except (TypeError, ValueError, OverflowError):
        streak = 1
    delay = min(BACKOFF_CAP, max(BACKOFF_BASE * 2 ** (streak - 1), retry_after or 0))
    record["backoff"] = {"streak": streak, "until": time.time() + delay}
    write(path, record, account)
    return record["backoff"]["until"]


def probe_held(record, ttl) -> bool:
    failed = (record or {}).get("probe_failed_at")
    try:
        return isinstance(failed, (int, float)) and 0 <= time.time() - failed < ttl
    except OverflowError:
        return False


def write_probe_failed(path, cached, account) -> None:
    """Record a failed header probe's time over the payload and any backoff."""
    record = {k: v for k, v in (cached or {}).items() if k in ("fetched_at", "data", "backoff")}
    write(path, {**record, "probe_failed_at": time.time()}, account)


def borrow_limits(record, path, account):
    """`record`, given the scope names of `account`'s cache at `path` when it has no `limits` list."""
    data = record.get("data")
    if account is None or isinstance(data, dict) and isinstance(data.get("limits"), list):
        return record
    other, _, stale = read(path, 0, account)
    limits = stale[0].get("limits") if stale and other.get("account") == account else None
    if not isinstance(limits, list):
        return record
    names = [{"group": it.get("group"), "scope": it["scope"], "_borrowed": True}
             for it in limits if isinstance(it, dict) and isinstance(it.get("scope"), dict) and it["scope"]]
    return {**record, "data": {**(data if isinstance(data, dict) else {}), "limits": names}}


def write_probed(path, cached, probed, account, live=None):
    """Cache the probed windows and live scoped limits over the last payload, keeping any backoff."""
    record = {k: v for k, v in (cached or {}).items() if k == "backoff"}
    data = dict((cached or {}).get("data") or {})
    read_at = {"_full_at": (cached or {}).get("fetched_at")}
    if isinstance(data.get("five_hour"), dict):
        data["five_hour"] = {**read_at, **data["five_hour"]}
    limits, dropped = [], False
    for it in data.get("limits") or []:
        scope = it.get("scope") or {}
        fresh = (live or {}).get(((scope.get("model") or {}).get("display_name"),
                                  it.get("group")))
        if fresh:
            it = {k: v for k, v in it.items() if k not in ("_full_at", "_borrowed")} | fresh
        elif it.get("_borrowed"):  # a borrowed name: never its value
            dropped = True
            continue
        elif scope:
            it = {**read_at, **it}
        limits.append(it)
    if dropped:
        data.pop("limits")
        data.update({"limits": limits, "_scopes_unread": True} if limits else {})
    elif limits:
        data["limits"] = limits
    data.update(probed)
    record.update({"fetched_at": time.time(), "data": data})
    write(path, record, account)
    return data


def retire(paths) -> None:
    """Remove this user's own regular files at `paths` (POSIX)."""
    for path in paths if hasattr(os, "geteuid") else ():
        with suppress(OSError):
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid():
                os.remove(path)
