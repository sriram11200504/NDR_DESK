"""M2: retries, rate limit, pagination and idempotency when the TMS misbehaves."""
import asyncio
import time

import httpx
import pytest

from app import agent, db, ingest, writeback
from app.tms import RateLimiter, TmsClient, TmsRejected, TmsUnavailable, client_for

SLOT = {"date": "2026-12-23", "slot": "evening"}


def write(awb="A", payload=SLOT, action="reattempt"):
    return asyncio.run(writeback.write(client_for("k"), awb, None, action, payload))


@pytest.mark.parametrize("failures", [["drop"], [500, "drop"], ["drop", "timeout", 503], ["timeout"], [429, "drop"]])
def test_a_flaky_write_lands_exactly_once(fake, failures):
    fake.add("A")
    fake.fail_writes = list(failures)
    write()
    assert fake.writes("A") == [("reattempt", SLOT)]


def test_dropped_until_retries_run_out_then_outbox_does_not_double_book(chat, fake, monkeypatch):
    c = chat()
    c.say("tomorrow evening")
    fake.fail_writes = ["drop", 500, 500, 500]  # applied, but we never hear back
    reply = c.say("yes")
    assert "not confirmed" in reply and "Done" not in reply
    assert c.conv["status"] == "needs_human"
    db.run("UPDATE tms_writes SET created_at='2020'")
    asyncio.run(agent.process_outbox())
    assert [a for a, _ in c.writes] == ["reattempt"]
    assert (c.conv["status"], c.conv["outcome"]) == ("resolved", "reattempt")
    assert "Done" in db.rows("SELECT text FROM messages ORDER BY id")[-1]["text"]


def test_moving_a_slot_and_back_really_moves_it_back(fake):
    """The TMS replays the first response for a repeated key, so the key must include a revision."""
    fake.add("A")
    other = {"date": "2026-12-24", "slot": "morning"}
    for payload in (SLOT, other, SLOT):
        write(payload=payload)
    assert fake.ships["A"]["next_attempt"] == SLOT


def test_same_write_again_is_not_sent(fake):
    fake.add("A")
    write()
    write()
    assert len(fake.writes("A")) == 1


def test_stale_replay_after_losing_our_database(fake):
    fake.add("A")
    write()
    write(payload={"date": "2026-12-24", "slot": "morning"})
    db.run("DELETE FROM tms_writes")
    write()  # same key as the very first write: the TMS answers from its cache or state
    assert fake.ships["A"]["next_attempt"] == SLOT


def test_4xx_is_not_retried(fake):
    fake.add("A")
    with pytest.raises(TmsRejected) as err:
        write(payload={"date": "2026-12-27", "slot": "morning"})  # a Sunday
    assert err.value.code == "BAD_DATE" and fake.calls.count(("POST", "/v1/shipments/A/reattempt")) == 1


def test_gives_up_after_max_attempts(fake):
    fake.fail_next = [500] * 10
    with pytest.raises(TmsUnavailable):
        asyncio.run(client_for("k").shipment("A"))
    assert len(fake.calls) == 4


def test_429_waits_for_retry_after():
    calls = []

    def handler(req):
        calls.append(time.monotonic())
        return httpx.Response(429, headers={"Retry-After": "0.3"}) if len(calls) == 1 else httpx.Response(200, json={})
    asyncio.run(TmsClient("x", transport=httpx.MockTransport(handler)).shipment("A"))
    assert calls[1] - calls[0] >= 0.29


def test_rate_limiter_window_and_background_share():
    async def go():
        limiter = RateLimiter(6, window_s=0.3)
        for _ in range(4):
            await limiter.acquire(background=True)
        blocked = asyncio.create_task(limiter.acquire(background=True))
        start = time.monotonic()
        await limiter.acquire()  # a customer request still gets through at once
        assert time.monotonic() - start < 0.05 and not blocked.done()
        await blocked
        assert time.monotonic() - start >= 0.25
    asyncio.run(go())


def test_feed_is_paginated_and_deduplicated(fake):
    for i in range(120):
        fake.add(f"P{i}")
    tms = client_for("k")
    assert asyncio.run(ingest.poll(tms)) == 120
    assert asyncio.run(ingest.poll(tms)) == 0
    fake.add("NEW")  # the feed appends at the end
    assert asyncio.run(ingest.poll(tms, first_page=2)) == 1
    fake.add("P0", attempt_no=2)  # a second failed attempt is a new NDR
    assert asyncio.run(ingest.poll(tms)) == 1
    assert db.one("SELECT COUNT(*) AS n FROM conversations")["n"] == 122
