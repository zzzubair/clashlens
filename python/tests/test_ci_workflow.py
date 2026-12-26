from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import conftest
import pytest
import test_ops_backup
import yaml

CI_WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "ci.yml"
LOCKED_ENVIRONMENT = "/tmp/clashlens-ci-venv"
TEST_DATABASE_URL = (
    "postgresql://postgres:postgres@/clashlens?host=/tmp/clashlens-postgres"
)
DATABASE_SOCKET = ["/tmp/clashlens-postgres:/var/run/postgresql"]
RUNTIME_REQUIREMENTS = "/tmp/clashlens-runtime-requirements.txt"
THROWAWAY_DATABASE = "-c fsync=off -c full_page_writes=off -c synchronous_commit=off"


def _workflow() -> dict:
    parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    return parsed


def _expand(text: str, needs: dict[str, str] | None = None, **github: str) -> str:
    """Expand GitHub ${{ }} expressions using only the operators ci.yml uses."""

    def value(match: re.Match) -> str:
        python = match[1].replace("&&", " and ").replace("||", " or ").strip()
        python = re.sub(r"\bneeds\.([\w-]+)", r"needs['\1']", python)
        names = {
            "always": lambda: True,
            "github": SimpleNamespace(**github),
            "needs": {
                job: SimpleNamespace(result=r) for job, r in (needs or {}).items()
            },
        }
        result = eval(python, {"__builtins__": {}, **names})
        return str(result).lower() if isinstance(result, bool) else str(result)

    return re.sub(r"\$\{\{(.*?)\}\}", value, text)


def _runs(condition: str, event: str) -> bool:
    return _expand(f"${{{{ {condition} }}}}", event_name=event) == "true"


def _python_job() -> dict:
    jobs = _workflow()["jobs"]
    assert isinstance(jobs, dict)
    python_job = jobs.get("python-tests")
    assert isinstance(python_job, dict)
    return python_job


@pytest.fixture
def command_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    for directory in ("python", "website", "development", "bin"):
        (workspace / directory).mkdir(parents=True, exist_ok=True)
    (workspace / "development" / "test_fixtures.py").touch()
    (workspace / "website" / "package.json").write_bytes(
        (CI_WORKFLOW.parents[2] / "website" / "package.json").read_bytes()
    )
    calls = workspace / "calls.jsonl"
    substitute = (
        f"#!{sys.executable}\n"
        "import json, os, shlex, subprocess, sys\n"
        "from pathlib import Path\n"
        "command = Path(sys.argv[0]).name\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['COMMAND_LOG'], 'a') as log:\n"
        "    log.write(json.dumps({'command': command, 'args': args, "
        "'cwd': os.getcwd(), 'environment': {key: os.environ.get(key) for key in "
        "('UV_PROJECT_ENVIRONMENT', 'CLASHLENS_TEST_DATABASE_URL', 'PYTHONPATH', "
        "'CLASHLENS_TEST_GROUP')}}) + '\\n')\n"
        "group = os.environ.get('FAIL_GROUP', os.environ.get('CLASHLENS_TEST_GROUP'))\n"
        "if ([command, *args] == json.loads(os.environ['FAIL_COMMAND'])\n"
        "        and group == os.environ.get('CLASHLENS_TEST_GROUP')):\n"
        "    sys.exit(23)\n"
        "if command == 'npm' and (args[:1] == ['run'] or args == ['test']):\n"
        "    name = args[1] if args[0] == 'run' else 'test'\n"
        "    script = json.loads(Path('package.json').read_text())['scripts'][name]\n"
        "    extra = args[args.index('--') + 1 :] if '--' in args else []\n"
        "    script = ' '.join([script, *map(shlex.quote, extra)])\n"
        "    sys.exit(subprocess.call(['bash', '-e', '-o', 'pipefail', '-c', script]))\n"
        "if command == 'podman' and args[:1] == ['run']:\n"
        "    os.chdir(Path(os.environ['GITHUB_WORKSPACE']) / 'python')\n"
        "    image = args.index('clashlens-python-check:ci')\n"
        "    sys.exit(subprocess.call(args[image + 1:]))\n"
    )
    for command in (
        "uv",
        "npm",
        "npx",
        "sudo",
        "podman",
        "react-router",
        "tsc",
        "eslint",
        "prettier",
        "vitest",
        "node",
        "playwright",
    ):
        executable = workspace / "bin" / command
        executable.write_text(substitute)
        executable.chmod(0o700)
    dev = workspace / "dev"
    dev.write_text(substitute)
    dev.chmod(0o700)
    environment = dict(
        os.environ,
        PATH=f"{workspace / 'bin'}:{os.environ['PATH']}",
        COMMAND_LOG=str(calls),
        FAIL_COMMAND="[]",
        GITHUB_WORKSPACE=str(workspace),
        RUNNER_TEMP=str(tmp_path),
    )
    return workspace, environment


def _run_step(step, command_workspace, job_environment=None, shard="1", group="1"):
    workspace, environment = command_workspace
    step_environment = {
        key: value.replace(
            "${{ matrix.group }}", group
        ).replace("${{ matrix.shard }}", shard)
        for key, value in step.get("env", {}).items()
    }
    return subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=workspace / step.get("working-directory", "."),
        env={**environment, **(job_environment or {}), **step_environment},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _calls(command_workspace):
    log = command_workspace[0] / "calls.jsonl"
    return (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )


def test_every_job_pulls_docker_hub_images_from_a_public_copy(
    command_workspace,
) -> None:
    workflow = _workflow()
    mirror = workflow["env"]["DOCKER_HUB_MIRROR"]
    assert tomllib.loads(mirror) == {
        "registry": [
            {"location": "docker.io", "mirror": [{"location": "mirror.gcr.io"}]}
        ]
    }
    workspace, _ = command_workspace
    sudo = workspace / "bin" / "sudo"
    sudo.write_text(
        f"#!{sys.executable}\nimport json, os, sys\n"
        "stdin = sys.stdin.read() if sys.argv[1:2] == ['tee'] else None\n"
        "with open(os.environ['COMMAND_LOG'], 'a') as log:\n"
        "    log.write(json.dumps({'command': 'sudo', 'args': sys.argv[1:], "
        "'stdin': stdin}) + '\\n')\n"
    )
    drop_in = "/etc/containers/registries.conf.d/docker-hub-mirror.conf"
    write_mirror = {"command": "sudo", "args": ["tee", drop_in], "stdin": mirror + "\n"}
    mirrored_jobs = set()
    for name, job in workflow["jobs"].items():
        for service in job.get("services", {}).values():
            assert service["image"].startswith("mirror.gcr.io/library/")
        (workspace / "calls.jsonl").unlink(missing_ok=True)
        for step in job["steps"]:
            if "run" in step:
                _run_step(step, command_workspace, {"DOCKER_HUB_MIRROR": mirror})
        calls = _calls(command_workspace)
        pulls = [i for i, c in enumerate(calls) if c["command"] in ("podman", "dev")]
        if pulls:
            mirrored_jobs.add(name)
            assert write_mirror in calls[: pulls[0]], name
    assert mirrored_jobs == {
        "website-tests",
        "containers",
        "packaged-python-tests",
        "container-runtime",
    }


@pytest.mark.parametrize("group", ["1", "2", "3", "4"])
def test_python_groups_have_independent_postgresql_and_run_development_tests_once(
    command_workspace, group
) -> None:
    job = _python_job()
    assert _runs(job["if"], "pull_request")
    assert job["strategy"] == {"fail-fast": False, "matrix": {"group": [1, 2, 3, 4]}}
    assert job["env"]["CLASHLENS_TEST_DATABASE_URL"] == TEST_DATABASE_URL
    postgres = job["services"]["postgres"]
    assert postgres["image"].startswith("mirror.gcr.io/library/postgres:18@")
    # The service accepts the test database address every step uses.
    assert postgres["env"] == {
        "POSTGRES_DB": "clashlens",
        "POSTGRES_PASSWORD": "postgres",
        "POSTGRES_USER": "postgres",
        "POSTGRES_INITDB_ARGS": THROWAWAY_DATABASE,
    }
    assert postgres["volumes"] == DATABASE_SOCKET
    for step in job["steps"]:
        if "run" in step:
            if "if" in step:
                assert step["name"] == "Development service tests"
                assert step["if"] == "matrix.group == 1"
                if group != "1":
                    continue
            result = _run_step(step, command_workspace, job["env"], group=group)
            assert result.returncode == 0, result.stderr
    calls = _calls(command_workspace)
    assert [(call["command"], call["args"]) for call in calls] == [
        ("uv", ["sync", "--locked"]),
        ("uv", ["run", "ruff", "check", ".", "../development/test_fixtures.py"]),
        ("uv", ["run", "python", "-m", "compileall", "-q", "src"]),
        *[("uv", ["run", "pytest", "-q", "--durations=30"])] * 4,
        *(
            [("uv", ["run", "pytest", "-q", "../development/test_fixtures.py"])]
            if group == "1"
            else []
        ),
    ]
    for call in calls:
        assert call["cwd"] == str(command_workspace[0] / "python")
        assert call["environment"]["UV_PROJECT_ENVIRONMENT"] == LOCKED_ENVIRONMENT
        assert call["environment"]["CLASHLENS_TEST_DATABASE_URL"] == TEST_DATABASE_URL
    assert _test_groups(calls) == _four_groups(group)
    if group == "1":
        assert calls[-1]["environment"]["PYTHONPATH"] == ".."


def _test_groups(calls) -> list[str]:
    return sorted(
        call["environment"]["CLASHLENS_TEST_GROUP"]
        for call in calls
        if call["args"] == ["run", "pytest", "-q", "--durations=30"]
    )


def _four_groups(job: str) -> list[str]:
    """The four of the sixteen test groups that CI's Python job ``job`` runs."""
    return sorted(f"{int(job) * 4 - offset}/16" for offset in range(4))


def test_native_python_failure_stops_before_development_tests(command_workspace) -> None:
    _assert_group_failure(command_workspace, "python-tests", "Tests", "1/16")


def test_packaged_python_test_failure_fails_the_group(command_workspace) -> None:
    _assert_group_failure(command_workspace, "packaged-python-tests", "Packaged tests", "1/16")


@pytest.mark.parametrize(
    ("job", "name"),
    [("python-tests", "Tests"), ("packaged-python-tests", "Packaged tests")],
)
def test_last_group_failure_also_fails_the_job(command_workspace, job, name) -> None:
    _assert_group_failure(command_workspace, job, name, "4/16")


def _assert_group_failure(command_workspace, job, name, failing) -> None:
    step = next(
        step for step in _workflow()["jobs"][job]["steps"] if step.get("name") == name
    )
    command_workspace[1]["FAIL_COMMAND"] = json.dumps(
        ["uv", "run", "pytest", "-q", "--durations=30"]
    )
    command_workspace[1]["FAIL_GROUP"] = failing
    result = _run_step(step, command_workspace)
    assert result.returncode != 0
    assert _test_groups(_calls(command_workspace)) == _four_groups("1")


RESULTS = ["success", "failure", "cancelled", "skipped"]


@pytest.mark.parametrize("event", ["pull_request", "push", "workflow_dispatch"])
@pytest.mark.parametrize(
    "needed",
    [
        "python-tests",
        "website-tests",
        "containers",
        "packaged-python-tests",
        "container-runtime",
    ],
)
@pytest.mark.parametrize("result", RESULTS)
def test_one_required_check_rejects_any_failed_cancelled_or_missing_job(
    command_workspace, event, needed, result
) -> None:
    jobs = _workflow()["jobs"]
    required = jobs["required"]
    assert required["name"] == "Required checks"
    assert _runs(required["if"], event)
    # Every other job feeds the one required check, and nothing else waits.
    assert sorted(required["needs"]) == sorted(set(jobs) - {"required"})
    assert [name for name, job in jobs.items() if "needs" in job] == ["required"]
    step = required["steps"][0]

    def expected(job):
        return "success" if _runs(jobs[job].get("if", "always()"), event) else "skipped"

    results = {job: expected(job) for job in required["needs"]}
    results[needed] = result
    env = {
        key: _expand(text, needs=results, event_name=event)
        for key, text in step["env"].items()
    }
    completed = _run_step({**step, "env": env}, command_workspace)
    assert (completed.returncode == 0) == (result == expected(needed))


def test_python_groups_collect_every_test_once(monkeypatch) -> None:
    directory = CI_WORKFLOW.parents[2] / "python"
    environment = dict(os.environ)
    environment.pop("CLASHLENS_TEST_GROUP", None)

    def collect(**group):
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q"],
            cwd=directory,
            env={**environment, **group},
            text=True,
            capture_output=True,
            check=True,
            timeout=60,
        )
        return [
            line
            for line in result.stdout.splitlines()
            if line.startswith("tests/") and "::" in line
        ]

    full = collect()
    assert len(full) == len(set(full)) > 1000

    def select(group):
        items = [
            SimpleNamespace(nodeid=node, path=directory / node.split("::", 1)[0])
            for node in full
        ]
        dropped = []
        hook = SimpleNamespace(pytest_deselected=lambda items: dropped.extend(items))
        monkeypatch.setenv("CLASHLENS_TEST_GROUP", group)
        conftest.pytest_collection_modifyitems(SimpleNamespace(hook=hook), items)
        assert len(items) + len(dropped) == len(full)
        return [item.nodeid for item in items]

    groups = [select(f"{number}/16") for number in range(1, 17)]
    assert sorted(node for nodes in groups for node in nodes) == sorted(full)
    assert collect(CLASHLENS_TEST_GROUP="3/16") == groups[2]

    durations = json.loads((directory / "tests" / "ci_test_durations.json").read_text())
    totals = [
        sum(
            durations.get(name, 1.0)
            for name in {
                test if test in durations else test.split("::", 1)[0]
                for test in (node.removeprefix("tests/") for node in nodes)
            }
        )
        for nodes in groups
    ]
    assert max(totals) / min(totals) < 1.10


def test_invalid_python_group_fails_instead_of_silently_omitting_tests() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q"],
        cwd=CI_WORKFLOW.parents[2] / "python",
        env={**os.environ, "CLASHLENS_TEST_GROUP": "5"},
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert completed.returncode == pytest.ExitCode.USAGE_ERROR


@pytest.mark.parametrize("group", ["17/16", "0/16"])
def test_out_of_range_group_is_rejected(monkeypatch, group) -> None:
    monkeypatch.setenv("CLASHLENS_TEST_GROUP", group)
    with pytest.raises(pytest.UsageError):
        conftest.pytest_collection_modifyitems(None, [])


BROWSER_INSTALL = ["playwright", "install", "--with-deps", "chromium", "webkit"]


@pytest.mark.parametrize("shard", ["1", "2"])
@pytest.mark.parametrize(
    "failure",
    [
        [],
        ["npm", "audit"],
        ["react-router", "build"],
        ["playwright", "test"],
        pytest.param(["tsc", "--noEmit"], id="typecheck"),
        pytest.param(["vitest", "run"], id="unit"),
        pytest.param(["npx", *BROWSER_INSTALL], id="browser-install"),
        pytest.param(["dev", "build"], id="image-build"),
    ],
)
def test_website_job_uses_node_24_lockfile_and_browser_acceptance_gate(
    command_workspace, failure, shard
) -> None:
    job = _workflow()["jobs"]["website-tests"]
    assert "if" not in job
    assert job["strategy"] == {"fail-fast": False, "matrix": {"shard": [1, 2]}}
    setup_node = next(
        step
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/setup-node@")
    )
    assert setup_node["with"]["node-version"] == "24"

    cleanup = next(step for step in job["steps"] if "Clean up" in step.get("name", ""))
    assert cleanup["if"] == "always()"
    command_workspace[1]["FAIL_COMMAND"] = json.dumps(
        ["playwright", "test", f"--shard={shard}/2"]
        if failure[:1] == ["playwright"]
        else failure
    )
    checks_fail = shard == "1" and failure[:1] in (["tsc"], ["vitest"])
    install_fails = failure[:1] in (["npx"], ["dev"])
    failed = False
    for step in job["steps"]:
        if "run" not in step or (failed and step.get("if") != "always()"):
            continue
        if step is not cleanup and "if" in step:
            # Website checks run once, beside the first half of the browser tests.
            assert step["if"] == "matrix.shard == 1"
            if shard != "1":
                continue
        result = _run_step(step, command_workspace, shard=shard)
        if result.returncode and not step.get("continue-on-error", False):
            failed = True
    assert failed == (
        checks_fail
        or install_fails
        or failure in (["react-router", "build"], ["playwright", "test"])
    )
    calls = _calls(command_workspace)
    operations = [(call["command"], call["args"]) for call in calls]
    assert operations[: 3 if shard == "1" else 1] == [
        ("npm", ["ci", "--ignore-scripts"]),
        *(
            [("npm", ["audit", "--omit=dev"]), ("npm", ["audit"])]
            if shard == "1"
            else []
        ),
    ]
    beside_each_other = [
        ("npx", BROWSER_INSTALL),
        ("dev", ["build"]),
        *(
            [
                ("npm", ["test"]),
                ("react-router", ["typegen"]),
                ("tsc", ["--noEmit"]),
                ("vitest", ["run"]),
            ]
            if shard == "1"
            else []
        ),
    ]
    for check in beside_each_other:
        assert operations.count(check) == 1
    if shard == "1":
        for checker in ("eslint", "prettier"):
            assert [name for name, _ in operations].count(checker) == 1
    browser_operations = [
        operation
        for operation in operations
        if operation[0] in ("react-router", "node", "playwright", "dev")
        and operation not in beside_each_other
    ]
    expected = [] if checks_fail or install_fails else [("react-router", ["build"])]
    if expected and failure != ["react-router", "build"]:
        expected.extend(
            [
                ("node", ["./scripts/check-browser-assets.mjs"]),
                ("playwright", ["test", f"--shard={shard}/2"]),
            ]
        )
    assert browser_operations == expected
    for call in calls:
        if call["command"] != "podman":
            assert call["cwd"] == str(command_workspace[0] / "website")


def test_pr_packaging_audits_builds_and_runs_packaged_tests(
    command_workspace,
) -> None:
    job = _workflow()["jobs"]["containers"]
    assert job["name"] == "Container packaging and runtime checks"
    assert "if" not in job
    for step in job["steps"]:
        if "run" not in step:
            continue
        if "if" in step:
            assert not _runs(step["if"], "pull_request")
            continue
        completed = _run_step(step, command_workspace)
        assert completed.returncode == 0, completed.stderr
    operations = [(call["command"], call["args"]) for call in _calls(command_workspace)]
    assert not any(command == "dev" for command, _ in operations)
    builds = [
        args
        for command, args in operations
        if command == "podman" and args[0] == "build"
    ]
    assert builds == [
        [
            "build",
            "--target",
            "production",
            "--file",
            "deploy/postgres/Containerfile",
            "--tag",
            "clashlens-postgres:ci",
            "deploy/postgres",
        ],
        [
            "build",
            "--file",
            "deploy/egress-proxy/Containerfile",
            "--tag",
            "clashlens-egress-proxy:ci",
            "deploy/egress-proxy",
        ],
        [
            "build",
            "--file",
            "development/PythonCheck.Containerfile",
            "--tag",
            "clashlens-python-check:ci",
            ".",
        ],
    ]
    # The packages the services run with are checked against known advisories
    # before anything is built.
    audit = [call for call in _calls(command_workspace) if call["command"] == "uv"][:2]
    assert audit[0]["args"] == [
        "export", "--locked", "--no-dev", "--no-emit-project", "--format",
        "requirements-txt", "--output-file", RUNTIME_REQUIREMENTS,
    ]
    assert audit[1]["args"][:5] == ["tool", "run", "--from", "pip-audit==2.10.1", "pip-audit"]
    assert {call["cwd"] for call in audit} == {str(command_workspace[0] / "python")}
    assert operations.index(("uv", audit[1]["args"])) < operations.index(("podman", builds[0]))
    assert operations[-2:] == [
        (
            "podman",
            [
                "run",
                "--rm",
                "--tmpfs",
                "/tmp:rw,mode=1777",
                "clashlens-python-check:ci",
                "uv",
                "run",
                "--locked",
                "pytest",
                "-q",
                "tests/test_ops_backup.py",
                "tests/test_ops_keep_running.py",
                "tests/test_support_wrapper.py",
            ],
        ),
        (
            "uv",
            [
                "run",
                "--locked",
                "pytest",
                "-q",
                "tests/test_ops_backup.py",
                "tests/test_ops_keep_running.py",
                "tests/test_support_wrapper.py",
            ],
        ),
    ]
    assert _calls(command_workspace)[-1]["cwd"] == str(command_workspace[0] / "python")


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_main_and_manual_runs_require_the_backup_language_test_on_ubuntu(
    command_workspace, event
) -> None:
    job = _workflow()["jobs"]["containers"]
    (step,) = [s for s in job["steps"] if "if" in s and _runs(s["if"], event)]
    assert not step.get("continue-on-error")
    workspace, env = command_workspace
    locale = workspace / "bin" / "locale"
    locale.write_text("#!/bin/sh\nprintf '%s\\n' C C.utf8 POSIX\n")
    locale.chmod(0o700)
    assert _run_step(step, command_workspace).returncode != 0
    assert not _calls(command_workspace)

    locale.write_text("#!/bin/sh\nprintf '%s\\n' C C.utf8 en_US.utf8 POSIX\n")
    backup = test_ops_backup.test_backup_accepts_unchanged_release_across_locales
    case = f"tests/{test_ops_backup.__name__}.py::{backup.__name__}"
    command = ["uv", "run", "--locked", "pytest", "-v", case]
    env["FAIL_COMMAND"] = json.dumps(command)
    assert _run_step(step, command_workspace).returncode == 23
    (call,) = _calls(command_workspace)
    assert [call["command"], *call["args"]] == command
    assert call["cwd"] == str(workspace / "python")


def test_packaging_test_failure_fails_the_container_step(command_workspace) -> None:
    step = next(
        step
        for step in _workflow()["jobs"]["containers"]["steps"]
        if "Verify packaged" in step.get("name", "")
    )
    command_workspace[1]["FAIL_COMMAND"] = json.dumps(
        [
            "uv",
            "run",
            "--locked",
            "pytest",
            "-q",
            "tests/test_ops_backup.py",
            "tests/test_ops_keep_running.py",
            "tests/test_support_wrapper.py",
        ]
    )
    result = _run_step(step, command_workspace)
    assert result.returncode == 23
    assert [call["command"] for call in _calls(command_workspace)] == ["podman", "uv"]


@pytest.mark.parametrize(
    ("today", "skipped"),
    [("2026-12-22", True), ("2027-01-15", True), ("2027-01-16", False), ("2027-03-01", False)],
)
def test_runtime_audit_skips_only_the_pillow_imagemath_advisory_until_16_january_2027(
    command_workspace, today, skipped
) -> None:
    """The blocking audit skips only Pillow advisory GHSA-rr9w-vmjp-9cg9, the
    exception agreed while no Pillow release fixes it, and only before
    16 January 2027 by the UTC calendar; from that day it audits everything
    again until Pillow is upgraded."""
    result = _run_runtime_audit(command_workspace, f'[ "$*" = "-u +%F" ] && echo {today}')
    assert result.returncode == 0, result.stderr
    audit = [call["args"] for call in _calls(command_workspace) if call["command"] == "uv"]
    assert audit[1] == [
        "tool", "run", "--from", "pip-audit==2.10.1", "pip-audit", "--strict",
        "--disable-pip", "--progress-spinner", "off",
        *(["--ignore-vuln", "GHSA-rr9w-vmjp-9cg9"] if skipped else []),
        "--requirement", RUNTIME_REQUIREMENTS,
    ]


def test_runtime_audit_fails_when_the_date_cannot_be_read(command_workspace) -> None:
    """A clock that cannot be read must not leave the Pillow advisory skipped:
    the step stops before auditing."""
    result = _run_runtime_audit(command_workspace, "exit 1")
    assert result.returncode != 0
    assert [call["args"][0] for call in _calls(command_workspace)] == ["export"]


def _run_runtime_audit(command_workspace, clock: str) -> subprocess.CompletedProcess:
    """Run the runtime audit step with `date` replaced by the shell lines `clock`."""
    date = command_workspace[0] / "bin" / "date"
    date.write_text(f"#!/bin/sh\n{clock}\n")
    date.chmod(0o700)
    step = next(
        step
        for step in _workflow()["jobs"]["containers"]["steps"]
        if step.get("name") == "Python runtime dependency audit (blocking)"
    )
    return _run_step(step, command_workspace)


PACKAGED_DATABASE_URL = (
    "postgresql://clashlens:clashlens-dev@/clashlens_test?host=/run/clashlens-postgres"
)


@pytest.mark.parametrize("group", ["1", "2", "3", "4"])
def test_packaged_python_groups_run_the_full_packaged_suite_once(
    command_workspace, group
) -> None:
    job = _workflow()["jobs"]["packaged-python-tests"]
    assert job["strategy"] == {"fail-fast": False, "matrix": {"group": [1, 2, 3, 4]}}
    # The development stack's database image, user and test database.
    postgres = job["services"]["postgres"]
    assert postgres["image"].startswith("mirror.gcr.io/library/postgres:18-alpine@")
    assert postgres["env"] == {
        "POSTGRES_DB": "clashlens_test",
        "POSTGRES_PASSWORD": "clashlens-dev",
        "POSTGRES_USER": "clashlens",
        "POSTGRES_INITDB_ARGS": THROWAWAY_DATABASE,
    }
    assert postgres["volumes"] == DATABASE_SOCKET
    for step in job["steps"]:
        if "run" not in step:
            continue
        if "if" in step:
            assert step["if"] == "matrix.group == 1"
            if group != "1":
                continue
        completed = _run_step(step, command_workspace, group=group)
        assert completed.returncode == 0, completed.stderr
    operations = [(call["command"], call["args"]) for call in _calls(command_workspace)]
    image = "clashlens-python-check:ci"
    *podman, tests = [args for command, args in operations if command == "podman"]
    assert podman == [
        [
            "build",
            "--file",
            "development/PythonCheck.Containerfile",
            "--tag",
            image,
            ".",
        ],
        *(
            [
                [
                    "run",
                    "--rm",
                    "--tmpfs",
                    "/tmp:rw,mode=1777",
                    image,
                    "sh",
                    "-c",
                    (
                        "uv run ruff check . ../development/*.py && uv run python -m "
                        "compileall -q src ../development && uv run pytest -q "
                        "../development/test_fixtures.py"
                    ),
                ]
            ]
            if group == "1"
            else []
        ),
    ]
    assert tests[:-1] == [
        "run", "--rm", "--network", "host", "--tmpfs", "/tmp:rw,mode=1777",
        "--volume", "/tmp/clashlens-postgres:/run/clashlens-postgres",
        "--env", f"CLASHLENS_TEST_DATABASE_URL={PACKAGED_DATABASE_URL}",
        "--env", "JOB", image, "sh", "-c",
    ]
    assert _test_groups(_calls(command_workspace)) == _four_groups(group)
    assert [args for command, args in operations if command == "uv"] == [
        *(
            [
                ["run", "ruff", "check", ".", "../development/test_fixtures.py"],
                ["run", "python", "-m", "compileall", "-q", "src", "../development"],
                ["run", "pytest", "-q", "../development/test_fixtures.py"],
            ]
            if group == "1"
            else []
        ),
        *[["run", "pytest", "-q", "--durations=30"]] * 4,
    ]
    assert ("sudo", ["apt-get", "install", "-y", "podman"]) in operations


@pytest.mark.parametrize("event", ["pull_request", "push", "workflow_dispatch"])
def test_full_container_runtime_runs_only_on_main_pushes_and_manual_runs(
    command_workspace, event
) -> None:
    workflow = _workflow()
    # PyYAML's YAML 1.1 parser treats the GitHub Actions key "on" as True.
    assert workflow[True] == {
        "push": {"branches": ["main"]},
        "pull_request": None,
        "workflow_dispatch": None,
    }
    job = workflow["jobs"]["container-runtime"]
    assert "needs" not in job
    selected = _runs(job["if"], event)
    assert selected == (event != "pull_request")
    assert _runs(workflow["jobs"]["packaged-python-tests"]["if"], event) == selected
    assert _runs(workflow["jobs"]["python-tests"]["if"], event) != selected
    if selected:
        for step in job["steps"]:
            if "run" in step:
                assert _run_step(step, command_workspace).returncode == 0
        assert _calls(command_workspace)[-1]["command"] == "dev"
        assert _calls(command_workspace)[-1]["args"] == ["check"]
    else:
        assert _calls(command_workspace) == []


def test_only_newer_pull_request_runs_cancel_older_ones() -> None:
    settings = _workflow()["concurrency"]

    def run(event, ref, sha):
        github = {"event_name": event, "ref": ref, "sha": sha}
        return (
            _expand(settings["group"], **github),
            _expand(settings["cancel-in-progress"], **github),
        )

    main_runs = [
        run("push", "refs/heads/main", "a" * 40),
        run("push", "refs/heads/main", "b" * 40),
        run("workflow_dispatch", "refs/heads/main", "c" * 40),
    ]
    pull_request_runs = [
        run("pull_request", "refs/pull/7/merge", "d" * 40),
        run("pull_request", "refs/pull/7/merge", "e" * 40),
    ]
    assert len({group for group, _ in main_runs + pull_request_runs[:1]}) == 4
    assert {cancel for _, cancel in main_runs} == {"false"}
    assert pull_request_runs[0] == pull_request_runs[1]
    assert pull_request_runs[0][1] == "true"


@pytest.mark.parametrize("exists", [True, False])
def test_browser_cleanup_only_removes_its_own_stack(tmp_path, exists) -> None:
    calls = tmp_path / "calls"
    podman = tmp_path / "podman"
    podman.write_text(
        f"#!{sys.executable}\nimport json,sys\n"
        f"with open({str(calls)!r}, 'a') as log: log.write(json.dumps(sys.argv[1:])+'\\n')\n"
        f"sys.exit({int(not exists)} if sys.argv[2] == 'exists' else 0)\n"
    )
    podman.chmod(0o700)
    step = next(
        step
        for step in _workflow()["jobs"]["website-tests"]["steps"]
        if "Clean up" in step.get("name", "")
    )
    subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        check=True,
        env=dict(
            os.environ,
            PATH=f"{tmp_path}:{os.environ['PATH']}",
            GITHUB_WORKSPACE=str(tmp_path),
        ),
    )
    project = (
        f"clashlens-dev-{hashlib.sha256(str(tmp_path).encode()).hexdigest()[:10]}-e2e"
    )
    expected = [["pod", "exists", project]]
    if exists:
        expected.append(["pod", "rm", "--force", project])
    for suffix in ("postgres-data", "archive-data", "spool"):
        expected.append(["volume", "exists", f"{project}-{suffix}"])
        if exists:
            expected.append(["volume", "rm", f"{project}-{suffix}"])
    assert [json.loads(line) for line in calls.read_text().splitlines()] == expected
