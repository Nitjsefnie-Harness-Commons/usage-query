"""The switcher's state files."""
import json
import os


def swap_pending(path) -> bool:
    try:
        with open(path, encoding="utf-8") as stream:
            state = json.load(stream)
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True
    return isinstance(state, dict) and "pending" in state


def stash_cache(directory, name):
    return os.path.join(directory, f".{name}.usage-cache")


def live_marker(directory):
    """Read a safe live marker independently of stash existence."""
    marker = os.path.join(directory, "live")
    if not os.path.isfile(marker):
        return None
    try:
        with open(marker, encoding="utf-8") as stream:
            name = stream.read().strip()
    except (OSError, UnicodeError):
        return None
    if name in ("", ".", "..", "state") or "/" in name or "\\" in name:
        return None
    return name
