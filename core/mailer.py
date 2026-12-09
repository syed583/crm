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
