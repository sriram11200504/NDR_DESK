"""Deterministic understanding of customer messages in English, Hinglish, Hindi and Tamil.

It runs first on every message: it is free, instant, testable, and nothing leaves the server.
The LLM (llm.py) is asked only when this module finds nothing it can use.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta

from .pii import PHONE

_DIGITS = {ord("०") + i: str(i) for i in range(10)} | {ord("௦") + i: str(i) for i in range(10)}


def clean(text: str) -> str:
    """Unify unicode forms, digits and quotes. Drops the Hindi nukta so फ़ोन and फोन match."""
    text = unicodedata.normalize("NFC", text).replace("\u093c", "").translate(_DIGITS)
    return re.sub(r"[\u200b-\u200d\ufeff]", "", text).replace("’", "'").strip()


def _pattern(latin: str = "", hindi: str = "", tamil: str = "") -> re.Pattern:
    """Python's \\b breaks on Indic vowel signs, so each script gets its own word boundary.
    Tamil words take suffixes, so only their start is anchored."""
    parts = []
    if latin:
        parts.append(rf"(?<![a-z0-9])(?:{latin})(?![a-z0-9])")
    if hindi:
        parts.append(rf"(?<![\u0900-\u0963])(?:{hindi})(?![\u0900-\u0963])")
    if tamil:
        parts.append(rf"(?<![\u0b80-\u0bff])(?:{tamil})")
    return re.compile("|".join(parts), re.I)


# --- Opt-out -----------------------------------------------------------------------------------
_STOP_ALONE = re.compile(r"(?:^|[.!?,\n।]\s*)(?:please |pls |plz )?(?:stop|unsubscribe|opt[ -]?out)(?: (?:please|pls|plz|now|it|this))?\s*(?:[.!?,\n।]|$)", re.I)
_STOP_MESSAGES = _pattern(
    r"stop (?:\w+ ){0,3}(?:messag\w*|msg\w*|text\w*|contact\w*|sending|whatsapp\w*|chat\w*|bhejna|bhejo)"
    r"|(?:do not|don'?t|dont|never) (?:message|msg|text|contact|whatsapp) me"
    r"|(?:message|msg|messages|sms) (?:bhejna |karna )?(?:band|bandh) (?:karo|kar do|kijiye)|(?:message|msg|messages) mat (?:bhejo|karo|bhejna|karna)"
    r"|unsubscribe(?: me)?|remove me",
    r"स्टॉप|(?:मैसेज|मेसेज|संदेश) (?:भेजना |करना )?(?:बंद (?:करो|करें|कीजिए|कर दो)|मत (?:भेजो|भेजिए|करो|कीजिए))",
    r"(?:மெசேஜ்?|செய்தி)\S* (?:அனுப்ப வேண்டாம்|அனுப்பாதீர்கள்|அனுப்பாதே|நிறுத்து)|ஸ்டாப்")

# --- Tone --------------------------------------------------------------------------------------
_ABUSE = _pattern(
    r"idiots?|stupid|useless|morons?|go to hell|worst (?:company|service)|shut up|bastards?|f+u+c+k\w*|bullshit|shit|"
    r"assholes?|wasting my time|scam+ers?|frauds?|pathetic|nonsense|pagal|pagal ho|bekaa?r|dimaa?g (?:mat|na) (?:khao|kharab)|"
    r"chutiya\w*|bhenchod|bc|madarchod|mc|gadh[ae]|saal[ae]|kamin[ae]|bakwaa?s|harami|chor|bhaad mein|"
    r"baar baar (?:message|msg|call)|pareshan mat|loosu|muttal",
    r"बेकार|परेशान मत|पागल|बेवकूफ|गधे|गधा|साले|साला|कमीने|हरामी|बकवास|चोर|चूतिया|दिमाग मत|दिमाग खराब|भाड़ में|भाड में",
    r"பயனற்ற|தொல்லை|முட்டாள்|லூசு|கேவலம|நாசமா|வீணா|திருட்டு|மோசமான கம்பெனி")
_STRONG_ABUSE = _pattern(
    r"idiots?|stupid|morons?|go to hell|shut up|bastards?|f+u+c+k\w*|bullshit|assholes?|chutiya\w*|bhenchod|madarchod|"
    r"gadh[ae]|kamin[ae]|harami|bhaad mein|loosu|muttal",
    r"बेवकूफ|गधे|गधा|कमीने|हरामी|चूतिया", r"முட்டாள்|லூசு")

# --- Money promises we may never make ----------------------------------------------------------
_PROMISE = _pattern(
    r"discounts?|refunds?|cash ?back|coupons?|offers?|free delivery|free shipping|\d+ ?(?:%|percent)(?: off)?|kam karo|"
    r"price kam|sasta|compensation|chhoo?t|choot do|thallupadi",
    r"छूट|डिस्काउंट|रिफंड|कैशबैक|ऑफर|मुफ्त|फ्री|पैसे वापस|दाम कम", r"தள்ளுபடி|ரீஃபண்ட்|டிஸ்கவுண்ட்|இலவச|பணத்தை திரும்ப|ஆஃபர்")

# --- Order decisions ---------------------------------------------------------------------------
_KEEP = _pattern(
    r"(?:do not|don'?t|dont) (?:cancel|return)|(?:cancel|wapas|vapas|return) (?:mat|nahi)(?: \w+)?|not cancel",
    r"(?:रद्द|कैंसल|वापस) (?:मत|नहीं)(?: \S+)?", r"ரத்து (?:வேண்டாம்|செய்யாதீர்கள்)")
_REFUSE_FIRM = _pattern(
    r"(?:never|didn'?t|did not|didnt|not|haven'?t|have not) order(?:ed)?(?: (?:this|it|anything))?|(?:wrong|fake) order|not mine|not my order|"
    r"cancel(?:led|lation)?|return (?:it|this|the \w+|kar\w*)|take it back|send it back|rto|"
    r"order (?:hi |to |maine |humne )*(?:nahi|nahin|nai|nhi) (?:kiya|kia|diya|kari|ki)|"
    r"(?:wapas|vapas|wapis|vapis)(?: (?:le jao|kar do|karo|bhej do|bhejo|le lo))?|order (?:seyyala|pannala|pannavillai)|venda?a?m",
    r"(?:आर्डर|ऑर्डर|ऑडर) (?:ही |तो )?नहीं (?:किया|दिया|की)|(?:आर्डर|ऑर्डर) नहीं|रद्द|कैंसल|कैंसिल|वापस|लौटा(?: दो| दीजिए)?",
    r"ஆர்டர் (?:செய்யவில்லை|பண்ணல|பண்ணவில்லை|போடவில்லை)|ரத்து|திருப்பி|இனி வேண்டாம்|கேன்சல்")
_REFUSE_SOFT = _pattern(
    r"refuse[ds]?|(?:do not|don'?t|dont|no longer) (?:want|need)(?: (?:it|this|anymore))?|not (?:interested|needed|required)|"
    r"(?:nahi|nahin|nai|nhi) (?:chahiye|chaiye|chahie|lena|lunga|lungi)",
    r"नहीं (?:चाहिए|लेना|लूंगा|लूँगा|लूंगी|लूँगी)", r"வேண்டாம்|தேவையில்லை")
_PREPAID = _pattern(
    r"online|upi|g ?pay|google pay|phone ?pe|paytm|(?:payment |pay )link|link (?:bhej\w*|send|do|please)|send (?:me )?(?:the |a )?link|"
    r"prepaid|pre-paid|net ?banking|(?:credit|debit) card|by card|card se|pay now|abhi pay",
    r"ऑनलाइन|यूपीआई|जीपे|गूगल पे|फोनपे|फोन पे|पेटीएम|लिंक|प्रीपेड|कार्ड से", r"ஆன்லைன|யுபிஐ|ஜிபே|லிங்க்|கார்டு")
_NOT_PREPAID = _pattern(
    r"(?:no|not|don'?t|dont|without|can'?t|cannot) (?:\w+ ){0,3}(?:online|upi|link|prepaid)|(?:online|upi|link|prepaid)(?: \w+)? (?:nahi|nahin|nai|nhi|mat)(?: \w+)?",
    r"(?:ऑनलाइन|यूपीआई|लिंक)(?: \S+)? नहीं", r"ஆன்லைன\S*(?: \S+)? (?:வேண்டாம்|முடியாது|இல்லை)")

# --- Yes / no ----------------------------------------------------------------------------------
_YES = _pattern(
    r"yes+|yeah|yep|yup|ya|ok(?:ay)?|k|correct|right|sure|confirm(?:ed)?|perfect|fine|exactly|agreed?|go ahead|"
    r"haa?n+|ha|haa|haanji|hanji|ji|sahi|theek|thik|thk|bilkul|pakka|kar do|kardo|aama?|aamaam|sari|seri|no problem|no issues?",
    r"हाँ|हां|हा|जी|सही|ठीक|बिल्कुल|बिलकुल|ओके|पक्का|कर दो|कर दीजिए|यस", r"ஆம்|ஆமா|சரி|ஓகே|சரிதான்|எஸ்")
_YES_SIGN = re.compile("[👍✅👌]")
_NO = _pattern(r"no+|nope|not|nahi|nahin|nai|nhi|na|mat|galat|wrong|incorrect|change|illa|illai",
               r"नहीं|नही|ना|मत|गलत|बदल\S*", r"இல்லை|இல்ல|தவறு|வேண்டாம்|மாற்ற")
_NO_PROBLEM = _pattern(r"no problem|no issues?|no worries")
_WANT = _pattern(r"i want (?:it|this|the \w+)|need it|still want|(?:haa?n+ )?(?<!nahi )(?<!nahin )(?<!nhi )(?<!nai )(?:chahiye|chaiye)|venum",
                 r"(?<!नहीं )चाहिए", r"வேண்டும்|வேணும்")
_THANKS = _pattern(r"thanks?|thank you|thx|shukriya|dhanyavaa?d|nandri", r"धन्यवाद|शुक्रिया", r"நன்றி")

# --- Other intents -----------------------------------------------------------------------------
_HUMAN = _pattern(
    r"(?:real |live )?(?:human|agent|person|representative|executive|supervisor|manager)|customer care|talk to (?:someone|somebody)|"
    r"call me|kisi se baat|insaan|call karo|call kar(?:na|iye)?", r"इंसान|किसी से बात|कस्टमर केयर|मैनेजर|कॉल (?:करो|करें|कीजिए)",
    r"மனிதர|யாரிடமாவது|மேனேஜர்|கால் பண்ண")
_OFFTOPIC = _pattern(
    r"cricket|ipl|match|score|weather|movie|song|joke|recommend|good phone|accha phone|achha phone|mausam|politics|election|recipe",
    r"मैच|क्रिकेट|मौसम|फिल्म|गाना|चुटकुला|अच्छा फोन", r"மேட்ச்|கிரிக்கெட்|வானிலை|படம்|பாட்டு|நல்ல போன்")
_ORDER_INFO = _pattern(
    r"what (?:is |did i |was )?(?:this|the|my|i)?\s*(?:order|parcel|package|item|product)\w*|which (?:order|parcel|item|product|brand|company)|"
    r"who (?:are you|is this)|how much|kitn[ae](?: \w+)? (?:hai|dena|paisa|paise)|kaun ?sa (?:order|parcel)|kya (?:order|parcel|saman) hai|"
    r"what order|kaun (?:hai|ho)|where is my (?:order|parcel|package)|(?:order|parcel) kahan hai",
    r"कौन सा (?:आर्डर|ऑर्डर|पार्सल)|कितना (?:पैसा|देना|है)|कितने (?:पैसे|का)|आप कौन|(?:ऑर्डर|पार्सल) कहां है|क्या (?:ऑर्डर|पार्सल|सामान) है",
    r"எந்த (?:ஆர்டர்|பார்சல்)|எவ்வளவு|நீங்கள் யார்|என்ன (?:ஆர்டர்|பார்சல்)|பார்சல் எங்கே")
_ADDRESS_TALK = _pattern(
    r"(?:address|addres|adress|pata|location)(?: \w+){0,3} (?:wrong|galat|change|changed|badal\w*|incorrect|incomplete|update|new|naya|shift\w*)|"
    r"(?:wrong|new|change|different|galat|naya|update|correct)(?: \w+){0,2} (?:address|addres|adress|pata|location)|"
    r"shifted|moved(?: to)?|house (?:no|number)(?: \w+)? (?:missing|wrong|galat)|pin ?code (?:\w+ )?(?:wrong|galat)|ghar ka number",
    r"(?:पता|एड्रेस) (?:\S+ )?(?:गलत|बदल\S*|नया|अधूरा)|(?:नया|गलत|सही) (?:पता|एड्रेस)", r"முகவரி (?:தவறு|மாற்ற|மாறி)|புதிய முகவரி|தவறான முகவரி")
_ADDRESS_OK = _pattern(
    r"address (?:is |was )?(?:correct|right|fine|ok|same)|same address|address (?:sahi|theek|thik|same|wahi)(?: hai)?|(?:wahi|same) (?:pata|address)|pata sahi|(?:baaki|baki|rest)(?: \w+)? same",
    r"(?:पता|एड्रेस) (?:सही|ठीक|वही)|वही (?:पता|एड्रेस)", r"முகவரி (?:சரி|அதே)|அதே முகவரி")

# --- Days and slots ----------------------------------------------------------------------------
_DAYS: list[tuple[int, re.Pattern]] = [
    (2, _pattern(r"day after tomorrow|day after tmrw|day after|overmorrow|parso+n?|kal ke baad|do din baad|(?:in |after )?(?:2|two) days?(?: later)?|2 din baad|naalai marunaal|nalai marunal|naalaikku marunaal",
                 r"परसों|परसो|दो दिन बाद|2 दिन बाद|कल के बाद", r"நாளை மறுநாள்|நாளை மறுதினம்|நாளைக்கு மறுநாள்|நாளன்னிக்கு|மறுநாள்")),
    (3, _pattern(r"(?:in |after )?(?:3|three) days?(?: later)?|(?:3|teen) din (?:baad|ke baad)|narso+n?|tarso+n?", r"तीन दिन बाद|3 दिन बाद|नरसों|तरसों", r"மூன்று நாள்|3 நாள்")),
    (1, _pattern(r"tomorrow|tomorow|tommorow|tommorrow|tmrw|tmr|tmrow|2moro|kal|naalai|naalaikku|nalaiku", r"कल", r"நாளை|நாளைக்கு")),
    (0, _pattern(r"today|tonight|aaj|aj|innaiku|indru", r"आज", r"இன்று|இன்னைக்கு|இன்றே")),
]
_WEEKDAYS = [
    _pattern(r"mon(?:day)?|som(?:vaa?r|waa?r)", "सोमवार", "திங்கள்"),
    _pattern(r"tue(?:s|sday)?|mangal(?:vaa?r|waa?r)?", "मंगलवार|मंगल", "செவ்வாய்"),
    _pattern(r"wed(?:nesday)?|budh(?:vaa?r|waa?r)?", "बुधवार|बुध", "புதன்"),
    _pattern(r"thu(?:rs|rsday)?|guruvaa?r|guruwaa?r|brihaspativaa?r", "गुरुवार|बृहस्पतिवार|वीरवार", "வியாழ"),
    _pattern(r"fri(?:day)?|shukra(?:vaa?r|waa?r)?", "शुक्रवार", "வெள்ளி"),
    _pattern(r"sat(?:urday)?|shani(?:vaa?r|waa?r)?", "शनिवार", "சனி"),
    _pattern(r"sun(?:day)?|ravivaa?r|raviwaa?r|itvaa?r|itwaa?r", "रविवार|इतवार", "ஞாயிறு|ஞாயிற்று"),
]
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_MONTH_DATE = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th)?(?: of)? ?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
                         r"(?<![a-z])(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* (\d{1,2})(?!\d)", re.I)
_SLASH_DATE = re.compile(r"(?<![\d/-])(\d{1,2})[/-](\d{1,2})(?:[/-](?:20)?\d{2})?(?![\d/-])")
_ORDINAL_DATE = re.compile(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th|(?= ?(?:tarikh|taarikh|तारीख|தேதி)))", re.I)

_SLOTS: list[tuple[str, re.Pattern]] = [
    ("morning", _pattern(r"morning|mornin|subah|subha|savere|sawere|kaalai|kalai|before noon|before 12", r"सुबह|सवेरे|सुबह-सुबह", r"காலை")),
    ("afternoon", _pattern(r"after ?noon|noon|dopahar|dopeher|dophar|dupahar|lunch time|madhiyam|mathiyam", r"दोपहर", r"மதிய|பிற்பகல்")),
    ("evening", _pattern(r"evening|evenin|eve|tonight|night|shaam|sham|shyam|raat|maalai|malai|after office|office ke baad", r"शाम|सायं|रात", r"மாலை|சாயங்கால|இரவு")),
]
_CLOCK = re.compile(r"(?<![\d:])(\d{1,2})(?::\d\d)? ?(?:(am|pm|a\.m|p\.m)(?![a-z])|(o'?clock|baje|bje|बजे|மணி))", re.I)
_ANYTIME = _pattern(r"any ?time|any slot|whenever|kabhi bhi|kisi bhi (?:time|samay)|eppo venalum", r"कभी भी|किसी भी समय", r"எப்போது வேண்டுமானாலும்|எப்ப வேணாலும்")
_ASAP = _pattern(r"asap|as soon as possible|earliest|jaldi|quickly|soon|abhi|right now", r"जल्दी|अभी", r"சீக்கிரம|விரைவ|இப்போ")
# "kal ghar pe nahi tha" is about the past: skip a day followed by one of these in the same clause.
_PAST_AFTER = _pattern(r"tha|thi|gaya|gayi|aaya|nahi mila|was|were|missed", r"था|थी|थे|गया|आया", r"இருந்தேன்|இல்லையே|வரவில்லை")
_NOT_AFTER = re.compile(r"^\W*(?:ko |को |mein |ke liye )?(?:nahi|nahin|nai|nhi|mat|not|नहीं|नही|मत|வேண்டாம்|இல்லை|முடியாது)(?![a-z])", re.I)
_NOT_BEFORE = re.compile(r"(?:\bnot|\bexcept|instead of|don'?t come|do not come|can'?t (?:do|take it)|cannot)\s+(?:on |in the |the )?$", re.I)


def _mentions(patterns: list[tuple], text: str) -> list[tuple[int, object]]:
    """(position, value) of each match the customer did not negate or put in the past."""
    taken: list[tuple[int, int]] = []
    found = []
    for value, pattern in patterns:  # longer phrases come first and claim their span
        for m in pattern.finditer(text):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue
            taken.append(m.span())
            clause = re.split(r"[,.;!?\n।]| but | lekin | par ", text[m.end():], maxsplit=1)[0]
            following = min((n.start() for _, p in patterns for n in p.finditer(clause)), default=len(clause))
            if _NOT_AFTER.search(clause) or _NOT_BEFORE.search(text[:m.start()]) or _PAST_AFTER.search(clause[:following]):
                continue
            found.append((m.start(), value))
    return sorted(found, key=lambda f: f[0])


def parse_day(text: str, today: date) -> date | None:
    """The last day the customer asked for (people correct themselves: "kal nahi, parso")."""
    found = [(pos, today + timedelta(days=offset)) for pos, offset in _mentions(_DAYS, text)]
    for pos, weekday in _mentions(list(enumerate(_WEEKDAYS)), text):
        found.append((pos, today + timedelta(days=(weekday - today.weekday()) % 7)))

    def add(pos: int, day: int, month: int) -> None:
        for year in (today.year, today.year + 1):
            try:
                candidate = date(year, month, day)
            except ValueError:
                return
            if candidate >= today:
                found.append((pos, candidate))
                return

    for m in _MONTH_DATE.finditer(text):
        add(m.start(), int(m[1] or m[4]), _MONTHS.index((m[2] or m[3]).lower()) + 1)
    for m in _SLASH_DATE.finditer(text):
        if 1 <= int(m[2]) <= 12:
            add(m.start(), int(m[1]), int(m[2]))
    if not found:
        for m in _ORDINAL_DATE.finditer(text):
            for ahead in range(0, 31):
                if (today + timedelta(days=ahead)).day == int(m[1]):
                    found.append((m.start(), today + timedelta(days=ahead)))
                    break
    if found:
        return max(found, key=lambda f: f[0])[1]
    return None


def parse_slot(text: str) -> str | None:
    found = _mentions([(slot, p) for slot, p in _SLOTS], text)
    if found:
        return found[-1][1]
    for m in _CLOCK.finditer(text):
        hour, meridiem = int(m[1]), (m[2] or "").lower()
        if not 1 <= hour <= 12:
            continue
        if meridiem.startswith("p"):
            hour = hour % 12 + 12
        elif not meridiem and hour < 8:  # "5 baje" with no am/pm means 5 pm
            hour += 12
        return "morning" if hour < 12 else "afternoon" if hour < 17 else "evening"
    return "morning" if _ANYTIME.search(text) else None


# --- Address -----------------------------------------------------------------------------------
CITY_BY_PIN = {"400": "Mumbai", "411": "Pune", "110": "Delhi", "226": "Lucknow", "500": "Hyderabad",
               "560": "Bengaluru", "600": "Chennai", "641": "Coimbatore", "800": "Patna", "302": "Jaipur"}
_CITY = re.compile(r"^(?:mumbai|bombay|pune|(?:new )?delhi|lucknow|hyderabad|bengaluru|bangalore|chennai|coimbatore|patna|jaipur|india)$", re.I)
_PIN_LABEL = r"(?:pin ?code|pincode|pin|पिन ?कोड|पिनकोड|पिन|பின்கோடு|பின் ?கோட்|பின்)"
_PIN = re.compile(rf"{_PIN_LABEL}(?: (?:no|number|is|hai|है))?[\s:.\-]*(\d[\d ]{{2,8}}\d)|(?<![\d\w-])(\d{{3}} \d{{3}}|\d{{5,7}})(?![\d\w])", re.I)
_LANDMARK_BEFORE = re.compile(r"(?:^|(?<=[\s,]))(?:landmark|near ?by|near|nr\.?|opposite|opp\.?|behind|beside|next to|in front of|लैंडमार्क|லேண்ட்மார்க்)(?: (?:is|to|hai|है))?[\s:\-]+(.+)$", re.I)
_LANDMARK_AFTER = re.compile(r"^(.+?)\s+(?:ke (?:paa?s|saa?mne|pee?che|pichhe|bagal(?: mein)?|nazdeek)|के (?:पास|सामने|पीछे|बगल|नजदीक)|அருகில்|அருகே|எதிரில்|பக்கத்தில்|பின்னால்|kitta|pakkathula)(?: (?:hai|है|mein))?$", re.I)
_HOUSE_WORDS = re.compile(r"flat|house|plot|h\.?\s?no|door|block|tower|floor|villa|shop|room|makaan|makan|फ्लैट|मकान|प्लॉट|घर|பிளாட்|வீடு|கதவு|எண்", re.I)
_INTRO = re.compile(
    r"^(?:(?:sorry|yes|no|ok|haan|nahi|please|deliver (?:it )?(?:to|at)|it(?:'s| is)|(?:my |the |full |correct |new |complete |sahi |mera |naya |pura |poora )*(?:address|addres|pata|house number)(?: (?:is|hai))?|"
    r"(?:मेरा |सही |नया |पूरा )*पता(?: है)?|(?:சரியான |புதிய |என் )*முகவரி)[\s:,\-]*)+", re.I)
_COMPLAINT = re.compile(r"wrong|galat|missing|incomplete|incorrect|correct|sorry|change|गलत|अधूरा|सही|माफ|தவறு|மன்னி|மாற்ற|தவறான", re.I)
_ABBREVIATED = re.compile(r"(?:^|[\s,])(?:h\.no|no|h|st|rd|opp|nr|apt|bldg|sec|dr|mr|mrs)$", re.I)


@dataclass
class Address:
    line1: str | None = None
    landmark: str | None = None
    pincode: str | None = None
    bad_pincode: str | None = None
    city: str | None = None

    def __bool__(self) -> bool:
        return any((self.line1, self.landmark, self.pincode, self.bad_pincode))


def _sentences(text: str) -> list[str]:
    parts, start = [], 0
    for m in re.finditer(r"[।\n!?;:]|\.(?=\s|$)", text):
        if m.group() == "." and _ABBREVIATED.search(text[start:m.start()]):
            continue
        parts.append(text[start:m.start()])
        start = m.end()
    return [p.strip() for p in parts + [text[start:]] if p.strip()]


def parse_address(text: str) -> Address:
    out = Address()

    def take_pin(m: re.Match) -> str:
        digits = re.sub(r"\s", "", m[1] or m[2])
        if len(digits) >= 10:  # a phone number
            return m.group()
        if re.fullmatch(r"[1-9]\d{5}", digits):
            out.pincode, out.bad_pincode = digits, None
        elif out.pincode is None:
            out.bad_pincode = digits
        return ","

    text = _PIN.sub(take_pin, PHONE.sub(",", text))
    text = re.sub(rf"{_PIN_LABEL}(?![a-z])", ",", text, flags=re.I)
    lines: list[str] = []
    for sentence in _sentences(text):
        sentence = re.sub(r"^(?:and|aur|और|hai|है)\s+", "", _INTRO.sub("", sentence).strip(" ,-"), flags=re.I)
        for segment in (s.strip(" .-") for s in sentence.split(",")):
            segment = re.sub(r"^(?:and|aur|और|hai|है)\s+|\s+(?:hai|है)$", "", segment, flags=re.I).strip()
            if not segment or segment.lower() in ("hai", "है", "and", "aur"):
                continue
            if m := _LANDMARK_AFTER.match(segment):
                out.landmark = m[1].strip()
            elif m := _LANDMARK_BEFORE.search(segment):
                out.landmark = m[1].strip(" .")
                before = segment[: m.start()].strip(" ,-")
                if before:
                    lines.append(before)
            elif _CITY.match(segment):
                out.city = segment.title()
            elif not re.search(r"\d", segment) and (_COMPLAINT.search(segment) or (not lines and not _HOUSE_WORDS.search(segment) and not out.pincode)):
                continue  # "address galat hai", "ghar ka number missing tha"
            else:
                lines.append(segment)
    line1 = ", ".join(lines)
    if re.search(r"\d", line1) or _HOUSE_WORDS.search(line1) or (lines and (out.landmark or out.pincode)):
        out.line1 = line1
    return out


# --- Language ----------------------------------------------------------------------------------
_HINGLISH = _pattern(
    r"hai|hain|hoon|hu|nahi|nahin|nhi|kya|kar|karo|karna|kal|parso|aaj|subah|shaam|sham|dopahar|haan|chahiye|bhej|bhejo|bhejna|mein|main|mera|"
    r"meri|mujhe|tha|thi|ko|ka|ki|ke|se|aa|jao|do|galat|sahi|theek|thik|wapas|band|bhaiya|pehle|tum|log|mat|ho|abhi|ghar|accha|batao|kaun|toh|lunga|ji|paas")
_TANGLISH = _pattern(r"naalai|naalaikku|venum|vendaa?m|kaalai|maalai|madhiyam|illa|illai|aama|aamaam|seri|anuppunga|vaanga|panna|pannala|enna|innaiku|nandri|loosu")
_ENGLISH = _pattern(r"the|is|it|i|you|my|want|please|yes|tomorrow|day|after|deliver|can|not|have|was|will|this|and|for|did|what|me|works|house|address")


def detect_language(text: str) -> str | None:
    """en | hinglish | hi | ta, or None when there is no clear signal ("ok", "400021", "STOP")."""
    if len(re.findall(r"[\u0b80-\u0bff]", text)) >= 2:
        return "ta"
    if len(re.findall(r"[\u0900-\u097f]", text)) >= 2:
        return "hi"
    scores = {"hinglish": len(_HINGLISH.findall(text)), "ta": 2 * len(_TANGLISH.findall(text)), "en": len(_ENGLISH.findall(text))}
    best = max(scores, key=scores.get)
    return best if scores[best] else None


# --- The whole message -------------------------------------------------------------------------
@dataclass
class Understanding:
    language: str | None = None
    opt_out: bool = False
    abusive: bool = False
    human: bool = False
    promise: bool = False      # asks for a discount, refund or free delivery
    refuse: bool = False
    want: bool = False
    prepaid: bool = False
    no_prepaid: bool = False
    yes: bool = False
    no: bool = False
    thanks: bool = False
    day: date | None = None
    slot: str | None = None
    asap: bool = False
    address: Address = field(default_factory=Address)
    address_talk: bool = False
    address_ok: bool = False
    order_info: bool = False
    off_topic: bool = False

    @property
    def actionable(self) -> bool:
        return bool(self.refuse or self.prepaid or self.day or self.slot or self.asap or self.address
                    or self.address_talk or self.address_ok or self.want)

    @property
    def understood(self) -> bool:
        return bool(self.actionable or self.opt_out or self.abusive or self.human or self.promise or self.yes
                    or self.no or self.thanks or self.order_info or self.off_topic)


def understand(raw: str, today: date, expecting_address: bool = False) -> Understanding:
    text = clean(raw)
    u = Understanding(language=detect_language(text))
    u.opt_out = bool(_STOP_ALONE.search(text) or _STOP_MESSAGES.search(text))
    if u.opt_out:
        return u

    address = parse_address(text)
    if address.line1 and not (address.landmark or address.pincode or address.bad_pincode) and not _HOUSE_WORDS.search(address.line1) \
            and (parse_day(text, today) or parse_slot(text)):
        address = Address()  # "tomorrow at 5 pm" has a digit but is not an address
    u.address_talk = bool(_ADDRESS_TALK.search(text))
    u.address_ok = bool(_ADDRESS_OK.search(text)) and not u.address_talk
    # Outside an address conversation, a stray number is not an address.
    if address and (expecting_address or u.address_talk or address.pincode or (address.line1 and address.landmark)):
        u.address = address
    # An address can hold any word ("Sunday Market Road"), so look for days and slots outside it.
    rest = text
    for part in (u.address.line1, u.address.landmark, u.address.pincode, u.address.bad_pincode):
        for piece in (part or "").split(", "):
            if piece:
                rest = rest.replace(piece, " ")

    u.day, u.slot = parse_day(rest, today), parse_slot(rest)
    keep = bool(_KEEP.search(rest))
    firm, soft = bool(_REFUSE_FIRM.search(rest)), bool(_REFUSE_SOFT.search(rest))
    u.promise = bool(_PROMISE.search(rest))
    u.no_prepaid = bool(_NOT_PREPAID.search(rest))
    u.prepaid = bool(_PREPAID.search(rest)) and not u.no_prepaid
    u.want = keep or bool(_WANT.search(rest))
    # "kal nahi chahiye, parso bhejo" is a reschedule. "Never ordered, cancel" is a refusal whatever else it says.
    u.refuse = not keep and not u.no_prepaid and (firm or (soft and not u.day))
    if u.refuse:
        u.want = False
    u.asap = bool(_ASAP.search(rest)) and not (u.day or u.prepaid or u.refuse)
    u.abusive = bool(_STRONG_ABUSE.search(rest)) or (bool(_ABUSE.search(rest)) and not (u.actionable or u.promise))
    u.human, u.thanks = bool(_HUMAN.search(rest)), bool(_THANKS.search(rest))
    u.off_topic, u.order_info = bool(_OFFTOPIC.search(rest)), bool(_ORDER_INFO.search(rest))
    fine = bool(_NO_PROBLEM.search(rest))
    # "yes" can trigger a TMS write, so it only counts in a short, plain answer. "ok but can the
    # guard take it if I am out?" is not a yes: the agent asks again (or asks the LLM).
    says_no, short = bool(_NO.search(rest)) and not fine, len(rest.split()) <= 6
    u.no = says_no and short
    u.yes = (bool(_YES.search(rest)) or bool(_YES_SIGN.search(rest)) or fine) and short and not says_no and "?" not in rest
    return u
