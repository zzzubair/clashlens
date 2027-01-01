import json
import re
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    ("skill", "index"),
    [("clashlens-python-checks", 0), ("verify", 0), ("verify", 1)],
    ids=["python-tests", "website-launch", "website-tests"],
)
@pytest.mark.parametrize(
    ("remaining", "machines", "status"),
    [(10.50, 0, 0), (1.00, 1, 0), (0.99, 0, 75), (1.00, 2, 75)],
)
def test_instabox_machine_minimum(skill, index, remaining, machines, status):
    """The $1 minimum includes unused room under the $10 cap beyond plan credit."""
    path = Path(__file__).parents[2] / ".agents" / "skills" / skill / "SKILL.md"
    room = re.findall(
        r"^room\(\) \{.*?^\}", path.read_text(), flags=re.MULTILINE | re.DOTALL
    )[index]
    cost = {
        "remainingUSD": remaining,
        "creditRemainingUSD": max(0, remaining - 10),
        "overageUSD": max(0, 10 - remaining),
    }
    result = subprocess.run(
        ["bash", "-c", room + """
instabox() {
    case "$1" in
        usage) echo "$USAGE" ;;
        ls) echo "$MACHINES" ;;
        *) return 1 ;;
    esac
}
room 4
"""],
        env={
            "USAGE": json.dumps({"cost": cost}),
            "MACHINES": json.dumps([{"vcpus": 4, "memMiB": 8192}] * machines),
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == status, result.stdout + result.stderr
