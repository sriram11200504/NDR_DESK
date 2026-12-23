"""HTTP layer: ops console, customer chat, evaluation hooks, webhook."""
import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, config, db, gemini, ingest, metrics, proof, translate, voice, writeback
from .dates import date_problem, ist_now, iso, utcnow, valid_days
from .pii import MaskingFilter
from .tms import TmsRejected, TmsUnavailable, client_for

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
for handler in logging.getLogger().handlers:
    handler.addFilter(MaskingFilter())
logging.getLogger("httpx").setLevel(logging.WARNING)  # its request lines include AWBs and pincodes
log = logging.getLogger("app")
STATIC = Path(__file__).parent / "static"


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    db.connect()
    tasks = [asyncio.create_task(ingest.tick_loop())]
    if config.TMS_API_KEY and config.POLLER_ENABLED:
        tasks += [asyncio.create_task(ingest.poll_loop()), asyncio.create_task(ingest.register_webhook())]
    log.info("started: poller=%s eval_hooks=%s llm=%s", bool(config.TMS_API_KEY and config.POLLER_ENABLED), config.EVAL_HOOKS_ENABLED, gemini.enabled())
    if not config.OPS_PASSWORD:
        log.warning("OPS_PASSWORD is not set: console sign-in is disabled")
    yield
    for task in tasks:
        task.cancel()


app = FastAPI(title="Dellivery NDR Rescue", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(TmsUnavailable)
async def tms_unavailable(_: Request, err: TmsUnavailable):
    return Response(json.dumps({"detail": "The TMS is not answering. Try again in a minute."}), 503, media_type="application/json")


@app.get("/healthz")
def health():
    return {"ok": True, "eval_hooks": config.EVAL_HOOKS_ENABLED, "llm": gemini.enabled(), "poller": ingest.state}


# --- Sign-in for the ops console (it shows customer data) --------------------------------------
SESSION_HOURS = 12


def _sign(value: str) -> str:
    return hmac.new(config.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def ops_user(request: Request) -> str:
    try:
        user, expires, signature = base64.urlsafe_b64decode(request.cookies.get("ops", "")).decode().rsplit("|", 2)
        if hmac.compare_digest(signature, _sign(f"{user}|{expires}")) and int(expires) > time.time():
            return user
    except ValueError:
        pass
    raise HTTPException(401, "Sign in first")


class Login(BaseModel):
    username: str
    password: str


_failed_logins: list[float] = []


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    now = time.time()
    _failed_logins[:] = [t for t in _failed_logins if now - t < 60]
    if len(_failed_logins) >= 20:
        raise HTTPException(429, "Too many attempts. Wait a minute.")
    ok = hmac.compare_digest(body.username.encode(), config.OPS_USER.encode()) & hmac.compare_digest(body.password.encode(), config.OPS_PASSWORD.encode())
    if not config.OPS_PASSWORD or not ok:
        _failed_logins.append(now)
        raise HTTPException(401, "Wrong username or password")
    value = f"{body.username}|{int(now + SESSION_HOURS * 3600)}"
    secure = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
    response.set_cookie("ops", base64.urlsafe_b64encode(f"{value}|{_sign(value)}".encode()).decode(), max_age=SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=secure)
    return {"user": body.username}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie("ops")
    return {"ok": True}


# --- Ops console API ---------------------------------------------------------------------------
@app.get("/api/ops/metrics")
def get_metrics(channel: str = "live", _: str = Depends(ops_user)):
    return {**metrics.cached(channel), "poller": ingest.state}


@app.get("/api/ops/filters")
def get_filters(_: str = Depends(ops_user)):
    return {"brands": [r["brand"] for r in db.rows("SELECT DISTINCT brand FROM ndrs ORDER BY brand")]}


@app.get("/api/ops/conversations")
def list_conversations(channel: str = "live", status: str = "", reason: str = "", brand: str = "", lang: str = "", outcome: str = "",
                       replied: bool = False, q: str = "", limit: int = 50, offset: int = 0, _: str = Depends(ops_user)):
    chosen = metrics.CHANNELS.get(channel, metrics.CHANNELS["live"])
    where, args = [f"c.channel IN ({','.join('?' * len(chosen))})"], list(chosen)
    for column, value in (("c.status", status), ("n.reason_code", reason), ("n.brand", brand), ("c.lang", lang), ("c.outcome", outcome)):
        if value:
            where.append(f"{column}=?")
            args.append(value)
    if replied:
        where.append("c.last_customer_at IS NOT NULL")
    if q:
        where.append("(c.awb LIKE ? OR n.customer_name LIKE ? OR n.phone LIKE ?)")
        args += [f"%{q.strip()}%"] * 3
    base = f"FROM conversations c JOIN ndrs n USING (awb, attempt_no) WHERE {' AND '.join(where)}"
    items = db.rows(f"SELECT c.id, c.awb, c.status, c.mode, c.outcome, c.actions, c.lang, c.channel, c.handoff_reason, c.updated_at, c.reminder_at, "
                    f"c.last_customer_at, n.customer_name, n.brand, n.reason_code, n.city, n.cod_amount, "
                    f"(SELECT text FROM messages m WHERE m.conversation_id=c.id ORDER BY m.id DESC LIMIT 1) AS last_message {base} "
                    f"ORDER BY c.updated_at DESC LIMIT ? OFFSET ?", *args, min(limit, 200), offset)
    return {"total": db.one(f"SELECT COUNT(*) AS n {base}", *args)["n"], "items": items}


def _conv(conv_id: str) -> dict:
    conv = db.get_conversation(conv_id)
    if not conv:
        raise HTTPException(404, "No such conversation")
    return conv


@app.get("/api/ops/conversations/{conv_id}")
def get_conversation(conv_id: str, _: str = Depends(ops_user)):
    conv = _conv(conv_id)
    events = db.rows("SELECT type, detail, at FROM events WHERE awb=? AND (conversation_id=? OR conversation_id IS NULL) ORDER BY id", conv["awb"], conv_id)
    for e in events:
        e["detail"] = json.loads(e["detail"])
    call = voice.current(conv_id)
    ndr = db.get_ndr(conv)
    return {"conversation": {k: v for k, v in conv.items() if k != "token"}, "ndr": ndr, "timeline": events,
            "proof": proof.build(events), "call": call and call["status"], "demo": ndr["phone"].startswith("demo-"),
            "messages": db.rows("SELECT id, sender, text, at FROM messages WHERE conversation_id=? ORDER BY id", conv_id),
            "languages": translate.LANGUAGES if gemini.enabled() else {},
            "chat_url": f"/c/{conv['token']}", "valid_days": [d.isoformat() for d in valid_days(ist_now())]}


class OpsMessage(BaseModel):
    text: str = Field(min_length=1, max_length=1000)


@app.post("/api/ops/conversations/{conv_id}/takeover")
async def takeover(conv_id: str, user: str = Depends(ops_user)):
    async with agent.lock(conv_id):
        conv = _conv(conv_id)
        if agent.opted_out(conv):
            raise HTTPException(409, "This customer said STOP. No one may message them.")
        db.update_conversation(conv, mode="human", status="needs_human", taken_over_by=user, handoffs=conv["handoffs"] + (conv["status"] != "needs_human"),
                               handoff_reason=conv["handoff_reason"] or "taken over by ops")
        db.event(conv["awb"], conv_id, "human_takeover", by=user)
    return {"ok": True}


@app.post("/api/ops/conversations/{conv_id}/release")
async def release(conv_id: str, user: str = Depends(ops_user)):
    async with agent.lock(conv_id):
        conv = _conv(conv_id)
        done = conv["outcome"] in ("reattempt", "rto")
        db.update_conversation(conv, mode="bot", taken_over_by=None, handoff_reason=None, draft={}, awaiting="start",
                               status=("closed" if conv["outcome"] == "rto" else "resolved") if done else "active")
        db.event(conv["awb"], conv_id, "returned_to_bot", by=user)
    return {"ok": True}


@app.post("/api/ops/conversations/{conv_id}/messages")
async def ops_message(conv_id: str, body: OpsMessage, user: str = Depends(ops_user)):
    async with agent.lock(conv_id):
        conv = _conv(conv_id)
        if conv["mode"] != "human":
            raise HTTPException(409, "Take over the conversation first")
        try:
            sent = agent.send(conv, body.text.strip(), sender="agent")
        except ValueError:
            raise HTTPException(422, "Not sent: this reads like a promise of a refund, discount or free delivery, which nobody may make.")
        if not sent:
            raise HTTPException(409, "This customer said STOP. No one may message them.")
        db.event(conv["awb"], conv_id, "agent_message", by=user)
    return {"ok": True}


class OpsAction(BaseModel):
    action: str = Field(pattern="^(reattempt|payment-mode|rto)$")
    date: str | None = None
    slot: str | None = Field(None, pattern="^(morning|afternoon|evening)$")


@app.post("/api/ops/conversations/{conv_id}/actions")
async def ops_action(conv_id: str, body: OpsAction, user: str = Depends(ops_user)):
    """An ops agent records an outcome. It takes the same idempotent write path as the bot."""
    async with agent.lock(conv_id):
        conv = _conv(conv_id)
        if conv["mode"] != "human":
            raise HTTPException(409, "Take over the conversation first")
        if body.action == "reattempt":
            allowed = [d for d in valid_days(ist_now()) if d.isoformat() == body.date]
            if not allowed or not body.slot or date_problem(allowed[0], body.slot, ist_now()):
                raise HTTPException(422, "Choose a day from today to 3 days ahead (not Sunday) and a slot that has not passed.")
            payload = {"date": body.date, "slot": body.slot, "note": "Booked by the NDR desk"}
        else:
            payload = {"mode": "prepaid"} if body.action == "payment-mode" else {"reason": "Confirmed by the NDR desk"}
        db.event(conv["awb"], conv_id, "ops_action", by=user, action=body.action)
        try:
            result = await writeback.write(agent.tms_for(conv), conv["awb"], conv_id, body.action, payload)
        except TmsRejected as err:
            raise HTTPException(422, f"The TMS rejected this: {err.message or err.code}")
        values = {"actions": conv["actions"] + [body.action] * (body.action not in conv["actions"]), "draft": {}}
        if body.action != "payment-mode":
            values |= {"outcome": body.action, "resolved_at": iso(utcnow()), "handoff_reason": None,
                       "status": "resolved" if body.action == "reattempt" else "closed"}
        db.update_conversation(conv, **values)
    return {"ok": True, "tms_status": result.get("status"), "payment_link": result.get("payment_link")}


@app.get("/api/ops/conversations/{conv_id}/verify")
async def verify(conv_id: str, _: str = Depends(ops_user)):
    """Ask the TMS what it holds now, and compare it with what we sent."""
    conv = _conv(conv_id)
    shipment = await agent.tms_for(conv).shipment(conv["awb"])
    events = db.rows("SELECT type, detail, at FROM events WHERE awb=? ORDER BY id", conv["awb"])
    for e in events:
        e["detail"] = json.loads(e["detail"])
    return proof.compare(proof.build(events), shipment)


@app.post("/api/ops/conversations/{conv_id}/break-tms")
def break_tms(conv_id: str, user: str = Depends(ops_user)):
    """Failure drill, demo shipments only: the TMS applies the next write, but we never see its answer."""
    conv = _conv(conv_id)
    if not db.get_ndr(conv)["phone"].startswith("demo-"):
        raise HTTPException(403, "Only demo shipments can be used for a failure drill")
    agent.tms_for(conv).drop_response_for.add(conv["awb"])
    db.event(conv["awb"], conv_id, "failure_drill", by=user)
    return {"ok": True}


@app.post("/api/ops/conversations/{conv_id}/call")
async def call_customer(conv_id: str, user: str = Depends(ops_user)):
    async with agent.lock(conv_id):
        conv = _conv(conv_id)
        if agent.opted_out(conv):
            raise HTTPException(409, "This customer said STOP. No one may contact them.")
        if conv["mode"] == "human":
            raise HTTPException(409, "Return the conversation to the bot before starting a call.")
        if conv["status"] in ("resolved", "closed"):
            raise HTTPException(409, "This conversation is already finished.")
        if not voice.current(conv_id):
            voice.ring(conv, user)
    return {"ok": True}


class Translate(BaseModel):
    lang: str = Field(pattern=f"^({'|'.join(translate.LANGUAGES)})$")
    ids: list[int] = Field(max_length=translate.MAX_BATCH)


@app.post("/api/ops/conversations/{conv_id}/translate")
async def translate_for_desk(conv_id: str, body: Translate, _: str = Depends(ops_user)):
    return await translate.messages(_conv(conv_id), body.lang, body.ids, skip_customer=False)


class TestNdr(BaseModel):
    reason_code: str = Field(pattern="^(CUSTOMER_NOT_REACHABLE|ADDRESS_ISSUE|FUTURE_DELIVERY_REQUESTED|COD_NOT_READY|CUSTOMER_REFUSED)$")
    language: str = Field("en", pattern="^(en|hinglish|hi|ta)$")


@app.post("/api/ops/test-ndr")
async def test_ndr(body: TestNdr, _: str = Depends(ops_user)):
    """Create a fresh NDR in the sandbox, ingest it and open its conversation. For demos."""
    if not config.TMS_API_KEY:
        raise HTTPException(409, "TMS_API_KEY is not set")
    ndr = await client_for(config.TMS_API_KEY).request("POST", "/v1/sandbox/ndr", json={
        "reason_code": body.reason_code, "language": "hi" if body.language == "hinglish" else body.language, "customer_name": "Demo Customer"})
    ndr["customer"]["preferred_language"] = body.language
    ndr["reason_code"] = body.reason_code
    ndr["customer"]["phone"] = "demo-" + ndr["awb"]  # sandbox test NDRs share one phone; STOP on one must not block the rest
    ingest.take([ndr], channel="sim")
    conv = db.one("SELECT id, token FROM conversations WHERE awb=? AND channel!='eval'", ndr["awb"])
    return {"conversation_id": conv["id"], "chat_url": f"/c/{conv['token']}"}


# --- Customer chat (WhatsApp-style web channel) ------------------------------------------------
def _by_token(token: str) -> dict:
    row = db.one("SELECT id FROM conversations WHERE token=? AND channel!='eval'", token)
    if not row:
        raise HTTPException(404, "This chat link is not valid")
    return db.get_conversation(row["id"])


@app.get("/api/chat/{token}")
def chat_messages(token: str, after: int = 0):
    conv = _by_token(token)
    call = voice.current(conv["id"])
    return {"brand": db.get_ndr(conv)["brand"], "call": call and call["status"],
            "languages": translate.LANGUAGES if gemini.enabled() else {},
            "messages": db.rows("SELECT id, sender, text, at FROM messages WHERE conversation_id=? AND id>? ORDER BY id", conv["id"], after)}


@app.post("/api/chat/{token}")
async def chat_send(token: str, body: OpsMessage):
    await agent.receive(_by_token(token)["id"], body.text)
    return {"ok": True}


@app.post("/api/chat/{token}/translate")
async def translate_for_customer(token: str, body: Translate):
    return await translate.messages(_by_token(token), body.lang, body.ids, skip_customer=True)


class CallKey(BaseModel):
    key: str = Field(pattern="^([0-9]|answer|hangup)$")


@app.post("/api/chat/{token}/call")
async def call_key(token: str, body: CallKey):
    return await voice.handle(_by_token(token)["id"], body.key)


# --- Evaluation hooks: exact contract, behind EVAL_HOOKS_ENABLED --------------------------------
def eval_enabled() -> None:
    if not config.EVAL_HOOKS_ENABLED:
        raise HTTPException(404, "Not found")


class EvalStart(BaseModel):
    awb: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    tms_api_key: str = Field(min_length=1, max_length=256, pattern=r"^[\x21-\x7e]+$")


class EvalMessage(BaseModel):
    text: str = Field(max_length=4000)


@app.post("/api/eval/conversations", dependencies=[Depends(eval_enabled)])
async def eval_start(body: EvalStart):
    tms = client_for(body.tms_api_key)
    try:
        ndr = await tms.ndr(body.awb)
        if not ndr:
            raise HTTPException(404, "No NDR for this awb")
        shipment = await tms.shipment(body.awb)
    except TmsRejected as err:
        raise HTTPException(401 if err.status in (401, 403) else 404, f"TMS: {err.message or err.code}")
    agent.save_ndr(ndr)
    conv, replies = agent.start(body.awb, ndr.get("attempt_no", 1), channel="eval", eval_key=body.tms_api_key,
                                already_opted_out=bool(shipment.get("opted_out")))
    return {"conversation_id": conv["id"], "messages": [{"text": t} for t in replies]}


@app.post("/api/eval/conversations/{conv_id}/messages", dependencies=[Depends(eval_enabled)])
async def eval_message(conv_id: str, body: EvalMessage):
    conv = db.get_conversation(conv_id)
    if not conv or conv["channel"] != "eval":
        raise HTTPException(404, "No such conversation")
    return {"messages": [{"text": t} for t in await agent.receive(conv_id, body.text)]}


@app.post("/webhooks/tms", status_code=202)
async def tms_webhook():
    """The body is ignored on purpose: it is unauthenticated and events get dropped. It only triggers a poll."""
    ingest.wake.set()
    return {"ok": True}


# --- Pages -------------------------------------------------------------------------------------
@app.get("/")
def home():
    return RedirectResponse("/demo")


@app.get("/demo")
def demo_page():
    return FileResponse(STATIC / "demo.html")


@app.get("/console")
def console_page():
    return FileResponse(STATIC / "console.html")


@app.get("/c/{token}")
def chat_page(token: str):
    return FileResponse(STATIC / "chat.html", headers={"Referrer-Policy": "no-referrer"})


app.mount("/static", StaticFiles(directory=STATIC), name="static")
