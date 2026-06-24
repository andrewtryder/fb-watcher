# scraper/login_once.py
import os
import time
import undetected_chromedriver as uc

from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version

PROFILE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "chrome-profile")
)


def main():
    print(f"Creating/using Chrome profile at: {PROFILE_DIR}")
    print(f"Using mobile URL: {FACEBOOK_MOBILE_URL}")
    print(f"Using mobile user agent: {MOBILE_USER_AGENT[:60]}...")

    options = uc.ChromeOptions()
    options.user_data_dir = PROFILE_DIR
    options.add_argument(f"--user-agent={MOBILE_USER_AGENT}")
    options.add_experimental_option(
        "prefs",
        {
            "profile.default_content_setting_values.notifications": 2,
            "profile.password_manager_enabled": False,
            "credentials_enable_service": False,
        },
    )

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
        version_main=chrome_version,
    )

    try:
        driver.get(FACEBOOK_MOBILE_URL)
        print("\n=======================================================")
        print("Facebook mobile page loaded (matches Fly scraper fingerprint).")
        print("Please log in manually in the opened Chrome browser window.")
        print("Complete any SMS or verification prompts if Facebook asks.")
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
