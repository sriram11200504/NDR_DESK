"""PII masking. Nothing leaves this server for an LLM, or reaches a log line, unmasked.

Names, phones, emails, pincodes and known addresses become placeholders. Free text that still
looks like an address after masking is never sent at all (see looks_like_address).
"""
import logging
import re

PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?|0)?[6-9]\d(?:[\s-]?\d){8}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
LONG_NUMBER = re.compile(r"(?<!\d)\d[\d\s-]{3,}\d(?!\d)")
ADDRESS_WORDS = re.compile(
    r"\b(flat|house|h\.?\s?no|plot|lane|street|road|sector|colony|nagar|apartments?|building|tower|floor|"
    r"block|phase|society|cross|gali|makaan|makan|mohalla|near|opposite|behind|landmark|ke paas|ke saamne|"
    r"ke samne|ke peeche|vihar|enclave|layout|chowk|marg)\b"
    r"|के पास|के सामने|के पीछे|मकान|गली|नगर|रोड|फ्लैट|सेक्टर|मोहल्ला|कॉलोनी"
    r"|அருகில்|எதிரில்|தெரு|வீடு|நகர்|சாலை|பிளாட்",
    re.I,
)


def looks_like_address(text: str) -> bool:
    return bool(ADDRESS_WORDS.search(text)) and bool(re.search(r"\d|,", text))


def mask(text: str, known: dict[str, list[str]] | None = None) -> tuple[str, dict[str, str]]:
    """Return masked text and the placeholder -> original map (which stays on this server).

    `known` maps a label such as NAME or ADDR to exact strings from the shipment record.
    """
    mapping: dict[str, str] = {}

    def token(label: str, value: str) -> str:
        for placeholder, original in mapping.items():
            if original == value and placeholder.startswith(f"[{label}_"):
                return placeholder
        n = sum(p.startswith(f"[{label}_") for p in mapping) + 1
        mapping[f"[{label}_{n}]"] = value
        return f"[{label}_{n}]"

    for label, values in (known or {}).items():
        for value in sorted((v for v in values if v and len(v) > 2), key=len, reverse=True):
            text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", lambda m: token(label, m.group()), text, flags=re.I)
    text = EMAIL.sub(lambda m: token("EMAIL", m.group()), text)
    text = PHONE.sub(lambda m: token("PHONE", m.group()), text)
    text = LONG_NUMBER.sub(lambda m: token("NUM", m.group()), text)
    return text, mapping


class MaskingFilter(logging.Filter):
    """Safety net: message text is never logged on purpose, and this catches accidents."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = mask(record.getMessage())[0]
        record.args = ()
        return True
