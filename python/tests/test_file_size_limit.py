"""No source or test file may pass 1,500 lines; the few already past it may only shrink."""

from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
LIMIT = 1500
ALREADY_OVER = {"dev": 1564}
SCANNED = (
    "python/src", "python/tests", "development", "website/app", "website/tests",
    "website/scripts", "deploy",
)
SUFFIXES = {".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".css", ".sh", ".sql"}
SKIPPED = {"node_modules", "__pycache__", "build", ".react-router", "migrations"}


def source_files() -> list[Path]:
    files = [REPOSITORY_ROOT / name for name in ("dev", "ops", "ops-keep-running.sh")]
    files += [path for path in REPOSITORY_ROOT.glob("website/*") if path.suffix in SUFFIXES]
    for root in SCANNED:
        files += [
            path for path in (REPOSITORY_ROOT / root).rglob("*")
            if path.suffix in SUFFIXES and not SKIPPED.intersection(path.parts)
        ]
    return [path for path in files if path.is_file()]


def test_no_file_grows_past_1500_lines() -> None:
    too_long = {}
    for path in source_files():
        name = path.relative_to(REPOSITORY_ROOT).as_posix()
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > ALREADY_OVER.get(name, LIMIT):
            too_long[name] = lines
    assert not too_long, (
        f"Over the {LIMIT}-line limit: {too_long}. Don't add to these files: tell Zubair "
        "the path and line count and propose a way to make the change without growing them."
    )


def test_files_already_over_the_limit_lower_their_allowance() -> None:
    shrunk = {
        name: (allowed, len((REPOSITORY_ROOT / name).read_text(encoding="utf-8").splitlines()))
        for name, allowed in ALREADY_OVER.items()
    }
    shrunk = {name: counts for name, counts in shrunk.items() if counts[1] < counts[0]}
    assert not shrunk, f"Lower ALREADY_OVER in {Path(__file__).name} to the new counts: {shrunk}"
