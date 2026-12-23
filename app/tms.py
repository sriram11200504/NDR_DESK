"""TMS client: rate limit, retries, pagination, idempotent writes."""
import asyncio
import logging
import random
import time
from collections import deque

import httpx

from . import config

log = logging.getLogger("tms")


class TmsUnavailable(Exception):
    """Every retry failed. A write in this state may or may not have been applied."""


class TmsRejected(Exception):
    """The TMS answered with a 4xx: retrying the same call is pointless."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message = status, code, message


class RateLimiter:
    """Sliding window. Background work (polling) may use only 2/3 of the budget, so a
    customer waiting for a reply never queues behind a feed sweep."""

    def __init__(self, limit: int, window_s: float = 60.5):
        self.limit, self.window = limit, window_s
        self.calls: deque[float] = deque()
        self.paused_until = 0.0

    def pause(self, seconds: float) -> None:
        self.paused_until = max(self.paused_until, time.monotonic() + seconds)

    async def acquire(self, background: bool = False) -> None:
        cap = max(1, self.limit * 2 // 3) if background else self.limit
        while True:
            now = time.monotonic()
            while self.calls and now - self.calls[0] >= self.window:
                self.calls.popleft()
            if now >= self.paused_until and len(self.calls) < cap:
                self.calls.append(now)
                return
            wait = self.paused_until - now
            if len(self.calls) >= cap:
                wait = max(wait, self.calls[len(self.calls) - cap] + self.window - now)
            await asyncio.sleep(max(wait, 0.01))


class TmsClient:
    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self.limiter = RateLimiter(config.TMS_RATE_PER_MIN)
        self.drop_response_for: set[str] = set()  # AWBs in a failure drill (see main.break_tms)
        self._pincodes: dict[str, tuple[float, dict]] = {}
        self.http = httpx.AsyncClient(
            base_url=config.TMS_BASE_URL, timeout=config.TMS_TIMEOUT_S, transport=transport,
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": "ndr-rescue/1.0"})

    async def request(self, method: str, path: str, *, json=None, params=None,
                      idempotency_key: str | None = None, background: bool = False, on_retry=None) -> dict:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        failures = throttled = 0
        while True:
            await self.limiter.acquire(background)
            try:
                res = await self.http.request(method, path, json=json, params=params, headers=headers)
                if self.drop_response_for and method == "POST" and res.status_code < 400:
                    awb = path.split("/")[3]
                    if awb in self.drop_response_for:  # the TMS did the work; pretend the answer never arrived
                        self.drop_response_for.discard(awb)
                        raise httpx.RemoteProtocolError("response dropped by failure drill")
            except httpx.TransportError as err:  # timeout, reset, or a dropped response
                problem = type(err).__name__
            else:
                if res.status_code == 429:
                    throttled += 1
                    if throttled > 5:
                        raise TmsUnavailable(f"{method} {path}: still rate limited")
                    try:
                        delay = float(res.headers.get("Retry-After", "5"))
                    except ValueError:
                        delay = 5.0
                    self.limiter.pause(min(delay, 60))
                    continue
                if res.status_code < 400:
                    try:
                        return res.json()
                    except ValueError:
                        problem = "unreadable body"
                elif res.status_code < 500:
                    try:
                        err = res.json().get("error", {})
                    except ValueError:
                        err = {}
                    raise TmsRejected(res.status_code, err.get("code", "UNKNOWN"), err.get("message", ""))
                else:
                    problem = str(res.status_code)
            failures += 1
            log.warning("%s %s failed (%s), attempt %d", method, path.rsplit("/", 1)[0], problem, failures)
            if failures >= config.TMS_MAX_ATTEMPTS:
                raise TmsUnavailable(f"{method} {path}: {problem}")
            if on_retry:
                on_retry(problem)
            backoff = min(config.TMS_BACKOFF_BASE_S * 2 ** (failures - 1), 8)
            await asyncio.sleep(backoff * random.uniform(0.75, 1.25))

    # Reads
    async def ndr_page(self, page: int, background: bool = True) -> dict:
        return await self.request("GET", "/v1/ndr", background=background,
                                  params={"status": "open", "page": page, "per_page": 50})

    async def ndr(self, awb: str) -> dict | None:
        found = (await self.request("GET", "/v1/ndr", params={"awb": awb}))["data"]
        return max(found, key=lambda n: n["attempt_no"]) if found else None

    async def shipment(self, awb: str) -> dict:
        return await self.request("GET", f"/v1/shipments/{awb}")

    async def pincode(self, pincode: str) -> dict:
        """Serviceability rarely changes, so remember it for an hour and save the rate budget."""
        cached = self._pincodes.get(pincode)
        if cached and time.monotonic() - cached[0] < 3600:
            return cached[1]
        info = await self.request("GET", f"/v1/pincodes/{pincode}")
        self._pincodes[pincode] = (time.monotonic(), info)
        return info

    # Writes: the caller must supply the idempotency key (see writeback.py)
    async def write(self, awb: str, action: str, payload: dict, key: str, on_retry=None) -> dict:
        return await self.request("POST", f"/v1/shipments/{awb}/{action}", json=payload, idempotency_key=key, on_retry=on_retry)


_clients: dict[str, TmsClient] = {}


def client_for(api_key: str) -> TmsClient:
    """One client, and so one rate limiter, per API key."""
    if api_key not in _clients:
        _clients[api_key] = TmsClient(api_key)
    return _clients[api_key]
