# scraper/export_cookies.py
import os
import json
import re
import subprocess
import undetected_chromedriver as uc

PROFILE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "chrome-profile")
)

def get_chrome_major_version() -> int | None:
    try:
        # Check macOS path
        macos_path = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        if os.path.exists(macos_path):
            cmd = [macos_path, "--version"]
            out = subprocess.check_output(cmd).decode("utf-8").strip()
            m = re.search(r"Google Chrome (\d+)", out)
            if m:
                return int(m.group(1))
    except Exception:
        pass
    return None

def main():
    print(f"Using Chrome profile at: {PROFILE_DIR}")
    options = uc.ChromeOptions()
    options.user_data_dir = PROFILE_DIR
    
    chrome_version = get_chrome_major_version()
    print("Launching headful Chrome to extract cookies...")
    driver = uc.Chrome(
        options=options,
        user_data_dir=PROFILE_DIR,
        headless=True,  # We can run headless since the cookies are already in the profile!
        use_subprocess=True,
        version_main=chrome_version
    )
    
    try:
        driver.get("https://m.facebook.com/")
        print("Navigated to Facebook Mobile. Extracting cookies...")
        cookies = driver.get_cookies()
        
        # Filter for facebook.com cookies
        fb_cookies = [c for c in cookies if "facebook.com" in c.get("domain", "")]
        
        output_path = os.path.join(os.path.dirname(PROFILE_DIR), "cookies.json")
        with open(output_path, "w") as f:
            json.dump(fb_cookies, f, indent=2)
            
        print(f"Successfully exported {len(fb_cookies)} Facebook cookies to: {output_path}")
        for c in fb_cookies:
            print(f" - {c['name']}: {c['value'][:10]}...")
            
    finally:
        driver.quit()

if __name__ == "__main__":
    main()
