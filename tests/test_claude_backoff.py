"""A 429 keeps later runs off that account's usage endpoint until the backoff expires, doubling to a cap; the header probe still runs, a failed one at most once a cache TTL."""
import io
import json
import os
import sys
import time
import urllib.error
from pathlib import Path
from unittest import mock

import _util
from test_claude_accounts_lock import switch_error

USAGE_QUERY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "usage_query_lib", "query.py")
PAYLOAD = {"five_hour": {"utilization": 7, "resets_at": None}, "seven_day": {"utilization": 8, "resets_at": None}}


def rig(tmp, name, cached_age):
    mod = _util.load(USAGE_QUERY, name)
    cache = os.path.join(tmp, "claude-usage.json")
    cred = os.path.join(tmp, "credentials.json")
    Path(cred).write_text("{}", encoding="utf-8")
    Path(cache).write_text(json.dumps({"fetched_at": time.time() - cached_age, "data": PAYLOAD}), encoding="utf-8")
    return mod, cache, cred


def throttled(retry_after=None):
    headers = {"Retry-After": str(retry_after)} if retry_after else {}
    return urllib.error.HTTPError("u", 429, "Too Many Requests", headers, io.BytesIO(b""))


def query(mod, cache, cred, fetch, probe=RuntimeError("no probe"), scoped=None):
    with mock.patch.object(mod, "_claude_access_token", return_value="t"), mock.patch.object(mod, "_claude_header_probe", side_effect=probe), mock.patch.object(mod, "_claude_scoped_probe", return_value=scoped or {}), mock.patch.object(mod, "_get_retry", side_effect=fetch) as get:
        return mod.query_claude(cred, cache), get


def test_consecutive_429s_double_the_backoff_up_to_the_cap(tmp):
    mod, cache, cred = rig(tmp, "uq_backoff_double", cached_age=600)
    delays = []
    for _ in range(6):
        record = json.load(open(cache, encoding="utf-8"))
        if "backoff" in record:
            record["backoff"]["until"] = 0  # let the next attempt through
            json.dump(record, open(cache, "w", encoding="utf-8"))
        query(mod, cache, cred, throttled())
        delays.append(round(json.load(open(cache, encoding="utf-8"))["backoff"]["until"] - time.time(), -1))
    base, cap = mod.cache_store.BACKOFF_BASE, mod.cache_store.BACKOFF_CAP
    assert delays == [min(cap, base * 2 ** n) for n in range(6)], delays
    for streak, delay, retry_after in ((10 ** 12, cap, None), (float("inf"), base, None), ("x", base, None), (-5, base, None), (-(10 ** 400), base, None), (0, base * 3, base * 3), (0, cap, cap * 10)):  # huge: no 2 ** (streak - 1); not a number: none; a Retry-After past the doubled delay, to the cap
        json.dump({"fetched_at": 0, "data": PAYLOAD, "backoff": {"streak": streak, "until": 0}}, open(cache, "w", encoding="utf-8"))
        query(mod, cache, cred, throttled(retry_after))
        assert round(json.load(open(cache, encoding="utf-8"))["backoff"]["until"] - time.time(), -1) == delay, (streak, retry_after)


def test_a_failed_probe_waits_one_cache_ttl_and_a_success_clears_the_backoff(tmp):
    mod, cache, cred = rig(tmp, "uq_backoff_probe_failed", cached_age=3600)
    probe, ttl, hold = mock.Mock(side_effect=throttled()), mod.CLAUDE_ACCOUNT_CACHE_TTL, AssertionError("fetched inside the backoff")

    def step(fetch, change, runs=1):
        record = json.load(open(cache, encoding="utf-8"))
        json.dump(record | change(record), open(cache, "w", encoding="utf-8"))
        for _ in range(runs):
            got, get = query(mod, cache, cred, fetch, probe=probe)
        return got, get, json.load(open(cache, encoding="utf-8"))
    for probes, change in enumerate((lambda r: {"backoff": {"streak": 1, "until": time.time() + 3000}}, lambda r: {"probe_failed_at": r["probe_failed_at"] - ttl}), 1):
        got, get, record = step(hold, change, runs=3)  # three runs in the backoff send one probe, and one more once it is a TTL old
        assert (get.call_count, probe.call_count, record["backoff"]["streak"]) == (0, probes, 1) and "backing off" in got["_stale_error"] and got["_scoped_unread"] == got["_stale_error"] and mod._table_rows("Claude", got)[0][0].count("backing off") == 1, got  # no limits[] cached anywhere; the name says it once
        assert 3600 <= got["_stale_age"] < 3660 and 3600 <= time.time() - record["fetched_at"] < 3660, (got, record)
    got, get, record = step(throttled(), lambda r: {"backoff": {**r["backoff"], "until": 0}})  # retried at its expiry, the probe still held
    assert (get.call_count, probe.call_count, record["backoff"]["streak"], "probe_failed_at" in record, got["weekly"]["pct"]) == (1, 2, 2, True, 8) and "429" in got["_stale_error"], record
    probe.side_effect = lambda _t: {"seven_day": {"utilization": 49.0, "resets_at": None}}
    got, get, record = step(hold, lambda r: {"probe_failed_at": r["probe_failed_at"] + ttl})  # a time ahead of the clock holds nothing
    assert (get.call_count, probe.call_count, got["weekly"]["pct"], "_stale_error" in got, "probe_failed_at" in record) == (0, 3, 49.0, False, False), (got, record)
    got, get, record = step(lambda *_: PAYLOAD, lambda r: {"fetched_at": 0, "backoff": {**r["backoff"], "until": 0}, "probe_failed_at": time.time()})
    assert get.call_count == 1 and "_stale_error" not in got and not {"backoff", "probe_failed_at"} & set(record), (got, record)
    json.dump({"backoff": {"streak": 1, "until": time.time() + 300}}, open(cache, "w", encoding="utf-8"))  # nothing cached: a failed probe raises the hold
    assert "backing off" in switch_error(query, mod, cache, cred, hold, probe=throttled(), case="a failed probe with nothing cached")


def test_a_lost_limits_list_is_read_from_the_same_accounts_other_cache_or_marked_unread(tmp):
    mod = _util.load(USAGE_QUERY, "uq_backoff_twin")
    accounts = Path(mod.CLAUDE_CRED).parent / "accounts"
    accounts.mkdir(parents=True)
    os.makedirs(os.path.dirname(mod.CACHE))
    for path, text in ((mod.CLAUDE_CRED, "{}"), (accounts / "alpha.json", "{}"), (accounts / "beta.json", "{}"), (accounts / "live", "alpha")):  # no ~/.claude.json: no account uuid
        Path(path).write_text(text, encoding="utf-8")
    stash, listed = str(accounts / ".alpha.usage-cache"), [{"group": "weekly", "scope": {"model": {"display_name": "ModelX"}}, "percent": 40, "resets_at": None}]
    probed, fresh = {"seven_day": {"utilization": 49.0, "resets_at": None}}, {("ModelX", "weekly"): {"percent": 60.0, "resets_at": None}}
    other, held = {"account": ["a", "b"], "data": {**PAYLOAD, "limits": listed}}, {"account": ["alpha", None], "data": {"seven_day": PAYLOAD["seven_day"]}, "backoff": {"streak": 1, "until": time.time() + 300}}
    both = listed + [{**listed[0], "scope": {"model": {"display_name": "ModelY"}}}, "malformed", {"scope": "malformed"}]  # malformed entries are skipped
    for cred, own, seed, twin, owner, limits, scoped, rows, unread in (  # the other cache gives names only: a scope this run did not read is dropped and marked
            (mod.CLAUDE_CRED, mod.CACHE, other, stash, "alpha", listed, fresh, ["60% 7d:ModelX"], False), (mod.CLAUDE_CRED, mod.CACHE, other, stash, "alpha", listed, {}, [], True),
            (mod.CLAUDE_CRED, mod.CACHE, other, stash, "alpha", both, fresh, ["60% 7d:ModelX"], True), (mod.CLAUDE_CRED, mod.CACHE, held, stash, "alpha", listed, fresh, ["60% 7d:ModelX"], False),
            (str(accounts / "alpha.json"), stash, other, mod.CACHE, ["alpha", None], listed, fresh, ["60% 7d:ModelX"], False), (mod.CLAUDE_CRED, mod.CACHE, other, stash, "alpha", [], fresh, [], False),
            (str(accounts / "beta.json"), str(accounts / ".beta.usage-cache"), other, mod.CACHE, ["alpha", None], listed, fresh, [], True),
            (mod.CLAUDE_CRED, mod.CACHE, other, stash, "beta", listed, fresh, [], True), (mod.CLAUDE_CRED, mod.CACHE, other, stash, None, listed, fresh, [], True)):  # another account's, or no account named: not read
        Path(own).write_text(json.dumps({"fetched_at": time.time() - 3600, **seed}), encoding="utf-8")  # filed under another identity, or held with no list
        Path(twin).write_text(json.dumps({"fetched_at": time.time() - 600, "data": {**PAYLOAD, "limits": limits}} | ({"account": owner} if owner else {})), encoding="utf-8")
        for run in range(2):  # the 429, then a run inside its backoff reading the record the first wrote
            got, get = query(mod, own, cred, throttled(), probe=lambda _t: probed, scoped=scoped)
            table, record = mod._table_rows("Claude", got), json.load(open(own, encoding="utf-8"))
            cells = [f"{row[2]} {row[1]}" for row in table]
            assert cells == ["49% 7d", *rows], (owner, limits, cells)
            assert (get.call_count, record["backoff"]["streak"], "_stale_error" in got, ("limits" in record["data"]) is (bool(rows) or not unread)) == (0 if seed is held else 1 - run, 1, False, True), (owner, run, got, record)
            note = time.strftime("HTTPError: HTTP Error 429: backing off until %H:%M:%S", time.localtime(record["backoff"]["until"])) if unread else None
            assert (got.get("_scoped_unread"), table[0][0]) == (note, "Claude" + (f" (per-model caps not read: {note})" if note else "")), (owner, run, got)
    Path(mod.CACHE).write_text(json.dumps({"fetched_at": time.time() - 3600, **held}), encoding="utf-8")
    Path(stash).write_text(json.dumps({"fetched_at": time.time() - 600, "account": "alpha", "data": {**PAYLOAD, "limits": listed}}), encoding="utf-8")
    for run in range(2):  # a failed probe, then one held: a borrowed name is never written back
        got, _ = query(mod, mod.CACHE, mod.CLAUDE_CRED, throttled(), probe=RuntimeError("no probe"), scoped=fresh)
        assert ("_scoped" in got, "limits" in json.load(open(mod.CACHE, encoding="utf-8"))["data"], got["_scoped_unread"] == got["_stale_error"]) == (False, False, True), (run, got)


def test_a_row_the_header_reading_did_not_refresh_carries_its_own_age(tmp):
    mod, cache, cred = rig(tmp, "uq_backoff_scoped", cached_age=600)
    record = json.load(open(cache, encoding="utf-8"))
    record["data"] = {**PAYLOAD, "limits": [{"group": "weekly", "scope": {"model": {"display_name": name}}, "percent": 40, "resets_at": None} for name in ("ModelX", "ModelY")]}
    json.dump(record, open(cache, "w", encoding="utf-8"))
    probed = {"seven_day": {"utilization": 85.0, "resets_at": None}}
    live = {("ModelX", "weekly"): {"percent": 60.0, "resets_at": None}}
    for _ in range(2):  # the age is the full reading's, so a second header reading does not reset it
        got, _ = query(mod, cache, cred, throttled(), probe=lambda _t: probed, scoped=live)
        fresh, old = got["_scoped"]
        assert (fresh["pct"], "stale_age" in fresh, old["pct"]) == (60.0, False, 40.0), got
        assert 600 <= old["stale_age"] < 660 and 600 <= got["five_hour"]["stale_age"] < 660 and got["five_hour"]["pct"] == 7, got
        assert "stale_age" not in got["weekly"] and "_stale_age" not in got, got
        labels = [row[1] for row in mod._table_rows("Claude", got)]
        assert labels[2] == "7d:ModelX" and labels[3].startswith("7d:ModelY (cached 6"), labels
        record = json.load(open(cache, encoding="utf-8"))
        record["fetched_at"] -= mod.CLAUDE_ACCOUNT_CACHE_TTL  # past the TTL for the second pass
        record["backoff"]["until"] = 0
        json.dump(record, open(cache, "w", encoding="utf-8"))
    full = {**PAYLOAD, "limits": [{"group": "weekly", "scope": {"surface": "s"}, "percent": 1, "resets_at": None}]}
    got, _ = query(mod, cache, cred, lambda *_: full)
    assert "stale_age" not in got["_scoped"][0] and "stale_age" not in got["five_hour"], got


def test_the_header_probes_read_each_window_as_a_percentage_from_a_request_on_its_model(tmp):
    mod = _util.load(USAGE_QUERY, "uq_backoff_scoped_probe")
    asked = []

    def urlopen(request, **_):
        asked.append(request.data and json.loads(request.data)["model"])
        response = io.BytesIO(json.dumps(listing).encode())
        response.headers = {"anthropic-ratelimit-unified-5h-utilization": "0.07", "anthropic-ratelimit-unified-7d-utilization": "0.49", "anthropic-ratelimit-unified-7d-reset": "86400", "anthropic-ratelimit-unified-7d_oi-utilization": "0.21", "anthropic-ratelimit-unified-7d_oi-reset": "86400"}
        return response
    listing = {"data": [{"id": "model-x-2", "display_name": "Vendor ModelX 2"}, {"id": "model-x-1", "display_name": "Vendor ModelX 1"}, {"id": "model-xl-9", "display_name": "Vendor ModelXL 9"}]}
    limits = [{"group": "weekly", "scope": {"model": {"display_name": name}}} for name in ("ModelX", "Absent")] + [{"group": "weekly", "scope": None}]
    with mock.patch(_util.URLOPEN, side_effect=urlopen):
        live, probed = mod._claude_scoped_probe("t", limits), mod._claude_header_probe("t")
    assert ([model for model in asked if model], live, probed) == (["model-x-2", mod.claude_probe.PROBE_MODEL], {("ModelX", "weekly"): {"percent": 21.0, "resets_at": "1970-01-02T00:00:00Z"}}, {"five_hour": {"utilization": 7.0, "resets_at": None}, "seven_day": {"utilization": 49.0, "resets_at": "1970-01-02T00:00:00Z"}}), (asked, live, probed)


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "claudebackoff_"))
