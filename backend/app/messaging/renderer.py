import os
import re
from html import escape
from urllib.parse import urlsplit,urlunsplit,parse_qsl,urlencode

LEGACY_CTA = re.compile(r"(?:\r?\n(?:Онлайн-запись клиники|Telegram-канал клиники): https?://[^\s]+[ \t]*)+$")


def reminder_body(text: str) -> str:
    """Remove only system-generated link lines appended to old drafts."""
    return LEGACY_CTA.sub("", text.rstrip())


DEFAULT_BOOKING_URL = "https://ilfa-dent.ru/lechenie#booking"
BOOKING_LABEL = "Записаться онлайн: "
MAX_REMINDER = 600


def booking_url(cur):
    row = cur.execute("SELECT booking_url FROM clinic_settings WHERE singleton").fetchone()
    return (row[0] if row else None) or os.getenv("DEFAULT_BOOKING_URL") or DEFAULT_BOOKING_URL


def strip_booking(text: str, url: str) -> str:
    body = reminder_body(text)
    body = re.sub(r"(?m)^[ \t]*Записаться онлайн:[ \t]*https?://\S+[ \t]*$", "", body)
    for link in {url, DEFAULT_BOOKING_URL}:
        body = body.replace(link, "")
    return body.strip()


def with_booking(text: str, url: str = DEFAULT_BOOKING_URL, *, truncate=False) -> str:
    body = strip_booking(text, url)
    footer = BOOKING_LABEL + url
    if truncate and len(body) + len(footer) + 1 > MAX_REMINDER:
        limit = MAX_REMINDER - len(footer) - 2
        # Keep the existing signature whenever we have to shorten a legacy body.
        head, signature, tail = body.rpartition("С уважением,")
        if signature and len(signature + tail) + 4 < limit:
            body = head[:limit - len(signature + tail) - 3].rstrip() + "…\n\n" + signature + tail
        else:
            body = body[:limit].rstrip() + "…"
    return f"{body}\n{footer}" if body else footer


def append_clinic_cta(body, clinic, delivery, *, include_links=True):
    url = clinic.get("booking_url") or DEFAULT_BOOKING_URL
    body = with_booking(body, url, truncate=True)
    if not include_links:
        notice = "Это тестовое письмо с вымышленными данными."
        return dict(body=body, plain=body, html=f"<p>{notice}</p><p>{escape(body)}</p>",
                    buttons=[], sms=body, unsubscribe=None)
    base = os.getenv("APP_PUBLIC_URL", "http://localhost:8000").rstrip("/")
    tracked = f"{base}/r/{delivery['tracking_uuid']}"
    unsubscribe = f"{base}/u/{delivery['unsubscribe_token']}"
    buttons = [("Записаться на приём", tracked)]
    if tg := clinic.get("telegram_channel_url"):
        buttons.append(("Telegram-канал клиники", tg))
    buttons.append(("Отписаться", unsubscribe))
    heading = escape(body.removesuffix(BOOKING_LABEL + url)).rstrip().replace("\n", "<br>")
    link = f'<a href="{escape(tracked, quote=True)}">{escape(url)}</a>'
    html = f'<p>{heading}<br>{BOOKING_LABEL}{link}</p>'
    sms = body
    if len(body.encode("utf-16-be")) // 2 > 134:
        # Keep the existing SMS segment cap and preserve the complete booking link.
        sms = with_booking("Клиника «Ильфа». Приглашаем согласовать время визита.", url)
    return dict(body=body, plain=body, html=html, buttons=buttons, sms=sms, unsubscribe=unsubscribe)

def booking_target(url,channel,tracking):
    u=urlsplit(url)
    query=dict(parse_qsl(u.query,keep_blank_values=True))
    query.update(utm_source=channel,utm_medium='ilfa_care',utm_campaign='care',cid=str(tracking))
    return urlunsplit((u.scheme,u.netloc,u.path,urlencode(query),u.fragment))
