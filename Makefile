.PHONY: install test lint typecheck web-build run

install:
	uv sync --extra dev --frozen
	cd apps/web && npm ci

test:
	uv run pytest -q

lint:
	uv run ruff check
	uv run vulture
	cd apps/web && npm run lint

typecheck:
	uv run mypy
	cd apps/web && npm run typecheck

web-build:
	cd apps/web && npm run build

run:
	./scripts/dev_up.sh
