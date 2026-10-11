# app/services/notification_test.py
"""Logic backing the "send test notification" dashboard action.

Kept separate from app/routers/settings.py so the router module only deals
with HTTP concerns (request parsing, status codes) while this module owns the
actual provider-specific dispatch logic.
"""

import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from fastapi import HTTPException

TEST_MESSAGE = (
    "This is a test notification from your Facebook Watcher Control Center! "
    "If you are reading this, your notification pipeline is configured correctly."
)
TEST_SUBJECT = "Test Notification Alert"


def send_test_notification(
    notification_provider: str,
    smtp_server: str,
    smtp_port: int,
    smtp_user: str,
    alert_recipient: str,
    pushover_user_key: str,
    pushover_app_key: str,
) -> dict:
    from scraper.notifications import get_smtp_password_from_env

    smtp_password = get_smtp_password_from_env()

    provider_clean = notification_provider.strip().lower()
    if provider_clean == "none":
        return {"status": "success", "message": "Notification provider is set to None. No alert sent."}

    if provider_clean == "pushover":
        return _send_test_pushover(pushover_user_key, pushover_app_key)

    if provider_clean == "email":
        return _send_test_email(smtp_server, smtp_port, smtp_user, alert_recipient, smtp_password)

    raise HTTPException(status_code=400, detail=f"Invalid notification provider: {notification_provider}")


def _send_test_pushover(pushover_user_key: str, pushover_app_key: str) -> dict:
    from scraper.pushover import send_pushover_message

    if not pushover_user_key.strip() or not pushover_app_key.strip():
        raise HTTPException(status_code=400, detail="Pushover User Key and Application Key are required")

    success, err_msg = send_pushover_message(
        user_key=pushover_user_key.strip(),
        app_key=pushover_app_key.strip(),
        message=TEST_MESSAGE,
        title=TEST_SUBJECT,
    )
    if not success:
        raise HTTPException(status_code=400, detail=f"Pushover failed: {err_msg}")
    return {"status": "success", "message": "Pushover test alert sent successfully!"}


def _send_test_email(
    smtp_server: str, smtp_port: int, smtp_user: str, alert_recipient: str, smtp_password: str
) -> dict:
    if not smtp_server.strip() or not smtp_user.strip() or not alert_recipient.strip():
        raise HTTPException(status_code=400, detail="SMTP Server, User, and Recipient are required")
    if not smtp_password:
        raise HTTPException(status_code=400, detail="SMTP Password is not configured in the environment (.env)")

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"🔔 [FB Watcher] {TEST_SUBJECT}"
        msg["From"] = smtp_user.strip()
        msg["To"] = alert_recipient.strip()

        html_body = f"""
        <html>
        <body style="font-family: sans-serif; padding: 20px; background-color: #f4f4f4;">
          <div style="max-width: 600px; margin: auto; background: white; padding: 20px; border-radius: 8px;">
            <h2>Test Notification</h2>
            <p>{TEST_MESSAGE}</p>
          </div>
        </body>
        </html>
        """
        msg.attach(MIMEText(TEST_MESSAGE, "plain"))
        msg.attach(MIMEText(html_body, "html"))

        with smtplib.SMTP(smtp_server.strip(), smtp_port) as server:
            server.starttls()
            server.login(smtp_user.strip(), smtp_password)
            server.sendmail(smtp_user.strip(), [alert_recipient.strip()], msg.as_string())

        return {"status": "success", "message": "SMTP Email test alert sent successfully!"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"SMTP Email failed: {str(e)}")
