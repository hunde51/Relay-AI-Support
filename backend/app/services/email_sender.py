"""Simple email sender for transactional emails (invitations, notifications)."""
from __future__ import annotations

import logging
import smtplib
from email.mime.text import MIMEText

from app.core.config import settings

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, html_body: str) -> bool:
    """Send an email via SMTP. Returns True if sent successfully, False otherwise.

    In development, logs the email instead of sending.
    """
    smtp_host = getattr(settings, "SMTP_HOST", "")
    smtp_port = getattr(settings, "SMTP_PORT", 587)
    smtp_user = getattr(settings, "SMTP_USER", "")
    smtp_password = getattr(settings, "SMTP_PASSWORD", "")
    email_from = getattr(settings, "EMAIL_FROM", "noreply@relayai.io")

    if not smtp_host:
        # The body is never logged: invitation and reset emails carry raw
        # single-use tokens, which must not reach application logs.
        logger.info(
            "[DEV EMAIL] To: %s | Subject: %s | Body: <%d chars, not logged>",
            to,
            subject,
            len(html_body),
        )
        return True

    msg = MIMEText(html_body, "html")
    msg["Subject"] = subject
    msg["From"] = email_from
    msg["To"] = to

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            if smtp_user:
                server.login(smtp_user, smtp_password)
            server.send_message(msg)
        logger.info("Email sent to %s: %s", to, subject)
        return True
    except Exception as e:
        logger.error("Failed to send email to %s: %s", to, e)
        return False


def is_email_configured() -> bool:
    """Return True when SMTP delivery is configured."""
    return bool(getattr(settings, "SMTP_HOST", ""))


def send_password_reset_email(to: str, reset_link: str) -> bool:
    """Send a password reset email via configured SMTP.

    Never logs the reset token or reset link. Returns False if SMTP is not
    configured or delivery fails.
    """
    smtp_host = getattr(settings, "SMTP_HOST", "")
    if not smtp_host:
        return False

    smtp_port = getattr(settings, "SMTP_PORT", 587)
    smtp_user = getattr(settings, "SMTP_USER", "")
    smtp_password = getattr(settings, "SMTP_PASSWORD", "")
    email_from = getattr(settings, "EMAIL_FROM", "noreply@relayai.io")

    subject = "Reset your RelayAI password"
    html_body = f"""
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 560px; margin: 0 auto; padding: 24px; color: #191919;">
  <div style="border: 1px solid #e6e3dd; border-radius: 10px; padding: 32px; background: #ffffff;">
    <h1 style="font-size: 20px; margin: 0 0 12px;">Reset your password</h1>
    <p style="color: #696969; font-size: 14px; line-height: 1.6;">
      We received a request to reset your RelayAI account password. Use the link below within 30 minutes to choose a new password.
    </p>
    <a href="{reset_link}"
       style="display: inline-block; margin-top: 16px; padding: 11px 20px;
              background-color: #9C3D32; color: #fff; text-decoration: none;
              border-radius: 6px; font-size: 14px; font-weight: 500;">
      Reset password
    </a>
    <p style="color: #696969; font-size: 12px; margin-top: 24px;">
      If you did not request a password reset, you can safely ignore this message.
    </p>
  </div>
</body>
</html>"""

    msg = MIMEText(html_body, "html")
    msg["Subject"] = subject
    msg["From"] = email_from
    msg["To"] = to

    try:
        with smtplib.SMTP(smtp_host, smtp_port) as server:
            server.starttls()
            if smtp_user:
                server.login(smtp_user, smtp_password)
            server.send_message(msg)
        logger.info("Password reset email dispatched")
        return True
    except Exception:
        logger.error("Failed to dispatch password reset email")
        return False


def send_invitation_email(
    to: str,
    org_name: str,
    inviter_name: str,
    role: str,
    plain_token: str,
    base_url: str | None = None,
) -> bool:
    """Send an invitation email with an acceptance link."""
    if base_url is None:
        base_url = getattr(settings, "APP_BASE_URL", "http://localhost:8000")
    accept_link = f"{base_url.rstrip('/')}/accept-invite?token={plain_token}"

    subject = f"You've been invited to join {org_name} on RelayAI"
    html_body = f"""
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 560px; margin: 0 auto; padding: 24px;">
  <div style="border: 1px solid #e5e7eb; border-radius: 12px; padding: 32px;">
    <h1 style="font-size: 20px; margin: 0 0 8px;">You're invited to {org_name}</h1>
    <p style="color: #6b7280; font-size: 14px; line-height: 1.5;">
      {inviter_name} has invited you to join <strong>{org_name}</strong> on RelayAI with the role of <strong>{role}</strong>.
    </p>
    <p style="color: #6b7280; font-size: 14px; line-height: 1.5;">
      Click the button below to set your password and get started.
    </p>
    <a href="{accept_link}"
       style="display: inline-block; margin-top: 16px; padding: 12px 24px;
              background-color: #6366f1; color: #fff; text-decoration: none;
              border-radius: 8px; font-size: 14px; font-weight: 600;">
      Accept Invitation
    </a>
    <p style="color: #9ca3af; font-size: 12px; margin-top: 24px;">
      This link expires in 7 days. If you didn't expect this invitation, you can safely ignore this email.
    </p>
  </div>
</body>
</html>"""
    return send_email(to, subject, html_body)


# ── Team notifications (doc 18) ───────────────────────────────────────────────

def _simple_html(title: str, paragraphs: list[str], link: tuple[str, str] | None = None) -> str:
    from html import escape

    body = "".join(f"<p>{escape(p)}</p>" for p in paragraphs)
    if link:
        body += f'<p><a href="{escape(link[1], quote=True)}">{escape(link[0])}</a></p>'
    return (
        "<!DOCTYPE html><html><body style=\"font-family: -apple-system, BlinkMacSystemFont, "
        "'Segoe UI', Roboto, sans-serif; max-width: 560px; margin: 0 auto; padding: 24px;\">"
        f"<h2>{escape(title)}</h2>{body}</body></html>"
    )


def send_member_reactivated_email(to: str, org_name: str, actor_name: str, reset_link: str | None = None) -> bool:
    """Tell a member their access was restored; with a reset link when a new password is required."""
    paragraphs = [f"{actor_name} restored your access to {org_name} on RelayAI."]
    if reset_link:
        paragraphs.append("Before you can sign in again you need to choose a new password. "
                          "This link works once and expires in 24 hours.")
        return send_email(to, f"Your access to {org_name} was restored",
                          _simple_html("Your access was restored", paragraphs, ("Choose a new password", reset_link)))
    paragraphs.append("You can sign in with your existing password.")
    return send_email(to, f"Your access to {org_name} was restored",
                      _simple_html("Your access was restored", paragraphs))


def send_ownership_changed_email(to: str, org_name: str, new_owner_name: str, *, is_new_owner: bool) -> bool:
    """Notify the previous and the new owner of an ownership change."""
    if is_new_owner:
        paragraphs = [f"You are now the owner of {org_name} on RelayAI.",
                      "As owner you manage admins, company limits and the closure of the organization."]
    else:
        paragraphs = [f"{new_owner_name} is now the owner of {org_name} on RelayAI.",
                      "You remain an admin of the organization."]
    return send_email(to, f"Ownership of {org_name} changed", _simple_html("Ownership changed", paragraphs))


def send_billing_notice_email(to: str, org_name: str, subject: str, body: str, link: tuple[str, str] | None = None) -> bool:
    """Billing and usage notices (doc 19): limit alerts, grace period, plan changes."""
    return send_email(to, f"{subject} — {org_name}", _simple_html(subject, [body], link))


def send_platform_notice_email(to: str, subject: str, paragraphs: list[str],
                               link: tuple[str, str] | None = None) -> bool:
    """Doc 20: platform notices — admin invitations, approval requests, account suspension,
    closure, recovery actions. Never carries an internal reason."""
    return send_email(to, subject, _simple_html(subject, paragraphs, link))
