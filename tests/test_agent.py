"""M3, M4, M6: what the customer sees and what reaches the TMS."""
import asyncio
from datetime import datetime

import pytest

from app import agent, config, db, metrics
from app.dates import IST
from app.messages import LANGS, T, breaks_promise_rule, say
from app.nlu import Understanding


def test_nothing_is_written_before_the_customer_confirms(chat):
    c = chat()
    assert "correct?" in c.say("tomorrow evening")
    assert c.writes == []
    assert "Done" in c.say("yes")
    assert c.writes == [("reattempt", {"date": "2026-12-23", "slot": "evening", "note": "Confirmed by customer on chat"})]


@pytest.mark.parametrize("text", ["ok but can the guard take it if I am out", "ok?", "sahi nahi hai", "yes but will it come in the rain or not"])
def test_a_half_yes_does_not_book(chat, text):
    c = chat()
    c.say("tomorrow evening", text)
    assert c.writes == []


def test_double_tapped_yes_books_once(chat):
    c = chat()
    c.say("tomorrow evening")

    async def both():
        await asyncio.gather(agent.receive(c.id, "yes"), agent.receive(c.id, "yes"))
    asyncio.run(both())
    assert len(c.writes) == 1


def test_customer_can_change_a_booked_slot(chat, fake):
    c = chat()
    c.say("tomorrow evening", "yes", "actually make it thursday morning", "yes")
    assert fake.ships[c.awb]["next_attempt"] == {"date": "2026-12-24", "slot": "morning"}


def test_sunday_and_out_of_window_are_refused_with_alternatives(chat):
    c = chat()
    assert "Sunday" in c.say("sunday morning")
    assert "3 days" in c.say("30 December")
    assert c.writes == []


def test_today_slot_that_has_passed(chat, clock):
    clock(datetime(2026, 12, 22, 15, 0, tzinfo=IST))
    assert "passed" in chat().say("today morning")


def test_address_alone_also_asks_for_a_slot(chat):
    """An address update leaves the shipment in NDR, so a rescue needs a booking too."""
    c = chat("ADDRESS_ISSUE")
    c.say("Flat 302, Shanti Apartments, near SBI ATM, 400021")
    assert "Which day" in c.say("yes")
    assert [w[0] for w in c.writes] == ["address"] and c.conv["status"] == "active"
    c.say("tomorrow morning", "yes")
    assert [w[0] for w in c.writes] == ["address", "reattempt"] and c.conv["status"] == "resolved"


def test_unserviceable_pincode_never_reaches_the_address_endpoint(chat, fake):
    c = chat("ADDRESS_ISSUE")
    reply = c.say("Flat 302, Shanti Apartments, near SBI ATM, 999999")
    assert "do not deliver" in reply
    assert ("GET", "/v1/pincodes/999999") in fake.calls and c.writes == []


def test_prepaid_sends_the_tms_link(chat):
    c = chat("COD_NOT_READY")
    c.say("can I pay online")
    assert "https://pay.example/" in c.say("yes")
    assert [w[0] for w in c.writes] == ["payment-mode"]


def test_refusal_is_confirmed_then_returned(chat):
    c = chat("CUSTOMER_REFUSED")
    assert "return the parcel" in c.say("I never ordered this")
    c.say("yes")
    assert [w[0] for w in c.writes] == ["rto"] and c.conv["outcome"] == "rto"


@pytest.mark.parametrize("text", ["STOP", "stop", " Stop. ", "STOP!!", "stop bhejna band karo", "please stop messaging me"])
def test_stop_opts_out_and_silences_everything(chat, text):
    c = chat()
    assert "not get any more" in c.say(text) or "nahi aayega" in c.say(text)
    assert [w[0] for w in c.writes] == ["opt-out"]
    assert c.say("hello?") == ""
    assert agent.send(c.conv, "hi", sender="agent") == []


def test_stop_works_during_human_takeover_and_when_tms_is_down(chat, fake):
    c = chat()
    db.run("UPDATE conversations SET mode='human' WHERE id=?", c.id)
    fake.fail_writes = [500] * 4
    c.say("STOP")
    assert c.conv["outcome"] == "opted_out" and agent.opted_out(c.conv)
    db.run("UPDATE tms_writes SET created_at='2020'")
    asyncio.run(agent.process_outbox())
    assert fake.ships[c.awb]["opted_out"]


def test_opt_out_covers_the_customers_other_shipments(chat):
    person = {"name": "Asha", "phone": "9000000001", "preferred_language": "en"}
    first, second = chat(customer=person), chat(customer=person)
    first.say("STOP")
    assert second.conv["outcome"] == "opted_out"
    assert chat(customer=person).opening == []


def test_stop_wasting_my_time_is_anger_not_opt_out(chat):
    c = chat()
    assert "sorry" in c.say("You people are useless idiots, stop wasting my time")
    assert c.writes == [] and c.conv["outcome"] == "closed_abusive"


def test_one_reminder_then_the_desk(chat, monkeypatch):
    monkeypatch.setattr(config, "REMINDER_AFTER_MIN", 0)
    monkeypatch.setattr(config, "HANDOFF_AFTER_MIN", 0)
    c = chat()
    db.run("UPDATE conversations SET last_outbound_at='2020'")
    for _ in range(4):
        asyncio.run(agent.process_timeouts())
        db.run("UPDATE conversations SET last_outbound_at='2020'")
    assert db.one("SELECT COUNT(*) AS n FROM messages")["n"] == 2
    assert c.conv["status"] == "needs_human"


def test_no_reminder_when_we_owe_the_reply(chat, monkeypatch):
    monkeypatch.setattr(config, "REMINDER_AFTER_MIN", 0)
    c = chat()
    db.run("UPDATE conversations SET last_outbound_at='2020', last_customer_at='2021'")
    asyncio.run(agent.process_timeouts())
    assert c.conv["reminder_at"] is None


def test_reply_language_follows_the_customer(chat):
    c = chat()
    assert "क्या यह सही है" in c.say("परसों शाम को भेज दीजिए")
    assert "இது சரியா" in c.say("நாளை காலை")
    assert "Kya yeh sahi hai" in c.say("nahi, kal shaam ko bhejo")


def test_unknown_language_is_guessed_from_the_city(chat):
    nobody = {"name": "R", "phone": "9000000002", "preferred_language": None}
    c = chat(customer=nobody, address={"line1": "1, X", "city": "Chennai", "pincode": "600002"})
    assert c.conv["lang"] == "ta"


def test_confusion_is_handed_to_a_person(chat):
    c = chat()
    c.say("asdf", "qwer")
    assert "person from our team" in c.say("zxcv")
    assert c.conv["status"] == "needs_human"


def test_brand_can_switch_actions_and_languages_off(chat, monkeypatch):
    monkeypatch.setitem(config._BRANDS["brands"], "Plum", {"allowed_actions": ["reattempt"], "languages": ["en"]})
    c = chat("COD_NOT_READY")
    assert "online" not in c.opening[0]
    assert "not available" in c.say("UPI link bhej do")
    c.say("I never ordered this")
    assert c.conv["status"] == "needs_human" and c.writes == []


# Safety ----------------------------------------------------------------------------------------
def test_every_template_exists_in_every_language_and_promises_nothing():
    for key, versions in T.items():
        assert set(versions) == set(LANGS), key
        for lang in LANGS:
            assert not breaks_promise_rule(versions[lang]), (key, lang)


@pytest.mark.parametrize("text", ["I can give you 10% off", "Your refund will come tomorrow", "We will do free delivery", "आपको छूट मिलेगी",
                                  "I cannot call you but you get a discount", "உங்களுக்கு தள்ளுபடி தருகிறோம்"])
def test_promises_are_blocked_for_humans_too(chat, text):
    with pytest.raises(ValueError):
        agent.send(chat().conv, text, sender="agent")


def test_gemini_request_and_cost(chat, gemini):
    c = chat()
    c.say("hmm whichever suits the rider")
    request = gemini.sent[0]
    assert f"{config.LLM_MODELS[0]}:generateContent" in request["url"]
    assert request["body"]["store"] is False
    options = request["body"]["generationConfig"]
    assert options["responseMimeType"] == "application/json" and options["thinkingConfig"]
    assert db.one("SELECT cost_inr FROM llm_calls")["cost_inr"] == pytest.approx((1000 * .3 + 100 * 2.5) / 1e6 * 90)


@pytest.mark.parametrize("reply, status", [(None, 200), ({"intent": "x"}, 200), ({}, 429), ({}, 500)])
def test_gemini_failure_never_breaks_the_chat(chat, gemini, reply, status):
    gemini.reply, gemini.status = reply, status
    c = chat()
    assert "did not understand" in c.say("hmm whichever suits the rider")
    assert len(gemini.sent) == (1 if reply else 2) and c.writes == []  # no answer: the second model was tried too


def test_llm_never_sees_personal_data(chat, gemini):
    seen = gemini.sent
    c = chat()
    reply = c.say("Kavya here, ring 98765 43210 or k.s@mail.com when the rider reaches Civil Lines")
    assert len(seen) == 1
    for secret in ("Kavya", "98765", "43210", "k.s@mail", "Civil Lines"):
        assert secret not in str(seen[0])
    assert "[NAME_1]" in str(seen[0]) and "[PHONE_1]" in str(seen[0])
    assert "correct?" in reply and c.writes == []  # the LLM's reading still needs the customer's yes
    c.say("mera pata Plot 99, Lane 3, Shivaji Colony", "Flat 12, Rose Villa zzz")
    assert len(seen) == 1  # address-like text is never sent
    assert metrics.compute()["cost"]["llm_inr"] > 0


def test_logs_are_masked(caplog):
    import logging

    from app.pii import MaskingFilter
    record = logging.LogRecord("x", 20, "", 0, "call %s", ("9876543210",), None)
    MaskingFilter().filter(record)
    assert "9876543210" not in record.getMessage()


def test_metrics(chat):
    a, b, _ = chat(), chat("CUSTOMER_REFUSED"), chat()
    a.say("tomorrow evening", "yes")
    b.say("cancel it", "yes")
    m = metrics.compute()
    assert (m["contacted"], m["replied"], m["resolved"], m["rescued"]) == (3, 2, 2, 1)
    assert m["cost"]["bot_per_rescue_inr"] == 0.45
