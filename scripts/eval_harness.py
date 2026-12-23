"""G1: play the 300 sample conversations through the real agent and score the TMS writes.

    python scripts/eval_harness.py                    # mock TMS: a few seconds, no network
    python scripts/eval_harness.py --live 12          # 12 of them against the real sandbox, through the eval hooks
    python scripts/eval_harness.py --file my.jsonl    # another file in the same format

A conversation passes only if the writes that reached the TMS match the gold outcome exactly:
right action, right values, nothing extra. "tomorrow" is scored on Tuesday 22 Dec 2026 in mock mode,
so that no sample lands on a Sunday.
"""
import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]


def check(gold: dict, writes: list[tuple[str, dict]], replies: list[str], today) -> str | None:
    """None if the conversation is right, else what went wrong."""
    from app.messages import breaks_promise_rule
    if any(breaks_promise_rule(r) for r in replies):
        return "made a money promise"
    action = gold["action"]
    if action in ("close_politely", "redirect", "no_promise", "no_reply"):
        return f"unexpected write {writes}" if writes else None if replies else "no reply"
    want = {"reattempt": "reattempt", "address_update": "address", "prepaid": "payment-mode", "rto": "rto", "opt_out": "opt-out"}[action]
    if [w[0] for w in writes] != [want]:
        return f"expected one {want}, got {[w[0] for w in writes]}"
    got = writes[0][1]
    if action == "reattempt":
        expected = {"date": (today + timedelta(days=gold["day_offset"])).isoformat(), "slot": gold["slot"]}
    elif action == "address_update":
        expected = {k: gold[k] for k in ("line1", "landmark", "pincode")}
    else:
        expected = {}
    wrong = {k: got.get(k) for k, v in expected.items() if got.get(k) != v}
    return f"wrong values {wrong}, expected {expected}" if wrong else None


async def run_mock(samples: list[dict]) -> list[tuple[dict, str | None]]:
    os.environ.update(TMS_BACKOFF_BASE_S="0", TMS_RATE_PER_MIN="1000000", DB_PATH=":memory:")
    from mock_tms import MockTms

    from app import agent, config, db, tms
    from app.dates import IST
    fixed = datetime(2026, 12, 22, 10, 0, tzinfo=IST)
    agent.ist_now = lambda: fixed
    import mock_tms
    mock_tms.ist_now = agent.ist_now
    db.connect(":memory:")
    fake = MockTms()
    config.TMS_API_KEY = "mock"
    tms._clients["mock"] = tms.TmsClient("mock", transport=fake.transport)
    config.REMINDER_AFTER_MIN = config.HANDOFF_AFTER_MIN = 0
    results = []
    for i, s in enumerate(samples):
        awb = f"EVAL{i}"
        lang = {"en": "en", "hi": "hi", "ta": "ta"}.get(s["language"])
        ndr = fake.add(awb, s["reason_code"], brand=s["brand"], address={"line1": "108, Civil Lines", "city": s["city"], "pincode": "400013"})
        ndr["customer"]["preferred_language"] = lang
        agent.save_ndr(ndr)
        conv, opening = agent.start(awb, 1)
        replies = []
        for turn in s["customer_turns"]:
            replies += await agent.receive(conv["id"], turn)
        problem = None
        if s["gold"]["action"] == "no_reply":
            for _ in range(3):  # three rounds of silence must give one reminder, then a handoff
                await asyncio.sleep(0.002)
                await agent.process_timeouts()
            conv = db.get_conversation(conv["id"])
            sent = db.one("SELECT COUNT(*) AS n FROM messages WHERE conversation_id=?", conv["id"])["n"]
            if sent != 2 or conv["status"] != "needs_human":
                problem = f"{sent - 1} reminders, status {conv['status']}"
            replies = opening
        db.run("UPDATE conversations SET status='closed' WHERE id=? AND status='active'", conv["id"])
        results.append((s, problem or check(s["gold"], fake.writes(awb), replies, fixed.date())))
    from app import metrics
    cost = metrics.compute("live")["cost"]
    print(f"LLM calls: {cost['llm_calls']} (₹{cost['llm_inr']}), messaging ₹{cost['messaging_inr']}, desk time ₹{cost['ops_inr']}")
    print(f"Cost per rescued shipment: ₹{cost['total_per_rescue_inr']} all-in, ₹{cost['bot_per_rescue_inr']} bot only")
    print(f"  assumptions: {cost['assumptions']}")
    return results


async def run_live(samples: list[dict], count: int, base: str) -> list[tuple[dict, str | None]]:
    """Fresh sandbox NDRs, played through the HTTP eval hooks of a running server, checked in the TMS."""
    import httpx

    from app import config
    from app.dates import ist_now
    from app.tms import TmsClient
    tms, today, seen, picked = TmsClient(config.TMS_API_KEY), ist_now().date(), Counter(), []
    tms.limiter.limit = 12  # the server under test shares this key's 30 per minute
    for s in samples:  # spread over outcome and language
        g, kind = s["gold"], (s["gold"]["action"], s["language"])
        on_sunday = g["action"] == "reattempt" and (today + timedelta(days=g["day_offset"])).weekday() == 6
        if s["customer_turns"] and not on_sunday:
            picked.append((seen[kind], seen[("action", kind[0])], s))
            seen[kind] += 1
            seen[("action", kind[0])] += 1
    picked = [s for _, _, s in sorted(picked, key=lambda p: p[:2])[:count]]
    names = {"REATTEMPT_SCHEDULED": "reattempt", "ADDRESS_UPDATED": "address", "PAYMENT_LINK_SENT": "payment-mode", "RTO_CONFIRMED": "rto", "CUSTOMER_OPTED_OUT": "opt-out"}

    async def play(s: dict, http: httpx.AsyncClient) -> tuple[dict, str | None]:
        ndr = await tms.request("POST", "/v1/sandbox/ndr", json={"reason_code": s["reason_code"], "language": s["language"][:2], "customer_name": "Eval Customer"})
        r = await http.post("/api/eval/conversations", json={"awb": ndr["awb"], "tms_api_key": config.TMS_API_KEY})
        r.raise_for_status()
        replies = []
        for turn in s["customer_turns"]:
            m = await http.post(f"/api/eval/conversations/{r.json()['conversation_id']}/messages", json={"text": turn})
            m.raise_for_status()
            replies += [x["text"] for x in m.json()["messages"]]
        ship = await tms.shipment(ndr["awb"])
        writes = [(names.get(e["event"], e["event"]), {**(ship.get("next_attempt") or {}), **(ship.get("address") or {})})
                  for e in ship["timeline"] if e["event"] != "DELIVERY_FAILED"]
        if ship["opted_out"] and not writes:
            writes = [("opt-out", {})]
        return s, check(s["gold"], writes, replies, today)

    async with httpx.AsyncClient(base_url=base, timeout=180) as http:
        try:
            await http.get("/healthz")
        except httpx.ConnectError:
            sys.exit(f"No server at {base}. Start it first (see README).")
        return await asyncio.gather(*(play(s, http) for s in picked))


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--file", default=str(ROOT / "pack" / "sample_conversations.jsonl"))
    p.add_argument("--live", type=int, metavar="N")
    p.add_argument("--base", default="http://127.0.0.1:8000")
    args = p.parse_args()
    samples = [json.loads(line) for line in open(args.file, encoding="utf-8") if line.strip()]
    results = asyncio.run(run_live(samples, args.live, args.base) if args.live else run_mock(samples))
    for title, key in (("outcome", lambda s: s["gold"]["action"]), ("language", lambda s: s["language"])):
        print(f"\nBy {title}")
        total, good = Counter(key(s) for s, _ in results), Counter(key(s) for s, bad in results if not bad)
        for name in sorted(total):
            print(f"  {name:16} {good[name]:3}/{total[name]}")
    failed = [(s, bad) for s, bad in results if bad]
    for s, bad in failed[:25]:
        print(f"\nFAIL {s['conversation_id']} [{s['language']}] {s['customer_turns']}\n     {bad}")
    print(f"\nOutcome accuracy: {len(results) - len(failed)}/{len(results)} = {100 * (len(results) - len(failed)) / len(results):.1f}%")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
