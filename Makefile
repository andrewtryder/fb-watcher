.PHONY: help install test run export-cookies sync-cookies sync-cookies-fresh docker-build docker-run docker-stop

help:
	@echo "Available commands:"
	@echo "  install              Install dependencies in virtual environment"
	@echo "  test                 Run all tests locally"
	@echo "  run                  Run the web application and background scraper locally"
	@echo "  export-cookies       Export Facebook cookies from local chrome-profile to cookies.json"
	@echo "  sync-cookies         Upload cookies.json to Fly and restart the app"
	@echo "  sync-cookies-fresh   Re-export cookies, then upload to Fly and restart"
	@echo "  docker-build         Build the Docker image locally"
	@echo "  docker-run           Start the Docker containers (scraper + FastAPI web app)"
	@echo "  docker-stop          Stop the running Docker containers"

install:
	.venv/bin/pip install -r scraper/requirements.txt
	.venv/bin/pip install pytest httpx

test:
	PYTHONPATH=. .venv/bin/pytest -v tests/

run:
	PYTHONPATH=. .venv/bin/python main.py

export-cookies:
	PYTHONPATH=. .venv/bin/python scraper/export_cookies.py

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
