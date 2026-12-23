"""Speed check: console reads on a full pilot-sized database, and many customers chatting at once.
Uses an in-memory TMS that answers instantly, so it measures this app and not the sandbox.

    python scripts/bench.py [customers]
"""
import asyncio
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
os.environ.update(NDR_SKIP_DOTENV="1", TMS_RATE_PER_MIN="1000000", TMS_BACKOFF_BASE_S="0", OPS_PASSWORD="bench", POLLER_ENABLED="false")

import logging

logging.disable(logging.WARNING)
import httpx
from mock_tms import MockTms

from app import config, db, ingest, main, tms


def report(name: str, times: list[float]) -> None:
    times.sort()
    print(f"  {name:34} p50 {statistics.median(times) * 1000:7.1f} ms   p95 {times[int(len(times) * .95) - 1] * 1000:7.1f} ms")


async def run(customers: int) -> None:
    db_file = ROOT / "data" / "bench.db"
    for f in db_file.parent.glob("bench.db*"):
        f.unlink()
    db.connect(str(db_file))
    fake = MockTms()
    config.TMS_API_KEY = "bench"
    tms._clients["bench"] = tms.TmsClient("bench", transport=fake.transport)
    reasons = ["CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED", "COD_NOT_READY", "CUSTOMER_REFUSED"]
    for i in range(2000):
        fake.add(f"B{i}", reasons[i % 5])
    start = time.perf_counter()
    await ingest.poll(tms.client_for("bench"))
    print(f"Ingest and contact 2,000 NDRs: {time.perf_counter() - start:.2f} s")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://bench") as web:
        await web.post("/api/login", json={"username": "ops", "password": "bench"})
        tokens = [r["token"] for r in db.rows("SELECT c.token FROM conversations c JOIN ndrs n USING (awb, attempt_no) "
                                              "WHERE n.reason_code='CUSTOMER_NOT_REACHABLE' LIMIT ?", min(customers, 400))]
        turns: list[float] = []

        async def customer(token: str) -> None:
            for text in ("kal shaam ko bhej do", "haan sahi hai"):
                t = time.perf_counter()
                (await web.post(f"/api/chat/{token}", json={"text": text})).raise_for_status()
                turns.append(time.perf_counter() - t)

        start = time.perf_counter()
        await asyncio.gather(*(customer(t) for t in tokens))
        total = time.perf_counter() - start
        booked = db.one("SELECT COUNT(*) AS n FROM conversations WHERE outcome='reattempt'")["n"]
        print(f"{len(tokens)} customers at the same moment: {booked} booked, {len(turns) / total:.0f} messages/s")
        report("reply under that burst", turns)

        conv = db.one("SELECT id FROM conversations LIMIT 1")["id"]
        print("Console on 2,000 conversations:")
        for name, path in (("metrics", "/api/ops/metrics"), ("list", "/api/ops/conversations"), ("search", "/api/ops/conversations?q=kavya"),
                           ("one conversation", f"/api/ops/conversations/{conv}")):
            times = []
            for _ in range(40):
                t = time.perf_counter()
                (await web.get(path)).raise_for_status()
                times.append(time.perf_counter() - t)
            report(name, times)
    per_rescue = len([c for c in fake.calls if c[1] != "/v1/ndr"]) / booked
    print(f"TMS calls per rescue: {per_rescue:.1f}, so 30 a minute allows about {30 / per_rescue:.0f} rescues a minute per key")
    for f in db_file.parent.glob("bench.db*"):
        f.unlink()


asyncio.run(run(int(sys.argv[1]) if len(sys.argv) > 1 else 200))
