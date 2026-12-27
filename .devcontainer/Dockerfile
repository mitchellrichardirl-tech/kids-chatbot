# Development container for Kids Chatbot.
# Python 3.12 on Debian, with uv. Levels A and B of the test plan run here; nothing
# in this container needs Docker or a graphics card (ARCHITECTURE.md 3.5, 9.2).
FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm

# uv, pinned. Raise the version deliberately, not by accident.
COPY --from=ghcr.io/astral-sh/uv:0.9.10 /uv /uvx /usr/local/bin/

# sqlite3: to look inside a development database by hand; make: for the Makefile.
# nodejs: only for one test, which runs the page's own copy of the PIN and password
# rules (rules.js) and checks it agrees with the server's; without it that test is skipped.
# The base image carries a package source for Yarn (a JavaScript tool we do not use)
# whose signing key apt no longer accepts, which makes every apt-get update fail.
# Remove that source first.
RUN find /etc/apt/sources.list.d -name '*yarn*' -delete \
    && apt-get update \
    && apt-get install -y --no-install-recommends sqlite3 make nodejs \
    && rm -rf /var/lib/apt/lists/*

# devcontainer.json mounts CLAUDE.md into this folder. Create it here, or Docker
# creates it owned by root and Claude Code cannot write to it.
RUN install -d -o vscode -g vscode -m 700 /home/vscode/.claude

# Use the image's Python rather than downloading another; copy rather than hard-link
# into the project's .venv, because the uv cache and the workspace are on different mounts.
ENV UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/workspaces/.venv-kidschat

# The browser tests (tests/browser; ARCHITECTURE.md 9.2, decision 84) run the pages' own
# scripts in a headless Chromium. Its system libraries are installed here, as root; the
# browser itself goes in the vscode user's cache, at the version the lock file's
# playwright expects, when the container is created (postCreateCommand). Without it
# those tests are skipped and say why.
# Keep the version here in step with playwright in uv.lock.
RUN pip install --no-cache-dir "playwright==1.65.3" \
    && playwright install-deps chromium-headless-shell \
    && pip uninstall -y playwright greenlet pyee \
    && rm -rf /var/lib/apt/lists/*
