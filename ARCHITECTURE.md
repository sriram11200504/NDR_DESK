# Architecture

```mermaid
flowchart LR
  TMS[(Dellivery TMS)] -- "poll: last pages every 60 s, full sweep every 30 min" --> ING[ingest.py]
  TMS -. "webhook: only triggers a poll" .-> ING
  ING -- "new awb + attempt" --> AG[agent.py state machine]
  CH[Customer web chat] <--> AG
  EV["/api/eval hooks"] <--> AG
  AG --> NLU["nlu.py rules, 4 languages"]
  NLU -- "not understood" --> MASK[pii.py masks] --> LLM[llm.py Gemini, classify only]
  VO[voice.py keypad call] <--> AG
  TR[translate.py, for reading only] --> MASK
  MASK --> TR
  AG -- "customer said yes" --> WB[writeback.py idempotent] --> CL["tms.py limiter + retries"] --> TMS
  AG --> DB[(SQLite)]
  WB --> DB
  OPS[Ops console] --> DB
  OPS -- "takeover, book, return" --> AG
```

One Python process (FastAPI), one SQLite file, no build step.

## A conversation
`start → slot | address → confirm → TMS write → resolved`

1. Each message is checked for **STOP** first, in code, before anything else, even while a person has the chat.
2. `nlu.py` extracts facts: day, slot, address, pay online, refuse, yes/no. If it finds nothing, `llm.py` classifies a masked copy.
3. Facts go into a **draft**. The bot asks only for what is missing.
4. It repeats the full plan with the exact date. **Only a short, clear yes writes to the TMS.**
5. The customer hears "done" only after the TMS confirms.

## Writing to the TMS exactly once
`key = sha256(awb | action | payload | revision)`, saved as `pending` *before* sending.

| Failure | What happens |
|---|---|
| Response dropped | Retried with the same key. The TMS deduplicates |
| Every retry fails | Customer is told it is not confirmed yet, the desk is flagged, and the outbox retries with the same key |
| Server restarts mid-write | The pending row survives and the outbox finishes it |
| Customer moves Wed → Thu → Wed | The revision changes the key, so the TMS does not replay the old Wednesday answer |
| Our database is lost | The first write reads the shipment: skips if already applied, and takes its revision from the TMS timeline |
| "Yes" tapped twice | One lock per conversation; the second finds nothing to confirm |

**Rate limit:** sliding window of 30 per 60 s per key. Polling may use only 20 of them, so customers do not wait behind a sweep. A 429 pauses that key for `Retry-After`. 5xx and network errors back off 0.5, 1, 2, 4, 8 s with jitter, up to 6 tries.

## Gemini
All calls go through `gemini.py`. Each attempt has a time limit (4 s to read a message, 6 s to translate), then the second model is tried. A model that times out goes to the back of the queue for 30 s. Every failure returns nothing, and callers carry on without it.

**Translation** is display only. `messages.hide` records address text when a message is stored, so it can be masked or withheld later. A result is kept only if every placeholder and number survived.

**Voice** turns the conversation's current state into a keypad menu. A key press enters the agent as a known meaning, so it takes the same confirm step and the same write path as chat.

**Proof** (`proof.py`) is built from the `events` timeline alone, then compared with the TMS's own timeline.

## Data model
| Table | Holds |
|---|---|
| `ndrs` | One row per `awb + attempt_no`: this is the dedupe key |
| `conversations` | Status, mode (bot/human), outcome, draft. Unique per NDR |
| `messages` | What was said, by whom |
| `events` | The shipment timeline: every message, decision, write, key and handoff |
| `tms_writes` | Idempotency ledger and outbox |
| `translations` | One saved translation per message and language |
| `calls` | Voice calls: ringing, answered, missed, ended |
| `opt_outs` | Phones that must never be messaged |
| `llm_calls` | The masked text sent, tokens and ₹ cost, so Legal can audit it |

## Trade-offs
| Choice | Why | Cost |
|---|---|---|
| Rules first, LLM second | Free, instant, testable, and most data never leaves the server | New phrasings need the LLM or a rule |
| Template replies, not LLM text | The bot cannot invent a discount or a wrong date | Sounds less natural |
| Address text never goes to an LLM | Free-form addresses cannot be masked reliably | Unusual addresses take an extra question |
| SQLite, one process | Simple to run and explain; enough for the pilot | More than one server needs Postgres and a shared rate limiter |
| Web chat | No approval wait | Customers need the link. `agent.send()` is the single place to plug in WhatsApp |
| Eval TMS keys kept in memory only | They are someone else's secret | A restart ends open eval conversations' ability to write |

**Privacy:** phones and addresses are stored unencrypted in SQLite because the desk needs them. Restrict the volume, and agree a retention period before going live.
