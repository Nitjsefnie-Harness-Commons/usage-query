#!/usr/bin/env python3
"""Provider readings, cache fallback and CLI output with a frozen clock and scripted network."""
import errno
import io
import json
import os
import time
import urllib.error
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import _util
from test_usage_query_behavior import _frozen_clock, _zai_envelope, _zai_sources
from test_usage_query_oauth import _codex_payload
from test_claude_accounts import run


USAGE_QUERY = os.path.join(_util.SCRIPTS, "query.py")
# Inside the z.ai quota envelope's windows (the weekly one resets 2026-09-01).
MOMENT = datetime(2026, 8, 28, 12, 0, tzinfo=timezone.utc)
NOW = MOMENT.timestamp()
STALE_FOR = 5000
# What the z.ai API answers for an account without a Coding Plan, as one site observed it; main() renders the raised error under `errors` the same way.
ZAI_NO_PLAN = {"code": 500, "msg": "当前用户不存在coding plan", "success": False}
ZAI_ERROR = "RuntimeError: z.ai quota API error: 当前用户不存在coding plan"
PROVIDERS = ("claude", "kimi", "codex", "zai")


def _load():
    return _util.load(USAGE_QUERY, "usage_query_stale_error")


class _Rig:
    """One provider with isolated files. Its fetch returns or raises `outcome`."""

    def __init__(self, mod, tmp, provider, stack):
        self.mod, self.provider, self.tmp = mod, provider, tmp
        self.display = {"claude": "Claude", "kimi": "Kimi", "codex": "Codex", "zai": "z.ai"}[provider]
        self.error = "RuntimeError: refresh boom"
        self.outcome = RuntimeError("refresh boom")
        self.ttl = mod.CACHE_TTL
        cred = os.path.join(tmp, provider + "-cred.json")
        Path(cred).write_text("{}", encoding="utf-8")
        session_reset, weekly_reset = "2026-08-28T15:00:00Z", "2026-09-01T00:00:00Z"
        if provider == "claude":
            self.cache, self.payload = os.path.join(tmp, "claude.cache"), {"five_hour": {"utilization": 60, "resets_at": session_reset}, "seven_day": {"utilization": 8, "resets_at": None}, "limits": [{"scope": {"surface": "API"}, "group": "weekly", "percent": 75, "resets_at": weekly_reset}]}
            self.target = "_get_retry"
            self.ttl = mod.CLAUDE_ACCOUNT_CACHE_TTL
            stack.enter_context(mock.patch.object(mod, "CLAUDE_CRED", cred))
            stack.enter_context(mock.patch.object(mod, "CACHE", self.cache))
            stack.enter_context(mock.patch.object(mod, "_claude_access_token", return_value="token"))
        elif provider == "kimi":
            block = {"limit": "100", "remaining": "40", "resetTime": session_reset}
            self.cache, self.payload = os.path.join(tmp, "kimi.cache"), {"limits": [{"window": {"duration": 300, "timeUnit": "MINUTE"}, "detail": block}], "usage": dict(block, remaining="25", resetTime=weekly_reset)}
            self.target = "_get"
            stack.enter_context(mock.patch.object(mod, "KIMI_CRED", cred))
            stack.enter_context(mock.patch.object(mod, "KIMI_CACHE", self.cache))
            stack.enter_context(mock.patch.object(mod, "_kimi_access_token", return_value="token"))
        elif provider == "codex":
            self.cache = os.path.join(tmp, "codex.cache")
            self.payload = _codex_payload(now=NOW)
            self.target = "_codex_rate_limits"
            self.ttl = mod.CODEX_CACHE_TTL
            stack.enter_context(mock.patch.object(mod, "CODEX_CACHE", self.cache))
            stack.enter_context(mock.patch.object(mod, "CODEX_AUTH", cred))
        else:
            self.cache = os.path.join(tmp, "zai.cache")
            self.resets_cache = os.path.join(tmp, "zai-resets.cache")
            self.payload = _zai_envelope()
            self.target = "_get_retry"
            self.error, self.outcome = ZAI_ERROR, ZAI_NO_PLAN
            key_file = os.path.join(tmp, "zai-key")
            Path(key_file).write_text("k" * 49 + "\n", encoding="utf-8")
            stack.enter_context(_zai_sources(mod, files=(key_file,)))
            stack.enter_context(mock.patch.object(mod, "ZAI_CACHE", self.cache))
            stack.enter_context(mock.patch.object(mod, "ZAI_RESETS_CACHE", self.resets_cache))
        self.real, self.fetch = getattr(mod, self.target), mock.Mock(side_effect=self._answer)
        stack.enter_context(mock.patch.object(mod, self.target, self.fetch))
        stack.enter_context(mock.patch.object(mod.time, "time", return_value=NOW))
        stack.enter_context(_frozen_clock(mod, MOMENT))

    def _answer(self, url=None, headers=None):
        if self.provider == "zai" and url == self.mod.ZAI_RESETS_URL:
            raise AssertionError("the reset list was fetched")
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome

    def seed(self, age=STALE_FOR, record=None):
        Path(self.cache).write_text(json.dumps({"fetched_at": NOW - age, "data": self.payload} if record is None else record), encoding="utf-8")

    def unusable(self):
        return [{"fetched_at": at, "data": self.payload} for at in (NOW + 86400, float("inf"), float("-inf"), float("nan"), 10 ** 400, None, "0")] + [{"fetched_at": NOW - 1, "data": [self.payload]}, [self.payload], {"fetched_at": NOW - 1, "data": self.payload, "account": "another"}]

    def succeed(self):
        self.outcome = self.payload

    def main(self, *flags):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = self.mod.main(["--" + self.provider, *flags])
        return rc, out.getvalue(), err.getvalue()

    def entry(self):
        rc, raw, err = self.main("--json")
        got = json.loads(raw)
        assert raw == json.dumps(got, indent=2) + "\n" and self.provider in got["usage"], raw
        return rc, got["usage"][self.provider], got["errors"], err

    def cell(self):
        """The account cell of the table's first row, as the plain run prints
        it (cells are joined by two spaces)."""
        rc, text, err = self.main()
        return rc, text.splitlines()[1].split("  ")[0], text, err


def _each(tmp, check, providers=PROVIDERS):
    """Run `check(rig)` for every provider, each in its own directory."""
    for provider in providers:
        home = os.path.join(tmp, provider)
        os.makedirs(home)
        with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            with ExitStack() as stack:
                try:
                    check(_Rig(_load(), home, provider, stack))
                except AssertionError as exc:
                    raise AssertionError(f"{provider}: {exc}") from exc


def test_a_failed_fetch_served_from_cache_carries_the_error(tmp):
    def check(rig):
        for record in (None, *rig.unusable()):  # With nothing cached the same failure is an error: this pins the "<ExceptionType>: <message>" form `_stale_error` has to repeat.
            if record is not None:
                rig.seed(record=record)
            rc, raw, _ = rig.main("--json")
            got = json.loads(raw)
            assert rc == 1 and got["errors"] == {rig.provider: rig.error}, (record, got)
            assert got["usage"] == {}, got
        rig.seed()
        rc, entry, errors, err = rig.entry()
        assert (entry["_stale_age"], entry.get("_cache_age")) == (STALE_FOR, STALE_FOR if rig.provider == "codex" else None), entry
        assert entry["_stale_error"] == rig.error, entry
        assert rc == 0 and errors == {} and err == "", (rc, errors, err)  # A stale-served provider is still a reading, not a query failure.
        rc, cell, _, err = rig.cell()
        assert cell == f"{rig.display} (cached {STALE_FOR}s; refresh failed: {rig.error})", cell
        assert rc == 0 and err == "", (rc, err)
    _each(tmp, check)


def test_a_fresh_live_read_carries_neither_stale_field(tmp):
    def check(rig):
        rig.succeed()
        for record in (None, *rig.unusable()):
            rig.seed(rig.ttl + 1, record)
            rig.fetch.reset_mock()
            rc, entry, errors, _ = rig.entry()
            assert rc == 0 and errors == {} and rig.fetch.call_count >= 1, (record, rc, errors)
            assert not {"_stale_age", "_stale_error", "_cache_age"} & set(entry), entry
            os.remove(rig.cache)  # the text run reads live too, not the JSON run's snapshot
            rc, cell, text, _ = rig.cell()
            assert cell == rig.display, cell
            assert "refresh failed" not in text and "cached" not in text, text
    _each(tmp, check)


def test_cache_hits_and_refresh_failures_at_the_ttl_boundary(tmp):
    def check(rig):
        assert rig.ttl >= {"claude": 300, "codex": 600}.get(rig.provider, rig.ttl), "a miss there is too expensive to court"
        for age in (0, rig.ttl - 1):
            rig.seed(age)
            rc, entry, errors, _ = rig.entry()
            assert rc == 0 and errors == {} and not {"_stale_age", "_stale_error"} & set(entry), (rc, errors, entry)
            assert entry.get("_cache_age") == (age if rig.provider == "codex" else None), entry
            rc, cell, text, _ = rig.cell()
            assert cell == rig.display + (f" (cached {age}s)" if rig.provider == "codex" else "") and "refresh failed" not in text and rig.fetch.call_count == 0, (text, rig.fetch.call_args_list)

        rig.seed(rig.ttl + 1)
        rc, entry, errors, _ = rig.entry()
        assert rc == 0 and errors == {}, (rc, errors)
        assert rig.fetch.call_count >= 1
        assert entry["_stale_age"] == rig.ttl + 1, entry
        assert entry["_stale_error"] == rig.error, entry
    _each(tmp, check)


def test_non_finite_cached_windows_are_provider_errors(tmp):
    def assert_error(rig):
        rig.seed(0)
        rc, raw, _ = rig.main("--json")
        got = json.loads(raw)
        assert rc == 1 and set(got["errors"]) == {rig.provider} and got["usage"] == {}, got

    def check(rig):
        data = rig.payload
        if rig.provider == "claude":
            data["five_hour"].update(utilization="NaN", resets_at=None)
        elif rig.provider == "kimi":
            for quota in ({"limit": "Infinity", "used": "1"}, {"limit": "0", "used": "NaN"}, {"limit": "0", "remaining": "NaN"}):
                data["usage"] = dict(quota, resetTime=None)
                assert_error(rig)
            for window in ({"duration": "Infinity"}, {"duration": "Infinity", "timeUnit": "unknown"}, {"duration": "1e305", "timeUnit": "TIME_UNIT_HOUR"}):
                data["usage"] = {"limit": "100", "used": "1", "resetTime": None, "window": window}
                assert_error(rig)
            return
        elif rig.provider == "codex":
            data["rateLimits"]["primary"].update(usedPercent="-Infinity", resetsAt=None)
        else:
            data["data"]["limits"][0].update(percentage="NaN", nextResetTime=None)
        assert_error(rig)
    _each(tmp, check)


def test_a_window_without_a_percentage_reads_0_percent(tmp):
    def check(rig):
        data = rig.payload
        if rig.provider == "claude":
            del data["limits"][0]["percent"]
        elif rig.provider == "kimi":
            data["usage"] = {"limit": "0", "resetTime": None}
        elif rig.provider == "codex":
            del data["rateLimits"]["primary"]["usedPercent"]
        else:
            del data["data"]["limits"][0]["percentage"]
        rig.seed(0)
        rc, entry, errors, _ = rig.entry()
        window = {"claude": lambda: entry["_scoped"][0], "kimi": lambda: entry["weekly"]}.get(rig.provider, lambda: entry["five_hour"])()
        assert rc == 0 and errors == {} and window["pct"] == 0, (errors, window)
    _each(tmp, check)


def test_an_over_cap_body_falls_back_to_the_cache_as_a_malformed_one_does(tmp):
    mod = _load()
    real_get, cap, bodies = mod._get, mod.http_request.MAX_BODY, []
    with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}), ExitStack() as stack:
        rig = _Rig(mod, tmp, "kimi", stack)
        rig.fetch.side_effect = real_get
        stack.enter_context(mock.patch(_util.URLOPEN, side_effect=lambda *_a, **_k: nullcontext(bodies[-1])))
        rig.seed()
        for raw, error in ((b"{", "JSONDecodeError: "), (b"{" + b" " * cap + b"}", "BodyTooLarge: ")):
            bodies.append(io.BytesIO(raw))
            rc, entry, errors, _ = rig.entry()
            assert rc == 0 and errors == {} and entry["_stale_age"] == STALE_FOR, (rc, errors, entry)
            assert entry["_stale_error"].startswith(error), entry
        assert bodies[-1].tell() == cap + 1, bodies[-1].tell()


def test_a_429_holds_every_later_run_off_the_endpoint_until_the_backoff_ends(tmp):
    def check(rig):  # Claude's hold reads the inference headers instead: test_claude_backoff.py
        Path(rig.tmp, "codex-cred.json").write_text(json.dumps({"tokens": {"access_token": "opaque-token", "account_id": "a"}}), encoding="utf-8")
        rig.fetch.side_effect, note = rig.real, time.strftime("HTTPError: HTTP Error 429: backing off until %H:%M:%S", time.localtime(NOW + 3600))
        rig.seed()
        with mock.patch(_util.URLOPEN, side_effect=urllib.error.HTTPError("u", 429, "Too Many Requests", {"Retry-After": "3600"}, io.BytesIO(b""))) as urlopen:  # Codex's 429 is the __cause__ of a RuntimeError
            first, record, second = rig.entry()[1], json.loads(Path(rig.cache).read_text(encoding="utf-8")), rig.entry()[1]
            rig.seed(record={"backoff": record["backoff"]})
            rc, raw, _ = rig.main("--json")
        assert first["_stale_error"] == ("RuntimeError: Codex rate-limit request failed (HTTP 429)" if rig.provider == "codex" else "HTTPError: HTTP Error 429: Too Many Requests"), first
        assert (record["fetched_at"], record["data"], record["backoff"]) == (NOW - STALE_FOR, rig.payload, {"streak": 1, "until": NOW + 3600}), record
        assert urlopen.call_count == 1 and (second["_stale_age"], second["_stale_error"], second.get("_cache_age")) == (STALE_FOR, note, STALE_FOR if rig.provider == "codex" else None) and rc == 1 and json.loads(raw)["errors"] == {rig.provider: "RuntimeError: " + note}, (urlopen.call_args_list, second, raw)
        rig.fetch.side_effect, rig.outcome, record["backoff"]["until"] = rig._answer, rig.payload, NOW  # the hold is over
        rig.seed(record=record)
        assert "_stale_error" not in rig.entry()[1] and "backoff" not in json.loads(Path(rig.cache).read_text(encoding="utf-8"))
    _each(tmp, check, PROVIDERS[1:])


def test_a_cached_reading_ends_when_a_window_in_it_resets(tmp):
    def check(rig):
        rig.succeed()
        reset = NOW + 3600 * (4 if rig.provider == "codex" else 3)
        for fetched, now, ended in ((-2, -1, False), (-1, 0, True), (0, 1, False)):  # a reset no later than the fetch is the server's lag
            rig.fetch.reset_mock()
            rig.seed(record={"fetched_at": reset + fetched, "data": rig.payload})
            with mock.patch.object(rig.mod.time, "time", return_value=reset + now):
                rig.entry()
            assert rig.fetch.called is ended, (fetched, now)
    _each(tmp, check)


def test_cached_windows_keep_their_own_pace_and_recovery(tmp):
    def check(rig):
        rig.seed(0)
        _, reading, _, _ = rig.entry()
        five = reading["five_hour"]
        expected = {"codex": (20, None), "zai": (40, None)}.get(rig.provider, (40, "1h00m"))
        assert (five["pace_pct"], five["recover_in"]) == expected, five
        if rig.provider in ("claude", "kimi"):
            weekly = reading["_scoped"][0] if rig.provider == "claude" else reading["weekly"]
            assert (weekly["pace_pct"], weekly["recover_in"]) == (50, "1d18h"), weekly
            row = rig.mod._table_rows(rig.display, reading)[0]
            assert (row[2], row[3], row[6]) == ("60%", "40%", "OVER PACE (on pace in 1h00m)"), row
    _each(tmp, check)


def test_json_writer_leaves_stdout_empty_on_a_non_finite_value(tmp):
    del tmp
    mod = _load()
    with mock.patch.object(mod, "query_claude", return_value={"extra": [1, float("inf")]}):
        rc, raw, _ = run(mod, "--json")
    assert rc != 0 and raw == "", (rc, raw)


def test_claude_lock_timeout_and_pending_swap_fallbacks_carry_no_error(tmp):
    for name, exc_name in (("lock", "LockTimeout"), ("swap", "_ClaudeSwapPending")):
        home = os.path.join(tmp, name)
        os.makedirs(home)
        with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}), ExitStack() as stack:
            rig = _Rig(_load(), home, "claude", stack)
            stack.enter_context(mock.patch.object(rig.mod, "_claude_access_token", side_effect=getattr(rig.mod.locks if name == "lock" else rig.mod, exc_name)("held")))
            rig.seed()
            rc, entry, errors, err = rig.entry()
            assert rc == 0 and errors == {} and err == "", (name, rc, errors)
            assert entry["_stale_age"] == STALE_FOR, (name, entry)
            assert "_stale_error" not in entry, (name, entry)
            rc, cell, text, _ = rig.cell()
            assert cell == f"Claude (cached {STALE_FOR}s)", (name, cell)
            assert "refresh failed" not in text, (name, text)
            assert rig.fetch.call_count == 0, (name, rig.fetch.call_args_list)


def test_a_claude_or_kimi_refresh_serves_the_cache_only_when_it_never_reached_the_token_endpoint(tmp):
    expired = {"claude": {"claudeAiOauth": {"accessToken": "at-old", "refreshToken": "rt-old", "expiresAt": 0}}, "kimi": {"access_token": "at-old", "refresh_token": "rt-old", "expires_at": 0}}
    unreachable = urllib.error.URLError(OSError(errno.ENETUNREACH, "Network is unreachable"))
    sent = (TimeoutError("The read operation timed out"), *(urllib.error.HTTPError("https://token.invalid/", code, "Refused", {}, None) for code in (400, 429)))
    for n, (provider, failure) in enumerate([(p, f) for p in expired for f in (unreachable, urllib.error.URLError(TimeoutError("timed out")), *sent)]):
        home = os.path.join(tmp, str(n))
        os.makedirs(home)
        with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}), ExitStack() as stack:
            mod = _load()
            name = f"_{provider}_access_token"
            refresh = getattr(mod, name)
            rig = _Rig(mod, home, provider, stack)
            for patch in (mock.patch.object(mod, name, refresh), mock.patch(_util.URLOPEN, side_effect=failure), mock.patch.object(mod, "_kimi_client_id", return_value="public-client")):
                stack.enter_context(patch)
            Path(home, provider + "-cred.json").write_text(json.dumps(expired[provider]), encoding="utf-8")
            for seeded in (False, True):
                if seeded:
                    rig.seed()
                rc, raw, _ = rig.main("--json")
                got = json.loads(raw)
                if seeded and failure not in sent:
                    assert rc == 0 and got["errors"] == {}, (provider, failure, got)
                    assert got["usage"][provider]["_stale_age"] == STALE_FOR and got["usage"][provider]["_stale_error"] == f"URLError: {failure}", (provider, got)
                else:
                    assert rc == 1 and list(got["errors"]) == [provider] and got["usage"] == {} and (failure in sent or got["errors"][provider] == f"URLError: {failure}"), (provider, failure, seeded, got)
            assert rig.fetch.call_count == 0 and "backoff" not in Path(rig.cache).read_text(encoding="utf-8"), (rig.fetch.call_args_list, failure)  # a token-endpoint 429 holds nothing


def test_zai_reset_list_read_without_live_carries_no_stale_error(tmp):
    """A failed quota fetch never asks for the reset list, which would add a second timeout in front of
    rows that are ready: its stale cache answers (live=False), or none, and neither it nor the quota
    entry may report a failure that belongs to the quota call alone."""
    with mock.patch.dict(os.environ, {"HOME": tmp, "USERPROFILE": tmp}), ExitStack() as stack:
        rig = _Rig(_load(), tmp, "zai", stack)
        rig.seed()
        assert "_weekly_resets" not in rig.entry()[1]  # none cached, none fetched
        envelope = {"code": 200, "msg": "ok", "success": True, "data": {"weekResets": [{"recordId": 1, "grantType": "DIRECT", "expireTime": "2026-10-29 00:13:36", "available": True}]}}
        Path(rig.resets_cache).write_text(json.dumps({"fetched_at": NOW - STALE_FOR, "data": envelope}), encoding="utf-8")
        rc, entry, errors, _ = rig.entry()
        assert rc == 0 and errors == {}, (rc, errors)
        assert entry["_stale_error"] == ZAI_ERROR, entry
        assert entry["_weekly_resets"]["stale_age"] == STALE_FOR, entry
        assert "_stale_error" not in entry["_weekly_resets"], entry
        assert [c.args[0] for c in rig.fetch.call_args_list] == [rig.mod.ZAI_URL] * 2, rig.fetch.call_args_list


def test_cached_fetch_reports_an_error_only_for_a_fetch_that_raised(tmp):
    mod = _load()
    path = os.path.join(tmp, "cache.json")
    Path(path).write_text(json.dumps({"fetched_at": time.time() - 600, "data": {"v": 1}}), encoding="utf-8")
    never = mock.Mock(side_effect=AssertionError("fetched"))
    # live=False: no attempt, so no error to report.
    assert mod._cached_fetch(path, never, None, live=False)[0] == {"v": 1}
    assert mod._cached_fetch(path, never, None, live=False)[2:] == (None,)
    never.assert_not_called()
    # live: the attempt raised, so the error is reported in `errors` form.
    failing = mock.Mock(side_effect=ValueError("down"))
    data, age, error = mod._cached_fetch(path, failing, None)
    assert data == {"v": 1} and 599 <= age <= 700, (data, age)
    assert error == "ValueError: down", error
    # A success is neither stale nor in error.
    ok = mock.Mock(return_value={"v": 2})
    assert mod._cached_fetch(path, ok, None) == ({"v": 2}, 0, None)
    # Nothing cached and no fetch allowed still raises, as before.
    os.remove(path)
    try:
        mod._cached_fetch(path, never, None, live=False)
    except LookupError:
        pass
    else:
        raise AssertionError("no cache and no fetch did not raise")
