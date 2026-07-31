"""Domain models for the DME coordination engine.

These model the real-world entities from the problem: a patient case, the four
coordination surfaces (supplier research, PCP order, insurance authorization,
patient callback), and the events emitted as the case is worked.

Everything is in-memory (no persistent DB) per the take-home constraints.
"""
from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #
class CaseState(str, enum.Enum):
    """Top-level lifecycle of a coordination case.

    The four coordination surfaces run largely in parallel, but the case as a
    whole moves through these gating states. We only reach READY_FOR_DELIVERY
    once a written order exists, coverage is confirmed, and a supplier is
    matched.
    """

    INTAKE_COMPLETE = "intake_complete"
    COORDINATING = "coordinating"          # working all surfaces
    READY_FOR_DELIVERY = "ready_for_delivery"  # order + coverage + supplier matched
    DELIVERY_SCHEDULED = "delivery_scheduled"
    CLOSED = "closed"
    BLOCKED = "blocked"                    # a surface hit a dead end needing a human


class SurfaceStatus(str, enum.Enum):
    """Status shared by each coordination surface."""

    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    WAITING = "waiting"        # waiting on an external callback (supplier/PCP/patient)
    DONE = "done"
    FAILED = "failed"          # exhausted retries / dead end


class SupplierOutcome(str, enum.Enum):
    """Result of contacting a single supplier about this case."""

    PENDING = "pending"           # queued, not yet called
    NO_ANSWER = "no_answer"       # nobody picked up -> retry later
    NOT_ACCEPTING = "not_accepting"   # not taking new Medicare patients
    OUT_OF_STOCK = "out_of_stock"     # doesn't stock K0001
    OUT_OF_AREA = "out_of_area"       # can't serve the patient's area
    SILENT_AFTER_YES = "silent_after_yes"  # said yes then ghosted
    AVAILABLE = "available"       # taking patients, in stock, can deliver


# --------------------------------------------------------------------------- #
# Core entities
# --------------------------------------------------------------------------- #
class Patient(BaseModel):
    name: str
    age: int
    medicare_plan: str
    has_supplemental: bool = False
    phone: Optional[str] = None
    reachable: bool = True


class Equipment(BaseModel):
    description: str
    billing_code: str  # e.g. K0001 for a standard manual wheelchair


class PCP(BaseModel):
    name: str
    practice: str
    phone: str
    location: str


class Supplier(BaseModel):
    supplier_name: str
    phone: str
    address: str


class SupplierContact(BaseModel):
    """Tracks our interaction with one supplier for this case."""

    id: str = Field(default_factory=lambda: _new_id("sc"))
    supplier: Supplier
    outcome: SupplierOutcome = SupplierOutcome.PENDING
    attempts: int = 0
    eta_days: Optional[int] = None
    last_contacted_at: Optional[datetime] = None
    notes: str = ""


class SupplierResearch(BaseModel):
    status: SurfaceStatus = SurfaceStatus.NOT_STARTED
    contacts: list[SupplierContact] = Field(default_factory=list)
    matched_contact_id: Optional[str] = None


class OrderStatus(str, enum.Enum):
    NOT_REQUESTED = "not_requested"
    REQUESTED = "requested"       # we asked the PCP office
    IN_PROGRESS = "in_progress"   # office acknowledged, being worked
    SIGNED = "signed"             # written order signed
    WRONG_CODE = "wrong_code"     # signed but billing code is wrong -> needs fix
    LOST = "lost"                 # office says they never got it


class PCPOrder(BaseModel):
    status: SurfaceStatus = SurfaceStatus.NOT_STARTED
    order_status: OrderStatus = OrderStatus.NOT_REQUESTED
    nudges: int = 0
    last_action_at: Optional[datetime] = None
    ordered_code: Optional[str] = None


class AuthStatus(str, enum.Enum):
    UNKNOWN = "unknown"
    ELIGIBLE = "eligible"
    NOT_ELIGIBLE = "not_eligible"
    PRIOR_AUTH_REQUIRED = "prior_auth_required"
    PRIOR_AUTH_APPROVED = "prior_auth_approved"


class InsuranceAuth(BaseModel):
    status: SurfaceStatus = SurfaceStatus.NOT_STARTED
    eligibility: AuthStatus = AuthStatus.UNKNOWN
    coverage_confirmed: bool = False
    prior_auth_required: bool = False
    prior_auth_approved: bool = False
    patient_responsibility_pct: Optional[int] = None
    coverage_doc_url: Optional[str] = None


class PatientCallback(BaseModel):
    status: SurfaceStatus = SurfaceStatus.NOT_STARTED
    updates_sent: int = 0
    last_update_at: Optional[datetime] = None


# --------------------------------------------------------------------------- #
# Events
# --------------------------------------------------------------------------- #
class Event(BaseModel):
    id: str = Field(default_factory=lambda: _new_id("evt"))
    at: datetime = Field(default_factory=_now)
    surface: str            # supplier | pcp | insurance | patient | case
    kind: str               # short machine-friendly event kind
    message: str            # human-readable description
    data: dict = Field(default_factory=dict)


# --------------------------------------------------------------------------- #
# The case aggregate
# --------------------------------------------------------------------------- #
class Case(BaseModel):
    id: str = Field(default_factory=lambda: _new_id("case"))
    created_at: datetime = Field(default_factory=_now)
    state: CaseState = CaseState.INTAKE_COMPLETE

    patient: Patient
    equipment: Equipment
    pcp: PCP

    supplier_research: SupplierResearch = Field(default_factory=SupplierResearch)
    pcp_order: PCPOrder = Field(default_factory=PCPOrder)
    insurance: InsuranceAuth = Field(default_factory=InsuranceAuth)
    patient_callback: PatientCallback = Field(default_factory=PatientCallback)

    events: list[Event] = Field(default_factory=list)

    def log(self, surface: str, kind: str, message: str, **data) -> Event:
        evt = Event(surface=surface, kind=kind, message=message, data=data)
        self.events.append(evt)
        return evt

    @property
    def matched_supplier(self) -> Optional[SupplierContact]:
        mid = self.supplier_research.matched_contact_id
        if not mid:
            return None
        for c in self.supplier_research.contacts:
            if c.id == mid:
                return c
        return None
