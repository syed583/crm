"""SMTP backend that adds the company's reply-to address to every message that has none."""

from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend


class ReplyToSMTPBackend(EmailBackend):
    def send_messages(self, email_messages):
        reply_to = getattr(settings, "REPLY_TO_EMAIL", "")
        for message in email_messages or []:
            if reply_to and not message.reply_to:
                message.reply_to = [reply_to]
        return super().send_messages(email_messages)


from django.core.mail.backends.base import BaseEmailBackend  # noqa: E402


class NotConfiguredBackend(BaseEmailBackend):
    """Used on the live server when no email service is set. Sends nothing and writes only a warning, never the message,
    because messages carry password-reset and invitation links."""

    def send_messages(self, messages):
        import logging
        logging.getLogger("crm.mail").warning("Email not sent: CRM_SMTP_HOST is not set (%d message(s) dropped).", len(messages or []))
        return 0


def mail_is_set_up() -> bool:
    """True only when mails can really leave: not the console, the dummy backend, or the live server's 'no email set up' backend."""
    backend = ((settings.MAILERS.get("default") or {}).get("BACKEND") or "")
    return bool(backend) and not backend.endswith(("console.EmailBackend", "dummy.EmailBackend", "NotConfiguredBackend"))
