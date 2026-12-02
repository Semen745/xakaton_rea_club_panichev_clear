import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, parseaddr

from ..router import is_test_email_target

LOGGER = logging.getLogger(__name__)


def send(contact, message, delivery):
    host = os.getenv("SMTP_HOST", "").strip()
    if host and os.getenv("SMTP_BLOCK_FOREIGN_DOMAINS", "false").strip().lower() == "true":
        allowed = {item.strip().lower().rstrip(".") for item in
                   os.getenv("SMTP_ALLOWED_HOSTS", "smtp.yandex.ru,smtp.mail.ru,smtp.timeweb.ru").split(",")
                   if item.strip()}
        if host.lower().rstrip(".") not in allowed:
            return "SMTP_FOREIGN_HOST_BLOCKED", None
    username = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("SMTP_FROM", "").strip() or username
    sender_address = parseaddr(sender)[1]
    if not host or "@" not in sender_address or bool(username) != bool(password):
        return "UNCONFIGURED", None
    capture_only = host.casefold() == "smtp.ethereal.email"
    if capture_only and not is_test_email_target(contact, delivery.get("is_demo")):
        return "FAILED", None
    if host.casefold() == "smtp.gmail.com":
        if not username:
            return "UNCONFIGURED", None
        password = "".join(password.split())

    mail = EmailMessage()
    mail["Subject"] = "Напоминание о визите в клинику «Ильфа»"
    mail["From"] = sender
    mail["To"] = contact["email"]
    mail["Date"] = formatdate(localtime=False)
    mail["Message-ID"] = f"<{delivery['delivery_id']}@{sender_address.rsplit('@', 1)[1]}>"
    if message["unsubscribe"]:
        mail["List-Unsubscribe"] = f"<{message['unsubscribe']}>"
    mail.set_content(message["plain"])
    mail.add_alternative(message["html"], subtype="html")

    port = int(os.getenv("SMTP_PORT") or "587")
    tls = ssl.create_default_context()
    if port == 465:
        smtp = smtplib.SMTP_SSL(host, port, timeout=15, context=tls)
    else:
        smtp = smtplib.SMTP(host, port, timeout=15)
    try:
        if port != 465:
            smtp.starttls(context=tls)
        if username:
            try:
                smtp.login(username, password)
            except smtplib.SMTPAuthenticationError as exc:
                if 500 <= exc.smtp_code < 600:
                    return "SMTP_AUTH_FAILED", None
                raise
        try:
            smtp.send_message(mail, from_addr=sender_address, to_addrs=[contact["email"]])
        except smtplib.SMTPDataError as exc:
            LOGGER.warning("SMTP rejected the email content (code %s)", exc.smtp_code)
            if 500 <= exc.smtp_code < 600:
                return "SMTP_DATA_REJECTED", None
            raise
    finally:
        smtp.close()
    return ("CAPTURED" if capture_only else "SENT"), mail["Message-ID"]
