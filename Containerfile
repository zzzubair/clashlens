# Base images are pinned by digest; the tag each one was taken from is noted
# above it. Update both together.
# python:3.12-slim
FROM docker.io/library/python@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54 AS dependencies

# uv 0.13.5
COPY --from=ghcr.io/astral-sh/uv@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /usr/local/bin/
WORKDIR /opt/clashlens
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy
COPY python/pyproject.toml python/uv.lock ./
# The Discord bot's packages are left out: this image never runs it.
RUN uv sync --locked --no-dev --no-install-project \
        --no-install-package aiohappyeyeballs --no-install-package aiohttp \
        --no-install-package aiosignal --no-install-package attrs \
        --no-install-package discord-py --no-install-package frozenlist \
        --no-install-package multidict --no-install-package pillow \
        --no-install-package propcache --no-install-package regex \
        --no-install-package yarl \
    && rm -rf .venv/lib/python3.12/site-packages/Crypto/SelfTest \
    && find .venv -type f \( -name '*.c' -o -name '*.pyi' \) -delete
COPY python/src/clashlens src/clashlens
RUN python -m compileall -q --invalidation-mode unchecked-hash src

# Only what the services need: Python without its installer, editor and tests,
# the packages, a shell for the health check, and the system libraries those
# load. The standard library comes uncompiled, so every process, each health
# check included, compiled what it imports again.
# python:3.12-slim
FROM docker.io/library/python@sha256:4840d514c583a4d3d8cad3940e68dee6f0f6f3635c12fcd0a3d74c21a5b93a54 AS runtime
COPY --from=dependencies /opt/clashlens/.venv /opt/venv
RUN cd /usr/local/lib/python3.12 \
    && rm -rf site-packages/* ensurepip idlelib lib2to3 pydoc_data tkinter turtledemo \
        turtle.py config-3.12-* lib-dynload/_curses* lib-dynload/_*dbm* lib-dynload/_test* \
        lib-dynload/_tkinter* \
    && python -B -m compileall -q -f --invalidation-mode unchecked-hash . \
    && groupadd --gid 10001 clashlens \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin clashlens \
    && cd / && mkdir -p -m 1777 /needed/tmp && cp -a --parents /bin /lib* /sbin /needed \
    && find /usr/local /opt/venv /usr/bin/dash \( -name '*.so*' -o -name dash \) -type f -not -path '*.libs/*' \
        -exec sh -c 'ldd "$@"; true' ldd {} + > /tmp/libraries && ! grep 'not found' /tmp/libraries \
    && awk '$1 ~ "^/lib" {print "/usr" $1} $3 ~ "^/lib" {print "/usr" $3}' /tmp/libraries | sort -u \
        | xargs cp -L --parents -t /needed \
    && cp -L --parents -t /needed /usr/lib/*-linux-gnu/libgcc_s.so.1 \
    && cp -a --parents -t /needed /usr/bin/sh /usr/bin/dash /usr/local/bin/python* /usr/local/lib /opt/venv \
        /home/clashlens /var/tmp /etc/group /etc/host.conf /etc/ld.so.conf* /etc/nsswitch.conf /etc/os-release \
        /etc/passwd /etc/services /etc/ssl /usr/lib/locale/C.utf8 /usr/lib/os-release /usr/lib/ssl /usr/share/ca-certificates \
        /usr/share/zoneinfo \
    && ldconfig -r /needed

FROM scratch
COPY --from=runtime /needed /
COPY --from=dependencies /opt/clashlens/src /opt/clashlens/src
ENV LANG=C.UTF-8 PATH=/opt/venv/bin:/usr/local/bin:/usr/local/sbin:/usr/sbin:/usr/bin:/sbin:/bin \
    PYTHONPATH=/opt/clashlens/src PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/clashlens
VOLUME ["/spool"]
USER 10001:10001
# A file left out by mistake fails the build here, not a service later.
RUN ["python", "-c", "import importlib, pkgutil as p; [importlib.import_module(m.name) for n in ['clashlens'] for m in p.walk_packages(importlib.import_module(n).__path__, n + '.') if not m.name.endswith('__main__')]"]
ENTRYPOINT ["python", "-m", "clashlens.cli"]
