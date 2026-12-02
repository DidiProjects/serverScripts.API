"""E-mail over SMTP (SMTP_HOST, STARTTLS). smtplib blocks, so each message goes in a thread. Without
SMTP_HOST (development, tests of other parts) messages are only logged by their subject."""

import asyncio
import smtplib
from email.message import EmailMessage

from app.core.logging import get_logger

log = get_logger(__name__)


class SmtpMailer:
    def __init__(self, host: str, port: int, user: str, password: str, sender: str) -> None:
        self.host, self.port, self.user, self.password, self.sender = host, port, user, password, sender

    def _send(self, message: EmailMessage) -> None:
        with smtplib.SMTP(self.host, self.port, timeout=30) as smtp:
            smtp.starttls()
            if self.user:
                smtp.login(self.user, self.password)
            smtp.send_message(message)

    async def send(self, to: str, subject: str, body: str, html: str | None = None) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self.sender, to, subject
        message.set_content(body)
        if html:
            message.add_alternative(html, subtype="html")
        await asyncio.to_thread(self._send, message)


class LogMailer:
    async def send(self, to: str, subject: str, body: str, html: str | None = None) -> None:
        log.info("mail not sent: SMTP_HOST is not set", extra={"subject": subject})
