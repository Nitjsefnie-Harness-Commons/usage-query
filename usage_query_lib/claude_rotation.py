"""Rotated Claude pairs kept beside a credential file until one holds them."""
import json
import os
import secrets
from contextlib import suppress

_PREFIX, _SUFFIX = ".credentials.", ".rotation"


def _ident(record_path):
    return os.path.basename(record_path)[len(_PREFIX):-len(_SUFFIX)]


def temp_for(record_path, destination):
    return os.path.join(os.path.dirname(destination), f"{_PREFIX}{_ident(record_path)}.tmp")


def discard(record_path):
    for path in (record_path, temp_for(record_path, record_path)):
        with suppress(OSError):
            os.remove(path)


def stored(path):
    with open(path, encoding="utf-8") as stream:
        entry = json.load(stream).get("claudeAiOauth")
    return entry.get("refreshToken") if isinstance(entry, dict) else None


def held(live, directory, fingerprint):
    """Fingerprints the live file and every stash hold; None if one is unreadable."""
    try:
        names = os.listdir(directory)
    except FileNotFoundError:
        names = []
    except OSError:
        return None
    found = set()
    for path in [live, *(os.path.join(directory, n) for n in names if n.endswith(".json") and n != "state.json")]:
        try:
            found.add(fingerprint(stored(path)))
        except FileNotFoundError:
            continue
        except OSError:
            return None
        except (ValueError, AttributeError, RecursionError):
            continue
    return found


def record(destination, replaces, entry):
    """Write `entry` beside `destination`, mode 0600; a torn write does not parse."""
    path = os.path.join(os.path.dirname(destination), f"{_PREFIX}{secrets.token_hex(8)}{_SUFFIX}")
    data = json.dumps({"file": os.path.abspath(destination), "replaces": replaces, "claudeAiOauth": entry})
    try:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as stream:
            stream.write(data)
    except OSError:
        discard(path)
    return path


def moved(record_path, destination, replaces, entry):
    """Re-record the pair beside `destination`, then drop the old record."""
    path = record(destination, replaces, entry)
    if os.path.exists(path):
        discard(record_path)
        return path
    return record_path


def adopt(directories, replaces, holders, only_file=None):
    """(path, entry) of a record rotated from `replaces`, made for `only_file`
    when given; drops orphaned ones."""
    found = None
    for directory in dict.fromkeys(directories):
        try:
            names = sorted(os.listdir(directory))
        except OSError:
            continue
        for name in names:
            if not (name.startswith(_PREFIX) and name.endswith(_SUFFIX)):
                continue
            path = os.path.join(directory, name)
            try:
                with open(path, encoding="utf-8") as stream:
                    pending = json.load(stream)
                entry = pending["claudeAiOauth"]
                usable = isinstance(entry, dict) and isinstance(entry.get("refreshToken"), str)
                if usable and found is None and pending["replaces"] == replaces and only_file in (None, pending.get("file")):
                    found = path, entry
                    with suppress(OSError):
                        os.remove(temp_for(path, path))
                    continue
                if usable and (holders is None or pending["replaces"] in holders):
                    continue
            except OSError:
                continue
            except (ValueError, KeyError, TypeError, RecursionError):
                pass
            discard(path)
    return found
