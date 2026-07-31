"""The coordination engine.

This is the "care advocate in software." It drives a case across the four
coordination surfaces via a state machine, deciding the next action at each
handoff and handling the documented failure modes:

  * supplier can't serve  -> move to the next supplier on the list
  * supplier goes silent   -> detected on delivery-confirm, re-open the search
  * order falls in a hole   -> office says "never got it", resend
  * order is wrong          -> wrong billing code, ask for re-issue
  * patient goes quiet      -> retry the callback, flag if unreachable

The engine is deterministic and seedable (via the case id) so the demo is
reproducible. It is driven by an explicit `tick()`: each tick advances every
surface by one step. In the API, ticks are triggered by a "start" call and by
inbound webhooks (a supplier callback, a PCP portal update, etc.). This mirrors
how a real event-driven orchestrator would react to external signals rather
than blocking on them.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import mocks
from .models import (
    AuthStatus,
    Case,
    CaseState,
    OrderStatus,
    SupplierContact,
    SupplierOutcome,
    SurfaceStatus,
)

MAX_SUPPLIER_ATTEMPTS = 3  # per supplier before giving up on that one
MAX_PCP_NUDGES = 4


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed_from_case(case: Case) -> int:
    # NOTE: use a stable hash (not builtin hash(), which is randomized per
    # process via PYTHONHASHSEED) so a given case id reproduces the same
    # scenario across runs.
    import hashlib

    digest = hashlib.sha256(case.id.encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


class Coordinator:
    """Holds the mocked external systems for a case and advances its state.

    One Coordinator instance is created per case (the mocks carry per-case
    hidden state such as each supplier's hidden profile).
    """

    def __init__(self, case: Case):
        self.case = case
        seed = _seed_from_case(case)
        self.suppliers = mocks.SupplierPhoneMock(seed)
        self.pcp = mocks.PCPOfficeMock(seed, correct_code=case.equipment.billing_code)
        self.medicare = mocks.MedicareMock()
        self.patient = mocks.PatientContactMock(seed, reachable=case.patient.reachable)

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def tick(self) -> Case:
        """Advance every surface by one step, then re-evaluate the case state."""
        case = self.case
        if case.state in (CaseState.CLOSED, CaseState.DELIVERY_SCHEDULED):
            return case

        if case.state == CaseState.INTAKE_COMPLETE:
            case.state = CaseState.COORDINATING
            case.log("case", "coordinating", "Coordination started across all surfaces")

        # The four surfaces run in parallel; insurance and supplier work don't
        # need to wait for the order, matching how a care advocate works them
        # concurrently.
        self._advance_insurance()
        self._advance_pcp_order()
        self._advance_supplier_research()
        self._advance_patient_callback()

        self._reevaluate_case()
        return case

    def run_to_completion(self, max_ticks: int = 30) -> Case:
        """Drive the case until it reaches a terminal/blocked state."""
        for _ in range(max_ticks):
            self.tick()
            if self.case.state in (
                CaseState.DELIVERY_SCHEDULED,
                CaseState.CLOSED,
                CaseState.BLOCKED,
            ):
                break
        return self.case

    # ------------------------------------------------------------------ #
    # Surface: Insurance / Medicare authorization
    # ------------------------------------------------------------------ #
    def _advance_insurance(self) -> None:
        ins = self.case.insurance
        if ins.status in (SurfaceStatus.DONE, SurfaceStatus.FAILED):
            return

        if ins.status == SurfaceStatus.NOT_STARTED:
            ins.status = SurfaceStatus.IN_PROGRESS
            plan = self.case.patient.medicare_plan.lower()
            has_part_b = "part b" in plan and "no part b" not in plan
            result = self.medicare.check_coverage(
                self.case.equipment.billing_code, has_part_b
            )
            ins.coverage_doc_url = result.coverage_doc_url
            ins.patient_responsibility_pct = result.patient_responsibility_pct
            if not result.eligible:
                ins.eligibility = AuthStatus.NOT_ELIGIBLE
                ins.status = SurfaceStatus.FAILED
                self.case.log("insurance", "not_eligible", result.note)
                return
            ins.eligibility = AuthStatus.ELIGIBLE
            ins.coverage_confirmed = True
            self.case.log(
                "insurance",
                "coverage_confirmed",
                f"Eligible under Part B; patient owes ~{result.patient_responsibility_pct}%. {result.note}",
                billing_code=self.case.equipment.billing_code,
            )
            if result.prior_auth_required:
                ins.prior_auth_required = True
                ins.eligibility = AuthStatus.PRIOR_AUTH_REQUIRED
                self.case.log(
                    "insurance", "prior_auth_required", "Prior authorization required"
                )
            else:
                ins.status = SurfaceStatus.DONE
            return

        # IN_PROGRESS with a prior auth to submit.
        if ins.prior_auth_required and not ins.prior_auth_approved:
            approved = self.medicare.submit_prior_auth(self.case.equipment.billing_code)
            if approved:
                ins.prior_auth_approved = True
                ins.eligibility = AuthStatus.PRIOR_AUTH_APPROVED
                ins.status = SurfaceStatus.DONE
                self.case.log("insurance", "prior_auth_approved", "Prior authorization approved")

    # ------------------------------------------------------------------ #
    # Surface: PCP written order
    # ------------------------------------------------------------------ #
    def _advance_pcp_order(self) -> None:
        po = self.case.pcp_order
        if po.status in (SurfaceStatus.DONE, SurfaceStatus.FAILED):
            return

        correct_code = self.case.equipment.billing_code

        if po.status == SurfaceStatus.NOT_STARTED:
            po.status = SurfaceStatus.IN_PROGRESS
            res = self.pcp.request_order()
            po.last_action_at = _now()
            self._apply_pcp_result(res)
            self.case.log("pcp", "order_requested", f"Requested written order from {self.case.pcp.practice}. {res.note}")
            return

        # Order already signed with correct code handled in _apply.
        if po.order_status == OrderStatus.SIGNED and po.ordered_code == correct_code:
            po.status = SurfaceStatus.DONE
            return

        # Wrong code -> ask the office to re-issue.
        if po.order_status == OrderStatus.WRONG_CODE:
            self.case.log(
                "pcp",
                "wrong_code_detected",
                f"Order signed with wrong code {po.ordered_code}; requesting re-issue as {correct_code}",
            )
            res = self.pcp.correct_code()
            self._apply_pcp_result(res)
            self.case.log("pcp", "order_reissued", res.note)
            return

        # Lost or in-progress -> nudge.
        if po.order_status in (OrderStatus.LOST, OrderStatus.IN_PROGRESS, OrderStatus.REQUESTED):
            if po.nudges >= MAX_PCP_NUDGES:
                po.status = SurfaceStatus.FAILED
                self.case.log("pcp", "order_stalled", "Order stalled after max nudges; needs human escalation")
                return
            po.nudges += 1
            po.last_action_at = _now()
            res = self.pcp.nudge(po.nudges)
            self._apply_pcp_result(res)
            self.case.log(
                "pcp",
                "order_nudged",
                f"Nudge #{po.nudges} to PCP office. {res.note}",
            )

    def _apply_pcp_result(self, res: mocks.PCPResult) -> None:
        po = self.case.pcp_order
        po.ordered_code = res.ordered_code or po.ordered_code
        mapping = {
            "lost": OrderStatus.LOST,
            "in_progress": OrderStatus.IN_PROGRESS,
            "signed": OrderStatus.SIGNED,
            "wrong_code": OrderStatus.WRONG_CODE,
        }
        po.order_status = mapping[res.status]
        if po.order_status == OrderStatus.SIGNED and po.ordered_code == self.case.equipment.billing_code:
            po.status = SurfaceStatus.DONE
            self.case.log("pcp", "order_signed", f"Written order signed with code {po.ordered_code}")

    # ------------------------------------------------------------------ #
    # Surface: Supplier research
    # ------------------------------------------------------------------ #
    def _advance_supplier_research(self) -> None:
        sr = self.case.supplier_research
        if sr.status in (SurfaceStatus.DONE, SurfaceStatus.FAILED):
            return
        if sr.status == SurfaceStatus.NOT_STARTED:
            sr.status = SurfaceStatus.IN_PROGRESS
            self.case.log("supplier", "research_started", f"Working supplier list ({len(sr.contacts)} suppliers)")

        # If we already matched one, verify it actually followed through.
        if sr.matched_contact_id:
            matched = self.case.matched_supplier
            if matched and self.suppliers.confirm_delivery(matched.supplier.supplier_name):
                sr.status = SurfaceStatus.DONE
                return
            # Ghosted after saying yes -> reopen search.
            if matched:
                matched.outcome = SupplierOutcome.SILENT_AFTER_YES
                matched.notes = "Agreed then went silent; delivery never confirmed"
                sr.matched_contact_id = None
                self.case.log(
                    "supplier",
                    "supplier_ghosted",
                    f"{matched.supplier.supplier_name} went silent after agreeing; resuming search",
                )

        # Work the next actionable supplier: one call per tick.
        contact = self._next_supplier_to_call(sr.contacts)
        if contact is None:
            # Nobody left to try.
            if not sr.matched_contact_id:
                sr.status = SurfaceStatus.FAILED
                self.case.log("supplier", "no_supplier", "Exhausted supplier list with no match")
            return

        contact.attempts += 1
        contact.last_contacted_at = _now()
        result = self.suppliers.call(contact.supplier.supplier_name, contact.attempts)
        contact.outcome = result.outcome
        contact.eta_days = result.eta_days
        contact.notes = result.note
        self.case.log(
            "supplier",
            "supplier_called",
            f"Called {contact.supplier.supplier_name} (attempt {contact.attempts}): {result.outcome.value} — {result.note}",
        )

        if result.outcome in (SupplierOutcome.AVAILABLE, SupplierOutcome.SILENT_AFTER_YES):
            sr.matched_contact_id = contact.id
            self.case.log(
                "supplier",
                "supplier_matched",
                f"{contact.supplier.supplier_name} agreed to deliver (ETA {result.eta_days}d); confirming delivery",
            )

    def _next_supplier_to_call(self, contacts: list[SupplierContact]) -> SupplierContact | None:
        # Prefer never-tried suppliers; then retry no-answers under the cap.
        for c in contacts:
            if c.outcome == SupplierOutcome.PENDING:
                return c
        for c in contacts:
            if c.outcome == SupplierOutcome.NO_ANSWER and c.attempts < MAX_SUPPLIER_ATTEMPTS:
                return c
        return None

    # ------------------------------------------------------------------ #
    # Surface: Patient callback
    # ------------------------------------------------------------------ #
    def _advance_patient_callback(self) -> None:
        pc = self.case.patient_callback
        if pc.status == SurfaceStatus.NOT_STARTED:
            pc.status = SurfaceStatus.IN_PROGRESS

        # Send a status update reflecting where the case is right now.
        message = self._patient_update_message()
        ok = self.patient.send_update(message)
        if ok:
            pc.updates_sent += 1
            pc.last_update_at = _now()
            pc.status = SurfaceStatus.IN_PROGRESS
            self.case.log("patient", "update_sent", f"Update to {self.case.patient.name}: {message}")
        else:
            self.case.log("patient", "update_failed", f"Could not reach {self.case.patient.name}; will retry")

    def _patient_update_message(self) -> str:
        c = self.case
        parts = []
        if c.insurance.coverage_confirmed:
            parts.append(f"Medicare covers this; you'll owe ~{c.insurance.patient_responsibility_pct}%")
        if c.pcp_order.status == SurfaceStatus.DONE:
            parts.append("your doctor's order is signed")
        elif c.pcp_order.order_status != OrderStatus.NOT_REQUESTED:
            parts.append("we're chasing your doctor's order")
        if c.matched_supplier and c.supplier_research.status == SurfaceStatus.DONE:
            parts.append(f"a supplier is set to deliver in ~{c.matched_supplier.eta_days} days")
        elif c.supplier_research.status == SurfaceStatus.IN_PROGRESS:
            parts.append("we're lining up a supplier")
        return "; ".join(parts) or "we've started working your case"

    # ------------------------------------------------------------------ #
    # Case-level state evaluation
    # ------------------------------------------------------------------ #
    def _reevaluate_case(self) -> None:
        c = self.case
        order_ok = c.pcp_order.status == SurfaceStatus.DONE
        coverage_ok = c.insurance.status == SurfaceStatus.DONE
        supplier_ok = c.supplier_research.status == SurfaceStatus.DONE

        # Hard blocks: if any surface truly failed and can't proceed.
        if c.insurance.status == SurfaceStatus.FAILED:
            c.state = CaseState.BLOCKED
            return
        if c.pcp_order.status == SurfaceStatus.FAILED or c.supplier_research.status == SurfaceStatus.FAILED:
            c.state = CaseState.BLOCKED
            return

        if order_ok and coverage_ok and supplier_ok:
            if c.state != CaseState.DELIVERY_SCHEDULED:
                c.state = CaseState.READY_FOR_DELIVERY
                self._schedule_delivery()
        else:
            c.state = CaseState.COORDINATING

    def _schedule_delivery(self) -> None:
        c = self.case
        matched = c.matched_supplier
        # Final safety check: billing code on the claim matches the order.
        if not matched:
            c.state = CaseState.BLOCKED
            return
        if c.pcp_order.ordered_code != c.equipment.billing_code:
            c.state = CaseState.BLOCKED
            c.log("case", "code_mismatch", "Order code doesn't match equipment; blocking before claim")
            return
        c.state = CaseState.DELIVERY_SCHEDULED
        c.log(
            "case",
            "delivery_scheduled",
            f"Matched {matched.supplier.supplier_name}; order {c.pcp_order.ordered_code} signed; "
            f"coverage confirmed. Delivery in ~{matched.eta_days} days.",
        )
        # Final patient callback.
        self._advance_patient_callback()
