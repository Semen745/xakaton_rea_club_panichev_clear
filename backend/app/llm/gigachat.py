"""Shared GigaChat OAuth and completion client."""
import json
import logging
import os
import ssl
import time
from threading import Lock
from typing import NamedTuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from uuid import uuid4

OAUTH_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
CHAT_URL = "https://api.giga.chat/v1/chat/completions"
LOGGER = logging.getLogger(__name__)
_token_lock = Lock()
_token = ""
_expires_at = 0.0


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _post(url, body, headers):
    context = ssl.create_default_context()
    if ca_file := os.getenv("GIGACHAT_CA_FILE"):
        context.load_verify_locations(cafile=ca_file)
    opener = build_opener(HTTPSHandler(context=context), _NoRedirects())
    with opener.open(Request(url, data=body, headers=headers), timeout=12) as response:
        return json.loads(response.read(65536))


def _access_token():
    global _token, _expires_at
    with _token_lock:
        if _token and time.time() + 30 < _expires_at:
            return _token
        response = _post(
            OAUTH_URL,
            urlencode({"scope": os.getenv("GIGACHAT_SCOPE") or "GIGACHAT_API_PERS"}).encode(),
            {
                "Authorization": f"Basic {os.environ['GIGACHAT_AUTH_KEY'].strip()}",
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
                "RqUID": str(uuid4()),
            },
        )
        expires = float(response["expires_at"])
        _expires_at = expires / 1000 if expires > 10_000_000_000 else expires
        _token = response["access_token"]
        return _token


class Completion(NamedTuple):
    text: str | None
    reason: str | None = None


def request_reminder(prompt: str) -> Completion:
    return request_chat([{"role": "user", "content": prompt}], max_tokens=220)


def request_chat(messages: list[dict[str, str]], *, max_tokens: int = 550) -> Completion:
    if not os.getenv("GIGACHAT_AUTH_KEY", "").strip():
        return Completion(None, "missing_key")
    try:
        payload = {
            "model": os.getenv("GIGACHAT_MODEL") or "GigaChat-2",
            "temperature": 0.4,
            "max_tokens": max_tokens,
            "messages": messages,
        }
        response = _post(
            CHAT_URL,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            {
                "Authorization": f"Bearer {_access_token()}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        return Completion(response["choices"][0]["message"]["content"].strip())
    except HTTPError as exc:
        stage = "authorization" if exc.url == OAUTH_URL else "generation"
        LOGGER.warning("GigaChat %s returned HTTP %s", stage, exc.code)
        reason = "authorization" if exc.code in (401, 403) or (exc.code == 400 and stage == "authorization") else "provider_http"
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        cause = exc.reason if isinstance(exc, URLError) else exc
        if isinstance(cause, (ssl.SSLError, FileNotFoundError, PermissionError)):
            reason = "certificate"
        elif isinstance(cause, TimeoutError):
            reason = "timeout"
        elif isinstance(exc, (URLError, OSError)):
            reason = "connection"
        else:
            reason = "provider_response"
        LOGGER.warning("GigaChat request failed: %s", reason)
    return Completion(None, reason)


def complete_reminder(prompt: str) -> str | None:
    return request_reminder(prompt).text
