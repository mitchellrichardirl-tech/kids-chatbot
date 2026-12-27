.PHONY: sync test test-one-at-a-time test-browser lint format run try-setup clean

sync:
	uv sync

# The whole suite, on every core (pytest-xdist). A single file, run by hand, needs no
# workers: uv run pytest tests/unit/test_config.py
test:
	uv run pytest -n auto -rfE

# As test, but one test at a time: for a failure that only shows in parallel, or to see
# the tests' own output in order.
test-one-at-a-time:
	uv run pytest

# Only the browser tests: the pages' own scripts in a headless Chromium (tests/browser).
# They are part of test too, and are skipped where the browser is not installed:
# uv run playwright install --only-shell chromium
test-browser:
	uv run pytest tests/browser -rfE

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

# Development only: the family side and the parent side on the ports in config.yaml (8000 and
# 8001 unless changed; ARCHITECTURE.md 4.3, C2). Needs config.yaml: copy config.example.yaml.
# The database is created in data/. In the installed system the app is reached only through
# the front door.
run:
	KIDSCHAT_ENV=development uv run python -m kidschat

# For the try-out only (MVP.md step 1), until the real set-up exists: makes your parent
# account and your own chat account in the development database, and records which model
# to use. Run it again to change the model. Asks its questions in the terminal.
try-setup:
	uv run python -m kidschat.setup.tryout

clean:
	rm -rf .pytest_cache .ruff_cache tests/results/coverage .coverage
