# main.py
import os

from scraper.config import load_dotenv_if_present

# Centralized .env loading
load_dotenv_if_present()

# Import components from the app package to maintain backward-compatibility
from app.main import app
from app.db import get_db
from app.routers.groups import canonicalize_group_url

if __name__ == "__main__":
    import uvicorn

    # Bind to 0.0.0.0 for external docker/VPS routing compatibility
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
