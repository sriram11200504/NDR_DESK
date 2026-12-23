"""An in-memory TMS that behaves like the sandbox, plus failures we can switch on.
Response shapes and error codes were copied from the real sandbox on 22 Dec 2026."""
import json
from datetime import date, timedelta

import httpx

from app.dates import ist_now

UNSERVICEABLE = {"999999", "600001"}


class MockTms:
    def __init__(self):
        self.ndrs: list[dict] = []
        self.ships: dict[str, dict] = {}
        self.replays: dict[str, dict] = {}
        self.calls: list[tuple[str, str]] = []
        self.applied: list[tuple[str, str, dict]] = []  # writes that really changed state
        self.fail_next: list = []  # items: an int status, "drop" (apply, then lose the response) or "timeout"
        self.fail_writes: list = []  # the same, but only for POSTs
        self.transport = httpx.MockTransport(self.handle)

    def add(self, awb: str, reason: str = "CUSTOMER_NOT_REACHABLE", **over) -> dict:
        ndr = {"ndr_id": f"N{awb}", "awb": awb, "brand": "Plum", "reason_code": reason, "courier_remark": "test", "attempt_no": 1,
               "attempted_at": "2026-12-22T04:00:00.000Z", "payment_mode": "COD", "cod_amount": 399,
               "customer": {"name": "Kavya Sharma", "phone": f"98{len(self.ndrs):08d}", "preferred_language": "en"},
               "address": {"line1": "108, Civil Lines", "city": "Mumbai", "pincode": "400013"},
               "items": [{"sku": "S1", "name": "Kurta", "qty": 1}]} | over
        self.ndrs.append(ndr)
        self.ships[awb] = {"awb": awb, "status": "NDR", "next_attempt": None, "address": dict(ndr["address"]), "payment_mode": "COD",
                           "payment_link": None, "opted_out": False, "timeline": [{"event": "DELIVERY_FAILED"}]}
        return ndr

    def writes(self, awb: str) -> list[tuple[str, dict]]:
        return [(action, payload) for a, action, payload in self.applied if a == awb]

    def handle(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path))
        queue = self.fail_writes if req.method == "POST" and self.fail_writes else self.fail_next
        failure = queue.pop(0) if queue else None
        if isinstance(failure, int):
            return httpx.Response(failure, json={"error": {"code": "INTERNAL", "message": "Upstream timeout"}}, headers={"Retry-After": "0"})
        if failure == "timeout":
            raise httpx.ReadTimeout("slow", request=req)
        response = self.route(req)
        if failure == "drop":
            raise httpx.RemoteProtocolError("response dropped", request=req)
        return response

    def route(self, req: httpx.Request) -> httpx.Response:
        def error(status, code):
            return httpx.Response(status, json={"error": {"code": code, "message": code}})

        parts = req.url.path.strip("/").split("/")
        if parts[1] == "ndr":
            q = req.url.params
            if "awb" in q:
                found = [n for n in self.ndrs if n["awb"] == q["awb"]]
                return httpx.Response(200, json={"data": found, "next_page": None, "total": len(found)})
            page, size = int(q["page"]), int(q["per_page"])
            chunk = self.ndrs[(page - 1) * size: page * size]
            return httpx.Response(200, json={"data": chunk, "total": len(self.ndrs), "next_page": page + 1 if page * size < len(self.ndrs) else None})
        if parts[1] == "pincodes":
            valid = len(parts[2]) == 6
            return httpx.Response(200, json={"pincode": parts[2], "valid": valid, "serviceable": valid and parts[2] not in UNSERVICEABLE})
        ship = self.ships.get(parts[2])
        if not ship:
            return error(404, "NOT_FOUND")
        if req.method == "GET":
            return httpx.Response(200, json=ship)
        action, body, key = parts[3], json.loads(req.content), req.headers.get("Idempotency-Key")
        if key in self.replays:
            return httpx.Response(200, json=self.replays[key])
        if ship["opted_out"] and action != "opt-out":
            return error(409, "OPTED_OUT")
        if action == "reattempt":
            day, today = date.fromisoformat(body["date"]), ist_now().date()
            if not today <= day <= today + timedelta(days=3) or day.weekday() == 6:
                return error(422, "BAD_DATE")
            ship.update(status="REATTEMPT_SCHEDULED", next_attempt={"date": body["date"], "slot": body["slot"]})
        elif action == "address":
            if body["pincode"] in UNSERVICEABLE:
                return error(422, "NOT_SERVICEABLE")
            ship["address"] = body
        elif action == "payment-mode":
            ship.update(payment_mode="PREPAID_PENDING", payment_link=f"https://pay.example/{parts[2]}")
        elif action == "rto":
            ship["status"] = "RTO_CONFIRMED"
        elif action == "opt-out":
            ship["opted_out"] = True
        self.applied.append((parts[2], action, body))
        ship["timeline"].append({"event": action})
        response = json.loads(json.dumps(ship))
        if key:
            self.replays[key] = response
        return httpx.Response(200, json=response)
