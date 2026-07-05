# supervisor.py
"""Minimal process supervisor for running the web (main.py) and worker
(worker.py) processes side by side inside a single container/Fly Machine.

This is a deliberate alternative to Fly's native "process groups" feature:
process groups provision a *separate Machine* per group, which would (a)
double compute billing and (b) not work here anyway, since the Fly volume
holding the SQLite DB and Chrome profile can only be attached to one
Machine at a time. Running two supervised OS processes from one entrypoint
keeps both on the single Machine/volume this app already uses -- see
README's "Process split" section for the full rationale.

Behavior:
- Starts both processes, forwards SIGTERM/SIGINT from the container runtime
  to both children so they can shut down gracefully.
- If the worker process exits (crash or otherwise), it is restarted after a
  short backoff -- the scraper loop already has its own internal per-cycle
  error handling/backoff (see scraper/jobs.py), so a worker process exit at
  all indicates something unexpected (e.g. an uncaught exception during
  startup, or the OS killing it for memory); restarting keeps the scraper
  running without taking the dashboard down.
- If the web process exits, the supervisor exits with that status code --
  there's no reason to keep the container alive with no web server, and
  Fly's health checks / restart policy take over from there.

Deliberately dependency-free (stdlib only) so it can start and report a
useful log line even if the `scraper`/`app` packages fail to import.
"""
import signal
import subprocess
import sys
import time

WEB_CMD = [sys.executable, "main.py"]
WORKER_CMD = [sys.executable, "worker.py"]
WORKER_RESTART_BACKOFF_SECONDS = 5
CHILD_SHUTDOWN_TIMEOUT_SECONDS = 30
POLL_INTERVAL_SECONDS = 1

_shutting_down = False


def _log(msg: str) -> None:
    print(f"[supervisor] {msg}", flush=True)


def _handle_shutdown_signal(signum, _frame):
    global _shutting_down
    _log(f"received signal {signum}; shutting down child processes")
    _shutting_down = True


def _terminate(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is None:
            try:
                proc.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass


def _wait_or_kill(procs: list[subprocess.Popen]) -> None:
    for proc in procs:
        if proc.poll() is not None:
            continue
        try:
            proc.wait(timeout=CHILD_SHUTDOWN_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            _log(f"pid={proc.pid} did not exit within {CHILD_SHUTDOWN_TIMEOUT_SECONDS}s; killing it")
            proc.kill()


def supervise(web_cmd: list[str], worker_cmd: list[str]) -> int:
    """Run `web_cmd` and `worker_cmd` as child processes until either the
    web process exits or a shutdown is requested via `_shutting_down`
    (flipped by `_handle_shutdown_signal`, normally wired to SIGTERM/SIGINT
    by `main()`). Returns the process's exit code. Split out from `main()`
    so tests can drive the supervision loop directly without needing to
    register real OS signal handlers (which only works on the main thread
    of the main interpreter)."""
    global _shutting_down
    _shutting_down = False

    web_proc = subprocess.Popen(web_cmd)
    _log(f"started web process (pid={web_proc.pid}): {' '.join(web_cmd)}")
    worker_proc = subprocess.Popen(worker_cmd)
    _log(f"started worker process (pid={worker_proc.pid}): {' '.join(worker_cmd)}")

    exit_code = 0
    try:
        while not _shutting_down:
            web_status = web_proc.poll()
            if web_status is not None:
                _log(f"web process exited with code {web_status}; shutting down")
                exit_code = web_status if web_status is not None else 1
                break

            worker_status = worker_proc.poll()
            if worker_status is not None:
                _log(f"worker process exited with code {worker_status}; "
                     f"restarting in {WORKER_RESTART_BACKOFF_SECONDS}s")
                time.sleep(WORKER_RESTART_BACKOFF_SECONDS)
                if _shutting_down:
                    break
                worker_proc = subprocess.Popen(worker_cmd)
                _log(f"worker process restarted (pid={worker_proc.pid})")

            time.sleep(POLL_INTERVAL_SECONDS)
    finally:
        _terminate([web_proc, worker_proc])
        _wait_or_kill([web_proc, worker_proc])

    return exit_code


def main() -> int:
    signal.signal(signal.SIGTERM, _handle_shutdown_signal)
    signal.signal(signal.SIGINT, _handle_shutdown_signal)
    return supervise(WEB_CMD, WORKER_CMD)


if __name__ == "__main__":
    sys.exit(main())
