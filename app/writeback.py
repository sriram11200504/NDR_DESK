"""Idempotent write-back.

Every write is recorded as `pending` before it is sent, with a key derived from
awb + action + payload + revision. Retries, restarts and the background outbox all reuse that key,
so a write whose response was dropped is never applied twice.

Why the revision: the TMS replays the *first* response for a key. Without it, a customer who moves
Wed -> Thu -> Wed would get the cached Wednesday answer while the TMS kept Thursday. The revision
starts from the length of the TMS's own timeline, so it stays correct even if our database is lost.
"""
import hashlib
import json

from . import db
from .dates import iso, utcnow
from .tms import TmsClient, TmsRejected, TmsUnavailable


def idempotency_key(awb: str, action: str, payload: dict, revision: int) -> str:
    raw = "|".join([awb, action, json.dumps(payload, sort_keys=True, ensure_ascii=False), str(revision)])
    return hashlib.sha256(raw.encode()).hexdigest()


def applied(action: str, payload: dict, shipment: dict) -> bool:
    """Does this TMS shipment state already show the write?"""
    if action == "reattempt":
        booked = shipment.get("next_attempt") or {}
        return shipment.get("status") == "REATTEMPT_SCHEDULED" and all(
            booked.get(k) == payload[k] for k in ("date", "slot"))
    if action == "address":
        current = shipment.get("address") or {}
        return all(current.get(k) == payload[k] for k in ("line1", "landmark", "pincode"))
    if action == "payment-mode":
        return str(shipment.get("payment_mode", "")).upper().startswith("PREPAID")
    if action == "rto":
        return str(shipment.get("status", "")).startswith("RTO")
    return bool(shipment.get("opted_out"))  # opt-out


async def write(tms: TmsClient, awb: str, conv_id: str | None, action: str, payload: dict) -> dict:
    """Apply one write exactly once. Raises TmsRejected, or TmsUnavailable (left pending for the outbox)."""
    body = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    row = db.one("SELECT * FROM tms_writes WHERE awb=? AND action=? AND payload=? AND status='pending'",
                 awb, action, body)
    if row is None:
        first = db.one("SELECT 1 FROM tms_writes WHERE awb=?", awb) is None
        last = db.one("SELECT payload FROM tms_writes WHERE awb=? AND action=? AND status='done' ORDER BY id DESC", awb, action)
        base = 0
        if action != "opt-out" and (first or (last and last["payload"] == body)):
            try:
                current = await tms.shipment(awb)
            except TmsUnavailable:
                pass  # still record the write below, so the outbox can finish it
            else:
                if applied(action, payload, current):
                    db.event(awb, conv_id, "tms_write_skipped", action=action, reason="already in TMS")
                    return current
                base = len(current.get("timeline") or [])
        row = _new_row(awb, conv_id, action, payload, body, base)
    return await send(tms, row)


def _new_row(awb: str, conv_id: str | None, action: str, payload: dict, body: str, base: int = 0) -> dict:
    # A newer decision replaces an older one still waiting in the outbox.
    db.run("UPDATE tms_writes SET status='rejected', response='{\"code\":\"SUPERSEDED\"}' "
           "WHERE awb=? AND action=? AND status='pending'", awb, action)
    newest = db.one("SELECT MAX(revision) AS r FROM tms_writes WHERE awb=?", awb)["r"]
    revision = max(base, 0 if newest is None else newest + 1)
    row_id = db.insert("tms_writes", awb=awb, conversation_id=conv_id, action=action, payload=body,
                       revision=revision, idempotency_key=idempotency_key(awb, action, payload, revision),
                       status="pending", created_at=iso(utcnow()))
    return db.one("SELECT * FROM tms_writes WHERE id=?", row_id)


def _finish(row: dict, status: str, response) -> None:
    db.run("UPDATE tms_writes SET status=?, response=?, done_at=? WHERE id=?",
           status, json.dumps(response, ensure_ascii=False), iso(utcnow()), row["id"])


async def send(tms: TmsClient, row: dict) -> dict:
    awb, action, payload = row["awb"], row["action"], json.loads(row["payload"])
    for _ in range(3):
        info = {"action": action, "payload": payload, "idempotency_key": row["idempotency_key"]}
        try:
            result = await tms.write(awb, action, payload, row["idempotency_key"], on_retry=lambda problem: db.event(
                awb, row["conversation_id"], "tms_write_retried", problem=problem, **info))
        except TmsRejected as err:
            _finish(row, "rejected", {"code": err.code, "message": err.message})
            db.event(awb, row["conversation_id"], "tms_write_rejected", **info, code=err.code, message=err.message)
            raise
        except TmsUnavailable as err:
            db.event(awb, row["conversation_id"], "tms_write_pending", **info, error=str(err))
            raise
        if applied(action, payload, result):
            _finish(row, "done", result)
            db.event(awb, row["conversation_id"], "tms_write_done", **info, tms_status=result.get("status"),
                     next_attempt=result.get("next_attempt"))
            return result
        # The key was used before (for example, our database was reset) and the TMS replayed an old
        # response. Nothing was applied, so a fresh key is safe.
        _finish(row, "rejected", {"code": "STALE_REPLAY"})
        db.event(awb, row["conversation_id"], "tms_stale_replay", **info)
        row = _new_row(awb, row["conversation_id"], action, payload, row["payload"])
    raise TmsUnavailable(f"{action} for {awb} was accepted but never applied")
