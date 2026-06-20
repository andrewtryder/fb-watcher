import pytest
from scraper.scraper import find_matching_keyword, extract_post_id

def test_find_matching_keyword():
    keywords = ["baby clothes", " stroller", "toy"]
    
    # Matches case-insensitively
    assert find_matching_keyword("I have some baby clothes for sale", keywords) == "baby clothes"
    assert find_matching_keyword("Baby Clothes are great", keywords) == "baby clothes"
    
    # Matches substring spacing
    assert find_matching_keyword("A new stroller for sale", keywords) == " stroller"
    
    # Matches multiple keywords (returns first match in list order)
    assert find_matching_keyword("baby clothes and toy", keywords) == "baby clothes"
    
    # No match
    assert find_matching_keyword("looking for shoes", keywords) is None
    assert find_matching_keyword("", keywords) is None
    assert find_matching_keyword(None, keywords) is None
    assert find_matching_keyword("some text", []) is None

def test_extract_post_id():
    assert extract_post_id("https://m.facebook.com/groups/123/permalink/456789/?ref=share") == "456789"
    assert extract_post_id("https://www.facebook.com/groups/abc/posts/112233/?_rdr") == "112233"
    assert extract_post_id("https://m.facebook.com/story.php?story_fbid=556677&id=8899") == "556677"
    assert extract_post_id(None) is None
    assert extract_post_id("https://google.com") is None

def test_canonicalize_url():
    from scraper.scraper import canonicalize_url
    
    # story.php keeping and sorting story_fbid and id
    assert canonicalize_url("https://m.facebook.com/story.php?story_fbid=556677&id=8899&mibextid=123") == "https://m.facebook.com/story.php?id=8899&story_fbid=556677"
    assert canonicalize_url("https://m.facebook.com/story.php?id=8899&story_fbid=556677") == "https://m.facebook.com/story.php?id=8899&story_fbid=556677"
    
    # permalinks stripping all parameters
    assert canonicalize_url("https://m.facebook.com/groups/123/permalink/456789/?ref=share&mibextid=123") == "https://m.facebook.com/groups/123/permalink/456789/"
    
    # share links stripping all parameters
    assert canonicalize_url("https://www.facebook.com/share/p/18aL9e94t2/?mibextid=NSMWBT") == "https://www.facebook.com/share/p/18aL9e94t2/"
    
    # handles None/empty
    assert canonicalize_url(None) is None

def test_make_post_signature_time_agnostic():
    from scraper.scraper import make_post_signature
    
    sig1 = make_post_signature("Alice", "6h ago", "Selling treadmill")
    sig2 = make_post_signature("Alice", "Yesterday at 4:30 PM", "Selling treadmill")
    
    # Signatures must be identical regardless of the relative time text
    assert sig1 == sig2
    assert sig1 == "alice|selling treadmill"

def test_capture_element_screenshot_base64_resize():
    from unittest.mock import MagicMock
    from scraper.scraper import capture_element_screenshot_base64
    from PIL import Image
    import io
    import base64

    # Create a 800x600 dummy image in memory
    img = Image.new("RGB", (800, 600), color="blue")
    img_byte_arr = io.BytesIO()
    img.save(img_byte_arr, format="PNG")
    img_bytes = img_byte_arr.getvalue()

    # Mock the driver and element
    mock_driver = MagicMock()
    mock_element = MagicMock()
    mock_element.screenshot_as_png = img_bytes

    # Call function
    b64_res = capture_element_screenshot_base64(mock_driver, mock_element)
    assert b64_res is not None

    # Load resulting image from base64 and verify dimensions
    res_bytes = base64.b64decode(b64_res)
    res_img = Image.open(io.BytesIO(res_bytes))
    assert res_img.size[0] == 600
    assert res_img.size[1] == 450  # 600 * 600/800 = 450

def test_signature_db_migration(tmp_path):
    import sqlite3
    import scraper.scraper as scr
    from unittest.mock import patch

    db_file = tmp_path / "test_migration.db"
    
    # Connect and insert old signatures directly
    conn = sqlite3.connect(str(db_file))
    cur = conn.cursor()
    
    # Create target schema
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at   TEXT NOT NULL,
            author       TEXT,
            body         TEXT,
            url          TEXT,
            image_urls   TEXT,
            fb_post_id   TEXT,
            fb_post_time TEXT,
            signature    TEXT,
            group_url    TEXT,
            matched_keyword TEXT,
            alert_sent   INTEGER DEFAULT 0
        )
        """
    )
    
    # Insert old format signatures
    cur.execute(
        "INSERT INTO posts (created_at, signature) VALUES (?, ?)",
        ("2026-06-20", "sue ellston|6h ago|can anyone use this metal bar?")
    )
    cur.execute(
        "INSERT INTO posts (created_at, signature) VALUES (?, ?)",
        ("2026-06-20", "sarah beausoleil|Yesterday at 4:30 PM|iso stuff")
    )
    # Insert already migrated or unrelated signature format
    cur.execute(
        "INSERT INTO posts (created_at, signature) VALUES (?, ?)",
        ("2026-06-20", "unrelated_sig_without_pipes")
    )
    conn.commit()
    conn.close()

    # Now run init_db pointing to this database
    with patch("scraper.scraper.DB_PATH", str(db_file)), patch.dict("os.environ", {"TARGET_URLS": "", "TARGET_URL": ""}):
        migrated_conn = scr.init_db()
        migrated_cur = migrated_conn.cursor()
        
        migrated_cur.execute("SELECT id, signature FROM posts ORDER BY id")
        rows = migrated_cur.fetchall()
        
        # Row 1 should be migrated to 2-part
        assert rows[0][1] == "sue ellston|can anyone use this metal bar?"
        # Row 2 should be migrated to 2-part
        assert rows[1][1] == "sarah beausoleil|iso stuff"
        # Row 3 should be unchanged
        assert rows[2][1] == "unrelated_sig_without_pipes"
        migrated_conn.close()


