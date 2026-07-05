# Dockerfile
FROM python:3.12-slim

# Install system dependencies for Chrome and undetected-chromedriver
RUN apt-get update && apt-get install -y \
    wget \
    gnupg \
    curl \
    unzip \
    libglib2.0-0 \
    libnss3 \
    libfontconfig1 \
    libxrender1 \
    libxtst6 \
    libxi6 \
    libatk-bridge2.0-0 \
    libgtk-3-0 \
    libasound2 \
    && rm -rf /var/lib/apt/lists/*

# Install Google Chrome Stable (amd64) directly from the official deb package
RUN wget -q https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb \
    && apt-get update \
    && apt-get install -y ./google-chrome-stable_current_amd64.deb \
    && rm google-chrome-stable_current_amd64.deb \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy the full build context once, then install. This app's package build
# (setuptools packages=["app", "scraper"]) needs the whole source tree
# present anyway, so a single COPY + install afterwards is simpler than
# copying dependency-relevant files twice.
COPY . .
RUN pip install --no-cache-dir .

# Make entrypoint script executable
RUN chmod +x entrypoint.sh

# Run entrypoint.sh to initialize swap space and boot the app
CMD ["./entrypoint.sh"]
