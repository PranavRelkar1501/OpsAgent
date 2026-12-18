# Base image pinned by version AND digest; Dependabot proposes digest bumps.
ARG PYTHON=python:3.12.16-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64

# ---- deps: hash-checked install into a venv ----
FROM ${PYTHON} AS deps
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY requirements.txt /tmp/requirements.txt
RUN /opt/venv/bin/pip install --require-hashes -r /tmp/requirements.txt

# ---- runtime: venv + source, as an unprivileged user ----
# One image, two roles: the agent CLI (default) and the aegis-ops MCP server,
# which the CLI launches as a subprocess over stdio.
FROM ${PYTHON}
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    PATH=/opt/venv/bin:$PATH PYTHONPATH=/srv/src
RUN useradd --system --uid 10001 --create-home --shell /usr/sbin/nologin app
COPY --from=deps /opt/venv /opt/venv
WORKDIR /home/app
COPY src /srv/src
USER 10001
ENTRYPOINT ["python", "-m", "opsagent.cli"]
CMD ["--help"]
