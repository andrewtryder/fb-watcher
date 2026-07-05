import os

from scraper import worker_status
from scraper.config import override_settings


def test_write_and_read_json_roundtrip(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        worker_status.write_json("thing.json", {"a": 1, "b": "two"})
        assert worker_status.read_json("thing.json") == {"a": 1, "b": "two"}


def test_read_json_missing_file_returns_empty_dict(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        assert worker_status.read_json("does_not_exist.json") == {}


def test_read_json_corrupt_file_returns_empty_dict(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        os.makedirs(tmp_path, exist_ok=True)
        with open(tmp_path / "bad.json", "w") as f:
            f.write("{not valid json")
        assert worker_status.read_json("bad.json") == {}


def test_write_json_is_atomic_overwrite(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        worker_status.write_json("thing.json", {"v": 1})
        worker_status.write_json("thing.json", {"v": 2})
        assert worker_status.read_json("thing.json") == {"v": 2}
        # No leftover temp files.
        assert not [f for f in os.listdir(tmp_path) if f.startswith(".worker_status_")]


def test_append_and_read_log_tail(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        for i in range(5):
            worker_status.append_log_line(f"line-{i}")
        assert worker_status.read_log_tail(100) == [f"line-{i}" for i in range(5)]
        assert worker_status.read_log_tail(2) == ["line-3", "line-4"]


def test_read_log_tail_missing_file_returns_empty_list(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        assert worker_status.read_log_tail(100) == []


def test_clear_log_truncates_file(tmp_path):
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        worker_status.append_log_line("hello")
        assert worker_status.read_log_tail(10) == ["hello"]
        worker_status.clear_log()
        assert worker_status.read_log_tail(10) == []


def test_log_file_trims_once_over_size_threshold(tmp_path, monkeypatch):
    monkeypatch.setattr(worker_status, "_LOG_TRIM_THRESHOLD_BYTES", 50)
    monkeypatch.setattr(worker_status, "_LOG_TRIM_KEEP_LINES", 3)
    with override_settings(DB_PATH=str(tmp_path / "posts.db")):
        for i in range(20):
            worker_status.append_log_line(f"line-{i}")
        tail = worker_status.read_log_tail(100)
        assert len(tail) <= 3
        assert tail[-1] == "line-19"


def test_write_json_never_raises_when_directory_uncreatable(tmp_path):
    # Point DB_PATH's directory at a path that can't be created (its parent
    # is a file, not a directory), so os.makedirs() must fail internally.
    blocking_file = tmp_path / "not_a_dir"
    blocking_file.write_text("x")
    bad_dir = blocking_file / "nested"
    with override_settings(DB_PATH=str(bad_dir / "posts.db")):
        worker_status.write_json("thing.json", {"a": 1})  # must not raise
        assert worker_status.read_json("thing.json") == {}
        worker_status.append_log_line("hello")  # must not raise
        assert worker_status.read_log_tail(10) == []
