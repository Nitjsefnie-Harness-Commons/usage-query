"""Rotated Claude pairs kept beside their credential file until it holds them."""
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


def adopt(destination, replaces):
    """(path, entry) of the record for `destination` rotated from `replaces`; the rest are discarded."""
    directory, found = os.path.dirname(destination), None
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    for name in names:
        if not (name.startswith(_PREFIX) and name.endswith(_SUFFIX)):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as stream:
                pending = json.load(stream)
            if pending["file"] != os.path.abspath(destination):
                continue
            entry = pending["claudeAiOauth"]
            if found is None and pending["replaces"] == replaces and isinstance(entry, dict) and isinstance(entry.get("refreshToken"), str):
                found = path, entry
                with suppress(OSError):
                    os.remove(temp_for(path, path))
                continue
        except OSError:
            continue
        except (ValueError, KeyError, TypeError, RecursionError):
            pass
        discard(path)
    return found
