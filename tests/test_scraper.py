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
