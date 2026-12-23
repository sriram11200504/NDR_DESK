"""Failure drill, proof cards and the voice call."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import agent, db, main, metrics, proof, voice
from app.tms import client_for


@pytest.fixture
def ops(fake, monkeypatch):
    monkeypatch.setattr(main, "ist_now", lambda: agent.ist_now())
    monkeypatch.setattr(voice, "ist_now", lambda: agent.ist_now())
    metrics._cache.clear()
    web = TestClient(main.app)
    web.post("/api/login", json={"username": "ops", "password": "test-only"})
    return web


@pytest.fixture
def phone(chat, ops):
    """Rings a customer and presses keys."""
    class Phone:
        def __init__(self, reason="CUSTOMER_NOT_REACHABLE", lang="en"):
            self.chat = chat(reason, customer={"name": "Asha Rao", "phone": f"demo-{reason}", "preferred_language": lang})
            assert ops.post(f"/api/ops/conversations/{self.chat.id}/call").status_code == 200
            self.url = f"/api/chat/{db.one('SELECT token FROM conversations WHERE id=?', self.chat.id)['token']}"

        def press(self, *keys):
            for key in keys:
                step = ops.post(f"{self.url}/call", json={"key": key}).json()
            return step
    return Phone


def test_failure_drill_books_once_and_proof_shows_the_retry(ops, chat, fake):
    c = chat(customer={"name": "A", "phone": "demo-1", "preferred_language": "en"})
    path = f"/api/ops/conversations/{c.id}"
    c.say("tomorrow evening")
    assert ops.post(f"{path}/break-tms").status_code == 200
    assert "Done" in c.say("yes")
    posts = [call for call in fake.calls if call[0] == "POST"]
    assert len(posts) == 2 and len(c.writes) == 1  # sent twice, applied once
    card = ops.get(path).json()["proof"][0]
    assert card["words"] == ["tomorrow evening", "yes"] and len(card["retries"]) == 1 and "23 Dec" in card["plan"]


def test_drill_is_refused_on_real_shipments(ops, chat):
    assert ops.post(f"/api/ops/conversations/{chat().id}/break-tms").status_code == 403


def test_verify_spots_a_double_booking():
    cards = [{"action": "reattempt"}]
    once = {"timeline": [{"event": "DELIVERY_FAILED"}, {"event": "REATTEMPT_SCHEDULED"}]}
    twice = {"timeline": once["timeline"] + [{"event": "REATTEMPT_SCHEDULED"}]}
    assert proof.compare(cards, once)["match"] and not proof.compare(cards, twice)["match"]


def test_proof_names_the_desk_not_the_customer_for_desk_bookings(ops, chat):
    c = chat()
    path = f"/api/ops/conversations/{c.id}"
    ops.post(f"{path}/takeover")
    ops.post(f"{path}/actions", json={"action": "reattempt", "date": "2026-12-23", "slot": "evening"})
    assert ops.get(path).json()["proof"][0]["desk"] == "ops"


@pytest.mark.parametrize("lang", ["en", "hi", "ta"])
def test_call_books_a_slot_by_keypad(phone, lang):
    p = phone(lang=lang)
    assert ops_ringing(p)
    p.press("answer", "1", "2", "3")  # deliver again, tomorrow, evening
    assert p.chat.writes == []  # still needs the confirm key
    end = p.press("1")
    assert end["ended"] and end["language"] == lang
    assert [(a, w["date"], w["slot"]) for a, w in p.chat.writes] == [("reattempt", "2026-12-23", "evening")]
    assert p.chat.conv["lang"] == lang


def ops_ringing(p):
    return voice.current(p.chat.id)["status"] == "ringing"


def test_call_other_outcomes(phone):
    p = phone("COD_NOT_READY")
    assert "link" in p.press("answer", "2", "1")["say"]
    assert [w[0] for w in p.chat.writes] == ["payment-mode"]
    p = phone("CUSTOMER_REFUSED")
    assert p.press("answer", "2", "1")["ended"] and p.chat.conv["outcome"] == "rto"
    p = phone("ADDRESS_ISSUE")
    assert p.press("answer", "9")["ended"] and p.chat.conv["status"] == "needs_human"
    p = phone("FUTURE_DELIVERY_REQUESTED")
    assert p.press("answer", "0")["ended"] and p.chat.conv["outcome"] == "opted_out"
    assert "not in the menu" in phone().press("answer", "7")["say"]


def test_no_call_after_stop_or_during_takeover(ops, chat):
    a, b = chat(), chat()
    a.say("STOP")
    ops.post(f"/api/ops/conversations/{b.id}/takeover")
    for c in (a, b):
        assert ops.post(f"/api/ops/conversations/{c.id}/call").status_code == 409


def test_unanswered_call_is_marked_missed(phone):
    p = phone()
    db.run("UPDATE calls SET started_at='2020-01-01T00:00:00.000Z'")
    assert voice.current(p.chat.id) is None
    assert "voice_call_missed" in [r["type"] for r in db.rows("SELECT type FROM events")]


def test_pincode_answers_are_reused(fake):
    async def twice():
        for _ in range(2):
            await client_for("k").pincode("400021")
    asyncio.run(twice())
    assert fake.calls.count(("GET", "/v1/pincodes/400021")) == 1
