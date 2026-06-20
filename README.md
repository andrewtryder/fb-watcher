# Facebook Watcher Control Center

A lightweight, automated Facebook group scraper and keyword matching dashboard built with FastAPI, Selenium (undetected-chromedriver), and SQLite. It alerts you via email as soon as matching posts are discovered.

## Features

- **Multi-Group Scraping:** Configure multiple Facebook groups to watch directly from the Control Center.
- **Group-Specific Keywords:** Associate keywords with specific groups to filter target listings.
- **Stitch Design Interface:** A dark-mode, minimalist design featuring an interactive feed, diagnostics console, and email parameters configuration.
- **Disk Space Management:** Automatic cleanup of Chrome temporary files and old unmatched database records.

---

## Getting Started (Local Development)

### 1. Requirements

- Python 3.12+
- Google Chrome (installed on the host system)
- Virtual Environment tool

### 2. Installation & Setup

Set up a virtual environment and install the required dependencies:

```bash
python3 -m venv .venv
make install
```

Configure your environment variables by copying `.env` (or modifying the existing one):

```env
WEB_PASSWORD=watcher123
DB_PATH=data/posts.db
MIN_INTERVAL_SECONDS=60
MAX_INTERVAL_SECONDS=240
HEADLESS=1
```

### 3. Run the Application

Start the web application and background scraper locally:

```bash
make run
```

Access the panel at `http://localhost:8000`.

---

## Local Testing

We maintain a suite of unit and mock E2E integration tests to verify the scraping logic, API routes, and database operations.

To run all tests locally:

```bash
make test
```

> [!NOTE]
> **GitHub CI/CD Configuration:** End-to-end integration tests are kept strictly local to prevent browser and credential authorization failures inside headless GitHub actions runners. They will not be run as part of the GitHub deployment workflow.

---

## Docker Execution

You can build and deploy the entire stack using Docker:

### 1. Build the Image

```bash
make docker-build
```

### 2. Run the Stack

```bash
make docker-run
```

This starts the container in background mode, exposing the FastAPI dashboard at `http://localhost:8000`.

### 3. Stop the Container

```bash
make docker-stop
```
