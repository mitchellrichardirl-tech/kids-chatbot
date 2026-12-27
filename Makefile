.PHONY: sync test lint format run clean

sync:
	uv sync

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

# Development only: the family side on 8000 and the parent side on 8001 (ARCHITECTURE.md 4.3, C2).
# In the installed system the app is reached only through the front door.
run:
	uv run python -m kidschat

clean:
	rm -rf .pytest_cache .ruff_cache tests/results/coverage .coverage
