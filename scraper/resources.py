# scraper/resources.py
"""Resource monitoring, diagnostics, and file-descriptor limits for fb-watcher.

Provides lightweight inspection of:
- Current process file-descriptor counts (Linux /proc, macOS /dev/fd, psutil fallback).
- Soft and hard open-file limits (RLIMIT_NOFILE).
- Chrome and ChromeDriver process counts.
- Memory usage (RSS).
- Rate-limited reporting of resource-exhaustion events to Honeybadger.
"""

import errno
import gc
import logging
import os
import resource
import time
from typing import Any, Dict, Optional, Tuple

from scraper.logging import log

_logger = logging.getLogger("scraper.resources")

# Honeybadger rate-limiting for resource exhaustion alerts
_LAST_HB_REPORT_TIME: float = 0.0
_HB_REPORT_MIN_INTERVAL_SECONDS: float = 900.0  # 15 minutes


def get_open_fd_count(pid: Optional[int] = None) -> Optional[int]:
    """Return the number of open file descriptors for the given process (default: current).

    Checks Linux /proc/self/fd first, falls back to macOS /dev/fd, then psutil.
    Returns None if no method is available on the current OS.
    """
    target_pid = pid or os.getpid()

    # 1. Linux procfs (most accurate in Linux / Fly.io container)
    proc_fd_dir = f"/proc/{target_pid}/fd" if pid else "/proc/self/fd"
    if os.path.isdir(proc_fd_dir):
        try:
            return len(os.listdir(proc_fd_dir))
        except (PermissionError, FileNotFoundError, OSError):
            pass

    # 2. macOS / BSD /dev/fd (only for current process)
    if (pid is None or pid == os.getpid()) and os.path.isdir("/dev/fd"):
        try:
            return len(os.listdir("/dev/fd"))
        except (PermissionError, FileNotFoundError, OSError):
            pass

    # 3. psutil fallback
    try:
        import psutil

        p = psutil.Process(target_pid)
        if hasattr(p, "num_fds"):
            return p.num_fds()
    except Exception:
        pass

    return None


def get_fd_limits() -> Tuple[Optional[int], Optional[int]]:
    """Return (soft_limit, hard_limit) for open file descriptors (RLIMIT_NOFILE)."""
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        return soft, hard
    except (ValueError, OSError, AttributeError):
        return None, None


def ensure_sufficient_fd_limit(desired_soft: int = 4096) -> Tuple[Optional[int], Optional[int]]:
    """Attempt to increase the process RLIMIT_NOFILE soft limit up to desired_soft (capped by hard limit).

    Returns the resulting (soft_limit, hard_limit).
    """
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft < desired_soft and hard > soft:
            new_soft = min(desired_soft, hard)
            resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
            log(f"[resource] Adjusted RLIMIT_NOFILE soft limit from {soft} to {new_soft} (hard limit: {hard})")
            return new_soft, hard
        return soft, hard
    except Exception as e:
        log(f"[resource] Could not adjust RLIMIT_NOFILE: {e}")
        return get_fd_limits()


def get_process_memory_mb(pid: Optional[int] = None) -> Optional[float]:
    """Return Resident Set Size (RSS) memory in megabytes."""
    target_pid = pid or os.getpid()

    # Try psutil first
    try:
        import psutil

        p = psutil.Process(target_pid)
        return p.memory_info().rss / (1024 * 1024)
    except Exception:
        pass

    # Fallback to /proc/[pid]/status on Linux
    status_file = f"/proc/{target_pid}/status"
    if os.path.isfile(status_file):
        try:
            with open(status_file, "r") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        parts = line.split()
                        if len(parts) >= 2:
                            kb = float(parts[1])
                            return kb / 1024.0
        except Exception:
            pass

    # Fallback to getrusage (ru_maxrss in KB on Linux, bytes on Darwin)
    try:
        usage = resource.getrusage(resource.RUSAGE_SELF)
        # On Linux ru_maxrss is in KiB; on macOS it's in bytes
        if sys_is_darwin():
            return usage.ru_maxrss / (1024 * 1024)
        return usage.ru_maxrss / 1024.0
    except Exception:
        return None


def sys_is_darwin() -> bool:
    import sys

    return sys.platform == "darwin"


def get_browser_process_counts(parent_pid: Optional[int] = None) -> Dict[str, int]:
    """Count running chrome, chromedriver, and zombie processes in the process tree of parent_pid (default: current process)."""
    target_pid = parent_pid or os.getpid()
    counts = {"chrome_processes": 0, "chromedriver_processes": 0, "zombie_processes": 0}

    try:
        import psutil

        if psutil.pid_exists(target_pid):
            parent = psutil.Process(target_pid)
            children = parent.children(recursive=True)
            for child in children:
                try:
                    if child.status() == psutil.STATUS_ZOMBIE:
                        counts["zombie_processes"] += 1
                    name = child.name().lower()
                    if "chromedriver" in name:
                        counts["chromedriver_processes"] += 1
                    elif "chrome" in name or "chromium" in name:
                        counts["chrome_processes"] += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            return counts
    except Exception:
        pass

    # Fallback scanning /proc on Linux
    proc_dir = "/proc"
    if os.path.isdir(proc_dir):
        try:
            for entry in os.listdir(proc_dir):
                if entry.isdigit():
                    try:
                        stat_path = os.path.join(proc_dir, entry, "stat")
                        with open(stat_path, "r") as f:
                            fields = f.read().split(")")[-1].split()
                            state = fields[0]
                            ppid = int(fields[1])
                            if ppid == target_pid:
                                if state == "Z":
                                    counts["zombie_processes"] += 1
                                cmdline_path = os.path.join(proc_dir, entry, "cmdline")
                                with open(cmdline_path, "rb") as cf:
                                    cmdline = cf.read().decode("latin1", errors="ignore").lower()
                                    if "chromedriver" in cmdline:
                                        counts["chromedriver_processes"] += 1
                                    elif "chrome" in cmdline or "chromium" in cmdline:
                                        counts["chrome_processes"] += 1
                    except Exception:
                        pass
        except Exception:
            pass

    return counts


def get_resource_snapshot() -> Dict[str, Any]:
    """Capture a comprehensive diagnostic snapshot of system and process resources."""
    open_fds = get_open_fd_count()
    soft_limit, hard_limit = get_fd_limits()
    proc_counts = get_browser_process_counts()
    rss_mb = get_process_memory_mb()

    fd_pct = None
    if open_fds is not None and soft_limit and soft_limit > 0:
        fd_pct = round((open_fds / soft_limit) * 100, 1)

    return {
        "open_fds": open_fds,
        "soft_limit": soft_limit,
        "hard_limit": hard_limit,
        "fd_utilization_pct": fd_pct,
        "chrome_processes": proc_counts.get("chrome_processes", 0),
        "chromedriver_processes": proc_counts.get("chromedriver_processes", 0),
        "zombie_processes": proc_counts.get("zombie_processes", 0),
        "memory_rss_mb": round(rss_mb, 1) if rss_mb is not None else None,
    }


def log_resource_diagnostics(tag: str = "") -> Dict[str, Any]:
    """Log a one-line summary of current process resources and return the snapshot dict."""
    snapshot = get_resource_snapshot()
    tag_prefix = f"[{tag}] " if tag else ""

    fd_str = (
        f"{snapshot['open_fds']}/{snapshot['soft_limit']}"
        if snapshot["open_fds"] is not None and snapshot["soft_limit"] is not None
        else f"{snapshot['open_fds'] or 'N/A'}"
    )
    if snapshot.get("fd_utilization_pct") is not None:
        fd_str += f" ({snapshot['fd_utilization_pct']}%)"

    mem_str = f"{snapshot['memory_rss_mb']} MB" if snapshot["memory_rss_mb"] is not None else "N/A"

    log(
        f"[resource] {tag_prefix}FDs: {fd_str} | "
        f"Chrome: {snapshot['chrome_processes']}, "
        f"ChromeDriver: {snapshot['chromedriver_processes']}, "
        f"Zombies: {snapshot['zombie_processes']} | "
        f"RSS: {mem_str}"
    )
    return snapshot


def is_resource_exhaustion_exception(exc: BaseException) -> bool:
    """Return True if exc is an OS open file exhaustion error (EMFILE / ENFILE / Errno 24)."""
    if isinstance(exc, OSError):
        if exc.errno in (errno.EMFILE, errno.ENFILE):
            return True

    exc_msg = str(exc).lower()
    return "too many open files" in exc_msg or "[errno 24]" in exc_msg or "emfile" in exc_msg


def report_resource_exhaustion(exc: BaseException, context: Optional[Dict[str, Any]] = None) -> bool:
    """Report a resource-exhaustion event to Honeybadger with rate limiting.

    Never sends duplicate alerts more frequently than _HB_REPORT_MIN_INTERVAL_SECONDS (15 minutes).
    Returns True if a notification was actually dispatched.
    """
    global _LAST_HB_REPORT_TIME
    now = time.time()
    if (now - _LAST_HB_REPORT_TIME) < _HB_REPORT_MIN_INTERVAL_SECONDS:
        log(
            f"[resource] Skipping duplicate Honeybadger alert for resource exhaustion "
            f"({int(now - _LAST_HB_REPORT_TIME)}s since last report, min interval: {_HB_REPORT_MIN_INTERVAL_SECONDS}s)"
        )
        return False

    snapshot = get_resource_snapshot()
    merged_context: Dict[str, Any] = {
        "component": "browser_resource_monitor",
        "open_fds": snapshot.get("open_fds"),
        "soft_limit": snapshot.get("soft_limit"),
        "hard_limit": snapshot.get("hard_limit"),
        "fd_utilization_pct": snapshot.get("fd_utilization_pct"),
        "chrome_processes": snapshot.get("chrome_processes"),
        "chromedriver_processes": snapshot.get("chromedriver_processes"),
        "zombie_processes": snapshot.get("zombie_processes"),
        "memory_rss_mb": snapshot.get("memory_rss_mb"),
    }
    if context:
        merged_context.update(context)

    try:
        from scraper.error_reporting import notify_exception

        sent = notify_exception(exc, context=merged_context)
        if sent:
            _LAST_HB_REPORT_TIME = now
            log("[resource] Reported resource exhaustion incident to Honeybadger")
        return sent
    except Exception as notify_err:
        log(f"[resource] Failed to dispatch Honeybadger notification: {notify_err}")
        return False


def emergency_resource_cleanup() -> None:
    """Force garbage collection and cycle unreferenced Python file descriptors, sockets, and dead child processes."""
    log("[resource] Performing emergency resource cleanup (gc.collect + reap zombies)...")
    try:
        from scraper.browser import reap_zombie_children

        reap_zombie_children()
    except Exception:
        pass
    gc.collect()
