# main.py
import os

# Load .env file if it exists locally
env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(env_path):
    with open(env_path, "r") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, val = line.split("=", 1)
                os.environ.setdefault(key.strip(), val.strip())

# Import components from the app package to maintain backward-compatibility
from app.main import app
from app.db import get_db
from app.routes import canonicalize_group_url

if __name__ == "__main__":
    import uvicorn
    # Bind to 0.0.0.0 for external docker/VPS routing compatibility
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=False)
