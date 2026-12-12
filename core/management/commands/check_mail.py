"""Find out why mail is not leaving the CRM. Prints what is set, then really tries the mail server.

Without --to nothing is sent: it only connects and logs in to the mail server and says where it fails. With --to a single
test message is sent to that address. The password is never printed.

    manage.py check_mail
    manage.py check_mail --to someone@example.com
"""

from __future__ import annotations

import smtplib
import socket
import ssl

from django.conf import settings
from django.core.management.base import BaseCommand


def _mask_user(name: str) -> str:
    if not name:
        return "(none)"
    return name if name.lower() == "apikey" else name[:2] + "***"      # SendGrid's user name "apikey" is not a secret


def explain_smtp_error(exc: Exception) -> str:
    """Plain words for the usual reasons mail fails. Never includes the password."""
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return ("The mail server refused the user name or password (SMTP %s). With SendGrid the user must be exactly 'apikey' and the "
                "password the API key; the key was probably revoked, expired, or pasted wrongly. Make a new key and put it in "
                "CRM_SMTP_PASSWORD in the .env file." % exc.smtp_code)
    if isinstance(exc, (smtplib.SMTPSenderRefused, smtplib.SMTPDataError)) or (isinstance(exc, smtplib.SMTPResponseException) and exc.smtp_code in (550, 553)):
        return ("The mail server refused the sender address (%s). The address in CRM_FROM_EMAIL must be a verified sender in the mail "
                "service (for SendGrid: Settings > Sender Authentication)." % getattr(exc, "smtp_code", "?"))
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return "The mail server refused the recipient address."
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return ("Timed out reaching the mail server. A firewall on this server or the network is probably blocking outgoing mail "
                "(port %s). Allow outgoing connections to the mail host." % settings.MAILERS["default"]["OPTIONS"].get("port", "587"))
    if isinstance(exc, (ConnectionRefusedError, socket.gaierror, OSError)):
        return ("Could not reach the mail server (%s). Check CRM_SMTP_HOST and CRM_SMTP_PORT, and that outgoing mail is not blocked by a firewall."
                % type(exc).__name__)
    if isinstance(exc, ssl.SSLError):
        return "The secure connection failed. Try CRM_SMTP_PORT=587 with CRM_SMTP_TLS=1."
    return f"{type(exc).__name__}: {exc}"


class Command(BaseCommand):
    help = "Check why mail is not going out: shows the settings and really tries the mail server (nothing is sent without --to)."

    def add_arguments(self, parser):
        parser.add_argument("--to", default="", help="send one test message to this address")

    def handle(self, *args, **opts):
        from core.mailer import mail_is_set_up
        w = self.stdout.write
        cfg = settings.MAILERS.get("default", {}) or {}
        backend = (cfg.get("BACKEND") or "").rsplit(".", 1)[-1]
        w(f"Mail backend: {backend or '(none)'}")
        if backend == "NotConfiguredBackend":
            w("PROBLEM: no mail service is set. CRM_SMTP_HOST is missing from the .env file on this server, so every mail "
              "(password reset, invitations, statements, reports) is dropped without any error shown to the user.")
            w("Fix: put CRM_SMTP_HOST, CRM_SMTP_PORT, CRM_SMTP_USER, CRM_SMTP_PASSWORD and CRM_FROM_EMAIL in .env, restart the service, "
              "and run this command again.")
            return
        if not mail_is_set_up():
            w("Mails are only written to the console here (debug mode), nothing leaves this computer.")
            return
        o = cfg.get("OPTIONS", {})
        host, port, user, password, tls = o.get("host", ""), int(o.get("port", 587)), o.get("username", ""), o.get("password", ""), bool(o.get("use_tls"))
        w(f"Server: {host}:{port}  secure (STARTTLS): {'yes' if tls else 'no'}")
        w(f"User: {_mask_user(user)}   Password: {'set (%d characters)' % len(password) if password else 'EMPTY'}")
        w(f"Sender address (CRM_FROM_EMAIL): {settings.DEFAULT_FROM_EMAIL}   Reply-to: {settings.REPLY_TO_EMAIL or '(none)'}")
        if "@" not in settings.DEFAULT_FROM_EMAIL or settings.DEFAULT_FROM_EMAIL.endswith("@localhost"):
            w("PROBLEM: CRM_FROM_EMAIL is not a real sender address. Mail services refuse mail from an address they do not know.")
        if user and not password:
            w("PROBLEM: a user name is set but CRM_SMTP_PASSWORD is empty.")

        server = None
        try:
            w("1. Connecting to the mail server ...")
            server = smtplib.SMTP(host, port, timeout=15)
            server.ehlo()
            if tls:
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            w("   OK: connected" + (" and secured" if tls else ""))
            if user:
                w("2. Logging in ...")
                server.login(user, password)
                w("   OK: the mail server accepted the user name and password")
            else:
                w("2. No user name set: logging in skipped")
        except Exception as exc:                                   # noqa: BLE001 - every failure is explained below
            w("   FAILED: " + explain_smtp_error(exc))
            return
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:                                  # noqa: BLE001
                    pass

        if not opts["to"]:
            w("The mail server works. Nothing was sent. To send one test message: manage.py check_mail --to someone@example.com")
            return
        w(f"3. Sending one test message to {opts['to']} ...")
        from django.core.mail import send_mail
        try:
            n = send_mail("Test mail from the CRM", "If you can read this, the CRM can send mail.", None, [opts["to"]], fail_silently=False)
        except Exception as exc:                                   # noqa: BLE001
            w("   FAILED: " + explain_smtp_error(exc))
            return
        w("   OK: the mail server accepted the message. If it does not arrive, look in the spam folder and in the mail service's activity page." if n
          else "   The message was not accepted.")
