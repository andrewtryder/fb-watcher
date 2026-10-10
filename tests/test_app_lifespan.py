"""Covers the RUN_WORKER_IN_WEB_PROCESS toggle in app/main.py's lifespan:
when true (the default, single-process/local-dev behavior), the web
process should start/stop the in-thread scraper loop itself; when false
(the split-process production setup -- see README's "Process split"
section), it must not, since worker.py is expected to run the loop as its
own OS process instead.
"""

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from scraper.config import override_settings


@pytest.fixture
def app_with_isolated_db(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db"), TARGET_URLS=[], TARGET_URL=None):
        import app.main as app_main

        yield app_main


def test_lifespan_starts_worker_thread_when_run_worker_in_web_process_true(app_with_isolated_db):
    app_main = app_with_isolated_db
    with override_settings(RUN_WORKER_IN_WEB_PROCESS=True):
        with (
            patch.object(app_main.scraper_runner, "start") as mock_start,
            patch.object(app_main.scraper_runner, "stop") as mock_stop,
        ):
            with TestClient(app_main.app):
                mock_start.assert_called_once()
            mock_stop.assert_called_once()


def test_lifespan_does_not_start_worker_thread_when_run_worker_in_web_process_false(app_with_isolated_db):
    app_main = app_with_isolated_db
    with override_settings(RUN_WORKER_IN_WEB_PROCESS=False):
        with (
            patch.object(app_main.scraper_runner, "start") as mock_start,
            patch.object(app_main.scraper_runner, "stop") as mock_stop,
        ):
            with TestClient(app_main.app):
                mock_start.assert_not_called()
            mock_stop.assert_not_called()
