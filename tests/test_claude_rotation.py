"""A Claude refresh killed after the token grant loses nothing: the next refresh of that account adopts the rotated pair, and the log shows both."""
import contextlib
import errno
import fnmatch
import json
import os
import sys
from pathlib import Path
from unittest import mock

import _util
from test_claude_accounts import credentials, install, setup
from test_claude_accounts_lock import swap
from test_refresh_coordination import LIVE_REFRESH, fp, live_oauth, log_lines, posting

NEWER = {"access_token": "newer-access", "refresh_token": "newer-refresh", "expires_in": 3600}


class Killed(BaseException):
    """A kill at a patched point: no `except Exception` handler sees it."""


def killed(mod, point):
    """Kill the run waiting for `.storage-write.lock`, or at a credential file's replace, leaving its temp file as a kill does."""
    dead = []

    def at(real, pattern, once_dead=False):
        def call(path, *args):
            if fnmatch.fnmatch(os.path.basename(path), pattern) and (dead or not once_dead):
                dead.append(path)
                raise Killed(point)
            return real(path, *args)
        return call
    if point == "storage-lock":
        return mock.patch.object(mod.locks, "mkdir_lock", side_effect=at(mod.locks.mkdir_lock, ".storage-write.lock"))
    stack = contextlib.ExitStack()
    stack.enter_context(mock.patch.object(mod.os, "replace", side_effect=at(os.replace, ".credentials.*.tmp")))
    stack.enter_context(mock.patch.object(mod.os, "remove", side_effect=at(os.remove, ".credentials.*.tmp", once_dead=True)))
    return stack


def pending(directory):
    return sorted(p.name.rsplit(".", 1)[1] for p in Path(directory).iterdir() if p.name.endswith((".rotation", ".tmp")))


def test_a_refresh_killed_after_the_grant_is_adopted_by_the_next_refresh_of_that_account(tmp):
    for route, point in (("live", "storage-lock"), ("live", "replace"), ("stash", "replace")):
        name, sent = ("alpha", "live-token-refresh") if route == "live" else ("beta", "beta-token-refresh")
        with setup(os.path.join(tmp, f"{route}-{point}"), {}, {sent: LIVE_REFRESH["live-token-refresh"]}) as (mod, accounts, http):
            assert Path(mod.claude_rotation.__file__).samefile(_util.script("claude_rotation.py")), "not this checkout's claude_rotation"
            install(accounts, beta_stale=True)
            credentials(Path(mod.CLAUDE_CRED), "live-token", stale=True)
            path = Path(mod.CLAUDE_CRED) if route == "live" else accounts / "beta.json"
            old = path.read_bytes()
            with killed(mod, point), contextlib.suppress(Killed):
                mod._claude_access_token(str(path), {})
            assert path.read_bytes() == old and http.calls == [("refresh", sent)], (route, point)
            assert pending(path.parent) == (["rotation", "tmp"] if point == "replace" else ["rotation"]), (route, point, pending(path.parent))
            assert os.name == "nt" or next(path.parent.glob(".credentials.*.rotation")).stat().st_mode & 0o777 == 0o600, "the record is not mode 0600"
            assert mod._claude_access_token(str(path), {}) == "new-access", (route, point)
            assert http.calls == [("refresh", sent)], ("posted the consumed refresh token", route, point, http.calls)
            assert json.loads(path.read_text(encoding="utf-8"))["claudeAiOauth"]["refreshToken"] == "new-refresh", (route, point)
            assert pending(path.parent) == [], (route, point, pending(path.parent))
            assert log_lines(accounts, "new-refresh") == [(name, fp(sent), os.path.normpath(path), outcome) for outcome in ("sent", "adopted rt_new=" + fp("new-refresh"))], (route, point)


def test_a_pending_rotation_is_dropped_once_its_predecessor_is_replaced_and_refreshed_once_stale(tmp):
    stale = {**LIVE_REFRESH["live-token-refresh"], "expires_in": 0}
    for case, first, then in (("replaced", LIVE_REFRESH["live-token-refresh"], "cc-rotated-refresh"), ("stale", stale, "new-refresh")):
        with setup(os.path.join(tmp, case), {}, {"live-token-refresh": first, then: NEWER}) as (mod, accounts, http):
            install(accounts)
            credentials(Path(mod.CLAUDE_CRED), "live-token", stale=True)
            with killed(mod, "replace"), contextlib.suppress(Killed):
                mod._claude_access_token(mod.CLAUDE_CRED, {})
            if case == "replaced":
                credentials(Path(mod.CLAUDE_CRED), "cc-rotated", stale=True)
            assert mod._claude_access_token(mod.CLAUDE_CRED, {}) == "newer-access", case
            assert http.calls == [("refresh", "live-token-refresh"), ("refresh", then)], (case, http.calls)
            assert live_oauth(mod)["claudeAiOauth"]["refreshToken"] == "newer-refresh" and pending(Path(mod.CLAUDE_CRED).parent) == [], case
            assert [line[3] for line in log_lines(accounts)] == ["sent", *(["adopted rt_new=" + fp("new-refresh")] if case == "stale" else []), "sent", "ok rt_new=" + fp("newer-refresh")], case


def test_a_swap_after_the_kill_hands_the_rotated_pair_to_the_stash_refresh(tmp):
    with setup(tmp, {}, LIVE_REFRESH) as (mod, accounts, http):
        install(accounts)
        credentials(Path(mod.CLAUDE_CRED), "live-token", stale=True)
        with killed(mod, "storage-lock"), contextlib.suppress(Killed):
            mod._claude_access_token(mod.CLAUDE_CRED, {})
        swap(accounts, "beta")
        with killed(mod, "replace"), contextlib.suppress(Killed):  # the adopting run dies too
            mod._claude_access_token(str(accounts / "alpha.json"), {})
        assert mod._claude_access_token(str(accounts / "alpha.json"), {}) == "new-access" and http.calls == [("refresh", "live-token-refresh")], http.calls
        assert json.loads((accounts / "alpha.json").read_text(encoding="utf-8"))["claudeAiOauth"]["refreshToken"] == "new-refresh"
        assert pending(Path(mod.CLAUDE_CRED).parent) == pending(accounts) == [], (pending(Path(mod.CLAUDE_CRED).parent), pending(accounts))


def test_a_login_during_the_post_then_a_killed_stash_save_leaves_the_pair_to_that_stash(tmp):
    with setup(tmp, {}, {**LIVE_REFRESH, "other-login-refresh": NEWER}) as (mod, accounts, http):
        install(accounts)
        credentials(Path(mod.CLAUDE_CRED), "live-token", stale=True)
        with posting(http, lambda: credentials(Path(mod.CLAUDE_CRED), "other-login", stale=True)), killed(mod, "replace"), contextlib.suppress(Killed):
            mod._claude_access_token(mod.CLAUDE_CRED, {})
        assert (pending(Path(mod.CLAUDE_CRED).parent), pending(accounts)) == ([], ["rotation", "tmp"])
        assert mod._claude_access_token(mod.CLAUDE_CRED, {}) == "newer-access" and pending(accounts) == ["rotation", "tmp"], "a refresh of another pair dropped the record its stash still needs"
        (accounts / "live").write_text("beta\n", encoding="utf-8")  # the switcher files the new login under another name
        assert mod._claude_access_token(str(accounts / "alpha.json"), {}) == "new-access" and http.calls == [("refresh", "live-token-refresh"), ("refresh", "other-login-refresh")], http.calls
        assert json.loads((accounts / "alpha.json").read_text(encoding="utf-8"))["claudeAiOauth"]["refreshToken"] == "new-refresh"
        assert pending(Path(mod.CLAUDE_CRED).parent) == pending(accounts) == [], (pending(Path(mod.CLAUDE_CRED).parent), pending(accounts))


def test_a_pair_saved_to_a_tokenless_stash_goes_to_that_stash_alone_and_a_temp_stays_beside_its_record(tmp):
    real_open = os.open

    def unrecordable(path, *args, **kwargs):
        if os.path.basename(os.path.dirname(path)) == "accounts" and path.endswith(".rotation"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(path, *args, **kwargs)
    for case in ("tokenless", "unrecorded"):
        with setup(os.path.join(tmp, case), {}, {**LIVE_REFRESH, "other-login-refresh": NEWER}) as (mod, accounts, http):
            install(accounts)
            credentials(Path(mod.CLAUDE_CRED), "live-token", stale=True)
            for name in ("alpha", "beta") if case == "tokenless" else ():
                (accounts / f"{name}.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": name, "expiresAt": 0}}), encoding="utf-8")
            with posting(http, lambda live=Path(mod.CLAUDE_CRED): credentials(live, "other-login", stale=True)), killed(mod, "replace"), mock.patch.object(os, "open", side_effect=unrecordable) if case == "unrecorded" else contextlib.nullcontext(), contextlib.suppress(Killed):
                mod._claude_access_token(mod.CLAUDE_CRED, {})
            if case == "unrecorded":
                assert (pending(Path(mod.CLAUDE_CRED).parent), pending(accounts)) == (["rotation", "tmp"], []), "the temp file sits apart from the record that covers it"
                continue
            (accounts / "live").write_text("gamma\n", encoding="utf-8")
            with contextlib.suppress(RuntimeError):
                mod._claude_access_token(str(accounts / "beta.json"), {})
            assert "refreshToken" not in json.loads((accounts / "beta.json").read_text(encoding="utf-8"))["claudeAiOauth"] and pending(accounts) == ["rotation", "tmp"], "another tokenless file took the pair"
            assert mod._claude_access_token(str(accounts / "alpha.json"), {}) == "new-access" and http.calls == [("refresh", "live-token-refresh")] and pending(accounts) == [], http.calls
            assert json.loads((accounts / "alpha.json").read_text(encoding="utf-8"))["claudeAiOauth"]["refreshToken"] == "new-refresh"


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "clauderotation_"))
