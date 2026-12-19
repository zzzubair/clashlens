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

Don't run a whole suite group or a heavy replay on shake. Run them on `lab`, an Arch VM on Zubair's gaming PC dabba, capped at 6 CPUs and 12 GiB of memory. It is up only while dabba is on and may be paused, so an SSH that hangs or refuses means wait, not fall back to shake. GitHub's checks stay the final gate before merge.

lab has PostgreSQL 18, uv 0.13.5 and Python 3.12, matching CI. From your worktree's root on shake, with your work committed, this runs group `N` (1 to 4) on a fresh database named after your worktree and deletes it after:

```sh
N=3; R=$(basename "$PWD")-g$N
git archive HEAD | ssh zubair@lab "rm -rf runs/$R && mkdir -p runs/$R && tar -x -C runs/$R"
ssh zubair@lab bash -s -- "$R" "$N" <<'SH'
cd ~/runs/$1/python || exit 1
dropdb --if-exists -f "$1"; createdb "$1" || exit 1
CLASHLENS_TEST_DATABASE_URL="postgresql://zubair@127.0.0.1:5432/$1" CLASHLENS_TEST_GROUP=$2 \
  flock -s ~/heavy.lock uv run --locked --python 3.12 pytest -q --durations=30
s=$?; dropdb -f "$1"; rm -rf ~/runs/$1; exit $s
SH
```

- Only committed files reach lab. Never send `app.env`, secrets or production data there.
- Two groups may run at once. A heavy replay runs alone: run it the same way with `flock ~/heavy.lock` instead of `flock -s ~/heavy.lock`, so it waits for running groups and they wait for it.
- Zubair pauses lab with `ssh dabba incus pause lab` and resumes it with `ssh dabba incus resume lab`. A paused run continues where it stopped.
