from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

CI_WORKFLOW = Path(__file__).parents[2] / ".github" / "workflows" / "ci.yml"
RUNTIME_REQUIREMENTS = "/tmp/clashlens-runtime-requirements.txt"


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


@pytest.fixture
def command_workspace(tmp_path):
    workspace = tmp_path / "workspace"
    for directory in ("python", "bin"):
        (workspace / directory).mkdir(parents=True)
    uv = workspace / "bin" / "uv"
    uv.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['COMMAND_LOG'], 'a') as log:\n"
        "    log.write(json.dumps({'command': 'uv', 'args': sys.argv[1:]}) + '\\n')\n"
    )
    uv.chmod(0o700)
    environment = dict(
        os.environ,
        PATH=f"{workspace / 'bin'}:{os.environ['PATH']}",
        COMMAND_LOG=str(workspace / "calls.jsonl"),
    )
    return workspace, environment


def _run_step(step, command_workspace):
    workspace, environment = command_workspace
    return subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=workspace / step.get("working-directory", "."),
        env={**environment, **step.get("env", {})},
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
