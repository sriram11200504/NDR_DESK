"""The conversation agent: a small state machine.

awaiting:  start -> (slot | address) -> confirm -> TMS write -> resolved
draft:     what the customer has told us so far. Nothing is written until they confirm it.
"""
import asyncio
import logging
import secrets
import uuid
from collections import defaultdict
from datetime import date, timedelta

from . import config, db, llm, translate, writeback
from .dates import date_problem, ist_now, iso, utcnow, valid_days
from .messages import allowed_language, breaks_promise_rule, day_name, opening_language, say, slot_name
from .nlu import CITY_BY_PIN, Understanding, clean, understand
from .tms import TmsClient, TmsRejected, TmsUnavailable, client_for

log = logging.getLogger("agent")
_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
# Eval conversations use the tester's TMS key. It is a secret, so it stays in memory only.
_eval_keys: dict[str, str] = {}

MAX_CONFUSED = 3


def lock(conv_id: str) -> asyncio.Lock:
    """One message at a time per conversation, so a double-tapped "yes" cannot write twice."""
    return _locks[conv_id]


def tms_for(conv: dict) -> TmsClient:
    key = _eval_keys.get(conv["id"]) if conv["channel"] == "eval" else config.TMS_API_KEY
    if not key:
        raise TmsUnavailable("no TMS key for this conversation")
    return client_for(key)


# --- Outbound ----------------------------------------------------------------------------------
def opted_out(conv: dict) -> bool:
    if conv["outcome"] == "opted_out":
        return True
    if conv["channel"] == "eval":  # sandbox test shipments all share one phone number
        return False
    return db.one("SELECT 1 FROM opt_outs WHERE phone=?", db.get_ndr(conv)["phone"]) is not None


def send(conv: dict, text: str, sender: str = "bot", final_opt_out: bool = False) -> list[str]:
    """The only way a message reaches a customer. Enforces opt-out and the no-promises rule."""
    if opted_out(conv) and not final_opt_out:
        db.event(conv["awb"], conv["id"], "message_blocked", reason="customer opted out")
        return []
    if breaks_promise_rule(text):
        db.event(conv["awb"], conv["id"], "message_blocked", reason="promises money")
        raise ValueError("Message promises a refund, discount or free delivery")
    now = iso(utcnow())
    db.insert("messages", conversation_id=conv["id"], sender=sender, text=text, at=now, hide=translate.address_terms(conv))
    db.update_conversation(conv, last_outbound_at=now)
    return [text]


# --- Starting ----------------------------------------------------------------------------------
def save_ndr(n: dict) -> bool:
    """Store an NDR from the feed. False if this awb + attempt was already known."""
    items = n.get("items") or [{}]
    cur = db.run(
        "INSERT OR IGNORE INTO ndrs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", n["awb"], n.get("attempt_no", 1), n["ndr_id"], n["brand"],
        n["reason_code"], n.get("courier_remark"), n["attempted_at"], n.get("cod_amount"), n["customer"]["name"],
        n["customer"]["phone"], n["customer"].get("preferred_language"), n["address"].get("line1"), n["address"].get("city"),
        n["address"].get("pincode"), items[0].get("name", "parcel"), iso(utcnow()))
    if cur.rowcount:
        db.event(n["awb"], None, "ndr_received", reason=n["reason_code"], remark=n.get("courier_remark"),
                 attempt_no=n.get("attempt_no", 1), attempted_at=n["attempted_at"])
    return cur.rowcount == 1


def start(awb: str, attempt_no: int, channel: str = "live", eval_key: str | None = None,
          already_opted_out: bool = False) -> tuple[dict, list[str]]:
    """Open the conversation for one NDR and send the opener for its failure reason."""
    ndr = db.one("SELECT * FROM ndrs WHERE awb=? AND attempt_no=?", awb, attempt_no)
    brand = config.brand_config(ndr["brand"])
    now = iso(utcnow())
    conv_id = uuid.uuid4().hex
    lang = opening_language(ndr["preferred_language"], ndr["city"], brand["languages"])
    db.insert("conversations", id=conv_id, token=secrets.token_urlsafe(16), awb=awb, attempt_no=attempt_no,
              channel=channel, status="active", lang=lang, created_at=now, updated_at=now)
    if eval_key:
        _eval_keys[conv_id] = eval_key
    conv = db.get_conversation(conv_id)
    if already_opted_out or opted_out(conv):
        db.update_conversation(conv, status="closed", outcome="opted_out", resolved_at=now)
        db.event(awb, conv_id, "not_contacted", reason="customer opted out")
        return conv, []
    reason = f"open_{ndr['reason_code']}"
    if reason not in _OPENERS:
        reason = "open_CUSTOMER_NOT_REACHABLE"
    if reason == "open_COD_NOT_READY" and "prepaid" not in brand["allowed_actions"]:
        body = say("ask_slot", lang, days=_days(lang))
    else:
        body = say(reason, lang, days=_days(lang))
    greeting = say("opener", lang, **_order(ndr))
    if brand["tone"] == "warm":
        greeting = greeting.replace(",", " 👋,", 1)
    db.event(awb, conv_id, "contacted", language=lang, channel=channel)
    return conv, send(conv, f"{greeting} {body}\n{say('stop_hint', lang)}")


_OPENERS = {f"open_{r}" for r in ("CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED", "COD_NOT_READY", "CUSTOMER_REFUSED")}


def _order(ndr: dict) -> dict:
    return {"name": (ndr["customer_name"] or "").split(" ")[0], "brand": ndr["brand"], "item": ndr["item"], "amount": ndr["cod_amount"]}


def _days(lang: str) -> str:
    now = ist_now()
    return ", ".join(day_name(d, now.date(), lang) for d in valid_days(now))


# --- Receiving ---------------------------------------------------------------------------------
async def receive(conv_id: str, text: str, pressed: Understanding | None = None) -> list[str]:
    """Handle one customer message and return the bot's replies, after any TMS write has finished.
    `pressed` is set when the customer used the phone keypad: the meaning is known, so nothing is parsed."""
    async with lock(conv_id):
        conv = db.get_conversation(conv_id)
        text = text.strip()[:2000]
        if not text:
            return []
        now = iso(utcnow())
        giving_address = conv["awaiting"] == "address" or "line1" in conv["draft"]
        message_id = db.insert("messages", conversation_id=conv_id, sender="customer", text=text, at=now, hide="*" if giving_address and not pressed else "")
        db.update_conversation(conv, last_customer_at=now)
        db.event(conv["awb"], conv_id, "customer_message", text=text)
        if conv["outcome"] == "opted_out":
            return []
        return await Turn(conv, message_id).handle(text, pressed)


class Turn:
    def __init__(self, conv: dict, message_id: int | None = None):
        self.message_id = message_id
        self.conv = conv
        self.ndr = db.get_ndr(conv)
        self.brand = config.brand_config(self.ndr["brand"])
        self.draft: dict = conv["draft"]
        self.now = ist_now()
        self.today = self.now.date()

    # Small helpers
    def t(self, key: str, **values) -> str:
        return say(key, self.conv["lang"], **values)

    def reply(self, *parts: str, final_opt_out: bool = False) -> list[str]:
        return send(self.conv, " ".join(p for p in parts if p), final_opt_out=final_opt_out)

    def save(self, **values) -> None:
        db.update_conversation(self.conv, draft=self.draft, **values)

    def event(self, type_: str, **detail) -> None:
        db.event(self.conv["awb"], self.conv["id"], type_, **detail)

    def record_action(self, action: str) -> None:
        if action not in self.conv["actions"]:
            self.save(actions=self.conv["actions"] + [action])

    def allowed(self, action: str) -> bool:
        return action in self.brand["allowed_actions"]

    def hand_off(self, reason: str, mode: str = "bot") -> None:
        self.save(status="needs_human", handoff_reason=reason, mode=mode, handoffs=self.conv["handoffs"] + 1)
        self.event("handed_to_ops", reason=reason)

    # The turn
    async def handle(self, text: str, pressed: Understanding | None = None) -> list[str]:
        expecting_address = self.conv["awaiting"] == "address" or (
            self.ndr["reason_code"] == "ADDRESS_ISSUE" and self.conv["awaiting"] in ("start", "confirm")) or "line1" in self.draft
        u = pressed or understand(text, self.today, expecting_address)
        if u.address:
            db.run("UPDATE messages SET hide='*' WHERE id=?", self.message_id)
        if u.opt_out:  # deterministic, before any LLM call, even during a human takeover
            return await self.opt_out()
        if self.conv["mode"] == "human":
            return []
        other_topic = (u.refuse or u.prepaid or u.promise or u.human or u.abusive or u.address_ok or u.address_talk
                       or u.order_info or u.off_topic or u.day or u.slot)
        bare_answer = (u.yes or u.no or u.thanks) and len(text.split()) < 2
        if not pressed and self.conv["awaiting"] == "address" and not (u.address or other_topic or bare_answer):
            self.free_text_address(clean(text), u)
        if not pressed and not u.understood and self.conv["awaiting"] != "address":
            u = await llm.classify(text, self.conv["awaiting"], self.conv, self.ndr, self.today) or u
            if u.opt_out:
                return await self.opt_out()
        if u.language:
            self.save(lang=allowed_language(u.language, self.brand["languages"]))
        if u.abusive:
            self.draft = {}
            self.save(status="closed", outcome="closed_abusive", resolved_at=iso(utcnow()), awaiting="start",
                      handoff_reason="abusive or angry customer: review")
            self.event("closed_politely", reason="abusive message")
            return self.reply(self.t("abuse_close"))
        if u.human:
            self.hand_off("customer asked for a person")
            return self.reply(self.t("handoff"))

        status = self.conv["status"]
        if status == "closed" and self.conv["outcome"] == "rto":
            if u.actionable and not u.refuse:  # changed their mind after a return: a person must check the parcel
                self.hand_off("wants the parcel after confirming a return")
                return self.reply(self.t("handoff"))
            return []
        if status in ("closed", "needs_human") and not (u.actionable or (u.yes or u.no) and self.conv["awaiting"] == "confirm"):
            return []  # already with a person, or politely ended
        if status == "resolved" and not (u.actionable or u.promise or u.order_info) and self.conv["awaiting"] != "confirm":
            return self.reply(self.t("all_set"))
        if status != "active":
            self.save(status="active", outcome=None if status == "closed" else self.conv["outcome"], handoff_reason=None)

        if self.conv["awaiting"] == "confirm":
            result = await self.on_confirm(u)
            if result is not None:
                return result
        return await self.collect(u)

    def free_text_address(self, text: str, u: Understanding) -> None:
        """We asked for one specific piece, so take the answer as that piece."""
        missing = self.missing_address()
        if missing and len(text) <= 120:
            piece = text.strip(" .,")
            if missing[0] == "house" and any(c.isdigit() for c in piece):
                u.address.line1 = piece
            elif missing[0] == "landmark":
                u.address.landmark = piece
            elif missing[0] == "city" and not any(c.isdigit() for c in piece):
                u.address.city = piece.title()
                self.draft["city"] = piece.title()
                u.address_talk = True

    async def on_confirm(self, u: Understanding) -> list[str] | None:
        """Returns None when the message changes the plan and collect() should take over."""
        if "rto" in self.draft:
            if u.refuse or (u.yes and not (u.want or u.day or u.slot or u.prepaid)):
                return await self.commit()
            if not (u.no or u.want or u.day or u.slot or u.prepaid or u.address):
                return None  # a question or off-topic text: answer it and ask again
            self.draft.pop("rto")
            if not (u.day or u.slot or u.prepaid or u.address):
                self.save(awaiting="slot")
                return self.reply(self.t("ask_slot", days=_days(self.conv["lang"])))
            return None
        changed = (
            u.refuse or (u.day and u.day.isoformat() != self.draft.get("day")) or (u.slot and u.slot != self.draft.get("slot"))
            or (u.prepaid and not self.draft.get("prepaid")) or (u.no_prepaid and self.draft.get("prepaid")) or u.promise
            or u.address.bad_pincode or any(getattr(u.address, k) and getattr(u.address, k) != self.draft.get(k)
                                            for k in ("line1", "landmark", "pincode")))
        if changed:
            return None
        repeated = bool(u.day or u.slot or u.prepaid or u.address or u.want or u.address_ok)
        if (u.yes or repeated) and not u.no:
            return await self.commit()
        if u.no or u.address_talk:
            was = dict(self.draft)
            self.draft.clear()
            if "line1" in was or u.address_talk:
                self.save(awaiting="address")
                self.draft["address"] = True
                return self.reply(self.t("ask_change"), self.t("ask_house"), self.t("ask_landmark"), self.t("ask_pincode"))
            self.save(awaiting="slot")
            if "day" in was:
                return self.reply(self.t("ask_change"), self.t("ask_slot", days=_days(self.conv["lang"])))
            return self.reply(self.t("options"))
        return None

    async def collect(self, u: Understanding) -> list[str]:
        """Merge the message into the draft, then ask for whatever is still missing."""
        d, prefix = self.draft, ""
        if u.promise:
            prefix = self.t("no_promise")
            self.event("promise_declined")
        elif u.order_info:
            prefix = self.t("order_info", **_order(self.ndr))

        if u.refuse:
            if not self.allowed("rto"):
                self.hand_off("customer refuses; returns are not automated for this brand")
                return self.reply(prefix, self.t("handoff"))
            d.clear()
            d["rto"] = True
            return self.confirm(prefix)
        if u.actionable:
            d.pop("rto", None)
        elif "rto" in d:  # a question while we wait for the return to be confirmed
            return self.confirm(prefix)
        if u.prepaid:
            if not self.allowed("prepaid"):
                self.save(awaiting="slot")
                return self.reply(prefix, self.t("not_allowed"), self.t("options"))
            d["prepaid"] = True
        if u.no_prepaid:
            d.pop("prepaid", None)
        if u.day:
            d["day"] = u.day.isoformat()
        if u.slot:
            d["slot"] = u.slot
        if u.asap and "day" not in d:
            d["day"] = next(x for x in valid_days(self.now) if x > self.today).isoformat()
        if u.address or u.address_talk:
            if not self.allowed("address"):
                self.hand_off("address change is not automated for this brand")
                return self.reply(prefix, self.t("handoff"))
            d["address"] = True
            d.pop("address_ok", None)
            self.merge_address(u)
        elif u.address_ok:
            if d.get("address"):  # "pincode is 400021, rest is the same"
                d.setdefault("line1", self.ndr["line1"])
            else:
                d["address_ok"] = True

        if u.address.bad_pincode:
            d.pop("pincode", None)
            self.event("pincode_rejected", pincode=u.address.bad_pincode, reason="not 6 digits")
            self.save(awaiting="address", confused=0)
            return self.reply(prefix, self.t("bad_pincode", pincode=u.address.bad_pincode), self.t("ask_pincode"))
        # The courier could not find the address, so a new slot alone would fail again.
        if (self.ndr["reason_code"] == "ADDRESS_ISSUE" and self.allowed("address") and (d.get("day") or d.get("slot"))
                and not d.get("address_ok") and not self.address_fixed()):
            d["address"] = True
        if d.get("address"):
            problem = await self.check_address()
            if problem:
                self.save(awaiting="address", confused=0)
                return self.reply(prefix, *problem)
        if d.get("day") or d.get("slot"):
            problem = self.check_slot()
            if problem:
                self.save(awaiting="slot", confused=0)
                return self.reply(prefix, *problem)
        if d.get("day") or d.get("prepaid") or d.get("address"):
            return self.confirm(prefix)
        return self.nothing_new(u, prefix)

    def nothing_new(self, u: Understanding, prefix: str) -> list[str]:
        """No new facts in this message: answer it, then steer back to the delivery."""
        if u.want or u.yes or u.no or u.address_ok or u.thanks:
            self.save(confused=0)
            if u.no and not u.want:
                return self.reply(prefix, self.t("options"))
            if u.yes and self.conv["awaiting"] == "start" and self.ndr["reason_code"] in ("COD_NOT_READY", "CUSTOMER_REFUSED"):
                return self.reply(prefix, self.t(f"open_{self.ndr['reason_code']}"))  # "yes" to an either/or question
            self.save(awaiting="slot")
            return self.reply(prefix, self.t("ask_slot", days=_days(self.conv["lang"])))
        if u.promise or u.order_info:
            return self.reply(prefix, self.t("options"))
        confused = self.conv["confused"] + 1
        self.save(confused=confused)
        self.event("redirected", off_topic=u.off_topic, times=confused)
        if confused >= MAX_CONFUSED:
            self.hand_off("the bot could not understand the customer")
            return self.reply(self.t("handoff"))
        return self.reply(self.t("off_topic" if u.off_topic else "not_understood"), self.question())

    def question(self) -> str:
        """The question that is currently open."""
        if self.conv["awaiting"] == "address" or (self.conv["awaiting"] == "start" and self.ndr["reason_code"] == "ADDRESS_ISSUE"):
            return " ".join(self.t(f"ask_{m}") for m in self.missing_address() or ["house", "landmark", "pincode"])
        if self.conv["awaiting"] == "slot":
            return self.t("ask_slot", days=_days(self.conv["lang"]))
        return self.t("options")

    # Address
    def address_fixed(self) -> bool:
        return "address" in self.conv["actions"]

    def missing_address(self) -> list[str]:
        d = self.draft
        missing = []
        if not any(c.isdigit() for c in d.get("line1", "")):
            missing.append("house")
        if not d.get("landmark"):
            missing.append("landmark")
        if not d.get("pincode"):
            missing.append("pincode")
        if not missing and not self.city():
            missing.append("city")
        return missing

    def city(self) -> str | None:
        pincode = self.draft.get("pincode", "")
        if pincode[:3] in CITY_BY_PIN:
            return CITY_BY_PIN[pincode[:3]]
        same_area = pincode[:2] == (self.ndr["pincode"] or "")[:2]
        return self.draft.get("city") or (self.ndr["city"] if same_area else None)

    def merge_address(self, u: Understanding) -> None:
        d, a = self.draft, u.address
        if a.line1:
            old = d.get("line1", "")
            if old and not any(c.isdigit() for c in old) and any(c.isdigit() for c in a.line1):
                d["line1"] = f"{a.line1}, {old}"  # street came first, then the house number
            elif "," not in a.line1 and len(a.line1.split()) <= 3 and "," in (self.ndr["line1"] or ""):
                # Only a house number: keep the street we have. The customer sees it before confirming.
                d["line1"] = f"{a.line1}, {self.ndr['line1'].split(',', 1)[1].strip()}"
            else:
                d["line1"] = a.line1
        for key in ("landmark", "pincode", "city"):
            if getattr(a, key):
                d[key] = getattr(a, key)

    async def check_address(self) -> list[str] | None:
        """What to ask next about the address, or None when it is complete and serviceable."""
        d = self.draft
        pincode = d.get("pincode")
        if pincode and d.get("checked_pincode") != pincode:
            try:
                info = await tms_for(self.conv).pincode(pincode)
            except (TmsUnavailable, TmsRejected):
                self.hand_off("pincode check failed: TMS unavailable")
                return [self.t("write_pending")]
            self.event("pincode_checked", pincode=pincode, valid=info.get("valid"), serviceable=info.get("serviceable"))
            if not info.get("valid") or not info.get("serviceable"):
                d.pop("pincode")
                key = "not_serviceable" if info.get("valid") else "bad_pincode"
                return [self.t(key, pincode=pincode), "" if info.get("valid") else self.t("ask_pincode")]
            d["checked_pincode"] = pincode
        missing = self.missing_address()
        return [self.t(f"ask_{m}") for m in missing] or None

    # Slot
    def check_slot(self) -> list[str] | None:
        d, lang = self.draft, self.conv["lang"]
        if "day" not in d:
            return [self.t("ask_day", days=_days(lang))]
        day = date.fromisoformat(d["day"])
        why = date_problem(day, d.get("slot"), self.now)
        if why:
            d.pop("day")
            self.event("date_rejected", day=day.isoformat(), slot=d.get("slot"), reason=why)
            return [self.t(f"bad_{why}"), self.t("ask_day", days=_days(lang))]
        if "slot" not in d:
            return [self.t("ask_time", day=day_name(day, self.today, lang))]
        return None

    # Confirm and commit
    def summary(self, stage: str) -> list[str]:
        d, lines = self.draft, []
        if "rto" in d:
            return [self.t(f"{stage}_rto")]
        if d.get("address"):
            lines.append(self.t(f"{stage}_address", **self.address_payload()))
        if d.get("prepaid"):
            lines.append(self.t(f"{stage}_prepaid", amount=self.ndr["cod_amount"], link=d.get("link", "")))
        if d.get("day"):
            lines.append(self.t(f"{stage}_slot", day=day_name(date.fromisoformat(d["day"]), self.today, self.conv["lang"]),
                                slot=slot_name(d["slot"], self.conv["lang"])))
        return lines

    def address_payload(self) -> dict:
        return {"line1": self.draft["line1"], "landmark": self.draft["landmark"], "city": self.city(), "pincode": self.draft["pincode"]}

    def confirm(self, prefix: str = "") -> list[str]:
        self.save(awaiting="confirm", confused=0)
        self.event("asked_to_confirm", plan=" ".join(self.summary("confirm")))
        return self.reply(prefix, *self.summary("confirm"), self.t("is_it_right"))

    async def commit(self) -> list[str]:
        """The customer said yes: write to the TMS, then tell them what actually happened."""
        d = self.draft
        if d.get("day") and date_problem(date.fromisoformat(d["day"]), d["slot"], self.now):
            return await self.collect(Understanding())  # confirmed too late: the slot has passed
        writes: list[tuple[str, dict]] = []
        if "rto" in d:
            writes.append(("rto", {"reason": "Customer confirmed on chat: does not want the parcel"}))
        else:
            if d.get("address"):
                writes.append(("address", self.address_payload()))
            if d.get("prepaid"):
                writes.append(("payment-mode", {"mode": "prepaid"}))
            if d.get("day"):
                writes.append(("reattempt", {"date": d["day"], "slot": d["slot"], "note": "Confirmed by customer on chat"}))
        self.event("customer_confirmed")
        try:
            for action, payload in writes:
                result = await writeback.write(tms_for(self.conv), self.conv["awb"], self.conv["id"], action, payload)
                self.record_action(action)
                if action == "payment-mode":
                    d["link"] = result.get("payment_link") or ""
        except TmsUnavailable:
            # The write is stored as pending; the outbox keeps retrying it with the same key.
            self.hand_off("TMS did not confirm the write; retrying in the background")
            return self.reply(self.t("write_pending"))
        except TmsRejected as err:
            self.hand_off(f"TMS rejected the write: {err.code}")
            return self.reply(self.t("handoff"))
        return self.after_writes()

    def after_writes(self) -> list[str]:
        d, done = self.draft, self.summary("done")
        booked, returned = bool(d.get("day")), "rto" in d
        d.clear()
        if returned:
            self.save(status="closed", outcome="rto", awaiting="start", resolved_at=iso(utcnow()), handoff_reason=None)
        elif booked:
            self.save(status="resolved", outcome="reattempt", awaiting="start", resolved_at=iso(utcnow()), handoff_reason=None)
        elif self.conv["outcome"] == "reattempt":
            self.save(status="resolved", awaiting="start")
        else:
            # A new address or payment mode leaves the shipment in NDR: the courier only goes out
            # again once a slot is booked, so ask for one.
            self.save(status="active", awaiting="slot")
            done.append(self.t("ask_slot", days=_days(self.conv["lang"])))
        return self.reply(*done)

    async def opt_out(self) -> list[str]:
        """Block messages locally first, so a TMS outage can never lead to another message."""
        now = iso(utcnow())
        if self.conv["channel"] != "eval":
            db.run("INSERT OR IGNORE INTO opt_outs VALUES (?,?,?)", self.ndr["phone"], self.conv["awb"], now)
            for other in db.rows("SELECT c.id FROM conversations c JOIN ndrs n USING (awb, attempt_no) WHERE n.phone=? AND c.id!=? "
                                 "AND c.channel!='eval' AND c.status NOT IN ('resolved','closed')", self.ndr["phone"], self.conv["id"]):
                db.update_conversation(db.get_conversation(other["id"]), status="closed", outcome="opted_out", resolved_at=now)
        self.draft.clear()
        self.save(status="closed", outcome="opted_out", mode="bot", awaiting="start", resolved_at=now, handoff_reason=None)
        self.event("opted_out")
        try:
            await writeback.write(tms_for(self.conv), self.conv["awb"], self.conv["id"], "opt-out", {})
        except TmsUnavailable:
            log.warning("opt-out not confirmed by the TMS yet; the outbox will retry")
        except TmsRejected as err:
            self.save(handoff_reason=f"TMS rejected the opt-out: {err.code}")
        return self.reply(self.t("opted_out"), final_opt_out=True)


# --- Time-based steps --------------------------------------------------------------------------
async def process_timeouts() -> None:
    """No reply: exactly one reminder per conversation, ever, then hand it to the ops desk."""
    now = utcnow()
    remind_before = iso(now - timedelta(minutes=config.REMINDER_AFTER_MIN))
    handoff_before = iso(now - timedelta(minutes=config.HANDOFF_AFTER_MIN))
    due = db.rows("SELECT id FROM conversations WHERE status='active' AND mode='bot' AND last_outbound_at < ? "
                  "AND last_outbound_at >= COALESCE(last_customer_at, '')", max(remind_before, handoff_before))
    for row in due:
        async with lock(row["id"]):
            conv = db.get_conversation(row["id"])
            if conv["status"] != "active" or conv["mode"] != "bot" or (conv["last_customer_at"] or "") > conv["last_outbound_at"]:
                continue
            turn = Turn(conv)
            if conv["reminder_at"] is None and conv["last_outbound_at"] < remind_before:
                db.update_conversation(conv, reminder_at=iso(now))
                question = turn.t("is_it_right") if conv["awaiting"] == "confirm" else turn.question()
                turn.event("reminder_sent")
                parts = [turn.t("reminder", brand=turn.ndr["brand"])]
                if conv["awaiting"] == "confirm":
                    parts += turn.summary("confirm")
                turn.reply(*parts, question)
            elif conv["reminder_at"] and conv["last_outbound_at"] < handoff_before:
                turn.hand_off("no reply after one reminder")


async def process_outbox() -> None:
    """Retry writes the TMS never confirmed, using their original idempotency keys."""
    pending = db.rows("SELECT w.*, c.channel FROM tms_writes w JOIN conversations c ON c.id=w.conversation_id "
                      "WHERE w.status='pending' AND w.created_at < ? ORDER BY w.id LIMIT 10", iso(utcnow() - timedelta(seconds=30)))
    for row in pending:
        async with lock(row["conversation_id"]):
            conv = db.get_conversation(row["conversation_id"])
            if db.one("SELECT status FROM tms_writes WHERE id=?", row["id"])["status"] != "pending":
                continue
            turn = Turn(conv)
            try:
                result = await writeback.send(tms_for(conv), row)
            except TmsUnavailable:
                continue
            except TmsRejected as err:
                if row["action"] != "opt-out":
                    turn.hand_off(f"TMS rejected a delayed write: {err.code}")
                continue
            if row["action"] == "opt-out":
                continue
            turn.record_action(row["action"])
            if conv["mode"] == "human" or not turn.draft:
                continue
            if row["action"] == "payment-mode":
                turn.draft["link"] = result.get("payment_link") or ""
            # Finish whatever else the customer had confirmed (writes already done are skipped).
            await turn.commit()
