.PHONY: help sync lock test lint fmt build clean

PKG ?=

help:
	@echo "Targets:"
	@echo "  sync     Create or update .venv and .venv-ide (all workspace packages)"
	@echo "  lock     Refresh uv.lock"
	@echo "  test     Run pytest (PKG=<member> to limit to one package)"
	@echo "  lint     Ruff check"
	@echo "  fmt      Ruff format"
	@echo "  build    Build sdists and wheels (PKG=<member> to limit)"
	@echo "  clean    Remove build artifacts and test caches"

sync:
	uv sync --all-packages
	UV_PROJECT_ENVIRONMENT=.venv-ide uv sync --all-packages --group ide

lock:
	uv lock

test:
ifeq ($(PKG),)
	uv run pytest
else
	uv run pytest $(PKG)/tests
endif

lint:
	uv run ruff check .

fmt:
	uv run ruff format .

build:
ifeq ($(PKG),)
	uv build --all-packages
else
	uv build --package $(PKG)
endif

clean:
	rm -rf .pytest_cache .ruff_cache
	find . -type d \( -name __pycache__ -o -name "*.egg-info" -o -name dist \) -prune -exec rm -rf {} +
