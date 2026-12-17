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
    query(mod, cache, cred, throttled(retry_after=cap * 10))
    assert json.load(open(cache, encoding="utf-8"))["backoff"]["until"] - time.time() <= cap
    for streak, delay in ((10 ** 12, cap), (float("inf"), base), ("x", base), (-5, base), (-(10 ** 400), base)):  # huge: no 2 ** (streak - 1); not a number: none
        json.dump({"fetched_at": 0, "data": PAYLOAD, "backoff": {"streak": streak, "until": 0}}, open(cache, "w", encoding="utf-8"))
        query(mod, cache, cred, throttled())
        assert round(json.load(open(cache, encoding="utf-8"))["backoff"]["until"] - time.time(), -1) == delay, streak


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
        assert (get.call_count, probe.call_count, record["backoff"]["streak"]) == (0, probes, 1) and "backing off" in got["_stale_error"], got
        assert 3600 <= got["_stale_age"] < 3660 and 3600 <= time.time() - record["fetched_at"] < 3660, (got, record)
    got, get, record = step(throttled(), lambda r: {"backoff": {**r["backoff"], "until": 0}})  # retried at its expiry, the probe still held
    assert (get.call_count, probe.call_count, record["backoff"]["streak"], "probe_failed_at" in record, got["weekly"]["pct"]) == (1, 2, 2, True, 8) and "429" in got["_stale_error"], record
    probe.side_effect = lambda _t: {"seven_day": {"utilization": 49.0, "resets_at": None}}
    got, get, record = step(hold, lambda r: {"probe_failed_at": r["probe_failed_at"] + ttl})  # a time ahead of the clock holds nothing
    assert (get.call_count, probe.call_count, got["weekly"]["pct"], "_stale_error" in got, "probe_failed_at" in record) == (0, 3, 49.0, False, False), (got, record)
    got, get, record = step(lambda *_: PAYLOAD, lambda r: {"fetched_at": 0, "backoff": {**r["backoff"], "until": 0}, "probe_failed_at": time.time()})
    assert get.call_count == 1 and "_stale_error" not in got and not {"backoff", "probe_failed_at"} & set(record), (got, record)


def test_a_throttled_endpoint_is_read_from_the_inference_headers(tmp):
    mod, cache, cred = rig(tmp, "uq_backoff_probe", cached_age=600)
    probed = {"seven_day": {"utilization": 49.0, "resets_at": "2026-11-11T21:00:00Z"}}
    got, get = query(mod, cache, cred, throttled(), probe=lambda _t: probed)
    assert get.call_count == 1 and got["weekly"]["pct"] == 49.0 and "_stale_error" not in got
    record = json.load(open(cache, encoding="utf-8"))
    assert record["backoff"]["streak"] == 1 and record["data"]["five_hour"]["utilization"] == 7
    record["fetched_at"] = 0  # past the TTL, still inside the backoff
    json.dump(record, open(cache, "w", encoding="utf-8"))
    probed["seven_day"]["utilization"] = 51.0
    got, get = query(mod, cache, cred, AssertionError("fetched inside the backoff"), probe=lambda _t: probed)
    assert get.call_count == 0 and got["weekly"]["pct"] == 51.0 and "_stale_error" not in got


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
        assert 600 <= old["stale_age"] < 660 and 600 <= got["five_hour"]["stale_age"] < 660, got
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


def test_a_scoped_window_is_read_from_a_request_on_its_own_model(tmp):
    mod = _util.load(USAGE_QUERY, "uq_backoff_scoped_probe")
    asked = []

    def headers(_token, model, *_):
        asked.append(model)
        return {"anthropic-ratelimit-unified-7d-utilization": "0.29", "anthropic-ratelimit-unified-7d_oi-utilization": "0.21", "anthropic-ratelimit-unified-7d_oi-reset": "86400"}
    listing = {"data": [{"id": "model-x-2", "display_name": "Vendor ModelX 2"}, {"id": "model-x-1", "display_name": "Vendor ModelX 1"}, {"id": "model-xl-9", "display_name": "Vendor ModelXL 9"}]}
    limits = [{"group": "weekly", "scope": {"model": {"display_name": name}}} for name in ("ModelX", "Absent")] + [{"group": "weekly", "scope": None}]
    with mock.patch.object(mod.claude_probe, "_open", side_effect=lambda *_: io.BytesIO(json.dumps(listing).encode())), mock.patch.object(mod.claude_probe, "response_headers", side_effect=headers):
        live = mod._claude_scoped_probe("t", limits)
    assert asked == ["model-x-2"], asked
    assert live == {("ModelX", "weekly"): {"percent": 21.0, "resets_at": "1970-01-02T00:00:00Z"}}, live


if __name__ == "__main__":
    sys.exit(_util.runner(_util.collect(globals()), "claudebackoff_"))
