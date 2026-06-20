# scraper/login_once.py
import os
import re
import time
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
        # Check standard Linux paths
        for binary in ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]:
            try:
                out = subprocess.check_output([binary, "--version"]).decode("utf-8").strip()
                m = re.search(r"(\d+)\.\d+\.\d+", out)
                if m:
                    return int(m.group(1))
            except Exception:
                continue
    except Exception:
        pass
    return None

def main():
    print(f"Creating/using Chrome profile at: {PROFILE_DIR}")
    
    options = uc.ChromeOptions()
    # Direct Chrome to use our local persistent profile directory
    options.user_data_dir = PROFILE_DIR
    
    # Disable notifications and media volume
    options.add_experimental_option('prefs', {
        'profile.default_content_setting_values.notifications': 2,
        'profile.password_manager_enabled': False,
        'credentials_enable_service': False
    })
    
    chrome_version = get_chrome_major_version()
    if chrome_version:
        print(f"Detected Chrome major version: {chrome_version}")
    else:
        print("Could not auto-detect Chrome version; letting undetected-chromedriver self-detect.")

    print("Launching headful Chrome using undetected-chromedriver...")
    driver = uc.Chrome(
        options=options,
        user_data_dir=PROFILE_DIR,
        headless=False,
        use_subprocess=True,
        version_main=chrome_version
    )
    
    try:
        driver.get("https://www.facebook.com/")
        print("\n=======================================================")
        print("Facebook page loaded.")
        print("Please log in manually in the opened Chrome browser window.")
        print("Complete 2FA if prompted.")
        print("Once you are logged in and see your feed, return to this")
        print("terminal and press Ctrl+C to close and save your session.")
        print("=======================================================\n")
        
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        print("\nClosing Chrome and saving session. Ready for scraper deployment!")
    finally:
        try:
            driver.quit()
        except Exception:
            pass

if __name__ == "__main__":
    main()
