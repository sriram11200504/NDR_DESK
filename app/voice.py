"""Voice call for customers who do not answer chat: a keypad menu spoken in their language.

It rings in the customer's browser and speaks with the device's own voice, so it runs live with no
telephony account. Key presses go through the same agent as chat: same confirm step, same writes.
No audio is recorded or sent anywhere. For real phone calls, a provider such as Twilio or Exotel
would play `say` and send back the digit; this module would not change.
"""
import json
from dataclasses import dataclass
from datetime import date, timedelta

from . import agent, db
from .dates import SLOTS, date_problem, ist_now, iso, parse_iso, utcnow, valid_days
from .messages import day_name, say, slot_name
from .nlu import Understanding

RING_SECONDS = 45

V = {
    "hello": {"en": "Hello {name}. This is Dellivery, about your {brand} parcel. We could not deliver it.",
              "hi": "नमस्ते {name}। मैं डेलिवरी से बोल रही हूँ, आपके {brand} पार्सल के बारे में। हम इसे पहुँचा नहीं पाए।",
              "ta": "வணக்கம் {name}. டெலிவரியிலிருந்து பேசுகிறோம், உங்கள் {brand} பார்சல் பற்றி. அதை டெலிவரி செய்ய முடியவில்லை."},
    "press": {"en": "{what}: press {n}.", "hi": "{what}: {n} दबाएँ।", "ta": "{what}: {n} அழுத்துங்கள்."},
    "deliver": {"en": "Deliver again", "hi": "दोबारा डिलीवर करें", "ta": "மீண்டும் டெலிவரி"},
    "deliver_same": {"en": "The address is right, deliver again", "hi": "पता सही है, दोबारा डिलीवर करें", "ta": "முகவரி சரி, மீண்டும் டெலிவரி"},
    "pay": {"en": "Pay online", "hi": "ऑनलाइन भुगतान", "ta": "ஆன்லைனில் செலுத்த"},
    "return": {"en": "Return the parcel", "hi": "पार्सल लौटाएँ", "ta": "பார்சலை திருப்பி அனுப்ப"},
    "person": {"en": "Talk to a person", "hi": "हमारी टीम से बात", "ta": "எங்கள் குழுவிடம் பேச"},
    "stop": {"en": "Stop all messages", "hi": "सभी संदेश बंद", "ta": "எல்லா செய்திகளையும் நிறுத்த"},
    "yes": {"en": "Yes, correct", "hi": "हाँ, सही है", "ta": "ஆம், சரி"},
    "no": {"en": "No, change it", "hi": "नहीं, बदलें", "ta": "இல்லை, மாற்ற"},
    "which_day": {"en": "Which day?", "hi": "किस दिन?", "ta": "எந்த நாள்?"},
    "which_slot": {"en": "What time?", "hi": "किस समय?", "ta": "எந்த நேரம்?"},
    "link_sent": {"en": "The payment link is in your chat.", "hi": "भुगतान का लिंक आपकी चैट में है।", "ta": "பணம் செலுத்தும் லிங்க் உங்கள் சாட்டில் உள்ளது."},
    "wrong_key": {"en": "That key is not in the menu.", "hi": "यह विकल्प मेन्यू में नहीं है।", "ta": "அந்த எண் மெனுவில் இல்லை."},
}


@dataclass
class Option:
    key: str
    label: str
    meaning: Understanding


def voice_language(conv: dict) -> str:
    return "hi" if conv["lang"] == "hinglish" else conv["lang"]  # Roman Hindi sounds wrong in any voice


def options(conv: dict) -> list[Option]:
    """The menu for where this conversation is now. Empty when there is nothing left to ask."""
    lang, turn = voice_language(conv), agent.Turn(conv)
    if conv["status"] in ("resolved", "closed"):
        return []
    choices: list[tuple[str, Understanding]] = []
    if conv["awaiting"] == "confirm":
        choices = [(V["yes"][lang], Understanding(yes=True)), (V["no"][lang], Understanding(no=True))]
    elif conv["awaiting"] == "slot" and "day" in conv["draft"]:
        day = date.fromisoformat(conv["draft"]["day"])
        choices = [(slot_name(s, lang), Understanding(slot=s)) for s in SLOTS if not date_problem(day, s, turn.now)]
    elif conv["awaiting"] == "slot":
        choices = [(day_name(d, turn.today, lang), Understanding(day=d)) for d in valid_days(turn.now)]
    elif conv["awaiting"] == "start":
        known = turn.ndr["reason_code"] == "ADDRESS_ISSUE"
        choices = [(V["deliver_same" if known else "deliver"][lang], Understanding(want=not known, address_ok=known))]
        if turn.ndr["reason_code"] == "COD_NOT_READY" and turn.allowed("prepaid"):
            choices.append((V["pay"][lang], Understanding(prepaid=True)))
        choices.append((V["return"][lang], Understanding(refuse=True)))
    menu = [Option(str(i), label, u) for i, (label, u) in enumerate(choices, 1)]
    return menu + [Option("9", V["person"][lang], Understanding(human=True)), Option("0", V["stop"][lang], Understanding(opt_out=True))]


def _menu_speech(conv: dict, menu: list[Option]) -> str:
    lang, lead = voice_language(conv), ""
    if conv["awaiting"] == "confirm":
        turn = agent.Turn({**conv, "lang": lang})
        # Never read an address aloud: the device may use an online voice.
        lines = turn.summary("confirm")
        lead = " ".join(lines[1:] if turn.draft.get("address") else lines)
    elif conv["awaiting"] == "slot":
        lead = V["which_slot" if "day" in conv["draft"] else "which_day"][lang]
    spoken = [o for o in menu if o.key != "0" or conv["awaiting"] == "start"]
    return " ".join([lead, *(V["press"][lang].format(what=o.label, n=o.key) for o in spoken)]).strip()


def _closing(conv: dict) -> str:
    lang = voice_language(conv)
    if conv["outcome"] == "opted_out":
        return say("opted_out", lang)
    if conv["status"] == "needs_human":
        pending = db.one("SELECT 1 FROM tms_writes WHERE awb=? AND status='pending'", conv["awb"])
        return say("write_pending" if pending else "handoff", lang)
    if conv["outcome"] == "rto":
        return say("done_rto", lang)
    last = db.one("SELECT payload FROM tms_writes WHERE awb=? AND action='reattempt' AND status='done' ORDER BY id DESC", conv["awb"])
    if last:
        booked, today = json.loads(last["payload"]), ist_now().date()
        return say("done_slot", lang, day=day_name(date.fromisoformat(booked["date"]), today, lang), slot=slot_name(booked["slot"], lang))
    return say("all_set", lang)


def current(conv_id: str) -> dict | None:
    call = db.one("SELECT * FROM calls WHERE conversation_id=? ORDER BY id DESC LIMIT 1", conv_id)
    if call and call["status"] == "ringing" and parse_iso(call["started_at"]) < utcnow() - timedelta(seconds=RING_SECONDS):
        finish(conv_id, call, "missed")
    return call if call and call["status"] in ("ringing", "answered") else None


def finish(conv_id: str, call: dict, status: str) -> None:
    db.run("UPDATE calls SET status=?, ended_at=? WHERE id=?", status, iso(utcnow()), call["id"])
    call["status"] = status
    db.event(db.get_conversation(conv_id)["awb"], conv_id, f"voice_call_{status}")


def ring(conv: dict, by: str) -> None:
    db.insert("calls", conversation_id=conv["id"], status="ringing", started_at=iso(utcnow()))
    db.event(conv["awb"], conv["id"], "voice_call_started", by=by)


async def handle(conv_id: str, key: str) -> dict:
    """One step of the call. `key` is a digit, "answer" or "hangup". Returns what to say next."""
    call = current(conv_id)
    conv = db.get_conversation(conv_id)
    lang = voice_language(conv)
    if not call:
        return {"say": "", "options": [], "language": lang, "ended": True}
    if key == "hangup":
        finish(conv_id, call, "missed" if call["status"] == "ringing" else "ended")
        return {"say": "", "options": [], "language": lang, "ended": True}
    lead, over = "", False
    menu = options(conv)
    if key == "answer":
        if call["status"] == "ringing":
            db.run("UPDATE calls SET status='answered' WHERE id=?", call["id"])
            db.event(conv["awb"], conv_id, "voice_call_answered")
        ndr = db.get_ndr(conv)
        lead = V["hello"][lang].format(name=(ndr["customer_name"] or "").split(" ")[0], brand=ndr["brand"])
    else:
        chosen = next((o for o in menu if o.key == key), None)
        if not chosen or call["status"] != "answered":
            lead = V["wrong_key"][lang]
        else:
            had_link = "payment-mode" in conv["actions"]
            await agent.receive(conv_id, f"☎ {chosen.key}: {chosen.label}", pressed=chosen.meaning)
            conv = db.get_conversation(conv_id)
            if "payment-mode" in conv["actions"] and not had_link:
                lead = V["link_sent"][lang]
            over = conv["status"] in ("resolved", "closed", "needs_human")
    if over or not menu:
        finish(conv_id, call, "ended")
        return {"say": _closing(conv), "options": [], "language": lang, "ended": True}
    menu = options(conv)
    return {"say": f"{lead} {_menu_speech(conv, menu)}".strip(), "language": lang, "ended": False,
            "options": [{"key": o.key, "label": o.label} for o in menu]}
