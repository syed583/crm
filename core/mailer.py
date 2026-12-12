"""SMTP backend that adds the company's reply-to address to every message that has none."""

import ssl

from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend
from django.utils.functional import cached_property


def mail_ssl_context() -> ssl.SSLContext:
    """The secure-connection settings for the mail server: certificate and name are always checked. Trusts the operating system's list
    of authorities AND Python's own list (certifi) when it is installed: a fresh Windows server often lacks the authority that signed
    the mail service's certificate, which would otherwise stop every mail with 'unable to get local issuer certificate'."""
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(cafile=certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


class ReplyToSMTPBackend(EmailBackend):
    @cached_property
    def ssl_context(self):
        if self.ssl_certfile or self.ssl_keyfile:
            ctx = ssl.SSLContext(protocol=ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_cert_chain(self.ssl_certfile, self.ssl_keyfile)
            return ctx
        return mail_ssl_context()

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
