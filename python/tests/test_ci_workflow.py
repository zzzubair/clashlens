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

import pytest
import yaml

CI_WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "ci.yml"
LOCKED_ENVIRONMENT = "/tmp/clashlens-ci-venv"
TEST_DATABASE_URL = "postgresql://postgres:postgres@127.0.0.1:5432/clashlens"
RUNTIME_REQUIREMENTS = "/tmp/clashlens-runtime-requirements.txt"


def _workflow() -> dict:
    parsed = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    return parsed


def _expand(
    text: str,
    needs: dict[str, str] | None = None,
    steps: dict[str, dict[str, str]] | None = None,
    matrix: dict[str, int] | None = None,
    **github: str,
) -> str:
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
            "steps": SimpleNamespace(
                **{
                    step: SimpleNamespace(outputs=SimpleNamespace(**outputs))
                    for step, outputs in (steps or {}).items()
                }
            ),
            "matrix": SimpleNamespace(**(matrix or {})),
        }
        result = eval(python, {"__builtins__": {}, **names})
        return str(result).lower() if isinstance(result, bool) else str(result)

    return re.sub(r"\$\{\{(.*?)\}\}", value, text)


def _runs(condition: str, event: str) -> bool:
    return _expand(f"${{{{ {condition} }}}}", event_name=event) == "true"


def _step_runs(step: dict, group: int = 1, skip: str = "") -> bool:
    """Whether a Python or container job step runs after the change check."""
    return "if" not in step or _expand(
        f"${{{{ {step['if']} }}}}",
        steps={"changes": {"skip": skip}},
        matrix={"group": group},
    ) == "true"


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
        "if [command, *args] == json.loads(os.environ['FAIL_COMMAND']):\n"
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
    )
    return workspace, environment


def _run_step(step, command_workspace, job_environment=None, shard="1"):
    workspace, environment = command_workspace
    step_environment = {
        key: value.replace(
            "${{ matrix.group }}",
            (job_environment or {}).get("CLASHLENS_TEST_GROUP", "1"),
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
    assert "if" not in job
    assert job["strategy"] == {"fail-fast": False, "matrix": {"group": [1, 2, 3, 4]}}
    assert job["env"]["CLASHLENS_TEST_DATABASE_URL"] == TEST_DATABASE_URL
    postgres = job["services"]["postgres"]
    assert postgres["image"].startswith("mirror.gcr.io/library/postgres:18@")
    # The service accepts the test database address every step uses.
    assert postgres["env"] == {
        "POSTGRES_DB": "clashlens",
        "POSTGRES_PASSWORD": "postgres",
        "POSTGRES_USER": "postgres",
    }
    assert postgres["ports"] == ["5432:5432"]
    for step in job["steps"]:
        if "run" in step and step.get("id") != "changes":
            if not _step_runs(step, int(group)):
                assert step["name"] == "Development service tests"
                continue
            result = _run_step(
                step, command_workspace, {**job["env"], "CLASHLENS_TEST_GROUP": group}
            )
            assert result.returncode == 0, result.stderr
    calls = _calls(command_workspace)
    assert [(call["command"], call["args"]) for call in calls] == [
        ("uv", ["sync", "--locked"]),
        ("uv", ["run", "ruff", "check", ".", "../development/test_fixtures.py"]),
        ("uv", ["run", "python", "-m", "compileall", "-q", "src"]),
        ("uv", ["run", "pytest", "-q", "--durations=30"]),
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
    assert calls[3]["environment"]["CLASHLENS_TEST_GROUP"] == group
    if group == "1":
        assert calls[-1]["environment"]["PYTHONPATH"] == ".."


def test_native_python_failure_stops_before_development_tests(
    command_workspace,
) -> None:
    step = next(step for step in _python_job()["steps"] if step.get("name") == "Tests")
    command_workspace[1]["FAIL_COMMAND"] = json.dumps(
        ["uv", "run", "pytest", "-q", "--durations=30"]
    )
    result = _run_step(step, command_workspace, _python_job()["env"])
    assert result.returncode == 23
    assert [(call["command"], call["args"]) for call in _calls(command_workspace)] == [
        ("uv", ["run", "pytest", "-q", "--durations=30"]),
    ]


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


def test_python_groups_collect_every_test_once() -> None:
    directory = CI_WORKFLOW.parents[2] / "python"
    environment = dict(os.environ)
    environment.pop("CLASHLENS_TEST_GROUP", None)

    def collect(group=None):
        result = subprocess.run(
            [sys.executable, "-m", "pytest", "--collect-only", "-q"],
            cwd=directory,
            env={**environment, **({"CLASHLENS_TEST_GROUP": group} if group else {})},
            text=True,
            capture_output=True,
            check=True,
            timeout=30,
        )
        return [
            line
            for line in result.stdout.splitlines()
            if line.startswith("tests/") and "::" in line
        ]

    full = collect()
    groups = [collect(group) for group in ("1", "2", "3", "4")]
    assert full and all(groups)
    assert len(full) == len(set(full))
    combined = [node for nodes in groups for node in nodes]
    assert len(combined) == len(set(combined))
    assert sorted(combined) == sorted(full)
    durations = json.loads((directory / "tests" / "ci_test_durations.json").read_text())
    totals = [
        sum(
            durations.get(file.removeprefix("tests/"), 1.0)
            for file in {node.split("::", 1)[0] for node in nodes}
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
        timeout=30,
    )
    assert completed.returncode == pytest.ExitCode.USAGE_ERROR


@pytest.mark.parametrize("shard", ["1", "2"])
@pytest.mark.parametrize(
    "failure",
    [[], ["npm", "audit"], ["react-router", "build"], ["playwright", "test"]],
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
    assert failed == (failure in (["react-router", "build"], ["playwright", "test"]))
    calls = _calls(command_workspace)
    operations = [(call["command"], call["args"]) for call in calls]
    assert operations[: 4 if shard == "1" else 1] == [
        ("npm", ["ci", "--ignore-scripts"]),
        *(
            [("npm", ["audit", "--omit=dev"]), ("npm", ["audit"]), ("npm", ["test"])]
            if shard == "1"
            else []
        ),
    ]
    browser_operations = [
        operation
        for operation in operations
        if operation[0] in ("npx", "react-router", "node", "playwright", "dev")
    ]
    expected = [
        *([("react-router", ["typegen"])] if shard == "1" else []),
        ("npx", ["playwright", "install", "--with-deps", "chromium", "webkit"]),
        ("react-router", ["build"]),
    ]
    if failure != ["react-router", "build"]:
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
        if "run" not in step or step.get("id") == "changes":
            continue
        assert _step_runs(step)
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
    "postgresql://clashlens:clashlens-dev@127.0.0.1:5432/clashlens_test?sslmode=disable"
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
    }
    assert postgres["ports"] == ["5432:5432"]
    for step in job["steps"]:
        if "run" not in step:
            continue
        if "if" in step:
            assert step["if"] == "matrix.group == 1"
            if group != "1":
                continue
        step = {**step, "run": step["run"].replace("${{ matrix.group }}", group)}
        completed = _run_step(step, command_workspace)
        assert completed.returncode == 0, completed.stderr
    operations = [(call["command"], call["args"]) for call in _calls(command_workspace)]
    image = "clashlens-python-check:ci"
    assert [args for command, args in operations if command == "podman"] == [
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
        [
            "run",
            "--rm",
            "--network",
            "host",
            "--tmpfs",
            "/tmp:rw,mode=1777",
            "--env",
            f"CLASHLENS_TEST_DATABASE_URL={PACKAGED_DATABASE_URL}",
            "--env",
            f"CLASHLENS_TEST_GROUP={group}",
            image,
            "uv",
            "run",
            "pytest",
            "-q",
            "--durations=30",
        ],
    ]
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
        ["run", "pytest", "-q", "--durations=30"],
    ]
    assert ("sudo", ["apt-get", "install", "-y", "podman"]) in operations


def test_packaged_python_test_failure_fails_the_group(command_workspace) -> None:
    step = next(
        step
        for step in _workflow()["jobs"]["packaged-python-tests"]["steps"]
        if step.get("name") == "Packaged tests"
    )
    command_workspace[1]["FAIL_COMMAND"] = json.dumps(
        ["uv", "run", "pytest", "-q", "--durations=30"]
    )
    assert _run_step(step, command_workspace).returncode == 23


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


def _changed_files_check(tmp_path, change) -> str:
    """Run the change check on a merge commit made by `change`; return `skip`."""
    repo = tmp_path / "repo"
    (repo / "python" / "src").mkdir(parents=True)
    (repo / "python" / "src" / "moved.py").write_text("old\n")

    def git(*args):
        subprocess.run(
            ["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", *args],
            cwd=repo, check=True, capture_output=True,
        )

    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "main")
    change(repo, git)
    output = tmp_path / "output"
    output.touch()
    step = next(s for s in _python_job()["steps"] if s.get("id") == "changes")
    completed = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=repo, env={**os.environ, "GITHUB_OUTPUT": str(output)},
        capture_output=True, text=True, check=False, timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    return outputs.get("skip", "")


def _edit(*paths):
    def change(repo, git):
        for path in paths:
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text("new\n")
        git("add", "-A")
        git("commit", "-qm", "pull request")
    return change


@pytest.mark.parametrize(
    ("changed", "skipped"),
    [
        (["website/app/root.tsx"], True),
        (["website/app/root.tsx", "website/tests/e2e/player.spec.ts", "README.md"], True),
        (["CLAUDE.md", "brand/README.md", "assets/icon.png"], True),
        (["website/package.json"], False),
        (["website/app/root.tsx", "python/src/moved.py"], False),
        (["python/README.md"], False),
        (["testdata/w6-presentation-parity.json"], False),
        ([".github/workflows/ci.yml"], False),
        (["dev"], False),
    ],
)
def test_pull_requests_changing_only_website_files_or_documents_skip_python_and_container_checks(
    tmp_path, changed, skipped
) -> None:
    jobs = _workflow()["jobs"]
    skip = _changed_files_check(tmp_path, _edit(*changed))
    assert skip == ("true" if skipped else "")
    for name in ("python-tests", "containers"):
        job = jobs[name]
        # The job itself starts on every pull request, so Required checks
        # sees it pass.
        assert _runs(job.get("if", "always()"), "pull_request")
        steps = job["steps"]
        check = next(i for i, step in enumerate(steps) if step.get("id") == "changes")
        assert _runs(steps[check]["if"], "pull_request")
        assert [_step_runs(step, skip=skip) for step in steps[check + 1 :]] == [
            not skipped
        ] * len(steps[check + 1 :])


def test_a_file_moved_out_of_python_into_the_website_runs_every_check(tmp_path) -> None:
    def move(repo, git):
        (repo / "website").mkdir()
        git("mv", "python/src/moved.py", "website/moved.py")
        git("commit", "-qm", "pull request")

    assert _changed_files_check(tmp_path, move) == ""


def test_an_unreadable_change_list_runs_every_check(tmp_path) -> None:
    # A checkout without the parent commit cannot list the changed files.
    assert _changed_files_check(tmp_path, lambda repo, git: None) == ""


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_main_and_manual_runs_never_skip_python_or_container_checks(event) -> None:
    jobs = _workflow()["jobs"]
    for name in ("python-tests", "containers"):
        check = next(s for s in jobs[name]["steps"] if s.get("id") == "changes")
        # The check does not run, so it sets no `skip` and every step runs.
        assert not _runs(check["if"], event)
        assert all(_step_runs(step) for step in jobs[name]["steps"])
    for name in ("website-tests", "packaged-python-tests", "container-runtime"):
        assert "steps.changes" not in json.dumps(jobs[name])
