"""The first piece of the real phone line.

Twilio calls POST /incoming-call when someone dials the number. This file
builds the XML reply that opens a media stream, checks Twilio's signature,
and writes one dashboard row when that stream ends.

It does not understand speech yet. The row says the line connected and that
Hello did not speak back.
"""

import base64
import hashlib
import hmac
import os
from dataclasses import dataclass
from datetime import datetime
from xml.sax.saxutils import escape

from fastapi import Request
from starlette.datastructures import FormData

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import CallLog


def stream_websocket_url(request: Request) -> str:
    """The wss address Twilio should open for this call's audio."""
    if settings.public_base_url.strip():
        base = settings.public_base_url.strip().rstrip("/")
    else:
        base = str(request.base_url).rstrip("/")
    if base.startswith("https://"):
        base = "wss://" + base[len("https://") :]
    elif base.startswith("http://"):
        base = "ws://" + base[len("http://") :]
    return base + "/media-stream"


def connect_stream_twiml(stream_url: str, caller: str) -> str:
    """XML that tells Twilio to connect the call to our media stream.

    The caller number is passed through so the stream, which does not receive
    the original form, still knows who dialed.
    """
    safe_url = escape(stream_url, {'"': "&quot;"})
    safe_caller = escape(caller[:40], {'"': "&quot;"})
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        "<Response><Connect>"
        f'<Stream url="{safe_url}">'
        f'<Parameter name="caller" value="{safe_caller}" />'
        "</Stream></Connect></Response>"
    )


def form_params(form: FormData) -> dict[str, str]:
    """One string per form field. Twilio signs those strings."""
    params: dict[str, str] = {}
    for key, value in form.multi_items():
        params[str(key)] = str(value)
    return params


def signed_url(request: Request) -> str:
    """The exact address Twilio used, which is what the signature covers."""
    if settings.public_base_url.strip():
        return settings.public_base_url.strip().rstrip("/") + request.url.path
    url = str(request.url)
    forwarded = request.headers.get("x-forwarded-proto")
    if forwarded == "https" and url.startswith("http://"):
        url = "https://" + url[len("http://") :]
    return url


def expected_signature(url: str, params: dict[str, str], auth_token: str) -> str:
    """Twilio's signature: SHA1 of the URL plus each field name and value, sorted."""
    payload = url + "".join(key + params[key] for key in sorted(params))
    digest = hmac.new(auth_token.encode(), payload.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def signature_is_valid(request: Request, params: dict[str, str]) -> bool:
    """True when this request is allowed to open a call.

    A laptop with no token can test the route. The public Vercel copy, and
    any copy that has a token, rejects a request whose signature does not match.
    """
    token = settings.twilio_auth_token.strip()
    if not token:
        return not os.environ.get("VERCEL")
    given = request.headers.get("x-twilio-signature", "")
    expected = expected_signature(signed_url(request), params, token)
    return hmac.compare_digest(expected, given)


@dataclass
class StreamState:
    """What we know about one open media stream."""

    caller: str = "Unknown caller"
    started: datetime | None = None
    saved: bool = False


def apply_stream_event(state: StreamState, message: dict) -> None:
    """Update the stream from one Twilio event, and save the row when it stops."""
    event = message.get("event")
    if event == "start":
        start = message.get("start") or {}
        parameters = start.get("customParameters") or {}
        caller = str(parameters.get("caller") or "").strip()
        state.caller = caller[:40] or "Unknown caller"
        state.started = datetime.now()
    elif event == "stop":
        save_connected_call(state)


def save_connected_call(state: StreamState) -> None:
    """Write one CallLog row. A second stop, or a disconnect after stop, does nothing."""
    if state.saved or state.started is None:
        return
    state.saved = True
    duration = max(0, int((datetime.now() - state.started).total_seconds()))
    db = SessionLocal()
    try:
        db.add(
            CallLog(
                caller_number=state.caller,
                language="Not detected yet",
                started_at=state.started,
                duration_seconds=duration,
                summary=(
                    "The phone line connected.\n"
                    "Speech recognition is not connected yet, so Hello did not speak back."
                ),
                transcript="No words yet. Speech recognition is not connected.",
                sms_sent=False,
            )
        )
        db.commit()
    finally:
        db.close()
