.PHONY: help install test run docker-build docker-run docker-stop

help:
	@echo "Available commands:"
	@echo "  install        Install dependencies in virtual environment"
	@echo "  test           Run all tests locally"
	@echo "  run            Run the web application and background scraper locally"
	@echo "  docker-build   Build the Docker image locally"
	@echo "  docker-run     Start the Docker containers (scraper + FastAPI web app)"
	@echo "  docker-stop    Stop the running Docker containers"

install:
	.venv/bin/pip install -r scraper/requirements.txt
	.venv/bin/pip install pytest httpx

test:
	PYTHONPATH=. .venv/bin/pytest -v tests/

run:
	PYTHONPATH=. .venv/bin/python main.py

docker-build:
	docker compose build

docker-run:
	docker compose up -d

docker-stop:
	docker compose down
