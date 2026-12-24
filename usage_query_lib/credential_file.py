"""Write credentials."""
import json
import os
import tempfile
from contextlib import suppress


def replace_json(path, data, *, temp=None, prefix=None, mode=0o600, indent=None):
    """A link stays unless its target's write fails.
    `temp` is the exact path (name reused beside the target), else `prefix` names a random one."""
    if os.path.islink(path):
        target = os.path.realpath(path)
        beside = temp and os.path.join(os.path.dirname(target), os.path.basename(temp))
        with suppress(OSError):
            _replace(target, data, beside, prefix, mode, indent)
            return
    _replace(path, data, temp, prefix, mode, indent)


def _replace(path, data, temp, prefix, mode, indent):
    fd = None
    if temp is None:
        fd, temp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", prefix=prefix, suffix=".tmp")
    try:
        if fd is None:
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=indent)
        with suppress(OSError):
            os.chmod(temp, mode)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            with suppress(OSError):
                os.remove(temp)
