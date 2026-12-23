# Dellivery NDR Rescue

**When a delivery fails, this app talks to the customer in their own language, agrees a new plan, and books it with the courier exactly once.**

![Live demo: the customer's chat on the left, what reached the TMS on the right](docs/images/demo.jpg)

[Discovery note](docs/discovery.md) · [Architecture](ARCHITECTURE.md)

> **Demo login:** Demo login credentials are provided in the submission notes.

**Contents:** [The problem](#the-problem) · [How it works](#how-it-works) · [Features](#features) · [What makes it different](#what-makes-it-different) · [Run it](#run-it) · [Five-minute demo](#five-minute-demo) · [Safety rules](#safety-rules) · [Results](#results) · [Project map](#project-map) · [Deploy](#deploy) · [Known limits](#known-limits)

## The problem
An **NDR** (non-delivery report) is a parcel the courier could not hand over. The customer was out, the address was incomplete, the cash was not ready, or they changed their mind.

Today someone at the NDR desk has to phone each customer. Many are never reached, and the parcel goes back to the seller. Most of these need only a short conversation: *when should we come, where, and how will you pay?*

This app has that conversation automatically. The desk handles only the cases that need a person.

**Two words used below:** the **TMS** is Dellivery's transport management system, which holds every shipment. An **AWB** is a shipment's tracking number.

## How it works

```mermaid
flowchart LR
  A[Delivery fails] --> B[App reads it from the TMS]
  B --> C[Messages the customer in their language]
  C --> D[Customer replies]
  D --> E[App repeats the exact plan]
  E -- "clear yes" --> F[Books it in the TMS once]
  E -- "no, or a change" --> D
  D -- "needs a person" --> G[NDR desk]
```

1. **Read.** The app checks the TMS feed every 60 seconds and picks up new failures.
2. **Ask.** The first message depends on why the delivery failed: a wrong address gets a different question from missing cash.
3. **Understand.** Built-in rules read the reply in English, Hinglish, Hindi or Tamil. If they can't, Google Gemini classifies a masked copy.
4. **Confirm.** The app repeats the plan with the real date: "Delivery: tomorrow (Wed 23 Dec), evening. Is this correct?"
5. **Write.** Only a clear yes changes anything in the TMS. The customer hears "done" only after the TMS confirms.

**Example**

> **App:** Namaste Demo, main Dellivery assistant hoon… Dobara kab aayein?
> **Customer:** kal shaam ko bhej do
> **App:** Delivery: kal (Wed 23 Dec), shaam. Kya yeh sahi hai?
> **Customer:** haan sahi hai
> **App:** Ho gaya. Delivery kal (Wed 23 Dec), shaam ke liye book hai.

## Features

| Feature | What it does |
|---|---|
| **Customer chat** | A WhatsApp-style page. Books a slot, fixes an address, switches cash to online payment, or confirms a return |
| **Read in your language** | The reader picks one of 11 languages and the chat is translated. The original is one click away |
| **Voice call** | For customers who don't reply. A spoken keypad menu in English, Hindi or Tamil: "Deliver again: press 1" |
| **Proof label** | For every booking: the customer's own words, the plan they agreed to, and each attempt to send it |
| **Failure drill** | "Break the TMS" loses a real answer on purpose, to show that the retry does not book twice |
| **NDR desk** | Every chat, with search, filters, live numbers and a full timeline. Staff can take over, reply and book |
| **Brand settings** | Languages, tone and allowed actions for each brand, in [brands.json](brands.json) |

### Chat translation
![The customer reads the chat in Telugu](docs/images/translate.jpg)

Choose a language under **Read in** (customer) or **Read this chat in** (desk): English, Hindi, Tamil, Telugu, Kannada, Malayalam, Marathi, Bengali, Gujarati, Punjabi or Hinglish.

- The original shows at once and the translation replaces it, usually in 1 to 4 seconds. Each message is translated once per language, then saved.
- Names, phones, addresses and brand names are hidden before anything is sent to Gemini, then put back here.
- Text the customer typed as an address is never sent. It is shown as written, with a note.
- If a date, amount or other number changes in translation, the app throws the translation away and keeps the original.
- Translation is only for reading. Bookings always use the original words.

### The NDR desk
![The desk: conversations, a chat translated to English, and the proof label](docs/images/desk.jpg)

## What makes it different
1. **It proves it books once.** Judges can lose a TMS answer live, then press **Check with the TMS** to compare what we sent with what the TMS holds.
2. **It can answer "why was this booked?"** The proof label shows the customer's words next to the booking.
3. **AI never makes the decision.** Gemini only sorts messages and translates. It can't write a reply, promise a discount or book anything.
4. **It still works when the AI is down.** If Gemini is slow or fails, the app tries a second model, then asks the customer to rephrase or shows the original text.

## Run it
You need Python 3.12.

**1. Install**
```bash
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```
```bash
cp .env.example .env
```

**2. Get a sandbox key**
```bash
curl -X POST https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants -H 'content-type: application/json' -d '{"name":"my-team"}'
```

**3. Fill in `.env`**

| Setting | Needed? | What it is |
|---|---|---|
| `TMS_API_KEY` | Yes | The sandbox key from step 2 |
| `OPS_PASSWORD` | Yes | Password for the demo and desk pages. The username is `ops` |
| `SECRET_KEY` | For hosting | Any long random text. Without it, a restart signs everyone out |
| `GEMINI_API_KEY` | Optional | Turns on translation and the AI fallback. Use a [paid-tier key](#safety-rules) |

`.env` is git-ignored. Never commit it.

**4. Start**
```bash
.venv/bin/python -m uvicorn app.main:app --port 8000 --no-access-log
```

Open http://localhost:8000 and sign in. The first start reads all 2,000 or so NDRs, which takes 2 to 4 minutes because of the TMS rate limit. You can use the demo page meanwhile.

## Five-minute demo
1. On **Live demo**, choose *Not reachable* and *Hinglish*, then **Start this delivery**.
2. Under the phone, click `kal shaam ko bhej do`. The app repeats the plan. Nothing has been written yet.
3. Click **Lose the next answer**, then reply `haan sahi hai`. The label shows two sends with the same barcode: the first answer was lost, the second confirmed.
4. Click **Check with the TMS**. It holds one booking.
5. In the phone, set **Read in** to another language.
6. Start another delivery and click **Customer is not replying: call them**. Answer, and book with the keypad.
7. Start one more and reply `STOP`. Nobody can message that customer again, not even the desk.
8. Open **Desk**, choose *Demo shipments*, and see the same chats with their timelines.

## Safety rules

| Rule | How it is enforced |
|---|---|
| STOP means stop | Checked in code before anything else. After it, both the bot and the desk are blocked |
| No promises of refunds, discounts or free delivery | Replies are fixed templates, and every outgoing message is checked, including ones typed by staff |
| No booking without a yes | Only a short, clear yes to a stated plan writes to the TMS |
| No double booking | Each write has a fixed key that is saved before sending and reused on every retry |
| No personal data to the AI | Names, phones and addresses are masked. Text that looks like an address is not sent |
| No secrets in the repo | Keys live only in `.env` |

**Use a paid Gemini key with real customers.** On the free tier, Google may use prompts to improve its products and people may review them. On the paid tier it does not, but prompts are still kept for a limited time to check for abuse. Clear this with Legal first.

## Results
Measured on 22 Dec 2026.

| Test | Result |
|---|---|
| Automated tests | 85 passed |
| 300 sample conversations, simulated TMS | 300/300. The first run was 289/300; two parser bugs were fixed |
| 61 extra paraphrases, simulated TMS | 61/61. The first run was 59/61 |
| Conversations on the live sandbox | 5/5 in the latest run, checked against the TMS timeline |
| Cost per rescued shipment, 300 samples | ₹2.66 including desk time, ₹0.50 without. The target is under ₹10 |

**Read these with care.** The 300 samples repeat about 125 texts and the paraphrases were written by the parser's author, so 100% means "no known failures", not the accuracy to expect from real customers. These tests use the built-in rules only, without Gemini. The costs rest on assumed message and desk prices, set in `.env`.

**Speed**, on a laptop with 2,000 conversations and a simulated TMS that answers instantly:

| Measure | Result |
|---|---|
| Read and contact 2,000 NDRs | About 1.4 s |
| 200 customers replying at once | All booked. Typical reply 2 to 4 ms, 60 to 140 messages a second depending on the disk |
| Desk numbers panel | About 1 ms, down from 56 ms |
| Desk conversation list | About 4 ms, down from 11 ms |
| Gemini reading an unclear message | About 1 s and ₹0.02 |
| Gemini translating a short chat | Usually 1 to 4 s and about ₹0.05 per language |

In real use the **TMS limit of 30 requests a minute** is what sets the pace. A rescue needs about 2 requests, so one key allows about 15 rescues a minute.

**Run the checks yourself**
```bash
.venv/bin/python -m pytest -q
```
```bash
.venv/bin/python scripts/eval_harness.py
```
```bash
.venv/bin/python scripts/bench.py
```
Against the live sandbox, with the app running:
```bash
.venv/bin/python scripts/eval_harness.py --live 5
```

## Project map

| Path | What is in it |
|---|---|
| `app/agent.py` | The conversation: what to ask next, when to confirm, when to hand over |
| `app/nlu.py` | Rules that read replies in four languages |
| `app/messages.py` | Every reply the bot can send |
| `app/writeback.py`, `app/tms.py` | Writing to the TMS once, with retries and the rate limit |
| `app/proof.py` | Proof labels and the check against the TMS |
| `app/voice.py` | The keypad call |
| `app/translate.py`, `app/llm.py`, `app/gemini.py` | Translation, reading unclear messages, and the Gemini connection |
| `app/pii.py` | Masking personal data |
| `app/ingest.py`, `app/metrics.py`, `app/db.py` | Reading the TMS feed, desk numbers, and storage |
| `app/main.py`, `app/static/` | Web addresses and pages |
| `tests/`, `scripts/`, `pack/` | Tests, evaluation and speed scripts, and sample conversations |

**Built with** Python, FastAPI, SQLite, the `google-genai` SDK and plain HTML and JavaScript. There is no build step.

### Evaluation hooks
Active only when `EVAL_HOOKS_ENABLED=true`.

| Endpoint | Body | Returns |
|---|---|---|
| `POST /api/eval/conversations` | `{"awb", "tms_api_key"}` | `{"conversation_id", "messages": [{"text"}]}` |
| `POST /api/eval/conversations/{id}/messages` | `{"text"}` | `{"messages": [{"text"}]}`, after any TMS write |

### Scope

| | Item | State |
|---|---|---|
| M1 to M6 | Discovery, TMS client, agent, write-back, desk, safety | Done |
| G1, G2 | Eval harness with cost per rescue, brand settings | Done |
| Bonus | Pincode check, Hindi and Tamil script, voice call | Done. The call rings in the browser, not on a phone line |
| Extra | Translation, proof labels, failure drill | Done |

## Deploy
Use the `Dockerfile` on any always-on host with a **persistent volume** mounted at `/data`. Run **one** instance only, because the rate limiter and conversation locks live in memory. Add the settings from `.env.example`, and keep `EVAL_HOOKS_ENABLED=true` for grading. The health check is `/healthz`.

**Test login:** Demo login credentials are provided in the submission notes (configured via `OPS_USER` and `OPS_PASSWORD` on the host).

## Known limits
- Customers open the chat from a link. Nothing is sent to a real phone or WhatsApp yet.
- The voice call uses the device's own voice, so how it sounds, and whether Hindi or Tamil is available, depends on the device.
- Gemini can be busy. Translation then takes longer or shows the original with **Try again**.
- "Rescued" means a new attempt is booked. The sandbox does not report whether it was delivered.
- Hindi and Tamil replies, and all translations, need a native speaker's review before real customers see them.
- The Docker image has not been built or tested yet.

## AI usage log
| Date | Tool | Used for |
|---|---|---|
| 22 Dec 2026 | Claude Code (Claude Opus 5.6) | Read the pilot pack, tested the sandbox, and wrote the code, tests and docs |
| In the app | Google Gemini 3.5 Flash-Lite, with 3.1 Flash-Lite as backup | Reads unclear messages and translates the chat |
