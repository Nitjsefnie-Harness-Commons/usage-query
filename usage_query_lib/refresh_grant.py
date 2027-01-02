"""The refresh request: a token its server refused is not sent again."""
import io
import os
import re
import urllib.error
import zlib

from . import cache_store, http_request

_REFUSED = re.compile(r"invalid_grant|refresh_token_(?:expired|reused|invalidated)")


def _error(url, code, reason, headers, body):
    return urllib.error.HTTPError(url, code, reason, headers, io.BytesIO(body))


def load_json(request, timeout, folder, source, fingerprint, log=lambda outcome: None):
    """The token endpoint's answer to the token of the file `source`. A refusal is kept in `folder`
    and raised again, unsent, while the file holds that token."""
    path = os.path.join(folder, f".refused_refresh_{zlib.crc32(os.fsencode(os.path.abspath(source))):08x}.json")
    code, reason, body = (cache_store.read(path, 0, fingerprint)[0].get(key) for key in ("code", "reason", "body"))
    if isinstance(code, int) and isinstance(reason, str) and isinstance(body, str):
        raise _error(request.full_url, code, reason, {}, body.encode("utf-8"))
    log("sent")
    try:
        return http_request.load_json(request, timeout)
    except urllib.error.HTTPError as error:
        log(f"http {error.code}")
        try:
            body = http_request.read(error)
        except Exception:
            body = b""
        text = body.decode("utf-8", "replace")
        if error.code in (400, 401) and _REFUSED.search(text):
            cache_store.write(path, {"code": error.code, "reason": str(error.reason), "body": text[:200]}, fingerprint)
        raise _error(request.full_url, error.code, error.reason, error.headers, body) from error
    except Exception:
        log("unknown")
        raise
