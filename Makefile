.PHONY: help install test lint format run export-cookies sync-cookies sync-cookies-fresh docker-build docker-run docker-stop

help:
	@echo "Available commands:"
	@echo "  install              Install dependencies from reproducible lockfile"
	@echo "  test                 Run all tests locally"
	@echo "  lint                 Check linting and formatting rules"
	@echo "  format               Auto-format code and fix lint issues"
	@echo "  run                  Run the web application and background scraper locally"
	@echo "  export-cookies       Export Facebook cookies from local chrome-profile to cookies.json"
	@echo "  sync-cookies         Upload cookies.json to Fly and restart the app"
	@echo "  sync-cookies-fresh   Re-export cookies, then upload to Fly and restart"
	@echo "  docker-build         Build the Docker image locally"
	@echo "  docker-run           Start the Docker containers (scraper + FastAPI web app)"
	@echo "  docker-stop          Stop the running Docker containers"

install:
	uv sync --frozen --extra dev

test:
	uv run pytest -v tests/

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

run:
	uv run python main.py

export-cookies:
	uv run python -m scraper.export_cookies

sync-cookies:
	./scripts/sync_cookies_to_fly.sh

sync-cookies-fresh:
	./scripts/sync_cookies_to_fly.sh --export

docker-build:
	docker compose build

docker-run:
	docker compose up -d

docker-stop:
	docker compose down
