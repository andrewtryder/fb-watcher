# scraper/notifications.py
import os
import base64
import smtplib
import datetime as dt
from dataclasses import dataclass
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.mime.image import MIMEImage
import html as html_module

from scraper.logging import log, log_event
from scraper.db import set_setting
from scraper.resilience import smtp_breaker
from scraper.state import health_state
from scraper.blob_store import load_post_screenshot_base64
from scraper.post_identity import is_post_permalink

POST_URL_TITLE = "View Facebook Post"
GROUP_URL_TITLE = "Open Facebook Group"


@dataclass(frozen=True)
class NotificationResult:
    """Outcome of a single send_alert() dispatch attempt.

    `sent` is the only field callers should use to decide whether it is safe
    to mark a post/alert as delivered — never infer success from the absence
    of an exception.
    """

    sent: bool
    provider: str
    reason: str | None = None


def get_smtp_server() -> str:
    from scraper.config import get_settings

    return get_settings().SMTP_SERVER


def get_smtp_port() -> int:
    from scraper.config import get_settings

    return get_settings().SMTP_PORT


def get_smtp_user() -> str:
    from scraper.config import get_settings

    return get_settings().SMTP_USER


def get_smtp_password() -> str:
    # Deprecated default, fallback to get_smtp_password_from_env
    return get_smtp_password_from_env()


def get_smtp_password_from_env() -> str:
    return os.getenv("SMTP_PASSWORD", "").strip("'\"").strip()


def get_alert_recipient() -> str:
    from scraper.config import get_settings

    return get_settings().ALERT_RECIPIENT


def send_alert(
    conn,
    alert_type: str,
    message: str,
    subject_prefix: str = "",
    screenshot_base64: str = None,
    post_url: str = None,
    post_url_label: str = POST_URL_TITLE,
    author: str = None,
    keyword: str = None,
    body_snippet: str = None,
    post_text: str = None,
    match_rationale: str = None,
    images_base64: list[str] = None,
) -> NotificationResult:
    log(f"🔔 [ALERT] [{alert_type.upper()}] {message}")

    from scraper.settings import RuntimeSettings

    settings = RuntimeSettings.load_from_db(conn)

    provider = settings.notification_provider
    if provider == "none":
        log("[alert] Notification provider is set to 'none'. Skipping alert dispatch.")
        return NotificationResult(sent=False, provider="none", reason="Notification provider is disabled")

    if provider == "pushover":
        from scraper.pushover import send_pushover_message

        user_key = settings.pushover_user_key
        app_key = settings.pushover_app_key
        if not user_key or not app_key:
            log("[alert] Pushover credentials not configured, skipping Pushover dispatch.")
            return NotificationResult(sent=False, provider="pushover", reason="Pushover credentials not configured")

        title = (
            f'[{subject_prefix or "FB Watcher"}] Match: "{keyword}" — by {author}'
            if (keyword and author)
            else (
                f"[{subject_prefix}] ALERT: {alert_type.upper()}" if subject_prefix else f"ALERT: {alert_type.upper()}"
            )
        )
        resolved_screenshot = screenshot_base64
        if not resolved_screenshot and images_base64:
            resolved_screenshot = images_base64[0]

        success, err_msg = send_pushover_message(
            user_key=user_key,
            app_key=app_key,
            message=message,
            title=title,
            url=post_url,
            url_title=post_url_label,
            screenshot_base64=resolved_screenshot,
        )
        if success:
            now_iso = dt.datetime.now(dt.UTC).isoformat()
            health_state.update(last_alert_sent_at=now_iso)
            set_setting(conn, "last_alert_sent_at", now_iso)
            return NotificationResult(sent=True, provider="pushover")
        else:
            log(f"[alert] Failed to send Pushover alert: {err_msg}")
            return NotificationResult(sent=False, provider="pushover", reason=err_msg)

    # Fallback/Default to Email (if provider is 'email')
    smtp_server = settings.smtp_server
    smtp_port = settings.smtp_port
    smtp_user = settings.smtp_user
    smtp_password = get_smtp_password_from_env()
    alert_recipient = settings.alert_recipient

    if not smtp_user or not smtp_password:
        log("[alert] SMTP credentials (user/password) not configured, skipping email dispatch.")
        return NotificationResult(
            sent=False, provider="email", reason="SMTP credentials (user/password) not configured"
        )

    # Check if SMTP circuit breaker is open
    if not smtp_breaker.allow_execution():
        log_event(
            "WARNING", "smtp", "smtp_breaker_active", "SMTP circuit breaker is OPEN. Skipping email alert dispatch."
        )
        return NotificationResult(sent=False, provider="email", reason="SMTP circuit breaker is open")

    try:
        if keyword and author:
            subject = f'\U0001f514 [{subject_prefix or "FB Watcher"}] Match: "{keyword}" \u2014 by {author}'
        elif subject_prefix:
            subject = f"[FB Watcher] ALERT: {alert_type.upper()} in {subject_prefix}"
        else:
            subject = f"[FB Watcher] ALERT: {alert_type.upper()}"

        msg = MIMEMultipart("related")
        msg["Subject"] = subject
        msg["From"] = smtp_user
        msg["To"] = alert_recipient

        # Build the HTML body
        open_btn_html = ""
        if post_url:
            escaped_label = html_module.escape(post_url_label)
            open_btn_html = f"""
            <div style="text-align:center; margin: 24px 0;">
              <a href="{post_url}" style="
                display: inline-block;
                background-color: #1877f2;
                color: #ffffff;
                font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif;
                font-size: 16px;
                font-weight: 700;
                text-decoration: none;
                padding: 14px 32px;
                border-radius: 8px;
                letter-spacing: 0.02em;
              ">&#128279; {escaped_label}</a>
            </div>"""

        meta_parts = []
        if author:
            meta_parts.append(f"<b>&#128100; {html_module.escape(author)}</b>")
        if keyword:
            meta_parts.append(f"Keyword: <b style='color:#7c3aed'>{html_module.escape(keyword)}</b>")

        display_post_text = post_text if post_text is not None else body_snippet
        if display_post_text and display_post_text.strip():
            post_text_html = f"""
            <p style="font-size:13px;color:#888;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.06em;">Post text</p>
            <blockquote style="
              border-left: 4px solid #7c3aed;
              margin: 0 0 20px;
              padding: 10px 16px;
              background: #f5f0ff;
              border-radius: 0 6px 6px 0;
              font-size: 15px;
              color: #333;
            ">{html_module.escape(display_post_text.strip())}</blockquote>"""
        else:
            post_text_html = """
            <p style="font-size:13px;color:#888;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.06em;">Post text</p>
            <blockquote style="
              border-left: 4px solid #ccc;
              margin: 0 0 20px;
              padding: 10px 16px;
              background: #f8f8f8;
              border-radius: 0 6px 6px 0;
              font-size: 15px;
              color: #888;
              font-style: italic;
            ">(No text on this post)</blockquote>"""

        match_html = ""
        if match_rationale:
            match_html = f"""
            <p style="font-size:13px;color:#888;margin:0 0 8px;text-transform:uppercase;letter-spacing:0.06em;">Why it matched</p>
            <div style="
              border-left: 4px solid #059669;
              margin: 0 0 20px;
              padding: 10px 16px;
              background: #ecfdf5;
              border-radius: 0 6px 6px 0;
              font-size: 14px;
              color: #065f46;
            ">{html_module.escape(match_rationale)}</div>"""
        elif body_snippet is None and not display_post_text:
            match_html = f"<p style='color:#444;font-size:15px;'>{html_module.escape(message)}</p>"

        inline_images = [img for img in (images_base64 or []) if img]
        if not inline_images and screenshot_base64:
            inline_images = [screenshot_base64]

        screenshot_html = ""
        if inline_images:
            img_tags = []
            for i, _ in enumerate(inline_images):
                label = f"Photo {i + 1}" if len(inline_images) > 1 else "Post photo"
                img_tags.append(
                    f'<img src="cid:post_image_{i}" alt="{label}" '
                    f'style="max-width:100%;border-radius:8px;border:1px solid #e0e0e0;display:block;margin-bottom:12px;"/>'
                )
            screenshot_html = f"""
            <p style="font-size:13px;color:#888;margin-top:8px;margin-bottom:8px;">
              Post photo{"s" if len(inline_images) > 1 else ""} ({len(inline_images)}):
            </p>
            {"".join(img_tags)}"""

        html_body = f"""
        <!DOCTYPE html>
        <html>
        <body style="margin:0;padding:24px;background:#f0f2f5;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;">
          <div style="max-width:600px;margin:0 auto;background:#fff;border-radius:12px;padding:32px;box-shadow:0 2px 8px rgba(0,0,0,0.08);">
            <div style="font-size:13px;color:#888;margin-bottom:4px;text-transform:uppercase;letter-spacing:0.08em;">FB Watcher &#128064; Keyword Match</div>
            <h1 style="margin:0 0 8px;font-size:22px;color:#1a1a1a;">{subject_prefix or "Match Found"}</h1>
            <p style="margin:0 0 16px;color:#555;font-size:14px;">{" &nbsp;&bull;&nbsp; ".join(meta_parts)}</p>
            <hr style="border:none;border-top:1px solid #eee;margin:0 0 20px;"/>
            {open_btn_html}
            {post_text_html}
            {match_html}
            {screenshot_html}
            <hr style="border:none;border-top:1px solid #eee;margin:24px 0 16px;"/>
            <p style="font-size:12px;color:#aaa;text-align:center;">FB Watcher &mdash; Automated Keyword Monitoring</p>
          </div>
        </body>
        </html>"""

        msg_alternative = MIMEMultipart("alternative")
        msg.attach(msg_alternative)
        msg_alternative.attach(MIMEText(message, "plain"))
        msg_alternative.attach(MIMEText(html_body, "html"))

        # Attach inline images
        for i, img_b64 in enumerate(inline_images):
            try:
                image_data = base64.b64decode(img_b64)
                filename = f"post_image_{i + 1}.jpg"
                msg_image = MIMEImage(image_data, name=filename)
                msg_image.add_header("Content-ID", f"<post_image_{i}>")
                msg_image.add_header("Content-Disposition", "inline", filename=filename)
                msg.attach(msg_image)
            except Exception as img_err:
                log(f"[alert] Failed to attach image #{i + 1}: {img_err}")

        # Send mail
        log_event(
            "INFO",
            "smtp",
            "smtp_send_start",
            f"Attempting to send SMTP alert via {smtp_server}:{smtp_port} to {alert_recipient}",
        )
        with smtplib.SMTP(smtp_server, smtp_port) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.sendmail(smtp_user, [alert_recipient], msg.as_string())

        log_event("INFO", "smtp", "smtp_send_success", f"Email dispatched successfully to {alert_recipient}")
        smtp_breaker.record_success()
        health_state.reset_failure("consecutive_smtp_failures")
        now_iso = dt.datetime.now(dt.UTC).isoformat()
        health_state.update(last_alert_sent_at=now_iso)
        set_setting(conn, "last_alert_sent_at", now_iso)
        return NotificationResult(sent=True, provider="email")

    except Exception as e:
        log_event("ERROR", "smtp", "smtp_send_failure", f"Failed to send email alert: {e}")
        smtp_breaker.record_failure(str(e))
        health_state.increment_failure("consecutive_smtp_failures")
        health_state.update(
            last_error_component="smtp", last_error_message=str(e), last_error_at=dt.datetime.now(dt.UTC).isoformat()
        )
        return NotificationResult(sent=False, provider="email", reason=str(e))


def dispatch_pending_alerts(conn, group_name: str | None = None) -> int:
    """Send alerts for matched posts that were committed with alert_sent=0."""
    cur = conn.cursor()
    if group_name:
        cur.execute(
            """
            SELECT id, author, body, url, matched_keyword, screenshot, screenshot_path, group_url
            FROM posts
            WHERE matched_keyword IS NOT NULL AND alert_sent = 0
              AND group_url IN (
                  SELECT url FROM groups WHERE name = ?
              )
            ORDER BY id
            """,
            (group_name,),
        )
    else:
        cur.execute(
            """
            SELECT id, author, body, url, matched_keyword, screenshot, screenshot_path, group_url
            FROM posts
            WHERE matched_keyword IS NOT NULL AND alert_sent = 0
            ORDER BY id
            """
        )

    rows = cur.fetchall()
    if not rows:
        return 0

    dispatched = 0
    for row_id, author, body, url, matched_keyword, legacy_screenshot_b64, screenshot_path, row_group_url in rows:
        screenshot_b64 = load_post_screenshot_base64(screenshot_path, legacy_screenshot_b64)
        subject_group = group_name
        if not subject_group and row_group_url:
            cur.execute("SELECT name FROM groups WHERE url = ? LIMIT 1", (row_group_url,))
            name_row = cur.fetchone()
            subject_group = name_row[0] if name_row else "FB Watcher"

        match_rationale = f'Keyword match in post text: "{matched_keyword}"'
        alert_images_b64 = [screenshot_b64] if screenshot_b64 else []

        # Only treat genuine post permalinks as the deep link. A group homepage
        # must never be labeled as a post URL.
        if url and is_post_permalink(url):
            navigation_url = url
            navigation_label = POST_URL_TITLE
            navigation_target = f"View post: {url}"
        elif row_group_url:
            navigation_url = row_group_url
            navigation_label = GROUP_URL_TITLE
            navigation_target = f"exact post link unavailable; open Facebook group instead: {row_group_url}"
        else:
            navigation_url = None
            navigation_label = GROUP_URL_TITLE
            navigation_target = "exact post link unavailable"

        try:
            result = send_alert(
                conn,
                "keyword_match",
                f"Keyword '{matched_keyword}' matched in post by {author} in group '{subject_group}' — {navigation_target}",
                subject_prefix=subject_group,
                screenshot_base64=screenshot_b64,
                post_url=navigation_url,
                post_url_label=navigation_label,
                author=author,
                keyword=matched_keyword,
                post_text=body,
                match_rationale=match_rationale,
                images_base64=alert_images_b64,
            )
        except Exception as e:
            log(f"[alert] Failed to dispatch pending alert for post id={row_id}: {e}")
            continue

        if result.sent:
            cur.execute("UPDATE posts SET alert_sent = 1 WHERE id = ?", (row_id,))
            dispatched += 1
        else:
            log(
                f"[alert] Alert not delivered for post id={row_id} "
                f"(provider={result.provider}, reason={result.reason}); leaving alert_sent=0 for retry."
            )

    if dispatched:
        conn.commit()
        log(f"[alert] Dispatched {dispatched} pending alert(s)")
    return dispatched
