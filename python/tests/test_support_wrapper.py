from __future__ import annotations

import errno
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


@pytest.mark.parametrize("name, arguments, secret", [
    ("support-transfer", [
        "--verification-request-id", "00000000-0000-4000-8000-000000000029",
        "--player-tag", "#2PP",
        "--from-account-public-id", "00000000-0000-4000-8000-000000000030",
        "--to-account-public-id", "00000000-0000-4000-8000-000000000031",
    ], "sentinel-player-secret-must-not-appear"),
    ("support-recovery", [
        "--target-account-public-id", "00000000-0000-4000-8000-00000000abcd",
        "--player-tag", "#2PP", "--discord-user-id", "1234567890123456789",
    ], "sentinel-recovery-secret-must-not-appear"),
    ("replay-request", [
        "--observation-id", "7", "--parser-version", "profile-parser-v2",
    ], "sentinel-replay-secret-must-not-appear"),
])
def test_host_wrapper_denies_untrusted_operator(name, arguments, secret):
    wrapper = ROOT / "deploy" / name
    text = wrapper.read_text(encoding="utf-8")
    assert "CLASHLENS_DATABASE_URL" not in text
    assert re.search(r"(?<!SUDO_)\$\{?USER\b", text) is None
    if name != "support-recovery":
        assert "token" not in text.lower()

    syntax = subprocess.run(["bash", "-n", wrapper], check=False, capture_output=True, text=True)
    assert syntax.returncode == 0, syntax.stderr
    rejected = subprocess.run(
        [wrapper, *arguments, "--reason", secret], check=False, capture_output=True, text=True,
        env={**os.environ, "SUDO_USER": "untrusted", "SUDO_UID": "1000"},
    )
    assert rejected.returncode != 0
    assert rejected.stdout.strip() == f"{name.replace('-', '_')}_status=denied"
    assert secret not in rejected.stdout + rejected.stderr


def test_support_transfer_limits_database_waits():
    text = (ROOT / "deploy" / "support-transfer").read_text()
    assert "PGOPTIONS='-c statement_timeout=10000 -c lock_timeout=10000'" in text


def test_support_recovery_requires_sudo_and_a_private_token_prompt():
    wrapper = ROOT / "deploy" / "support-recovery"
    # The denied run stops at the root check, before the permission list and token prompt.
    text = wrapper.read_text()
    assert 'operator_identity="sudo:${SUDO_USER}:${SUDO_UID}"' in text
    assert re.search(r"--official-(key-file|proxy-url)", text) is None
    assert re.search(r"--[a-z-]*token", text) is None
    assert 'grep -Fqx -- "$SUDO_USER" "$OPERATOR_ALLOWLIST"' in text
    assert "read_recovery_token || status_unavailable" in text
    denied = subprocess.run(
        [wrapper], check=False, capture_output=True, text=True,
        env={**os.environ, "SUDO_USER": "", "SUDO_UID": ""},
    )
    assert denied.returncode != 0
    assert denied.stdout.strip() == "support_recovery_status=denied"


def test_support_recovery_token_prompt_is_visible_and_does_not_echo() -> None:
    wrapper_text = (ROOT / "deploy" / "support-recovery").read_text(encoding="utf-8")
    prompt_function = re.search(
        r"(?ms)^read_recovery_token\(\) \{\n.*?^\}\n", wrapper_text
    )
    assert prompt_function is not None

    shell = shutil.which("bash")
    assert shell is not None
    secret = "sentinel-pty-token"
    probe = f"""{prompt_function.group(0)}
recovery_token=''
read_recovery_token || exit 1
printf 'accepted_length=%s\\n' "${{#recovery_token}}"
unset recovery_token
"""
    pid, master_fd = pty.fork()
    if pid == 0:
        os.execv(shell, [shell, "-c", probe])

    output = b""
    status: int | None = None
    try:
        deadline = time.monotonic() + 5
        prompt = b"Current in-game API token: "
        accepted = f"accepted_length={len(secret)}".encode()
        while prompt not in output:
            readable, _, _ = select.select(
                [master_fd], [], [], max(0, deadline - time.monotonic())
            )
            assert readable, output.decode(errors="replace")
            output += os.read(master_fd, 4096)

        os.write(master_fd, secret.encode() + b"\n")
        while accepted not in output:
            readable, _, _ = select.select(
                [master_fd], [], [], max(0, deadline - time.monotonic())
            )
            assert readable, output.decode(errors="replace")
            try:
                output += os.read(master_fd, 4096)
            except OSError as error:
                assert error.errno == errno.EIO
                break
        _, status = os.waitpid(pid, 0)
    finally:
        os.close(master_fd)
        if status is None:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)

    decoded = output.decode(errors="replace")
    assert os.waitstatus_to_exitcode(status) == 0
    assert "Current in-game API token: " in decoded
    assert secret not in decoded
    assert f"accepted_length={len(secret)}" in decoded
