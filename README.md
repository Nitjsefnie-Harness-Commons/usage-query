# usage-query

Rate-limit and quota utilization across Claude Code, Kimi, Codex and z.ai accounts.

## Install

Not on PyPI. Every release publishes the wheel with a `SHA256SUMS` file beside
it. A release URL does not by itself show that the file came from this
repository's CI, so check what you download. Each check proves one thing:

- `sha256sum -c SHA256SUMS`: the download matches the checksum file published
  beside it. Both come from the same release, so this alone proves nothing more.
- `gh release verify`: the release's attestation is valid for its tag, which
  covers the tag, its commit and the asset digests. `gh release verify-asset`
  ties one downloaded file to that attestation.
- `gh attestation verify` with `--signer-workflow`: this repository's release
  workflow built the wheel from the commit the attestation names, and
  `--source-ref` ties it to the tag you install. Without `--signer-workflow`
  it does not prove that.

```sh
mkdir usage-query-install && cd usage-query-install
gh release download v1.12.0 --repo Nitjsefnie-Harness-Commons/usage-query
gh release verify-asset v1.12.0 usage_query-1.12.0-py3-none-any.whl \
  --repo Nitjsefnie-Harness-Commons/usage-query
sha256sum -c SHA256SUMS
pip install ./usage_query-1.12.0-py3-none-any.whl
```

Releases through v1.12.0 carry no build-provenance attestation, so
`gh attestation verify` finds nothing for them. A later release adds it, and
the install block above gains one step before `pip install`:

```sh
gh attestation verify usage_query-X.Y.Z-py3-none-any.whl \
  --repo Nitjsefnie-Harness-Commons/usage-query \
  --signer-workflow Nitjsefnie-Harness-Commons/usage-query/.github/workflows/release.yml \
  --source-ref refs/tags/vX.Y.Z
```

The `usage-query` command queries all four providers by default, or one with
`--claude`, `--kimi`, `--codex`, or `--zai`. Use `--json` for machine-readable output;
`--quiet` suppresses per-account error lines. The command reports its own
version with `--version`.

With `--json` the output is one object: `usage` holds each provider's reading,
`errors` each failure, and `unconfigured` each provider a default sweep found
absent from this machine, as `ProviderNotConfigured: <message>`. A provider is
absent when its credential file is missing (`~/.claude/.credentials.json`,
`~/.kimi-code/credentials/kimi-code.json` or `$CODEX_HOME/auth.json`) or, for
z.ai, when no key is found in any of the places listed below. In a default
sweep an absent provider goes under `unconfigured`, not `errors`, prints
nothing in the table, and does not by itself make the command exit nonzero. With
no provider configured at all, one line on stderr says so and names the places
it looked in, unless `--quiet` or `--json` is given. An absent provider asked
for by name with `--claude`, `--kimi`, `--codex` or `--zai` is reported
under `errors` like any other failure. The command exits 2 on an
unknown or conflicting flag (argparse's usage error), otherwise 1 whenever
`errors` is non-empty, else 0.

A cached reading is served without a request until its time to live ends or a
window in it resets, whichever comes first.

A reading under `usage` served from an old cache carries `_stale_age`, the
cache's age in seconds, and `_stale_error` when this run could not refresh it:
the failure of the request it sent, as `<ExceptionType>: <message>`, or, while
a 429 backoff holds (next paragraph), the backoff's note
`HTTPError: HTTP Error 429: backing off until <time>`. Every provider serves its
cache this way for a failed usage request. Outside its 429 backoff, a failed
Kimi or Claude token refresh serves the cache this way only when its request
never reached the token endpoint: name resolution failed, the connection was
refused, the network or host was unreachable or down, or the request deadline
passed before the request was handed over. Every other refresh failure (an HTTP
error such as Kimi's `invalid_grant` or a 429, a timeout or other failure once
the request was sent, a missing refresh token) is reported under `errors` even
with a cache, so a refresh token that may have been spent stays visible. The
table marks such an account `(cached Ns)` or
`(cached Ns; refresh failed: <error>)`. Outside a 429 backoff, Claude serves
its cache with `_stale_age` alone when a pending swap, or Claude Code's
refresh lock or the accounts lock still held at its wait, stopped the query
before any request (both below).

A 429 from a provider's usage endpoint records a backoff in that provider's
usage cache file: 300 seconds for the first 429 since the last successful usage
read, doubling with each further one up to 3600 seconds, or the response's
`Retry-After` seconds when longer (still capped at 3600). Until it expires,
Kimi, Codex and z.ai send no request for that reading, not even a Kimi or Codex
token refresh, so no request lies behind the `_stale_error` note they serve
with the cache; with nothing cached the provider is reported under `errors` as
`RuntimeError: HTTPError: HTTP Error 429: backing off until <time>` and the
command exits 1. z.ai's weekly-reset list keeps its own backoff in its own
cache file. A 429 from a token endpoint records no backoff. The backoff expires
on its own schedule, and the next successful usage read clears it. Claude
records the same backoff but meanwhile reads its windows from inference
requests (below).

Claude reads the live account from `~/.claude/.credentials.json` as usual.
When `~/.claude/accounts/live` names an installed `*.json` stash in that
directory, the default query and `--claude` also report every installed Claude
account. Other files and directories are ignored. A missing or empty accounts
directory, or a missing or unknown marker, keeps the existing output.
This command reads the marker; it does not switch accounts or write it.

JSON keeps `usage.claude` and all of `usage`'s provider keys unchanged, and
adds a top-level `claude_accounts` object. For example:

```json
{
  "claude_accounts": {
    "alpha": {
      "live": true,
      "five_hour": {"pct": 0.0, "resets_at": "no reset scheduled (window inactive)", "resets_in": "—", "pace_pct": null, "recover_in": null},
      "weekly": {"pct": 0.0, "resets_at": "no reset scheduled (window inactive)", "resets_in": "—", "pace_pct": null, "recover_in": null},
      "_scoped": [
        {"label": "7d:Model One", "pct": 0.0, "resets_at": "no reset scheduled (window inactive)", "resets_in": "—", "pace_pct": null, "recover_in": null}
      ]
    }
  }
}
```

A Claude reading whose payload carries no 5h window (`five_hour` is null and
no `limits[]` entry has group `session`) omits the `five_hour` key, in
`usage.claude` and in each account entry, and the table prints no `5h` row for
it. A null `five_hour` beside a listed session group still reads as an inactive
0% window.

The live entry reuses `usage.claude`'s window readings when the marker still
names the account that reading was fetched for. After a switch between the two,
that reading is filed under no account, and the newly live account is read
through its stash path and `.<name>.usage-cache`. When the live query itself
failed, including when the switch landed inside it, the live name gets no entry
and no `claude:<name>` error; `errors.claude` names the failure. Each account also retains
the reading's optional `_scoped` list, in the same shape as
`usage.claude._scoped`, and its `_stale_age`, `_stale_error` and
`_scoped_unread` (described below), so an inactive account served from an old cache, or
one whose model-scoped limits went unread, is marked in its table row as the live
one is; a reading without one of these omits that key.
Inactive accounts use
their stash's token, refreshing stale credentials atomically into that same
account's current credential file with mode `0600`. Every Claude refresh holds
`accounts/.lock` (when the accounts directory exists) across re-reading the
credentials, the token request and the write, so neither a second run nor a
swap can send a refresh token that is being spent; a run that waited re-reads
the rotated pair instead. The write follows the `live` marker re-read under that
lock: `.credentials.json` if the account is live, its stash otherwise. A stash
that a swap made live meanwhile is refreshed on the live route. A live refresh
also runs under Claude Code's own refresh lock, taken first and the way Claude
Code takes it: the directories `~/.claude/.oauth_refresh.lock` and then
`~/.claude.lock`, each reclaimed once its modification time is over 60 seconds
old and touched every 5 seconds while held, waiting up to 2 seconds. Under
that lock it re-reads the credentials and uses a pair Claude Code rotated
meanwhile instead of refreshing. Every write to `.credentials.json` takes Claude
Code's credential write lock (`~/.claude/.storage-write.lock`, waiting up to 30
seconds and reclaimed after 15 seconds), re-reads the file under it, and
replaces only its `claudeAiOauth` entry, so keys another writer saved
meanwhile (MCP OAuth tokens, for one) are kept. Like Claude Code's own save,
it writes only while the `claudeAiOauth` entry exists and its refresh token is
empty or the one this refresh sent. A newer pair (a `/login` to another
account, say), a removed entry or a removed file (a `/logout`) is left as it
is, and the rotated pair is saved to the posting account's stash instead, or
`write_skipped_newer` is logged when no stash knows the account. The query also
takes a brief lock to read the account name and credentials together before
HTTP. Accounts-lock acquisition retries for up to 2 seconds and reclaims a lock
whose modification time is older than 30 seconds; a held lock's modification
time is touched every 5 seconds. usage-query's own runs take each of these
shared locks one at a time: first an OS lock (`flock`, or `msvcrt.locking` on
Windows) on a private `<lock>.usage-query.oslock` file beside it, held for the
whole hold and dropped by the kernel when the run ends, so no two runs hold it
at once, also when both find it stale or one was stopped past its stale age.
The OS lock's wait counts toward the same deadline, and a run that gets the OS
lock at that deadline still tries for the accounts lock file once. Release
removes the accounts lock file only while it still carries the owner nonce this
run wrote, and a lock directory only while it is the one this run created:
each touch of a held directory (on taking it, then every 5 seconds) sets its
modification time to a whole even second 3 to 5 seconds back, which every
filesystem stores exactly (FAT keeps only even seconds) and which is older than
any directory made since, even by a filesystem clock up to a second behind, so
a directory another holder makes again after a reclaim, even at the same inode,
is neither touched nor removed. A lock already gone is no error. A lock this
run made but could not finish taking (its owner nonce could not be written,
or one of Claude Code's directories was gone before the hold began) is removed
at once instead of being left for the reclaim. The switcher and Claude Code
take no such OS lock, so after a reclaim by age one of them can still hold a
lock alongside a usage-query run. A timeout on Claude Code's refresh lock or on
the accounts lock (and only those) stops the query before a refresh grant and
serves the last cached reading, labelled stale. A storage-write-lock timeout
comes after the grant, so the rotated pair is still written, without that lock
but with the same checks, and an account error is recorded.
An unidentified live account's refreshed pair goes to `.credentials.json`.
As soon as the token endpoint answers with a rotated pair, before any lock wait
or write, the pair is recorded beside the file it is for, in
`.credentials.<id>.rotation` (mode `0600`), with that file's path and the
fingerprint of the refresh token it replaces; the write's temp file is
`.credentials.<id>.tmp`, beside its record or, for a credential file that is a
symbolic link, beside the file it resolves to. When a newer live pair sends
the rotated pair to the account's stash instead, it is first recorded again
beside the stash, against the refresh token the stash holds, and the first
record is removed; if that second record cannot be written, the first one stays
beside the live file, as does its temp file unless the stash is a symbolic link,
when the temp file is beside the link's target. The record is removed once the pair is
written or `write_skipped_newer` is logged, and kept when the write fails. The
next refresh of any file, under the same locks and before any token request,
looks beside the live file and in `accounts/` and adopts a record whose
fingerprint matches that file's stored refresh token (one recorded against a
stash that held no refresh token is adopted only by that stash), so a swap in
between moves the pair with its account: it records the pair beside that file,
writes it the same way, then uses its access token while fresh and otherwise
sends its refresh token. A record whose fingerprint neither the live file nor
any stash still holds, or that cannot be parsed, is removed with the temp file
beside it; a temp file left beside a linked credential file's target is not.
A run killed or failing after the grant, waiting for the storage write lock or
between writing a temp file and replacing a credential file, so loses no
rotated pair whose records could be written.
Every Claude refresh attempt is logged in `accounts/accounts.log` when the
accounts directory exists, in the switcher's format: UTC time, pid,
`op=refresh`, the account, `rt=` the first 10 hex digits of the SHA-256 of the
refresh token sent, `file=`, and `outcome=`. An attempt writes two lines:
`sent`, with the file read, just before the token request, then its outcome,
with the file written: `ok rt_new=<that fingerprint of the rotated token>`,
`write_failed rt_new=<fp>` when the rotated pair could not be written (its
record keeps it for the next refresh), `write_skipped_newer rt_new=<fp>` when a
newer stored pair and no stash left it unsaved, `http <status>`, or `unknown`
when the request failed without an HTTP status and may have reached the server.
A run that dies before the outcome leaves only its `sent` line. Adopting a
record writes one line, `adopted rt_new=<fp>`, whose `rt=` is the stored refresh
token it replaced. A refused token that is not sent again (below) writes none.
No token is logged.
Without an accounts directory, live credential refresh keeps its existing
behavior.

While `accounts/state.json` has a `pending` key, every Claude account, including
the live one, uses its last cached reading, even when stale, or reports an
account error if none exists. No Claude refresh or usage request is made during
that pending swap. A `state.json` that exists but cannot be read or parsed counts as a pending swap;
one that is not a JSON object has no `pending` key, and without a `pending` key live
queries behave normally. `state.json` is switcher metadata and is not an account.

A Claude query re-reads its account (the live marker and `~/.claude.json`'s
`oauthAccount.accountUuid`, or the stash name) after its token read, before each
cache write and before it answers. When it changed (a switch or a `/login`, but also the marker, the
stash it names or that account UUID appearing or disappearing), that query reports no reading
and raises `the Claude account changed during the reading` (under `errors`);
a change seen after the token read sends no request and writes no cache, and one
seen before a later cache write (during the request, say) leaves that write out.

Their readings have separate five-minute caches
beside the stashes (`.<name>.usage-cache`); the live account keeps its existing
cache. A failed account is omitted and named under `errors` as
`claude:<name>`, while the others still report. Text output keeps the live
`Claude` rows and places each inactive account's `Claude <name>` rows after
them, in the same columns. Each account's scoped rows follow its `5h` and `7d`
rows, preserving the reading's scoped-list order. An unreadable directory or marker is reported as
`errors.claude_accounts`, preserving the live result.

Claude's usage endpoint (`/api/oauth/usage`) shares its rate limit with every
running Claude Code session and can answer 429 for hours. A 429 records a
backoff in that account's usage cache file: 300 seconds for the first 429
since the last successful usage read, doubling with each further one up to
3600 seconds, or the response's `Retry-After` seconds when longer (still capped
at 3600). Until it expires this command does not ask the usage endpoint for
that account. Instead it reads the account's windows from an inference request,
right after the 429 and on a later run in the backoff whose cache holds no
reading or one older than its five-minute TTL: it sends
`POST https://api.anthropic.com/v1/messages` with the account's OAuth access
token, model `claude-haiku-5-5` (`claude_probe.PROBE_MODEL`) and `max_tokens` 1,
and takes the 5h and 7d windows from the response's
`anthropic-ratelimit-unified-5h-utilization`, `-5h-reset`, `-7d-utilization`
and `-7d-reset` headers. Each probe is an inference request, so each one is a
model call on the account. When a probe fails or its response carries no 7d
header, the cache file records the time, and no probe is sent for that account
until the same five-minute TTL has passed. Meanwhile the last cached reading is
served with `_stale_error` naming the 429
(`HTTPError: HTTP Error 429: backing off until <time>` during the backoff), or
the account reports an error when nothing is cached. The backoff still expires
on its own schedule, and the next successful usage read clears it.

A model-scoped limit in the account's cached `limits[]` list is read the same
way, from a second request on its own model: the newest one
`GET https://api.anthropic.com/v1/models` lists under the scope's name, whose
response alone carries that window (`-7d_<suffix>-utilization` and
`-7d_<suffix>-reset`). When the account's own cache file holds no `limits[]`
list, the scope names to read come from the other cache kept for the same
account (the live account's `.<name>.usage-cache`, or for the stash the `live`
marker names, the live cache), and only from a record written for that same
account. Only the names are taken, never their values: a scope found this way
is shown, and kept in the account's own cache file, only when this run's second
request read it, and one it did not read is dropped. A row of the account's own
list that neither request refreshed keeps its last value and carries
`stale_age`, the seconds since the full reading it came from: in JSON on that
`five_hour` or `_scoped` entry, in the table as `(cached Ns)` after the window
label. When neither cache holds a `limits[]` list during a backoff, or a scope
named by the other cache was dropped, the account's model-scoped rows cannot all
be read. A drop is recorded in the account's cache file, so later runs in a
backoff report the same, even when they show every row the file kept, until a
successful usage read replaces the file. Such a reading carries
`_scoped_unread`, the backoff note
(`HTTPError: HTTP Error 429: backing off until <time>`), in `usage.claude` and in
that account's `claude_accounts` entry; in the table the account's name carries
`per-model caps not read: <reason>` in its parentheses, after any cached-age
note, as in `Claude (per-model caps not read: <reason>)`, and the marker drops
its reason when the cached-age note already names it as the refresh failure,
as in `Claude (cached Ns; refresh failed: <note>; per-model caps not read)`.
An account whose last full reading listed no model-scoped limit still has its
list cached and shows no marker.

When `~/.agent-bundle/scripts/openrouter_key.py` exists, every provider selection
also runs it as `credits --json` with a timeout. Its returned object appears
under the top-level `openrouter` key, for example
`{"total_credits": 170.0, "total_usage": 166.6, "balance": 3.36}`, with a
non-finite value in the helper's reply reported as `null`; text output
adds `OpenRouter balance $3.36`, or `OpenRouter balance unavailable` for a `null`
balance. An absent helper adds nothing. A failed helper
adds one `errors.openrouter` entry and no balance. Account or helper errors
make the command exit nonzero; `--quiet` suppresses their text error lines.
On POSIX, a terminating signal sent to usage-query while the helper runs also
stops the helper and the processes it started. Two kinds are left alone:
SIGKILL, which cannot be caught, so the helper outlives a SIGKILL of
usage-query's group; and the fault signals (SIGSEGV, SIGBUS, SIGFPE, SIGILL,
SIGABRT, SIGTRAP, SIGSYS and macOS's SIGEMT), which report a fault in
usage-query itself.

The z.ai provider resolves its API key the way the bundle's `spawn_zai`
launchers do — `$ZAI_API_KEY`, then `~/.config/claude-zai/api-key`, then the
copy shipped beside those launchers, then a harness auth file's `zai.key`
(`~/.pi/agent/auth.json`) — and authenticates with the bare key in the
`Authorization` header — no `Bearer` prefix. Every z.ai window line carries the
peak/off-peak billing state at query time (`peak 1x` / `off-peak 0.5x`). Human
output also names the peak and off-peak hours and the next transition; JSON
exposes the same information once under `usage.zai._billing`. It is computed
from the published policy window (Mon–Fri 14:00–18:00 UTC+8) because no z.ai
endpoint exposes it; the rule and its provenance live at the top of
`usage_query_lib/query.py` for re-verification when the policy moves.

Time-limited promotions from the same page are modelled the same way, as
frozen, commented constants beside the peak window (expired windows stay in
the code — they are history, not config — and simply report inactive):

- **All-day off-peak promotion** — 2026-09-25 00:00 through 2026-10-07 24:00
  UTC+8 (end exclusive), every hour bills the off-peak 0.5x rate, including
  the weekday peak window; the next-transition scan skips past would-be peaks
  inside the promotion.
- **GLM-5.3-Flash usage campaign** — nightly windows 23:00–09:00 UTC+8 for
  every date from 2026-09-03 through 2026-10-07, doubling that model's
  available quota. This is quota, not a billing rate, and the page does not
  say whether it stacks with the off-peak promotion — so it is never folded
  into the multiplier. It is reported as its own `campaign` entry under
  `usage.zai._billing` (active now or not, the 2x quota multiplier, the
  window hours in UTC+8 and machine-local, the current window's end or the
  next one's start with the time left, and when the offer ends). While the
  campaign period runs, the billing line carries the full clause once, e.g.
  `GLM-5.3-Flash 2x quota nightly 23:00-09:00 UTC+8 (17:00-03:00 local)
  until 2026-10-08 09:00 UTC+8, next window in 8h00m` (or `active now,
  window ends in …` inside a window), and each window row carries only the
  short form `GLM-5.3-Flash 2x starts in 8h00m` / `GLM-5.3-Flash 2x active,
  ends in 8h30m` — the rows share one column width with every provider's,
  so a long label would widen the whole table. Outside the period nothing
  is printed.
  Through ZCode the same window is zero-consumption; this tool is not ZCode,
  so it reports the doubling.

z.ai accounts can hold **weekly quota resets** too. Beside the quota, the z.ai
query reads `GET /api/biz/customer-package-reset/list?targetType=PERSONAL`
with the same key and headers, cached in its own file with the same TTL and
stale fallback. It is fetched only alongside a live quota fetch, so a run
the quota cache answers makes no network call at all. The z.ai `7d` row ends
with the shared banked-resets annotation — how many weekly resets are
available and when the earliest of them expires, machine-local with its UTC offset like
every other reset time — e.g. `4 banked resets available (earliest expires
2026-10-28 17:13+01:00, in 29d6h)` for an expiry of 2026-10-29 00:13:36 UTC+8 seen
from Europe/Prague; a stale list appends `; cached Ns`. JSON carries the
private `usage.zai._weekly_resets` (`available`, `earliest_expires_at`,
`earliest_expires_in`, plus `stale_age` when served from an old cache) with
the public `usage.zai.banked_resets` beside it. Zero available prints
nothing on the row but stays `available: 0` in the private block; if the
list cannot be read at all, both keys are absent and the quota rows print
exactly as they would without it. Five-hour resets from the same payload are
not reported.

Codex accounts can hold **banked rate-limit resets** — a credit the account
holder spends deliberately, unlike the scheduled reset that arrives on its own.
It renders in the same three shapes as z.ai's weekly resets: the same trailing
annotation on the account's first whole-account row (a "Full reset" restores
every window, and the annotation is worded identically to z.ai's), the same
footer hint naming where one is spent (for Codex, the app-server RPC
`account/rateLimitResetCredit/consume`), and the public
`usage.codex.banked_resets` in JSON beside the private
`_reset_credits_available` and `_reset_credits`. Its `windows` names the
account's own windows: `five_hour`, `weekly`, or the label of one of another
length, such as the free plan's `30d`, which stands in `_scoped` with
`"whole_account": true`. This tool never consumes a
credit — it only reports them, and it stays silent entirely when there is
nothing to spend.

A Codex plan window at 100% is not an exhausted account when it holds a
**credit balance**: the backend keeps serving from the balance until it runs
out, the overage limit is reached, or spend control stops it. When the usage
payload carries a `credits` block, a spent window reads `SPENT (credits
serving)` instead of `OVER PACE` (or `SPENT` when the credits cannot be used), a
footer line names the balance and the backend's approximate message counts, and
JSON carries `usage.codex.credits` with `balance`, `has_credits`, `unlimited`,
`overage_limit_reached`, `spend_control_reached`, the approximate message
ranges (`null` for a range the backend gives as non-finite) and `usable`. An
account whose payload has no `credits` block prints exactly as before.

The importable implementation is `usage_query_lib.query`. It uses only the
Python standard library and reads the provider credential files used by the
official clients. Stale Claude, Kimi **and Codex** OAuth tokens are refreshed
and their rotated credentials are atomically written back: a credential file
that is a symbolic link stays one, the file it resolves to being replaced, and
only if that write fails is the link itself replaced by a regular file, so the
rotated pair is kept. A Kimi or Codex
refresh holds an OS lock on `kimi-code.json.usage-query.oslock` or
`auth.json.usage-query.oslock` beside the credential file across re-reading it,
the token request and the write, waiting up to 30 seconds; a run that waited
re-reads the rotated pair instead of spending the consumed refresh token. A
Codex run reads `auth.json` once for its token, its account header and its
cache key; when the refresh's re-read names another account (a `codex login`
since that read), the run fails with "changed accounts" and caches nothing,
and the next run uses the new login. The kernel drops the lock when its holder
ends, so it never goes stale and the file stays in place. Neither client takes
that lock, so the write re-reads the credential file just before writing the
temp file that replaces it, and applies the rotated pair to that content only
while its refresh token is still empty or the one the refresh sent. A
`kimi login` or `codex login` that rewrote the file during the refresh is left
as it is: the run uses the rotated access token once, and `errors` reports under
`kimi` or `codex` that the rotated pair was not saved, a line the table output
prints beside the provider's rows. This narrows the window between the re-read
and the replace; it does not close it.

A Claude, Kimi or Codex refresh token that its server refuses (HTTP 400 or 401
with `invalid_grant` or OpenAI's `refresh_token_expired`, `_reused` or
`_invalidated`) is sent once: until a login changes the credential file's token,
later runs report the same error without a request. The refusal is kept beside
the usage caches, in `~/.cache/usage-query/.refused_refresh_<id>.json`, one file
per credential file, with a fingerprint of the token and the start of the
server's answer; removing it sends the token once more, as does an account
switch that moves the token to another file.

Codex is read from `$CODEX_HOME/auth.json` and the ChatGPT backend directly, and
deliberately **without starting `codex app-server`**: booting the CLI to answer
one question costs a full start — marketplace refreshes with their own git
fetches, and on Windows a console window in front of whoever is working — which
a status line asking every 30 s paid roughly once a minute. Codex also keeps its
own, much longer cache TTL (`CODEX_CACHE_TTL`, 900 s) for the same reason: the
shared 30 s TTL expired in lockstep with a 30 s status-line refresh, so
essentially every refresh was a miss, and a quota percentage does not move
meaningfully inside a quarter of an hour.

Every Codex cache hit exposes its age in seconds as `usage.codex._cache_age`
in JSON and labels the account `Codex (cached Ns)` in text, even inside that
TTL. The age applies to the credit balance and `credits.usable` as well as the
quota windows: they describe the saved snapshot, not a fresh authorization to
spend credits. A failed refresh still reports `_stale_age` alongside the cache
age; a successful live fetch has neither cache-age marker.

## Development

```sh
python3 -m pytest -n auto tests/                                 # the suite
git ls-files -co --exclude-standard '*.py' | xargs pylint        # lint
git ls-files -co --exclude-standard '*.py' | xargs pycodestyle   # lint
pyright                                                          # types
for f in requirements*.txt; do pip-audit -r "$f"; done           # audit
actionlint .github/workflows/*.yml && zizmor .github/workflows/  # workflows
```

`pip install --require-hashes --only-binary=:all: -r requirements-dev.txt`
and the same with `-r requirements-test.txt` (pytest, pytest-xdist and
coverage) get the pinned toolchain. Use
`-co --exclude-standard`, not a bare `git ls-files`: a brand-new module is
untracked until you stage it, and pylint would otherwise report a clean
run over every file except the one you just wrote.

Coverage:

```sh
python3 -m coverage run -m pytest -n auto tests/
python3 -m coverage combine && python3 -m coverage report
```

The same `pytest -n auto` run the `tests` matrix makes, so the number
describes a program that is executed. `[tool.coverage.run]` in
`pyproject.toml` sets `patch = ["subprocess"]` and `parallel`, so every Python
process the tests start is measured too, and `coverage combine` merges
their data files. The gate is a ratchet, not a
target: `.github/ci-thresholds.json` records the floor and the coverage
measured when it was set. In CI the suites run through
`Nitjsefnie-Actions/test-ratchet`, and `ci gate`'s `report` job merges the
`ubuntu-latest-py3.15` cell's shards and gates that figure against the floor
in the pull request base's copy of that file, so a pull request cannot lower
its own. On a push to `main` whose gate passed and whose shards all passed, a
figure above the recorded `measured` becomes the new `measured`, and the floor
becomes that figure minus the file's `gap` unless the old floor is higher;
`report` commits the change to `main` with the `main-push` environment's
deploy key, together with each test file's recorded run times in
`.github/test-times.json`, which `plan` reads to balance the shards. Lowering
the floor takes an approved change to that file.

### CI

| Workflow | What it does |
| --- | --- |
| `ci gate` | Runs on every pull request, push to `main` and manual run. A change limited to Markdown (`*.md`), the root `LICENSE` or the root `.gitignore` skips `lint`, `types`, `tests`, `report`, `audit`, `codeql` and `actionlint`. Other changes skip `actionlint` unless they touch a workflow, `.github/dependabot.yml` or `requirements-zizmor.txt`. The comparison uses the pull request base or the previous tip for default-branch pushes. All seven checks run on a missing or empty diff or a manual run. It also calls the `secrets` leg (`secrets`), which runs on every event, documentation changes included, except a push to a branch other than the default branch. The `aggregate` job fails on a failed, cancelled or unexpectedly skipped check, a committed merge-conflict marker, a pull request head missing a gate-defining commit of `main` (a change to `.github/ci-thresholds.json` or `.github/test-times.json` alone is not one), or a commit whose scope names a workflow without type `ci`. |
| `secrets` | Scans the full Git history and working tree on every pull request and push to `main`, including documentation changes. It also runs with manual CI checks, on its own manual run and daily at 05:26 UTC. The scan reads `.gitleaks.toml` and `.gitleaksignore` from the pull request base, the previous tip on a push or the default branch on scheduled and manual runs. `.gitleaks.toml` keeps the default rules and exempts only the two public OAuth client ids, by value, from the `generic-api-key` rule in `usage_query_lib/query.py`, so moving those lines needs no exception. Because the scan reads both files from the base, merge a new `.gitleaksignore` fingerprint or `.gitleaks.toml` exception into the base branch before the change that needs it. |
| `tests` | `Nitjsefnie-Actions/test-ratchet`: `plan` splits `tests/**/test_*.py` into the fewest shards whose predicted run time stays within 5 minutes, by the times recorded in `.github/test-times.json`; `suites` runs each shard with `pytest -n auto` and coverage of `usage_query_lib` across 3 OSes × Python 3.14 and 3.15 and uploads its reports; `wheel` builds the wheel and runs its command from a fresh install. `ci gate`'s `report` job merges the `ubuntu-latest-py3.15` shards' coverage, fails below the floor in `.github/ci-thresholds.json` (on a pull request, its base's copy), comments on the pull request and, on a push to `main`, commits the raised records. |
| `lint` / `types` | pylint + pycodestyle, and pyright. |
| `codeql` | Security analysis of the Python code and the workflow files (`python` and `actions`, both with `security-extended`). Findings go to the Security tab and the workflow is not set to fail on them; on a pull request GitHub's separate *Code scanning results* check does fail by default on an error, critical or high severity finding. Weekly cron on top of push: it re-analyses the default branch even after weeks with no push that touches more than Markdown, `LICENSE` or `.gitignore`, and GitHub's docs say scanning on a schedule informs you about the latest vulnerabilities and errors that GitHub, security researchers and the community discover, even when developers aren't actively maintaining the repository. |
| `audit` | `Nitjsefnie-Actions/dependency-audit`: `pip-audit` over every root `requirements*.txt`, each manifest audited alone and resolved to its full transitive tree, retrying only transport and service failures. Runs when `ci gate` calls it, on a manual run, and on a **daily** cron: this answers "is a version we froze months ago still safe", and that answer changes with no commit here to hang it on. |
| `actionlint` | `actionlint` + `zizmor` over the workflow YAML. A broken workflow does not go red, it silently stops running. The actionlint build is Nitjsefnie-OSC/actionlint's, which accepts the `queue: max` key that `claim` sets. |
| `claim` | `Nitjsefnie-Actions/claim`: `/claim`, `/unclaim` and `/release` comments assign or unassign the commenter on an issue, with per-role claim caps and a 7-day claim expiry. |
| `pr gate` | `Nitjsefnie-Actions/pr-gate`: checks a non-draft pull request's description against `.github/PULL_REQUEST_TEMPLATE.md` and its assigned issues, and its commits' attribution and Conventional Commits subjects. |
| `pin test screen` | `Nitjsefnie-Actions/pin-guard`: lists a pull request's test lines that may assert on a pinned dependency version, as review comments. Not a gate. |
| `comment share` | `Nitjsefnie-Actions/comment-ratchet`: gates each tracked source file's comment share against a 15% target, with per-file records in `.github/comment-share.json` that only tighten. A push to `main` commits the tightened records itself. |
| `size baseline` | `Nitjsefnie-Actions/size-ratchet`: gates each file's line count against its type's ceiling or its record in `.github/size-baseline.json`, and budgets the `tests/` tree's total; only a `feat` commit may raise that budget. A push to `main` commits the tightened records itself. |
| `test-ratchet comment` | Runs when a `ci gate` run completes. A fork's pull request runs `ci gate` with a token that cannot write to this repository, so for a fork's or Dependabot's pull request this runs test-ratchet's `report` on that run's artifacts and writes the coverage comment. It checks out the default branch and checks out and runs nothing from the pull request. |
| `scorecard` | OpenSSF Scorecard on the default branch, weekly (Saturday 02:23 UTC) and on demand, with the result published to code scanning. A trend signal, not a gate. |
| `tag` | Watches `usage_query_lib/__init__.py`. When `__version__` changes on `main`, a read-only job waits up to 5 hours for every other check on that commit, and a job that runs no repository code then creates `v<version>` and dispatches `release`. A failed check stops the wait at once. A job GitHub cancelled because no runner took it does not, and the log names the `gh run rerun` command that runs it again. |
| `release` | Fires on that tag. A read-only job refuses a tag other than `v` + `__version__` and waits for every other check on its commit; a second runs every suite and builds the wheel; a job that runs no repository code writes `SHA256SUMS`, attests the wheel's build provenance and publishes both. |

**There is no speed gate here**, unlike the dashboard repos. test-ratchet
records each test file's run time in `.github/test-times.json` only to balance
the shards; nothing gates on those times.

**Releasing = bumping `__version__`.** `tag` creates the tag, `release`
publishes from it. Nothing bumps the version automatically: deciding
patch-vs-minor is a judgement about what changed.

**Actions are hash-pinned**, with the version in a trailing comment. Do
not "tidy" one back to `@v4`: a tag is a moving pointer, and these jobs
run with a repository token. Dependabot keeps the hashes current.

**`.gitignore` is deny-by-default**: `*` first, then each shipped path
named back. `build/`, `dist/` and `*.egg-info/` need no rules at all now —
they are simply never named back. A new file of an unlisted type is
invisible to git and will NOT appear in `git status`;
`git check-ignore -v <path>` names the rule hiding it. Never "fix" it by
loosening the leading `*`.
