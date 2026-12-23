"""Pilot metrics for the ops console."""
import time
from statistics import median

from . import config, db
from .dates import parse_iso

CHANNELS = {"live": ("live",), "sim": ("sim",), "eval": ("eval",), "all": ("live", "sim", "eval")}


def _minutes(start: str, end: str) -> float:
    return (parse_iso(end) - parse_iso(start)).total_seconds() / 60


_cache: dict[str, tuple[float, dict]] = {}


def cached(channel: str) -> dict:
    """Every open console asks every few seconds: compute once and share the answer."""
    if channel not in CHANNELS:
        channel = "live"
    at, value = _cache.get(channel, (0.0, {}))
    if not value or time.monotonic() - at > 3:
        value = compute(channel)
        _cache[channel] = (time.monotonic(), value)
    return value


def compute(channel: str = "live") -> dict:
    """rescued  = a re-attempt is booked in the TMS because of the chat
    resolved = the customer gave a final answer that is in the TMS (re-attempt or return)"""
    chosen = CHANNELS.get(channel, CHANNELS["live"])
    marks = ",".join("?" * len(chosen))
    convs = db.rows(f"SELECT c.status, c.outcome, c.created_at, c.resolved_at, c.reminder_at, c.last_customer_at, c.handoffs, "
                    f"c.last_outbound_at AS sent, n.attempted_at, n.first_seen_at FROM conversations c JOIN ndrs n USING (awb, attempt_no) WHERE c.channel IN ({marks})", *chosen)
    contacted = [c for c in convs if c["sent"]]
    replied = [c for c in contacted if c["last_customer_at"]]
    rescued = [c for c in contacted if c["outcome"] == "reattempt"]
    returned = [c for c in contacted if c["outcome"] == "rto"]
    resolved = [c for c in rescued + returned if c["resolved_at"]]
    llm = db.one(f"SELECT COALESCE(SUM(l.cost_inr),0) AS cost, COUNT(*) AS calls FROM llm_calls l JOIN conversations c "
                 f"ON c.id=l.conversation_id WHERE c.channel IN ({marks})", *chosen)
    # Only the opener and the reminder are business-initiated; replies inside a chat are not billed.
    messaging = config.MSG_COST_INR * sum(1 + bool(c["reminder_at"]) for c in contacted)
    ops = config.OPS_COST_PER_HANDOFF_INR * sum(c["handoffs"] for c in contacted)
    bot_cost = llm["cost"] + messaging

    def share(part: list, whole: list) -> float | None:
        return round(100 * len(part) / len(whole), 1) if whole else None

    outcomes: dict[str, int] = {}
    for c in convs:
        name = c["outcome"] or {"active": "waiting", "needs_human": "needs_human"}.get(c["status"], c["status"])
        outcomes[name] = outcomes.get(name, 0) + 1
    return {
        "channel": channel, "ndrs": len(convs), "contacted": len(contacted), "replied": len(replied),
        "resolved": len(resolved), "rescued": len(rescued), "returned": len(returned),
        "needs_human": sum(c["status"] == "needs_human" for c in convs),
        "rescued_pct_of_contacted": share(rescued, contacted), "rescued_pct_of_replied": share(rescued, replied),
        "contacted_30min_of_failure_pct": share([c for c in contacted if _minutes(c["attempted_at"], c["created_at"]) <= 30], contacted),
        "contacted_30min_of_feed_pct": share([c for c in contacted if _minutes(c["first_seen_at"], c["created_at"]) <= 30], contacted),
        "median_minutes_to_resolve": round(median(_minutes(c["created_at"], c["resolved_at"]) for c in resolved), 1) if resolved else None,
        "outcomes": outcomes,
        "cost": {"llm_inr": round(llm["cost"], 2), "llm_calls": llm["calls"], "messaging_inr": round(messaging, 2), "ops_inr": round(ops, 2),
                 "bot_per_rescue_inr": round(bot_cost / len(rescued), 2) if rescued else None,
                 "total_per_rescue_inr": round((bot_cost + ops) / len(rescued), 2) if rescued else None,
                 "assumptions": {"inr_per_message": config.MSG_COST_INR, "inr_per_ops_handoff": config.OPS_COST_PER_HANDOFF_INR,
                                 "usd_inr": config.USD_INR}},
    }
