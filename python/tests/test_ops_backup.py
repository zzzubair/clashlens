"""Exercise the ops command boundary with a disposable container-manager substitute."""

import configparser
import datetime as dt
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from bot.__main__ import load_config
from clashlens import cli
from clashlens.worker import response_lane_count

OPS = Path(__file__).resolve().parents[2] / "ops"
# A full ops command makes over 100 calls to the Python Podman stand-in below, each starting
# Python, so it takes about 3 seconds locally and over 15 on slow CI runners.
OPS_TIMEOUT = 60
MODE_CONFIG = r"""
source "$1" help >/dev/null
MODE=$TEST_MODE
if [[ "$MODE" == fixture ]]; then load_fixture_config; else load_production_config; fi
"""

REGULAR_KEYS = ["normal-1", "normal-2", "normal-3", "normal-4", "extra-1", "extra-2"]
FAKE_SECRET_STORE = f"""#!{sys.executable}
import os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
# A key value never rides in an argument, and the group key never comes from a file.
if args[:2] != ["secret", "create"] or any("fixture-" in arg for arg in args):
    sys.exit(1)
target = Path(os.environ["SECRET_STORE"]) / args[-2]
if args[-1] == "-":
    target.write_bytes(sys.stdin.buffer.read())
elif args[-2] != "clashlens-league-group-api-key":
    shutil.copyfile(args[-1], target)
else:
    sys.exit(1)
"""


@pytest.fixture
def mode_config(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    spool = tmp_path / "spool"
    spool.mkdir(mode=0o700)
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    for name in (
        *(f"clashlens-{label}" for label in REGULAR_KEYS),
        "clashlens-interactive-1",
        "clashlens-hmac-current",
        "login",
        "google",
        "discord",
    ):
        secret = secrets / name
        secret.write_text("a" * 43 + "\n")
        secret.chmod(0o600)
    settings = {
        "POSTGRES_DB": "clashlens",
        "POSTGRES_USER": "clashlens",
        "POSTGRES_PASSWORD": "a" * 32,
        "CLASHLENS_COLLECTOR_DB_PASSWORD": "a" * 32,
        "CLASHLENS_WORKER_DB_PASSWORD": "a" * 32,
        "CLASHLENS_API_DB_PASSWORD": "a" * 32,
        "CLASHLENS_ARCHIVE_ENDPOINT": "storage.example",
        "CLASHLENS_ARCHIVE_SECURE": "true",
        "CLASHLENS_ARCHIVE_REGION": "test-region",
        "CLASHLENS_ARCHIVE_BUCKET": "evidence",
        "CLASHLENS_ARCHIVE_INSTANCE_ID": "test-instance",
        "CLASHLENS_ARCHIVE_MARKER_KEY": "archive-instance.json",
        "CLASHLENS_ARCHIVE_MARKER_HASH": "a" * 64,
        "CLASHLENS_ARCHIVE_MARKER_PAYLOAD_VERSION": "v1",
        "CLASHLENS_ARCHIVE_ACCESS_KEY": "test-access-key",
        "CLASHLENS_ARCHIVE_SECRET_KEY": "test-secret-key",
        "CLASHLENS_WORKER_ARCHIVE_ACCESS_KEY": "test-worker-access-key",
        "CLASHLENS_WORKER_ARCHIVE_SECRET_KEY": "test-worker-secret-key",
        "CLASHLENS_SPOOL_ROOT": str(spool),
        "CLASHLENS_OFFICIAL_API_ORIGIN": "https://api.example",
        "CLASHLENS_OFFICIAL_API_PROXY_URL": "http://proxy.example:3128",
        "CLASHLENS_API_KEY_HOST_DIR": str(secrets),
        "CLASHLENS_HMAC_SECRET_FILE": "/run/secrets/clashlens-hmac-current",
    }
    config = inputs / "app.env"
    config.write_text("".join(f"{key}={value}\n" for key, value in settings.items()))
    config.chmod(0o600)
    return dict(
        os.environ,
        OPS_ENV_FILE=str(config),
        XDG_STATE_HOME=str(tmp_path / "state"),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        PODMAN_BIN="forbidden-service-operation",
        SYSTEMCTL_BIN="forbidden-service-operation",
        LOGINCTL_BIN="forbidden-service-operation",
    )


@pytest.fixture
def runtime(tmp_path):
    state = tmp_path / "state" / "clashlens"
    state.mkdir(parents=True)
    image = "sha256:" + "a" * 64
    ops_digest = hashlib.sha256(OPS.read_bytes()).hexdigest().encode()
    source_fingerprint = hashlib.sha256(b"ops\0" + ops_digest + b"\n").hexdigest()
    manifest = state / "active-release.env"
    manifest.write_text(
        "RELEASE_MODE=production\n"
        f"SOURCE_FINGERPRINT={source_fingerprint}\n"
        + "".join(
            f"{name}_IMAGE={image}\n"
            for name in ("POSTGRES", "PYTHON", "COLLECTOR", "WEBSITE")
        )
    )
    manifest.chmod(0o600)
    manager = tmp_path / "manager"
    manager.write_text(
        f"#!{sys.executable}\n"
        + r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if os.environ.get("CALLS"):
    with open(os.environ["CALLS"], "a") as calls:
        calls.write(" ".join(args).replace("\n", " ") + "\n")
# Existing Podman resources and their managed labels, by kind: {"secret": {"name": "ops"}}.
resources = json.loads(os.environ.get("RESOURCES", "{}"))
if args[1:2] == ["ls"]:
    sys.exit(125) if os.environ.get("LISTING_FAILS") else print("\n".join(resources.get(args[0], {})))
elif args[1:2] == ["exists"] and args[0] in resources:
    sys.exit(0 if args[2] in resources[args[0]] else 1)
elif "--format" in args:
    fmt = args[args.index("--format") + 1]
    names = args[args.index("--format") + 2:]
    if "managed" in fmt and args[0] in resources:
        if any(name not in resources[args[0]] for name in names): sys.exit(125)
        print("\n".join(resources[args[0]][name] for name in names))
    elif "managed" in fmt: print("ops")
    elif "Image" in fmt and "Running" in fmt: print("sha256:" + "a" * 64, "true", "test-pod")
    elif "Rootless" in fmt or "Running" in fmt: print("true")
    elif "Image" in fmt: print("sha256:" + "a" * 64)
    elif "Pod" in fmt or "Id" in fmt: print("test-pod")
elif "backup-list" in args:
    Path(os.environ["REMOTE_ACTIVITY"]).touch()
    print(os.environ["BACKUPS"])
elif "backup-push" in args:
    Path(os.environ["REMOTE_ACTIVITY"]).touch()
    sys.exit(int(os.environ.get("UPLOAD_EXIT", "0")))
elif "delete" in args:
    Path(os.environ["REMOTE_ACTIVITY"]).touch()
    if "--confirm" in args:
        boundary = args[args.index("before") + 1]
        rows = json.loads(os.environ["BACKUPS"])
        if boundary == "FIND_FULL":
            # A delta backup is named after the backup it builds on.
            boundary = args[args.index("FIND_FULL") + 1]
            while "_D_" in boundary:
                base = "base_" + boundary.split("_D_")[1]
                boundary = next(
                    r["backup_name"] for r in rows
                    if r["backup_name"].split("_D_")[0] == base
                )
        start = next(r["start_time"] for r in rows if r["backup_name"] == boundary)
        Path(os.environ["REMAINING"]).write_text(json.dumps([
            r["backup_name"] for r in rows if r["start_time"] >= start
        ]))
elif "SELECT pg_current_wal_lsn()" in args:
    print(os.environ.get("CURRENT_LSN", ""))
elif args[:2] == ["--user", "is-active"]:
    print("active")
"""
    )
    manager.chmod(0o700)
    git = tmp_path / "git"
    git.write_text(
        f"#!{sys.executable}\nimport sys\nsys.stdout.buffer.write(b'ops\\0')\n"
    )
    git.chmod(0o700)
    env = dict(
        os.environ,
        PODMAN_BIN=str(manager),
        SYSTEMCTL_BIN=str(manager),
        XDG_STATE_HOME=str(tmp_path / "state"),
        XDG_CONFIG_HOME=str(tmp_path / "config"),
        REMAINING=str(tmp_path / "remaining"),
        REMOTE_ACTIVITY=str(tmp_path / "remote-activity"),
        PATH=f"{tmp_path}:{os.environ['PATH']}",
    )
    return env, Path(env["REMAINING"])


def backup_row(number, days, *, duration_hours=0, delta_of=None, start_lsn=0):
    start = dt.datetime.now(dt.UTC) - dt.timedelta(days=days)
    return {
        "backup_name": f"base_{number:024X}"
        + (f"_D_{delta_of:024X}" if delta_of is not None else ""),
        "start_time": start.isoformat(),
        "finish_time": (start + dt.timedelta(hours=duration_hours)).isoformat(),
        "start_lsn": start_lsn,
    }


def run_ops(runtime, rows, *args, upload_exit=0, current_lsn="", **extra_env):
    env, _ = runtime
    return subprocess.run(
        ["bash", str(OPS), *args],
        env=dict(
            env,
            BACKUPS=json.dumps(rows),
            UPLOAD_EXIT=str(upload_exit),
            CURRENT_LSN=current_lsn,
            **extra_env,
        ),
        capture_output=True,
        text=True,
        timeout=OPS_TIMEOUT,
        check=False,
    )


@pytest.mark.parametrize(
    "proxy_ip", [None, "", "10.89.14.2", "127.0.0.1", "::1", "::ffff:127.0.0.1"]
)
@pytest.mark.parametrize(
    ("mode", "login_enabled"),
    [("production", False), ("production", True), ("fixture", True)],
)
def test_website_environment_trusts_pod_unless_empty_or_explicit(
    tmp_path, mode_config, proxy_ip, mode, login_enabled
):
    environment_file = tmp_path / "state" / "clashlens" / "env" / "website.env"
    environment_file.parent.mkdir(parents=True)
    environment_file.write_text("CLASHLENS_TRUSTED_PROXY_IP=192.0.2.1\n")
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        if proxy_ip is not None:
            config.write(f"CLASHLENS_TRUSTED_PROXY_IP={proxy_ip}\n")
        if login_enabled:
            config.write(
                "CLASHLENS_PUBLIC_ORIGIN=https://clashlens.example\n"
                "CLASHLENS_LOGIN_SECRET_FILE=/run/secrets/login\n"
                "CLASHLENS_GOOGLE_CLIENT_ID=test-google-client\n"
                "CLASHLENS_GOOGLE_CLIENT_SECRET_FILE=/run/secrets/google\n"
                "CLASHLENS_DISCORD_CLIENT_ID=12345678901234567\n"
                "CLASHLENS_DISCORD_CLIENT_SECRET_FILE=/run/secrets/discord\n"
                "CLASHLENS_DAY_IMAGE_ENABLED=true\n"
            )
    result = subprocess.run(
        [
            "bash",
            "-c",
            MODE_CONFIG + "write_environment\n",
            "environment-generation-test",
            str(OPS),
        ],
        env=dict(
            mode_config,
            TEST_MODE=mode,
        ),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    environment = dict(
        line.split("=", 1) for line in environment_file.read_text().splitlines()
    )
    expected_proxy = "10.89.14.2" if proxy_ip is None else proxy_ip
    if mode == "production" and expected_proxy:
        assert environment["CLASHLENS_TRUSTED_PROXY_IP"] == expected_proxy
    else:
        assert "CLASHLENS_TRUSTED_PROXY_IP" not in environment
    assert environment["NODE_ENV"] == ("test" if mode == "fixture" else "production")
    assert environment["CLASHLENS_LOGIN_ENABLED"] == str(login_enabled).lower()
    assert environment["CLASHLENS_DAY_IMAGE_ENABLED"] == (
        "true" if mode == "production" and login_enabled else "false"
    )
    assert environment["CLASHLENS_PYTHON_API_URL"] == "http://127.0.0.1:8000"
    assert environment_file.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("mode", ["production", "fixture"])
@pytest.mark.parametrize(("rate", "group_rate"), [(1, None), (25, "0"), (29, "5")])
def test_regular_and_group_keys_and_rates_reach_the_collector(tmp_path, mode_config, mode, rate, group_rate):
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write(f"CLASHLENS_REQUESTS_PER_SECOND_PER_KEY={rate}\n")
        config.write(f"CLASHLENS_LEAGUE_GROUPS_PER_SECOND={group_rate}\n" if group_rate else "")
    secrets = Path(mode_config["OPS_ENV_FILE"]).parent.parent / "secrets"
    for label in [*REGULAR_KEYS, "interactive-1", *(["normal-6"] if group_rate == "5" else [])]:
        (secrets / f"clashlens-{label}").write_text(f"fixture-{label}\n")
        (secrets / f"clashlens-{label}").chmod(0o600)
    store = tmp_path / "podman-secrets"
    store.mkdir()
    podman = tmp_path / "podman"
    podman.write_text(FAKE_SECRET_STORE)
    podman.chmod(0o700)
    result = subprocess.run(
        [
            "bash",
            "-c",
            MODE_CONFIG + "prepare_secrets\nwrite_environment\n"
            + "RELEASE=([POSTGRES_IMAGE]=p [COLLECTOR_IMAGE]=c [PYTHON_IMAGE]=p [WEBSITE_IMAGE]=w)\nrender_units\n",
            "key-loading-test",
            str(OPS),
        ],
        env=dict(
            mode_config, TEST_MODE=mode, PODMAN_BIN=str(podman), SECRET_STORE=str(store)
        ),
        capture_output=True,
        text=True,
        timeout=OPS_TIMEOUT,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "fixture-" not in result.stdout + result.stderr
    regular = dict(
        entry.split("=", 1)
        for entry in (store / "clashlens-normal-api-keys").read_text().split(",")
    )
    assert list(regular) == REGULAR_KEYS
    interactive = (store / "clashlens-interactive-api-keys").read_text()
    if mode == "production":
        assert regular == {label: f"fixture-{label}" for label in REGULAR_KEYS}
        assert interactive == "interactive-1=fixture-interactive-1"
    collector_env = tmp_path / "state" / "clashlens" / "env" / "collector.env"
    assert (
        f"CLASHLENS_REQUESTS_PER_SECOND_PER_KEY={rate if mode == 'production' else 25}"
        in collector_env.read_text().splitlines()
    )
    on = mode == "production" and group_rate == "5"
    group = store / "clashlens-league-group-api-key"
    assert (group.read_text() if group.exists() else None) == ("normal-6=fixture-normal-6" if on else None)
    assert f"CLASHLENS_LEAGUE_GROUPS_PER_SECOND={5 if on else 0}" in collector_env.read_text().splitlines()
    unit = (tmp_path / "config" / "containers" / "systemd" / "clashlens-collector.container").read_text()
    line = "Secret=clashlens-league-group-api-key,type=env,target=CLASHLENS_LEAGUE_GROUP_API_KEY"
    assert (line in unit.splitlines()) is on


@pytest.mark.parametrize(
    ("setting", "message"),
    [
        ("CLASHLENS_REGULAR_API_KEY_NAMES=normal-1,normal-2,normal-3", "4 to 9"),
        (
            "CLASHLENS_REGULAR_API_KEY_NAMES="
            + ",".join([*REGULAR_KEYS, "normal-5", "normal-6", "extra-3", "extra-4"]),
            "4 to 9",
        ),
        (
            "CLASHLENS_REGULAR_API_KEY_NAMES=normal-1,normal-2,normal-3,interactive-1",
            "4 to 9",
        ),
        (
            "CLASHLENS_REGULAR_API_KEY_NAMES=normal-1,normal-2,normal-3,normal-1",
            "twice",
        ),
        (
            "CLASHLENS_REGULAR_API_KEY_NAMES=normal-1,normal-2,normal-3,extra-3",
            "extra-3",
        ),
        ("CLASHLENS_REQUESTS_PER_SECOND_PER_KEY=30", "1 to 29"),
        ("CLASHLENS_REQUESTS_PER_SECOND_PER_KEY=0", "1 to 29"),
        ("CLASHLENS_LEAGUE_GROUPS_PER_SECOND=5", "clashlens-normal-6"),
        ("CLASHLENS_LEAGUE_GROUPS_PER_SECOND=11", "0 to 10"),
        ("CLASHLENS_LEAGUE_GROUPS_PER_SECOND=2.5", "0 to 10"),
        ("CLASHLENS_LEAGUE_GROUPS_PER_SECOND=5/s", "0 to 10"),
        ("CLASHLENS_REGULAR_API_KEY_NAMES=" + ",".join([*REGULAR_KEYS, "normal-5", "extra-3", "extra-4"]) + "\nCLASHLENS_LEAGUE_GROUPS_PER_SECOND=5", "within 10 keys"),
        ("CLASHLENS_REGULAR_API_KEY_NAMES=normal-1,normal-2,normal-3,normal-6\nCLASHLENS_LEAGUE_GROUPS_PER_SECOND=5", "normal-6 is a regular key"),
    ],
)
def test_production_refuses_unsafe_key_settings(mode_config, setting, message):
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write(setting + "\n")
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG, "key-setting-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0
    assert message in result.stderr


def test_production_accepts_nine_regular_keys(mode_config):
    names = [*REGULAR_KEYS, "normal-5", "normal-6", "extra-3"]
    secrets = Path(mode_config["OPS_ENV_FILE"]).parent.parent / "secrets"
    for label in names[len(REGULAR_KEYS):]:
        (secrets / f"clashlens-{label}").write_text("a" * 43 + "\n")
        (secrets / f"clashlens-{label}").chmod(0o600)
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write("CLASHLENS_REGULAR_API_KEY_NAMES=" + ",".join(names) + "\n")
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG + 'echo "$REGULAR_KEY_NAMES"', "nine-keys-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == ",".join(names)


@pytest.mark.parametrize(("memory", "accepted"), [("3g", False), ("4096m", True)])
def test_production_refuses_memory_below_the_database_cache(
    mode_config, memory, accepted
):
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write(f"CLASHLENS_POSTGRES_MEMORY={memory}\n")
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG + "validate_runtime_values\n", "memory-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is accepted, result.stderr
    assert ("database cache" in result.stderr) is not accepted


def render_units(tmp_path, mode_config, mode):
    result = subprocess.run(
        [
            "bash",
            "-c",
            MODE_CONFIG
            + r"""
RELEASE=([POSTGRES_IMAGE]=postgres [COLLECTOR_IMAGE]=collector [PYTHON_IMAGE]=python [WEBSITE_IMAGE]=website)
render_units
""",
            "unit-rendering-test",
            str(OPS),
        ],
        env=dict(mode_config, TEST_MODE=mode),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    return tmp_path / "config"


@pytest.mark.parametrize("mode", ["production", "fixture"])
def test_pod_address_and_stop_limits_are_rendered(tmp_path, mode_config, mode):
    units = render_units(tmp_path, mode_config, mode) / "containers" / "systemd"
    network = configparser.ConfigParser(interpolation=None, strict=False)
    pod = configparser.ConfigParser(interpolation=None, strict=False)
    postgres = configparser.ConfigParser(interpolation=None, strict=False)
    network.optionxform = pod.optionxform = postgres.optionxform = str
    network.read(units / "clashlens.network")
    pod.read(units / "clashlens.pod")
    postgres.read(units / "clashlens-postgres.container")
    assert pod["Pod"]["Network"] == "clashlens.network"
    # Stopping the pod applies its limit to every container, overriding theirs.
    postgres_stop = int(postgres["Container"]["StopTimeout"])
    pod_stop = int(pod["Pod"]["StopTimeout"])
    assert pod_stop >= postgres_stop == 85
    assert int(pod["Service"]["TimeoutStopSec"]) > pod_stop
    # The database's own page cache must leave room inside its memory cap.
    mib = {"MB": 1, "GB": 1024, "m": 1, "g": 1024}
    buffers = next(
        arg.split("=")[1]
        for arg in postgres["Container"]["Exec"].split()
        if arg.startswith("shared_buffers=")
    )
    memory = postgres["Container"]["Memory"]
    assert int(buffers[:-2]) * mib[buffers[-2:]] * 2 <= int(memory[:-1]) * mib[memory[-1]]
    # Podman reads these with Go's duration parser, which rejects systemd's "min".
    assert postgres.has_option("Container", "HealthStartupInterval")
    go_duration = re.compile(r"(\d+(ns|us|ms|s|m|h))+")
    for path in units.glob("*.container"):
        unit = configparser.ConfigParser(interpolation=None, strict=False)
        unit.optionxform = str
        unit.read(path)
        for key in (
            "HealthInterval",
            "HealthTimeout",
            "HealthStartPeriod",
            "HealthStartupInterval",
            "HealthStartupTimeout",
        ):
            value = unit.get("Container", key, fallback=None)
            assert value is None or go_duration.fullmatch(value), (path.name, key, value)
    if mode == "fixture":
        assert not network.has_option("Network", "Subnet")
        assert not pod.has_option("Pod", "IP")
        return
    subnet = ipaddress.ip_network(network["Network"]["Subnet"])
    address = ipaddress.ip_address(pod["Pod"]["IP"])
    assert subnet == ipaddress.ip_network("10.89.14.0/24")
    assert address == ipaddress.ip_address("10.89.14.2")
    assert address in subnet
    assert network["Network"]["NetworkName"] == "clashlens-private"


@pytest.mark.parametrize(("response_lanes", "expected"), [(None, 5), ("6", 6)])
def test_worker_response_threads_are_the_workers_share_unless_set(
    tmp_path, mode_config, response_lanes, expected
):
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write("CLASHLENS_WORKER_CONCURRENCY=8\n")
        if response_lanes is not None:
            config.write(f"CLASHLENS_WORKER_RESPONSE_LANES={response_lanes}\n")
    units = render_units(tmp_path, mode_config, "production") / "containers" / "systemd"
    worker = configparser.ConfigParser(interpolation=None, strict=False)
    worker.optionxform = str
    worker.read(units / "clashlens-worker.container")
    arguments = cli.build_parser().parse_args(shlex.split(worker["Container"]["Exec"]))
    # Eight threads leave five for responses unless app.env says otherwise.
    assert response_lane_count(arguments.concurrency, arguments.response_lanes) == expected


@pytest.mark.parametrize("mode", ["production", "fixture"])
def test_restarting_one_service_restarts_only_that_service(tmp_path, mode_config, mode):
    config = render_units(tmp_path, mode_config, mode)
    units = {}
    for path in [
        *(config / "containers" / "systemd").iterdir(),
        *(config / "systemd" / "user").iterdir(),
    ]:
        name = {".container": f"{path.stem}.service", ".pod": "clashlens-pod.service"}
        # A dependency key can repeat, so collect every line rather than the last.
        dependencies = units.setdefault(name.get(path.suffix, path.name), {})
        for line in path.read_text().splitlines():
            key, _, value = line.partition("=")
            dependencies.setdefault(key, set()).update(value.split())
    # systemd restarts every unit that Requires, BindsTo or is PartOf the restarted one.
    restarted_with = {name: set() for name in units}
    for name, dependencies in units.items():
        for key in ("Requires", "BindsTo", "PartOf"):
            for target in dependencies.get(key, ()):
                restarted_with.setdefault(target, set()).add(name)

    def restart(name):
        reached, pending = set(), [name]
        while pending:
            unit = pending.pop()
            if unit not in reached:
                reached.add(unit)
                pending.extend(restarted_with[unit])
        return reached

    services = ["worker", "api", "website", "collector"]
    if mode == "fixture":
        services += ["archive", "clash-api", "login"]
    for service in services:
        unit = f"clashlens-{service}.service"
        assert restart(unit) == {unit}
    # Services that use the database still restart with it.
    assert restart("clashlens-postgres.service") == {
        f"clashlens-{service}.service"
        for service in ("postgres", "worker", "api", "collector")
    }
    # The target still starts and stops the whole stack.
    started = units["clashlens.target"]["Wants"]
    stopped = restart("clashlens.target")
    for service in ["pod", "postgres", *services]:
        assert f"clashlens-{service}.service" in started & stopped


@pytest.mark.parametrize(
    ("subnets", "accepted"),
    [("10.89.14.0/24 ", True), ("10.89.15.0/24 ", False), ("", False)],
)
def test_existing_network_with_another_subnet_is_refused(
    tmp_path, mode_config, subnets, accepted
):
    podman = tmp_path / "podman"
    podman.write_text(
        '#!/usr/bin/env bash\n[[ "$2" == exists ]] || printf "%s\\n" "$TEST_SUBNETS"\n'
    )
    podman.chmod(0o700)
    result = subprocess.run(
        [
            "bash",
            "-c",
            MODE_CONFIG + "guard_network_subnet\n",
            "network-guard-test",
            str(OPS),
        ],
        env=dict(
            mode_config, PODMAN_BIN=str(podman), TEST_SUBNETS=subnets, TEST_MODE="production"
        ),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is accepted, result.stderr
    if not accepted:
        assert "podman network rm clashlens-private" in result.stderr


@pytest.mark.parametrize("mode", ["production", "fixture"])
@pytest.mark.parametrize(
    ("hba_file", "accepted"),
    [
        ("/etc/clashlens/pg_hba.conf", True),
        ("/var/lib/postgresql/data/pgdata/pg_hba.conf", False),
        ("", False),
    ],
)
def test_startup_refuses_database_without_password_rules(
    tmp_path, mode_config, mode, hba_file, accepted
):
    podman = tmp_path / "podman"
    podman.write_text(
        '#!/usr/bin/env bash\n[[ " $* " == *" psql "* ]] && printf "%s\\n" "$TEST_HBA_FILE"\nexit 0\n'
    )
    podman.chmod(0o700)
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG + "wait_postgres\n", "hba-guard-test", str(OPS)],
        env=dict(mode_config, PODMAN_BIN=str(podman), TEST_HBA_FILE=hba_file, TEST_MODE=mode),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is accepted, result.stderr
    if not accepted:
        assert "not using deploy/postgres/pg_hba.conf" in result.stderr


@pytest.mark.parametrize("mode", ["production", "fixture"])
@pytest.mark.parametrize(
    ("proxy_ip", "accepted"),
    [
        (None, True),
        ("", True),
        ("10.89.14.2", True),
        ("127.0.0.1", True),
        ("::1", True),
        ("::ffff:127.0.0.1", True),
        ("192.0.2.1", True),
        ("10.88.14.5", True),
        ("10.90.14.5", True),
        ("10.89.14.5", False),
        ("10.89.14.7", False),
        ("10.89.14.8", False),
        ("10.89.0.1", False),
        ("10.89.255.254", False),
        ("::ffff:10.89.14.8", False),
        ("::ffff:a59:e08", False),
        ("0:0:0:0:0:ffff:0a59:0e08", False),
        ("::ffff:10.89.14.2", True),
        ("::ffff:a59:e02", True),
        ("0:0:0:0:0:ffff:0a59:0e02", True),
    ],
)
def test_up_refuses_stale_proxy_before_changing_services(
    tmp_path, mode_config, mode, proxy_ip, accepted
):
    if proxy_ip is not None:
        with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
            config.write(f"CLASHLENS_TRUSTED_PROXY_IP={proxy_ip}\n")
    result = subprocess.run(
        [
            "bash",
            "-c",
            r"""
source "$1" help >/dev/null
MODE=$TEST_MODE
require_host() { :; }
load_release() { :; }
cleanup_stale_admin_state() { printf 'startup guards accepted\n'; exit 0; }
up_stack
""",
            "startup-guard-test",
            str(OPS),
        ],
        env=dict(mode_config, TEST_MODE=mode),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    accepted = accepted or mode == "fixture"
    assert (result.returncode == 0) is accepted, result.stderr
    if accepted:
        assert result.stdout == "startup guards accepted\n"
    else:
        assert result.stdout == ""
        assert "set CLASHLENS_TRUSTED_PROXY_IP=10.89.14.2" in result.stderr
        assert "or remove the line" in result.stderr
    assert not (tmp_path / "state" / "clashlens" / "mode").exists()
    assert not (tmp_path / "state" / "clashlens" / "env").exists()


def test_extra_manual_backups_do_not_shorten_recovery_window(runtime):
    rows = [backup_row(i, days) for i, days in enumerate((21, 8, 7.5, 6.9, 4, 1, 0.1), 1)]
    result = run_ops(runtime, rows, "backup-prune", "--apply")
    assert result.returncode == 0, result.stderr
    assert json.loads(runtime[1].read_text()) == [r["backup_name"] for r in rows[2:]]


def test_retention_keeps_the_full_backup_a_kept_delta_builds_on(runtime):
    rows = [
        backup_row(1, 21),
        backup_row(2, 20, delta_of=1),
        backup_row(3, 14),
        backup_row(4, 9, delta_of=3),
        backup_row(5, 8, delta_of=4),
        backup_row(6, 4, delta_of=5),
        backup_row(7, 1),
    ]
    result = run_ops(runtime, rows, "backup-prune", "--apply")
    assert result.returncode == 0, result.stderr
    assert json.loads(runtime[1].read_text()) == [r["backup_name"] for r in rows[2:]]


def test_retention_refuses_unexpected_backup_names(runtime):
    rows = [backup_row(1, 21), backup_row(2, 14)]
    rows[0]["backup_name"] += "_X"
    result = run_ops(runtime, rows, "backup-prune", "--apply")
    assert result.returncode != 0
    assert "unexpected backup names" in result.stderr
    assert not runtime[1].exists()


def test_status_reports_change_log_a_restore_replays(runtime):
    rows = [
        backup_row(1, 6, start_lsn=1_000_000_000),
        backup_row(2, 0.5, start_lsn=3_000_000_000),
    ]
    # 0x1/0x2A05F200 is 4,294,967,296 + 705,032,704 = 5,000,000,000.
    result = run_ops(runtime, rows, "backup-status", current_lsn="1/2A05F200")
    assert result.returncode == 0, result.stderr
    assert "A restore to now replays 2.0 GB of change log" in result.stdout
    assert "replays" not in run_ops(runtime, rows, "backup-status").stdout


@pytest.mark.parametrize(("oldest", "warming"), [(6.9, True), (7.1, False)])
def test_status_reports_whether_seven_days_are_kept(runtime, oldest, warming):
    result = run_ops(runtime, [backup_row(1, oldest), backup_row(2, 0.5)], "backup-status")
    assert result.returncode == 0, result.stderr
    assert ("Seven-day window is still warming up" in result.stdout) is warming


def test_backups_pack_with_zstd_and_take_one_delta_per_full(tmp_path):
    credentials = tmp_path / "r2"
    credentials.write_text(f"AWS_ACCESS_KEY_ID={'a' * 32}\nAWS_SECRET_ACCESS_KEY={'b' * 64}\n")
    credentials.chmod(0o600)
    script = 'source "$1" help >/dev/null; CONFIG[CLASHLENS_BACKUP_CREDENTIAL_FILE]=$2; backup_config_json'
    result = subprocess.run(
        ["bash", "-c", script, "walg-config-test", str(OPS), str(credentials)],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads(result.stdout)
    assert (config["WALG_COMPRESSION_METHOD"], config["WALG_DELTA_MAX_STEPS"]) == ("zstd", "1")


# WAL-G alone alternates full and delta, so one failed or manual backup would move the full to noon.
@pytest.mark.parametrize(("hour", "full"), [("00", True), ("08", True), ("12", False), ("23", False)])
def test_backups_before_noon_are_always_full(runtime, tmp_path, hour, full):
    clock = tmp_path / "date"
    clock.write_text(f'#!/usr/bin/env bash\n[[ "$*" == "-u +%H" ]] && echo {hour} || PATH=/usr/bin:/bin exec date "$@"\n')
    clock.chmod(0o700)
    calls = tmp_path / "calls"
    result = run_ops(runtime, [backup_row(1, 0.5)], "backup", CALLS=str(calls))
    assert result.returncode == 0, result.stderr
    push = next(line for line in calls.read_text().splitlines() if "backup-push" in line)
    assert ("--full" in push.split()) is full


def test_status_counts_deltas_and_names_the_full_backup_a_restore_needs(runtime):
    rows = [backup_row(1, 1), backup_row(2, 0.5, delta_of=1)]
    result = run_ops(runtime, rows, "backup-status")
    assert result.returncode == 0, result.stderr
    assert "Remote backups: 1 full, 1 delta" in result.stdout
    assert f"Newest restore point is a delta: restoring it fetches full backup base_{1:024X} too" in result.stdout
    assert "is a delta" not in run_ops(runtime, rows[:1], "backup-status").stdout


def test_status_fails_when_a_delta_has_lost_its_full_backup(runtime):
    result = run_ops(runtime, [backup_row(1, 1), backup_row(3, 0.5, delta_of=2)], "backup-status")
    assert result.returncode != 0
    assert f"its full backup base_{2:024X} is missing" in result.stderr


def test_retention_preview_does_not_delete(runtime):
    result = run_ops(runtime, [backup_row(1, 20), backup_row(2, 10)], "backup-prune")
    assert result.returncode == 0, result.stderr
    assert not runtime[1].exists()


def test_backup_too_new_or_not_finished_before_boundary_is_kept(runtime):
    rows = [backup_row(1, 8, duration_hours=48), backup_row(2, 1)]
    result = run_ops(runtime, rows, "backup-prune", "--apply")
    assert result.returncode == 0, result.stderr
    assert not runtime[1].exists()


@pytest.mark.parametrize("rows", [[], [backup_row(1, 6.9)]])
def test_initial_window_never_deletes(runtime, rows):
    result = run_ops(runtime, rows, "backup-prune", "--apply")
    assert result.returncode == 0, result.stderr
    assert not runtime[1].exists()


def test_failed_upload_does_not_prune(runtime):
    result = run_ops(
        runtime, [backup_row(1, 21), backup_row(2, 14)], "backup", upload_exit=1
    )
    assert result.returncode != 0
    assert not runtime[1].exists()


def test_invalid_catalogue_refuses_deletion(runtime):
    rows = [backup_row(1, 21), backup_row(2, 14)]
    rows[1]["finish_time"] = "0001-01-01T00:00:00Z"
    result = run_ops(runtime, rows, "backup-prune", "--apply")
    assert result.returncode != 0
    assert not runtime[1].exists()


@pytest.mark.parametrize("rows", [[], [backup_row(1, 1.1)]])
def test_status_reports_missing_or_stale_remote_backup(runtime, rows):
    result = run_ops(runtime, rows, "backup-status")
    assert result.returncode != 0


# What a production host holds: the running stack, every ops secret, and resources ops does not own.
PRODUCTION_RESOURCES = {
    "container": {
        **{f"clashlens-{name}": "ops" for name in ("postgres", "collector", "python-api", "python-worker", "website", "discord-bot")},
        "unrelated-app": "",
    },
    "pod": {"clashlens-pod": "ops", "unrelated-pod": ""},
    "network": {"clashlens-private": "ops", "podman": ""},
    "volume": {"clashlens-postgres-data": "ops", "unrelated-data": ""},
    "secret": {
        **{f"clashlens-{name}": "ops" for name in (
            "postgres-password", "collector-database-url", "worker-database-url", "api-database-url",
            "collector-archive-access-key", "collector-archive-secret-key", "worker-archive-access-key",
            "worker-archive-secret-key", "normal-api-keys", "interactive-api-keys", "interactive-1",
            "hmac-current", "hmac-previous", "login-secret", "google-client-secret", "discord-client-secret",
            "walg-config", "archive-operator-database-url", "archive-operator-access-key",
            "archive-operator-secret-key", "history-operator-database-url", "discord-bot-token",
            "discord-bot-database-url", "league-group-api-key",
        )},
        "unrelated-secret": "",
    },
}


def test_status_checks_every_resource_in_a_few_podman_calls(runtime, tmp_path):
    calls = tmp_path / "calls"
    result = run_ops(
        runtime, [backup_row(1, 0.5)], "backup-status",
        CALLS=str(calls), RESOURCES=json.dumps(PRODUCTION_RESOURCES),
    )
    assert result.returncode == 0, result.stderr
    podman = [call for call in calls.read_text().splitlines() if not call.startswith("--user ")]
    # Two calls per guarded name took 95 calls, 25 s on the server; a few per kind is enough.
    assert len(podman) < 30, podman


@pytest.mark.parametrize("listing_fails", [False, True])
@pytest.mark.parametrize(
    ("kind", "name"),
    [("secret", "clashlens-hmac-current"), ("container", "clashlens-ops-fixture-login"), ("volume", "clashlens-postgres-data")],
)
def test_status_refuses_an_unmanaged_resource_by_name(runtime, kind, name, listing_fails):
    resources = json.loads(json.dumps(PRODUCTION_RESOURCES))
    resources[kind][name] = "someone-else"
    result = run_ops(
        runtime, [backup_row(1, 0.5)], "backup-status",
        RESOURCES=json.dumps(resources), **({"LISTING_FAILS": "1"} if listing_fails else {}),
    )
    assert result.returncode != 0
    assert f"refusing to replace unmanaged Podman {kind} {name}" in result.stderr
    assert not Path(runtime[0]["REMOTE_ACTIVITY"]).exists()


def test_scheduled_backup_waits_for_operation_lock(runtime):
    env, _ = runtime
    lock_path = Path(env["XDG_STATE_HOME"]) / "clashlens" / "ops.lock"
    with lock_path.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        process = subprocess.Popen(
            ["bash", str(OPS), "backup", "--wait-for-lock"],
            env=dict(env, BACKUPS=json.dumps([backup_row(1, 1)]), UPLOAD_EXIT="0"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(0.2)
            assert process.poll() is None
            fcntl.flock(lock, fcntl.LOCK_UN)
            stdout, stderr = process.communicate(timeout=OPS_TIMEOUT)
        except BaseException:
            process.kill()
            process.communicate()
            raise
    assert process.returncode == 0, stderr
    assert "Base backup uploaded" in stdout


def test_changed_checkout_is_rejected_before_remote_activity(runtime, tmp_path):
    env, _ = runtime
    checkout = tmp_path / "changed-checkout"
    checkout.mkdir()
    copied_ops = checkout / "ops"
    shutil.copy2(OPS, copied_ops)
    shutil.copy2(OPS.with_name("ops-keep-running.sh"), checkout)
    copied_ops.write_bytes(copied_ops.read_bytes() + b"\n")

    result = subprocess.run(
        ["bash", str(copied_ops), "backup-status"],
        env=dict(env, BACKUPS=json.dumps([backup_row(1, 1)])),
        capture_output=True,
        text=True,
        timeout=OPS_TIMEOUT,
        check=False,
    )

    assert result.returncode != 0
    assert "release inputs changed after deployment" in result.stderr
    assert not Path(env["REMOTE_ACTIVITY"]).exists()


def test_backup_accepts_unchanged_release_across_locales(runtime, tmp_path):
    locales = subprocess.check_output(["locale", "-a"], text=True).splitlines()
    english = next((name for name in locales if name.lower() == "en_us.utf8"), None)
    if english is None:
        pytest.skip("cross-locale regression requires the en_US.utf8 host locale")

    env, _ = runtime
    env = dict(env, PATH=os.environ["PATH"], BACKUPS=json.dumps([backup_row(1, 1)]))
    checkout = tmp_path / "locale-checkout"
    checkout.mkdir()
    shutil.copy2(OPS, checkout / "ops")
    shutil.copy2(OPS.with_name("ops-keep-running.sh"), checkout)
    (checkout / "website").mkdir()
    for name in ("A", "a", "a-b"):
        (checkout / "website" / name).write_text(name)
    subprocess.run(["git", "init", "-q", str(checkout)], check=True, env=env)

    # The persisted release contract hashes relative paths and their file bytes
    # in byte order, independently of the service manager's language settings.
    paths = ["ops", "ops-keep-running.sh", "website/A", "website/a", "website/a-b"]
    records = b"".join(
        path.encode()
        + b"\0"
        + hashlib.sha256((checkout / path).read_bytes()).hexdigest().encode()
        + b"\n"
        for path in paths
    )
    manifest = Path(env["XDG_STATE_HOME"]) / "clashlens" / "active-release.env"
    lines = manifest.read_text().splitlines()
    manifest.write_text(
        "\n".join(
            f"SOURCE_FINGERPRINT={hashlib.sha256(records).hexdigest()}"
            if line.startswith("SOURCE_FINGERPRINT=")
            else line
            for line in lines
        )
        + "\n"
    )

    for language in ("C", english):
        activity = Path(env["REMOTE_ACTIVITY"])
        activity.unlink(missing_ok=True)
        result = subprocess.run(
            ["bash", str(checkout / "ops"), "backup", "--wait-for-lock"],
            env=dict(env, LC_ALL=language),
            capture_output=True,
            text=True,
            timeout=OPS_TIMEOUT,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert "Base backup uploaded" in result.stdout
        assert activity.exists()

    (checkout / "website" / "A").write_text("changed after deployment")
    activity.unlink()
    result = subprocess.run(
        ["bash", str(checkout / "ops"), "backup", "--wait-for-lock"],
        env=dict(env, LC_ALL=english),
        capture_output=True,
        text=True,
        timeout=OPS_TIMEOUT,
        check=False,
    )
    assert result.returncode != 0
    assert "release inputs changed after deployment" in result.stderr
    assert not activity.exists()


def _raw_cleanup_config(mode_config, tmp_path, setting):
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write(f"CLASHLENS_ARCHIVE_RETENTION={setting}\n")
        config.write("CLASHLENS_ARCHIVE_RETENTION_DB_PASSWORD=" + "r" * 32 + "\n")
    for name in ("access", "secret"):
        key = tmp_path / "secrets" / f"clashlens-archive-operator-{name}-key"
        key.write_text("operator-key\n")
        key.chmod(0o600)


def test_raw_cleanup_database_secret_uses_its_own_role(tmp_path, mode_config):
    _raw_cleanup_config(mode_config, tmp_path, "apply")
    store = tmp_path / "podman-secrets"
    store.mkdir()
    podman = tmp_path / "podman"
    podman.write_text(FAKE_SECRET_STORE)
    podman.chmod(0o700)
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG + "prepare_secrets\n", "cleanup-secret-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production", PODMAN_BIN=str(podman), SECRET_STORE=str(store)),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert (store / "clashlens-archive-operator-database-url").read_text() == (
        "postgresql://clashlens_archive_retention:" + "r" * 32
        + "@127.0.0.1:5432/clashlens?sslmode=disable"
    )
    assert not (store / "clashlens-init-database-url").exists()

    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write("CLASHLENS_ARCHIVE_RETENTION_DB_PASSWORD=short\n")
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG, "cleanup-secret-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0
    assert "CLASHLENS_ARCHIVE_RETENTION_DB_PASSWORD must be 32-128" in result.stderr


def _systemd_unit(path):
    """systemd semantics: comments ignored, repeated keys and words accumulate."""
    sections, section = {}, None
    for line in path.read_text().splitlines():
        line = line.strip()
        if line.startswith("["):
            section = sections.setdefault(line.strip("[]"), {})
        elif line and line[0] not in "#;":
            key, value = line.split("=", 1)
            section.setdefault(key.strip(), []).extend(value.split())
    return sections


@pytest.mark.parametrize("setting", ["off", "preview", "apply"])
def test_raw_cleanup_timer_is_installed_only_when_deletion_is_on(tmp_path, mode_config, setting):
    units = tmp_path / "config" / "systemd" / "user"
    units.mkdir(parents=True, exist_ok=True)
    # A unit left by an earlier apply setting is removed when deletion is off.
    for name in ("service", "timer"):
        (units / f"clashlens-archive-retention.{name}").write_text("# Managed by Clash Lens ./ops.\n")
    _raw_cleanup_config(mode_config, tmp_path, setting)
    result = subprocess.run(
        [
            "bash",
            "-c",
            MODE_CONFIG
            + "RELEASE=([POSTGRES_IMAGE]=postgres [COLLECTOR_IMAGE]=collector [PYTHON_IMAGE]=python [WEBSITE_IMAGE]=website)\nrender_units\n",
            "unit-rendering-test",
            str(OPS),
        ],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    target = _systemd_unit(units / "clashlens.target")
    enabled = setting == "apply"
    assert ("clashlens-archive-retention.timer" in target["Unit"].get("Wants", [])) is enabled
    assert (units / "clashlens-archive-retention.timer").exists() is enabled
    assert (units / "clashlens-archive-retention.service").exists() is enabled
    if enabled:
        service = _systemd_unit(units / "clashlens-archive-retention.service")
        assert service["Service"]["ExecStart"] == [str(OPS), "archive-prune", "--scheduled"]


def _recording_podman(env, mode_config, tmp_path):
    """Record each `podman run` cleanup container instead of starting it."""
    runs = tmp_path / "runs"
    podman = tmp_path / "recording-podman"
    podman.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "if sys.argv[1] == 'run':\n"
        f"    open({str(runs)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "    sys.exit(0)\n"
        f"os.execv({env['PODMAN_BIN']!r}, [{env['PODMAN_BIN']!r}, *sys.argv[1:]])\n"
    )
    podman.chmod(0o700)
    env = dict(mode_config, **{k: env[k] for k in ("SYSTEMCTL_BIN", "PATH")}, PODMAN_BIN=str(podman))
    return env, runs


@pytest.mark.parametrize("setting", ["preview", "apply"])
def test_scheduled_raw_cleanup_deletes_and_never_waits_for_operations(
    runtime, mode_config, tmp_path, setting
):
    env, _ = runtime
    _raw_cleanup_config(mode_config, tmp_path, setting)
    deletes = setting == "apply"
    env, runs = _recording_podman(env, mode_config, tmp_path)
    lock_path = tmp_path / "state" / "clashlens" / "ops.lock"
    with lock_path.open("w") as lock:
        # A deployment or backup holding the operation lock does not delay cleanup.
        fcntl.flock(lock, fcntl.LOCK_EX)
        scheduled = subprocess.run(
            ["bash", str(OPS), "archive-prune", "--scheduled"],
            env=env, capture_output=True, text=True, timeout=OPS_TIMEOUT, check=False,
        )
    assert (scheduled.returncode == 0) is deletes, scheduled.stderr
    if deletes:
        command = runs.read_text()
        assert "prune-archive --max-objects 1000" in command
        assert command.rstrip().endswith("--apply")
        assert "clashlens-archive-operator-secret-key" in command
    else:
        assert not runs.exists()
        preview = subprocess.run(
            ["bash", str(OPS), "archive-prune"],
            env=env, capture_output=True, text=True, timeout=OPS_TIMEOUT, check=False,
        )
        assert preview.returncode == 0, preview.stderr
        assert not runs.read_text().rstrip().endswith("--apply")
    manual = subprocess.run(
        ["bash", str(OPS), "archive-prune", "--apply"],
        env=env, capture_output=True, text=True, timeout=OPS_TIMEOUT, check=False,
    )
    assert (manual.returncode == 0) is deletes, manual.stderr


@pytest.mark.parametrize("mode", ["production", "fixture"])
def test_finished_job_cleanup_timer_runs_only_in_production(tmp_path, mode_config, mode):
    units = render_units(tmp_path, mode_config, mode) / "systemd" / "user"
    production = mode == "production"
    target = _systemd_unit(units / "clashlens.target")
    assert ("clashlens-history-retention.timer" in target["Unit"].get("Wants", [])) is production
    assert (units / "clashlens-history-retention.timer").exists() is production
    if production:
        service = _systemd_unit(units / "clashlens-history-retention.service")
        assert service["Service"]["ExecStart"] == [str(OPS), "history-prune"]
        # Starting, stopping or restarting the database never runs a batch.
        assert "Requires" not in service["Unit"]


@pytest.mark.parametrize("mode", ["production", "fixture"])
def test_cleanup_and_bot_roles_get_a_fresh_login_only_in_production(tmp_path, mode_config, mode):
    store = tmp_path / "podman-secrets"
    store.mkdir()
    statements = tmp_path / "statements.sql"
    podman = tmp_path / "podman"
    podman.write_text(
        f"#!{sys.executable}\n"
        "import os, shutil, sys\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['secret', 'create']:\n"
        "    open(os.path.join(os.environ['SECRET_STORE'], args[-2]), 'w').write(sys.stdin.read())\n"
        "elif args[0] == 'exec':\n"
        f"    open({str(statements)!r}, 'a').write(sys.stdin.read())\n"
        "    print(1)\n"
        "else:\n"
        "    sys.exit(1)\n"
    )
    podman.chmod(0o700)
    passwords = []
    for _ in range(2):
        result = subprocess.run(
            ["bash", "-c", MODE_CONFIG + "prepare_secrets\nconfigure_database\n", "role-test", str(OPS)],
            env=dict(mode_config, TEST_MODE=mode, PODMAN_BIN=str(podman), SECRET_STORE=str(store)),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        for name, role in (
            ("history-operator", "clashlens_history_retention"),
            ("discord-bot", "clashlens_discord_bot"),
        ):
            secret = store / f"clashlens-{name}-database-url"
            if mode == "fixture":
                assert not secret.exists()
                assert role not in statements.read_text()
                continue
            password = re.fullmatch(
                rf"postgresql://{role}:([0-9a-f]{{64}})@127\.0\.0\.1:5432/clashlens\?sslmode=disable",
                secret.read_text(),
            ).group(1)
            assert f"ALTER ROLE {role} WITH LOGIN PASSWORD '{password}';" in statements.read_text()
            passwords.append(password)
    assert len(set(passwords)) == len(passwords)


def test_finished_job_cleanup_runs_one_batch_as_its_own_role_without_waiting(runtime, mode_config, tmp_path):
    env, runs = _recording_podman(runtime[0], mode_config, tmp_path)
    with (tmp_path / "state" / "clashlens" / "ops.lock").open("w") as lock:
        # A deployment or backup holding the operation lock does not delay cleanup.
        fcntl.flock(lock, fcntl.LOCK_EX)
        result = subprocess.run(
            ["bash", str(OPS), "history-prune"],
            env=env, capture_output=True, text=True, timeout=OPS_TIMEOUT, check=False,
        )
    assert result.returncode == 0, result.stderr
    command = runs.read_text()
    assert command.count("\n") == 1
    assert "--secret clashlens-history-operator-database-url,type=mount,target=/run/secrets/database-url" in command
    assert command.rstrip().endswith("prune-history --jobs-only --retention-hours 48 --max-jobs 1000 --apply")
    # No spool, archive keys or other database credentials reach the cleanup container.
    assert "--volume" not in command and "archive-operator" not in command


@pytest.mark.parametrize("blog_dir", [None, "/home/clashlens/clashlens-blog"])
def test_blog_folder_is_mounted_read_only_only_when_configured(
    tmp_path, mode_config, blog_dir
):
    if blog_dir is not None:
        with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
            config.write(
                f"CLASHLENS_BLOG_DIR={blog_dir}\nCLASHLENS_BLOG_OWNER=google:owner-1\n"
            )
    website = (
        render_units(tmp_path, mode_config, "production")
        / "containers"
        / "systemd"
        / "clashlens-website.container"
    ).read_text()
    volumes = [line for line in website.splitlines() if line.startswith("Volume=")]
    assert volumes == ([] if blog_dir is None else [f"Volume={blog_dir}:/blog:ro,z"])
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG + "write_environment\n", "blog-env-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    environment = (tmp_path / "state" / "clashlens" / "env" / "website.env").read_text()
    blog_lines = [line for line in environment.splitlines() if "BLOG" in line]
    assert blog_lines == (
        []
        if blog_dir is None
        else ["CLASHLENS_BLOG_DIR=/blog", "CLASHLENS_BLOG_OWNER=google:owner-1"]
    )


def test_blog_folder_must_be_a_plain_path(tmp_path, mode_config):
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write(
            "CLASHLENS_BLOG_DIR=/home/clashlens/../clashlens-blog\n"
            "CLASHLENS_BLOG_OWNER=google:owner-1\n"
        )
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG, "blog-dir-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0
    assert "must be a normalized absolute path" in result.stderr


def test_release_fingerprint_leaves_no_listing_behind(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "ops").write_text("ops\n")
    # A release input that cannot be read stops the fingerprint part way.
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, body in (("git", "printf 'ops\\0'"), ("sha256sum", "exit 1")):
        (tools / name).write_text(f"#!/bin/sh\n{body}\n")
        (tools / name).chmod(0o700)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    result = subprocess.run(
        ["bash", "-c", 'source "$1" help >/dev/null; ROOT=$2; source_fingerprint >/dev/null',
         "fingerprint-test", str(OPS), str(source)],
        env=dict(os.environ, TMPDIR=str(scratch), PATH=f"{tools}:{os.environ['PATH']}"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode != 0
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("configured", [False, True])
def test_visitor_counting_token_reaches_only_the_website_and_only_when_set(
    tmp_path, mode_config, configured
):
    settings = ["CLASHLENS_POSTHOG_TOKEN=phc_projecttokenprojecttoken"]
    if configured:
        with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
            config.write("\n".join(settings) + "\n")
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG + "write_environment\n", "posthog-env-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    expected = {"website.env": settings if configured else [], "api.env": []}
    for name, lines in expected.items():
        environment = (tmp_path / "state" / "clashlens" / "env" / name).read_text()
        assert [line for line in environment.splitlines() if "POSTHOG" in line] == lines


@pytest.mark.parametrize(
    ("mode", "setting", "started"),
    [("production", None, False), ("production", "on", True), ("fixture", "on", False)],
)
def test_discord_bot_is_installed_but_started_only_when_turned_on(
    tmp_path, mode_config, mode, setting, started
):
    if setting:
        with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
            config.write(f"CLASHLENS_DISCORD_BOT={setting}\n")
        token = tmp_path / "secrets" / "clashlens-discord-bot.token"
        token.write_text("bot-token-value\n")
        token.chmod(0o600)
    config_home = render_units(tmp_path, mode_config, mode)
    bot = _systemd_unit(config_home / "containers" / "systemd" / "clashlens-discord-bot.container")
    target = _systemd_unit(config_home / "systemd" / "user" / "clashlens.target")
    # Nothing enables the unit itself; only the stack's target can start it.
    assert "Install" not in bot
    assert ("clashlens-discord-bot.service" in target["Unit"]["Wants"]) is started
    assert "--entrypoint=python" in bot["Container"]["PodmanArgs"]
    assert bot["Container"]["Exec"] == ["-m", "bot", "run"]
    secrets = " ".join(bot["Container"]["Secret"])
    assert "clashlens-discord-bot-database-url," in secrets
    assert "clashlens-api-database-url," not in secrets
    assert "clashlens-discord-bot-token," in secrets
    assert "PublishPort" not in bot["Container"]
    # Only the configured website address reaches the bot; with none set the bot refuses to start.
    origins = [v for v in bot["Container"]["Environment"] if v.startswith("CLASHLENS_PUBLIC_ORIGIN=")]
    assert origins == ["CLASHLENS_PUBLIC_ORIGIN="]


@pytest.mark.parametrize(
    ("value", "on"), [(None, False), ("false", False), ("true", True), ("yes", None)]
)
def test_alert_armies_are_on_only_for_true_and_only_in_the_bot(tmp_path, mode_config, value, on):
    """./ops refuses any other value before it changes anything."""
    name = "CLASHLENS_DISCORD_ALERT_ARMY_ENABLED"
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write("CLASHLENS_PUBLIC_ORIGIN=https://clashlens.example\n")
        config.write(f"{name}={value}\n" if value else "")
    if on is None:
        with pytest.raises(AssertionError, match=f"{name} must be true or false"):
            render_units(tmp_path, mode_config, "production")
        return
    containers = render_units(tmp_path, mode_config, "production") / "containers" / "systemd"
    given = {
        unit.stem: dict(v.split("=", 1) for v in _systemd_unit(unit)["Container"]["Environment"])
        for unit in containers.glob("*.container")
    }
    assert [unit for unit, settings in given.items() if name in settings] == ["clashlens-discord-bot"]
    assert load_config(given["clashlens-discord-bot"]).alert_armies is on


def test_discord_bot_token_becomes_a_secret_only_when_the_bot_is_on(tmp_path, mode_config):
    token = tmp_path / "secrets" / "clashlens-discord-bot.token"
    store = tmp_path / "podman-secrets"
    store.mkdir()
    podman = tmp_path / "podman"
    podman.write_text(FAKE_SECRET_STORE)
    podman.chmod(0o700)

    def prepare():
        return subprocess.run(
            ["bash", "-c", MODE_CONFIG + "prepare_secrets\n", "bot-secret-test", str(OPS)],
            env=dict(
                mode_config, TEST_MODE="production", PODMAN_BIN=str(podman), SECRET_STORE=str(store)
            ),
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    assert prepare().returncode == 0
    assert not (store / "clashlens-discord-bot-token").exists()
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write("CLASHLENS_DISCORD_BOT=on\n")
    # Turned on without a token file, startup stops before changing anything.
    missing = subprocess.run(
        ["bash", "-c", MODE_CONFIG + "validate_production_secret_files\n", "bot-secret-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert missing.returncode != 0
    assert "clashlens-discord-bot.token" in missing.stderr
    token.write_text("bot-token-value\n")
    token.chmod(0o600)
    result = prepare()
    assert result.returncode == 0, result.stderr
    assert (store / "clashlens-discord-bot-token").read_text() == "bot-token-value\n"
    assert "bot-token-value" not in result.stdout + result.stderr


PGP_PUBLIC_KEY = "-----BEGIN PGP PUBLIC KEY BLOCK-----\n\nmDMEaaaa\n-----END PGP PUBLIC KEY BLOCK-----\n"


def turn_on_backups(tmp_path, mode_config, prefix, key_file=None):
    credentials = tmp_path / "r2"
    credentials.write_text(f"AWS_ACCESS_KEY_ID={'a' * 32}\nAWS_SECRET_ACCESS_KEY={'b' * 64}\n")
    credentials.chmod(0o600)
    with Path(mode_config["OPS_ENV_FILE"]).open("a") as config:
        config.write(
            "CLASHLENS_BACKUP_ENABLED=true\n"
            f"CLASHLENS_BACKUP_ENDPOINT=https://{'a' * 32}.eu.r2.cloudflarestorage.com\n"
            f"CLASHLENS_BACKUP_PREFIX=s3://clashlens-pg-backup/{prefix}\n"
            f"CLASHLENS_BACKUP_CREDENTIAL_FILE={credentials}\n"
            + (f"CLASHLENS_BACKUP_PGP_PUBLIC_KEY_FILE={key_file}\n" if key_file else "")
        )


@pytest.mark.parametrize("encrypted", [False, True])
def test_encrypted_backups_get_only_the_public_key(tmp_path, mode_config, encrypted):
    key_file = tmp_path / "secrets" / "backup-public.asc"
    key_file.write_text(PGP_PUBLIC_KEY)
    key_file.chmod(0o600)
    turn_on_backups(tmp_path, mode_config, "rogue-pg18-pgp" if encrypted else "rogue-pg18", key_file if encrypted else None)
    store = tmp_path / "podman-secrets"
    store.mkdir()
    podman = tmp_path / "podman"
    podman.write_text(FAKE_SECRET_STORE)
    podman.chmod(0o700)
    script = MODE_CONFIG + """
prepare_secrets
RELEASE=([POSTGRES_IMAGE]=postgres [COLLECTOR_IMAGE]=collector [PYTHON_IMAGE]=python [WEBSITE_IMAGE]=website)
render_units
"""
    result = subprocess.run(
        ["bash", "-c", script, "backup-key-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production", PODMAN_BIN=str(podman), SECRET_STORE=str(store)),
        capture_output=True, text=True, timeout=OPS_TIMEOUT, check=False,
    )
    assert result.returncode == 0, result.stderr
    config = json.loads((store / "clashlens-walg-config").read_text())
    assert config.get("WALG_PGP_KEY_PATH") == ("/run/secrets/walg-pgp.asc" if encrypted else None)
    # Checking an existing upload needs the private key, so a retried upload of encrypted WAL skips that check.
    assert config["WALG_PREVENT_WAL_OVERWRITE"] == ("false" if encrypted else "true")
    key_secret = store / "clashlens-walg-pgp-public-key"
    assert (key_secret.read_text() if key_secret.exists() else None) == (PGP_PUBLIC_KEY if encrypted else None)
    postgres = (tmp_path / "config" / "containers" / "systemd" / "clashlens-postgres.container").read_text()
    mounts = [line for line in postgres.splitlines() if line.startswith("Secret=clashlens-walg")]
    assert mounts == [
        "Secret=clashlens-walg-config,type=mount,target=/run/secrets/walg.json,uid=70,gid=70,mode=0400",
        *(["Secret=clashlens-walg-pgp-public-key,type=mount,target=/run/secrets/walg-pgp.asc,uid=70,gid=70,mode=0400"] if encrypted else []),
    ]


@pytest.mark.parametrize(
    ("prefix", "key", "message"),
    [
        ("rogue-pg18-pgp", "missing", "refusing to upload unencrypted backups"),
        ("rogue-pg18-pgp", "with-private", "the private key stays offline"),
        ("rogue-pg18", "public", "prefix ending in -pgp"),
        ("rogue-pg18-pgp", None, "prefix ending in -pgp"),
    ],
)
def test_backups_refuse_to_start_without_a_usable_public_key(tmp_path, mode_config, prefix, key, message):
    key_file = tmp_path / "secrets" / "backup-public.asc"
    if key in ("public", "with-private"):
        private = "-----BEGIN PGP PRIVATE KEY BLOCK-----\n\nlFgEaaaa\n-----END PGP PRIVATE KEY BLOCK-----\n"
        key_file.write_text(PGP_PUBLIC_KEY + (private if key == "with-private" else ""))
        key_file.chmod(0o600)
    turn_on_backups(tmp_path, mode_config, prefix, key_file if key else None)
    result = subprocess.run(
        ["bash", "-c", MODE_CONFIG, "backup-key-test", str(OPS)],
        env=dict(mode_config, TEST_MODE="production"),
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode != 0
    assert message in result.stderr
