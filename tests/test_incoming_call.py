"""The phone webhook connects a stream, and a finished stream shows up on the dashboard."""

from sqlalchemy import select

from fastapi.testclient import TestClient

from app.config import settings
from app.db.database import SessionLocal
from app.db.models import CallLog
from app.main import app
from app.services.twilio_handler import expected_signature

client = TestClient(app)


def test_incoming_call_returns_a_stream_url():
    response = client.post("/incoming-call", data={"From": "+1 (555) 010-0199", "CallSid": "CA123"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    body = response.text
    assert "<Stream url=" in body
    assert "/media-stream" in body
    assert "+1 (555) 010-0199" in body


def test_a_finished_stream_is_a_dashboard_row():
    caller = "+1 (555) 010-0198"
    with client.websocket_connect("/media-stream") as socket:
        socket.send_json(
            {
                "event": "start",
                "start": {"callSid": "CA998", "customParameters": {"caller": caller}},
            }
        )
        socket.send_json({"event": "media", "media": {"payload": "not-stored"}})
        socket.send_json({"event": "stop"})

    db = SessionLocal()
    try:
        call = db.execute(select(CallLog).where(CallLog.caller_number == caller)).scalars().first()
        assert call is not None
        assert "The phone line connected." in call.summary
        assert call.sms_sent is False
        assert call.language == "Not detected yet"
    finally:
        if call is not None:
            db.delete(call)
            db.commit()
        db.close()

    page = client.get("/dashboard")
    assert "seed.py" not in page.text
    assert "In development" in page.text


def test_a_bad_twilio_signature_is_rejected():
    previous = settings.twilio_auth_token
    settings.twilio_auth_token = "test-token"
    try:
        rejected = client.post("/incoming-call", data={"From": "+1555"})
        assert rejected.status_code == 403

        params = {"From": "+1555", "CallSid": "CA1"}
        url = "http://testserver/incoming-call"
        signature = expected_signature(url, params, "test-token")
        accepted = client.post(
            "/incoming-call",
            data=params,
            headers={"x-twilio-signature": signature},
        )
        assert accepted.status_code == 200
    finally:
        settings.twilio_auth_token = previous
