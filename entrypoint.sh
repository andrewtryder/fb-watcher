#!/bin/sh
# Allocate 512MB swap file to prevent OOM crashes on low-cost memory instances (e.g. 256MB/512MB RAM)
echo "Setting up 512MB swap space..."
if dd if=/dev/zero of=/swapfile bs=1M count=512; then
    chmod 600 /swapfile
    mkswap /swapfile
    if swapon /swapfile; then
        echo "Swap space configured successfully."
    else
        echo "WARNING: Failed to enable swap (swapon). Continuing without swap."
    fi
else
    echo "WARNING: Failed to allocate swapfile. Continuing without swap."
fi

# Start the main application
echo "Starting application..."
exec python main.py
