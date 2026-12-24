#!/usr/bin/env python3
"""Credential safety and Codex rate-limit coverage for usage_query.py."""
import base64
import io
import json
import os
import stat
import subprocess
import time
import urllib.error
import urllib.parse
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import _util
from test_claude_accounts import Response as _FakeResponse

USAGE_QUERY = os.path.join(_util.SCRIPTS, "query.py")


def _write_kimi_cred(path, cred):
    Path(path).write_text(json.dumps(cred), encoding="utf-8")
    os.chmod(path, 0o600)


def test_stale_kimi_token_refreshes_and_persists_the_rotated_pair(tmp):
    """Kimi's access token lives ~15 min, so a stale one is the normal case; the
    refresh grant rotates the single-use refresh_token, so both halves of the new
    pair must land on disk or the next refresh (ours or kimi's) hits invalid_grant."""
    mod = _util.load(USAGE_QUERY, "usage_query_kimi_refresh")
    cred = os.path.join(tmp, "kimi-code.json")
    _write_kimi_cred(cred, {"access_token": "access-token-old", "refresh_token": "refresh-token-old", "expires_at": time.time() - 60, "keep_me": "untouched"})
    mod.KIMI_CRED = cred
    sent = {}

    def fake_urlopen(req, timeout=None):
        del timeout
        sent["url"] = req.full_url
        sent["body"] = dict(urllib.parse.parse_qsl(req.data.decode("utf-8")))
        _write_kimi_cred(cred, dict(json.loads(Path(cred).read_text(encoding="utf-8")), added_meanwhile="kept"))
        return _FakeResponse({"access_token": "access-token-new", "refresh_token": "refresh-token-new", "expires_in": 900, "token_type": "Bearer"})
    with mock.patch(_util.URLOPEN, side_effect=fake_urlopen), mock.patch.object(mod, "_kimi_client_id", return_value="public-client"):
        assert mod._kimi_access_token() == "access-token-new"
    assert (sent["url"], sent["body"]) == (mod.KIMI_OAUTH_TOKEN_URL, {"client_id": "public-client", "grant_type": "refresh_token", "refresh_token": "refresh-token-old"}), sent
    stored = json.loads(Path(cred).read_text(encoding="utf-8"))
    assert stored["access_token"] == "access-token-new"
    assert stored["refresh_token"] == "refresh-token-new", "the consumed refresh_token was left on disk"
    assert stored["expires_at"] > time.time() + 800 and stored["keep_me"] == "untouched"
    assert stored["added_meanwhile"] == "kept", "a field the client wrote during the refresh was dropped"
    assert os.name == "nt" or stat.S_IMODE(os.stat(cred).st_mode) == 0o600
    assert sorted(os.listdir(tmp)) == ["kimi-code.json", "kimi-code.json.usage-query.oslock"], "temp file left beside the credential"
    before = Path(cred).read_bytes()
    with mock.patch(_util.URLOPEN) as request:
        assert mod._kimi_access_token() == "access-token-new"
    assert not request.called and Path(cred).read_bytes() == before, "a valid stored token was refreshed or rewritten"


def test_kimi_client_id_is_read_from_the_installed_cli(tmp):
    """The client id is public and read live from kimi_cli so it self-heals when
    upstream rotates it; an unreadable install falls back to the pinned literal."""
    mod = _util.load(USAGE_QUERY, "usage_query_kimi_client_id")
    venv = os.path.join(tmp, "venv")
    pkg = os.path.join(venv, "lib", "python3.13", "site-packages", "kimi_cli", "auth")
    os.makedirs(pkg)
    os.makedirs(os.path.join(venv, "bin"))
    launcher = os.path.join(venv, "bin", "kimi")
    Path(launcher).write_text("#!%s\nprint('kimi')\n" % os.path.join(venv, "bin", "python"), encoding="utf-8")
    Path(pkg, "oauth.py").write_text('KIMI_CODE_CLIENT_ID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"\n', encoding="utf-8")
    with mock.patch.object(mod.shutil, "which", return_value=launcher):
        assert mod._kimi_client_id() == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    with mock.patch.object(mod.shutil, "which", return_value=None), mock.patch.object(mod.glob, "glob", return_value=[]):
        assert mod._kimi_client_id() == mod.KIMI_OAUTH_CLIENT_ID_FALLBACK


def _codex_payload(now=None):
    """The account/rateLimits/read response shape, which is what the cache holds
    and what _normalize_codex consumes."""
    now = int(time.time() if now is None else now)
    default = {"limitId": "codex", "limitName": None, "planType": "pro", "primary": {"usedPercent": 20, "windowDurationMins": 300, "resetsAt": now + 4 * 3600}, "secondary": {"usedPercent": 27, "windowDurationMins": 10080, "resetsAt": now + 6 * 86400}}
    spark = {"limitId": "codex_bengalfox", "limitName": "GPT-Codex-Spark", "primary": {"usedPercent": 3, "windowDurationMins": 10080, "resetsAt": now + 6 * 86400}, "secondary": None}
    return {"rateLimits": default, "rateLimitsByLimitId": {"codex": default, "codex_bengalfox": spark}, "rateLimitResetCredits": {"availableCount": 2, "credits": []}}


def _wham_payload(now=None):
    """The backend usage payload, in the snake_case shape the endpoint really
    returns (field-for-field as observed live, with the timestamps relative)."""
    now = int(time.time() if now is None else now)
    return {"plan_type": "pro", "rate_limit": {"allowed": True, "limit_reached": False, "primary_window": {"used_percent": 95, "limit_window_seconds": 604800, "reset_after_seconds": 401797, "reset_at": now + 401797}, "secondary_window": None}, "additional_rate_limits": [{"limit_name": "GPT-Codex-Spark", "metered_feature": "codex_bengalfox", "rate_limit": {"primary_window": {"used_percent": 0, "limit_window_seconds": 18000, "reset_at": now + 18000}, "secondary_window": {"used_percent": 4, "limit_window_seconds": 604800, "reset_at": now + 604800}}}], "rate_limit_reset_credits": {"available_count": 1, "applicable_available_count": 1}}


def _fake_jwt(exp):
    """A syntactically real, cryptographically meaningless JWT. Nothing here is
    a credential: the only claim the tool reads is `exp`."""
    def seg(obj):
        raw = json.dumps(obj).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return "%s.%s.%s" % (seg({"alg": "RS256", "typ": "JWT"}), seg({"exp": int(exp)}), "signature-placeholder")


def _write_codex_auth(path, exp_delta, **overrides):
    """A ~/.codex/auth.json in the shape codex writes (read off a live file)."""
    auth = {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": {"id_token": _fake_jwt(time.time() + 86400), "access_token": _fake_jwt(time.time() + exp_delta), "refresh_token": "refresh-token-old", "account_id": "account-123"}, "last_refresh": "2026-01-01T00:00:00.000000Z", "keep_me": "untouched"}
    auth.update(overrides)
    Path(path).write_text(json.dumps(auth, indent=2), encoding="utf-8")
    os.chmod(path, 0o600)
    return auth


def _capture_get(seen, payload):
    """Answer every GET with one payload, recording the FIRST call. Codex makes
    a second request for banked-reset detail, and the first is the one these
    tests are asking about."""
    def fake(url, headers):
        seen.setdefault("url", url)
        seen.setdefault("headers", headers)
        seen.setdefault("urls", []).append(url)
        return payload
    return fake


def test_codex_maps_the_backend_payload_into_the_rpc_shape(tmp):
    del tmp
    mod = _util.load(USAGE_QUERY, "usage_query_codex_shape")
    now = int(time.time())
    got = mod._codex_rpc_shape(_wham_payload(now))
    assert got["rateLimits"]["limitId"] == "codex"
    assert got["rateLimits"]["limitName"] is None
    assert got["rateLimits"]["planType"] == "pro"
    assert got["rateLimits"]["primary"] == {"usedPercent": 95.0, "windowDurationMins": 10080, "resetsAt": now + 401797}
    assert got["rateLimits"]["secondary"] is None
    spark = got["rateLimitsByLimitId"]["codex_bengalfox"]
    assert spark["limitName"] == "GPT-Codex-Spark"
    assert spark["primary"]["windowDurationMins"] == 300
    assert spark["secondary"]["windowDurationMins"] == 10080
    assert got["rateLimitResetCredits"]["availableCount"] == 1
    out = mod._normalize_codex(got)  # ... and the normalizer downstream still reads it, unchanged.
    assert out["weekly"]["pct"] == 95 and out["_plan_type"] == "pro" and out["_reset_credits_available"] == 1
    assert [row["label"] for row in out["_scoped"]] == ["5h:GPT-Codex-Spark", "7d:GPT-Codex-Spark"]


def test_codex_valid_token_is_used_without_a_refresh_or_the_codex_cli(tmp):
    mod = _util.load(USAGE_QUERY, "usage_query_codex_live_token")
    mod.CODEX_AUTH, seen, spawned = os.path.join(tmp, "auth.json"), {}, AssertionError("Codex spawned a process")
    original = _write_codex_auth(mod.CODEX_AUTH, 86400)
    with mock.patch(_util.URLOPEN) as opened, mock.patch.object(mod, "_get_retry", side_effect=_capture_get(seen, _wham_payload())), mock.patch.object(subprocess, "run", side_effect=spawned), mock.patch.object(subprocess, "Popen", side_effect=spawned):
        got = mod._codex_rate_limits()
    assert (opened.called, seen["url"], seen["headers"]["Authorization"], seen["headers"]["ChatGPT-Account-Id"], got["rateLimits"]["primary"]["usedPercent"]) == (False, "https://chatgpt.com/backend-api/wham/usage", "Bearer " + original["tokens"]["access_token"], "account-123", 95.0), seen
    assert json.loads(Path(mod.CODEX_AUTH).read_text(encoding="utf-8")) == original, "a live token was rotated for nothing"


def test_codex_stale_token_refreshes_and_persists_the_rotated_set(tmp):
    """The Codex access token lives ~10 days, so a machine that has not run
    codex for a fortnight has a stale one. OpenAI rotates the refresh_token, so
    the rotated set must land on disk or codex's own next refresh fails."""
    mod, auth, sent, seen = _util.load(USAGE_QUERY, "usage_query_codex_refresh"), os.path.join(tmp, "auth.json"), {}, {}
    mod.CODEX_AUTH = auth
    _write_codex_auth(auth, -60)

    def fake_urlopen(req, timeout=None):
        del timeout
        sent["url"] = req.full_url
        sent["body"] = json.loads(req.data.decode("utf-8"))
        _write_codex_auth(auth, -60, tokens={"refresh_token": "", "account_id": "account-123"}, added_meanwhile="kept")
        return _FakeResponse({"id_token": "id-token-new", "access_token": "access-token-new", "refresh_token": "refresh-token-new"})
    with mock.patch(_util.URLOPEN, side_effect=fake_urlopen), mock.patch.object(mod, "_get_retry", side_effect=_capture_get(seen, _wham_payload())):
        got = mod._codex_rate_limits()
    assert (sent["url"], sent["body"]) == (mod.CODEX_OAUTH_TOKEN_URL, {"client_id": mod.CODEX_OAUTH_CLIENT_ID, "grant_type": "refresh_token", "refresh_token": "refresh-token-old"}), sent
    assert seen["headers"]["Authorization"] == "Bearer access-token-new"
    assert got["rateLimits"]["planType"] == "pro"
    stored = json.loads(Path(auth).read_text(encoding="utf-8"))
    assert stored["tokens"] == {"id_token": "id-token-new", "access_token": "access-token-new", "refresh_token": "refresh-token-new", "account_id": "account-123"}, "the rotated set (its refresh_token included) did not land on disk"
    assert (stored["auth_mode"], stored["keep_me"], stored["added_meanwhile"], stored["last_refresh"] > "2026-01-01T00:00:00.000000Z", stored["last_refresh"].endswith("Z")) == ("chatgpt", "untouched", "kept", True, True), stored
    assert os.name == "nt" or stat.S_IMODE(os.stat(auth).st_mode) == 0o600
    assert sorted(os.listdir(tmp)) == ["auth.json", "auth.json.usage-query.oslock"], "temp file left beside the credential"


def test_a_credential_write_survives_its_temp_files_failures_and_goes_through_a_symbolic_link(tmp):
    mod, claude, store = _util.load(USAGE_QUERY, "usage_query_temp_cleanup"), os.path.join(tmp, ".credentials.json"), os.path.join(tmp, "store")
    assert Path(mod.credential_file.__file__).samefile(_util.script("credential_file.py")), "not this checkout's credential_file"
    mod.KIMI_CRED, mod.CODEX_AUTH = os.path.join(tmp, "kimi-code.json"), os.path.join(tmp, "auth.json")
    _write_kimi_cred(mod.KIMI_CRED, {"refresh_token": "refresh-token-old"})
    codex = _write_codex_auth(mod.CODEX_AUTH, -60)
    writers = ((claude, lambda token="rotated": mod._replace_claude_cred({"access_token": token}, claude, os.path.join(tmp, ".credentials.t.rotation"))), (mod.KIMI_CRED, lambda token="rotated": mod._persist_kimi_cred({"refresh_token": "refresh-token-old"}, {"access_token": token}, {})), (mod.CODEX_AUTH, lambda token="rotated": mod._persist_codex_cred(codex, {"access_token": token}, {})))
    for path, write in writers:
        with mock.patch.object(os, "chmod", side_effect=OSError("chmod")):
            write()
        assert "rotated" in Path(path).read_text(encoding="utf-8"), path
        try:
            with mock.patch.object(os, "replace", side_effect=OSError("replace")), mock.patch.object(os, "remove", side_effect=OSError("remove")):
                write()
        except OSError as exc:
            assert str(exc) == "replace", f"{path}: the temp file's failed removal hid the write's own error"
        else:
            raise AssertionError(f"{path}: a failed replace went unreported")
    os.mkdir(store)
    for left in Path(tmp).glob("*.tmp"):  # the failed removals above
        left.unlink()
    for path, write in writers:
        target = os.path.join(store, os.path.basename(path))
        os.replace(path, target)
        try:
            os.symlink(target, path)
        except OSError:
            _util.skip("this platform refuses symbolic links")
        with mock.patch.object(os, "replace", side_effect=os.replace) as replaced:
            write("through")
        assert os.path.islink(path) and "through" in Path(target).read_text(encoding="utf-8"), path
        assert os.path.dirname(replaced.call_args.args[0]) == store, f"{path}: the temp file was not beside the target"

        def refuse(src, dst, target=target, real=os.replace):
            if dst == target:
                raise PermissionError(dst)
            real(src, dst)
        with mock.patch.object(os, "replace", side_effect=refuse):
            write("fallback")
        assert not os.path.islink(path) and "fallback" in Path(path).read_text(encoding="utf-8"), path
        assert not list(Path(tmp).rglob("*.tmp")), path


def test_codex_401_on_a_token_that_looked_live_refreshes_once(tmp):
    """`exp` says live, the backend says 401 -- a revoked or server-rotated token. One refresh, one retry, and no loop."""
    mod, auth, calls = _util.load(USAGE_QUERY, "usage_query_codex_401"), os.path.join(tmp, "auth.json"), []
    mod.CODEX_AUTH = auth
    _write_codex_auth(auth, 86400)

    def fake_urlopen(req, timeout=None):
        del timeout, req
        return _FakeResponse({"access_token": "access-token-new", "refresh_token": "refresh-token-new"})

    def flaky(url, headers):
        if url.endswith("/usage"):  # Only the usage request is the subject here; the banked-reset detail is a second GET behind it and would otherwise be counted as a retry.
            calls.append(headers["Authorization"])
            if len(calls) == 1:
                raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        return _wham_payload()
    with mock.patch(_util.URLOPEN, side_effect=fake_urlopen), mock.patch.object(mod, "_get_retry", side_effect=flaky):
        got = mod._codex_rate_limits()
    assert len(calls) == 2 and calls[1] == "Bearer access-token-new" and got["rateLimits"]["limitId"] == "codex"

    # A second 401, after the refresh, is a real failure and is not retried.
    _write_codex_auth(auth, 86400)
    always_401 = mock.Mock(side_effect=urllib.error.HTTPError("u", 401, "Unauthorized", {}, None))
    with mock.patch(_util.URLOPEN, side_effect=fake_urlopen), mock.patch.object(mod, "_get_retry", always_401):
        try:
            mod._codex_rate_limits()
        except RuntimeError as exc:
            assert "HTTP 401" in str(exc)
        else:
            raise AssertionError("an endlessly-401 backend was accepted")
    assert always_401.call_count == 2


def test_codex_failed_refresh_reports_and_leaves_the_credential_alone(tmp):
    mod = _util.load(USAGE_QUERY, "usage_query_codex_refresh_fail")
    auth = os.path.join(tmp, "auth.json")
    original = _write_codex_auth(auth, -60)
    mod.CODEX_AUTH, mod.CODEX_CACHE = auth, os.path.join(tmp, "codex.cache")
    for code in (400, 429):  # a token-endpoint 429 writes no backoff: no cache file appears
        body = io.BytesIO(b'{"error": {"code": "refresh_token_expired"}}')
        with mock.patch(_util.URLOPEN, side_effect=urllib.error.HTTPError(mod.CODEX_OAUTH_TOKEN_URL, code, "Refused", {}, body)), mock.patch.object(mod, "_get_retry") as fetch:
            try:
                mod.query_codex()
            except RuntimeError as exc:
                assert f"HTTP {code}" in str(exc) and "codex login" in str(exc)
            else:
                raise AssertionError("a dead refresh token produced a result")
        fetch.assert_not_called()
    assert json.loads(Path(auth).read_text(encoding="utf-8")) == original, "a failed refresh rewrote auth.json"
    assert sorted(os.listdir(tmp)) == ["auth.json", "auth.json.usage-query.oslock"]


def test_codex_without_credentials_is_unconfigured_not_broken(tmp):
    mod = _util.load(USAGE_QUERY, "usage_query_codex_absent")
    mod.CODEX_AUTH = os.path.join(tmp, "nothing", "auth.json")
    try:
        mod._codex_rate_limits()
    except mod.ProviderNotConfigured as exc:
        assert "not configured on this machine" in str(exc)
    else:
        raise AssertionError("a machine without Codex reported a Codex failure")

    # An API-key login HAS credentials, but no subscription quota windows.
    auth = os.path.join(tmp, "auth.json")
    Path(auth).write_text(json.dumps({"auth_mode": "apikey", "OPENAI_API_KEY": "sk-placeholder", "tokens": None}), encoding="utf-8")
    mod.CODEX_AUTH, mod.CODEX_CACHE = auth, os.path.join(tmp, "codex.cache")
    try:
        mod.query_codex()
    except RuntimeError as exc:
        assert "API-key logins" in str(exc)
    else:
        raise AssertionError("an API-key login reported quota windows")


def test_codex_serves_a_cached_reading_only_to_the_account_it_was_fetched_for(tmp):
    """Two CODEX_HOMEs share one cache file; a token refresh keeps the account."""
    mod, now = _util.load(USAGE_QUERY, "usage_query_codex_account"), time.time()
    mod.CODEX_CACHE = os.path.join(tmp, "codex.cache")

    def read(account, token, later=0, outage=None):
        mod.CODEX_AUTH = os.path.join(tmp, account + ".json")
        _write_codex_auth(mod.CODEX_AUTH, 86400, tokens={"access_token": token, "account_id": account})
        payload = _codex_payload(now)
        payload["rateLimits"]["primary"]["usedPercent"] = {"acct-A": 88, "acct-B": 4}[account]
        with mock.patch.object(mod, "_codex_rate_limits", side_effect=outage or [payload]) as fetch, mock.patch.object(mod.time, "time", return_value=now + later):
            return mod.query_codex(), fetch.call_count
    assert [(got["five_hour"]["pct"], fetches) for got, fetches in (read("acct-A", "a1"), read("acct-B", "b1"), read("acct-B", "b2"))] == [(88, 1), (4, 1), (4, 0)]
    got, fetches = read("acct-B", "b3", mod.CODEX_CACHE_TTL + 1, RuntimeError("down"))
    assert (got["five_hour"]["pct"], got["_stale_error"], fetches) == (4, "RuntimeError: down", 1), got
    try:
        read("acct-A", "a2", mod.CODEX_CACHE_TTL + 1, RuntimeError("down"))
    except RuntimeError:
        pass
    else:
        raise AssertionError("acct-B's stale reading was served to acct-A")


def test_a_codex_login_after_the_account_read_never_files_one_accounts_reading_under_the_other(tmp):
    """Cases in order: a stale token's refresh re-read, then a live token's after a 401, sees the login and fails the run (`gets`
    GETs, no POST, no cache); a live token is fetched and cached as acct-A; an unreadable auth.json's own error serves the stale reading."""
    mod = _util.load(USAGE_QUERY, "usage_query_codex_login_mid_run")
    mod.CODEX_AUTH, mod.CODEX_CACHE, read = os.path.join(tmp, "auth.json"), os.path.join(tmp, "codex.cache"), mod._codex_auth

    def read_then_login():
        full = read()
        _write_codex_auth(mod.CODEX_AUTH, 86400, tokens={"access_token": "b1", "account_id": "acct-B"})
        return full
    for access, answer, gets in ((_fake_jwt(time.time() - 60), None, 0), ("a1", urllib.error.HTTPError("u", 401, "Unauthorized", {}, None), 1), ("a1", None, None)):
        _write_codex_auth(mod.CODEX_AUTH, 86400, tokens={"access_token": access, "refresh_token": "rt-a", "account_id": "acct-A"})
        with mock.patch.object(mod, "_codex_auth", side_effect=read_then_login), mock.patch.object(mod, "_get_retry", side_effect=answer or _capture_get({}, _wham_payload())) as get, mock.patch(_util.URLOPEN) as opened:
            try:
                mod.query_codex()
            except Exception as exc:
                assert (type(exc).__name__, "changed accounts" in str(exc), get.call_count, opened.called, os.path.exists(mod.CODEX_CACHE)) == ("RuntimeError", True, gets, False, False), exc
            else:
                assert (gets, (headers := get.call_args_list[0].args[1])["Authorization"], headers["ChatGPT-Account-Id"], json.loads(Path(mod.CODEX_CACHE).read_text(encoding="utf-8"))["account"], opened.called) == (None, "Bearer a1", "acct-A", "acct-A", False), get.call_args_list
    mod._write_cache(mod.CODEX_CACHE, _codex_payload(), None)
    Path(mod.CODEX_AUTH).write_text("{torn", encoding="utf-8")
    with mock.patch.object(mod.time, "time", return_value=time.time() + mod.CODEX_CACHE_TTL + 1), mock.patch.object(mod, "_get_retry") as get:
        got = mod.query_codex()
    assert (got["_stale_error"].split(":")[0], got["five_hour"]["pct"], get.called) == ("JSONDecodeError", 20, False), got


def test_codex_usage_url_follows_the_configured_base(tmp):
    del tmp
    mod = _util.load(USAGE_QUERY, "usage_query_codex_url")
    assert mod._codex_usage_url() == "https://chatgpt.com/backend-api/wham/usage"
    mod.CODEX_BASE_URL = "https://chatgpt.com/"
    assert mod._codex_usage_url() == "https://chatgpt.com/backend-api/wham/usage"
    mod.CODEX_BASE_URL = "https://codex.example.test"
    assert mod._codex_usage_url() == "https://codex.example.test/api/codex/usage"


def test_codex_base_url_prefers_the_prefixed_name_over_the_old_one(tmp):
    del tmp
    new, old, default = "USAGE_QUERY_CODEX_CHATGPT_BASE_URL", "CODEX_CHATGPT_BASE_URL", "https://chatgpt.com/backend-api"
    for env, want in (({}, default), ({old: "https://old.test"}, "https://old.test"), ({new: "https://new.test", old: "https://old.test"}, "https://new.test")):
        with mock.patch.dict(os.environ, {new: "", old: "", **env}):
            assert _util.load(USAGE_QUERY, "usage_query_codex_base_url").CODEX_BASE_URL == want, env


def test_codex_normalizes_default_and_model_scoped_windows(tmp):
    del tmp
    mod = _util.load(USAGE_QUERY, "usage_query_codex_normalize")
    got = mod._normalize_codex(_codex_payload())
    assert (got["five_hour"]["pct"], got["weekly"]["pct"], got["_plan_type"], got["_reset_credits_available"], len(got["_scoped"]), got["_scoped"][0]["label"], got["_scoped"][0]["pct"]) == (20, 27, "pro", 2, 1, "7d:GPT-Codex-Spark", 3), got


def test_codex_flag_queries_only_codex(tmp):
    del tmp
    mod = _util.load(USAGE_QUERY, "usage_query_codex_cli")
    with mock.patch.object(mod, "query_claude") as claude, mock.patch.object(mod, "query_kimi") as kimi, mock.patch.object(mod, "query_codex", return_value=mod._normalize_codex(_codex_payload())):
        output = io.StringIO()
        with redirect_stdout(output):
            rc = mod.main(["--codex", "--json"])
    assert (rc, set(json.loads(output.getvalue())["usage"]), claude.called, kimi.called) == (0, {"codex"}, False, False)


def _codex_credit_detail(expires="2026-10-05T06:19:12Z"):
    """The rate-limit-reset-credits payload, in the snake_case the endpoint
    really returns -- including an ISO `expires_at`, where the window payload
    carries epoch seconds."""
    return {"available_count": 1, "credits": [{"id": "RateLimitResetCredit_abc", "reset_type": "codexRateLimits", "status": "available", "granted_at": "2026-09-05T06:19:12Z", "expires_at": expires, "title": "Full reset", "description": "One free rate limit reset."}]}


def _codex_routing_get(responses):
    """A _get_retry stand-in that answers per URL and records the call order."""
    calls = []

    def fake(url, headers):
        del headers
        calls.append(url)
        if url not in responses:
            raise AssertionError("unexpected GET: " + url)
        answer = responses[url]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return fake, calls


def test_codex_names_the_banked_resets_from_the_credit_endpoint(tmp):
    """The usage payload carries only a COUNT of banked resets. Which credit it
    is, and when it expires, live behind a second endpoint -- the same split
    codex-rs makes between get_rate_limits_for_usage and
    list_rate_limit_reset_credits -- so the count alone would leave the note
    unable to name what it is telling you to spend."""
    mod = _util.load(USAGE_QUERY, "usage_query_codex_credit_detail")
    mod.CODEX_AUTH = os.path.join(tmp, "auth.json")
    _write_codex_auth(mod.CODEX_AUTH, 86400)
    fake, calls = _codex_routing_get({"https://chatgpt.com/backend-api/wham/usage": _wham_payload(), "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits": _codex_credit_detail()})
    with mock.patch.object(mod, "_get_retry", side_effect=fake):
        got = mod._codex_rate_limits()
    assert calls == ["https://chatgpt.com/backend-api/wham/usage", "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits"]
    banked = got["rateLimitResetCredits"]["credits"]
    assert [c["id"] for c in banked] == ["RateLimitResetCredit_abc"]
    assert banked[0]["expiresAt"] == "2026-10-05T06:19:12Z"  # Stored in the app-server spelling: the wire's snake_case stops here, so the normalizer reads one shape whichever route filled the cache.
    out = mod._normalize_codex(got)
    assert (out["_reset_credits"][0]["title"], "2026-10-05" in out["_reset_credits"][0]["expires_at"]) == ("Full reset", True), out


def test_codex_credit_detail_is_not_fetched_when_there_is_nothing_to_name(tmp):
    mod = _util.load(USAGE_QUERY, "usage_query_codex_credit_none")
    mod.CODEX_AUTH = os.path.join(tmp, "auth.json")
    _write_codex_auth(mod.CODEX_AUTH, 86400)
    payload = _wham_payload()
    payload["rate_limit_reset_credits"] = {"available_count": 0}
    fake, calls = _codex_routing_get({"https://chatgpt.com/backend-api/wham/usage": payload})
    with mock.patch.object(mod, "_get_retry", side_effect=fake):
        got = mod._codex_rate_limits()
    assert (calls, got["rateLimitResetCredits"]["availableCount"]) == (["https://chatgpt.com/backend-api/wham/usage"], 0)


def test_codex_credit_detail_failure_still_reports_the_windows(tmp):
    """The windows are why anyone ran this. A second endpoint that is down
    costs the credit's name, not the whole account."""
    mod = _util.load(USAGE_QUERY, "usage_query_codex_credit_down")
    mod.CODEX_AUTH = os.path.join(tmp, "auth.json")
    _write_codex_auth(mod.CODEX_AUTH, 86400)
    fake, calls = _codex_routing_get({"https://chatgpt.com/backend-api/wham/usage": _wham_payload(), "https://chatgpt.com/backend-api/wham/rate-limit-reset-credits": RuntimeError("credit endpoint is down")})
    with mock.patch.object(mod, "_get_retry", side_effect=fake):
        got = mod._codex_rate_limits()
    out = mod._normalize_codex(got)
    assert (len(calls), got["rateLimitResetCredits"], out["_reset_credits_available"], out.get("_reset_credits") in (None, [])) == (2, {"availableCount": 1}, 1, True)


def test_codex_keeps_the_detail_of_every_spendable_banked_reset(tmp):
    """A banked reset is redeemed BY HAND, so the row a human acts on has to
    name which credit it is and when it dies. Only `available` credits are
    offered -- a redeemed one cannot be spent again -- and they are ordered by
    expiry so the most perishable is read first."""
    del tmp
    mod = _util.load(USAGE_QUERY, "usage_query_codex_credits")
    now = int(time.time())
    payload = _codex_payload(now)
    payload["rateLimitResetCredits"] = {"availableCount": 2, "credits": [
        {"id": "cred_late", "status": "available", "title": "Full reset", "expiresAt": now + 30 * 86400}, {"id": "cred_spent", "status": "redeemed", "title": "Full reset", "expiresAt": now + 86400}, {"id": "cred_soon", "status": "available", "title": "Half reset", "expiresAt": now + 2 * 86400 + 300}]}  # Two days plus a margin: the duration is computed against a clock that has moved on since `now`, and a flat 2d would render as 1d23h on any run slow enough to cross a second.
    got = mod._normalize_codex(payload)
    assert got["_reset_credits_available"] == 2
    assert [c["id"] for c in got["_reset_credits"]] == ["cred_soon", "cred_late"]
    assert got["_reset_credits"][0]["title"] == "Half reset"
    assert got["_reset_credits"][0]["expires_in"] == "2d0h"
