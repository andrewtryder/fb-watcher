"""Unit tests for worker.py, the standalone scraper-loop process entrypoint
introduced for the web/worker process split (see README's "Process split"
section). Exercises the module's signal wiring and its delegation to
scraper.jobs.main_loop() without actually running a real scrape cycle.
"""

import signal
from unittest.mock import patch

import worker


def test_handle_shutdown_signal_sets_stop_event():
    worker._stop_event.clear()
    worker._handle_shutdown_signal(signal.SIGTERM, None)
    assert worker._stop_event.is_set()
    worker._stop_event.clear()


@patch("worker.main_loop")
def test_main_registers_signal_handlers_and_calls_main_loop(mock_main_loop):
    original_sigterm = signal.getsignal(signal.SIGTERM)
    original_sigint = signal.getsignal(signal.SIGINT)
    try:
        worker.main()
    finally:
        signal.signal(signal.SIGTERM, original_sigterm)
        signal.signal(signal.SIGINT, original_sigint)

    mock_main_loop.assert_called_once()
    assert mock_main_loop.call_args.kwargs["stop_event"] is worker._stop_event


@patch("worker.main_loop")
def test_sigterm_handler_is_wired_to_the_actual_signal(mock_main_loop):
    """After main() registers handlers, actually raising SIGTERM against
    this process must set the stop event -- catches accidentally wiring the
    handler to the wrong signal or forgetting to register it."""
    original_sigterm = signal.getsignal(signal.SIGTERM)
    try:
        worker._stop_event.clear()
        worker.main()
        import os

        os.kill(os.getpid(), signal.SIGTERM)
        assert worker._stop_event.is_set()
    finally:
        signal.signal(signal.SIGTERM, original_sigterm)
        worker._stop_event.clear()
