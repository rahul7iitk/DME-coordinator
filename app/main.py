"""FastAPI service exposing the DME coordination engine.

Endpoints
---------
POST /cases                     -> create Eleanor's case (or a custom one)
GET  /cases                     -> list cases (summaries)
GET  /cases/{id}                -> full case detail
GET  /cases/{id}/events         -> structured event log (the audit trail)
POST /cases/{id}/tick           -> advance the case one step
POST /cases/{id}/run            -> drive the case to completion (demo shortcut)

Inbound webhooks (mocked external systems calling back into us)
--------------------------------------------------------------
POST /webhooks/supplier-callback  -> a supplier returns our call
POST /webhooks/pcp-update         -> the PCP office/portal posts an order update
POST /webhooks/patient-reply      -> the patient responds to an outreach

The webhooks mirror how a real event-driven system would react to external
signals: each one records the inbound signal and re-ticks the case. In this
demo the mocks already model those parties, so the webhooks primarily exist to
show the integration surface and to let a reviewer poke the case by hand.
"""
from __future__ import annotations

import pathlib
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from .models import Case, CaseState, SurfaceStatus
from .seed import make_eleanor_case
from .store import STORE

app = FastAPI(
    title="DME Back-End Coordination",
    description="Automates Medicare DME coordination across supplier, PCP, and Medicare.",
    version="0.1.0",
)

_STATIC_DIR = pathlib.Path(__file__).resolve().parent.parent / "static"


# --------------------------------------------------------------------------- #
# Response shaping
# --------------------------------------------------------------------------- #
def _summary(case: Case) -> dict:
    ms = case.matched_supplier
    return {
        "id": case.id,
        "state": case.state.value,
        "patient": case.patient.name,
        "equipment": f"{case.equipment.description} ({case.equipment.billing_code})",
        "surfaces": {
            "supplier": case.supplier_research.status.value,
            "pcp_order": case.pcp_order.status.value,
            "insurance": case.insurance.status.value,
            "patient": case.patient_callback.status.value,
        },
        "matched_supplier": ms.supplier.supplier_name if ms else None,
        "order_code": case.pcp_order.ordered_code,
        "patient_responsibility_pct": case.insurance.patient_responsibility_pct,
        "events": len(case.events),
    }


def _require(case_id: str):
    coord = STORE.get(case_id)
    if coord is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} not found")
    return coord


# --------------------------------------------------------------------------- #
# Case lifecycle
# --------------------------------------------------------------------------- #
@app.post("/cases", status_code=201)
def create_case():
    """Create the seeded Eleanor Martinez case."""
    case = make_eleanor_case()
    STORE.add(case)
    return _summary(case)


@app.get("/cases")
def list_cases():
    return [_summary(c) for c in STORE.list_cases()]


@app.get("/cases/{case_id}")
def get_case(case_id: str):
    return _require(case_id).case


@app.get("/cases/{case_id}/events")
def get_events(case_id: str):
    return _require(case_id).case.events


@app.post("/cases/{case_id}/tick")
def tick_case(case_id: str):
    coord = _require(case_id)
    coord.tick()
    return _summary(coord.case)


@app.post("/cases/{case_id}/run")
def run_case(case_id: str, max_ticks: int = 30):
    coord = _require(case_id)
    coord.run_to_completion(max_ticks=max_ticks)
    return _summary(coord.case)


# --------------------------------------------------------------------------- #
# Inbound webhooks from mocked external systems
# --------------------------------------------------------------------------- #
class SupplierCallback(BaseModel):
    case_id: str
    supplier_name: str
    accepting: bool
    in_stock: bool = True
    eta_days: Optional[int] = None


class PCPUpdate(BaseModel):
    case_id: str
    signed: bool
    billing_code: Optional[str] = None


class PatientReply(BaseModel):
    case_id: str
    reachable: bool = True
    message: Optional[str] = None


@app.post("/webhooks/supplier-callback")
def supplier_callback(payload: SupplierCallback):
    coord = _require(payload.case_id)
    coord.case.log(
        "supplier",
        "inbound_callback",
        f"Inbound callback from {payload.supplier_name}: "
        f"accepting={payload.accepting}, in_stock={payload.in_stock}, eta={payload.eta_days}",
        **payload.model_dump(),
    )
    coord.tick()
    return _summary(coord.case)


@app.post("/webhooks/pcp-update")
def pcp_update(payload: PCPUpdate):
    coord = _require(payload.case_id)
    coord.case.log(
        "pcp",
        "inbound_update",
        f"Inbound PCP update: signed={payload.signed}, code={payload.billing_code}",
        **payload.model_dump(),
    )
    coord.tick()
    return _summary(coord.case)


@app.post("/webhooks/patient-reply")
def patient_reply(payload: PatientReply):
    coord = _require(payload.case_id)
    coord.case.patient.reachable = payload.reachable
    coord.case.log(
        "patient",
        "inbound_reply",
        f"Inbound patient reply: reachable={payload.reachable} {payload.message or ''}".strip(),
        **payload.model_dump(),
    )
    coord.tick()
    return _summary(coord.case)


@app.get("/api/cases/{case_id}/ui")
def get_case_ui(case_id: str):
    """Return a UI-friendly snapshot of the full case state."""
    coord = _require(case_id)
    c = coord.case
    ms = c.matched_supplier
    return {
        "id": c.id,
        "state": c.state.value,
        "patient": {
            "name": c.patient.name,
            "age": c.patient.age,
            "plan": c.patient.medicare_plan,
            "phone": c.patient.phone,
            "supplemental": c.patient.has_supplemental,
        },
        "equipment": {
            "description": c.equipment.description,
            "billing_code": c.equipment.billing_code,
        },
        "pcp": {
            "name": c.pcp.name,
            "practice": c.pcp.practice,
            "phone": c.pcp.phone,
        },
        "surfaces": {
            "supplier": {
                "status": c.supplier_research.status.value,
                "matched": ms.supplier.supplier_name if ms else None,
                "matched_eta": ms.eta_days if ms else None,
                "contacts": [
                    {
                        "name": sc.supplier.supplier_name,
                        "outcome": sc.outcome.value,
                        "attempts": sc.attempts,
                        "eta_days": sc.eta_days,
                        "notes": sc.notes,
                    }
                    for sc in c.supplier_research.contacts
                ],
            },
            "pcp_order": {
                "status": c.pcp_order.status.value,
                "order_status": c.pcp_order.order_status.value,
                "nudges": c.pcp_order.nudges,
                "ordered_code": c.pcp_order.ordered_code,
            },
            "insurance": {
                "status": c.insurance.status.value,
                "eligibility": c.insurance.eligibility.value,
                "coverage_confirmed": c.insurance.coverage_confirmed,
                "prior_auth_required": c.insurance.prior_auth_required,
                "prior_auth_approved": c.insurance.prior_auth_approved,
                "patient_responsibility_pct": c.insurance.patient_responsibility_pct,
            },
            "patient": {
                "status": c.patient_callback.status.value,
                "updates_sent": c.patient_callback.updates_sent,
            },
        },
        "events": [
            {
                "id": e.id,
                "at": e.at.isoformat(),
                "surface": e.surface,
                "kind": e.kind,
                "message": e.message,
            }
            for e in c.events
        ],
    }


@app.get("/ui", response_class=HTMLResponse)
def serve_ui():
    """Serve the single-page demo UI."""
    html_path = _STATIC_DIR / "index.html"
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


@app.get("/")
def root():
    return {
        "service": "DME Back-End Coordination",
        "ui": "/ui",
        "try": "POST /cases, then POST /cases/{id}/run, then GET /cases/{id}/events",
    }
