# app/services/metrics.py
"""Host-level system metrics (RAM/CPU) used by the dashboard status endpoint."""

import os


def get_system_metrics() -> dict:
    metrics = {}
    if "FLY_APP_NAME" in os.environ:
        try:
            with open("/proc/meminfo", "r") as f:
                meminfo = f.read()

            mem_total = 0
            mem_free = 0
            mem_available = 0

            for line in meminfo.splitlines():
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1]) * 1024
                elif line.startswith("MemFree:"):
                    mem_free = int(line.split()[1]) * 1024
                elif line.startswith("MemAvailable:"):
                    mem_available = int(line.split()[1]) * 1024

            if mem_total > 0:
                used = mem_total - (mem_available if mem_available > 0 else mem_free)
                metrics["ram_usage_bytes"] = used
                metrics["ram_total_bytes"] = mem_total
                metrics["ram_percent"] = round((used / mem_total) * 100, 1)

            with open("/proc/loadavg", "r") as f:
                loadavg = f.read().split()
                metrics["cpu_load_1m"] = float(loadavg[0])

        except Exception as e:
            metrics["error"] = str(e)
    return metrics
