"""A `kimi login` or `codex login` written while a refresh is in flight is kept; the rotated pair serves that run alone and the skipped save is reported."""
import io
import json
import os
import sys
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import _util
from test_claude_accounts import Response
from test_usage_query_oauth import _capture_get, _wham_payload, _write_codex_auth, _write_kimi_cred

USAGE_QUERY = _util.script("query.py")
UNSAVED = "changed during the refresh, so the rotated pair was not saved"


def test_a_kimi_login_during_the_refresh_is_kept_and_reported_beside_the_row(tmp):
    mod = _util.load(USAGE_QUERY, "login_during_refresh_kimi")
    assert Path(mod.__file__).samefile(USAGE_QUERY), "not this checkout's query"
    mod.KIMI_CRED, mod.KIMI_CACHE = os.path.join(tmp, "kimi-code.json"), os.path.join(tmp, "kimi.cache")
    _write_kimi_cred(mod.KIMI_CRED, {"access_token": "old", "refresh_token": "rt-old", "expires_at": 0, "user": "alice"})
    login, block, seen, out, err = {"access_token": "login-new", "refresh_token": "rt-login", "expires_at": time.time() + 900, "user": "bob"}, {"limit": "100", "remaining": "40", "resetTime": "2026-08-28T15:00:00Z"}, {}, io.StringIO(), io.StringIO()

    def token_endpoint(req, timeout=None):
        del req, timeout
        _write_kimi_cred(mod.KIMI_CRED, login)
        return Response({"access_token": "rot", "refresh_token": "rt-rot", "expires_in": 900})

    with mock.patch(_util.URLOPEN, side_effect=token_endpoint), mock.patch.object(mod, "_kimi_client_id", return_value="client"), mock.patch.object(mod, "_get", side_effect=lambda url, headers: seen.update(headers) or {"limits": [{"window": {"duration": 300, "timeUnit": "MINUTE"}, "detail": block}], "usage": block}), redirect_stdout(out), redirect_stderr(err):
        rc = mod.main(["--kimi"])
    assert json.loads(Path(mod.KIMI_CRED).read_text(encoding="utf-8")) == login, "the login was overwritten"
    assert seen["Authorization"] == "Bearer rot" and rc == 1 and "Kimi" in out.getvalue(), out.getvalue()
    assert err.getvalue().startswith("Kimi: ERROR — ") and err.getvalue().endswith(UNSAVED + "\n"), err.getvalue()


def test_a_codex_login_during_the_refresh_is_kept_and_named_in_errors(tmp):
    mod = _util.load(USAGE_QUERY, "login_during_refresh_codex")
    mod.CODEX_AUTH, mod.CODEX_CACHE = os.path.join(tmp, "auth.json"), os.path.join(tmp, "codex.cache")
    _write_codex_auth(mod.CODEX_AUTH, -60)
    login, seen, out = {}, {}, io.StringIO()

    def token_endpoint(req, timeout=None):
        del req, timeout
        login.update(_write_codex_auth(mod.CODEX_AUTH, 86400, tokens={"access_token": "login-new", "refresh_token": "rt-login", "account_id": "acct-bob"}))
        return Response({"access_token": "rot", "refresh_token": "rt-rot"})

    with mock.patch(_util.URLOPEN, side_effect=token_endpoint), mock.patch.object(mod, "_get_retry", side_effect=_capture_get(seen, _wham_payload())), redirect_stdout(out):
        rc = mod.main(["--codex", "--json"])
    payload = json.loads(out.getvalue())
    assert json.loads(Path(mod.CODEX_AUTH).read_text(encoding="utf-8")) == login, "the login was overwritten"
    assert seen["headers"]["Authorization"] == "Bearer rot" and rc == 1 and "codex" in payload["usage"], payload
    assert list(payload["errors"]) == ["codex"] and payload["errors"]["codex"].endswith(UNSAVED), payload


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "loginduringrefresh_"))
