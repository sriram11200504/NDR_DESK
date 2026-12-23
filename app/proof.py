"""Proof of every write: what the customer said, what they agreed to, and what the TMS did.
Built from the timeline alone, so it shows what happened and not what we meant to happen."""


def build(events: list[dict]) -> list[dict]:
    cards: list[dict] = []
    words: list[str] = []
    retries: list[str] = []
    plan, desk, written = None, None, False
    for e in events:
        kind, d = e["type"], e["detail"]
        if kind == "customer_message":
            if written:
                words, plan, desk, written = [], None, None, False
            words.append(d["text"])
        elif kind == "asked_to_confirm":
            plan = d.get("plan")
        elif kind == "ops_action":
            desk = d.get("by")
        elif kind == "tms_write_retried":
            retries.append(d.get("problem", ""))
        elif kind == "tms_write_done":
            cards.append({"action": d["action"], "payload": d["payload"], "key": d["idempotency_key"], "at": e["at"], "words": words[-5:],
                          "plan": None if desk else plan, "desk": desk, "retries": retries, "tms_status": d.get("tms_status")})
            retries, written = [], True
    return cards


TMS_EVENTS = {"reattempt": "REATTEMPT_SCHEDULED", "address": "ADDRESS_UPDATED", "payment-mode": "PAYMENT_LINK_SENT", "rto": "RTO_CONFIRMED"}


def compare(cards: list[dict], shipment: dict) -> dict:
    """Our writes against the TMS's own timeline. Equal counts mean nothing was applied twice."""
    recorded = [t["event"] for t in shipment.get("timeline", [])]
    counts = {a: {"sent": sum(c["action"] == a for c in cards), "in_tms": recorded.count(name)}
              for a, name in TMS_EVENTS.items() if any(c["action"] == a for c in cards) or name in recorded}
    return {"status": shipment.get("status"), "next_attempt": shipment.get("next_attempt"), "timeline": shipment.get("timeline", []),
            "counts": counts, "match": all(c["sent"] == c["in_tms"] for c in counts.values())}
