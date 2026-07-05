import pytest

from scraper.config import override_settings
from scraper.state import ThreadSafeHealthState, health_state


@pytest.fixture(autouse=True)
def isolate_worker_status_files(tmp_path):
    """Point the shared worker-status file (scraper/worker_status.py) at a
    per-test tmp dir so these tests don't touch the real dev `data/`
    directory or leak state between test runs."""
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        yield


def test_update_and_get_snapshot_roundtrip():
    health_state.update(last_error_component="scraper", last_error_message="boom")
    snapshot = health_state.get_snapshot()
    assert snapshot["last_error_component"] == "scraper"
    assert snapshot["last_error_message"] == "boom"


def test_increment_and_reset_failure():
    health_state.reset_failure("consecutive_cycle_failures")
    health_state.increment_failure("consecutive_cycle_failures")
    health_state.increment_failure("consecutive_cycle_failures")
    assert health_state.get_snapshot()["consecutive_cycle_failures"] == 2

    health_state.reset_failure("consecutive_cycle_failures")
    assert health_state.get_snapshot()["consecutive_cycle_failures"] == 0


def test_published_snapshot_visible_from_a_fresh_instance():
    """Simulate cross-process visibility: a brand new ThreadSafeHealthState
    (standing in for a separate web process that never calls update()
    itself) should still see the last state published by this one, via the
    shared worker_status file."""
    health_state.update(
        scraper_loop_alive=True,
        last_successful_group="Neighborhood Freebies",
    )

    fresh = ThreadSafeHealthState()
    snapshot = fresh.get_snapshot()
    assert snapshot["scraper_loop_alive"] is True
    assert snapshot["last_successful_group"] == "Neighborhood Freebies"


def test_get_snapshot_falls_back_to_local_state_when_nothing_published(monkeypatch):
    """If the shared status file can't be read at all (e.g. best-effort
    write failed, or nothing has been published yet), get_snapshot() must
    still return this process's own in-memory values instead of an empty
    dict."""
    from scraper import worker_status

    monkeypatch.setattr(worker_status, "read_json", lambda filename: {})

    health_state.update(last_successful_group="Local Only Group")
    snapshot = health_state.get_snapshot()
    assert snapshot["last_successful_group"] == "Local Only Group"
