# Discovery note: NDR rescue pilot

**Sources:** client brief, kick-off call (Ritu, Karan, Fatima), 2,000 NDR events, 300 sample conversations, and tests against the TMS sandbox on 22 Dec 2026.

## Users
| Who | What they need |
|---|---|
| **Customer** | To fix the delivery in one or two replies, in their own language and script |
| **NDR desk** (Fatima, 40 people, Gurugram) | To see only the chats that need a person, and to take over with full context |
| **Head of Ops** (Ritu) | Rescued count, RTO rate, and a cost per rescue she can defend to finance |
| **TMS team** (Karan) | No overload, and never the same re-attempt twice |
| **Brands and Legal** | No promises of money, no customer data in third-party AI logs, STOP honoured for good |

## Today
About 18% of COD shipments fail the first attempt. The desk calls from a spreadsheet and reaches about 35% of customers, usually after the parcel is already marked for return. Each return costs the brand ₹150-200.

**What the 2,000 events show:** not reachable 38%, address issue 23%, asked for later 14%, refused 13%, cash not ready 12%. So up to 87% may be fixable by a slot, an address or a payment link. Half are already on attempt 2, so speed matters.

**What testing the sandbox showed (not in the docs):**
1. **Updating the address or payment mode does not send the courier out again.** The shipment stays in `NDR` until a re-attempt is booked. The bot therefore always asks for a slot after either one.
2. **A reused `Idempotency-Key` returns the old booking with a 200**, even with a new date. A key made only from the shipment and date would silently lose a customer's change of mind.
3. New NDRs are added at the *end* of the feed, so the bot can check the last page each minute instead of all 40+.
4. After opt-out, the TMS refuses every other write (409).

## Success metrics
| Metric | Today | 4-week target | How we measure it |
|---|---|---|---|
| RTO rate, pilot brands | 31% | below 24% | TMS final status, against similar brands not in the pilot |
| Re-attempt success | not known: **ask Ritu** | above 70% | Delivered ÷ re-attempts booked by the bot. Needs delivery results the sandbox does not have |
| Contacted within 30 min of failure | n/a | 100% | `attempted_at` to first message |
| Median time to resolve | n/a | under 2 h | First message to confirmed outcome in the TMS |
| Cost per rescued shipment | n/a | under ₹10 | AI + messaging + desk time |

"Rescued" in the console means **re-attempt booked**, not delivered. We should not report it as an RTO reduction until delivery results come back.

## Scope
**In:** feed polling; chat in English, Hinglish, Hindi and Tamil; slot, address with pincode check, prepaid link, return; one reminder, then the desk; STOP; ops console with takeover; per-brand settings.

**Out, and why**
- **Voice calls:** a wrong booking costs more than a missed call. Get chat right first.
- **Real WhatsApp:** needs a verified business number and approved templates, which take longer than 5 days. The web chat uses the same agent, and one function sends every message.
- **Partial orders, exchanges, refund queries:** these go to the desk.
- **Slots beyond 3 days or on Sundays:** the TMS refuses them.

## Risks
| Risk | What we do |
|---|---|
| Wrong slot booked | Nothing is written until the customer says yes to the exact date and slot. A vague "ok but..." does not count |
| Double booking | The key is saved before sending. Retries reuse it, even after a restart |
| Chat link never reaches the customer | **Biggest open risk.** Start WhatsApp template approval in week 1 |
| Personal data reaching an AI vendor | Built-in parser first. AI sees masked text only, and never text that looks like an address |
| Desk flooded by non-responders | Queue filters. Watch the takeover rate daily |
| Someone promises a discount | Fixed replies for the bot. The same check blocks desk messages |

## Questions for the client
1. What is today's re-attempt success rate, and which brands are the control group?
2. Can we message at night? The 30-minute target and quiet hours conflict for evening failures.
3. If a customer sends STOP about one shipment, does that cover all brands? We assume **yes, all of them**.
4. Does the desk's cost count towards the ₹10? We show the figure both ways.
