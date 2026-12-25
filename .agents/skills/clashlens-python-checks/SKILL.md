---
name: clashlens-python-checks
description: Use when writing, reviewing or running tests, or running Python commands and checks in Clash Lens.
user-invocable: false
metadata:
  internal: true
---

# Python commands and checks

## Test behavior

- Test what a user or I would notice if it broke. Don't test spelling of a string, order of function calls, or the shape a private helper returns. If an existing test like that blocks you, tell me and propose deleting it.
- Never edit a test to make it match the code. Either the code is wrong or the test protects nothing.

## Python environment

Before invoking Python, check what is available on the host where the command will run. Use `command -v uv` for project commands and `command -v python3` for standalone commands. Do not assume the unqualified `python` command exists.

For application tests and static checks, use the repository's configured dependency environment. Read `python/pyproject.toml`; `python/uv.lock` records the locked dependencies. System Python may lack required packages such as `psycopg` and `minio`.

The current setup uses Python 3.12 through uv. From `python/`, run the relevant existing check in the locked environment, for example:

```sh
UV_PROJECT_ENVIRONMENT=/tmp/clashlens-python-venv UV_LINK_MODE=copy \
  uv run --locked --python 3.12 pytest -q tests/<relevant_test_file>.py
uv run --locked --python 3.12 ruff check <relevant_path>
```

PostgreSQL-backed tests also need `CLASHLENS_TEST_DATABASE_URL`, for example `postgresql://postgres:postgres@127.0.0.1:5432/clashlens`.

Resolve executable and test paths against the command's actual working directory. From `python/`, use `tests/...`, not `python/tests/...`. If the configured environment is unavailable, report the missing prerequisite rather than substituting an interpreter that lacks the project dependencies.

## Tests run on throwaway InstaBox machines

Every test runs on an InstaBox cloud machine made for that run and deleted when it ends: all four groups, targeted tests, repeat rounds and heavy replays. shake only sends the committed code and reads the result. GitHub's checks stay the final gate before merge. The website's checks and browser tests run the same way, from the verify skill's [Website tests on InstaBox](../verify/SKILL.md#website-tests-on-instabox).

- The `instabox` command line tool is installed and signed in on shake, in `~/.bun/bin`. Use only its `ci` template, and ask Zubair before any GPU or macOS machine.
- Each machine comes from InstaBox's `ci` template: Ubuntu 24.04 with the tools of GitHub's `ubuntu-24.04` runner. It sets itself up as CI's Python job does, with CI's PostgreSQL 18 image, uv 0.13.5 and Python 3.12. A 4 vCPU, 8 GiB machine costs about $0.034 an hour while it runs, out of the plan's monthly credit.
- Before it makes a machine, a run checks that at least $1 of this month's credit is left and that Clash Lens machines, running or paused, would stay within 8 vCPU and 16 GiB. If not, it prints `BUSY`, exits 75 and makes nothing. Runs started together on shake take turns at this check and the machine's creation, so two never count the same room. Two 4 vCPU runs fit at once: run groups 1 and 2 together, then 3 and 4.
- Only the commit `HEAD` named when the run started reaches the machine, and it gets no InstaBox Secrets or Vault items. A run stops before it makes a machine if git would send a file its ignore rules exclude, or one such as `.env`, a copy of `app.env`, `.npmrc`, a `secrets/` folder, a private key or a database copy. Never send `app.env`, secrets or production data.
- When the run ends, even after a failure or Ctrl-C, it deletes its own machine, by the ID InstaBox returned or the run's random name, and checks it is gone; `LEFTOVER` or `CANNOT CHECK` fails a passing run. If the shell is killed outright, the machine pauses after 10 idle or 60 running minutes, and InstaBox deletes it 3 hours after it was made; until then it still counts against the 8 vCPU and 16 GiB.
- The output ends with the machine's peak memory use, sampled every 2 seconds.

From your worktree's root, with your work committed, this runs group `N` (1 to 4) as CI does: `uv sync --locked`, Ruff, compile and that group's four sixteenths of the tests side by side, and in group 1 the fake-service tests in `development/`. For a targeted test, repeat rounds or a replay, set `T` to the command to run from `python/` instead, such as `T='uv run --locked pytest -q tests/<file>.py'` or ten rounds with `T='for i in $(seq 10); do uv run --locked pytest -q tests/<file>.py || exit; done'`; no group filter applies then. A heavy replay sets `V=8` (8 vCPU, 16 GiB), so it runs alone.

```sh
N=3 T= V=4
(
set -o pipefail
export PATH="$HOME/.bun/bin:$PATH"
M=clashlens-py$N-$(od -An -N6 -tx1 /dev/urandom | tr -d ' \n') I= f=
room() {
  u=$(instabox usage --json) && l=$(instabox ls --meta use=clashlens-checks --json) || return 1
  python3 -Ic '
import json, sys
cost, ours, add = json.loads(sys.argv[1])["cost"], json.loads(sys.argv[2]), int(sys.argv[3])
cpu = add + sum(m.get("vcpus", 8) for m in ours)
mem = add * 2048 + sum(m.get("memMiB", 16384) for m in ours)
left = cost["creditRemainingUSD"]
print(f"InstaBox: ${left:.2f} credit left this month; Clash Lens machines would use {cpu} vCPU, {mem} MiB")
if left < 1 or cost["overageUSD"] > 0 or cpu > 8 or mem > 16384:
    print("BUSY: under $1 of credit left, or no room within 8 vCPU and 16 GiB")
    sys.exit(75)
' "$u" "$l" "$1"
}
gone() {
  s=$?; [ -z "$f" ] || kill "$f" 2>/dev/null
  instabox rm "${I:-$M}" --yes >/dev/null 2>&1; instabox get "${I:-$M}" >/dev/null 2>&1
  case $? in 4) ;; 0) echo "LEFTOVER: machine $M"; [ $s != 0 ] || s=1 ;; *) echo "CANNOT CHECK: machine $M"; [ $s != 0 ] || s=1 ;; esac
  exit $s
}
S=$(cat <<'SH'
set -eo pipefail
t=$(awk '/^MemTotal/ {print int($2 / 1024)}' /proc/meminfo)
(while :; do awk '/^MemTotal/ {t = $2} /^MemAvailable/ {a = $2} END {print int((t - a) / 1024)}' /proc/meminfo; sleep 2; done) >~/mem.log 2>&1 </dev/null & w=$!
trap 'kill $w || :; echo "peak memory: $(sort -n ~/mem.log | tail -n 1) of $t MiB used"' EXIT
sudo docker run -d --name pg -v /tmp/pg:/var/run/postgresql -e POSTGRES_DB=clashlens -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=postgres \
  -e POSTGRES_INITDB_ARGS="-c fsync=off -c full_page_writes=off -c synchronous_commit=off" \
  mirror.gcr.io/library/postgres:18@sha256:74935e72241653ca55e0414067e6d8763aceb8a810eb51b452253ec3dcfc4336 >/dev/null
python3 -m venv uv
uv/bin/pip install -q uv==0.13.5
export PATH=$HOME/uv/bin:$PATH
export UV_PYTHON=3.12 CLASHLENS_TEST_DATABASE_URL='postgresql://postgres:postgres@/clashlens?host=/tmp/pg'
cd src/python
uv --version
uv sync --locked -q
timeout 60 sh -c 'until sudo docker exec pg pg_isready -q -h 127.0.0.1 -U postgres -d clashlens; do sleep 1; done'
[ -z "$T" ] || { bash -c "$T"; exit; }
uv run --locked ruff check . ../development/*.py
uv run --locked python -m compileall -q src
for n in 3 2 1 0; do
  CLASHLENS_TEST_GROUP=$((N * 4 - n))/16 uv run --locked pytest -q --durations=30 >tests-$n.log 2>&1 &
  g="${g:-} $!"
done
for i in $g; do wait "$i" || f=1; done
cat tests-3.log tests-2.log tests-1.log tests-0.log
[ -z "$f" ]
[ "$N" != 1 ] || PYTHONPATH=.. uv run --locked pytest -q ../development/test_fixtures.py
SH
)
h=$(git rev-parse --verify HEAD) || exit
p=$(git ls-tree -rz --name-only "$h" | tr '\0' '\n') || exit
k=$(printf '%s\n' "$p" | git check-ignore --no-index --stdin; [ $? != 128 ] || echo "git check-ignore failed"
  printf '%s\n' "$p" | grep -E '(^|/)(\.env(\.[^/]*)?|\.?app\.env[^/]*|[^/]*\.env|\.npmrc|\.netrc|credentials[^/]*\.json|id_(rsa|ecdsa|ed25519)[^/]*|[^/]*\.(secret|pem|key|p12|sqlite3?|db|dump))$|(^|/)secrets/' |
  grep -vE '(^|/)\.env\.example$'; :)
[ -z "$k" ] || { printf '%s\n' "$k" | sort -u; echo "PRIVATE: git would send the files above; take them out of git first"; exit 1; }
exec 9>>"$HOME/.cache/clashlens-instabox.lock"
flock -w 600 9 || { echo "BUSY: another Clash Lens run is still making its machine"; exit 75; }
room "$V" || exit
trap gone EXIT; trap 'exit 1' HUP INT TERM
c=$(instabox create --name "$M" --template ci --vcpus "$V" --mem-mib $((V * 2048)) --secrets none --no-vault --fail-fast \
  --auto-suspend 10m --max-run-minutes 60 --delete-after 3h --ready-timeout 5m --meta use=clashlens-checks --json 9>&-) || exit
I=$(printf '%s' "$c" | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["id"])') || exit 1
exec 9>&-
git archive "$h" | instabox exec "$I" --stdin --timeout 600 -- 'mkdir src && tar -x -C src' &&
  { printf 'N=%q T=%q\n' "$N" "$T"; printf '%s\n' "$S"; } | instabox exec "$I" --stdin -- 'cat >run.sh' &&
  j=$(instabox exec --background "$I" --json -- bash run.sh </dev/null | python3 -Ic 'import json, sys; print(json.load(sys.stdin)["jobId"])') ||
  exit 1
instabox jobs logs "$I" "$j" -f & f=$!
wait $f; s=$?; f=; [ $s = 75 ] && s=1; exit $s
)
```

- The run's commands go through InstaBox's web API (`instabox exec` and its background jobs), not SSH. If the connection drops, the run fails here and deletes the machine; run it again.
- A test command that exits 75 is reported as 1, so `BUSY` always means nothing ran.
