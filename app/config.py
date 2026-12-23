"""All settings come from the environment (or a local, git-ignored .env file)."""
import json
import os
import re
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), re.split(r"(?:^|\s)#", value, maxsplit=1)[0].strip())


if os.environ.get("NDR_SKIP_DOTENV") != "1":  # tests must never pick up a real key
    _load_dotenv(ROOT / ".env")


def _bool(name: str, default: str = "false") -> bool:
    return os.environ.get(name, default).lower() in ("1", "true", "yes", "on")


TMS_BASE_URL = os.environ.get("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
TMS_API_KEY = os.environ.get("TMS_API_KEY", "")
TMS_RATE_PER_MIN = int(os.environ.get("TMS_RATE_PER_MIN", "30"))
TMS_TIMEOUT_S = float(os.environ.get("TMS_TIMEOUT_S", "10"))
TMS_MAX_ATTEMPTS = int(os.environ.get("TMS_MAX_ATTEMPTS", "6"))
TMS_BACKOFF_BASE_S = float(os.environ.get("TMS_BACKOFF_BASE_S", "0.5"))

DB_PATH = os.environ.get("DB_PATH", str(ROOT / "data" / "ndr.db"))
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")

EVAL_HOOKS_ENABLED = _bool("EVAL_HOOKS_ENABLED")
POLLER_ENABLED = _bool("POLLER_ENABLED", "true")
POLL_INTERVAL_S = int(os.environ.get("POLL_INTERVAL_S", "60"))
FULL_SWEEP_INTERVAL_S = int(os.environ.get("FULL_SWEEP_INTERVAL_S", "1800"))
# 0 = contact every open NDR, however old.
AUTO_CONTACT_MAX_AGE_HOURS = float(os.environ.get("AUTO_CONTACT_MAX_AGE_HOURS", "0"))

REMINDER_AFTER_MIN = float(os.environ.get("REMINDER_AFTER_MIN", "120"))
HANDOFF_AFTER_MIN = float(os.environ.get("HANDOFF_AFTER_MIN", "120"))

OPS_USER = os.environ.get("OPS_USER", "ops")
OPS_PASSWORD = os.environ.get("OPS_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY") or secrets.token_hex(32)

# Gemini: reads messages the deterministic parser cannot, and translates the chat for its reader.
# Use a PAID-tier key: on the free tier Google may use prompts for training and human review.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
# Tried in order. Small, fast models: the work is short, and a customer is waiting.
LLM_MODELS = [m.strip() for m in os.environ.get("LLM_MODELS", "gemini-3.5-flash-lite,gemini-3.1-flash-lite").split(",") if m.strip()]
LLM_THINKING_LEVEL = os.environ.get("LLM_THINKING_LEVEL", "minimal")  # gemini-3.8-flash needs at least "low"
# US$ per million tokens (input, output), paid tier, from 1 Jan 2027. Unlisted models are costed at the highest price here.
LLM_PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50), "gemini-3.8-flash": (1.50, 7.50)}

# Cost model. These three are ASSUMPTIONS: replace them with Dellivery finance's numbers.
USD_INR = float(os.environ.get("USD_INR", "90"))
MSG_COST_INR = float(os.environ.get("MSG_COST_INR", "0.15"))  # per business-initiated message
OPS_COST_PER_HANDOFF_INR = float(os.environ.get("OPS_COST_PER_HANDOFF_INR", "10"))

_BRANDS = json.loads((ROOT / "brands.json").read_text())


def brand_config(brand: str) -> dict:
    return {**_BRANDS["default"], **_BRANDS["brands"].get(brand, {})}
