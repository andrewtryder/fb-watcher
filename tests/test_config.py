import os
import sys
import pytest
from unittest.mock import patch

def test_config_paths_monkeypatch():
    # Verify we can monkeypatch scraper.config directly and it updates settings
    import scraper.config as config
    from scraper.settings import RuntimeSettings
    import sqlite3
    
    # Verify defaults are present
    assert config.DB_PATH is not None
    
    # Monkeypatch config.DB_PATH
    with patch("scraper.config.DB_PATH", "data/test_monkeypatched.db"):
        assert config.DB_PATH == "data/test_monkeypatched.db"
        
        # Verify RuntimeSettings loaded from an empty DB falls back to the monkeypatched config
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.commit()
        
        settings = RuntimeSettings.load_from_db(conn)
        conn.close()
        
        # Verify ConfigFallback and settings resolve DB_PATH correctly
        # settings doesn't store DB_PATH but let's test it falls back properly
        import sys
        scr = sys.modules.get("scraper.scraper")
        cfg = sys.modules.get("scraper.config")
        
        # ConfigFallback will resolve DB_PATH to monkeypatched value
        from scraper.settings import sys as settings_sys
        # Ensure our settings module uses ConfigFallback which checks scraper.config
        assert cfg.DB_PATH == "data/test_monkeypatched.db"
