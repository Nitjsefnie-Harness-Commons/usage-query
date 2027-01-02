# usage-query

Rate-limit and quota utilization across Claude Code, Kimi, Codex and z.ai accounts.

```text
account              window   used  max*  resets                     in
Claude               5h        34%   44%  2027-01-04 13:00+00:00  2h48m
                     7d        61%   46%  2027-01-08 05:00+00:00  3d18h  OVER PACE (on pace in 1d1h)
                     7d:Opus   22%   46%  2027-01-08 05:00+00:00  3d18h
Kimi                 5h         8%   18%  2027-01-04 14:18+00:00  4h06m
                     7d        12%   23%  2027-01-09 20:12+00:00  5d10h
Codex (cached 212s)  7d        45%   76%  2027-01-06 02:42+00:00  1d16h
```

`max*` is how full the window may be by now if it is to last until its reset;
above it the row reads `OVER PACE`.

## Install

Needs Python 3.14 or newer (`python3 --version`); where the system's is older,
as on Debian 13, name a newer one in the `venv` line. Not on PyPI: this block
downloads the latest release, checks it against the checksum file published
beside it, and installs it into a virtual environment of its own. It needs no
GitHub account.

```sh
mkdir -p usage-query-install && cd usage-query-install
url=https://github.com/Nitjsefnie-Harness-Commons/usage-query/releases/latest/download
curl -fLO "$url/SHA256SUMS"
wheel=$(awk '{print $2}' SHA256SUMS)
curl -fLO "$url/$wheel"
sha256sum -c SHA256SUMS &&
  python3 -m venv ~/.local/share/usage-query &&
  ~/.local/share/usage-query/bin/pip install "./$wheel" &&
  mkdir -p ~/.local/bin &&
  ln -sf ~/.local/share/usage-query/bin/usage-query ~/.local/bin/
```

The command is then `usage-query`, or `~/.local/bin/usage-query` where that
directory is not on `PATH`.

- **Update:** run the block again.
- **Remove:** `rm -rf ~/.local/share/usage-query ~/.local/bin/usage-query ~/.cache/usage-query`

### Check who built it

The checksum file comes from the same release as the wheel, so it shows only
that the download is intact. That this repository's release workflow built the
wheel from the tagged commit is shown by its attestation. Run this after the
block's second `curl` line, with GitHub CLI 2.67 or newer (older ones
[exit 0 without an attestation](https://github.com/cli/cli/security/advisories/GHSA-fgw4-v983-mgp8))
signed in to a GitHub account (`gh auth login`):

```sh
version=$(echo "$wheel" | cut -d- -f2)
gh attestation verify "$wheel" \
  --repo Nitjsefnie-Harness-Commons/usage-query \
  --signer-workflow Nitjsefnie-Harness-Commons/usage-query/.github/workflows/release.yml \
  --source-ref "refs/tags/v$version"
```

Releases before v1.12.1 carry no attestation.

## Use

The `usage-query` command queries all four providers by default, or one with
`--claude`, `--kimi`, `--codex`, or `--zai`. Use `--json` for machine-readable output;
`--quiet` suppresses per-account error lines. The command reports its own
version with `--version`.

With `--json` the output is one object: `usage` holds each provider's reading,
`errors` each failure, and `unconfigured` each provider a default sweep found
absent from this machine, as `ProviderNotConfigured: <message>`. A provider is
absent when its credential file is missing (`~/.claude/.credentials.json`,
`~/.kimi-code/credentials/kimi-code.json` or `$CODEX_HOME/auth.json`) or, for
z.ai, when no key is found in any of [its places](docs/how-it-works.md#zai). In a default
sweep an absent provider goes under `unconfigured`, not `errors`, prints
nothing in the table, and does not by itself make the command exit nonzero. With
no provider configured at all, one line on stderr says so and names the places
it looked in, unless `--quiet` or `--json` is given. An absent provider asked
for by name with `--claude`, `--kimi`, `--codex` or `--zai` is reported
under `errors` like any other failure. The command exits 2 on an
unknown or conflicting flag (argparse's usage error), otherwise 1 whenever
`errors` is non-empty, else 0.

The importable implementation is `usage_query_lib.query`. It uses only the
Python standard library and reads the provider credential files used by the
official clients. It refreshes an expired Claude, Kimi or Codex token and writes
the new one back to that file. [How usage-query reads each provider](docs/how-it-works.md)
describes the requests, caches, locks and credential writes, several Claude
accounts, and the provider-specific JSON keys.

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
