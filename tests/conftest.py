import os
import sys
from datetime import datetime
from pathlib import Path

os.environ.update(NDR_SKIP_DOTENV="1", TMS_API_KEY="", GEMINI_API_KEY="", DB_PATH=":memory:", TMS_BACKOFF_BASE_S="0",
                  TMS_RATE_PER_MIN="100000", TMS_MAX_ATTEMPTS="4", EVAL_HOOKS_ENABLED="true", OPS_PASSWORD="test-only", POLLER_ENABLED="false")
sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

import mock_tms
import pytest

from app import agent, config, db, tms
from app import gemini as gemini_api
from app.dates import IST

TUESDAY = datetime(2026, 12, 22, 10, 0, tzinfo=IST)


@pytest.fixture
def clock(monkeypatch):
    """Freeze IST time. clock(datetime) moves it."""
    def set_time(when):
        for module in (agent, mock_tms):
            monkeypatch.setattr(module, "ist_now", lambda: when)
    set_time(TUESDAY)
    return set_time


@pytest.fixture
def fake(monkeypatch, clock):
    db.connect(":memory:")
    fake = mock_tms.MockTms()
    monkeypatch.setattr(config, "TMS_API_KEY", "k")
    monkeypatch.setattr(tms, "_clients", {"k": tms.TmsClient("k", transport=fake.transport)})
    return fake


@pytest.fixture
def chat(fake):
    """chat(reason) opens a conversation; the result's say() sends customer messages."""
    import asyncio

    class Chat:
        def __init__(self, reason="CUSTOMER_NOT_REACHABLE", **over):
            self.awb = f"A{len(fake.ndrs)}"
            agent.save_ndr(fake.add(self.awb, reason, **over))
            conv, self.opening = agent.start(self.awb, 1)
            self.id = conv["id"]

        def say(self, *texts):
            replies = []
            for text in texts:
                replies = asyncio.run(agent.receive(self.id, text))
            return " ".join(replies)

        @property
        def conv(self):
            return db.get_conversation(self.id)

        @property
        def writes(self):
            return fake.writes(self.awb)
    return Chat


@pytest.fixture
def gemini(monkeypatch):
    """The real Gemini SDK with only the network faked. gemini.reply can be changed per test, or be a function."""
    import json

    import httpx
    from google import genai
    from google.genai import types

    class Fake:
        sent: list[dict] = []
        reply = {"intent": "reattempt", "day": "tomorrow", "slot": "evening", "language": "en"}
        status = 200

    fake = Fake()
    fake.sent = []

    def handler(request):
        fake.sent.append({"url": str(request.url), "body": json.loads(request.content)})
        if fake.status != 200:
            return httpx.Response(fake.status, json={"error": {"code": fake.status, "message": "x", "status": "X"}})
        candidate = {"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": json.dumps(fake.reply(fake.sent[-1]["body"]) if callable(fake.reply) else fake.reply)}]}} if fake.reply else {"finishReason": "SAFETY"}
        return httpx.Response(200, json={"candidates": [candidate], "modelVersion": "gemini-test",
                                         "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 60, "thoughtsTokenCount": 40}})

    client = genai.Client(api_key="x", http_options=types.HttpOptions(
        httpx_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)), retry_options=types.HttpRetryOptions(attempts=1)))
    monkeypatch.setattr(config, "GEMINI_API_KEY", "x")
    monkeypatch.setattr(gemini_api, "_get_client", lambda: client)
    monkeypatch.setattr(gemini_api, "_resting", {})
    return fake
