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

## Full suite groups and heavy replays run on lab

`lab` is an Arch VM on Zubair's gaming PC dabba, capped at 6 CPUs and 12 GiB of memory, with PostgreSQL 18, uv 0.13.5 and Python 3.12 as in CI. It is up only while dabba is on and may be paused, so an SSH that hangs or refuses means wait. GitHub's checks stay the final gate before merge.

- Every test runs on lab, targeted ones included: all four groups and every heavy replay. shake only sends the work and reads the results. For a targeted test or a replay, replace the script's last two lines with `CLASHLENS_TEST_DATABASE_URL="postgresql:///clashlens?host=$d" <your command>`, such as `uv run --locked --python 3.12 pytest -q tests/<file>.py`, so no group filter drops your tests.
- From your worktree's root on shake, with your work committed, this runs group `N` (1 to 4) on lab. Each run gets its own folder and its own throwaway PostgreSQL server, because the tests create cluster-wide roles, and deletes both after, even when the copy or connection fails. Odd groups share one run slot and even groups the other, so at most two run at once.

```sh
N=3; R=g$N-$(date -u +%Y%m%d%H%M%S)-$$; A=$(mktemp)
S=$(cat <<'SH'
d=~/runs/$1; mkdir -p ~/runs && mkdir "$d" || exit 1
trap 'pg_ctl -D "$d/pg" -m immediate stop >/dev/null 2>&1; rm -rf "$d"' EXIT HUP INT TERM
tar -x -C "$d" || exit 1
exec 9>~/slot$((2 - $2 % 2)); flock 9 || exit 1
exec 8>~/heavy.lock; flock -s 8 || exit 1
initdb -D "$d/pg" -A trust -E UTF8 --locale=C.UTF-8 >/dev/null &&
pg_ctl -D "$d/pg" -l "$d/pg.log" -w -o "-c listen_addresses= -k $d -c fsync=off" start >/dev/null &&
createdb -h "$d" clashlens && cd "$d/python" || exit 1
CLASHLENS_TEST_DATABASE_URL="postgresql:///clashlens?host=$d" CLASHLENS_TEST_GROUP=$2 \
  uv run --locked --python 3.12 pytest -q --durations=30
SH
)
git archive -o "$A" HEAD && ssh zubair@lab "bash -c $(printf %q "$S") - $R $N" <"$A"; s=$?; rm -f "$A"; (exit $s)
```

- Only committed files reach lab. Never send `app.env`, secrets or production data there.
- Start no full group or heavy replay while Zubair games: wait until `ssh dabba pgrep -f FortniteClient` finds nothing. Targeted tests may run meanwhile.
- A heavy replay runs alone: run it the same way with `flock 8` in place of `flock -s 8` and the last two lines replaced as for a targeted test.
- When Zubair asks to pause lab, run `ssh dabba incus pause lab`; runs freeze where they are. `ssh dabba incus resume lab` continues them.
