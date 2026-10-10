from unittest.mock import MagicMock, patch

import pytest

from scraper.jobs import main_loop


class LoopStop(Exception):
    pass


@pytest.fixture(autouse=True)
def reset_group_breakers():
    import scraper.resilience as res

    res._group_breakers.clear()
    yield
    res._group_breakers.clear()


@pytest.fixture
def temp_db_conn(tmp_path, monkeypatch):
    import scraper.scraper as scr
    from scraper.config import get_settings

    db_path = str(tmp_path / "main_loop.db")
    monkeypatch.setattr(get_settings(), "DB_PATH", db_path)
    monkeypatch.setattr(get_settings(), "TARGET_URLS", [])
    conn = scr.init_db()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO groups (name, url, created_at) VALUES (?, ?, ?)",
        ("Test Group", "https://m.facebook.com/groups/test", "2026-07-04T00:00:00Z"),
    )
    cur.execute(
        "INSERT INTO keywords (word, created_at) VALUES (?, ?)",
        ("chair", "2026-07-04T00:00:00Z"),
    )
    conn.commit()
    return conn


@patch("scraper.jobs.get_next_sleep_seconds", return_value=999)
@patch("scraper.jobs.get_group_breaker")
@patch("scraper.jobs.session_breaker")
@patch("scraper.jobs.cleanup_temp_files")
@patch("scraper.jobs.prune_old_posts")
@patch("scraper.jobs.verify_matched_links_validity")
@patch("scraper.jobs.ensure_driver")
@patch("scraper.jobs.scrape_once")
@patch("scraper.jobs.init_db")
@patch("scraper.jobs.time.sleep")
def test_main_loop_continues_after_group_error(
    mock_sleep,
    mock_init_db,
    mock_scrape_once,
    mock_ensure_driver,
    _verify,
    _prune,
    _cleanup,
    _session_breaker,
    mock_get_group_breaker,
    _next_sleep,
    temp_db_conn,
):
    _session_breaker.allow_execution.return_value = True
    group_breaker = MagicMock()
    group_breaker.allow_execution.return_value = True
    mock_get_group_breaker.return_value = group_breaker
    mock_init_db.return_value = temp_db_conn
    mock_ensure_driver.return_value = MagicMock()
    mock_scrape_once.side_effect = [RuntimeError("group scrape failed"), None]

    cycle_sleeps = []

    def stop_after_two_cycle_sleeps(seconds):
        if seconds == 999:
            cycle_sleeps.append(seconds)
            if len(cycle_sleeps) >= 2:
                raise LoopStop()

    mock_sleep.side_effect = stop_after_two_cycle_sleeps

    with pytest.raises(LoopStop):
        main_loop()

    assert mock_scrape_once.call_count == 2
    assert len(cycle_sleeps) >= 2


@patch("scraper.jobs.cleanup_temp_files")
@patch("scraper.jobs.prune_old_posts")
@patch("scraper.jobs.dispatch_pending_alerts")
@patch("scraper.jobs.init_db")
@patch("scraper.jobs.time.sleep")
def test_main_loop_dispatches_pending_alerts_on_startup(
    mock_sleep,
    mock_init_db,
    mock_dispatch,
    _prune,
    _cleanup,
    temp_db_conn,
):
    mock_init_db.return_value = temp_db_conn

    def stop_immediately(_seconds):
        raise LoopStop()

    mock_sleep.side_effect = stop_immediately

    with pytest.raises(LoopStop):
        main_loop()

    mock_dispatch.assert_called()
    assert mock_dispatch.call_args[0][0] is temp_db_conn


@patch("scraper.jobs.cleanup_temp_files")
@patch("scraper.jobs.prune_old_posts")
@patch("scraper.jobs.load_db_keywords", side_effect=RuntimeError("db boom"))
@patch("scraper.jobs.init_db")
@patch("scraper.jobs.time.sleep")
def test_main_loop_continues_after_cycle_error(
    mock_sleep,
    mock_init_db,
    _keywords,
    _prune,
    _cleanup,
    temp_db_conn,
):
    mock_init_db.return_value = temp_db_conn

    def stop_after_one_cycle(_seconds):
        raise LoopStop()

    mock_sleep.side_effect = stop_after_one_cycle

    with pytest.raises(LoopStop):
        main_loop()

    mock_sleep.assert_called_once()
