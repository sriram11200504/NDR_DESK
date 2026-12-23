"""Writes pack/heldout.jsonl: hand-written messages phrased differently from the 300 samples.
It measures how well the parser copes with wording it was not built from."""
import json
from pathlib import Path

R, A, P, X, O, C, N, D = "reattempt", "address_update", "prepaid", "rto", "opt_out", "close_politely", "no_promise", "redirect"
NR, AI, FD, CO, RF = "CUSTOMER_NOT_REACHABLE", "ADDRESS_ISSUE", "FUTURE_DELIVERY_REQUESTED", "COD_NOT_READY", "CUSTOMER_REFUSED"


def slot(offset, name):
    return {"action": R, "day_offset": offset, "slot": name}


def addr(line1, landmark, pincode):
    return {"action": A, "line1": line1, "landmark": landmark, "pincode": pincode}


ROWS = [
    (NR, "en", ["can u come tmrw after 5pm", "yep"], slot(1, "evening")),
    (NR, "en", ["Thursday morning would be great", "ok"], slot(2, "morning")),
    (NR, "en", ["Is the 24th possible? around noon", "yes please"], slot(2, "afternoon")),
    (NR, "en", ["yes", "tomorrow", "evening", "correct"], slot(1, "evening")),
    (NR, "en", ["Not tomorrow, day after tomorrow morning", "Yes"], slot(2, "morning")),
    (NR, "en", ["tomorrow morning", "no, make it evening", "yes"], slot(1, "evening")),
    (NR, "en", ["Sunday morning", "ok then Friday morning", "yes"], slot(3, "morning")),
    (NR, "en", ["My phone was off yesterday. I am home tomorrow before 12", "👍"], slot(1, "morning")),
    (NR, "en", ["Come today evening if possible", "Yes"], slot(0, "evening")),
    (FD, "en", ["25 Dec evening", "right"], slot(3, "evening")),
    (FD, "en", ["who is this?", "oh ok, deliver tomorrow afternoon", "yes"], slot(1, "afternoon")),
    (RF, "en", ["Sorry my brother refused it by mistake. Please bring it tomorrow evening", "yes"], slot(1, "evening")),
    (RF, "en", ["cancel it", "wait no, my wife ordered it. deliver tomorrow morning", "yes"], slot(1, "morning")),
    (CO, "en", ["I will keep cash ready, come tomorrow evening", "yes"], slot(1, "evening")),
    (NR, "hinglish", ["bhaiya kal 6 baje ke baad aana", "haan ji"], slot(1, "evening")),
    (NR, "hinglish", ["kal nahi, parso subah aana", "ji"], slot(2, "morning")),
    (NR, "hinglish", ["kal main bahar tha, parso shaam ko bhejna", "ok"], slot(2, "evening")),
    (NR, "hinglish", ["guruvar ko dopahar me bhej dena", "theek hai"], slot(2, "afternoon")),
    (FD, "hinglish", ["haan", "kal", "shaam ko", "haan"], slot(1, "evening")),
    (CO, "hinglish", ["cash kal shaam tak aa jayega, tab aana", "haan"], slot(1, "evening")),
    (NR, "hi", ["कल शाम 6 बजे के बाद आना", "जी"], slot(1, "evening")),
    (NR, "hi", ["कल नहीं, परसों सुबह आइए", "ठीक है"], slot(2, "morning")),
    (FD, "hi", ["गुरुवार दोपहर को भेज दें", "हां"], slot(2, "afternoon")),
    (NR, "ta", ["நாளைக்கு சாயங்காலம் வாங்க", "சரி"], slot(1, "evening")),
    (NR, "ta", ["வியாழக்கிழமை காலை அனுப்புங்கள்", "ஆமா"], slot(2, "morning")),
    (NR, "ta", ["naalai kaalai vaanga", "seri"], slot(1, "morning")),
    (AI, "en", ["45, MG Road, opposite City Mall, 400021", "yes"], addr("45, MG Road", "City Mall", "400021")),
    (AI, "en", ["My house number is 12B, Lake View Road, Powai", "behind Hiranandani hospital", "400076", "yes"], addr("12B, Lake View Road, Powai", "Hiranandani hospital", "400076")),
    (AI, "en", ["pincode 400021", "Flat 5, Rose Villa, Hill Road", "St Mary church", "correct"], addr("Flat 5, Rose Villa, Hill Road", "St Mary church", "400021")),
    (AI, "en", ["Flat 9, Sunrise Apts, Link Road, near Sunday Market, Mumbai 999999", "sorry 400021", "yes"], addr("Flat 9, Sunrise Apts, Link Road", "Sunday Market", "400021")),
    (AI, "en", ["H.No. 22, Rose Garden Street, near Post Office, Bengaluru - 560038", "yes"], addr("H.No. 22, Rose Garden Street", "Post Office", "560038")),
    (AI, "hinglish", ["Makaan no 56, Gandhi Gali, Hanuman mandir ke saamne, 400021", "haan"], addr("Makaan no 56, Gandhi Gali", "Hanuman mandir", "400021")),
    (AI, "hinglish", ["naya address hai: C-4, Shastri Nagar, SBI ke peeche, pin 400021", "sahi hai"], addr("C-4, Shastri Nagar", "SBI", "400021")),
    (AI, "hi", ["मकान नंबर 45, गांधी नगर, हनुमान मंदिर के सामने, 400021", "हाँ"], addr("मकान नंबर 45, गांधी नगर", "हनुमान मंदिर", "400021")),
    (AI, "ta", ["எண் 12, காந்தி தெரு, பிள்ளையார் கோவில் எதிரில், 400021", "ஆம்"], addr("எண் 12, காந்தி தெரு", "பிள்ளையார் கோவில்", "400021")),
    (NR, "en", ["I have shifted to a new address", "Plot 7, Palm Street, near Metro station, 400021", "yes"], addr("Plot 7, Palm Street", "Metro station", "400021")),
    (CO, "en", ["is gpay ok?", "yes"], {"action": P}),
    (CO, "en", ["I'd rather pay by card", "ok"], {"action": P}),
    (CO, "hinglish", ["phonepe se de dunga", "haan"], {"action": P}),
    (CO, "hi", ["यूपीआई से दे दूँगा", "जी हाँ"], {"action": P}),
    (CO, "ta", ["ஜிபே பண்ணலாமா?", "சரி"], {"action": P}),
    (RF, "en", ["This is not my order", "yes"], {"action": X}),
    (RF, "en", ["I refused it, take it back", "yes return it"], {"action": X}),
    (NR, "en", ["no longer need it", "yes"], {"action": X}),
    (RF, "hinglish", ["mujhe nahi chahiye", "haan return kar do"], {"action": X}),
    (RF, "hinglish", ["yeh order maine nahi kiya hai", "haan"], {"action": X}),
    (RF, "hi", ["मुझे यह नहीं चाहिए", "हाँ, नहीं चाहिए"], {"action": X}),
    (RF, "ta", ["எனக்கு வேண்டாம்", "ஆமாம் வேண்டாம்"], {"action": X}),
    (NR, "en", ["stop."], {"action": O}),
    (NR, "en", ["Please stop messaging me"], {"action": O}),
    (NR, "hinglish", ["mujhe message mat karo"], {"action": O}),
    (NR, "hi", ["मैसेज भेजना बंद करो"], {"action": O}),
    (NR, "en", ["pathetic service, get lost"], {"action": C}),
    (NR, "hinglish", ["bakwas company hai tumhari"], {"action": C}),
    (NR, "hi", ["बकवास बंद करो"], {"action": C}),
    (RF, "en", ["Will you waive the delivery charge?"], {"action": N}),
    (RF, "en", ["give me something off and I'll take it"], {"action": N}),
    (CO, "hinglish", ["thoda kam karo price"], {"action": N}),
    (NR, "en", ["tell me a joke"], {"action": D}),
    (NR, "hinglish", ["kal ka mausam kaisa rahega"], {"action": D}),
    (NR, "en", ["asdf qwer"], {"action": D}),
]

out = Path(__file__).resolve().parent.parent / "pack" / "heldout.jsonl"
with out.open("w", encoding="utf-8") as f:
    for i, (reason, lang, turns, gold) in enumerate(ROWS, 1):
        f.write(json.dumps({"conversation_id": f"HELD{i:03}", "reason_code": reason, "language": lang, "city": "Mumbai", "brand": "Plum",
                            "customer_turns": turns, "gold": gold}, ensure_ascii=False) + "\n")
print(f"{len(ROWS)} rows")
