"""Background work: NDR polling, reminders and the write outbox."""
import asyncio
import logging
import time
from datetime import timedelta

from . import agent, config, db
from .dates import iso, parse_iso, utcnow
from .tms import TmsClient, TmsRejected, TmsUnavailable, client_for

log = logging.getLogger("ingest")
wake = asyncio.Event()  # set by the webhook: a hint to poll now. The feed stays the source of truth.
state = {"last_poll_at": None, "last_sweep_at": None, "last_error": None, "open_in_tms": None}


def take(ndrs: list[dict], channel: str = "live") -> int:
    """Store new NDRs (deduplicated on awb + attempt_no) and message those customers."""
    new = 0
    oldest = utcnow() - timedelta(hours=config.AUTO_CONTACT_MAX_AGE_HOURS)
    db.run("BEGIN")
    try:
        for n in ndrs:
            fresh = agent.save_ndr(n)
            new += fresh
            if fresh and (not config.AUTO_CONTACT_MAX_AGE_HOURS or parse_iso(n["attempted_at"]) >= oldest):
                agent.start(n["awb"], n.get("attempt_no", 1), channel=channel)
        db.run("COMMIT")
    except Exception:
        db.run("ROLLBACK")
        raise
    return new


async def poll(tms: TmsClient, first_page: int = 1) -> int:
    """Read the feed from `first_page` until next_page is null. Returns how many NDRs were new."""
    page: int | None = first_page
    new = 0
    while page:
        data = await tms.ndr_page(page)
        state["open_in_tms"] = data.get("total")
        new += take(data["data"])
        page = data.get("next_page")
    state["last_poll_at"] = iso(utcnow())
    return new


async def poll_loop() -> None:
    """Full sweep at start and every FULL_SWEEP_INTERVAL_S. In between, read only the tail: the feed
    appends new NDRs at the end, so that is 1-2 requests a minute instead of 40+. The tail starts one page
    early because pages shift as NDRs close; the sweep catches anything that still slips past."""
    tms = client_for(config.TMS_API_KEY)
    next_sweep = 0.0
    while True:
        try:
            if time.monotonic() >= next_sweep:
                new = await poll(tms)
                next_sweep = time.monotonic() + config.FULL_SWEEP_INTERVAL_S
                state["last_sweep_at"] = iso(utcnow())
            else:
                last_page = -(-(state["open_in_tms"] or 1) // 50)
                new = await poll(tms, max(1, last_page - 1))
            state["last_error"] = None
            if new:
                log.info("%d new NDRs", new)
        except (TmsUnavailable, TmsRejected) as err:
            state["last_error"] = str(err)
            log.warning("poll failed: %s", err)
        except Exception:
            state["last_error"] = "internal error"
            log.exception("poll crashed")
        try:
            await asyncio.wait_for(wake.wait(), config.POLL_INTERVAL_S)
        except asyncio.TimeoutError:
            pass
        wake.clear()


async def tick_loop() -> None:
    while True:
        for job in (agent.process_timeouts, agent.process_outbox):
            try:
                await job()
            except Exception:
                log.exception("%s crashed", job.__name__)
        await asyncio.sleep(15)


async def register_webhook() -> None:
    if config.PUBLIC_BASE_URL.startswith("https://"):
        try:
            await client_for(config.TMS_API_KEY).request(
                "POST", "/v1/webhooks", json={"url": f"{config.PUBLIC_BASE_URL}/webhooks/tms"}, background=True)
        except (TmsUnavailable, TmsRejected) as err:
            log.warning("webhook not registered, polling only: %s", err)
