FROM docker.io/library/python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /uvx /usr/local/bin/
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /workspace/python
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONDONTWRITEBYTECODE=1 \
    PYTHONPATH=/workspace:/workspace/python/src

# The base image ships the standard library without compiled caches, and the
# setting above stops tests writing them, so every short-lived Python process
# the operations tests start would recompile it. uv compiles installed packages.
RUN python -m compileall -q -o 0 "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"

COPY python/pyproject.toml python/uv.lock ./
RUN uv sync --locked --all-groups --no-install-project

COPY python/src ./src
COPY python/tests ./tests
COPY python/testdata ./testdata
COPY ops ops-keep-running.sh Containerfile /workspace/
COPY python/Containerfile ./Containerfile
COPY .github /workspace/.github
COPY .agents/skills/clashlens-python-checks/SKILL.md /workspace/.agents/skills/clashlens-python-checks/
COPY .agents/skills/verify/SKILL.md /workspace/.agents/skills/verify/
COPY website/package.json /workspace/website/package.json
COPY deploy /workspace/deploy
COPY development /workspace/development
COPY docs/data /workspace/docs/data
COPY testdata /workspace/testdata

CMD ["sh", "-c", "uv run ruff check . ../development/*.py && uv run python -m compileall -q src ../development && uv run pytest -q && uv run pytest -q ../development/test_fixtures.py"]
