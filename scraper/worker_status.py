# scraper/worker_status.py
"""Cross-process visibility for the worker (scraper loop).

`scraper.state.health_state` and `scraper.runtime_state.runtime_state` are
in-memory, per-process singletons. That's fine as long as the web server and
the scraper loop run in the same OS process (the historical default here),
but once they're split into two supervised processes on the same Fly
Machine (see README's "Process split" section), the web process's own copy
of that state never gets mutated -- only the worker process's does.

Rather than adding a new piece of infrastructure (Redis, a message queue,
etc.) to bridge that gap, this module publishes small, best-effort files on
the same data volume the SQLite DB already lives on: one JSON file per
in-memory state object, plus a small rotating text file for the live log
tail shown on the dashboard. The worker process writes; the web process
reads. Both processes fall back to their own in-memory state if a file is
missing or unreadable, so this degrades gracefully whether the app is
split into two processes, run as a single process (local dev), or under
test.

All functions here are best-effort: a failure to read or write one of
these files must never raise into the caller (health/log reporting is
diagnostic, not load-bearing).
"""
import json
import os
import tempfile

_LOG_FILENAME = "worker_activity.log"
_LOG_TRIM_THRESHOLD_BYTES = 256 * 1024  # trim once the file crosses this size
_LOG_TRIM_KEEP_LINES = 500


def _status_dir() -> str:
    from scraper.config import get_settings

    db_path = get_settings().DB_PATH
    return os.path.dirname(os.path.abspath(db_path)) or "."


def _path_for(filename: str) -> str:
    return os.path.join(_status_dir(), filename)


def write_json(filename: str, data: dict) -> None:
    """Atomically overwrite `filename` (in the shared status directory) with
    `data` as JSON. Best-effort: swallows all errors."""
    try:
        directory = _status_dir()
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".worker_status_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
            os.replace(tmp_path, _path_for(filename))
        except Exception:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    except Exception:
        pass


def read_json(filename: str) -> dict:
    """Best-effort read of a JSON file written by `write_json`. Returns `{}`
    if the file is missing, unreadable, or not valid JSON."""
    try:
        with open(_path_for(filename), "r") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def append_log_line(line: str) -> None:
    """Append one line to the shared worker activity log, trimming it back
    down to `_LOG_TRIM_KEEP_LINES` once it grows past a size threshold.
    Best-effort: swallows all errors."""
    try:
        path = _path_for(_LOG_FILENAME)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "a") as f:
            f.write(line + "\n")
        if os.path.getsize(path) > _LOG_TRIM_THRESHOLD_BYTES:
            _trim_log_file(path)
    except Exception:
        pass


def _trim_log_file(path: str) -> None:
    try:
        with open(path, "r") as f:
            lines = f.readlines()
        if len(lines) > _LOG_TRIM_KEEP_LINES:
            with open(path, "w") as f:
                f.writelines(lines[-_LOG_TRIM_KEEP_LINES:])
    except Exception:
        pass


def read_log_tail(max_lines: int) -> list[str]:
    """Best-effort read of the last `max_lines` lines of the shared worker
    activity log. Returns `[]` if the file is missing or unreadable."""
    try:
        with open(_path_for(_LOG_FILENAME), "r") as f:
            lines = f.readlines()
        return [line.rstrip("\n") for line in lines[-max_lines:]]
    except Exception:
        return []


def clear_log() -> None:
    """Best-effort truncation of the shared worker activity log."""
    try:
        path = _path_for(_LOG_FILENAME)
        with open(path, "w"):
            pass
    except Exception:
        pass
