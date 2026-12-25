"""Simple email sender for transactional emails (invitations, notifications)."""
from __future__ import annotations

import logging
import smtplib
from email.mime.text import MIMEText
from html import escape

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)
RESEND_API_URL = "https://api.resend.com/emails"
RESEND_TIMEOUT_SECONDS = 10.0


def _email_from() -> str:
    return getattr(settings, "EMAIL_FROM", "") or "noreply@relayai.io"


def _send_via_resend(api_key: str, to: str, subject: str, html_body: str) -> bool:
    """Deliver through Resend's HTTP API. Never logs the body or the key."""
    try:
        resp = httpx.post(
            RESEND_API_URL,
            headers={"Authorization": f"Bearer {api_key}"},
            json={"from": _email_from(), "to": [to], "subject": subject, "html": html_body},
            timeout=RESEND_TIMEOUT_SECONDS,
        )
    except httpx.HTTPError as exc:
        logger.error("Resend request failed: %s", type(exc).__name__)
        return False
    if resp.status_code >= 400:
        # Resend's error body names the problem (unverified domain, test-mode
        # recipient …) and never echoes the key, so it is safe to log.
        logger.error("Resend rejected email (HTTP %s): %s", resp.status_code, resp.text[:300])
        return False
    logger.info("Email sent via Resend: %s", subject)
    return True


def _send_via_smtp(to: str, subject: str, html_body: str) -> bool:
    msg = MIMEText(html_body, "html")
    msg["Subject"] = subject
    msg["From"] = _email_from()
    msg["To"] = to
    smtp_user = getattr(settings, "SMTP_USER", "")
    try:
        with smtplib.SMTP(settings.SMTP_HOST, getattr(settings, "SMTP_PORT", 587)) as server:
            server.starttls()
            if smtp_user:
                server.login(smtp_user, getattr(settings, "SMTP_PASSWORD", ""))
            server.send_message(msg)
        logger.info("Email sent via SMTP: %s", subject)
        return True
    except Exception as e:
        logger.error("SMTP delivery failed: %s", type(e).__name__)
        return False


def send_email(to: str, subject: str, html_body: str) -> bool:
    """Send a transactional email. Returns True on success, False otherwise.

    Resend when RESEND_API_KEY is set, else SMTP when SMTP_HOST is set, else
    the email is only logged (development) and True is returned.
    """
    resend_key = getattr(settings, "RESEND_API_KEY", "")
    if resend_key:
        return _send_via_resend(resend_key, to, subject, html_body)
    if getattr(settings, "SMTP_HOST", ""):
        return _send_via_smtp(to, subject, html_body)
    # The body is never logged: invitation, reset and verification emails
    # carry raw single-use tokens, which must not reach application logs.
    logger.info(
        "[DEV EMAIL] To: %s | Subject: %s | Body: <%d chars, not logged>",
        to,
        subject,
        len(html_body),
    )
    return True


def is_email_configured() -> bool:
    """True when a real delivery provider (Resend or SMTP) is configured."""
    return bool(getattr(settings, "RESEND_API_KEY", "") or getattr(settings, "SMTP_HOST", ""))


def _action_email(title: str, intro: str, button: str, link: str, footer: str) -> str:
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 560px; margin: 0 auto; padding: 24px; color: #202522;">
  <div style="border: 1px solid #e5e5dc; border-radius: 10px; padding: 32px; background: #ffffff;">
    <h1 style="font-size: 20px; margin: 0 0 12px;">{escape(title)}</h1>
    <p style="color: #5b625d; font-size: 14px; line-height: 1.6;">{escape(intro)}</p>
    <a href="{escape(link, quote=True)}"
       style="display: inline-block; margin-top: 16px; padding: 11px 20px;
              background-color: #2f6a3f; color: #fff; text-decoration: none;
              border-radius: 6px; font-size: 14px; font-weight: 500;">
      {escape(button)}
    </a>
    <p style="color: #5b625d; font-size: 12px; margin-top: 24px;">{escape(footer)}</p>
  </div>
</body>
</html>"""


def send_password_reset_email(to: str, reset_link: str) -> bool:
    """Send a password reset email. Never logs the reset token or link.

    Returns False when no delivery provider is configured or delivery fails.
    """
    if not is_email_configured():
        return False
    return send_email(to, "Reset your RelayAI password", _action_email(
        "Reset your password",
        "We received a request to reset your RelayAI account password. "
        "Use the link below within 30 minutes to choose a new password.",
        "Reset password",
        reset_link,
        "If you did not request a password reset, you can safely ignore this message.",
    ))


def send_password_changed_email(to: str, name: str, reset_page: str) -> bool:
    """Security notice after a password reset: lets the real owner react if it was not them."""
    return send_email(to, "Your RelayAI password was changed", _action_email(
        "Your password was changed",
        f"Hi {name}, the password of your RelayAI account was just changed and every device "
        "was signed out. If you did this, there is nothing else to do.",
        "I did not change it",
        reset_page,
        "If you did not change your password, reset it again right away with the button above "
        "and contact your organization's admin.",
    ))


def send_verification_email(to: str, name: str, code: str, ttl_minutes: int = 15) -> bool:
    """Send the 6-digit email-verification code (signup and resend)."""
    html_body = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; max-width: 560px; margin: 0 auto; padding: 24px; color: #202522;">
  <div style="border: 1px solid #e5e5dc; border-radius: 10px; padding: 32px; background: #ffffff;">
    <h1 style="font-size: 20px; margin: 0 0 12px;">Confirm your email address</h1>
    <p style="color: #5b625d; font-size: 14px; line-height: 1.6;">
      Hi {escape(name)}, enter this code in RelayAI to finish creating your account.
    </p>
    <p style="margin: 24px 0; font-family: 'SFMono-Regular', Menlo, Consolas, monospace; font-size: 32px;
              font-weight: 600; letter-spacing: 8px; color: #202522; background: #f5f5ef;
              border: 1px solid #e5e5dc; border-radius: 8px; padding: 14px 0; text-align: center;">{escape(code)}</p>
    <p style="color: #5b625d; font-size: 12px; line-height: 1.6;">
      The code expires in {int(ttl_minutes)} minutes. Never share it with anyone; RelayAI will never ask you for it.
      If you did not sign up for RelayAI, you can ignore this message.
    </p>
  </div>
</body>
</html>"""
    return send_email(to, f"{code} is your RelayAI verification code", html_body)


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
        base_url = getattr(settings, "FRONTEND_URL", "http://localhost:5173")
    accept_link = f"{base_url.rstrip('/')}/accept-invite?token={plain_token}"

    # Subject is plain text; every value placed in the HTML is escaped, because
    # organization and member names are typed by customers.
    subject = f"You've been invited to join {org_name} on RelayAI"
    org_html, inviter_html, role_html = escape(org_name), escape(inviter_name), escape(role)
    link_html = escape(accept_link, quote=True)
    html_body = f"""
<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; max-width: 560px; margin: 0 auto; padding: 24px;">
  <div style="border: 1px solid #e5e7eb; border-radius: 12px; padding: 32px;">
    <h1 style="font-size: 20px; margin: 0 0 8px;">You're invited to {org_html}</h1>
    <p style="color: #6b7280; font-size: 14px; line-height: 1.5;">
      {inviter_html} has invited you to join <strong>{org_html}</strong> on RelayAI with the role of <strong>{role_html}</strong>.
    </p>
    <p style="color: #6b7280; font-size: 14px; line-height: 1.5;">
      Click the button below to set your password and get started.
    </p>
    <a href="{link_html}"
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
