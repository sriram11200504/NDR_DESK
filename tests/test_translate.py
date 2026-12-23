"""Reading the chat in another language: privacy, exact numbers, and paying once."""
import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from app import config, db, gemini as gemini_api, main, translate


def answer(change=lambda t: "<" + t + ">"):
    """A stand-in translator: applies `change` to each message it was sent."""
    def reply(body):
        batch = json.loads(body["contents"][0]["parts"][0]["text"].split("\n", 1)[1])
        return [{"id": m["id"], "text": change(m["text"])} for m in batch]
    return reply


@pytest.fixture
def read(gemini):
    gemini.reply = answer()

    def run(c, lang="te", customer=False):
        ids = [m["id"] for m in db.rows("SELECT id FROM messages WHERE conversation_id=? ORDER BY id", c.id)]
        return asyncio.run(translate.messages(c.conv, lang, ids, skip_customer=customer))
    return run


def test_translates_once_and_restores_names(chat, gemini, read):
    c = chat(customer={"name": "Asha Rao", "phone": "9876543210", "preferred_language": "en"})
    c.say("tomorrow evening")
    first = read(c)
    assert len(first["text"]) == 3 and "Asha" in first["text"][min(first["text"])]
    assert "Asha" not in str(gemini.sent)
    assert read(c) == first and len(gemini.sent) == 1


def test_addresses_never_leave(chat, gemini, read):
    c = chat("ADDRESS_ISSUE")
    c.say("Flat 302, Shanti Apartments, near SBI ATM, 400021")
    c.say("no, Zorba Heights 77")
    c.say("Zorba Heights 78 lower")
    out = read(c)
    sent = str(gemini.sent)
    for secret in ("302", "Shanti", "SBI", "400021", "Zorba"):
        assert secret not in sent, secret
    assert out["private"]
    assert any("Shanti" in t for t in out["text"].values())  # the bot's read-back is translated, address restored


@pytest.mark.parametrize("change", [lambda t: t.replace("23", "24"), lambda t: t.replace("[NAME_1]", "Ravi"), lambda t: "", lambda t: t + " 50"])
def test_changed_numbers_or_names_are_thrown_away(chat, gemini, read, change):
    c = chat()
    c.say("tomorrow evening")
    gemini.reply = answer(change)
    out = read(c, customer=True)
    assert out["failed"] and not db.rows("SELECT * FROM translations WHERE message_id=?", out["failed"][0])


def test_brand_names_cannot_be_changed(chat, gemini, read):
    out = read(chat())
    assert "Dellivery" not in str(gemini.sent) and "Dellivery" in str(out["text"])


def test_digits_in_other_scripts_count_as_the_same():
    assert translate.faithful("23 Dec, ₹399", "२३ दिसंबर, ₹३९९", "bot")
    assert not translate.faithful("23 Dec", "२४ दिसंबर", "bot")


def test_busy_first_model_falls_back_fast(chat, gemini, read, monkeypatch):
    c = chat()
    real = gemini_api._get_client().aio.models.generate_content
    models = []

    class Client:
        class aio:
            class models:
                @staticmethod
                async def generate_content(model, **kw):
                    models.append(model)
                    if model == config.LLM_MODELS[0]:
                        await asyncio.sleep(30)
                    return await real(model=model, **kw)
    monkeypatch.setattr(gemini_api, "_get_client", lambda: Client)
    ask = gemini_api.ask
    monkeypatch.setattr(gemini_api, "ask", lambda *a: ask(*a[:4], 0.05, a[5]))
    start = time.monotonic()
    assert read(c)["text"] and time.monotonic() - start < 3
    read(c, "kn")
    assert models == [*config.LLM_MODELS, config.LLM_MODELS[1]]  # the hung model now goes last


def test_endpoints(chat, gemini, fake):
    gemini.reply = answer()
    web, c = TestClient(main.app), chat()
    c.say("tomorrow evening")
    token = db.one("SELECT token FROM conversations WHERE id=?", c.id)["token"]
    data = web.get(f"/api/chat/{token}").json()
    ids = [m["id"] for m in data["messages"]]
    assert data["languages"]["ta"] == "தமிழ்"
    assert len(web.post(f"/api/chat/{token}/translate", json={"lang": "ta", "ids": ids}).json()["text"]) == 2  # not their own words
    assert web.post(f"/api/chat/{token}/translate", json={"lang": "xx", "ids": ids}).status_code == 422
    assert web.post(f"/api/ops/conversations/{c.id}/translate", json={"lang": "ta", "ids": ids}).status_code == 401
    other = chat()
    assert web.post(f"/api/chat/{token}/translate", json={"lang": "ta", "ids": [m["id"] for m in db.rows(
        "SELECT id FROM messages WHERE conversation_id=?", other.id)]}).json()["text"] == {}  # only their own chat
