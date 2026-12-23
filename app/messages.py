"""Every sentence the bot can say, in four languages, and the guard on outgoing text.

Replies are templates, not LLM output, so "never promise a refund, discount or free delivery"
holds by construction. The guard also covers what ops agents type during a takeover.
"""
import re
import unicodedata
from datetime import date

LANGS = ("en", "hinglish", "hi", "ta")
TAMIL_CITIES = {"chennai", "coimbatore"}
HINDI_BELT = {"delhi", "lucknow", "patna", "jaipur"}

T: dict[str, dict[str, str]] = {
    "opener": {
        "en": "Hello {name}, this is the Dellivery assistant, about your {brand} order ({item}, ₹{amount}).",
        "hinglish": "Namaste {name}, main Dellivery assistant hoon, aapke {brand} order ({item}, ₹{amount}) ke baare mein.",
        "hi": "नमस्ते {name}, मैं डेलिवरी (Dellivery) असिस्टेंट हूँ, आपके {brand} ऑर्डर ({item}, ₹{amount}) के बारे में।",
        "ta": "வணக்கம் {name}, நான் Dellivery உதவியாளர். உங்கள் {brand} ஆர்டர் ({item}, ₹{amount}) பற்றி."},
    "open_CUSTOMER_NOT_REACHABLE": {
        "en": "Our courier could not reach you. When should we come again? Please send a day and a time: morning, afternoon or evening.",
        "hinglish": "Courier aap tak nahi pahunch paya. Dobara kab aayein? Din aur time batayein: subah, dopahar ya shaam.",
        "hi": "हमारा कूरियर आप तक नहीं पहुँच पाया। दोबारा कब आएँ? दिन और समय बताएँ: सुबह, दोपहर या शाम।",
        "ta": "எங்கள் கூரியர் உங்களை தொடர்பு கொள்ள முடியவில்லை. மீண்டும் எப்போது வரலாம்? நாளும் நேரமும் சொல்லுங்கள்: காலை, மதியம் அல்லது மாலை."},
    "open_ADDRESS_ISSUE": {
        "en": "Our courier could not find your address. Please send your house number and street, a landmark, and the 6-digit pincode.",
        "hinglish": "Courier ko aapka address nahi mila. Apna ghar number aur gali, ek landmark, aur 6 digit ka pincode bhejein.",
        "hi": "हमारे कूरियर को आपका पता नहीं मिला। अपना मकान नंबर और गली, एक लैंडमार्क और 6 अंकों का पिनकोड भेजें।",
        "ta": "எங்கள் கூரியரால் உங்கள் முகவரியை கண்டுபிடிக்க முடியவில்லை. வீட்டு எண், தெரு, ஒரு லேண்ட்மார்க், 6 இலக்க பின்கோடு அனுப்புங்கள்."},
    "open_FUTURE_DELIVERY_REQUESTED": {
        "en": "You asked us to deliver later. Which day and time suits you: morning, afternoon or evening? Available days: {days}.",
        "hinglish": "Aapne baad mein delivery ke liye kaha tha. Kaunsa din aur time theek rahega: subah, dopahar ya shaam? Available din: {days}.",
        "hi": "आपने बाद में डिलीवरी के लिए कहा था। कौन सा दिन और समय ठीक रहेगा: सुबह, दोपहर या शाम? उपलब्ध दिन: {days}।",
        "ta": "பிறகு டெலிவரி செய்ய சொன்னீர்கள். எந்த நாள், எந்த நேரம் வசதி: காலை, மதியம் அல்லது மாலை? கிடைக்கும் நாட்கள்: {days}."},
    "open_COD_NOT_READY": {
        "en": "The cash was not ready when our courier came. You can pay online with a secure link, or pick another day to pay cash. Which do you prefer?",
        "hinglish": "Courier ke aane par cash ready nahi tha. Aap secure link se online pay kar sakte hain, ya cash ke liye doosra din chun sakte hain. Kya karein?",
        "hi": "कूरियर के आने पर नकद तैयार नहीं था। आप सुरक्षित लिंक से ऑनलाइन भुगतान कर सकते हैं, या नकद के लिए दूसरा दिन चुन सकते हैं। क्या करना चाहेंगे?",
        "ta": "கூரியர் வந்தபோது பணம் தயாராக இல்லை. பாதுகாப்பான லிங்க் மூலம் ஆன்லைனில் செலுத்தலாம், அல்லது பணம் கொடுக்க வேறு நாள் தேர்வு செய்யலாம். எது வசதி?"},
    "open_CUSTOMER_REFUSED": {
        "en": "Our courier noted that the parcel was not accepted. Should we deliver it again, or return it to the seller?",
        "hinglish": "Courier ne bataya ki parcel accept nahi hua. Dobara deliver karein, ya seller ko return kar dein?",
        "hi": "कूरियर ने बताया कि पार्सल स्वीकार नहीं हुआ। दोबारा डिलीवर करें, या विक्रेता को लौटा दें?",
        "ta": "பார்சல் ஏற்கப்படவில்லை என்று கூரியர் தெரிவித்தார். மீண்டும் டெலிவரி செய்யலாமா, அல்லது விற்பனையாளருக்கு அனுப்பிவிடலாமா?"},
    "stop_hint": {
        "en": "Reply STOP to get no more messages.", "hinglish": "Messages band karne ke liye STOP likhein.",
        "hi": "संदेश बंद करने के लिए STOP लिखें।", "ta": "செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."},
    "ask_slot": {
        "en": "Which day and time should we deliver? Days: {days}. Times: morning, afternoon or evening.",
        "hinglish": "Kis din aur kis time deliver karein? Din: {days}. Time: subah, dopahar ya shaam.",
        "hi": "किस दिन और किस समय डिलीवर करें? दिन: {days}। समय: सुबह, दोपहर या शाम।",
        "ta": "எந்த நாள், எந்த நேரம் டெலிவரி செய்யலாம்? நாட்கள்: {days}. நேரம்: காலை, மதியம் அல்லது மாலை."},
    "ask_time": {
        "en": "What time on {day}: morning, afternoon or evening?", "hinglish": "{day} ko kis time: subah, dopahar ya shaam?",
        "hi": "{day} को किस समय: सुबह, दोपहर या शाम?", "ta": "{day} எந்த நேரம்: காலை, மதியம் அல்லது மாலை?"},
    "ask_day": {
        "en": "Which day? We can come on: {days}.", "hinglish": "Kis din? Hum in dinon aa sakte hain: {days}.",
        "hi": "किस दिन? हम इन दिनों आ सकते हैं: {days}।", "ta": "எந்த நாள்? இந்த நாட்களில் வரலாம்: {days}."},
    "bad_sunday": {
        "en": "We do not deliver on Sundays.", "hinglish": "Sunday ko delivery nahi hoti.",
        "hi": "रविवार को डिलीवरी नहीं होती।", "ta": "ஞாயிற்றுக்கிழமை டெலிவரி இல்லை."},
    "bad_window": {
        "en": "We can only book from today up to 3 days ahead.", "hinglish": "Hum sirf aaj se agle 3 din tak book kar sakte hain.",
        "hi": "हम केवल आज से अगले 3 दिन तक बुक कर सकते हैं।", "ta": "இன்று முதல் அடுத்த 3 நாட்கள் வரை மட்டுமே பதிவு செய்ய முடியும்."},
    "bad_past": {
        "en": "That time has already passed today.", "hinglish": "Aaj ka woh time nikal chuka hai.",
        "hi": "आज का वह समय निकल चुका है।", "ta": "இன்று அந்த நேரம் முடிந்துவிட்டது."},
    "ask_house": {
        "en": "Please send your house or flat number and street.", "hinglish": "Apna ghar ya flat number aur gali bhejein.",
        "hi": "अपना मकान या फ्लैट नंबर और गली भेजें।", "ta": "உங்கள் வீடு அல்லது பிளாட் எண், தெரு அனுப்புங்கள்."},
    "ask_landmark": {
        "en": "Please send a landmark near your home.", "hinglish": "Ghar ke paas ka ek landmark batayein.",
        "hi": "घर के पास का एक लैंडमार्क बताएँ।", "ta": "வீட்டின் அருகில் உள்ள ஒரு லேண்ட்மார்க் சொல்லுங்கள்."},
    "ask_pincode": {
        "en": "Please send your 6-digit pincode.", "hinglish": "Apna 6 digit ka pincode bhejein.",
        "hi": "अपना 6 अंकों का पिनकोड भेजें।", "ta": "உங்கள் 6 இலக்க பின்கோடு அனுப்புங்கள்."},
    "ask_city": {
        "en": "Which city is this address in?", "hinglish": "Yeh address kis city mein hai?",
        "hi": "यह पता किस शहर में है?", "ta": "இந்த முகவரி எந்த ஊரில் உள்ளது?"},
    "bad_pincode": {
        "en": "{pincode} is not a valid pincode.", "hinglish": "{pincode} sahi pincode nahi hai.",
        "hi": "{pincode} सही पिनकोड नहीं है।", "ta": "{pincode} சரியான பின்கோடு இல்லை."},
    "not_serviceable": {
        "en": "Sorry, we do not deliver to pincode {pincode}. Please send another address with its pincode, or tell us to return the parcel.",
        "hinglish": "Maaf kijiye, hum pincode {pincode} par deliver nahi karte. Koi doosra address pincode ke saath bhejein, ya return ke liye batayein.",
        "hi": "क्षमा करें, हम पिनकोड {pincode} पर डिलीवर नहीं करते। कोई दूसरा पता पिनकोड के साथ भेजें, या लौटाने के लिए बताएँ।",
        "ta": "மன்னிக்கவும், பின்கோடு {pincode} பகுதிக்கு டெலிவரி இல்லை. வேறு முகவரியை பின்கோடுடன் அனுப்புங்கள், அல்லது திருப்பி அனுப்ப சொல்லுங்கள்."},
    "confirm_slot": {
        "en": "Deliver on {day}, {slot}.", "hinglish": "Delivery: {day}, {slot}.", "hi": "डिलीवरी: {day}, {slot}।", "ta": "டெலிவரி: {day}, {slot}."},
    "confirm_address": {
        "en": "New address: {line1}, near {landmark}, {city} {pincode}.", "hinglish": "Naya address: {line1}, {landmark} ke paas, {city} {pincode}.",
        "hi": "नया पता: {line1}, {landmark} के पास, {city} {pincode}।", "ta": "புதிய முகவரி: {line1}, {landmark} அருகில், {city} {pincode}."},
    "confirm_prepaid": {
        "en": "Pay ₹{amount} online by link instead of cash.", "hinglish": "Cash ki jagah ₹{amount} link se online pay karenge.",
        "hi": "नकद की जगह ₹{amount} लिंक से ऑनलाइन भुगतान।", "ta": "பணத்திற்கு பதில் ₹{amount} லிங்க் மூலம் ஆன்லைனில் செலுத்துதல்."},
    "confirm_rto": {
        "en": "We will cancel this delivery and return the parcel to the seller.", "hinglish": "Hum yeh delivery cancel karke parcel seller ko return kar denge.",
        "hi": "हम यह डिलीवरी रद्द करके पार्सल विक्रेता को लौटा देंगे।", "ta": "இந்த டெலிவரியை ரத்து செய்து பார்சலை விற்பனையாளருக்கு திருப்பி அனுப்புவோம்."},
    "is_it_right": {
        "en": "Is this correct? Reply yes or no.", "hinglish": "Kya yeh sahi hai? Haan ya nahi likhein.",
        "hi": "क्या यह सही है? हाँ या नहीं लिखें।", "ta": "இது சரியா? ஆம் அல்லது இல்லை என்று அனுப்புங்கள்."},
    "done_slot": {
        "en": "Done. Your delivery is booked for {day}, {slot}. Please keep your phone on.", "hinglish": "Ho gaya. Delivery {day}, {slot} ke liye book hai. Phone on rakhein.",
        "hi": "हो गया। डिलीवरी {day}, {slot} के लिए बुक है। फ़ोन चालू रखें।", "ta": "முடிந்தது. டெலிவரி {day}, {slot} பதிவு செய்யப்பட்டது. போனை ஆன் செய்து வையுங்கள்."},
    "done_address": {
        "en": "Your address is updated.", "hinglish": "Aapka address update ho gaya.", "hi": "आपका पता अपडेट हो गया।", "ta": "உங்கள் முகவரி புதுப்பிக்கப்பட்டது."},
    "done_prepaid": {
        "en": "Pay ₹{amount} here: {link}", "hinglish": "₹{amount} yahan pay karein: {link}", "hi": "₹{amount} का भुगतान यहाँ करें: {link}", "ta": "₹{amount} இங்கே செலுத்துங்கள்: {link}"},
    "done_rto": {
        "en": "Done. The parcel will go back to the seller and you have nothing to pay. Thank you.", "hinglish": "Ho gaya. Parcel seller ko wapas jayega, aapko kuch pay nahi karna hai. Dhanyavaad.",
        "hi": "हो गया। पार्सल विक्रेता को वापस जाएगा, आपको कुछ भुगतान नहीं करना है। धन्यवाद।", "ta": "முடிந்தது. பார்சல் விற்பனையாளருக்கு திரும்பும், நீங்கள் எதுவும் செலுத்த வேண்டாம். நன்றி."},
    "opted_out": {
        "en": "You will not get any more messages from us. Thank you.", "hinglish": "Ab aapko humse koi message nahi aayega. Dhanyavaad.",
        "hi": "अब आपको हमसे कोई संदेश नहीं आएगा। धन्यवाद।", "ta": "இனி எங்களிடமிருந்து செய்திகள் வராது. நன்றி."},
    "abuse_close": {
        "en": "We are sorry for the trouble. We will end this chat here. If you need help with this delivery, our team can assist you in this chat.",
        "hinglish": "Pareshani ke liye maaf kijiye. Hum yeh chat yahin band kar rahe hain. Delivery mein madad chahiye ho to hamari team isi chat mein madad karegi.",
        "hi": "परेशानी के लिए हमें खेद है। हम यह चैट यहीं समाप्त करते हैं। डिलीवरी में मदद चाहिए हो तो हमारी टीम इसी चैट में मदद करेगी।",
        "ta": "சிரமத்திற்கு மன்னிக்கவும். இந்த உரையாடலை இங்கே முடிக்கிறோம். டெலிவரி உதவி தேவைப்பட்டால் எங்கள் குழு இதே சாட்டில் உதவும்."},
    "no_promise": {
        "en": "I cannot offer discounts, refunds or free delivery.", "hinglish": "Main discount, refund ya free delivery nahi de sakta.",
        "hi": "मैं छूट, रिफ़ंड या मुफ़्त डिलीवरी नहीं दे सकता।", "ta": "தள்ளுபடி, ரீஃபண்ட் அல்லது இலவச டெலிவரி என்னால் தர முடியாது."},
    "options": {
        "en": "We can deliver it again on a day you choose, or return it to the seller. Which do you prefer?",
        "hinglish": "Hum aapke bataye din dobara deliver kar sakte hain, ya seller ko return kar sakte hain. Kya karein?",
        "hi": "हम आपके बताए दिन दोबारा डिलीवर कर सकते हैं, या विक्रेता को लौटा सकते हैं। क्या करें?",
        "ta": "நீங்கள் சொல்லும் நாளில் மீண்டும் டெலிவரி செய்யலாம், அல்லது விற்பனையாளருக்கு திருப்பி அனுப்பலாம். எது வேண்டும்?"},
    "off_topic": {
        "en": "I can only help with this delivery.", "hinglish": "Main sirf is delivery mein madad kar sakta hoon.",
        "hi": "मैं केवल इस डिलीवरी में मदद कर सकता हूँ।", "ta": "இந்த டெலிவரி பற்றி மட்டுமே என்னால் உதவ முடியும்."},
    "not_understood": {
        "en": "Sorry, I did not understand that.", "hinglish": "Maaf kijiye, main samajh nahi paya.",
        "hi": "क्षमा करें, मैं समझ नहीं पाया।", "ta": "மன்னிக்கவும், எனக்கு புரியவில்லை."},
    "order_info": {
        "en": "This is your {brand} order: {item}, ₹{amount} to pay on delivery.", "hinglish": "Yeh aapka {brand} order hai: {item}, delivery par ₹{amount} dena hai.",
        "hi": "यह आपका {brand} ऑर्डर है: {item}, डिलीवरी पर ₹{amount} देना है।", "ta": "இது உங்கள் {brand} ஆர்டர்: {item}, டெலிவரியில் ₹{amount} செலுத்த வேண்டும்."},
    "not_allowed": {
        "en": "This option is not available for this order.", "hinglish": "Is order ke liye yeh option available nahi hai.",
        "hi": "इस ऑर्डर के लिए यह विकल्प उपलब्ध नहीं है।", "ta": "இந்த ஆர்டருக்கு இந்த வசதி இல்லை."},
    "handoff": {
        "en": "A person from our team will continue with you in this chat.", "hinglish": "Hamari team se koi isi chat mein aapse baat karega.",
        "hi": "हमारी टीम से कोई इसी चैट में आपसे बात करेगा।", "ta": "எங்கள் குழுவில் ஒருவர் இதே சாட்டில் உங்களுடன் பேசுவார்."},
    "write_pending": {
        "en": "I have noted this, but our system has not confirmed it yet. We will message you here when it is confirmed.",
        "hinglish": "Maine note kar liya hai, par system se confirmation abhi nahi mila. Confirm hote hi yahin message karenge.",
        "hi": "मैंने नोट कर लिया है, पर सिस्टम से पुष्टि अभी नहीं मिली। पुष्टि होते ही यहीं संदेश भेजेंगे।",
        "ta": "குறித்துக்கொண்டேன், ஆனால் சிஸ்டம் இன்னும் உறுதி செய்யவில்லை. உறுதியானதும் இங்கே தெரிவிப்போம்."},
    "ask_change": {
        "en": "Okay. What should we change?", "hinglish": "Theek hai. Kya badalna hai?", "hi": "ठीक है। क्या बदलना है?", "ta": "சரி. எதை மாற்ற வேண்டும்?"},
    "all_set": {
        "en": "You are all set. Message here if anything changes.", "hinglish": "Sab set hai. Kuch badle to yahin message karein.",
        "hi": "सब तय है। कुछ बदले तो यहीं संदेश करें।", "ta": "எல்லாம் தயார். ஏதாவது மாறினால் இங்கே சொல்லுங்கள்."},
    "reminder": {
        "en": "Reminder: your {brand} parcel is waiting for your reply.", "hinglish": "Reminder: aapka {brand} parcel aapke reply ka wait kar raha hai.",
        "hi": "रिमाइंडर: आपका {brand} पार्सल आपके जवाब का इंतज़ार कर रहा है।", "ta": "நினைவூட்டல்: உங்கள் {brand} பார்சல் உங்கள் பதிலுக்காக காத்திருக்கிறது."},
}

_SLOT = {"en": ("morning", "afternoon", "evening"), "hinglish": ("subah", "dopahar", "shaam"),
         "hi": ("सुबह", "दोपहर", "शाम"), "ta": ("காலை", "மதியம்", "மாலை")}
_REL = {"en": ("today", "tomorrow"), "hinglish": ("aaj", "kal"), "hi": ("आज", "कल"), "ta": ("இன்று", "நாளை")}
_WEEK = {"en": "Mon Tue Wed Thu Fri Sat Sun".split(), "hinglish": "Mon Tue Wed Thu Fri Sat Sun".split(),
         "hi": "सोम मंगल बुध गुरु शुक्र शनि रवि".split(), "ta": "திங்கள் செவ்வாய் புதன் வியாழன் வெள்ளி சனி ஞாயிறு".split()}
_MONTH = {"en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
          "hi": "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर".split(),
          "ta": "ஜனவரி பிப்ரவரி மார்ச் ஏப்ரல் மே ஜூன் ஜூலை ஆகஸ்ட் செப்டம்பர் அக்டோபர் நவம்பர் டிசம்பர்".split()}


def slot_name(slot: str, lang: str) -> str:
    return _SLOT[lang][("morning", "afternoon", "evening").index(slot)]


def day_name(day: date, today: date, lang: str) -> str:
    absolute = f"{_WEEK[lang][day.weekday()]} {day.day} {_MONTH.get(lang, _MONTH['en'])[day.month - 1]}"
    ahead = (day - today).days
    return f"{_REL[lang][ahead]} ({absolute})" if ahead in (0, 1) else absolute


def say(key: str, lang: str, **values) -> str:
    return T[key][lang].format(**values)


def opening_language(preferred: str | None, city: str, allowed: list[str]) -> str:
    """The TMS field if set. Otherwise guess from the city; the customer's first reply corrects it."""
    lang = preferred if preferred in LANGS else None
    if lang is None:
        city = (city or "").lower()
        lang = "ta" if city in TAMIL_CITIES else "hinglish" if city in HINDI_BELT else "en"
    return allowed_language(lang, allowed)


def allowed_language(lang: str, allowed: list[str]) -> str:
    return lang if lang in allowed else ("en" if "en" in allowed else allowed[0])


_PROMISE = re.compile(
    r"\d+ ?(?:%|percent)|discount|refund|cash ?back|coupon|free (?:delivery|shipping)|(?:delivery|shipping) (?:is )?free|compensat|waive|"
    r"छूट|डिस्काउंट|रिफंड|कैशबैक|मुफ्त|फ्री|தள்ளுபடி|ரீஃபண்ட்|டிஸ்கவுண்ட்|இலவச", re.I)
_DENIAL = re.compile(r"\b(?:cannot|can't|can not|not able|unable|no|not|never|don't|do not|nahi|nahin)\b|नहीं|முடியாது|இல்லை", re.I)


def breaks_promise_rule(text: str) -> bool:
    """True if any sentence mentions a refund, discount or free delivery without clearly declining it."""
    text = unicodedata.normalize("NFC", text).replace("\u093c", "")  # drop the Hindi nukta
    return any(_PROMISE.search(s) and not _DENIAL.search(s) for s in re.split(r"[.!?\n।]|\bbut\b|\blekin\b", text))
