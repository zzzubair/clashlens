"""Every repository path and heading link in the docs, skills and code points at something real."""

import re
from functools import cache
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SKIPPED = {"node_modules", "__pycache__", ".venv", "build", "fixtures", ".clashlens-dev", "migrations"}
CODE_ROOTS = ("python/src", "python/tests", "development", "website/app", "website/tests", "deploy")
MARKDOWN_LINK = re.compile(r"\]\(([^)\s]+)\)")
REPO_PATH = re.compile(
    r"(?:docs|python|website|deploy|development|brand|\.agents|\.github)/[\w./-]*\w(?:#[\w-]+)?"
)
CODE_DOC_PATH = re.compile(r"(?<![\w/])((?:\.\./)?docs/[\w./-]+\.md(?:#[\w-]+)?)")


def _walk(root: Path, suffixes: set[str]) -> list[Path]:
    return [
        path for path in root.rglob("*")
        if path.suffix in suffixes and path.is_file() and not SKIPPED.intersection(path.parts)
    ]


def markdown_files() -> list[Path]:
    files = [path for path in REPOSITORY_ROOT.glob("*.md") if path.is_file()]
    for root in ("docs", ".agents", ".github", "python", "website", "brand"):
        files += _walk(REPOSITORY_ROOT / root, {".md"})
    return sorted(set(files))


def slug(heading: str) -> str:
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading.strip().lower())
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


@cache
def anchors(path: Path) -> frozenset[str]:
    found, seen, fenced = set(), {}, False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and (match := re.match(r"#{1,6}\s+(.*)", line)):
            base = slug(match.group(1))
            count = seen.get(base, 0)
            seen[base] = count + 1
            found.add(base if count == 0 else f"{base}-{count}")
    return frozenset(found)


def broken(target: str, base: Path) -> str | None:
    path_part, _, anchor = target.partition("#")
    resolved = (base / path_part).resolve() if path_part else None
    if resolved is not None and not resolved.exists():
        resolved = (REPOSITORY_ROOT / path_part).resolve()
        if not resolved.exists():
            return "missing file"
    if anchor and (resolved is None or resolved.suffix == ".md") and anchor not in anchors(resolved or base):
        return f"no heading #{anchor}"
    return None


def test_markdown_links_and_paths_resolve() -> None:
    problems = []
    for path in markdown_files():
        text = re.sub(r"```.*?```", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        prose = re.sub(r"`[^`\n]+`", "", text)
        targets = {link for link in MARKDOWN_LINK.findall(prose) if not re.match(r"[a-z]+:", link)}
        targets |= {
            span for span in re.findall(r"`([^`\n]+)`", text)
            if REPO_PATH.fullmatch(span) and ".." not in span
        }
        for target in sorted(targets):
            base = path if target.startswith("#") else path.parent
            if problem := broken(target, base):
                problems.append(f"{path.relative_to(REPOSITORY_ROOT)}: {target} ({problem})")
    assert not problems, "Fix or remove these links:\n" + "\n".join(problems)


def test_code_points_only_at_docs_that_exist() -> None:
    problems = []
    for root in CODE_ROOTS:
        for path in _walk(REPOSITORY_ROOT / root, {".py", ".ts", ".tsx", ".sql"}):
            for target in sorted(set(CODE_DOC_PATH.findall(path.read_text(encoding="utf-8")))):
                if problem := broken(target.removeprefix("../"), REPOSITORY_ROOT):
                    problems.append(f"{path.relative_to(REPOSITORY_ROOT)}: {target} ({problem})")
    assert not problems, "Fix or remove these doc references:\n" + "\n".join(problems)
