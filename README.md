# DME Back-End Coordination

Automates the coordination workflow for getting a Medicare patient their durable
medical equipment (DME) — modeled on the take-home case of **Eleanor Martinez**,
72, who needs a standard manual wheelchair (billing code **K0001**) under
Original Medicare Part B.

The system plays the role of a **software care advocate**: it works four
coordination surfaces in parallel and drives the case from intake to a scheduled
delivery, handling the real-world failure modes along the way.

```
                 ┌──────────────────────────────────────────┐
                 │            Coordinator (per case)          │
                 │        state machine · one tick/step       │
                 └──────────────────────────────────────────┘
     ┌───────────────┬───────────────┬───────────────┬───────────────┐
     ▼               ▼               ▼               ▼
 📦 Supplier     🩺 PCP order     💳 Insurance     📞 Patient
   research       tracking &       (Medicare       status
   (work the      nudging          eligibility +   callbacks
   list)                           coverage)
     │               │               │               │
     ▼               ▼               ▼               ▼
  MOCKED external systems (phone / portal / Medicare) — see app/mocks.py
```

## What it does

For each case, the coordinator:

1. **Supplier research** — works the supplier directory one call at a time:
   asks each if they're taking Medicare patients, stock K0001, and delivery ETA.
   Handles *no-answer → retry*, *not accepting*, *out of stock*, *out of area*,
   and *"said yes then went silent"* (detected on delivery-confirm → resumes the
   search).
2. **PCP order tracking & nudging** — requests the written order from the PCP
   office; handles *lost request → resend*, *slow queue → nudge*, and
   *wrong billing code → request re-issue*.
3. **Insurance authorization** — checks Medicare Part B eligibility and coverage
   for the billing code (K0001: covered, no prior auth, patient owes ~20%).
   Blocks the case if the patient isn't eligible; submits prior auth if required
   (e.g. a power chair, K0004).
4. **Patient callback** — sends the patient a plain-language status update at
   each meaningful step; retries if unreachable.

The case reaches **`delivery_scheduled`** only when the order is signed with the
correct code, coverage is confirmed, and a supplier is matched **and** confirmed.
A final safety check ensures the order's billing code matches the equipment
before a claim would go out. If a surface hits a dead end it goes **`blocked`**
for a human.

Everything is an **append-only event log** (`GET /cases/{id}/events`) — the audit
trail of every call, nudge, and decision.

## Requirements

- Python 3.9+
- Install deps (from public PyPI):

```bash
cd dme-coordinator
python3 -m venv .venv && source .venv/bin/activate
pip install --index-url https://pypi.org/simple -r requirements.txt
```

## Run the demo

Start the server and open the interactive UI in your browser:

```bash
uvicorn app.main:app --reload
```

Then open **<http://localhost:8000/ui>** in your browser.

The UI lets you:

- **Step through** the coordination one tick at a time (⏭ Next Step)
- **Auto-run** the full case with adjustable speed (▶ Auto-Run, 0.2s–2s per step)
- **Watch all 4 surfaces live**: supplier research, doctor's order, insurance check, and patient updates
- **See every event** in a scrolling timeline as they happen
- **Get a summary overlay** when the case reaches delivery or gets blocked

No extra dependencies needed — it's a single self-contained HTML page served by FastAPI.

## Project layout

```
dme-coordinator/
├── app/
│   ├── models.py        # domain models + case state machine enums
│   ├── mocks.py         # mocked suppliers / PCP / Medicare / patient
│   ├── coordinator.py   # the orchestration engine (the "software care advocate")
│   ├── store.py         # in-memory case store
│   ├── seed.py          # Eleanor's case + sample supplier directory
│   └── main.py          # FastAPI app: endpoints + webhooks + UI serving
├── static/
│   └── index.html       # interactive browser-based demo UI
├── demo.py              # standalone CLI demo driver
├── requirements.txt
└── README.md
```

## What's mocked (explicit)

| Real world | Mock | Notes |
| ---------- | ---- | ----- |
| Supplier phone calls | `SupplierPhoneMock` | Each supplier gets a stable hidden profile; models no-answer/ghosting/etc. |
| PCP office / portal | `PCPOfficeMock` | Lost / slow / wrong-code / prompt behaviors |
| Medicare eligibility & coverage | `MedicareMock` | Coverage rules keyed by billing code (K0001, K0004) |
| Patient outreach | `PatientContactMock` | Reachable vs. goes quiet |
| Persistence | in-memory `CaseStore` | No DB, per the constraints |
| Auth / UI | — | Skipped, per the constraints |

## Design notes

- **State machine over a script.** Each surface has its own status; the case
  aggregate re-evaluates after every tick. This makes partial progress, retries,
  and blocking explicit and inspectable — the same shape a production event-driven
  orchestrator would take.
- **Parallel surfaces.** Insurance and supplier work don't wait on the order,
  mirroring how a care advocate works all threads at once.
- **Deterministic + seedable.** Scenarios reproduce from the case id (stable
  SHA-256 seed), so a reviewer sees the same run twice and can pick scenarios.
- **Everything is an event.** The append-only log is the source of truth for
  "what did the system do and why."
```
