import threading

from scraper.runtime_state import runtime_state


def test_runtime_state_concurrent_log_buffer():
    runtime_state.clear_log_buffer()
    errors = []

    def writer(prefix: str):
        try:
            for i in range(50):
                runtime_state.append_log(f"{prefix}-{i}")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(f"t{idx}",)) for idx in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    buffer = runtime_state.get_log_buffer()
    assert len(buffer) <= 100
    assert len(buffer) > 0


def test_runtime_state_session_and_last_run():
    runtime_state.set_session_status("TESTING")
    runtime_state.set_last_run("2026-07-04T00:00:00+00:00")
    assert runtime_state.get_session_status() == "TESTING"
    assert runtime_state.get_last_run() == "2026-07-04T00:00:00+00:00"
