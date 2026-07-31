# DME Coordination — Design Writeup

**Problem.** Getting a Medicare patient their durable medical equipment (DME) is a
back-office coordination problem, not a UI problem. For Eleanor Martinez (72,
Original Medicare Part B, needs a standard manual wheelchair — K0001), a human
"care advocate" has to juggle three external parties that have no shared system
and constantly drop the ball: **suppliers** (who ghost, don't stock the item, or
won't take Medicare), the **PCP office** (whose written order gets lost or signed
with the wrong billing code), and **Medicare** (eligibility + coverage rules).
The goal is to automate that advocate.

## Approach & sequencing

I modeled the case as a **per-case state machine** with four independent
*coordination surfaces* (supplier / PCP order / insurance / patient) that advance
in parallel on each `tick()`. I chose a state machine over a linear script
because the hard part isn't the happy path — it's partial progress, retries, and
knowing when a thread is truly stuck. Explicit per-surface status makes all of
that inspectable.

Rough order of work over the time box:

1. **Domain model + state enums** — the vocabulary of the problem (case states,
   surface statuses, supplier/order/auth outcomes).
2. **Mocked external systems** — the actual difficulty lives here, so I invested
   in realistic, *seedable* failure behavior (see below).
3. **Coordinator** — the orchestration engine that decides the next action per
   surface and re-evaluates the case after each tick.
4. **API + webhooks + event log**, then a **CLI demo** and README.

## Architecture

```
Coordinator (1 per case)  ──ticks──►  advances all 4 surfaces, re-evaluates state
   │
   ├─ 📦 Supplier research  → SupplierPhoneMock   (work the list, one call/tick)
   ├─ 🩺 PCP order          → PCPOfficeMock        (request → nudge → sign)
   ├─ 💳 Insurance          → MedicareMock         (eligibility + coverage rules)
   └─ 📞 Patient callback   → PatientContactMock   (status updates + retry)

Everything emits append-only Events  →  GET /cases/{id}/events  (the audit trail)
```

- **Parallel surfaces.** Insurance and supplier work don't wait on the PCP order,
  mirroring how an advocate works every thread at once and compresses total time.
- **Event-driven ready.** The engine is driven by discrete ticks. In the API,
  inbound webhooks (supplier callback, PCP portal update, patient reply) re-tick
  the case — the same shape a production system would use instead of blocking on a
  phone line.
- **Terminal gates.** The case only reaches `delivery_scheduled` when the order is
  signed *with the correct code*, coverage is confirmed, **and** a supplier is
  matched *and* delivery-confirmed. A dead end → `blocked` for a human.

## Failure modes handled (the interesting part)

| Party | Failure | System response |
| ----- | ------- | --------------- |
| Supplier | No answer | Retry up to a cap, then move on |
| Supplier | Not accepting Medicare / out of stock / out of area | Skip, try next in directory |
| Supplier | Says "yes" then goes silent | Detected on delivery-confirm → un-match and **resume the search** |
| PCP | "We never got the request" | Resend |
| PCP | Slow / in queue | Nudge (bounded) |
| PCP | Signed with **wrong billing code** | Request re-issue with correct code |
| Medicare | Not Part B eligible | Case **blocked** early (no wasted work) |
| Medicare | Prior auth required (e.g. K0004) | Submit + await approval |
| Patient | Unreachable | Retry callback; keep working the case |

Scenarios are **deterministic per case id** (stable SHA-256 seed), so a reviewer
gets the same run twice and can select scenarios via `--seed`.

## What I deliberately cut (given the time box)

- **Persistence** — in-memory store instead of a DB. State model is DB-ready.
- **Auth / UI** — out of scope; this is the back-end engine.
- **Real integrations** — all external systems are mocked behind small seams
  (`app/mocks.py`) so real adapters can drop in without touching the coordinator.
- **Concurrency/async** — surfaces are logically parallel but stepped
  synchronously; clearer to read and reason about for a review.
- **LLM judgment** — the design has an obvious seam for it (parsing free-text
  supplier/PCP call outcomes) but it isn't needed to prove the coordination logic.

## What I'd do next

1. **Real adapters** behind the mock interfaces (telephony/IVR for suppliers,
   fax/portal for PCP, Medicare eligibility APIs), plus a durable job/queue so
   ticks resume across restarts and retries have real backoff + SLAs.
2. **Persistence + idempotent webhooks** so external callbacks can safely re-tick.
3. **Escalation & humans-in-the-loop** — when `blocked`, route to a person with the
   full event log as context; add timeouts that auto-escalate a stalled surface.
4. **An LLM step** at the seam to interpret messy real-world call outcomes and
   draft patient/PCP messages, with the deterministic engine still owning control
   flow.
5. **Observability** — metrics per surface (time-to-supplier, nudges-per-order)
   to find where cases actually stall.
