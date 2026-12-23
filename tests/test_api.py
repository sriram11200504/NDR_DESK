"""M5 and the evaluation hooks, over HTTP."""
import pytest
from fastapi.testclient import TestClient

from app import config, db, main


@pytest.fixture
def web(fake, monkeypatch):
    monkeypatch.setattr(main, "ist_now", lambda: main.agent.ist_now())
    return TestClient(main.app)  # no lifespan: the fixture already opened the database


@pytest.fixture
def ops(web):
    assert web.post("/api/login", json={"username": "ops", "password": "test-only"}).status_code == 200
    return web


def test_eval_hook_contract(web, fake):
    fake.add("E1")
    r = web.post("/api/eval/conversations", json={"awb": "E1", "tms_api_key": "k"})
    body = r.json()
    assert r.status_code == 200 and set(body) == {"conversation_id", "messages"} and list(body["messages"][0]) == ["text"]
    url = f"/api/eval/conversations/{body['conversation_id']}/messages"
    web.post(url, json={"text": "kal shaam"})
    fake.fail_writes = ["drop"]
    done = web.post(url, json={"text": "haan"}).json()
    assert list(done) == ["messages"] and "Ho gaya" in done["messages"][0]["text"]
    assert fake.writes("E1") == [("reattempt", {"date": "2026-12-23", "slot": "evening", "note": "Confirmed by customer on chat"})]
    assert "tms_api_key" not in str(db.rows("SELECT * FROM conversations"))


def test_eval_hooks_are_off_without_the_flag(web, monkeypatch):
    monkeypatch.setattr(config, "EVAL_HOOKS_ENABLED", False)
    assert web.post("/api/eval/conversations", json={"awb": "E1", "tms_api_key": "k"}).status_code == 404


def test_eval_stop_does_not_leak_to_shipments_sharing_a_phone(web, fake):
    same = {"name": "T", "phone": "9167021521", "preferred_language": "en"}
    for awb in ("E1", "E2"):
        fake.add(awb, customer=same)
    first = web.post("/api/eval/conversations", json={"awb": "E1", "tms_api_key": "k"}).json()
    web.post(f"/api/eval/conversations/{first['conversation_id']}/messages", json={"text": "STOP"})
    assert web.post("/api/eval/conversations", json={"awb": "E2", "tms_api_key": "k"}).json()["messages"]
    assert web.post("/api/eval/conversations", json={"awb": "E1", "tms_api_key": "k"}).json()["messages"] == []


def test_console_needs_sign_in(web, chat):
    c = chat()
    for path in ("metrics", "conversations", f"conversations/{c.id}", "filters"):
        assert web.get(f"/api/ops/{path}").status_code == 401
    assert web.post("/api/login", json={"username": "ops", "password": "wrong"}).status_code == 401
    web.cookies.set("ops", "Zm9yZ2VkfDk5OTk5OTk5OTl8YWJj")
    assert web.get("/api/ops/metrics").status_code == 401


def test_takeover_flow(ops, chat, fake):
    c = chat()
    path = f"/api/ops/conversations/{c.id}"
    assert ops.post(f"{path}/messages", json={"text": "hi"}).status_code == 409  # must take over first
    assert ops.post(f"{path}/takeover").status_code == 200
    token = db.one("SELECT token FROM conversations WHERE id=?", c.id)["token"]
    ops.post(f"/api/chat/{token}", json={"text": "tomorrow evening"})
    assert db.rows("SELECT sender FROM messages ORDER BY id")[-1]["sender"] == "customer"  # the bot stays quiet
    assert ops.post(f"{path}/messages", json={"text": "I will give you 10% off"}).status_code == 422
    assert ops.post(f"{path}/messages", json={"text": "Booking that for you"}).status_code == 200
    assert ops.post(f"{path}/actions", json={"action": "reattempt", "date": "2026-12-27", "slot": "morning"}).status_code == 422
    assert ops.post(f"{path}/actions", json={"action": "reattempt", "date": "2026-12-23", "slot": "evening"}).status_code == 200
    assert c.conv["outcome"] == "reattempt" and len(c.writes) == 1
    ops.post(f"{path}/release")
    assert c.conv["mode"] == "bot" and c.conv["status"] == "resolved"
    kinds = [e["type"] for e in ops.get(path).json()["timeline"]]
    for kind in ("ndr_received", "contacted", "human_takeover", "customer_message", "agent_message", "ops_action", "tms_write_done", "returned_to_bot"):
        assert kind in kinds


def test_nobody_can_take_over_after_stop(ops, chat):
    c = chat()
    c.say("STOP")
    assert ops.post(f"/api/ops/conversations/{c.id}/takeover").status_code == 409


def test_filters(ops, chat):
    chat(), chat("ADDRESS_ISSUE").say("STOP")
    get = lambda q: ops.get(f"/api/ops/conversations?{q}").json()["total"]
    assert (get(""), get("reason=ADDRESS_ISSUE"), get("outcome=opted_out"), get("replied=true"), get("q=kavya"), get("brand=Nope")) == (2, 1, 1, 1, 2, 0)
