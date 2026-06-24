# scraper/export_cookies.py
import json
import os
import undetected_chromedriver as uc

from scraper.fb_config import FACEBOOK_MOBILE_URL, MOBILE_USER_AGENT, get_chrome_major_version

PROFILE_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "chrome-profile")
)


def main():
    print(f"Using Chrome profile at: {PROFILE_DIR}")
    print(f"Using mobile URL: {FACEBOOK_MOBILE_URL}")
    print(f"Using mobile user agent: {MOBILE_USER_AGENT[:60]}...")

    options = uc.ChromeOptions()
    options.user_data_dir = PROFILE_DIR
    options.add_argument(f"--user-agent={MOBILE_USER_AGENT}")

    chrome_version = get_chrome_major_version()
    print("Launching headful Chrome to extract cookies...")
    driver = uc.Chrome(
        options=options,
        user_data_dir=PROFILE_DIR,
        headless=True,
        use_subprocess=True,
        version_main=chrome_version,
    )

    try:
        driver.get(FACEBOOK_MOBILE_URL)
        print("Navigated to Facebook mobile. Extracting cookies...")
        cookies = driver.get_cookies()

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
